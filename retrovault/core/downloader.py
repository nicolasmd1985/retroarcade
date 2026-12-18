"""Async streaming HTTP downloader with atomic writes, cancellation, and safe extraction."""

from __future__ import annotations

import asyncio
import logging
import os
import re
import shutil
import subprocess
import threading
import time
import zipfile
from pathlib import Path
from typing import Callable

import httpx

try:
    import py7zr  # type: ignore[import-untyped]
except ImportError:  # Python 3.15+ on Windows without MSVC build tools
    py7zr = None  # type: ignore[assignment]

from retrovault.data.models import DownloadProgress

logger = logging.getLogger("retrovault.downloader")

ProgressCallback = Callable[[DownloadProgress], None]


class DownloadCancelledError(Exception):
    """Raised when a download or extraction is cancelled by the user."""


class DownloadError(Exception):
    """Raised when a download or archive extraction fails."""


class HttpAuthError(DownloadError):
    """Raised when a remote server (e.g. Internet Archive) responds with HTTP 401 or 403."""


class InvalidRomArchiveError(DownloadError):
    """Raised when an extracted archive contains no ROM matching the target console's extensions."""


_CONTENT_RANGE_RE = re.compile(r"^bytes\s+(\d+)-(\d+)/(\d+|\*)$", re.IGNORECASE)
_CONTENT_RANGE_416_RE = re.compile(r"^bytes\s+\*/(\d+)$", re.IGNORECASE)


class CancelToken:
    """Thread-safe cancellation token shared between UI and async download tasks."""

    def __init__(self) -> None:
        self._event = threading.Event()
        self._preserve_partial = False

    def cancel(self, *, preserve_partial: bool = False) -> None:
        if preserve_partial:
            self._preserve_partial = True
        self._event.set()

    @property
    def is_cancelled(self) -> bool:
        return self._event.is_set()

    @property
    def preserve_partial(self) -> bool:
        return self._preserve_partial


