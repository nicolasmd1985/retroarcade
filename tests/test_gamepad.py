"""Tests for DualSense sysfs battery reader, no-controller safety, and Input Handoff."""

from __future__ import annotations

import os
from pathlib import Path

from retrovault.input.gamepad_manager import (
    ACTION_BACK,
    ACTION_CONFIRM,
    ACTION_FAVORITE,
    ACTION_NEXT_SYSTEM,
    ACTION_PREV_SYSTEM,
    ACTION_SEARCH,
    ACTION_SETTINGS,
    GamepadManager,
    read_dualsense_battery,
)


def test_read_dualsense_battery_from_sysfs(tmp_path: Path) -> None:
    # No battery directory -> (None, "")
    assert read_dualsense_battery(tmp_path) == (None, "")

    bat_dir = tmp_path / "ps-controller-battery-a4:53:85:11:22:33"
    bat_dir.mkdir()
    (bat_dir / "capacity").write_text("85\n", encoding="utf-8")
    (bat_dir / "status").write_text("Discharging\n", encoding="utf-8")

    pct, conn = read_dualsense_battery(tmp_path)
    assert pct == 85
    assert conn == "Bluetooth"

    # Charging indicates USB-C
    (bat_dir / "status").write_text("Charging\n", encoding="utf-8")
    pct2, conn2 = read_dualsense_battery(tmp_path)
    assert pct2 == 85
    assert conn2 == "USB-C"


def test_gamepad_manager_no_controller_and_handoff(qapp, tmp_path: Path) -> None:
    mgr = GamepadManager(power_supply_root=tmp_path)
    mgr.start()
    assert isinstance(mgr.state.connected, bool)
    assert mgr.is_paused is False

    # Verify SDL2 event queue actually works (no 'video system not initialized' error)
    assert mgr._pygame is not None
    assert isinstance(mgr._pygame.event.get(), list)
    assert "SDL_VIDEODRIVER" not in os.environ

    # Input Handoff pause & resume must release SDL2 completely & never crash with or without DualSense
    mgr.pause_for_emulator()
    assert mgr.is_paused is True
    assert mgr.state.paused is True
    assert not mgr._pygame.joystick.get_init()

    mgr.resume_from_emulator()
    assert mgr.is_paused is False
    assert mgr.state.paused is False
    assert mgr._pygame.joystick.get_init()
    assert isinstance(mgr._pygame.event.get(), list)

    # Verify raw fallback mappings cover PlayStation actions
    assert mgr._map_raw_button(0) == ACTION_CONFIRM
    assert mgr._map_raw_button(1) == ACTION_BACK
    assert mgr._map_raw_button(2) == ACTION_FAVORITE
    assert mgr._map_raw_button(3) == ACTION_SEARCH
    assert mgr._map_raw_button(4) == ACTION_PREV_SYSTEM
    assert mgr._map_raw_button(5) == ACTION_NEXT_SYSTEM
    assert mgr._map_raw_button(9) == ACTION_SETTINGS

    mgr.stop()
