"""Tests for cross-platform paths, Libretro URLs (Linux/Windows/macOS), and adaptive hardware profiles."""

from __future__ import annotations

import tomllib
from pathlib import Path

from retrovault.core.core_manager import CoreManager
from retrovault.core.hardware_profiler import (
    HardwareInfo,
    OSType,
    PerformanceTier,
    build_graphics_profile,
)
from retrovault.core.launcher import (
    build_dolphin_gfx_ini,
    build_dos_append_cfg,
    build_pcsx2_ini,
    build_retroarch_cfg,
    build_retroarch_core_options,
    build_xemu_toml,
)
from retrovault.paths import AppPaths


def test_cross_platform_default_data_paths() -> None:
    p_linux = AppPaths.default(platform_override="linux")
    p_win = AppPaths.default(platform_override="win32")
    p_mac = AppPaths.default(platform_override="darwin")

    assert p_linux.data_dir.name == "retrovault"
    assert p_win.data_dir.name == "RetroVault"
    assert "Application Support" in str(p_mac.data_dir) and p_mac.data_dir.name == "RetroVault"


def test_cross_platform_core_urls_and_extensions(app_paths: AppPaths) -> None:
    cm_linux = CoreManager(app_paths, os_type=OSType.LINUX, arch="x86_64")
    cm_win = CoreManager(app_paths, os_type=OSType.WINDOWS, arch="x86_64")
    cm_mac_arm = CoreManager(app_paths, os_type=OSType.MACOS, arch="arm64")
    cm_mac_x64 = CoreManager(app_paths, os_type=OSType.MACOS, arch="x86_64")

    assert cm_linux.core_path("snes9x_libretro").suffix == ".so"
    assert cm_win.core_path("snes9x_libretro").suffix == ".dll"
    assert cm_mac_arm.core_path("snes9x_libretro").suffix == ".dylib"

    assert (
        CoreManager.core_download_url("snes9x_libretro", OSType.LINUX, "x86_64")
        == "https://buildbot.libretro.com/nightly/linux/x86_64/latest/snes9x_libretro.so.zip"
    )
    assert (
        CoreManager.core_download_url("snes9x_libretro", OSType.WINDOWS, "x86_64")
        == "https://buildbot.libretro.com/nightly/windows/x86_64/latest/snes9x_libretro.dll.zip"
    )
    assert (
        CoreManager.core_download_url("snes9x_libretro", OSType.MACOS, "arm64")
        == "https://buildbot.libretro.com/nightly/apple/osx/arm64/latest/snes9x_libretro.dylib.zip"
    )
    assert (
        CoreManager.core_download_url("snes9x_libretro", OSType.MACOS, "x86_64")
        == "https://buildbot.libretro.com/nightly/apple/osx/x86_64/latest/snes9x_libretro.dylib.zip"
    )
    assert cm_mac_x64.core_path("dosbox_pure_libretro").name == "dosbox_pure_libretro.dylib"


def test_hardware_profiler_legacy_hd4400_never_enables_vulkan(app_paths: AppPaths) -> None:
    hd4400 = HardwareInfo(
        os_type=OSType.LINUX,
        arch="x86_64",
        cpu_name="Intel(R) Core(TM) i5-4210U CPU @ 1.70GHz",
        cpu_threads=4,
        ram_gb=16.0,
        gpu_name="Intel Corporation Haswell-ULT Integrated Graphics Controller",
        has_vulkan=True,  # Even if vulkan-loader exists, Haswell must NEVER use Vulkan
    )
    prof_auto = build_graphics_profile(hd4400, mode="auto")
    assert prof_auto.tier == PerformanceTier.LOW
    assert prof_auto.allow_vulkan is False
    assert prof_auto.internal_scale == 1
    assert prof_auto.retroarch_video_driver == "glcore"
    assert prof_auto.dolphin_gfx_backend == "OGL"
    assert prof_auto.pcsx2_renderer == 12
    assert prof_auto.xemu_renderer == "OPENGL"

    # Even if user manually overrides to 'high', Haswell safety guard blocks Vulkan
    prof_forced = build_graphics_profile(hd4400, mode="high")
    assert prof_forced.allow_vulkan is False
    assert prof_forced.retroarch_video_driver == "glcore"
    assert prof_forced.pcsx2_renderer == 12
    assert prof_forced.xemu_renderer == "OPENGL"


