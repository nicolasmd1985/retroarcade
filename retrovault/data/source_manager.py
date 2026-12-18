"""Source configuration loader and real HTTP/Archive.org/DAT catalog adapters."""

from __future__ import annotations

import json
import logging
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote, urljoin, urlparse

import httpx
from bs4 import BeautifulSoup

from retrovault.data.models import GameEntry, SystemConfig
from retrovault.paths import atomic_write_text

logger = logging.getLogger("retrovault.sources")

_SIZE_UNIT_MAP = {
    "B": 1,
    "K": 1024,
    "KB": 1024,
    "KIB": 1024,
    "M": 1024**2,
    "MB": 1024**2,
    "MIB": 1024**2,
    "G": 1024**3,
    "GB": 1024**3,
    "GIB": 1024**3,
}
_SIZE_RE = re.compile(r"(\d+(?:\.\d+)?)\s*([KMG]?i?B|[KMG])\b", re.IGNORECASE)
_REGION_RE = re.compile(
    r"\((USA|Europe|Japan|World|Spain|France|Germany|En|En,Fr,De,Es,It|USA, Europe|Japan, USA)\)",
    re.IGNORECASE,
)


def parse_human_size(text: str) -> int:
    """Parse human-readable directory sizes like '42.5 MiB' or '1.2G' into bytes."""
    match = _SIZE_RE.search(text)
    if not match:
        return 0
    value = float(match.group(1))
    unit = match.group(2).upper()
    return int(value * _SIZE_UNIT_MAP.get(unit, 1))


def extract_region(title: str) -> str:
    """Extract region tag like '(USA)' or '(World)' from a No-Intro/Redump title."""
    match = _REGION_RE.search(title)
    return match.group(1) if match else ""


def normalize_game_title(filename: str) -> tuple[str, str]:
    """Return (display_title, canonical_clean_title) from a ROM filename."""
    stem = Path(filename).stem
    # Handle double extensions like .nkit.iso, .xiso.iso, .xiso.zip, or .tar.gz
    for extra_ext in (".nkit", ".xiso"):
        if stem.lower().endswith(extra_ext):
            stem = stem[: -len(extra_ext)]
            break
    display = stem.replace("_", " ").strip()
    display = re.sub(r"\s+", " ", display)
    clean = re.sub(r"\s+", " ", display).strip().lower()
    return display or filename, clean or filename.lower()


@dataclass
class RemoteFileCandidate:
    """A raw file entry discovered from an HTTP directory or Archive.org collection."""

    filename: str
    url: str
    size_bytes: int = 0
    crc32: str = ""
    md5: str = ""
    sha1: str = ""
    is_private: bool = False


def parse_http_index_links(
    html: str, base_url: str
) -> tuple[list[RemoteFileCandidate], list[str]]:
    """Parse Apache, Nginx, and Myrient HTML index into (file_candidates, subdirectory_urls)."""
    soup = BeautifulSoup(html, "html.parser")
    candidates: list[RemoteFileCandidate] = []
    subdirs: list[str] = []
    seen_urls: set[str] = set()

    if not base_url.endswith("/"):
        base_url = base_url + "/"
    base_parsed = urlparse(base_url)

    for anchor in soup.find_all("a", href=True):
        href = str(anchor["href"]).strip()
        if not href or href.startswith("?") or href.startswith("#"):
            continue
        if href in ("../", "./", "/", ".."):
            continue
        if href.startswith("javascript:") or href.startswith("mailto:"):
            continue

        full_url = urljoin(base_url, href)
        parsed = urlparse(full_url)
        if parsed.scheme not in ("http", "https"):
            continue

        if parsed.path.endswith("/"):
            # Only collect child directories strictly beneath base_url on same host
            if (
                parsed.netloc == base_parsed.netloc
                and parsed.path.startswith(base_parsed.path)
                and parsed.path != base_parsed.path
                and full_url not in seen_urls
            ):
                seen_urls.add(full_url)
                subdirs.append(full_url)
            continue

        raw_name = unquote(Path(parsed.path).name)
        if not raw_name or raw_name.startswith("."):
            continue
        if full_url in seen_urls:
            continue
        seen_urls.add(full_url)

        # Try to extract file size from surrounding table row (Myrient/Apache) or line (Nginx)
        size_bytes = 0
        row = anchor.find_parent("tr")
        if row is not None:
            cells = [c.get_text(" ", strip=True) for c in row.find_all("td")]
            for cell_text in cells[1:]:
                parsed_sz = parse_human_size(cell_text)
                if parsed_sz > 0:
                    size_bytes = parsed_sz
                    break
        elif anchor.next_sibling and isinstance(anchor.next_sibling, str):
            size_bytes = parse_human_size(anchor.next_sibling)

        candidates.append(
            RemoteFileCandidate(filename=raw_name, url=full_url, size_bytes=size_bytes)
        )

    return candidates, subdirs


