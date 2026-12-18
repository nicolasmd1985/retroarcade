"""Tests for async streaming downloader, clean cancellation, zip/7z extraction, and ZipSlip guard."""

from __future__ import annotations

import zipfile
from pathlib import Path

import httpx
import py7zr
import pytest

from retrovault.core.downloader import (
    CancelToken,
    DownloadCancelledError,
    DownloadError,
    download_file_async,
    extract_archive_safe,
)
from retrovault.data.models import DownloadProgress


@pytest.mark.asyncio
async def test_streaming_download_progress_and_atomic_write(tmp_path: Path) -> None:
    payload = b"RETROVAULT_ROM_DATA_" * 4096  # ~80 KB
    progress_events: list[DownloadProgress] = []

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=payload,
            headers={"content-length": str(len(payload))},
        )

    dest = tmp_path / "My Game (USA).nes"
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        out = await download_file_async(
            url="https://roms.test/game.nes",
            dest_path=dest,
            task_id="rom:1",
            label="My Game",
            on_progress=progress_events.append,
            client=client,
        )

    assert out == dest
    assert dest.read_bytes() == payload
    assert not (tmp_path / f".{dest.name}.part").exists()
    assert any(p.stage == "done" and p.percent == 100.0 for p in progress_events)


@pytest.mark.asyncio
async def test_download_cancellation_leaves_zero_corrupt_files(tmp_path: Path) -> None:
    token = CancelToken()
    dest = tmp_path / "LargeGame.rvz"

    class ChunkStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"A" * 65536
            token.cancel()
            yield b"B" * 65536

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, stream=ChunkStream(), headers={"content-length": "131072"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(DownloadCancelledError):
            await download_file_async(
                url="https://roms.test/large.rvz",
                dest_path=dest,
                task_id="rom:cancel",
                label="Large Game",
                cancel_token=token,
                client=client,
            )

    assert not dest.exists()
    assert not (tmp_path / f".{dest.name}.part").exists()


def test_extract_zip_7z_and_block_zipslip(tmp_path: Path) -> None:
    # 1. Valid multi-file ZIP (picks .cue over .bin per priority)
    zip_path = tmp_path / "ps1_game.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("track01.bin", b"\x00" * 2048)
        zf.writestr("game.cue", b'FILE "track01.bin" BINARY\n')

    extracted = extract_archive_safe(
        zip_path, tmp_path / "out_zip", preferred_extensions=(".chd", ".cue", ".bin")
    )
    assert extracted.name == "game.cue"
    assert extracted.is_file()
    assert not zip_path.exists()

    # 2. Valid 7z extraction
    src_rom = tmp_path / "homebrew.sfc"
    src_rom.write_bytes(b"SNES_ROM_PAYLOAD")
    sz_path = tmp_path / "homebrew.7z"
    with py7zr.SevenZipFile(sz_path, "w") as szf:
        szf.write(src_rom, arcname="homebrew.sfc")

    extracted_7z = extract_archive_safe(
        sz_path, tmp_path / "out_7z", preferred_extensions=(".sfc", ".smc")
    )
    assert extracted_7z.name == "homebrew.sfc"
    assert extracted_7z.read_bytes() == b"SNES_ROM_PAYLOAD"

    # 3. Malicious ZipSlip traversal MUST be blocked
    evil_zip = tmp_path / "evil.zip"
    with zipfile.ZipFile(evil_zip, "w") as zf:
        zf.writestr("../../escaped.txt", b"pwned")

    with pytest.raises(DownloadError, match="traversal"):
        extract_archive_safe(evil_zip, tmp_path / "safe_dir")
    assert not (tmp_path / "escaped.txt").exists()

    # 4. Strict extension check rejects wrong-console ROM inside zip (e.g. SNES .sfc in Wii zip)
    wrong_zip = tmp_path / "wrong_console.zip"
    with zipfile.ZipFile(wrong_zip, "w") as zf:
        zf.writestr("Super Mario All-Stars (SNES).sfc", b"SNES_BYTES")
    from retrovault.core.downloader import InvalidRomArchiveError

    with pytest.raises(InvalidRomArchiveError):
        extract_archive_safe(
            wrong_zip,
            tmp_path / "wii_out",
            preferred_extensions=(".rvz", ".wbfs", ".iso", ".zip"),
            strict_extensions=True,
        )
    assert not list((tmp_path / "wii_out").glob("*.sfc"))