def test_hardware_profiler_windows_rtx_and_iris_xe(app_paths: AppPaths) -> None:
    win_rtx = HardwareInfo(
        os_type=OSType.WINDOWS,
        arch="x86_64",
        cpu_name="AMD Ryzen 7 7800X3D",
        cpu_threads=16,
        ram_gb=32.0,
        gpu_name="NVIDIA GeForce RTX 4070",
        has_vulkan=True,
    )
    prof_rtx = build_graphics_profile(win_rtx, mode="auto")
    assert prof_rtx.tier == PerformanceTier.HIGH
    assert prof_rtx.internal_scale == 3
    assert prof_rtx.retroarch_video_driver == "vulkan"
    assert prof_rtx.retroarch_audio_driver == "wasapi"
    assert prof_rtx.retroarch_input_driver == "dinput"
    assert prof_rtx.dolphin_gfx_backend == "Vulkan"
    assert prof_rtx.pcsx2_renderer == 14
    assert prof_rtx.xemu_renderer == "VULKAN"

    ra_cfg = build_retroarch_cfg(app_paths, profile=prof_rtx)
    assert 'video_driver = "vulkan"' in ra_cfg
    assert 'audio_driver = "wasapi"' in ra_cfg
    assert 'input_driver = "dinput"' in ra_cfg

    opts = build_retroarch_core_options(profile=prof_rtx)
    assert 'swanstation_GPU_Renderer = "Vulkan"' in opts["SwanStation/SwanStation.opt"]
    assert 'swanstation_GPU_ResolutionScale = "3"' in opts["SwanStation/SwanStation.opt"]
    assert 'ppsspp_internal_resolution = "1440x816"' in opts["PPSSPP/PPSSPP.opt"]

    gfx_ini = build_dolphin_gfx_ini(profile=prof_rtx)
    assert "GFXBackend = Vulkan" in gfx_ini
    assert "InternalResolution = 3" in gfx_ini

    pcsx2_ini = build_pcsx2_ini(app_paths, profile=prof_rtx)
    assert "Renderer = 14" in pcsx2_ini
    assert "upscale_multiplier = 3" in pcsx2_ini

    xemu_parsed = tomllib.loads(build_xemu_toml(app_paths, profile=prof_rtx))
    assert xemu_parsed["display"]["renderer"] == "VULKAN"
    assert xemu_parsed["display"]["quality"]["surface_scale"] == 3

    # DOS override on Windows must NOT force Linux X11 input driver
    dos_win = build_dos_append_cfg(OSType.WINDOWS)
    assert 'input_driver = "x"' not in dos_win
    assert 'input_auto_game_focus = "1"' in dos_win

    # Windows mid-range without Vulkan -> D3D11/D3D12
    win_xe = HardwareInfo(
        os_type=OSType.WINDOWS,
        arch="x86_64",
        cpu_name="Intel Core i5-1235U",
        cpu_threads=12,
        ram_gb=16.0,
        gpu_name="Intel(R) Iris(R) Xe Graphics",
        has_vulkan=False,
    )
    prof_xe = build_graphics_profile(win_xe, mode="auto")
    assert prof_xe.tier == PerformanceTier.MEDIUM
    assert prof_xe.internal_scale == 2
    assert prof_xe.retroarch_video_driver == "d3d11"
    assert prof_xe.dolphin_gfx_backend == "D3D"
    assert prof_xe.pcsx2_renderer == 13