def parse_http_index_html(html: str, base_url: str) -> list[RemoteFileCandidate]:
    """Parse Apache, Nginx, and Myrient HTML directory index pages."""
    candidates, _ = parse_http_index_links(html, base_url)
    return candidates


def parse_archive_org_metadata(
    payload: dict[str, Any],
    identifier: str,
) -> list[RemoteFileCandidate]:
    """Parse JSON response from https://archive.org/metadata/<identifier>."""
    candidates: list[RemoteFileCandidate] = []
    files = payload.get("files", [])
    if not isinstance(files, list):
        return candidates

    meta = payload.get("metadata", {})
    item_restricted = (
        isinstance(meta, dict)
        and str(meta.get("access-restricted-item", "")).strip().lower() == "true"
    )

    for item in files:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name", "")).strip()
        if not name or name.endswith("/"):
            continue
        # Ignore Archive.org internal metadata files
        lower_name = name.lower()
        if lower_name.endswith(("_meta.xml", "_files.xml", "_meta.sqlite", ".torrent")):
            continue

        size_raw = item.get("size", 0)
        try:
            size_bytes = int(size_raw)
        except (TypeError, ValueError):
            size_bytes = 0

        file_private = item_restricted or str(item.get("private", "")).strip().lower() == "true"

        encoded_path = "/".join(quote(part, safe="") for part in name.split("/"))
        download_url = f"https://archive.org/download/{quote(identifier, safe='')}/{encoded_path}"
        candidates.append(
            RemoteFileCandidate(
                filename=Path(name).name,
                url=download_url,
                size_bytes=size_bytes,
                crc32=str(item.get("crc32", "") or "").lower(),
                md5=str(item.get("md5", "") or "").lower(),
                sha1=str(item.get("sha1", "") or "").lower(),
                is_private=file_private,
            )
        )

    return candidates


def parse_dat_file(
    dat_path: Path,
    system: SystemConfig,
    source_id: str,
    base_url: str = "",
) -> list[GameEntry]:
    """Parse XML (No-Intro/Redump Logiqx) or ClrMamePro text .dat files."""
    content = dat_path.read_text(encoding="utf-8", errors="replace").strip()
    if not content:
        return []

    if content.startswith("<"):
        return _parse_xml_dat(content, system, source_id, base_url)
    return _parse_clrmamepro_dat(content, system, source_id, base_url)


def _parse_xml_dat(
    xml_text: str,
    system: SystemConfig,
    source_id: str,
    base_url: str,
) -> list[GameEntry]:
    root = ET.fromstring(xml_text)
    entries: list[GameEntry] = []
    normalized_base = base_url if (not base_url or base_url.endswith("/")) else base_url + "/"

    for game_el in root.findall(".//game") + root.findall(".//machine"):
        title = (game_el.attrib.get("name") or "").strip()
        desc_el = game_el.find("description")
        if not title and desc_el is not None and desc_el.text:
            title = desc_el.text.strip()
        if not title:
            continue

        rom_el = game_el.find("rom")
        filename = (
            rom_el.attrib.get("name", f"{title}{system.extensions[0]}")
            if rom_el is not None
            else f"{title}{system.extensions[0]}"
        )
        size_bytes = 0
        crc32 = ""
        md5 = ""
        sha1 = ""
        if rom_el is not None:
            if "size" in rom_el.attrib:
                try:
                    size_bytes = int(rom_el.attrib["size"])
                except ValueError:
                    size_bytes = 0
            crc32 = str(rom_el.attrib.get("crc", "")).lower()
            md5 = str(rom_el.attrib.get("md5", "")).lower()
            sha1 = str(rom_el.attrib.get("sha1", "")).lower()

        ext = Path(filename).suffix.lower() or (system.extensions[0] if system.extensions else "")
        _, clean = normalize_game_title(title)
        url = urljoin(normalized_base, quote(filename)) if normalized_base else ""
        entries.append(
            GameEntry(
                id=None,
                system_id=system.id,
                title=title,
                clean_title=clean,
                filename=filename,
                extension=ext,
                source_id=source_id,
                download_url=url,
                region=extract_region(title),
                size_bytes=size_bytes,
                description=f"Catalogado desde DAT ({dat_source_label(source_id)})",
                crc32=crc32,
                md5=md5,
                sha1=sha1,
            )
        )
    return entries


