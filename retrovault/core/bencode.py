"""Pure-Python bencode parser for .torrent file indexing and safe aria2c single-file downloads."""

from __future__ import annotations

import asyncio
import logging
import re
import shutil
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from retrovault.core.downloader import (
    CancelToken,
    DownloadCancelledError,
    DownloadError,
    ProgressCallback,
)
from retrovault.data.models import DownloadProgress

logger = logging.getLogger("retrovault.bencode")

_ARIA2_PCT_RE = re.compile(r"\((\d{1,3})%\)")
_ARIA2_DL_RE = re.compile(r"DL:(\d+(?:\.\d+)?)([KMG]?i?B)", re.IGNORECASE)
_UNIT_MULT = {
    "B": 1,
    "KB": 1024,
    "KIB": 1024,
    "MB": 1024**2,
    "MIB": 1024**2,
    "GB": 1024**3,
    "GIB": 1024**3,
}


class BencodeError(ValueError):
    """Raised when a .torrent file contains invalid bencode syntax."""


@dataclass(frozen=True)
class TorrentFileEntry:
    """Represents a single selectable file inside a .torrent (1-based index for aria2c)."""

    file_index: int  # 1-based for aria2c --select-file=<index>
    relative_path: str
    filename: str
    size_bytes: int


def bdecode(data: bytes) -> Any:
    """Decode a bencoded byte string into Python primitives (int, bytes, list, dict)."""
    if not data:
        raise BencodeError("Datos bencode vacíos.")
    value, next_pos = _decode_at(data, 0)
    if next_pos != len(data):
        logger.debug("Bytes residuales tras decodificar bencode (%d -> %d)", next_pos, len(data))
    return value


def _decode_at(data: bytes, idx: int) -> tuple[Any, int]:
    if idx >= len(data):
        raise BencodeError("Fin inesperado en flujo bencode.")
    token = data[idx : idx + 1]

    if token == b"i":
        end = data.find(b"e", idx + 1)
        if end == -1:
            raise BencodeError("Entero bencode sin terminador 'e'.")
        raw_num = data[idx + 1 : end]
        if not raw_num or (raw_num.startswith(b"0") and len(raw_num) > 1) or raw_num == b"-0":
            raise BencodeError(f"Entero bencode inválido: {raw_num!r}")
        try:
            return int(raw_num), end + 1
        except ValueError as exc:
            raise BencodeError(f"Entero bencode no numérico: {raw_num!r}") from exc

    if token == b"l":
        items: list[Any] = []
        pos = idx + 1
        while pos < len(data) and data[pos : pos + 1] != b"e":
            val, pos = _decode_at(data, pos)
            items.append(val)
        if pos >= len(data):
            raise BencodeError("Lista bencode sin terminador 'e'.")
        return items, pos + 1

    if token == b"d":
        mapping: dict[bytes, Any] = {}
        pos = idx + 1
        while pos < len(data) and data[pos : pos + 1] != b"e":
            key, pos = _decode_at(data, pos)
            if not isinstance(key, bytes):
                raise BencodeError("Las claves de diccionario bencode deben ser bytes.")
            val, pos = _decode_at(data, pos)
            mapping[key] = val
        if pos >= len(data):
            raise BencodeError("Diccionario bencode sin terminador 'e'.")
        return mapping, pos + 1

    if b"0" <= token <= b"9":
        colon = data.find(b":", idx)
        if colon == -1:
            raise BencodeError("Cadena bencode sin separador ':'.")
        try:
            length = int(data[idx:colon])
        except ValueError as exc:
            raise BencodeError("Longitud de cadena bencode inválida.") from exc
        if length < 0:
            raise BencodeError("Longitud de cadena bencode negativa.")
        start = colon + 1
        end = start + length
        if end > len(data):
            raise BencodeError("Cadena bencode truncada.")
        return data[start:end], end

    raise BencodeError(f"Token bencode inesperado en posición {idx}: {token!r}")


def bencode(value: Any) -> bytes:
    """Encode Python primitives (int, bytes/str, list, dict) to bencode bytes."""
    if isinstance(value, bool):
        raise BencodeError("Los booleanos no son un tipo bencode válido.")
    if isinstance(value, int):
        return f"i{value}e".encode("ascii")
    if isinstance(value, str):
        raw = value.encode("utf-8")
        return f"{len(raw)}:".encode("ascii") + raw
    if isinstance(value, (bytes, bytearray)):
        raw = bytes(value)
        return f"{len(raw)}:".encode("ascii") + raw
    if isinstance(value, (list, tuple)):
        return b"l" + b"".join(bencode(v) for v in value) + b"e"
    if isinstance(value, dict):
        items: list[tuple[bytes, Any]] = []
        for k, v in value.items():
            kb = k.encode("utf-8") if isinstance(k, str) else bytes(k)
            items.append((kb, v))
        items.sort(key=lambda kv: kv[0])
        return b"d" + b"".join(bencode(k) + bencode(v) for k, v in items) + b"e"
    raise BencodeError(f"Tipo no soportado para bencode: {type(value)}")


def _safe_decode_str(raw: bytes) -> str:
    return raw.decode("utf-8", errors="replace")


