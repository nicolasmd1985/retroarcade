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


@pytest.mark.asyncio
async def test_download_resumes_after_app_close_and_network_drop(tmp_path: Path) -> None:
    """Closing the app (preserve_partial=True) or losing network keeps .part and resumes via HTTP Range."""
    part1 = b"A" * 65536
    part2 = b"B" * 65536
    part3 = b"C" * 32768
    full_payload = part1 + part2 + part3
    total = len(full_payload)
    dest = tmp_path / "MetalGearSolid2.iso"
    part_path = tmp_path / f".{dest.name}.part"

    # Phase 1: Simulate app close after receiving part1 -> preserve_partial=True keeps .part
    token1 = CancelToken()

    class FirstChunkStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield part1
            token1.cancel(preserve_partial=True)
            yield part2

    def handler_close(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, stream=FirstChunkStream(), headers={"content-length": str(total)})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler_close)) as client:
        with pytest.raises(DownloadCancelledError):
            await download_file_async(
                url="https://roms.test/mgs2.iso",
                dest_path=dest,
                task_id="rom:mgs2",
                label="MGS2",
                cancel_token=token1,
                client=client,
            )

    assert not dest.exists()
    assert part_path.is_file() and part_path.read_bytes() == part1

    # Phase 2: Resume from part1, simulate mid-stream network error after part2 -> keeps part1+part2
    seen_ranges: list[str | None] = []

    class DropAfterPart2Stream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield part2
            raise httpx.ReadError("connection reset")

    def handler_drop(request: httpx.Request) -> httpx.Response:
        seen_ranges.append(request.headers.get("range"))
        start = len(part1)
        return httpx.Response(
            206,
            stream=DropAfterPart2Stream(),
            headers={
                "content-length": str(total - start),
                "content-range": f"bytes {start}-{total - 1}/{total}",
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler_drop)) as client:
        with pytest.raises(DownloadError, match="reanudar"):
            await download_file_async(
                url="https://roms.test/mgs2.iso",
                dest_path=dest,
                task_id="rom:mgs2",
                label="MGS2",
                client=client,
            )

    assert seen_ranges == [f"bytes={len(part1)}-"]
    assert part_path.is_file() and part_path.read_bytes() == part1 + part2

    # Phase 3: Final resume fetches only part3 -> atomic rename to exact full_payload!
    progress_events: list[DownloadProgress] = []

    def handler_finish(request: httpx.Request) -> httpx.Response:
        seen_ranges.append(request.headers.get("range"))
        start = len(part1) + len(part2)
        return httpx.Response(
            206,
            content=part3,
            headers={
                "content-length": str(len(part3)),
                "content-range": f"bytes {start}-{total - 1}/{total}",
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler_finish)) as client:
        out = await download_file_async(
            url="https://roms.test/mgs2.iso",
            dest_path=dest,
            task_id="rom:mgs2",
            label="MGS2",
            on_progress=progress_events.append,
            client=client,
        )

    assert out == dest
    assert dest.read_bytes() == full_payload
    assert not part_path.exists()
    assert seen_ranges[-1] == f"bytes={len(part1) + len(part2)}-"
    assert any(p.stage == "done" and p.downloaded_bytes == total for p in progress_events)


@pytest.mark.asyncio
async def test_download_resume_fallback_when_server_ignores_range_or_returns_416(tmp_path: Path) -> None:
    """If server replies 200 OK instead of 206, overwrite cleanly; if 416 matches full size, finalize."""
    payload = b"FULL_ROM_BYTES_123456" * 64
    dest1 = tmp_path / "NoRangeServer.sfc"
    part1 = tmp_path / f".{dest1.name}.part"
    part1.write_bytes(b"OLD_PARTIAL")

    def handler_200(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=payload, headers={"content-length": str(len(payload))})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler_200)) as client:
        out1 = await download_file_async(
            url="https://roms.test/nor.sfc",
            dest_path=dest1,
            task_id="rom:nor",
            label="NoRange",
            client=client,
        )
    assert out1.read_bytes() == payload

    # Already-complete .part receives 416 bytes */TOTAL -> promoted atomically without re-downloading
    dest2 = tmp_path / "AlreadyComplete.sfc"
    part2 = tmp_path / f".{dest2.name}.part"
    part2.write_bytes(payload)

    def handler_416(request: httpx.Request) -> httpx.Response:
        return httpx.Response(416, headers={"content-range": f"bytes */{len(payload)}"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler_416)) as client:
        out2 = await download_file_async(
            url="https://roms.test/done.sfc",
            dest_path=dest2,
            task_id="rom:done",
            label="AlreadyComplete",
            client=client,
        )
    assert out2.read_bytes() == payload
    assert not part2.exists()
