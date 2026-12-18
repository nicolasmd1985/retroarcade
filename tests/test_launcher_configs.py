"""Tests for Intel HD 4400 OpenGL-ONLY RetroArch/Dolphin config generation, safe argv, and Input Handoff."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from retrovault.core.core_manager import EmulatorBinary
from retrovault.core.launcher import HybridLauncher, build_retroarch_cfg
from retrovault.data.catalog_manager import CatalogManager
from retrovault.data.models import BackendType, GameEntry


def test_retroarch_config_forces_opengl_never_vulkan(launcher: HybridLauncher) -> None:
    cfg_path = launcher.ensure_retroarch_configs(use_gl_fallback=False)
    text = cfg_path.read_text(encoding="utf-8")

    # Strip comments when asserting "vulkan" is never configured as a value
    non_comment_lines = [ln for ln in text.splitlines() if not ln.strip().startswith("#")]
    joined = "\n".join(non_comment_lines).lower()
    assert "vulkan" not in joined

    assert 'video_driver = "glcore"' in text
    assert 'input_joypad_driver = "sdl2"' in text
    assert 'input_autodetect_enable = "true"' in text
    assert 'input_menu_toggle_gamepad_combo = "4"' in text
    assert 'input_menu_toggle_btn = "5"' in text
    assert 'input_menu_toggle_btn = "10"' not in text
    assert 'input_quit_gamepad_combo = "7"' in text
    assert 'input_exit_emulator = "escape"' in text

    # Verify fallback to classic OpenGL 'gl'
    launcher.ensure_retroarch_configs(use_gl_fallback=True)
    text_fb = cfg_path.read_text(encoding="utf-8")
    assert 'video_driver = "gl"' in text_fb
    assert "vulkan" not in "\n".join(
        ln for ln in text_fb.splitlines() if not ln.strip().startswith("#")
    ).lower()

    # Verify heavy 3D core options enforce 1x native resolution & OpenGL
    swan_opt = (launcher.paths.data_dir / "config" / "SwanStation" / "SwanStation.opt").read_text()
    assert 'swanstation_GPU_Renderer = "OpenGL"' in swan_opt
    assert 'swanstation_GPU_ResolutionScale = "1"' in swan_opt

    # Verify PSP X11/GLX override forces OpenGL (never Vulkan) to prevent Wayland EGL glewInit crash
    psp_override = (launcher.paths.data_dir / "retroarch_psp_override.cfg").read_text()
    assert 'video_driver = "gl"' in psp_override
    assert 'video_context_driver = "x"' in psp_override
    assert 'video_threaded = "false"' in psp_override
    assert "vulkan" not in "\n".join(
        ln for ln in psp_override.splitlines() if not ln.strip().startswith("#")
    ).lower()

    # Verify PC MS-DOS mouse + keyboard override enables Game Focus & disables Esc-to-quit
    dos_override = (launcher.paths.data_dir / "retroarch_dos_override.cfg").read_text()
    assert 'video_context_driver = "x"' in dos_override
    assert 'input_driver = "x"' in dos_override
    assert 'input_auto_game_focus = "1"' in dos_override
    assert 'input_exit_emulator = "nul"' in dos_override
    assert 'input_grab_mouse_toggle = "f11"' in dos_override

    dos_opt = (launcher.paths.data_dir / "config" / "DOSBox-pure" / "DOSBox-pure.opt").read_text()
    assert 'dosbox_pure_mouse_input = "true"' in dos_opt
    assert 'dosbox_pure_mouse_speed_factor = "1.0"' in dos_opt

    # Verify Ozone menu assets and DualSense human-readable button labels are configured
    assets_cfg = build_retroarch_cfg(
        launcher.paths,
        assets_dir=Path("/usr/share/libretro/assets"),
        info_dir=Path("/usr/share/libretro/info"),
    )
    assert 'assets_directory = "/usr/share/libretro/assets"' in assets_cfg
    assert 'libretro_info_path = "/usr/share/libretro/info"' in assets_cfg

    dualsense_cfg = (
        launcher.paths.data_dir / "autoconfig" / "sdl2" / "DualSense Wireless Controller.cfg"
    ).read_text(encoding="utf-8")
    assert 'input_b_btn_label = "Cross"' in dualsense_cfg
    assert 'input_a_btn_label = "Circle"' in dualsense_cfg
    assert 'input_y_btn_label = "Square"' in dualsense_cfg
    assert 'input_x_btn_label = "Triangle"' in dualsense_cfg
    assert 'input_menu_toggle_btn_label = "PS"' in dualsense_cfg


def test_dolphin_configs_opengl_hd4400_and_dualsense_profiles(launcher: HybridLauncher) -> None:
    cfg_dir = launcher.ensure_dolphin_configs(sdl_device_name="DualSense Wireless Controller")

    dolphin_ini = (cfg_dir / "Dolphin.ini").read_text(encoding="utf-8")
    gfx_ini = (cfg_dir / "GFX.ini").read_text(encoding="utf-8")
    gcpad_ini = (cfg_dir / "GCPadNew.ini").read_text(encoding="utf-8")
    wiimote_ini = (cfg_dir / "WiimoteNew.ini").read_text(encoding="utf-8")
    hotkeys_ini = (cfg_dir / "Hotkeys.ini").read_text(encoding="utf-8")

    # Strict NO-VULKAN check across every single Dolphin INI
    for name, content in [
        ("Dolphin.ini", dolphin_ini),
        ("GFX.ini", gfx_ini),
        ("GCPadNew.ini", gcpad_ini),
        ("WiimoteNew.ini", wiimote_ini),
        ("Hotkeys.ini", hotkeys_ini),
    ]:
        assert "vulkan" not in content.lower(), f"Vulkan detectado en {name}!"

    # Required Intel HD 4400 OpenGL, borderless fullscreen, CPU underclock & performance settings
    assert "GFXBackend = OGL" in dolphin_ini
    assert "CPUThread = True" in dolphin_ini
    assert "DSPHLE = True" in dolphin_ini
    assert "SkipIPL = True" in dolphin_ini
    assert "SyncGPU = False" in dolphin_ini
    assert "OverclockEnable = True" in dolphin_ini
    assert "Overclock = 0.60" in dolphin_ini
    assert "Fullscreen = True" in dolphin_ini
    assert "RenderToMain = False" in dolphin_ini
    assert "RenderWindowWidth = 1280" in dolphin_ini
    assert "RenderWindowHeight = 720" in dolphin_ini
    assert "RenderWindowAutoSize = False" in dolphin_ini
    assert "BackgroundInput = True" in dolphin_ini
    assert "HotkeysRequireFocus = False" in dolphin_ini
    assert "PauseOnFocusLost = False" in dolphin_ini
    assert "PermissionAsked = True" in dolphin_ini
    assert "Enabled = False" in dolphin_ini

    assert "GFXBackend = OGL" in gfx_ini
    assert "InternalResolution = 1" in gfx_ini
    assert "EFBScale = 2" not in gfx_ini
    assert "BorderlessFullscreen = True" in gfx_ini
    assert "BackendMultithreading = True" in gfx_ini
    assert "ShaderCompilationMode = 3" in gfx_ini
    assert "EnablePixelLighting = False" in gfx_ini
    assert "EFBAccessEnable = False" in gfx_ini
    assert "FastTextureSampling = True" in gfx_ini
    assert "EFBScaledCopy = False" in gfx_ini
    assert "EarlyXFBOutput = True" in gfx_ini
    assert "ForceTextureFiltering = 0" in gfx_ini
    assert "ForceFiltering =" not in gfx_ini
    assert "DisableCopyFilter = True" in gfx_ini
    # MaxAnisotropy must live under [Enhancements], not [Settings]
    enhancements_section = gfx_ini.split("[Enhancements]", 1)[1]
    assert "MaxAnisotropy = 0" in enhancements_section
    assert "MaxAnisotropy" not in gfx_ini.split("[Enhancements]", 1)[0]

    # DualSense GameCube analog triggers L2/R2
    assert "Device = SDL/0/DualSense Wireless Controller" in gcpad_ini
    assert "Triggers/L-Analog = `Trigger L`" in gcpad_ini
    assert "Triggers/R-Analog = `Trigger R`" in gcpad_ini

    # DualSense Wiimote Gyro IR pointer + R3 recenter + Shake + Nunchuk + ergonomic Mario B=Square/R2
    assert "Buttons/A = `Button S`" in wiimote_ini
    assert "Buttons/B = `Trigger R` | `Button W`" in wiimote_ini
    assert "Buttons/1 = `Button N`" in wiimote_ini
    assert "Buttons/2 = `Button E`" in wiimote_ini
    assert "IMUIR/Enabled = True" in wiimote_ini
    assert "IMUIR/Recenter = `Thumb R`" in wiimote_ini
    assert "IMUGyroscope/Pitch Up = `Gyro Pitch Up`" in wiimote_ini
    assert "Extension = Nunchuk" in wiimote_ini
    assert "Nunchuk/Stick/Up = `Left Y+`" in wiimote_ini
    assert "Shake/X = `Shoulder R`" in wiimote_ini

    # Create + Options exits straight back to RetroVault; PS button (Guide) pauses & exits fullscreen to access Dolphin menu
    assert "General/Exit = `Back` & `Start`" in hotkeys_ini
    assert "General/Stop = (`Back` & `Button E`)" in hotkeys_ini
    assert "General/Toggle Pause = `Guide` | (`Back` & `Button W`)" in hotkeys_ini
    assert "General/Toggle Fullscreen = `Guide` | (`Back` & `Button N`)" in hotkeys_ini
    assert "Buttons/Home = `Guide`" not in wiimote_ini


def test_pcsx2_config_opengl_hd4400_and_dualsense(
    launcher: HybridLauncher, catalog_manager: CatalogManager
) -> None:
    ps2 = catalog_manager.get_system("ps2")
    assert ps2 is not None
    assert ps2.backend == BackendType.PCSX2

    ini_path = launcher.ensure_pcsx2_configs()
    content = ini_path.read_text(encoding="utf-8")
    non_comment = "\n".join(
        ln for ln in content.splitlines() if not ln.strip().startswith("#")
    ).lower()
    assert "vulkan" not in non_comment
    assert "Renderer = 14" not in content
    assert "Renderer = 12" in content
    assert "upscale_multiplier = 1" in content
    assert "vuThread = true" in content
    assert "SetupWizardIncomplete = false" in content
    assert "Type = DualShock2" in content
    assert "OpenPauseMenu = SDL-0/Guide" in content
    assert "ShutdownVM = SDL-0/Back & SDL-0/Start" in content

    rom = launcher.paths.system_rom_dir("ps2") / "Dragon Ball Z - Budokai Tenkaichi 3 (USA).chd"
    rom.write_bytes(b"CHD_MOCK")
    fake_pcsx2 = EmulatorBinary(
        backend=BackendType.PCSX2,
        available=True,
        is_flatpak=False,
        command_prefix=("/opt/pcsx2/AppRun",),
        display_label="PCSX2",
    )
    with patch.object(launcher.core_manager, "detect_pcsx2", return_value=fake_pcsx2):
        cmd = launcher.build_launch_command(ps2, rom)
    assert cmd == [
        "/opt/pcsx2/AppRun",
        "-datapath",
        str(launcher.paths.pcsx2_dir.parent),
        "-batch",
        "-fullscreen",
        "-fastboot",
        "--",
        str(rom),
    ]


def test_xemu_config_opengl_hd4400_and_launch_command(
    launcher: HybridLauncher, catalog_manager: CatalogManager
) -> None:
    import tomllib

    xbox = catalog_manager.get_system("xbox")
    assert xbox is not None
    assert xbox.backend == BackendType.XEMU

    rom = launcher.paths.system_rom_dir("xbox") / "Halo - Combat Evolved (USA).xiso.iso"
    rom.write_bytes(b"XISO_MOCK")

    toml_path = launcher.ensure_xemu_configs(dvd_path=rom)
    content = toml_path.read_text(encoding="utf-8")
    non_comment = "\n".join(
        ln for ln in content.splitlines() if not ln.strip().startswith("#")
    ).lower()
    assert "vulkan" not in non_comment

    parsed = tomllib.loads(content)
    assert parsed["general"]["show_welcome"] is False
    assert parsed["general"]["skip_boot_anim"] is True
    assert parsed["input"]["auto_bind"] is True
    assert parsed["input"]["background_input_capture"] is True
    assert parsed["display"]["renderer"] == "OPENGL"
    assert parsed["display"]["quality"]["surface_scale"] == 1
    assert parsed["display"]["window"]["fullscreen_on_startup"] is True
    assert parsed["display"]["window"]["vsync"] is True
    assert parsed["audio"]["use_dsp"] is False
    assert parsed["audio"]["hrtf"] is False
    assert parsed["audio"]["vp"]["num_workers"] == 1
    assert parsed["perf"]["hard_fpu"] is True
    assert parsed["perf"]["cache_shaders"] is True
    assert parsed["sys"]["mem_limit"] == "64"
    assert parsed["sys"]["files"]["bootrom_path"].endswith("system/xbox/mcpx_1.0.bin")
    assert parsed["sys"]["files"]["flashrom_path"].endswith("system/xbox/Complex_4627v1.03.bin")
    assert parsed["sys"]["files"]["hdd_path"] == str(launcher.paths.xemu_hdd_path)
    assert parsed["sys"]["files"]["dvd_path"] == str(rom)

    fake_xemu = EmulatorBinary(
        backend=BackendType.XEMU,
        available=True,
        is_flatpak=False,
        command_prefix=("/opt/xemu/AppRun",),
        display_label="xemu",
    )
    with patch.object(launcher.core_manager, "detect_xemu", return_value=fake_xemu):
        cmd = launcher.build_launch_command(xbox, rom)
    assert cmd == [
        "/opt/xemu/AppRun",
        "-full-screen",
        "-config_path",
        str(launcher.paths.xemu_config_path),
        "-dvd_path",
        str(rom),
    ]


def test_command_building_handles_spaces_and_special_chars(
    launcher: HybridLauncher, catalog_manager: CatalogManager
) -> None:
    snes = catalog_manager.get_system("snes")
    gc = catalog_manager.get_system("gamecube")
    assert snes is not None and gc is not None

    # Create ROMs with spaces, quotes, parentheses
    snes_rom = launcher.paths.system_rom_dir("snes") / "Super Mario World (USA) 'Special Edition'.sfc"
    snes_rom.write_bytes(b"\x00" * 64)
    core_so = launcher.core_manager.core_path("snes9x_libretro")
    core_so.write_bytes(b"\x7fELF")

    gc_rom = launcher.paths.system_rom_dir("gamecube") / "Super Smash Bros. Melee (USA) [v1.02].rvz"
    gc_rom.write_bytes(b"\x00" * 64)

    mock_ra = EmulatorBinary(BackendType.RETROARCH, True, False, ("/usr/bin/retroarch",), "RA")
    mock_dolphin = EmulatorBinary(BackendType.DOLPHIN, True, False, ("/usr/bin/dolphin-emu",), "Dolphin")

    with (
        patch.object(launcher.core_manager, "detect_retroarch", return_value=mock_ra),
        patch.object(launcher.core_manager, "detect_dolphin", return_value=mock_dolphin),
    ):
        ra_cmd = launcher.build_launch_command(snes, snes_rom, core_path=core_so)
        assert ra_cmd == [
            "/usr/bin/retroarch",
            "-L",
            str(core_so),
            "--config",
            str(launcher.paths.retroarch_cfg),
            str(snes_rom),
        ]

        gc_cmd = launcher.build_launch_command(gc, gc_rom)
        assert gc_cmd == [
            "/usr/bin/dolphin-emu",
            "-u",
            str(launcher.paths.dolphin_dir),
            "-e",
            str(gc_rom),
        ]

    # Verify dolphin-emu-nogui omits -b and explicitly forces -v OGL
    mock_nogui = EmulatorBinary(
        BackendType.DOLPHIN, True, False, ("/usr/games/dolphin-emu-nogui",), "DolphinNoGUI"
    )
    with patch.object(launcher.core_manager, "detect_dolphin", return_value=mock_nogui):
        nogui_cmd = launcher.build_launch_command(gc, gc_rom)
        assert nogui_cmd == [
            "/usr/games/dolphin-emu-nogui",
            "-u",
            str(launcher.paths.dolphin_dir),
            "-v",
            "OGL",
            "-e",
            str(gc_rom),
        ]

    # Verify Flatpak Dolphin uses native Wayland when WAYLAND_DISPLAY is active
    mock_flatpak = EmulatorBinary(
        BackendType.DOLPHIN,
        True,
        True,
        ("flatpak", "run", "org.DolphinEmu.dolphin-emu"),
        "Dolphin Flatpak",
    )
    with (
        patch.object(launcher.core_manager, "detect_dolphin", return_value=mock_flatpak),
        patch.dict("os.environ", {"WAYLAND_DISPLAY": "wayland-0"}, clear=False),
    ):
        fp_cmd = launcher.build_launch_command(gc, gc_rom)
        assert fp_cmd == [
            "flatpak",
            "run",
            f"--filesystem={launcher.paths.data_dir}",
            "--socket=wayland",
            "--env=QT_QPA_PLATFORM=wayland",
            "org.DolphinEmu.dolphin-emu",
            "-u",
            str(launcher.paths.dolphin_dir),
            "-e",
            str(gc_rom),
        ]


@pytest.mark.asyncio
async def test_launch_input_handoff_order_even_on_nonzero_exit(
    launcher: HybridLauncher, catalog_manager: CatalogManager
) -> None:
    nes = catalog_manager.get_system("nes")
    assert nes is not None

    rom = launcher.paths.system_rom_dir("nes") / "Test Game (Space Name).nes"
    rom.write_bytes(b"NES\x1a" + b"\x00" * 32)
    core_so = launcher.core_manager.core_path("fceumm_libretro")
    core_so.write_bytes(b"\x7fELF")

    game = GameEntry(
        id=1,
        system_id="nes",
        title="Test Game",
        clean_title="test game",
        filename=rom.name,
        extension=".nes",
        source_id="test",
        download_url="",
        local_path=str(rom),
    )

    events: list[str] = []

    # Use /bin/true as mock emulator binary to execute a real subprocess cleanly
    mock_ra = EmulatorBinary(BackendType.RETROARCH, True, False, ("/usr/bin/env", "true"), "MockRA")
    with patch.object(launcher.core_manager, "detect_retroarch", return_value=mock_ra):
        res = await launcher.launch_game_async(
            game=game,
            system=nes,
            on_before_launch=lambda: events.append("before"),
            on_after_exit=lambda: events.append("after"),
        )

    assert res.return_code == 0
    assert events == ["before", "after"]


@pytest.mark.asyncio
async def test_offline_launch_cached_rom_succeeds_without_network(
    launcher: HybridLauncher, catalog_manager: CatalogManager
) -> None:
    """When ROM + core exist locally, launching must work 100% offline with zero HTTP calls."""
    import httpx

    snes = catalog_manager.get_system("snes")
    assert snes is not None

    rom = launcher.paths.system_rom_dir("snes") / "Offline Game (World).sfc"
    rom.write_bytes(b"\x00" * 128)
    core_so = launcher.core_manager.core_path("snes9x_libretro")
    core_so.write_bytes(b"\x7fELF")

    game = GameEntry(
        id=42,
        system_id="snes",
        title="Offline Game",
        clean_title="offline game",
        filename=rom.name,
        extension=".sfc",
        source_id="offline",
        download_url="https://unreachable.invalid/rom.sfc",
        local_path=str(rom),
    )

    mock_ra = EmulatorBinary(BackendType.RETROARCH, True, False, ("/usr/bin/env", "true"), "MockRA")
    with (
        patch.object(launcher.core_manager, "detect_retroarch", return_value=mock_ra),
        patch.object(
            httpx.AsyncClient,
            "get",
            side_effect=httpx.ConnectError("Offline!"),
        ),
    ):
        res = await launcher.launch_game_async(game=game, system=snes)
    assert res.return_code == 0


def test_validate_or_prepare_xbox_xiso_accepts_xiso_trims_redump_and_rejects_ps2(
    tmp_path: Path,
) -> None:
    from retrovault.core.launcher import (
        XBOX_XISO_MAGIC,
        XBOX_XISO_OFFSET,
        LaunchError,
        validate_or_prepare_xbox_xiso,
    )

    # 1. Valid xemu XISO (MICROSOFT*XBOX*MEDIA at 0x10000) passes untouched
    valid_xiso = tmp_path / "Halo.xiso.iso"
    valid_xiso.write_bytes(b"\x00" * XBOX_XISO_OFFSET + XBOX_XISO_MAGIC + b"GAME_DATA")
    assert validate_or_prepare_xbox_xiso(valid_xiso) == valid_xiso

    # 2. Redump full Xbox ISO (magic at redump_offset + 0x10000) is auto-trimmed into bootable XISO
    fake_redump_prefix = 0x20000  # small offset for fast unit test
    redump_iso = tmp_path / "Turok_Redump.iso"
    redump_iso.write_bytes(
        b"V" * fake_redump_prefix + b"\x00" * XBOX_XISO_OFFSET + XBOX_XISO_MAGIC + b"PAYLOAD"
    )
    validate_or_prepare_xbox_xiso(redump_iso, redump_offset=fake_redump_prefix)
    trimmed = redump_iso.read_bytes()
    assert trimmed[XBOX_XISO_OFFSET : XBOX_XISO_OFFSET + len(XBOX_XISO_MAGIC)] == XBOX_XISO_MAGIC
    assert trimmed.endswith(b"PAYLOAD")

    # 3. PlayStation 2 ISO (e.g. SLUS-20333 accidentally downloaded into xbox/) raises clear LaunchError
    ps2_iso = tmp_path / "TUROK_EVOLUTION.ISO"
    buf = bytearray(XBOX_XISO_OFFSET + 64)
    buf[0x8000:0x8018] = b"\x01CD001\x01\x00PLAYSTATION     "
    ps2_iso.write_bytes(bytes(buf))
    with pytest.raises(LaunchError, match="PlayStation"):
        validate_or_prepare_xbox_xiso(ps2_iso)