async def download_file_async(
    url: str,
    dest_path: Path,
    task_id: str,
    label: str,
    on_progress: ProgressCallback | None = None,
    cancel_token: CancelToken | None = None,
    client: httpx.AsyncClient | None = None,
    headers: dict[str, str] | None = None,
    cookies: httpx.Cookies | None = None,
    resume: bool = True,
) -> Path:
    """Stream-download a file to a temporary .part path with HTTP Range resume and atomic rename.

    - Explicit user cancel (`cancel_token.cancel()`) deletes the `.part` file cleanly.
    - Graceful pause/app-close (`cancel_token.cancel(preserve_partial=True)`) and mid-stream
      network drops keep the flushed `.part` file so the next attempt resumes via HTTP `Range`.
    """
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    part_path = dest_path.with_name(f".{dest_path.name}.part")
    existing_bytes = 0
    if resume and part_path.is_file():
        try:
            existing_bytes = part_path.stat().st_size
        except OSError:
            existing_bytes = 0
    else:
        part_path.unlink(missing_ok=True)

    base_headers = {"User-Agent": "RetroVault/1.1"}
    if headers:
        base_headers.update(headers)

    owns_client = client is None
    http_client = client or httpx.AsyncClient(
        timeout=httpx.Timeout(connect=15.0, read=60.0, write=30.0, pool=15.0),
        follow_redirects=True,
        cookies=cookies,
    )

    try:
        if cancel_token and cancel_token.is_cancelled:
            raise DownloadCancelledError("Descarga cancelada antes de iniciar.")

        downloaded = existing_bytes
        total_bytes = 0
        start_ts = time.monotonic()

        for _attempt in range(2):
            req_headers = dict(base_headers)
            if existing_bytes > 0:
                req_headers["Range"] = f"bytes={existing_bytes}-"

            async with http_client.stream("GET", url, headers=req_headers) as response:
                if response.status_code in (401, 403) and "archive.org" in url.lower():
                    raise HttpAuthError(
                        f"Internet Archive devolvió HTTP {response.status_code} para '{label}'. "
                        "Este ítem está restringido o requiere cookies válidas en Ajustes > Internet Archive."
                    )

                if response.status_code == 416 and existing_bytes > 0:
                    cr_416 = response.headers.get("content-range", "").strip()
                    m_416 = _CONTENT_RANGE_416_RE.match(cr_416)
                    if m_416 and int(m_416.group(1)) == existing_bytes:
                        downloaded = existing_bytes
                        total_bytes = existing_bytes
                        break
                    # Stale/oversized .part -> discard and retry cleanly from byte 0
                    part_path.unlink(missing_ok=True)
                    existing_bytes = 0
                    continue

                if response.status_code >= 400:
                    raise DownloadError(
                        f"El servidor respondió con error HTTP {response.status_code} al descargar {label}."
                    )

                resuming_stream = False
                if response.status_code == 206 and existing_bytes > 0:
                    cr_hdr = response.headers.get("content-range", "").strip()
                    m_cr = _CONTENT_RANGE_RE.match(cr_hdr)
                    if m_cr:
                        range_start = int(m_cr.group(1))
                        if range_start != existing_bytes:
                            part_path.unlink(missing_ok=True)
                            existing_bytes = 0
                            continue
                        total_str = m_cr.group(3)
                        if total_str.isdigit():
                            total_bytes = int(total_str)
                        else:
                            cl = int(response.headers.get("content-length") or 0)
                            total_bytes = (existing_bytes + cl) if cl > 0 else 0
                    else:
                        cl = int(response.headers.get("content-length") or 0)
                        total_bytes = (existing_bytes + cl) if cl > 0 else 0
                    resuming_stream = True
                else:
                    total_bytes = int(response.headers.get("content-length") or 0)

                open_mode = "ab" if resuming_stream else "wb"
                resume_offset = existing_bytes if resuming_stream else 0
                downloaded = resume_offset
                start_ts = time.monotonic()
                last_report = 0.0

                if resuming_stream and on_progress:
                    logger.info(
                        "Reanudando descarga de '%s' desde %d bytes...", label, resume_offset
                    )
                    on_progress(
                        DownloadProgress(
                            task_id=task_id,
                            label=label,
                            downloaded_bytes=downloaded,
                            total_bytes=total_bytes,
                            speed_bps=0.0,
                            stage="downloading",
                        )
                    )

                with open(part_path, open_mode) as handle:
                    try:
                        async for chunk in response.aiter_bytes(chunk_size=65536):
                            if cancel_token and cancel_token.is_cancelled:
                                raise DownloadCancelledError("Descarga cancelada por el usuario.")
                            if not chunk:
                                continue
                            handle.write(chunk)
                            downloaded += len(chunk)

                            now = time.monotonic()
                            if on_progress and (
                                now - last_report >= 0.08 or downloaded == total_bytes
                            ):
                                elapsed = max(now - start_ts, 0.001)
                                session_bytes = max(downloaded - resume_offset, 0)
                                on_progress(
                                    DownloadProgress(
                                        task_id=task_id,
                                        label=label,
                                        downloaded_bytes=downloaded,
                                        total_bytes=total_bytes,
                                        speed_bps=session_bytes / elapsed,
                                        stage="downloading",
                                    )
                                )
                                last_report = now
                    finally:
                        handle.flush()
                        os.fsync(handle.fileno())
                break

        if cancel_token and cancel_token.is_cancelled:
            raise DownloadCancelledError("Descarga cancelada por el usuario.")

        if downloaded == 0:
            raise DownloadError(f"El archivo descargado para {label} está vacío (0 bytes).")

        # Guard against HTML login/error pages masquerading as .zip or .7z archives
        if dest_path.suffix.lower() == ".zip":
            with open(part_path, "rb") as check_f:
                magic = check_f.read(4)
            if not magic.startswith(b"PK"):
                raise DownloadError(
                    f"El archivo descargado para {label} no es un ZIP válido (el servidor devolvió contenido no binario)."
                )

        os.replace(part_path, dest_path)

        if on_progress:
            elapsed = max(time.monotonic() - start_ts, 0.001)
            on_progress(
                DownloadProgress(
                    task_id=task_id,
                    label=label,
                    downloaded_bytes=downloaded,
                    total_bytes=total_bytes or downloaded,
                    speed_bps=downloaded / elapsed,
                    stage="done",
                )
            )
        return dest_path

    except DownloadCancelledError:
        keep = bool(
            resume
            and cancel_token is not None
            and cancel_token.preserve_partial
            and part_path.is_file()
            and part_path.stat().st_size > 0
        )
        if not keep:
            part_path.unlink(missing_ok=True)
        if on_progress:
            on_progress(
                DownloadProgress(
                    task_id=task_id,
                    label=label,
                    downloaded_bytes=part_path.stat().st_size if keep else 0,
                    total_bytes=0,
                    speed_bps=0.0,
                    stage="cancelled",
                )
            )
        raise
    except httpx.TimeoutException as exc:
        keep = bool(resume and part_path.is_file() and part_path.stat().st_size > 0)
        if not keep:
            part_path.unlink(missing_ok=True)
        suffix = " El progreso parcial se guardó para reanudar." if keep else ""
        raise DownloadError(
            f"Tiempo de espera agotado al descargar {label}. Comprueba tu conexión a internet.{suffix}"
        ) from exc
    except httpx.HTTPError as exc:
        keep = bool(resume and part_path.is_file() and part_path.stat().st_size > 0)
        if not keep:
            part_path.unlink(missing_ok=True)
        suffix = " El progreso parcial se guardó para reanudar." if keep else ""
        raise DownloadError(
            f"Error de red al descargar {label}: {exc}.{suffix}"
        ) from exc
    except Exception:
        part_path.unlink(missing_ok=True)
        raise
    finally:
        if owns_client:
            await http_client.aclose()


