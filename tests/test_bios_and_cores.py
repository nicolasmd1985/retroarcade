"""Tests for BIOS MD5 verification, automatic BIOS/Core download, and Dolphin detection."""

from __future__ import annotations

import hashlib
import io
import zipfile
from pathlib import Path

import httpx
import pytest

from retrovault.core.bios_manager import BiosManager, compute_md5
from retrovault.core.core_manager import CoreManager
from retrovault.core.downloader import DownloadError
from retrovault.data.catalog_manager import CatalogManager
from retrovault.data.models import BiosHealthState, BiosSpec


def test_bios_md5_verification_states(
    bios_manager: BiosManager, catalog_manager: CatalogManager
) -> None:
    ps1 = catalog_manager.get_system("ps1")
    dc = catalog_manager.get_system("dreamcast")
    assert ps1 is not None and dc is not None

    # Initially missing
    results = bios_manager.check_system_bios(ps1)
    by_name = {r.spec.filename: r for r in results}
    assert by_name["scph5501.bin"].state == BiosHealthState.MISSING
    assert by_name["scph5500.bin"].state == BiosHealthState.OPTIONAL_MISSING

    # Write wrong data -> INVALID_MD5
    bad_path = bios_manager.bios_target_path(by_name["scph5501.bin"].spec)
    bad_path.write_bytes(b"corrupt bios data")
    check_bad = bios_manager.check_bios(by_name["scph5501.bin"].spec)
    assert check_bad.state == BiosHealthState.INVALID_MD5
    assert check_bad.actual_md5 == hashlib.md5(b"corrupt bios data").hexdigest()

    # Test custom spec with matching MD5 and subdir sync (Flycast dc/dc_boot.bin)
    payload = b"valid_dc_boot_payload"
    valid_md5 = hashlib.md5(payload).hexdigest()
    dc_spec = BiosSpec(filename="dc_boot.bin", md5=valid_md5, required=True, subdir="dc")
    # Place in root system_dir -> BiosManager should verify & sync into system/dc/dc_boot.bin
    root_bios = bios_manager.paths.system_dir / "dc_boot.bin"
    root_bios.write_bytes(payload)
    res_dc = bios_manager.check_bios(dc_spec)
    assert res_dc.state == BiosHealthState.OK
    assert (bios_manager.paths.system_dir / "dc" / "dc_boot.bin").is_file()

    # NDS firmware.bin is user-mutable flash (unique MAC/nickname per console): valid 256 KB dump passes,
    # while corrupt/wrong-size file is strictly rejected!
    nds = catalog_manager.get_system("nds")
    assert nds is not None
    fw_spec = next(b for b in nds.bios if b.filename == "firmware.bin")
    fw_path = bios_manager.bios_target_path(fw_spec)
    fw_path.write_bytes(b"corrupt_small_file")
    assert bios_manager.check_bios(fw_spec).state == BiosHealthState.INVALID_MD5
    fw_path.write_bytes(b"\x00" * 262144)
    assert bios_manager.check_bios(fw_spec).state == BiosHealthState.OK

    # Sega CD requires all 3 regional BIOS (U/E/J) and accepts official Libretro alt_md5 revisions
    segacd = catalog_manager.get_system("segacd")
    assert segacd is not None
    scd_by_name = {b.filename: b for b in segacd.bios}
    assert scd_by_name["bios_CD_U.bin"].required is True
    assert scd_by_name["bios_CD_E.bin"].required is True
    assert scd_by_name["bios_CD_J.bin"].required is True
    assert scd_by_name["bios_CD_U.bin"].is_valid_file("854b9150240a198070150e4566ae1290", 131072)
    assert scd_by_name["bios_CD_J.bin"].is_valid_file("bdeb4c47da613946d422d97d98b21cda", 131072)

    # Dreamcast dc_flash.bin is mutable 128 KB flash
    dc_flash_spec = next(b for b in dc.bios if b.filename == "dc_flash.bin")
    assert dc_flash_spec.is_valid_file("9338b10ee6f13fbc8bfcd6276e156fad", 131072)
    assert not dc_flash_spec.is_valid_file("badmd5", 1024)


@pytest.mark.asyncio
async def test_bios_auto_download_valid_and_reject_bad_md5(
    bios_manager: BiosManager,
) -> None:
    good_bytes = b"authentic_bios_content_12345"
    good_md5 = hashlib.md5(good_bytes).hexdigest()
    spec = BiosSpec(filename="test_bios.bin", md5=good_md5, required=True)

    # Configure a mock http_index BIOS source
    bios_manager.source_manager.save_raw_json(
        """{
          "version": "1.0",
          "bios_sources": [
            {"id": "mock_bios", "type": "http_index", "url": "https://bios.test/files/", "enabled": true}
          ],
          "sources": []
        }"""
    )

    def handler_good(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/files/"):
            return httpx.Response(200, text='<a href="test_bios.bin">test_bios.bin</a>')
        if request.url.path.endswith("test_bios.bin"):
            return httpx.Response(200, content=good_bytes, headers={"content-length": str(len(good_bytes))})
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler_good)) as client:
        res = await bios_manager.download_and_verify_bios(spec, client=client)
        assert res.state == BiosHealthState.OK
        assert res.path.is_file()
        assert compute_md5(res.path) == good_md5

    # Now test corrupt MD5 rejection
    res.path.unlink()

    def handler_corrupt(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/files/"):
            return httpx.Response(200, text='<a href="test_bios.bin">test_bios.bin</a>')
        return httpx.Response(200, content=b"tampered_bytes")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler_corrupt)) as client:
        with pytest.raises(DownloadError, match="MD5 inválido"):
            await bios_manager.download_and_verify_bios(spec, client=client)
    assert not res.path.exists()


