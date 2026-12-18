"""PlayStation 5 DualSense & SDL2 gamepad manager with hot-plug, sysfs battery, and Input Handoff."""

from __future__ import annotations

import logging
import os
import time
from pathlib import Path
from typing import Any

from PySide6.QtCore import QObject, QTimer, Signal

from retrovault.data.models import GamepadState

logger = logging.getLogger("retrovault.gamepad")

DEFAULT_POWER_SUPPLY_ROOT = Path("/sys/class/power_supply")

# Standard SDL2 GameController button constants (identical for DualSense over USB-C and Bluetooth)
ACTION_UP = "up"
ACTION_DOWN = "down"
ACTION_LEFT = "left"
ACTION_RIGHT = "right"
ACTION_CONFIRM = "confirm"  # Cross (X)
ACTION_BACK = "back"  # Circle (O)
ACTION_PREV_SYSTEM = "prev_system"  # L1
ACTION_NEXT_SYSTEM = "next_system"  # R1
ACTION_FAVORITE = "favorite"  # Triangle
ACTION_SEARCH = "search"  # Square
ACTION_SETTINGS = "settings"  # Options


def read_dualsense_battery(
    power_supply_root: Path = DEFAULT_POWER_SUPPLY_ROOT,
) -> tuple[int | None, str]:
    """Read DualSense battery percentage and connection hint from Linux sysfs.

    Linux hid-playstation exposes DualSense batteries at:
    /sys/class/power_supply/ps-controller-battery-*/capacity
    """
    if not power_supply_root.is_dir():
        return None, ""

    try:
        candidates = sorted(power_supply_root.glob("ps-controller-battery-*"))
    except OSError:
        return None, ""

    for entry in candidates:
        cap_file = entry / "capacity"
        if not cap_file.is_file():
            continue
        try:
            raw_val = cap_file.read_text(encoding="utf-8").strip()
            pct = max(0, min(100, int(raw_val)))
        except (OSError, ValueError):
            continue

        # Infer USB-C vs Bluetooth from sysfs device path or status
        conn = "Bluetooth"
        try:
            resolved = str(entry.resolve()).lower()
            status_file = entry / "status"
            status_txt = (
                status_file.read_text(encoding="utf-8").strip().lower()
                if status_file.is_file()
                else ""
            )
            if "usb" in resolved and "bluetooth" not in resolved:
                conn = "USB-C"
            elif status_txt == "charging":
                conn = "USB-C"
        except OSError:
            pass
        return pct, conn

    return None, ""