_CMP_GAME_START_RE = re.compile(r"\b(?:game|machine)\s*\(", re.IGNORECASE)
_CMP_ROM_START_RE = re.compile(r"\brom\s*\(", re.IGNORECASE)
_CMP_NAME_RE = re.compile(r'\bname\s+"([^"]+)"')
_CMP_REGION_RE = re.compile(r'\bregion\s+"([^"]+)"', re.IGNORECASE)
_CMP_GENRE_RE = re.compile(r'\bgenre\s+"([^"]+)"', re.IGNORECASE)
_CMP_YEAR_RE = re.compile(r'\breleaseyear\s+"([^"]+)"', re.IGNORECASE)
_CMP_DEV_RE = re.compile(r'\bdeveloper\s+"([^"]+)"', re.IGNORECASE)
_CMP_ROM_NAME_RE = re.compile(r'\bname\s+(?:"([^"]+)"|([^\s)]+))', re.IGNORECASE)
_CMP_ROM_SIZE_RE = re.compile(r"\bsize\s+(\d+)", re.IGNORECASE)
_CMP_ROM_CRC_RE = re.compile(r"\bcrc\s+([0-9a-fA-F]{8})\b", re.IGNORECASE)
_CMP_ROM_MD5_RE = re.compile(r"\bmd5\s+([0-9a-fA-F]{32})\b", re.IGNORECASE)
_CMP_ROM_SHA1_RE = re.compile(r"\bsha1\s+([0-9a-fA-F]{40})\b", re.IGNORECASE)

PC_GENRE_ORDER: tuple[str, ...] = (
    "RPG",
    "Aventura",
    "Disparos",
    "Estrategia",
    "Acción",
    "Carreras",
    "Simulación",
    "Deportes",
    "Puzzle y Otros",
)

_DOS_SHOOTER_TITLE_RE = re.compile(
    r"\b(?:doom|quake|wolfenstein|duke\s+nukem|heretic|hexen|blood|dark\s+forces|descent|"
    r"shadow\s+warrior|rise\s+of\s+the\s+triad|strife|blake\s+stone|raptor|tyrian|"
    r"system\s+shock|catacomb|corridor\s+7|chex\s+quest|powerslave|exhumed|alien|"
    r"contra|metal\s+slug|space\s+invaders|galaga|raiden|r-type|xenon|terminator|"
    r"commando|sniper|shooter|blaster|wing\s+commander|x-wing|tie\s+fighter|starfighter|"
    r"operation\s+wolf|turrican|bio\s+menace|abuse|chasm|eradicator|marathon|cybermage|"
    r"witchaven|redneck\s+rampage|quarantine|radix|gunship|gunner|shoot|gun)\b",
    re.IGNORECASE,
)


def normalize_pc_genre(raw_genre: str, title: str = "") -> str:
    """Map Libretro DOS.dat genres into clean Spanish sidebar categories."""
    low = raw_genre.strip().lower()
    if "role-playing" in low or low == "rpg":
        return "RPG"
    if "adventure" in low:
        return "Aventura"
    if "shooter" in low or "fps" in low:
        return "Disparos"
    if "strategy" in low:
        return "Estrategia"
    if "racing" in low or "driving" in low:
        return "Carreras"
    if "simulation" in low:
        return "Simulación"
    if "sports" in low:
        return "Deportes"
    if "action" in low:
        if title and _DOS_SHOOTER_TITLE_RE.search(title):
            return "Disparos"
        return "Acción"
    return "Puzzle y Otros"