def _validate_archive_member(dest_dir: Path, member_name: str) -> Path:
    """Prevent ZipSlip / directory traversal attacks during extraction."""
    if member_name.startswith("/") or member_name.startswith("\\"):
        raise DownloadError(f"Ruta insegura detectada en archivo comprimido: {member_name}")
    dest_resolved = dest_dir.resolve()
    target = (dest_dir / member_name).resolve()
    try:
        target.relative_to(dest_resolved)
    except ValueError as exc:
        raise DownloadError(
            f"Intento de traversal de directorio bloqueado al extraer: {member_name}"
        ) from exc
    return target


def find_7z_binary() -> str | None:
    """Locate system 7-Zip CLI binary across Linux, Windows, and macOS."""
    for name in ("7z", "7za", "7zz"):
        found = shutil.which(name)
        if found:
            return found
    for candidate in (
        Path(r"C:\Program Files\7-Zip\7z.exe"),
        Path(r"C:\Program Files (x86)\7-Zip\7z.exe"),
        Path("/opt/homebrew/bin/7z"),
        Path("/usr/local/bin/7z"),
    ):
        if candidate.is_file():
            return str(candidate)
    return None


def extract_7z_archive(archive_path: Path, target_dir: Path) -> None:
    """Extract a .7z archive using py7zr or system 7-Zip CLI fallback with ZipSlip protection."""
    target_dir.mkdir(parents=True, exist_ok=True)
    if py7zr is not None:
        with py7zr.SevenZipFile(archive_path, mode="r") as szf:
            for member_name in szf.getnames():
                _validate_archive_member(target_dir, member_name)
            szf.extractall(path=target_dir)
        return

    seven_zip = find_7z_binary()
    if not seven_zip:
        raise DownloadError(
            "Para extraer archivos .7z instala 7-Zip (winget install 7zip.7zip) o usa Python 3.12/3.13 con py7zr."
        )
    res = subprocess.run(
        [seven_zip, "x", "-y", f"-o{target_dir}", str(archive_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    if res.returncode != 0:
        raise DownloadError(f"7-Zip falló al extraer '{archive_path.name}': {res.stderr.strip()[:200]}")
    resolved_root = target_dir.resolve()
    for p in target_dir.rglob("*"):
        if not p.resolve().is_relative_to(resolved_root):
            raise DownloadError(f"Ruta insegura detectada en '{archive_path.name}'.")


def extract_archive_safe(
    archive_path: Path,
    dest_dir: Path,
    preferred_extensions: tuple[str, ...] = (),
    remove_archive: bool = True,
    strict_extensions: bool = False,
) -> Path:
    """Safely extract a .zip or .7z archive and return the primary launchable file.

    Guards against path traversal, cleans up partial extractions on failure, and picks
    the highest-priority extracted ROM file according to preferred_extensions.
    """
    suffix = archive_path.suffix.lower()
    if suffix not in (".zip", ".7z"):
        return archive_path

    dest_dir.mkdir(parents=True, exist_ok=True)
    extracted_files: list[Path] = []
    staging_dir = dest_dir / f".extract_{archive_path.stem}_{os.getpid()}"
    if staging_dir.exists():
        shutil.rmtree(staging_dir, ignore_errors=True)
    staging_dir.mkdir(parents=True, exist_ok=True)

    try:
        if suffix == ".zip":
            try:
                with zipfile.ZipFile(archive_path, "r") as zf:
                    for info in zf.infolist():
                        if info.is_dir():
                            continue
                        target = _validate_archive_member(staging_dir, info.filename)
                        target.parent.mkdir(parents=True, exist_ok=True)
                        with zf.open(info, "r") as src, open(target, "wb") as dst:
                            shutil.copyfileobj(src, dst, length=1024 * 1024)
                        extracted_files.append(target)
            except zipfile.BadZipFile as exc:
                raise DownloadError(
                    f"El archivo ZIP '{archive_path.name}' está corrupto o incompleto."
                ) from exc

        elif suffix == ".7z":
            try:
                extract_7z_archive(archive_path, staging_dir)
                for p in staging_dir.rglob("*"):
                    if p.is_file():
                        extracted_files.append(p)
            except Exception as exc:
                if isinstance(exc, DownloadError):
                    raise
                raise DownloadError(
                    f"El archivo 7z '{archive_path.name}' está corrupto o no se pudo extraer: {exc}"
                ) from exc

        if not extracted_files:
            raise DownloadError(f"El archivo comprimido '{archive_path.name}' no contiene archivos.")

        # Move extracted files into dest_dir (flat if single file, subfolder if multi-file set)
        final_files: list[Path] = []
        if len(extracted_files) == 1:
            src_file = extracted_files[0]
            dst_file = dest_dir / src_file.name
            if dst_file.exists():
                dst_file.unlink()
            shutil.move(str(src_file), str(dst_file))
            final_files.append(dst_file)
        else:
            bundle_dir = dest_dir / archive_path.stem
            if bundle_dir.exists():
                shutil.rmtree(bundle_dir)
            shutil.move(str(staging_dir), str(bundle_dir))
            final_files = [p for p in bundle_dir.rglob("*") if p.is_file()]

        # Select primary file according to extension priority (ignoring .zip/.7z in priority)
        rom_exts = [e.lower() for e in preferred_extensions if e.lower() not in (".zip", ".7z")]

        def rank_file(path: Path) -> tuple[int, int]:
            ext = path.suffix.lower()
            try:
                idx = rom_exts.index(ext)
            except ValueError:
                idx = len(rom_exts) + 50
            # Tie-breaker: larger file first (helps pick main image over readme.txt)
            return (idx, -path.stat().st_size)

        final_files.sort(key=rank_file)
        primary = final_files[0]

        if strict_extensions and rom_exts and primary.suffix.lower() not in rom_exts:
            # Archive contained files for a different console (e.g. SNES .sfc inside a Wii search result)
            for f in final_files:
                f.unlink(missing_ok=True)
            if len(final_files) > 1:
                bundle_dir = dest_dir / archive_path.stem
                if bundle_dir.is_dir():
                    shutil.rmtree(bundle_dir, ignore_errors=True)
            if remove_archive:
                archive_path.unlink(missing_ok=True)
            raise InvalidRomArchiveError(
                f"El archivo '{archive_path.name}' contiene '{primary.name}' ({primary.suffix}), "
                f"que no corresponde a esta consola (se esperaba: {', '.join(rom_exts[:4])})."
            )

        if remove_archive:
            archive_path.unlink(missing_ok=True)
        return primary
    finally:
        if staging_dir.exists():
            shutil.rmtree(staging_dir, ignore_errors=True)


async def extract_archive_async(
    archive_path: Path,
    dest_dir: Path,
    preferred_extensions: tuple[str, ...] = (),
    remove_archive: bool = True,
    strict_extensions: bool = False,
) -> Path:
    """Run archive extraction in a worker thread so Qt UI never blocks."""
    return await asyncio.to_thread(
        extract_archive_safe,
        archive_path,
        dest_dir,
        preferred_extensions,
        remove_archive,
        strict_extensions,
    )