class GamepadManager(QObject):
    """Polls SDL2 joystick/controller events safely alongside Qt6 with clean Input Handoff."""

    action_triggered = Signal(str)
    state_changed = Signal(object)  # emits GamepadState

    def __init__(
        self,
        parent: QObject | None = None,
        power_supply_root: Path = DEFAULT_POWER_SUPPLY_ROOT,
        poll_interval_ms: int = 20,
    ) -> None:
        super().__init__(parent)
        self._power_supply_root = power_supply_root
        self._pygame: Any = None
        self._sdl2_controller_mod: Any = None
        self._controllers: dict[int, Any] = {}
        self._joysticks: dict[int, Any] = {}
        self._paused: bool = False
        self._initialized: bool = False
        self._state = GamepadState(connected=False)

        # Analog stick & dpad repeat tracking
        self._stick_dir: str | None = None
        self._stick_next_repeat: float = 0.0
        self._dpad_dir: str | None = None
        self._dpad_next_repeat: float = 0.0
        self._last_battery_poll: float = 0.0
        self._last_hotplug_scan: float = 0.0

        self._timer = QTimer(self)
        self._timer.setInterval(poll_interval_ms)
        self._timer.timeout.connect(self._poll_events)

    @property
    def state(self) -> GamepadState:
        return self._state

    @property
    def is_paused(self) -> bool:
        return self._paused

    def start(self) -> bool:
        """Initialize SDL2 joystick/controller subsystem using dummy video so Qt6 owns the display."""
        if self._paused:
            self._paused = False
        if self._initialized:
            if not self._timer.isActive():
                self._timer.start()
            return True

        prev_video_driver = os.environ.get("SDL_VIDEODRIVER")
        try:
            # SDL2 requires the video/event subsystem initialized for pygame.event.get() to pump
            # joystick/controller events; 'dummy' keeps Qt6 in full exclusive control of X11/Wayland.
            os.environ["SDL_VIDEODRIVER"] = "dummy"
            os.environ.setdefault("SDL_JOYSTICK_ALLOW_BACKGROUND_EVENTS", "1")
            import pygame

            self._pygame = pygame
            if not pygame.display.get_init():
                pygame.display.init()
            if not pygame.joystick.get_init():
                pygame.joystick.init()
            try:
                from pygame._sdl2 import controller as sdl2_controller

                if not sdl2_controller.get_init():
                    sdl2_controller.init()
                self._sdl2_controller_mod = sdl2_controller
            except Exception as exc:
                logger.debug("pygame._sdl2.controller no disponible, usando joystick base: %s", exc)
                self._sdl2_controller_mod = None

            self._initialized = True
            self._attach_available_devices()
            self._refresh_state(force_emit=True)
            self._timer.start()
            return True
        except Exception as exc:
            logger.warning("Subsistema gamepad SDL2 no disponible (modo teclado/ratón): %s", exc)
            self._initialized = False
            self._state = GamepadState(connected=False)
            self.state_changed.emit(self._state)
            return False
        finally:
            # Restore original SDL_VIDEODRIVER so child processes never inherit 'dummy'
            if prev_video_driver is None:
                os.environ.pop("SDL_VIDEODRIVER", None)
            else:
                os.environ["SDL_VIDEODRIVER"] = prev_video_driver

    def stop(self) -> None:
        """Stop polling and release all SDL2 joystick handles."""
        self._timer.stop()
        self._release_sdl2_devices()

    def pause_for_emulator(self) -> None:
        """Clean Input Handoff: stop polling and completely release SDL2 gamepad handles."""
        if self._paused:
            return
        logger.info("Input Handoff: pausando lectura DualSense/SDL2 para ceder control al emulador.")
        self._paused = True
        self._timer.stop()
        self._stick_dir = None
        self._dpad_dir = None
        self._release_sdl2_devices()
        self._state = GamepadState(
            connected=self._state.connected,
            name=self._state.name,
            battery_percent=self._state.battery_percent,
            connection_type=self._state.connection_type,
            is_dualsense=self._state.is_dualsense,
            paused=True,
        )
        self.state_changed.emit(self._state)

    def resume_from_emulator(self) -> None:
        """Resume DualSense/SDL2 input after emulator exits and RetroVault regains focus."""
        if not self._paused:
            return
        logger.info("Input Handoff: restaurando lectura DualSense/SDL2 en RetroVault.")
        self._paused = False
        self._stick_dir = None
        self._dpad_dir = None
        self.start()

    def _release_sdl2_devices(self) -> None:
        for ctrl in list(self._controllers.values()):
            try:
                ctrl.quit()
            except Exception:
                pass
        self._controllers.clear()

        for joy in list(self._joysticks.values()):
            try:
                joy.quit()
            except Exception:
                pass
        self._joysticks.clear()

        if self._sdl2_controller_mod is not None:
            try:
                if self._sdl2_controller_mod.get_init():
                    self._sdl2_controller_mod.quit()
            except Exception:
                pass

        if self._pygame is not None:
            try:
                if self._pygame.joystick.get_init():
                    self._pygame.joystick.quit()
            except Exception:
                pass
            try:
                if self._pygame.display.get_init():
                    self._pygame.display.quit()
            except Exception:
                pass

        self._initialized = False

    def _attach_available_devices(self) -> None:
        if not self._initialized or self._pygame is None:
            return
        count = self._pygame.joystick.get_count()
        for dev_index in range(count):
            self._attach_device_index(dev_index)

    def _attach_device_index(self, dev_index: int) -> None:
        if self._pygame is None:
            return
        try:
            if (
                self._sdl2_controller_mod is not None
                and self._sdl2_controller_mod.is_controller(dev_index)
            ):
                ctrl = self._sdl2_controller_mod.Controller(dev_index)
                inst_id = ctrl.as_joystick().get_instance_id()
                if inst_id not in self._controllers:
                    self._controllers[inst_id] = ctrl
                    logger.info("Gamepad SDL2 conectado: %s (id=%s)", ctrl.name, inst_id)
                return

            joy = self._pygame.joystick.Joystick(dev_index)
            joy.init()
            inst_id = joy.get_instance_id()
            if inst_id not in self._joysticks:
                self._joysticks[inst_id] = joy
                logger.info("Joystick conectado: %s (id=%s)", joy.get_name(), inst_id)
        except Exception as exc:
            logger.debug("No se pudo adjuntar dispositivo gamepad %d: %s", dev_index, exc)

    def _detach_instance(self, inst_id: int) -> None:
        ctrl = self._controllers.pop(inst_id, None)
        if ctrl is not None:
            try:
                ctrl.quit()
            except Exception:
                pass
        joy = self._joysticks.pop(inst_id, None)
        if joy is not None:
            try:
                joy.quit()
            except Exception:
                pass

    def _active_device_name(self) -> str:
        for ctrl in self._controllers.values():
            return str(ctrl.name)
        for joy in self._joysticks.values():
            return str(joy.get_name())
        return ""

    def _refresh_state(self, force_emit: bool = False) -> None:
        name = self._active_device_name()
        connected = bool(self._controllers or self._joysticks)
        lower_name = name.lower()
        is_dualsense = any(
            k in lower_name
            for k in ("dualsense", "ps5", "054c", "wireless controller", "sony")
        )
        battery_pct, conn_type = (
            read_dualsense_battery(self._power_supply_root) if connected else (None, "")
        )
        if connected and not conn_type:
            conn_type = "USB-C / BT"

        new_state = GamepadState(
            connected=connected,
            name=name,
            battery_percent=battery_pct,
            connection_type=conn_type,
            is_dualsense=is_dualsense,
            paused=self._paused,
        )
        if force_emit or new_state != self._state:
            self._state = new_state
            self.state_changed.emit(new_state)

    def _poll_events(self) -> None:
        if self._paused or not self._initialized or self._pygame is None:
            return

        pygame = self._pygame
        now = time.monotonic()

        try:
            events = pygame.event.get()
        except Exception as exc:
            logger.debug("Error leyendo eventos SDL2: %s", exc)
            return

        state_dirty = False
        for event in events:
            etype = event.type

            if etype in (
                pygame.JOYDEVICEADDED,
                getattr(pygame, "CONTROLLERDEVICEADDED", -1),
            ):
                self._attach_device_index(event.device_index)
                state_dirty = True
            elif etype in (
                pygame.JOYDEVICEREMOVED,
                getattr(pygame, "CONTROLLERDEVICEREMOVED", -1),
            ):
                self._detach_instance(event.instance_id)
                state_dirty = True

            # Normalized SDL2 GameController button events (identical on USB-C & Bluetooth)
            elif etype == getattr(pygame, "CONTROLLERBUTTONDOWN", -1):
                action = self._map_controller_button(event.button)
                if action:
                    if action in (ACTION_UP, ACTION_DOWN, ACTION_LEFT, ACTION_RIGHT):
                        self._dpad_dir = action
                        self._dpad_next_repeat = now + 0.30
                    self.action_triggered.emit(action)

            elif etype == getattr(pygame, "CONTROLLERBUTTONUP", -1):
                action = self._map_controller_button(event.button)
                if action and action == self._dpad_dir:
                    self._dpad_dir = None

            # Fallback raw joystick events (only when not handled by SDL2 GameController)
            elif etype == pygame.JOYBUTTONDOWN and event.instance_id not in self._controllers:
                action = self._map_raw_button(event.button)
                if action:
                    self.action_triggered.emit(action)

            elif etype == pygame.JOYHATMOTION and event.instance_id not in self._controllers:
                hx, hy = event.value
                direction = None
                if hy > 0:
                    direction = ACTION_UP
                elif hy < 0:
                    direction = ACTION_DOWN
                elif hx < 0:
                    direction = ACTION_LEFT
                elif hx > 0:
                    direction = ACTION_RIGHT
                self._dpad_dir = direction
                if direction:
                    self._dpad_next_repeat = now + 0.30
                    self.action_triggered.emit(direction)

        # Handle D-Pad held repeat
        if self._dpad_dir and now >= self._dpad_next_repeat:
            self._dpad_next_repeat = now + 0.11
            self.action_triggered.emit(self._dpad_dir)

        # Poll left analog stick for smooth console navigation
        self._poll_left_stick(now)

        # Periodic battery poll (every 5s) & hot-plug safety check (every 3s)
        if state_dirty or (now - self._last_battery_poll >= 5.0):
            self._last_battery_poll = now
            self._refresh_state()

        if now - self._last_hotplug_scan >= 3.0:
            self._last_hotplug_scan = now
            if pygame.joystick.get_count() != (len(self._controllers) + len(self._joysticks)):
                self._attach_available_devices()
                self._refresh_state()

    def _poll_left_stick(self, now: float) -> None:
        if not self._controllers and not self._joysticks:
            self._stick_dir = None
            return

        ax_x = 0.0
        ax_y = 0.0
        try:
            if self._controllers:
                ctrl = next(iter(self._controllers.values()))
                ax_x = ctrl.get_axis(self._pygame.CONTROLLER_AXIS_LEFTX) / 32767.0
                ax_y = ctrl.get_axis(self._pygame.CONTROLLER_AXIS_LEFTY) / 32767.0
            elif self._joysticks:
                joy = next(iter(self._joysticks.values()))
                if joy.get_numaxes() >= 2:
                    ax_x = float(joy.get_axis(0))
                    ax_y = float(joy.get_axis(1))
        except Exception:
            return

        deadzone = 0.55
        direction: str | None = None
        if abs(ax_x) >= abs(ax_y):
            if ax_x <= -deadzone:
                direction = ACTION_LEFT
            elif ax_x >= deadzone:
                direction = ACTION_RIGHT
        else:
            if ax_y <= -deadzone:
                direction = ACTION_UP
            elif ax_y >= deadzone:
                direction = ACTION_DOWN

        if direction is None:
            self._stick_dir = None
        elif direction != self._stick_dir:
            self._stick_dir = direction
            self._stick_next_repeat = now + 0.32
            self.action_triggered.emit(direction)
        elif now >= self._stick_next_repeat:
            self._stick_next_repeat = now + 0.11
            self.action_triggered.emit(direction)

    def _map_controller_button(self, button: int) -> str | None:
        pg = self._pygame
        mapping = {
            getattr(pg, "CONTROLLER_BUTTON_A", 0): ACTION_CONFIRM,  # DualSense Cross (X)
            getattr(pg, "CONTROLLER_BUTTON_B", 1): ACTION_BACK,  # DualSense Circle (O)
            getattr(pg, "CONTROLLER_BUTTON_X", 2): ACTION_SEARCH,  # DualSense Square
            getattr(pg, "CONTROLLER_BUTTON_Y", 3): ACTION_FAVORITE,  # DualSense Triangle
            getattr(pg, "CONTROLLER_BUTTON_LEFTSHOULDER", 9): ACTION_PREV_SYSTEM,  # L1
            getattr(pg, "CONTROLLER_BUTTON_RIGHTSHOULDER", 10): ACTION_NEXT_SYSTEM,  # R1
            getattr(pg, "CONTROLLER_BUTTON_START", 6): ACTION_SETTINGS,  # Options
            getattr(pg, "CONTROLLER_BUTTON_DPAD_UP", 11): ACTION_UP,
            getattr(pg, "CONTROLLER_BUTTON_DPAD_DOWN", 12): ACTION_DOWN,
            getattr(pg, "CONTROLLER_BUTTON_DPAD_LEFT", 13): ACTION_LEFT,
            getattr(pg, "CONTROLLER_BUTTON_DPAD_RIGHT", 14): ACTION_RIGHT,
        }
        return mapping.get(button)

    @staticmethod
    def _map_raw_button(button: int) -> str | None:
        raw_map = {
            0: ACTION_CONFIRM,
            1: ACTION_BACK,
            2: ACTION_FAVORITE,
            3: ACTION_SEARCH,
            4: ACTION_PREV_SYSTEM,
            5: ACTION_NEXT_SYSTEM,
            9: ACTION_SETTINGS,
        }
        return raw_map.get(button)