def _extract_balanced_blocks(
    text: str, start_re: re.Pattern[str] = _CMP_GAME_START_RE
) -> list[tuple[int, int, str]]:
    """Extract balanced keyword(...) blocks handling quoted parentheses, CRLF, and indentation."""
    blocks: list[tuple[int, int, str]] = []
    pos = 0
    n = len(text)
    while pos < n:
        match = start_re.search(text, pos)
        if not match:
            break
        start = match.end()
        depth = 1
        in_quotes = False
        idx = start
        while idx < n and depth > 0:
            ch = text[idx]
            if ch == '"' and (idx == 0 or text[idx - 1] != "\\"):
                in_quotes = not in_quotes
            elif not in_quotes:
                if ch == "(":
                    depth += 1
                elif ch == ")":
                    depth -= 1
            idx += 1
        if depth == 0:
            blocks.append((match.start(), idx, text[start : idx - 1]))
            pos = idx
        else:
            break
    return blocks


def _strip_spans(text: str, spans: list[tuple[int, int]]) -> str:
    if not spans:
        return text
    out: list[str] = []
    cursor = 0
    for s, e in spans:
        out.append(text[cursor:s])
        cursor = e
    out.append(text[cursor:])
    return "".join(out)


def _parse_clrmamepro_dat(
    text: str,
    system: SystemConfig,
    source_id: str,
    base_url: str,
) -> list[GameEntry]:
    entries_by_clean: dict[str, tuple[int, GameEntry]] = {}
    normalized_base = base_url if (not base_url or base_url.endswith("/")) else base_url + "/"

    for _, _, block in _extract_balanced_blocks(text, _CMP_GAME_START_RE):
        rom_blocks = _extract_balanced_blocks(block, _CMP_ROM_START_RE)
        without_roms = _strip_spans(block, [(s, e) for s, e, _ in rom_blocks])
        name_m = _CMP_NAME_RE.search(without_roms)
        if not name_m:
            continue
        title = name_m.group(1).strip()
        region_m = _CMP_REGION_RE.search(without_roms)
        region = region_m.group(1).strip() if region_m else extract_region(title)
        genre_m = _CMP_GENRE_RE.search(without_roms)
        raw_genre = genre_m.group(1).strip() if genre_m else ""
        year_m = _CMP_YEAR_RE.search(without_roms)
        release_year = year_m.group(1).strip() if year_m else ""
        dev_m = _CMP_DEV_RE.search(without_roms)
        developer = dev_m.group(1).strip() if dev_m else ""

        if system.id == "pc_dos" and raw_genre.lower() == "adult":
            continue

        filename = f"{title}{system.extensions[0]}" if system.extensions else title
        size_bytes = 0
        crc32 = ""
        md5 = ""
        sha1 = ""

        if rom_blocks:
            # Prefer the highest-priority ROM entry inside multi-ROM blocks (e.g., .cue/.iso over track02.bin)
            best_rom_tuple: tuple[int, str, int, str, str, str] | None = None
            for _, _, rom_inner in rom_blocks:
                rn = _CMP_ROM_NAME_RE.search(rom_inner)
                r_fn = (rn.group(1) or rn.group(2) or filename).strip() if rn else filename
                rs = _CMP_ROM_SIZE_RE.search(rom_inner)
                r_sz = int(rs.group(1)) if rs else 0
                rc = _CMP_ROM_CRC_RE.search(rom_inner)
                r_crc = rc.group(1).lower() if rc else ""
                rm = _CMP_ROM_MD5_RE.search(rom_inner)
                r_md5 = rm.group(1).lower() if rm else ""
                rsh = _CMP_ROM_SHA1_RE.search(rom_inner)
                r_sha1 = rsh.group(1).lower() if rsh else ""
                r_rank = system.extension_priority(Path(r_fn).suffix.lower())
                if best_rom_tuple is None or r_rank < best_rom_tuple[0]:
                    best_rom_tuple = (r_rank, r_fn, r_sz, r_crc, r_md5, r_sha1)
            if best_rom_tuple is not None:
                _, filename, size_bytes, crc32, md5, sha1 = best_rom_tuple

        genre = normalize_pc_genre(raw_genre, title) if system.id == "pc_dos" else raw_genre
        if system.id == "pc_dos":
            # DOS.dat lists individual .EXE/.IMA binaries; DOSBox Pure loads .zip packages directly.
            filename = f"{title}.zip"
            ext = ".zip"
        else:
            ext = Path(filename).suffix.lower() or (system.extensions[0] if system.extensions else "")

        _, clean = normalize_game_title(title)
        rank = system.extension_priority(ext)
        if system.id == "pc_dos":
            # Prefer entries with richer metadata (genre + developer + year) when DOS.dat has duplicate game blocks
            rank = (0 if raw_genre else 2) + (0 if developer else 1) + (0 if release_year else 1)
        existing = entries_by_clean.get(clean)
        # Prefer higher-priority ROM extension (e.g. .nes over headerless .unh in No-Intro NES)
        if existing is not None and existing[0] <= rank:
            continue

        if system.id == "pc_dos":
            meta_bits = [bit for bit in (genre, developer, release_year) if bit]
            description = " · ".join(meta_bits) if meta_bits else "PC Clásico (MS-DOS · DOSBox Pure)"
        else:
            description = f"Catalogado desde DAT ({dat_source_label(source_id)})"

        url = urljoin(normalized_base, quote(filename)) if normalized_base else ""
        entry = GameEntry(
            id=None,
            system_id=system.id,
            title=title,
            clean_title=clean,
            filename=filename,
            extension=ext,
            source_id=source_id,
            download_url=url,
            region=region,
            size_bytes=size_bytes,
            description=description,
            crc32=crc32,
            md5=md5,
            sha1=sha1,
            genre=genre,
        )
        entries_by_clean[clean] = (rank, entry)

    return [pair[1] for pair in entries_by_clean.values()]


