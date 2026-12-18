"""Hybrid emulator launcher (RetroArch + Dolphin Standalone) tuned for Intel HD 4400 (OpenGL)."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from retrovault.core.bios_manager import BiosManager
from retrovault.core.core_manager import CoreManager
from retrovault.core.downloader import CancelToken, ProgressCallback
from retrovault.core.hardware_profiler import (
    GraphicsProfile,
    HardwareInfo,
    OSType,
    PerformanceTier,
    build_graphics_profile,
    detect_hardware,
    detect_os,
)
from retrovault.data.models import BackendType, GameEntry, SystemConfig
from retrovault.paths import AppPaths, atomic_write_text

logger = logging.getLogger("retrovault.launcher")


class LaunchError(Exception):
    """User-friendly error raised when an emulator cannot be launched."""


@dataclass(frozen=True)
class LaunchResult:
    """Result returned when an emulator session finishes."""

    command: list[str]
    return_code: int
    stderr_tail: str = ""


def detect_retroarch_assets_dir(os_type: OSType | None = None) -> Path | None:
    """Locate system or user RetroArch assets directory containing Ozone/XMB icons and fonts."""
    target_os = os_type or detect_os()
    home = Path.home()
    if target_os == OSType.WINDOWS:
        prog = Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
        local = Path(os.environ.get("LOCALAPPDATA", str(home / "AppData" / "Local")))
        roaming = Path(os.environ.get("APPDATA", str(home / "AppData" / "Roaming")))
        candidates: tuple[Path, ...] = (
            Path(r"C:\RetroArch-Win64\assets"),
            prog / "RetroArch" / "assets",
            local / "RetroArch" / "assets",
            roaming / "RetroArch" / "assets",
        )
    elif target_os == OSType.MACOS:
        candidates = (
            Path("/Applications/RetroArch.app/Contents/Resources/assets"),
            home / "Applications" / "RetroArch.app" / "Contents" / "Resources" / "assets",
            home / "Library" / "Application Support" / "RetroArch" / "assets",
        )
    else:
        candidates = (
            Path("/usr/share/libretro/assets"),
            Path("/usr/share/retroarch/assets"),
            Path("/usr/local/share/libretro/assets"),
            Path("/usr/local/share/retroarch/assets"),
            home / ".config" / "retroarch" / "assets",
            home / ".local" / "share" / "retroarch" / "assets",
            Path("/var/lib/flatpak/app/org.libretro.RetroArch/current/active/files/share/libretro/assets"),
            home / ".local" / "share" / "flatpak" / "app" / "org.libretro.RetroArch" / "current" / "active" / "files" / "share" / "libretro" / "assets",
        )
    for candidate in candidates:
        if (candidate / "ozone").is_dir():
            return candidate
    for candidate in candidates:
        if candidate.is_dir():
            return candidate
    return None


def detect_retroarch_info_dir(os_type: OSType | None = None) -> Path | None:
    """Locate system or user libretro core .info metadata directory."""
    target_os = os_type or detect_os()
    home = Path.home()
    if target_os == OSType.WINDOWS:
        prog = Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
        candidates: tuple[Path, ...] = (
            Path(r"C:\RetroArch-Win64\info"),
            prog / "RetroArch" / "info",
        )
    elif target_os == OSType.MACOS:
        candidates = (
            Path("/Applications/RetroArch.app/Contents/Resources/info"),
            home / "Library" / "Application Support" / "RetroArch" / "info",
        )
    else:
        candidates = (
            Path("/usr/share/libretro/info"),
            Path("/usr/share/retroarch/info"),
            Path("/usr/local/share/libretro/info"),
            home / ".config" / "retroarch" / "cores",
        )
    for candidate in candidates:
        if candidate.is_dir():
            return candidate
    return None


def _cfg_path_str(path: Path) -> str:
    """Format filesystem path safely for RetroArch .cfg (forward slashes avoid backslash escaping)."""
    raw = str(path)
    return raw.replace("\\", "/") if "\\" in raw else raw


def build_retroarch_cfg(
    paths: AppPaths,
    use_gl_fallback: bool = False,
    assets_dir: Path | None = None,
    info_dir: Path | None = None,
    profile: GraphicsProfile | None = None,
) -> str:
    """Generate retroarch_retrovault.cfg adapted to OS & detected hardware profile.

    On legacy Intel integrated GPUs (e.g. Intel HD 4400 Haswell), strictly enforces OpenGL
    ('glcore' or fallback 'gl') and NEVER enables Vulkan.
    """
    prof = profile or build_graphics_profile(detect_hardware(), use_gl_fallback=use_gl_fallback)
    video_driver = "gl" if use_gl_fallback else prof.retroarch_video_driver
    saves_dir = paths.data_dir / "saves"
    states_dir = paths.data_dir / "states"
    screenshots_dir = paths.data_dir / "screenshots"
    core_opts_dir = paths.data_dir / "config"
    autoconfig_dir = paths.data_dir / "autoconfig"
    resolved_assets = assets_dir if assets_dir is not None else detect_retroarch_assets_dir()
    resolved_info = info_dir if info_dir is not None else detect_retroarch_info_dir()

    lines = [
        f"# RetroVault — Perfil gráfico: {prof.label}",
        f'video_driver = "{video_driver}"',
        'video_fullscreen = "true"',
        'video_windowed_fullscreen = "true"',
        'video_vsync = "true"',
        'video_threaded = "true"',
        'video_smooth = "false"',
        'video_shader_enable = "false"',
        'video_hard_sync = "false"',
        'menu_driver = "ozone"',
        f'audio_driver = "{prof.retroarch_audio_driver}"',
        'audio_sync = "true"',
        f'input_driver = "{prof.retroarch_input_driver}"',
        f'input_joypad_driver = "{prof.retroarch_joypad_driver}"',
        'input_autodetect_enable = "true"',
        'input_remap_binds_enable = "true"',
        "# Combo L3+R3 (4) y Botón PS central (SDL2 Guide = 5) para abrir Menú Rápido (nunca 10 = R1)",
        'input_menu_toggle_gamepad_combo = "4"',
        'input_menu_toggle_btn = "5"',
        "# Combo Create/Select + Options/Start (7) y tecla Escape para salir inmediato a RetroVault",
        'input_quit_gamepad_combo = "7"',
        'input_exit_emulator = "escape"',
        'quit_press_twice = "false"',
        'confirm_quit = "false"',
        'savestate_auto_save = "false"',
        'savestate_auto_load = "false"',
        f'libretro_directory = "{_cfg_path_str(paths.cores_dir)}"',
        f'system_directory = "{_cfg_path_str(paths.system_dir)}"',
        f'savefile_directory = "{_cfg_path_str(saves_dir)}"',
        f'savestate_directory = "{_cfg_path_str(states_dir)}"',
        f'screenshot_directory = "{_cfg_path_str(screenshots_dir)}"',
        f'rgui_config_directory = "{_cfg_path_str(core_opts_dir)}"',
        f'joypad_autoconfig_dir = "{_cfg_path_str(autoconfig_dir)}"',
    ]
    if resolved_assets is not None:
        lines.append(f'assets_directory = "{_cfg_path_str(resolved_assets)}"')
    if resolved_info is not None:
        lines.append(f'libretro_info_path = "{_cfg_path_str(resolved_info)}"')
    lines.append('config_save_on_exit = "false"')
    return "\n".join(lines) + "\n"


def build_psp_append_cfg() -> str:
    """Override RetroArch video context for PPSSPP libretro on Wayland Linux.

    PPSSPP libretro links against GLX-based GLEW, so glewInit() fails and segfaults
    under Wayland EGL. Forcing OpenGL ('gl') + X11/XWayland GLX ('x') + unthreaded
    video keeps 100% OpenGL on Intel HD 4400 with zero Vulkan and zero crashes.
    """
    return (
        "# RetroVault — Override OpenGL X11/GLX para PPSSPP (evita fallo glewInit en Wayland EGL)\n"
        'video_driver = "gl"\n'
        'video_context_driver = "x"\n'
        'video_threaded = "false"\n'
    )


def build_dos_append_cfg(os_type: OSType | None = None) -> str:
    """Override RetroArch input/focus settings for PC MS-DOS (DOSBox Pure) mouse + keyboard play.

    On Linux uses X11/XWayland input driver for zero-permission relative mouse capture; on all
    OSes enables automatic Game Focus so 100% of keys (including Esc, WASD, 1-9, Space) go
    straight to DOS games like DOOM/Blood and disables Esc-to-quit.
    """
    target_os = os_type or detect_os()
    lines = [
        "# RetroVault — Override Mouse + Teclado nativo para PC Clásico (MS-DOS / DOSBox Pure)",
    ]
    if target_os == OSType.LINUX:
        lines.append('video_context_driver = "x"')
        lines.append('input_driver = "x"')
    lines.extend(
        [
            'input_auto_game_focus = "1"',
            'input_game_focus_toggle = "scroll_lock"',
            'input_grab_mouse_toggle = "f11"',
            'input_exit_emulator = "nul"',
            'input_menu_toggle = "f1"',
        ]
    )
    return "\n".join(lines) + "\n"


def build_dualsense_retroarch_autoconfig(device_name: str = "DualSense Wireless Controller") -> str:
    """Generate native SDL2 RetroArch autoconfig profile for PS5 DualSense (VID 1356 / PID 3302)."""
    return (
        'input_driver = "sdl2"\n'
        f'input_device = "{device_name}"\n'
        f'input_device_display_name = "Sony PS5 DualSense"\n'
        'input_vendor_id = "1356"\n'
        'input_product_id = "3302"\n'
        'input_b_btn = "0"\n'
        'input_b_btn_label = "Cross"\n'
        'input_a_btn = "1"\n'
        'input_a_btn_label = "Circle"\n'
        'input_y_btn = "2"\n'
        'input_y_btn_label = "Square"\n'
        'input_x_btn = "3"\n'
        'input_x_btn_label = "Triangle"\n'
        'input_select_btn = "4"\n'
        'input_select_btn_label = "Create"\n'
        'input_menu_toggle_btn = "5"\n'
        'input_menu_toggle_btn_label = "PS"\n'
        'input_start_btn = "6"\n'
        'input_start_btn_label = "Options"\n'
        'input_l3_btn = "7"\n'
        'input_l3_btn_label = "L3"\n'
        'input_r3_btn = "8"\n'
        'input_r3_btn_label = "R3"\n'
        'input_l_btn = "9"\n'
        'input_l_btn_label = "L1"\n'
        'input_r_btn = "10"\n'
        'input_r_btn_label = "R1"\n'
        'input_up_btn = "11"\n'
        'input_up_btn_label = "D-Pad Up"\n'
        'input_down_btn = "12"\n'
        'input_down_btn_label = "D-Pad Down"\n'
        'input_left_btn = "13"\n'
        'input_left_btn_label = "D-Pad Left"\n'
        'input_right_btn = "14"\n'
        'input_right_btn_label = "D-Pad Right"\n'
        'input_l2_axis = "+4"\n'
        'input_l2_axis_label = "L2"\n'
        'input_r2_axis = "+5"\n'
        'input_r2_axis_label = "R2"\n'
        'input_l_x_minus_axis = "-0"\n'
        'input_l_x_minus_axis_label = "Left Analog Left"\n'
        'input_l_x_plus_axis = "+0"\n'
        'input_l_x_plus_axis_label = "Left Analog Right"\n'
        'input_l_y_minus_axis = "-1"\n'
        'input_l_y_minus_axis_label = "Left Analog Up"\n'
        'input_l_y_plus_axis = "+1"\n'
        'input_l_y_plus_axis_label = "Left Analog Down"\n'
        'input_r_x_minus_axis = "-2"\n'
        'input_r_x_minus_axis_label = "Right Analog Left"\n'
        'input_r_x_plus_axis = "+2"\n'
        'input_r_x_plus_axis_label = "Right Analog Right"\n'
        'input_r_y_minus_axis = "-3"\n'
        'input_r_y_minus_axis_label = "Right Analog Up"\n'
        'input_r_y_plus_axis = "+3"\n'
        'input_r_y_plus_axis_label = "Right Analog Down"\n'
    )


def build_retroarch_core_options(profile: GraphicsProfile | None = None) -> dict[str, str]:
    """Generate per-core options scaled to the active hardware profile (1x safe on HD 4400, up to 3x)."""
    prof = profile or build_graphics_profile(detect_hardware())
    scale = prof.internal_scale
    ppsspp_res = {1: "480x272", 2: "960x544", 3: "1440x816"}.get(scale, "480x272")
    flycast_res = {1: "640x480", 2: "1280x960", 3: "1920x1440"}.get(scale, "640x480")
    n64_res = {1: "640x480", 2: "960x720", 3: "1280x960"}.get(scale, "640x480")
    swan_renderer = (
        "Vulkan"
        if prof.allow_vulkan and prof.retroarch_video_driver == "vulkan"
        else ("D3D11" if prof.retroarch_video_driver == "d3d11" else "OpenGL")
    )
    return {
        "PPSSPP/PPSSPP.opt": (
            f'ppsspp_internal_resolution = "{ppsspp_res}"\n'
            'ppsspp_rendering_mode = "buffered"\n'
            'ppsspp_gpu_hardware_transform = "enabled"\n'
            'ppsspp_vertex_cache = "enabled"\n'
            'ppsspp_fast_memory = "enabled"\n'
            'ppsspp_frameskip = "0"\n'
            'ppsspp_auto_frameskip = "disabled"\n'
        ),
        "SwanStation/SwanStation.opt": (
            f'swanstation_GPU_Renderer = "{swan_renderer}"\n'
            f'swanstation_GPU_ResolutionScale = "{scale}"\n'
            'swanstation_GPU_UseSoftwareRendererForReadbacks = "false"\n'
            'swanstation_CPU_ExecutionMode = "Recompiler"\n'
        ),
        "Flycast/Flycast.opt": (
            f'reicast_internal_resolution = "{flycast_res}"\n'
            'reicast_alpha_sorting = "per-triangle (normal)"\n'
            'reicast_threaded_rendering = "enabled"\n'
            'reicast_enable_rttb = "disabled"\n'
        ),
        "Mupen64Plus-Next/Mupen64Plus-Next.opt": (
            'mupen64plus-rdp-plugin = "gliden64"\n'
            'mupen64plus-rsp-plugin = "hle"\n'
            f'mupen64plus-43screensize = "{n64_res}"\n'
            'mupen64plus-aspect = "4:3"\n'
            'mupen64plus-HybridFilter = "False"\n'
        ),
        "DOSBox-pure/DOSBox-pure.opt": (
            'dosbox_pure_auto_mapping = "true"\n'
            'dosbox_pure_bind_unused = "true"\n'
            'dosbox_pure_on_screen_keyboard = "true"\n'
            'dosbox_pure_mouse_input = "true"\n'
            'dosbox_pure_mouse_speed_factor = "1.0"\n'
            'dosbox_pure_mouse_speed_factor_x = "1.0"\n'
            'dosbox_pure_savestate = "on"\n'
            'dosbox_pure_menu_time = "3"\n'
            'dosbox_pure_aspect_correction = "true"\n'
        ),
    }


def build_dolphin_ini(paths: AppPaths, profile: GraphicsProfile | None = None) -> str:
    """Generate Dolphin.ini adapted to the detected hardware profile."""
    prof = profile or build_graphics_profile(detect_hardware())
    # On LOW-tier CPUs (e.g. 2014 i5-4210U dual-core), underclocking the emulated Wii CPU
    # to 60% reduces host CPU load by ~35-40% so games stay smooth at full speed.
    overclock_enable = "True" if prof.tier == PerformanceTier.LOW else "False"
    overclock_val = "0.60" if prof.tier == PerformanceTier.LOW else "1.0"
    return (
        "[Core]\n"
        "CPUThread = True\n"
        "DSPHLE = True\n"
        "Fastmem = True\n"
        "SkipIPL = True\n"
        "SyncOnSkipIdle = True\n"
        "SyncGPU = False\n"
        f"OverclockEnable = {overclock_enable}\n"
        f"Overclock = {overclock_val}\n"
        f"GFXBackend = {prof.dolphin_gfx_backend}\n"
        "SIDevice0 = 6\n"
        "SIDevice1 = 0\n"
        "SIDevice2 = 0\n"
        "SIDevice3 = 0\n"
        "AudioStretch = True\n"
        "AudioStretchMaxLatency = 80\n"
        "MMU = False\n"
        "EmulationSpeed = 1.0\n"
        "WiimoteContinuousScanning = False\n"
        "\n"
        "[Display]\n"
        "Fullscreen = True\n"
        "FullscreenDisplayRes = Auto\n"
        "RenderToMain = False\n"
        "RenderWindowWidth = 1280\n"
        "RenderWindowHeight = 720\n"
        "RenderWindowAutoSize = False\n"
        "KeepWindowOnTop = False\n"
        "DisableScreenSaver = True\n"
        "\n"
        "[Interface]\n"
        "ConfirmStop = False\n"
        "HideCursor = True\n"
        "UsePanicHandlers = False\n"
        "OnScreenDisplayMessages = True\n"
        "ShowActiveTitle = True\n"
        "PauseOnFocusLost = False\n"
        "\n"
        "[Input]\n"
        "BackgroundInput = True\n"
        "\n"
        "[Analytics]\n"
        "Enabled = False\n"
        "PermissionAsked = True\n"
        "\n"
        "[AutoUpdate]\n"
        "UpdateTrack =\n"
        "\n"
        "[General]\n"
        f"ISOPath0 = {paths.roms_dir / 'gamecube'}\n"
        f"ISOPath1 = {paths.roms_dir / 'wii'}\n"
        "ISOPaths = 2\n"
        "RecursiveISOPaths = True\n"
        "HotkeysRequireFocus = False\n"
    )


def build_dolphin_gfx_ini(profile: GraphicsProfile | None = None) -> str:
    """Generate Dolphin GFX.ini scaled to the detected hardware profile (1x OGL on HD 4400)."""
    prof = profile or build_graphics_profile(detect_hardware())
    aniso_idx = 0 if prof.anisotropy == 0 else (2 if prof.anisotropy <= 4 else 3)
    efb_scaled_copy = "False" if prof.tier == PerformanceTier.LOW else "True"
    return (
        "[Settings]\n"
        f"GFXBackend = {prof.dolphin_gfx_backend}\n"
        f"InternalResolution = {prof.internal_scale}\n"
        "BorderlessFullscreen = True\n"
        "BackendMultithreading = True\n"
        "ShaderCompilationMode = 3\n"
        "WaitForShadersBeforeStarting = False\n"
        "FastDepthCalc = True\n"
        "MSAA = 0x00000001\n"
        "SSAA = False\n"
        "EnablePixelLighting = False\n"
        "EnableGPUTextureDecoding = False\n"
        "AspectRatio = 0\n"
        "ShowFPS = False\n"
        "\n"
        "[Hacks]\n"
        "EFBAccessEnable = False\n"
        "EFBEmulateFormatChanges = False\n"
        "FastTextureSampling = True\n"
        f"EFBScaledCopy = {efb_scaled_copy}\n"
        "EarlyXFBOutput = True\n"
        "EFBToTextureEnable = True\n"
        "XFBToTextureEnable = True\n"
        "BBoxEnable = False\n"
        "DeferEFBCopies = True\n"
        "ImmediateXFBEnable = True\n"
        "\n"
        "[Hardware]\n"
        "VSync = False\n"
        "\n"
        "[Enhancements]\n"
        f"MaxAnisotropy = {aniso_idx}\n"
        "ForceTextureFiltering = 0\n"
        "DisableCopyFilter = True\n"
        "ForceTrueColor = True\n"
        "OutputResampling = 0\n"
        "ArbitraryMipmapDetection = True\n"
    )


def build_dolphin_gcpad_ini(sdl_device_name: str = "PS5 Controller") -> str:
    """Generate GCPadNew.ini mapping PlayStation 5 DualSense (SDL2) with analog L2/R2 triggers."""
    device = f"SDL/0/{sdl_device_name}"
    return (
        "[GCPad1]\n"
        f"Device = {device}\n"
        "Buttons/A = `Button S`\n"
        "Buttons/B = `Button W`\n"
        "Buttons/X = `Button E`\n"
        "Buttons/Y = `Button N`\n"
        "Buttons/Z = `Shoulder R`\n"
        "Buttons/Start = `Start`\n"
        "Main Stick/Up = `Left Y+`\n"
        "Main Stick/Down = `Left Y-`\n"
        "Main Stick/Left = `Left X-`\n"
        "Main Stick/Right = `Left X+`\n"
        "Main Stick/Modifier/Range = 50.0\n"
        "Main Stick/Dead Zone = 10.0\n"
        "C-Stick/Up = `Right Y+`\n"
        "C-Stick/Down = `Right Y-`\n"
        "C-Stick/Left = `Right X-`\n"
        "C-Stick/Right = `Right X+`\n"
        "C-Stick/Dead Zone = 12.0\n"
        "Triggers/L = `Trigger L`\n"
        "Triggers/R = `Trigger R`\n"
        "Triggers/L-Analog = `Trigger L`\n"
        "Triggers/R-Analog = `Trigger R`\n"
        "Triggers/Threshold = 90.0\n"
        "D-Pad/Up = `Pad N`\n"
        "D-Pad/Down = `Pad S`\n"
        "D-Pad/Left = `Pad W`\n"
        "D-Pad/Right = `Pad E`\n"
        "Rumble/Motor = `Motor L`|`Motor R`\n"
    )


def build_dolphin_wiimote_ini(sdl_device_name: str = "PS5 Controller") -> str:
    """Generate WiimoteNew.ini mapping DualSense gyroscope as IR pointer, R3 recenter, shake, and Nunchuk."""
    device = f"SDL/0/{sdl_device_name}"
    return (
        "[Wiimote1]\n"
        f"Device = {device}\n"
        "Source = 1\n"
        "Buttons/A = `Button S`\n"
        "Buttons/B = `Trigger R` | `Button W`\n"
        "Buttons/1 = `Button N`\n"
        "Buttons/2 = `Button E`\n"
        "Buttons/- = `Back`\n"
        "Buttons/+ = `Start`\n"
        "Buttons/Home = `Back` & `Thumb R`\n"
        "D-Pad/Up = `Pad N`\n"
        "D-Pad/Down = `Pad S`\n"
        "D-Pad/Left = `Pad W`\n"
        "D-Pad/Right = `Pad E`\n"
        "IMUIR/Enabled = True\n"
        "IMUIR/Recenter = `Thumb R`\n"
        "IMUIR/Total Yaw = 25.0\n"
        "IMUIR/Total Pitch = 20.0\n"
        "IMUGyroscope/Pitch Up = `Gyro Pitch Up`\n"
        "IMUGyroscope/Pitch Down = `Gyro Pitch Down`\n"
        "IMUGyroscope/Roll Left = `Gyro Roll Left`\n"
        "IMUGyroscope/Roll Right = `Gyro Roll Right`\n"
        "IMUGyroscope/Yaw Left = `Gyro Yaw Left`\n"
        "IMUGyroscope/Yaw Right = `Gyro Yaw Right`\n"
        "IMUAccelerometer/Up = `Accel Up`\n"
        "IMUAccelerometer/Down = `Accel Down`\n"
        "IMUAccelerometer/Left = `Accel Left`\n"
        "IMUAccelerometer/Right = `Accel Right`\n"
        "IMUAccelerometer/Forward = `Accel Forward`\n"
        "IMUAccelerometer/Backward = `Accel Backward`\n"
        "Shake/X = `Shoulder R`\n"
        "Shake/Y = `Shoulder R`\n"
        "Shake/Z = `Shoulder R`\n"
        "Extension = Nunchuk\n"
        "Nunchuk/Buttons/C = `Shoulder L`\n"
        "Nunchuk/Buttons/Z = `Trigger L`\n"
        "Nunchuk/Stick/Up = `Left Y+`\n"
        "Nunchuk/Stick/Down = `Left Y-`\n"
        "Nunchuk/Stick/Left = `Left X-`\n"
        "Nunchuk/Stick/Right = `Left X+`\n"
        "Nunchuk/Stick/Dead Zone = 10.0\n"
        "Nunchuk/Shake/X = `Thumb L`\n"
        "Nunchuk/Shake/Y = `Thumb L`\n"
        "Nunchuk/Shake/Z = `Thumb L`\n"
        "Rumble/Motor = `Motor L`|`Motor R`\n"
        "\n"
        "[Wiimote2]\n"
        "Source = 0\n"
        "\n"
        "[Wiimote3]\n"
        "Source = 0\n"
        "\n"
        "[Wiimote4]\n"
        "Source = 0\n"
    )


def build_dolphin_hotkeys_ini(
    sdl_device_name: str = "PS5 Controller",
    os_type: OSType | None = None,
) -> str:
    """Generate Hotkeys.ini for DualSense (PS button exits, Create+Triangle fullscreen, Create+Circle menu) + keyboard."""
    device = f"SDL/0/{sdl_device_name}"
    target_os = os_type or detect_os()
    if target_os == OSType.WINDOWS:
        kb = "DInput/0/Keyboard Mouse"
        ret_key = "RETURN"
        esc_key = "ESCAPE"
    elif target_os == OSType.MACOS:
        kb = "Quartz/0/Keyboard & Mouse"
        ret_key = "Return"
        esc_key = "Escape"
    else:
        kb = "XInput2/0/Virtual core keyboard"
        ret_key = "Return"
        esc_key = "Escape"

    return (
        "[Hotkeys]\n"
        f"Device = {device}\n"
        "General/Exit = `Back` & `Start`\n"
        f"General/Stop = (`Back` & `Button E`) | `{kb}:{esc_key}`\n"
        "General/Toggle Pause = `Guide` | (`Back` & `Button W`)\n"
        f"General/Toggle Fullscreen = `Guide` | (`Back` & `Button N`) | (`{kb}:Alt` & `{kb}:{ret_key}`)\n"
        "Save State/Save State Slot 1 = `Back` & `Shoulder R`\n"
        "Load State/Load State Slot 1 = `Back` & `Shoulder L`\n"
    )


def build_pcsx2_ini(paths: AppPaths, profile: GraphicsProfile | None = None) -> str:
    """Generate PCSX2.ini adapted to the detected hardware profile (OpenGL 1x on HD 4400)."""
    prof = profile or build_graphics_profile(detect_hardware())
    bios_dir = paths.system_dir / "pcsx2"
    memcards_dir = paths.pcsx2_dir / "memcards"
    sstates_dir = paths.pcsx2_dir / "sstates"
    return (
        "[UI]\n"
        "SettingsVersion = 1\n"
        "SetupWizardIncomplete = false\n"
        "StartFullscreen = true\n"
        "HideMouseCursor = true\n"
        "ConfirmShutdown = false\n"
        "EnableGameFixes = true\n"
        "EnableAutoUpdateCheck = false\n"
        "EnableDiscordPresence = false\n"
        "\n"
        "[Folders]\n"
        f"Bios = {bios_dir}\n"
        f"MemoryCards = {memcards_dir}\n"
        f"SaveStates = {sstates_dir}\n"
        "\n"
        "[EmuCore]\n"
        "EnableFastBoot = true\n"
        "EnableWideScreenPatches = true\n"
        "EnableNoInterlacingPatches = true\n"
        "\n"
        "[EmuCore/Speedhacks]\n"
        "vuThread = true\n"
        "vu1Instant = true\n"
        "IntcStat = true\n"
        "WaitLoop = true\n"
        "vuFlagHack = true\n"
        "\n"
        "[EmuCore/GS]\n"
        f"# Perfil gráfico: {prof.label} (12=OpenGL, 13=D3D12, 14=Vulkan, 17=Metal)\n"
        f"Renderer = {prof.pcsx2_renderer}\n"
        f"upscale_multiplier = {prof.internal_scale}\n"
        "accurate_blending_unit = 1\n"
        "VsyncEnable = 0\n"
        f"MaxAnisotropy = {prof.anisotropy}\n"
        "mipmap_hw = -1\n"
        "AspectRatio = Auto 4:3/3:2\n"
        "OsdShowMessages = true\n"
        "\n"
        "[InputSources]\n"
        "Keyboard = true\n"
        "Mouse = true\n"
        "SDL = true\n"
        "SDLControllerEnhancedMode = true\n"
        "\n"
        "[Pad1]\n"
        "Type = DualShock2\n"
        "Up = SDL-0/DPadUp\n"
        "Right = SDL-0/DPadRight\n"
        "Down = SDL-0/DPadDown\n"
        "Left = SDL-0/DPadLeft\n"
        "Triangle = SDL-0/FaceNorth\n"
        "Circle = SDL-0/FaceEast\n"
        "Cross = SDL-0/FaceSouth\n"
        "Square = SDL-0/FaceWest\n"
        "Select = SDL-0/Back\n"
        "Start = SDL-0/Start\n"
        "L1 = SDL-0/LeftShoulder\n"
        "L2 = SDL-0/+LeftTrigger\n"
        "R1 = SDL-0/RightShoulder\n"
        "R2 = SDL-0/+RightTrigger\n"
        "L3 = SDL-0/LeftStick\n"
        "R3 = SDL-0/RightStick\n"
        "LUp = SDL-0/-LeftY\n"
        "LRight = SDL-0/+LeftX\n"
        "LDown = SDL-0/+LeftY\n"
        "LLeft = SDL-0/-LeftX\n"
        "RUp = SDL-0/-RightY\n"
        "RRight = SDL-0/+RightX\n"
        "RDown = SDL-0/+RightY\n"
        "RLeft = SDL-0/-RightX\n"
        "LargeMotor = SDL-0/LargeMotor\n"
        "SmallMotor = SDL-0/SmallMotor\n"
        "\n"
        "[Hotkeys]\n"
        "OpenPauseMenu = SDL-0/Guide\n"
        "ShutdownVM = SDL-0/Back & SDL-0/Start\n"
        "ToggleFullscreen = Keyboard/Alt & Keyboard/Return\n"
        "SaveStateToSlot = SDL-0/Back & SDL-0/RightShoulder\n"
        "LoadStateFromSlot = SDL-0/Back & SDL-0/LeftShoulder\n"
    )


XBOX_XISO_MAGIC = b"MICROSOFT*XBOX*MEDIA"
XBOX_XISO_OFFSET = 0x10000
XBOX_REDUMP_PARTITION_OFFSET = 0x18300000


def validate_or_prepare_xbox_xiso(
    iso_path: Path,
    *,
    redump_offset: int = XBOX_REDUMP_PARTITION_OFFSET,
) -> Path:
    """Ensure an Xbox disc image is a valid xemu XISO (auto-trimming Redump 387 MiB header if needed).

    Raises LaunchError with a clear explanation if the file is from another platform (e.g. PS2 ISO)
    instead of letting xemu hang on a black screen.
    """
    if not iso_path.is_file():
        raise LaunchError(f"El archivo ISO de Xbox no existe: {iso_path}")

    size = iso_path.stat().st_size
    if size < XBOX_XISO_OFFSET + len(XBOX_XISO_MAGIC):
        raise LaunchError(
            f"La imagen '{iso_path.name}' está incompleta o corrupta ({size} bytes) "
            "y no es una Xbox XISO válida para xemu. Elimina la caché local y vuelve a descargar."
        )

    with open(iso_path, "rb") as fh:
        fh.seek(XBOX_XISO_OFFSET)
        if fh.read(len(XBOX_XISO_MAGIC)) == XBOX_XISO_MAGIC:
            return iso_path

        redump_magic_pos = redump_offset + XBOX_XISO_OFFSET
        if size >= redump_magic_pos + len(XBOX_XISO_MAGIC):
            fh.seek(redump_magic_pos)
            if fh.read(len(XBOX_XISO_MAGIC)) == XBOX_XISO_MAGIC:
                logger.info(
                    "Convirtiendo ISO Redump de Xbox '%s' a XISO arrancable para xemu (recortando %d bytes)...",
                    iso_path.name,
                    redump_offset,
                )
                tmp_path = iso_path.with_suffix(iso_path.suffix + ".xiso_tmp")
                try:
                    fh.seek(redump_offset)
                    with open(tmp_path, "wb") as out:
                        while True:
                            buf = fh.read(4 * 1024 * 1024)
                            if not buf:
                                break
                            out.write(buf)
                    os.replace(tmp_path, iso_path)
                    logger.info("Conversión Redump -> XISO completada: %s", iso_path.name)
                    return iso_path
                except Exception as exc:
                    tmp_path.unlink(missing_ok=True)
                    raise LaunchError(
                        f"No se pudo convertir la ISO Redump de Xbox '{iso_path.name}' a XISO: {exc}"
                    ) from exc

        # Detect mismatched console ISO (e.g. PlayStation 2 SLUS/SLES accidentally downloaded for Xbox)
        detected_other = ""
        if size >= 0x8050:
            fh.seek(0x8000)
            pvd = fh.read(80)
            if b"PLAYSTATION" in pvd:
                detected_other = " (se detectó un disco de PlayStation / PS2, no de Xbox)"
            elif b"CD001" in pvd:
                detected_other = " (se detectó un disco ISO9660 de PC/otra consola, no XISO de Xbox)"

    raise LaunchError(
        f"El archivo '{iso_path.name}' no es una imagen Xbox XISO válida para xemu{detected_other}. "
        "Pulsa 'Eliminar caché local' y vuelve a descargarlo para obtener una XISO real de Xbox."
    )


_DISCRETE_GPU_RE = re.compile(
    r"(?:nvidia|geforce|quadro|radeon\s*rx|intel.*arc)",
    re.IGNORECASE,
)
_XEMU_ENTRY_GPU_RE = re.compile(
    r"(?:mx\s*(?:1[135]0|2[35]0|3[35]0)|iris(?:\(r\)|®)?\s*(?:xe|plus)|radeon.*vega)",
    re.IGNORECASE,
)


def ensure_windows_high_perf_gpu(exe_path: Path, hardware_info: HardwareInfo) -> bool:
    """Register exe in Windows HKCU DirectX UserGpuPreferences (GpuPreference=2) on Optimus/hybrid laptops.

    Ensures Windows 10/11 runs xemu/Dolphin/PCSX2 on the dedicated NVIDIA/AMD GPU (e.g. GeForce MX110)
    instead of silently defaulting to integrated Intel UHD graphics. No admin rights required.
    """
    if os.name != "nt" or hardware_info.os_type != OSType.WINDOWS:
        return False
    if not _DISCRETE_GPU_RE.search(hardware_info.gpu_name or ""):
        return False
    try:
        import winreg  # type: ignore[import-not-found]

        key_path = r"Software\Microsoft\DirectX\UserGpuPreferences"
        with winreg.CreateKeyEx(
            winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_SET_VALUE
        ) as reg_key:
            winreg.SetValueEx(
                reg_key,
                str(exe_path.resolve()),
                0,
                winreg.REG_SZ,
                "GpuPreference=2;",
            )
        logger.info("GPU de alto rendimiento registrada en Windows para %s", exe_path.name)
        return True
    except Exception as exc:
        logger.debug("No se pudo registrar GpuPreference en Windows para %s: %s", exe_path, exc)
        return False


def build_xemu_toml(
    paths: AppPaths,
    dvd_path: Path | None = None,
    profile: GraphicsProfile | None = None,
    hardware_info: HardwareInfo | None = None,
) -> str:
    """Generate xemu.toml adapted to the detected hardware profile (OPENGL 1x on HD 4400, Vulkan on dGPU)."""
    hw = hardware_info or detect_hardware()
    prof = profile or build_graphics_profile(hw)
    bootrom = paths.system_dir / "xbox" / "mcpx_1.0.bin"
    flashrom = paths.system_dir / "xbox" / "Complex_4627v1.03.bin"
    eeprom = paths.xemu_eeprom_path
    hdd = paths.xemu_hdd_path

    is_low = prof.tier == PerformanceTier.LOW
    is_entry_medium = prof.tier == PerformanceTier.MEDIUM and bool(
        _XEMU_ENTRY_GPU_RE.search(hw.gpu_name or "")
    )
    # xemu NV2A shaders + Half-Life 2 heavily stress 64-bit / 2 GB VRAM laptop GPUs (e.g. MX110) at 2x;
    # keep xemu at native 1x on entry MEDIUM GPUs while Dolphin/PCSX2 still run at 2x HD.
    xemu_scale = 1 if (is_low or is_entry_medium) else prof.internal_scale
    use_anim_toml = "false" if (is_low or is_entry_medium) else "true"
    hrtf_toml = "false" if prof.tier != PerformanceTier.HIGH else "true"
    vp_workers = 1 if is_low else 0

    lines = [
        f"# RetroVault — Configuración de xemu ({prof.label})",
        "[general]",
        "show_welcome = false",
        "skip_boot_anim = true",
        "",
        "[general.updates]",
        "check = false",
        "",
        "[input]",
        "auto_bind = true",
        "allow_vibration = true",
        "background_input_capture = true",
        "",
        "[display]",
        f'renderer = "{prof.xemu_renderer}"',
        "setup_nvidia_profile = true",
        "",
        "[display.quality]",
        f"surface_scale = {xemu_scale}",
        "",
        "[display.window]",
        "fullscreen_on_startup = true",
        "vsync = true",
        "",
        "[display.ui]",
        "show_menubar = false",
        "hide_cursor = true",
        f"use_animations = {use_anim_toml}",
        'fit = "scale"',
        'aspect_ratio = "auto"',
        "",
        "[audio]",
        "use_dsp = false",
        f"hrtf = {hrtf_toml}",
        "",
        "[audio.vp]",
        f"num_workers = {vp_workers}",
        "",
        "[perf]",
        "hard_fpu = true",
        "cache_shaders = true",
        "",
        "[sys]",
        'mem_limit = "64"',
        "",
        "[sys.files]",
        f"bootrom_path = {json.dumps(str(bootrom))}",
        f"flashrom_path = {json.dumps(str(flashrom))}",
        f"eeprom_path = {json.dumps(str(eeprom))}",
        f"hdd_path = {json.dumps(str(hdd))}",
    ]
    if dvd_path is not None:
        lines.append(f"dvd_path = {json.dumps(str(dvd_path))}")
    return "\n".join(lines) + "\n"


class HybridLauncher:
    """Generates hardware-adapted configs and launches RetroArch, Dolphin, PCSX2, and xemu."""

    def __init__(
        self,
        paths: AppPaths,
        core_manager: CoreManager,
        bios_manager: BiosManager,
        hardware_info: HardwareInfo | None = None,
        profile_mode: str = "auto",
    ) -> None:
        self.paths = paths
        self.core_manager = core_manager
        self.bios_manager = bios_manager
        self.hardware_info: HardwareInfo = hardware_info or detect_hardware()
        self.profile_mode: str = profile_mode
        self._active_process: asyncio.subprocess.Process | None = None

    def active_profile(self, use_gl_fallback: bool = False) -> GraphicsProfile:
        return build_graphics_profile(
            self.hardware_info,
            mode=self.profile_mode,
            use_gl_fallback=use_gl_fallback,
        )

    def set_profile_mode(self, mode: str) -> GraphicsProfile:
        self.profile_mode = mode
        return self.active_profile()

    @property
    def is_running(self) -> bool:
        return self._active_process is not None and self._active_process.returncode is None

    def stop_active_emulator(self) -> bool:
        """Terminate any currently running RetroArch/Dolphin subprocess cleanly."""
        proc = self._active_process
        if proc is None or proc.returncode is not None:
            return False
        logger.info("Deteniendo proceso de emulador activo (pid=%s) a petición del usuario.", proc.pid)
        try:
            proc.terminate()
        except ProcessLookupError:
            return False
        except Exception as exc:
            logger.warning("No se pudo enviar SIGTERM al emulador: %s", exc)
            try:
                proc.kill()
            except Exception:
                pass
        return True

    def ensure_retroarch_configs(
        self, use_gl_fallback: bool = False, force_core_opts: bool = False
    ) -> Path:
        """Write retroarch_retrovault.cfg and hardware-adapted core option overrides."""
        self.paths.ensure_dirs()
        prof = self.active_profile(use_gl_fallback=use_gl_fallback)
        cfg_text = build_retroarch_cfg(
            self.paths,
            use_gl_fallback=use_gl_fallback,
            profile=prof,
        )
        atomic_write_text(self.paths.retroarch_cfg, cfg_text)

        core_opts_root = self.paths.data_dir / "config"
        for rel_path, content in build_retroarch_core_options(profile=prof).items():
            opt_path = core_opts_root / rel_path
            needs_dos_mouse_upgrade = (
                rel_path == "DOSBox-pure/DOSBox-pure.opt"
                and opt_path.exists()
                and "dosbox_pure_mouse_input" not in opt_path.read_text(encoding="utf-8", errors="ignore")
            )
            if force_core_opts or not opt_path.exists() or needs_dos_mouse_upgrade:
                atomic_write_text(opt_path, content)

        # Write built-in PS5 DualSense SDL2 autoconfigs so RetroArch never prints "not configured, using fallback"
        autoconfig_sdl2 = self.paths.data_dir / "autoconfig" / "sdl2"
        for dev_name in ("DualSense Wireless Controller", "PS5 Controller"):
            atomic_write_text(
                autoconfig_sdl2 / f"{dev_name}.cfg",
                build_dualsense_retroarch_autoconfig(dev_name),
            )
        if self.core_manager.os_type == OSType.LINUX:
            atomic_write_text(
                self.paths.data_dir / "retroarch_psp_override.cfg",
                build_psp_append_cfg(),
            )
        atomic_write_text(
            self.paths.data_dir / "retroarch_dos_override.cfg",
            build_dos_append_cfg(os_type=self.core_manager.os_type),
        )
        return self.paths.retroarch_cfg

    def ensure_dolphin_configs(self, sdl_device_name: str | None = None) -> Path:
        """Write Dolphin.ini, GFX.ini, GCPadNew.ini, WiimoteNew.ini, and Hotkeys.ini."""
        self.paths.ensure_dirs()
        prof = self.active_profile()
        device_name = (sdl_device_name or "PS5 Controller").strip() or "PS5 Controller"
        cfg_dir = self.paths.dolphin_config_dir

        files = {
            "Dolphin.ini": build_dolphin_ini(self.paths, profile=prof),
            "GFX.ini": build_dolphin_gfx_ini(profile=prof),
            "GCPadNew.ini": build_dolphin_gcpad_ini(device_name),
            "WiimoteNew.ini": build_dolphin_wiimote_ini(device_name),
            "Hotkeys.ini": build_dolphin_hotkeys_ini(device_name, os_type=self.core_manager.os_type),
        }
        for filename, content in files.items():
            atomic_write_text(cfg_dir / filename, content)
        return cfg_dir

    def ensure_pcsx2_configs(self) -> Path:
        """Write isolated PCSX2.ini adapted to the active hardware profile."""
        self.paths.ensure_dirs()
        prof = self.active_profile()
        (self.paths.pcsx2_dir / "memcards").mkdir(parents=True, exist_ok=True)
        (self.paths.pcsx2_dir / "sstates").mkdir(parents=True, exist_ok=True)
        ini_path = self.paths.pcsx2_config_dir / "PCSX2.ini"
        atomic_write_text(ini_path, build_pcsx2_ini(self.paths, profile=prof))
        return ini_path

    def ensure_xemu_configs(self, dvd_path: Path | None = None) -> Path:
        """Write isolated xemu.toml adapted to the active hardware profile."""
        self.paths.ensure_dirs()
        prof = self.active_profile()
        toml_path = self.paths.xemu_config_path
        atomic_write_text(
            toml_path,
            build_xemu_toml(
                self.paths,
                dvd_path=dvd_path,
                profile=prof,
                hardware_info=self.hardware_info,
            ),
        )
        return toml_path

    def build_launch_command(
        self,
        system: SystemConfig,
        rom_path: Path,
        core_path: Path | None = None,
    ) -> list[str]:
        """Build exact argument vector (shell-free, spaces-safe) for RetroArch, Dolphin, PCSX2, or xemu."""
        if not rom_path.is_file():
            raise LaunchError(f"El archivo ROM no existe en disco: {rom_path}")

        if system.backend == BackendType.XEMU:
            emu = self.core_manager.detect_xemu()
            if not emu.available:
                raise LaunchError(
                    "xemu Standalone no está instalado todavía. "
                    "Vuelve a pulsar Jugar para descargarlo automáticamente."
                )
            cmd = list(emu.command_prefix)
            if emu.is_flatpak:
                cmd = [
                    "flatpak",
                    "run",
                    f"--filesystem={self.paths.data_dir}",
                    "app.xemu.xemu",
                ]
            cmd.extend(
                [
                    "-full-screen",
                    "-config_path",
                    str(self.paths.xemu_config_path),
                    "-dvd_path",
                    str(rom_path),
                ]
            )
            return cmd

        if system.backend == BackendType.PCSX2:
            emu = self.core_manager.detect_pcsx2()
            if not emu.available:
                raise LaunchError(
                    "PCSX2 Standalone no está instalado todavía. "
                    "Vuelve a pulsar Jugar para descargarlo automáticamente."
                )
            cmd = list(emu.command_prefix)
            if emu.is_flatpak:
                cmd = [
                    "flatpak",
                    "run",
                    f"--filesystem={self.paths.data_dir}",
                    "net.pcsx2.PCSX2",
                ]
            cmd.extend(
                [
                    "-datapath",
                    str(self.paths.pcsx2_dir.parent),
                    "-batch",
                    "-fullscreen",
                    "-fastboot",
                    "--",
                    str(rom_path),
                ]
            )
            return cmd

        if system.backend == BackendType.DOLPHIN:
            emu = self.core_manager.detect_dolphin()
            if not emu.available:
                if self.core_manager.os_type in (OSType.WINDOWS, OSType.MACOS):
                    raise LaunchError(
                        "Dolphin Standalone no está instalado todavía. "
                        "Vuelve a pulsar Jugar para descargarlo automáticamente."
                    )
                raise LaunchError(
                    "Dolphin Standalone no está instalado en el sistema. "
                    "Ejecuta scripts/setup_ubuntu.sh o instala 'dolphin-emu' / Flatpak "
                    "org.DolphinEmu.dolphin-emu para jugar a GameCube y Wii."
                )
            cmd = list(emu.command_prefix)
            if emu.is_flatpak:
                # Ensure Flatpak Dolphin can access RetroVault's data directory and use native Wayland
                # (prevents XWayland 2x/4K fractional-scaling lag on Intel HD 4400)
                cmd = [
                    "flatpak",
                    "run",
                    f"--filesystem={self.paths.data_dir}",
                ]
                if os.environ.get("WAYLAND_DISPLAY"):
                    cmd.extend(["--socket=wayland", "--env=QT_QPA_PLATFORM=wayland"])
                cmd.append("org.DolphinEmu.dolphin-emu")
            prof = self.active_profile()
            if cmd and Path(cmd[0]).name == "dolphin-emu-nogui":
                # dolphin-emu-nogui runs directly in batch/fullscreen without -b
                cmd.extend(
                    [
                        "-u",
                        str(self.paths.dolphin_dir),
                        "-v",
                        prof.dolphin_gfx_backend,
                        "-e",
                        str(rom_path),
                    ]
                )
            else:
                # Omit -b (--batch) so the user can toggle fullscreen (Create+Triangle / Alt+Enter)
                # or stop emulation (Create+Circle / Esc) to access Dolphin's menu and resize,
                # while still launching directly into Fullscreen via Dolphin.ini (Fullscreen = True).
                cmd.extend(["-u", str(self.paths.dolphin_dir), "-e", str(rom_path)])
            return cmd

        # RetroArch backend
        if core_path is None:
            core_path = self.core_manager.resolve_installed_core(system)
        if core_path is None or not core_path.is_file():
            raise LaunchError(
                f"Falta el núcleo de emulación '{system.core}' para {system.name}."
            )
        if "dolphin_libretro" in core_path.name:
            raise LaunchError("Prohibido lanzar dolphin_libretro.so.")

        emu = self.core_manager.detect_retroarch()
        if not emu.available:
            raise LaunchError(
                "RetroArch no está instalado en el sistema. "
                "Ejecuta scripts/setup_ubuntu.sh o 'sudo apt install retroarch' para poder lanzar juegos."
            )

        cmd = list(emu.command_prefix)
        if emu.is_flatpak:
            cmd = [
                "flatpak",
                "run",
                f"--filesystem={self.paths.data_dir}",
                "org.libretro.RetroArch",
            ]
        cmd.extend(
            [
                "-L",
                str(core_path),
                "--config",
                str(self.paths.retroarch_cfg),
            ]
        )
        if system.id == "psp" and self.core_manager.os_type == OSType.LINUX:
            psp_override = self.paths.data_dir / "retroarch_psp_override.cfg"
            if psp_override.is_file():
                cmd.extend(["--appendconfig", str(psp_override)])
        elif system.id == "pc_dos":
            dos_override = self.paths.data_dir / "retroarch_dos_override.cfg"
            if dos_override.is_file():
                cmd.extend(["--appendconfig", str(dos_override)])
        cmd.append(str(rom_path))
        return cmd

    async def launch_game_async(
        self,
        game: GameEntry,
        system: SystemConfig,
        on_progress: ProgressCallback | None = None,
        cancel_token: CancelToken | None = None,
        on_before_launch: Callable[[], None] | None = None,
        on_after_exit: Callable[[], None] | None = None,
        sdl_device_name: str | None = None,
        use_gl_fallback: bool = False,
    ) -> LaunchResult:
        """Prepare core/BIOS/configs, perform Input Handoff, launch emulator, and restore UI."""
        if not game.local_path or not Path(game.local_path).is_file():
            raise LaunchError(f"La ROM de '{game.title}' no está descargada localmente.")

        rom_path = Path(game.local_path)

        # 1. Verify / auto-download BIOS if required
        await self.bios_manager.ensure_system_bios(
            system=system,
            on_progress=on_progress,
            cancel_token=cancel_token,
        )

        # 2. Ensure core & OpenGL-only hardware configs
        core_path: Path | None = None
        if system.backend == BackendType.RETROARCH:
            core_path = await self.core_manager.ensure_core(
                system=system,
                on_progress=on_progress,
                cancel_token=cancel_token,
            )
            self.ensure_retroarch_configs(use_gl_fallback=use_gl_fallback)
        elif system.backend == BackendType.PCSX2:
            await self.core_manager.ensure_core(
                system=system,
                on_progress=on_progress,
                cancel_token=cancel_token,
            )
            self.ensure_pcsx2_configs()
        elif system.backend == BackendType.XEMU:
            await self.core_manager.ensure_core(
                system=system,
                on_progress=on_progress,
                cancel_token=cancel_token,
            )
            await asyncio.to_thread(validate_or_prepare_xbox_xiso, rom_path)
            self.ensure_xemu_configs(dvd_path=rom_path)
        else:
            await self.core_manager.ensure_core(
                system=system,
                on_progress=on_progress,
                cancel_token=cancel_token,
            )
            self.ensure_dolphin_configs(sdl_device_name=sdl_device_name)

        cmd = self.build_launch_command(system=system, rom_path=rom_path, core_path=core_path)
        logger.info(
            "Lanzando emulador para '%s' (%s): %s",
            game.title,
            system.id,
            cmd,
            extra={"system_id": system.id, "game_id": game.id, "backend": system.backend.value},
        )

        env = os.environ.copy()
        # Never leak dummy SDL video driver to child RetroArch/Dolphin/PCSX2/xemu processes
        env.pop("SDL_VIDEODRIVER", None)
        env.pop("SDL_VIDEO_DRIVER", None)
        env.setdefault("SDL_VIDEO_MINIMIZE_ON_FOCUS_LOSS", "0")
        if self.core_manager.os_type == OSType.LINUX:
            env.setdefault("MESA_GLSL_CACHE_DISABLE", "false")
            if system.id in ("psp", "pc_dos") or system.backend == BackendType.DOLPHIN:
                env.setdefault("DISPLAY", ":0")
            if system.backend == BackendType.PCSX2:
                # Isolate PCSX2 config cleanly inside ~/.local/share/retrovault/pcsx2_xdg/PCSX2/
                env["XDG_CONFIG_HOME"] = str(self.paths.pcsx2_dir.parent)
                env.setdefault("APPIMAGE_EXTRACT_AND_RUN", "1")
            elif system.backend == BackendType.XEMU:
                env.setdefault("APPIMAGE_EXTRACT_AND_RUN", "1")
                # Offload NV2A OpenGL API marshalling to a Mesa worker thread;
                # xemu already sets SDL_HINT_VIDEO_DRIVER="wayland,x11" internally.
                env.setdefault("mesa_glthread", "true")

        # Ensure Windows Optimus/hybrid laptops run emulators on the dedicated GPU (e.g. NVIDIA MX110)
        if self.core_manager.os_type == OSType.WINDOWS and cmd:
            exe_candidate = Path(cmd[0])
            if exe_candidate.is_file():
                ensure_windows_high_perf_gpu(exe_candidate, self.hardware_info)

        # 3. Clean Input Handoff: pause DualSense SDL2 & hide window BEFORE spawning emulator
        if on_before_launch:
            on_before_launch()

        try:
            subproc_kwargs: dict[str, object] = {
                "stdout": asyncio.subprocess.PIPE,
                "stderr": asyncio.subprocess.PIPE,
                "env": env,
            }
            if os.name == "nt" and system.backend in (
                BackendType.XEMU,
                BackendType.PCSX2,
                BackendType.DOLPHIN,
            ):
                above_normal = getattr(subprocess, "ABOVE_NORMAL_PRIORITY_CLASS", 0)
                if above_normal:
                    subproc_kwargs["creationflags"] = above_normal

            proc = await asyncio.create_subprocess_exec(
                *cmd,
                **subproc_kwargs,  # type: ignore[arg-type]
            )
            self._active_process = proc
            _, stderr_bytes = await proc.communicate()
            stderr_text = stderr_bytes.decode("utf-8", errors="replace")[-1200:]
            rc = int(proc.returncode or 0)
            if rc != 0:
                logger.warning(
                    "El emulador terminó con código %d para '%s': %s",
                    rc,
                    game.title,
                    stderr_text,
                )
            return LaunchResult(command=cmd, return_code=rc, stderr_tail=stderr_text)
        finally:
            self._active_process = None
            # 4. Always restore window & resume DualSense SDL2 even if launch errors
            if on_after_exit:
                on_after_exit()