def parse_torrent_files(torrent_path: Path) -> list[TorrentFileEntry]:
    """Read file listing from a .torrent file without downloading any payload."""
    raw = torrent_path.read_bytes()
    meta = bdecode(raw)
    if not isinstance(meta, dict) or b"info" not in meta or not isinstance(meta[b"info"], dict):
        raise BencodeError(f"El archivo '{torrent_path.name}' no contiene una sección 'info' válida.")

    info: dict[bytes, Any] = meta[b"info"]
    root_name = _safe_decode_str(info.get(b"name.utf-8") or info.get(b"name") or b"")
    if not root_name:
        raise BencodeError(f"El archivo '{torrent_path.name}' no tiene nombre raíz en 'info'.")

    entries: list[TorrentFileEntry] = []
    if b"files" in info and isinstance(info[b"files"], list):
        for idx, file_dict in enumerate(info[b"files"], start=1):
            if not isinstance(file_dict, dict):
                continue
            path_parts_raw = file_dict.get(b"path.utf-8") or file_dict.get(b"path") or []
            if not isinstance(path_parts_raw, list) or not path_parts_raw:
                continue
            parts = [_safe_decode_str(p) for p in path_parts_raw if isinstance(p, bytes)]
            if any(part in ("..", "") or "/" in part or "\\" in part for part in parts):
                continue
            size_bytes = int(file_dict.get(b"length", 0) or 0)
            rel_path = "/".join([root_name] + parts)
            entries.append(
                TorrentFileEntry(
                    file_index=idx,
                    relative_path=rel_path,
                    filename=parts[-1],
                    size_bytes=size_bytes,
                )
            )
    else:
        size_bytes = int(info.get(b"length", 0) or 0)
        entries.append(
            TorrentFileEntry(
                file_index=1,
                relative_path=root_name,
                filename=Path(root_name).name,
                size_bytes=size_bytes,
            )
        )

    return entries


def detect_aria2c() -> str | None:
    """Return path to aria2c binary if installed on the system."""
    return shutil.which("aria2c")


def build_aria2c_select_command(
    aria2c_bin: str,
    torrent_path: Path,
    file_index: int,
    dest_dir: Path,
) -> list[str]:
    """Build safe argv list (no shell=True) for single-file selective BitTorrent download."""
    if file_index < 1:
        raise ValueError(f"Índice de archivo torrent inválido (debe ser >= 1): {file_index}")
    return [
        aria2c_bin,
        f"--select-file={file_index}",
        "--seed-time=0",
        "--bt-stop-timeout=90",
        "--summary-interval=1",
        "--file-allocation=none",
        "--allow-overwrite=true",
        "--console-log-level=notice",
        "-d",
        str(dest_dir),
        str(torrent_path),
    ]


async def download_from_torrent_async(
    torrent_path: Path,
    file_index: int,
    expected_filename: str,
    expected_size: int,
    dest_dir: Path,
    task_id: str,
    label: str,
    on_progress: ProgressCallback | None = None,
    cancel_token: CancelToken | None = None,
) -> Path:
    """Download a single selected file from a .torrent via aria2c with live progress and cancellation."""
    aria2c_bin = detect_aria2c()
    if not aria2c_bin:
        raise DownloadError(
            "Para descargar desde fuentes torrent_index necesitas instalar 'aria2' "
            "(ejecuta scripts/setup_ubuntu.sh o 'sudo apt install aria2')."
        )

    dest_dir.mkdir(parents=True, exist_ok=True)
    stage_dir = dest_dir / f".torrent_dl_{file_index}_{int(time.time())}"
    stage_dir.mkdir(parents=True, exist_ok=True)

    cmd = build_aria2c_select_command(aria2c_bin, torrent_path, file_index, stage_dir)
    logger.info("Descargando archivo selectivo #%d vía aria2c: %s", file_index, cmd)

    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )

    try:
        assert proc.stdout is not None
        while True:
            if cancel_token and cancel_token.is_cancelled:
                proc.terminate()
                try:
                    await asyncio.wait_for(proc.wait(), timeout=3.0)
                except asyncio.TimeoutError:
                    proc.kill()
                raise DownloadCancelledError("Descarga torrent cancelada por el usuario.")

            try:
                raw_line = await asyncio.wait_for(proc.stdout.readline(), timeout=0.25)
            except asyncio.TimeoutError:
                if proc.returncode is not None:
                    break
                continue

            if not raw_line:
                break

            line = raw_line.decode("utf-8", errors="replace").strip()
            pct_m = _ARIA2_PCT_RE.search(line)
            dl_m = _ARIA2_DL_RE.search(line)
            if on_progress and (pct_m or dl_m):
                pct = int(pct_m.group(1)) if pct_m else 0
                speed_bps = 0.0
                if dl_m:
                    speed_bps = float(dl_m.group(1)) * _UNIT_MULT.get(dl_m.group(2).upper(), 1)
                est_dl = int((expected_size * pct) / 100) if expected_size > 0 else 0
                on_progress(
                    DownloadProgress(
                        task_id=task_id,
                        label=label,
                        downloaded_bytes=est_dl,
                        total_bytes=expected_size,
                        speed_bps=speed_bps,
                        stage="downloading",
                    )
                )

        rc = await proc.wait()
        if cancel_token and cancel_token.is_cancelled:
            raise DownloadCancelledError("Descarga torrent cancelada por el usuario.")
        if rc != 0:
            raise DownloadError(
                f"aria2c finalizó con error (código {rc}) al descargar '{expected_filename}'. "
                "Es posible que el torrent no tenga seeds activos en este momento."
            )

        # Locate the downloaded file inside stage_dir (ignoring .aria2 control files)
        candidates = [
            p for p in stage_dir.rglob("*") if p.is_file() and not p.name.endswith(".aria2")
        ]
        if not candidates:
            raise DownloadError(f"aria2c finalizó pero no se encontró '{expected_filename}'.")

        exact = [p for p in candidates if p.name.lower() == expected_filename.lower()]
        chosen = exact[0] if exact else max(candidates, key=lambda p: p.stat().st_size)

        final_dest = dest_dir / chosen.name
        if final_dest.exists():
            final_dest.unlink()
        shutil.move(str(chosen), str(final_dest))
        return final_dest
    finally:
        shutil.rmtree(stage_dir, ignore_errors=True)