def dat_source_label(source_id: str) -> str:
    return source_id.replace("_", " ")


class SourceManager:
    """Manages sources.json configuration and executes remote source fetches."""

    def __init__(self, sources_path: Path, user_sources_path: Path | None = None) -> None:
        self.sources_path = sources_path
        self.user_sources_path = user_sources_path or sources_path
        self._config: dict[str, Any] = {"version": "1.0", "bios_sources": [], "sources": []}
        self.reload()

    def active_path(self) -> Path:
        if self.user_sources_path.exists():
            return self.user_sources_path
        return self.sources_path

    def reload(self) -> dict[str, Any]:
        """Reload and validate sources JSON from disk."""
        path = self.active_path()
        if not path.exists():
            self._config = {"version": "1.0", "bios_sources": [], "sources": []}
            return self._config
        raw = path.read_text(encoding="utf-8")
        data = json.loads(raw)
        self.validate_config(data)
        self._config = data
        return self._config

    def read_raw_json(self) -> str:
        path = self.active_path()
        if path.exists():
            return path.read_text(encoding="utf-8")
        return json.dumps(self._config, indent=2, ensure_ascii=False)

    def save_raw_json(self, raw_text: str) -> dict[str, Any]:
        """Validate JSON text and write it atomically to user sources.json."""
        data = json.loads(raw_text)
        self.validate_config(data)
        formatted = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
        atomic_write_text(self.user_sources_path, formatted)
        self._config = data
        return data

    @staticmethod
    def validate_config(data: Any) -> None:
        if not isinstance(data, dict):
            raise ValueError("El archivo sources.json debe contener un objeto JSON raíz.")
        sources = data.get("sources", [])
        bios_sources = data.get("bios_sources", [])
        if not isinstance(sources, list):
            raise ValueError("El campo 'sources' debe ser una lista.")
        if not isinstance(bios_sources, list):
            raise ValueError("El campo 'bios_sources' debe ser una lista.")
        valid_types = {"http_index", "archive_org", "dat_file", "direct_catalog", "torrent_index"}
        for idx, src in enumerate(sources):
            if not isinstance(src, dict):
                raise ValueError(f"La fuente #{idx + 1} no es un objeto válido.")
            stype = src.get("type")
            if stype not in valid_types:
                raise ValueError(
                    f"Tipo de fuente desconocido '{stype}' en '{src.get('id', idx)}'. "
                    f"Tipos válidos: {', '.join(sorted(valid_types))}."
                )
            if stype == "http_index" and not src.get("url"):
                raise ValueError(f"La fuente http_index '{src.get('id', idx)}' requiere 'url'.")
            if stype == "archive_org" and not src.get("identifier"):
                raise ValueError(
                    f"La fuente archive_org '{src.get('id', idx)}' requiere 'identifier'."
                )
            if stype == "dat_file" and not src.get("dat_path"):
                raise ValueError(f"La fuente dat_file '{src.get('id', idx)}' requiere 'dat_path'.")
            if stype == "torrent_index" and not (src.get("torrent_path") or src.get("url")):
                raise ValueError(
                    f"La fuente torrent_index '{src.get('id', idx)}' requiere 'torrent_path' o 'url'."
                )

    @property
    def sources(self) -> list[dict[str, Any]]:
        return list(self._config.get("sources", []))

    @property
    def bios_sources(self) -> list[dict[str, Any]]:
        return list(self._config.get("bios_sources", []))

    async def fetch_source_candidates(
        self,
        source: dict[str, Any],
        client: httpx.AsyncClient,
        extra_headers: dict[str, str] | None = None,
    ) -> list[RemoteFileCandidate]:
        """Fetch raw file candidates from an http_index or archive_org source."""
        stype = source.get("type")
        headers = {"User-Agent": "RetroVault/1.1 (+https://github.com/retrovault)"}
        if isinstance(source.get("headers"), dict):
            headers.update({str(k): str(v) for k, v in source["headers"].items()})
        if extra_headers:
            headers.update(extra_headers)

        if stype == "http_index":
            root_url = str(source["url"])
            recursive = bool(source.get("recursive", False))
            max_depth = min(int(source.get("max_depth", 2)), 3) if recursive else 0
            visited: set[str] = set()
            all_candidates: list[RemoteFileCandidate] = []
            queue: list[tuple[str, int]] = [(root_url, 0)]

            while queue:
                cur_url, depth = queue.pop(0)
                if cur_url in visited:
                    continue
                visited.add(cur_url)
                resp = await client.get(cur_url, headers=headers, follow_redirects=True, timeout=30.0)
                resp.raise_for_status()
                files, subdirs = parse_http_index_links(resp.text, str(resp.url))
                all_candidates.extend(files)
                if recursive and depth < max_depth:
                    for sub in subdirs[:30]:
                        if sub not in visited:
                            queue.append((sub, depth + 1))
            return all_candidates

        if stype == "archive_org":
            identifier = str(source["identifier"]).strip()
            meta_url = f"https://archive.org/metadata/{quote(identifier, safe='')}"
            resp = await client.get(meta_url, headers=headers, follow_redirects=True, timeout=30.0)
            resp.raise_for_status()
            return parse_archive_org_metadata(resp.json(), identifier)

        raise ValueError(f"Adaptador remoto no soportado para tipo: {stype}")

    async def find_bios_download_url(
        self,
        filename: str,
        client: httpx.AsyncClient,
    ) -> str | None:
        """Search configured bios_sources for a matching BIOS filename (or archive)."""
        target_lower = filename.lower()
        target_stem = Path(filename).stem.lower()

        for src in self.bios_sources:
            if not src.get("enabled", True):
                continue
            try:
                candidates = await self.fetch_source_candidates(src, client)
            except Exception as exc:
                logger.warning("Error consultando fuente BIOS %s: %s", src.get("id"), exc)
                continue

            # Exact filename match first
            for cand in candidates:
                if cand.filename.lower() == target_lower:
                    return cand.url
            # Compressed single BIOS match (e.g. scph5501.zip or scph5501.7z)
            for cand in candidates:
                c_path = Path(cand.filename)
                if c_path.suffix.lower() in (".zip", ".7z") and c_path.stem.lower() == target_stem:
                    return cand.url
        return None