def test_hardware_profiler_macos_apple_silicon(app_paths: AppPaths) -> None:
    mac_m1 = HardwareInfo(
        os_type=OSType.MACOS,
        arch="arm64",
        cpu_name="Apple M1",
        cpu_threads=8,
        ram_gb=16.0,
        gpu_name="Apple M1",
        has_vulkan=True,
        is_apple_silicon=True,
    )
    prof_m1 = build_graphics_profile(mac_m1, mode="auto")
    assert prof_m1.tier == PerformanceTier.MEDIUM
    assert prof_m1.internal_scale == 2
    assert prof_m1.retroarch_video_driver == "metal"
    assert prof_m1.retroarch_audio_driver == "coreaudio"
    assert prof_m1.retroarch_input_driver == "cocoa"
    assert prof_m1.dolphin_gfx_backend == "Metal"
    assert prof_m1.pcsx2_renderer == 17  # Metal

    mac_m3_max = HardwareInfo(
        os_type=OSType.MACOS,
        arch="arm64",
        cpu_name="Apple M3 Max",
        cpu_threads=16,
        ram_gb=64.0,
        gpu_name="Apple M3 Max",
        has_vulkan=True,
        is_apple_silicon=True,
    )
    prof_m3 = build_graphics_profile(mac_m3_max, mode="auto")
    assert prof_m3.tier == PerformanceTier.HIGH
    assert prof_m3.internal_scale == 3
    assert prof_m3.retroarch_video_driver == "metal"
    assert prof_m3.pcsx2_renderer == 17

    # Legacy/low-spec Intel MacBook Air should still use Metal (not deprecated slow OpenGL 4.1)
    mac_intel_air = HardwareInfo(
        os_type=OSType.MACOS,
        arch="x86_64",
        cpu_name="Intel(R) Core(TM) i5-8210Y",
        cpu_threads=4,
        ram_gb=8.0,
        gpu_name="Intel UHD Graphics 617",
        has_vulkan=True,
        is_apple_silicon=False,
    )
    prof_air = build_graphics_profile(mac_intel_air, mode="auto")
    assert prof_air.tier == PerformanceTier.LOW
    assert prof_air.internal_scale == 1
    assert prof_air.dolphin_gfx_backend == "Metal"
    assert prof_air.retroarch_video_driver == "metal"

    # Low-spec Windows laptop (e.g. HP Intel UHD/HD) should use Direct3D 11 in Dolphin (faster than OpenGL)
    win_hp_low = HardwareInfo(
        os_type=OSType.WINDOWS,
        arch="x86_64",
        cpu_name="Intel(R) Core(TM) i3-1005G1",
        cpu_threads=4,
        ram_gb=8.0,
        gpu_name="Intel(R) UHD Graphics 620",
        has_vulkan=False,
    )
    prof_win_low = build_graphics_profile(win_hp_low, mode="auto")
    assert prof_win_low.tier == PerformanceTier.LOW
    assert prof_win_low.internal_scale == 1
    assert prof_win_low.dolphin_gfx_backend == "D3D"
    assert prof_win_low.retroarch_video_driver == "d3d11"
    # Explicit GL fallback still forces OpenGL when requested
    prof_win_fb = build_graphics_profile(win_hp_low, mode="auto", use_gl_fallback=True)
    assert prof_win_fb.dolphin_gfx_backend == "OGL"

    # Dedicated NVIDIA GeForce MX110 (8 threads, 16 GB RAM) -> MEDIUM 2x (Dolphin/PCSX2 Vulkan), xemu OpenGL 1x
    win_mx110 = HardwareInfo(
        os_type=OSType.WINDOWS,
        arch="x86_64",
        cpu_name="Intel(R) Core(TM) i5-8250U",
        cpu_threads=8,
        ram_gb=16.0,
        gpu_name="NVIDIA GeForce MX110",
        has_vulkan=True,
    )
    prof_mx110 = build_graphics_profile(win_mx110, mode="auto")
    assert prof_mx110.tier == PerformanceTier.MEDIUM
    assert prof_mx110.internal_scale == 2
    assert prof_mx110.dolphin_gfx_backend == "Vulkan"
    assert prof_mx110.xemu_renderer == "OPENGL"

    xemu_mx110 = tomllib.loads(
        build_xemu_toml(app_paths, profile=prof_mx110, hardware_info=win_mx110)
    )
    assert xemu_mx110["display"]["renderer"] == "OPENGL"
    assert xemu_mx110["display"]["setup_nvidia_profile"] is True
    assert xemu_mx110["display"]["quality"]["surface_scale"] == 1
    assert xemu_mx110["audio"]["hrtf"] is False
    assert xemu_mx110["audio"]["use_dsp"] is False
    assert xemu_mx110["audio"]["vp"]["num_workers"] == 0
    assert xemu_mx110["perf"]["hard_fpu"] is True
    assert xemu_mx110["perf"]["cache_shaders"] is True


def test_windows_dolphin_nested_detection(app_paths: AppPaths) -> None:
    cm_win = CoreManager(app_paths, os_type=OSType.WINDOWS, arch="x86_64")
    nested_exe = app_paths.emulators_dir / "dolphin" / "Dolphin-x64" / "Dolphin.exe"
    nested_exe.parent.mkdir(parents=True, exist_ok=True)
    nested_exe.write_bytes(b"MZ_MOCK_DOLPHIN")

    detected = cm_win.detect_dolphin(refresh=True)
    assert detected.available is True
    assert detected.command_prefix == (str(nested_exe),)