@pytest.mark.asyncio
async def test_core_download_and_fallback(
    core_manager: CoreManager, catalog_manager: CatalogManager
) -> None:
    ps1 = catalog_manager.get_system("ps1")
    gc = catalog_manager.get_system("gamecube")
    assert ps1 is not None and gc is not None

    assert core_manager.core_download_url("snes9x_libretro") == (
        "https://buildbot.libretro.com/nightly/linux/x86_64/latest/snes9x_libretro.so.zip"
    )

    # GameCube uses Dolphin Standalone (no libretro core)
    assert await core_manager.ensure_core(gc) is None

    # Mock primary core (swanstation) returning 404 -> fallback core (pcsx_rearmed) succeeds!
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("pcsx_rearmed_libretro.so", b"\x7fELFmock_so_binary")
    zip_bytes = buf.getvalue()

    def core_handler(request: httpx.Request) -> httpx.Response:
        if "swanstation_libretro.so.zip" in str(request.url):
            return httpx.Response(404)
        if "pcsx_rearmed_libretro.so.zip" in str(request.url):
            return httpx.Response(
                200, content=zip_bytes, headers={"content-length": str(len(zip_bytes))}
            )
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(core_handler)) as client:
        core_path = await core_manager.ensure_core(ps1, client=client)
        assert core_path is not None
        assert core_path.name == "pcsx_rearmed_libretro.so"
        assert core_path.is_file()


@pytest.mark.asyncio
async def test_core_download_cancellation_does_not_try_fallback(
    core_manager: CoreManager, catalog_manager: CatalogManager
) -> None:
    from retrovault.core.downloader import CancelToken, DownloadCancelledError

    ps1 = catalog_manager.get_system("ps1")
    assert ps1 is not None
    token = CancelToken()
    token.cancel()
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(200, content=b"data")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(DownloadCancelledError):
            await core_manager.ensure_core(ps1, cancel_token=token, client=client)
    assert calls == []


def test_clear_elf_execstack_clears_pf_x_for_glibc241(tmp_path: Path) -> None:
    import struct
    from retrovault.core.core_manager import clear_elf_execstack

    # Build minimal valid ELF64 LE header with 1 PT_GNU_STACK program header marked RWE (7)
    elf = bytearray(64 + 56)
    elf[0:4] = b"\x7fELF"
    elf[4] = 2  # ELFCLASS64
    elf[5] = 1  # ELFDATA2LSB
    struct.pack_into("<Q", elf, 32, 64)  # e_phoff = 64
    struct.pack_into("<HH", elf, 54, 56, 1)  # e_phentsize = 56, e_phnum = 1
    struct.pack_into("<II", elf, 64, 0x6474E551, 7)  # PT_GNU_STACK, PF_R|PF_W|PF_X

    so_file = tmp_path / "melonds_libretro.so"
    so_file.write_bytes(elf)

    assert clear_elf_execstack(so_file) is True
    _, patched_flags = struct.unpack_from("<II", so_file.read_bytes(), 64)
    assert patched_flags == 6  # PF_R | PF_W (PF_X cleared!)
    # Second run is a no-op
    assert clear_elf_execstack(so_file) is False


@pytest.mark.asyncio
async def test_managed_xemu_auto_upgrades_and_falls_back_offline(app_paths: AppPaths) -> None:
    import io
    import zipfile
    from retrovault.core.core_manager import MANAGED_VERSION_FILE, XEMU_VERSION
    from retrovault.core.hardware_profiler import OSType

    cm_win = CoreManager(app_paths, os_type=OSType.WINDOWS, arch="x86_64")
    xemu_dir = app_paths.emulators_dir / "xemu"
    xemu_dir.mkdir(parents=True, exist_ok=True)
    old_exe = xemu_dir / "xemu.exe"
    old_exe.write_bytes(b"OLD_08139")
    (xemu_dir / MANAGED_VERSION_FILE).write_text("0.8.139\n", encoding="utf-8")

    # 1. Offline failure must preserve the existing local binary instead of crashing
    def offline_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("Offline")

    async with httpx.AsyncClient(transport=httpx.MockTransport(offline_handler)) as client:
        res_offline = await cm_win.ensure_xemu_binary(client=client)
        assert res_offline.available is True
        assert old_exe.read_bytes() == b"OLD_08139"

    # 2. Online upgrade replaces outdated xemu.exe cleanly and writes the new version stamp
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("xemu.exe", b"NEW_08140_BINARY")
    zip_bytes = buf.getvalue()

    download_urls: list[str] = []

    def upgrade_handler(request: httpx.Request) -> httpx.Response:
        download_urls.append(str(request.url))
        return httpx.Response(
            200,
            content=zip_bytes,
            headers={"content-length": str(len(zip_bytes))},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(upgrade_handler)) as client:
        res_new = await cm_win.ensure_xemu_binary(client=client)
        assert res_new.available is True
        assert len(download_urls) == 1 and XEMU_VERSION in download_urls[0]
        assert (xemu_dir / "xemu.exe").read_bytes() == b"NEW_08140_BINARY"
        assert (xemu_dir / MANAGED_VERSION_FILE).read_text(encoding="utf-8").strip() == XEMU_VERSION

        # 3. Calling ensure_xemu_binary again when already up to date performs zero HTTP downloads
        res_again = await cm_win.ensure_xemu_binary(client=client)
        assert res_again.available is True
        assert len(download_urls) == 1
