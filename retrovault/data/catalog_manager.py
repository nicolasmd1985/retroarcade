"""Catalog indexing, 1G1R deduplication, extension priority, and libretro-thumbnails caching."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
import unicodedata
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote

import httpx

from retrovault.data.database import Database
from retrovault.data.models import GameEntry, SourceSyncReport, SystemConfig
from retrovault.data.source_manager import (
    RemoteFileCandidate,
    SourceManager,
    extract_region,
    normalize_game_title,
    parse_dat_file,
)
from retrovault.paths import AppPaths

logger = logging.getLogger("retrovault.catalog")

LIBRETRO_THUMBNAILS_BASE = "https://thumbnails.libretro.com"
_THUMBNAIL_SANITIZE_RE = re.compile(r'[&*/:`<>?\\|"]')
_MISS_TTL_SECONDS = 24 * 3600

# 1G1R normalization & classification regexes
_PAREN_TAG_RE = re.compile(r"\s*[\(\[][^\)\]]*[\)\]]")
_DISC_TAG_RE = re.compile(r"\((Disc\s+\d+(?:\s+of\s+\d+)?)\)", re.IGNORECASE)
_NON_RETAIL_RE = re.compile(
    r"(?:\(|\[)[^\)\]]*\b(?:beta|proto|prototype|demo|sample|bios|kiosk|promo|preview|pirate|hack|"
    r"test\s*program|debug|bootleg|program|competition\s*cart|virtual\s*console\s*manual|"
    r"taikenban|service\s*disc|diagnostic|enhancement\s*chip)\b[^\)\]]*(?:\)|\])",
    re.IGNORECASE,
)
_REV_NUM_RE = re.compile(r"\(Rev\s+(\d+)\)", re.IGNORECASE)
_REV_ALPHA_RE = re.compile(r"\(Rev\s+([A-Z])\)", re.IGNORECASE)
_VER_RE = re.compile(r"\(v(\d+)(?:\.(\d+))?\)", re.IGNORECASE)
_CLEAN_PUNCT_RE = re.compile(r"[^a-z0-9\s]+")

# Default 1G1R region preference: USA > World > Europe > Spain > Japan > other
_REGION_PRIORITY_RULES: tuple[tuple[int, re.Pattern[str]], ...] = (
    (0, re.compile(r"\bUSA\b", re.IGNORECASE)),
    (1, re.compile(r"\bWorld\b", re.IGNORECASE)),
    (2, re.compile(r"\bEurope\b", re.IGNORECASE)),
    (3, re.compile(r"\bSpain\b|\bEs\b", re.IGNORECASE)),
    (4, re.compile(r"\bJapan\b", re.IGNORECASE)),
)


def extract_canonical_title(title: str) -> str:
    """Normalize a ROM title to its canonical base game name for 1G1R grouping and matching.

    Strips region/revision/language/metadata tags like '(USA)', '(Rev 1)', '[!]' while
    preserving multi-disc suffixes like '(Disc 2)' so multi-disc titles stay distinct.
    """
    disc_m = _DISC_TAG_RE.search(title)
    disc_suffix = f" {disc_m.group(1).lower()}" if disc_m else ""

    # Strip file extension (including double extensions like .xiso.iso, .xiso.7z, .nkit.iso)
    base = re.sub(
        r"(?:\.(?:xiso|nkit))?\.(?:nes|sfc|smc|gb|gbc|gba|z64|n64|v64|nds|rvz|gcz|wbfs|iso|xiso|chd|cue|bin|pbp|cso|"
        r"sms|gg|md|gen|32x|gdi|cdi|ngc|ngp|pce|a26|a78|dol|elf|dosz|zip|7z)$",
        "",
        title.strip(),
        flags=re.IGNORECASE,
    )
    stripped = _PAREN_TAG_RE.sub("", base).strip()
    # Fold Unicode diacritics (e.g. "Pokémon - Edición Amarilla" -> "pokemon edicion amarilla")
    stripped = unicodedata.normalize("NFKD", stripped).encode("ascii", "ignore").decode("ascii").lower()
    stripped = _CLEAN_PUNCT_RE.sub(" ", stripped)
    stripped = re.sub(r"\s+", " ", stripped).strip()
    if not stripped:
        stripped = re.sub(r"\s+", " ", base.lower()).strip()
    return f"{stripped}{disc_suffix}".strip()


def is_non_retail_title(title: str) -> bool:
    """Return True if the title represents a Beta, Prototype, Demo, Sample, BIOS, or bootleg."""
    if _NON_RETAIL_RE.search(title):
        return True
    # Also catch explicit BIOS markers like "[BIOS] PlayStation..."
    if title.lstrip().lower().startswith("[bios]"):
        return True
    return False


def extract_revision_score(title: str) -> tuple[int, int]:
    """Extract revision/version tuple so Rev 2 > Rev 1 > base (0, 0)."""
    m_num = _REV_NUM_RE.search(title)
    if m_num:
        return (int(m_num.group(1)), 0)
    m_alpha = _REV_ALPHA_RE.search(title)
    if m_alpha:
        return (ord(m_alpha.group(1).upper()) - ord("A") + 1, 0)
    m_ver = _VER_RE.search(title)
    if m_ver:
        return (int(m_ver.group(1)), int(m_ver.group(2) or 0))
    return (0, 0)


def region_priority_rank(title: str, region_hint: str = "") -> int:
    """Return lower number for higher-priority 1G1R region: USA > World > Europe > Spain > Japan > other."""
    combined = f"{title} {region_hint}"
    for rank, pattern in _REGION_PRIORITY_RULES:
        if pattern.search(combined):
            return rank
    return 5


def apply_1g1r_selection(
    entries: list[GameEntry],
    system: SystemConfig,
) -> list[GameEntry]:
    """Annotate every GameEntry with canonical_title, is_non_retail, and is_primary_1g1r.

    Within each canonical game group, selects exactly one winning retail ROM using:
    1. Region priority: USA > World > Europe > Spain > Japan > other
    2. Higher revision: Rev 2 > Rev 1 > base
    3. Preferred file extension per systems.json
    4. Shorter/cleaner title tie-breaker (prefers base release over weird bundles)
    """
    retail_groups: dict[str, list[GameEntry]] = {}

    for entry in entries:
        entry.canonical_title = extract_canonical_title(entry.title)
        entry.is_non_retail = is_non_retail_title(entry.title)
        entry.is_primary_1g1r = False
        if not entry.is_non_retail:
            retail_groups.setdefault(entry.canonical_title, []).append(entry)

    for _canon, group in retail_groups.items():
        if len(group) == 1:
            group[0].is_primary_1g1r = True
            continue

        def sort_key(g: GameEntry) -> tuple[int, int, int, int, int, int, int, str]:
            reg_rank = region_priority_rank(g.title, g.region)
            rev_maj, rev_min = extract_revision_score(g.title)
            ext_rank = system.extension_priority(g.extension)
            has_local = 0 if g.is_downloaded else 1
            if system.id == "arcade":
                # Arcade/FBNeo split DAT: ALWAYS prefer PARENT full romsets (largest size & shortest stem like kof98.zip / mslug3.zip)
                # over split clones (kof98h.zip / mslug3h.zip), even if a broken clone was previously cached!
                return (
                    -int(g.size_bytes),
                    len(Path(g.filename).stem),
                    has_local,
                    reg_rank,
                    -rev_maj,
                    -rev_min,
                    ext_rank,
                    g.title.lower(),
                )
            return (reg_rank, -rev_maj, -rev_min, ext_rank, has_local, len(g.title), 0, g.title.lower())

        group.sort(key=sort_key)
        group[0].is_primary_1g1r = True

    return entries


def sanitize_thumbnail_name(title: str) -> str:
    """Sanitize a game title for libretro-thumbnails URLs (&*/:`<>?\\|\" -> _)."""
    sanitized = _THUMBNAIL_SANITIZE_RE.sub("_", title.strip())
    return sanitized


def build_libretro_boxart_url(playlist_name: str, game_title: str) -> str:
    """Build official libretro-thumbnails Named_Boxarts PNG URL."""
    clean_name = sanitize_thumbnail_name(game_title)
    encoded_playlist = quote(playlist_name, safe="")
    encoded_file = quote(f"{clean_name}.png", safe="")
    return f"{LIBRETRO_THUMBNAILS_BASE}/{encoded_playlist}/Named_Boxarts/{encoded_file}"


def select_best_candidates_by_priority(
    candidates: list[RemoteFileCandidate],
    system: SystemConfig,
    source_id: str,
    priority_extensions: list[str] | None = None,
    exclude_patterns: list[str] | None = None,
) -> list[GameEntry]:
    """Filter candidates by allowed extensions and deduplicate using extension priority."""
    allowed_exts = tuple(
        e.lower() for e in (priority_extensions if priority_extensions else system.extensions)
    )
    allowed_set = set(allowed_exts)
    excludes = [p.lower() for p in (exclude_patterns or []) if p]

    def ext_rank(ext: str) -> int:
        try:
            return allowed_exts.index(ext.lower())
        except ValueError:
            return len(allowed_exts) + 100

    best_by_title: dict[str, tuple[int, GameEntry]] = {}

    for cand in candidates:
        ext = Path(cand.filename).suffix.lower()
        if ext not in allowed_set:
            continue
        lower_fn = cand.filename.lower()
        if any(pat in lower_fn for pat in excludes):
            continue

        display_title, clean_title = normalize_game_title(cand.filename)
        rank = ext_rank(ext)
        existing = best_by_title.get(clean_title)
        if existing is not None and existing[0] <= rank:
            continue

        entry = GameEntry(
            id=None,
            system_id=system.id,
            title=display_title,
            clean_title=clean_title,
            canonical_title=extract_canonical_title(display_title),
            filename=cand.filename,
            extension=ext,
            source_id=source_id,
            download_url=cand.url,
            region=extract_region(display_title),
            size_bytes=cand.size_bytes,
            description="",
            crc32=cand.crc32,
            md5=cand.md5,
            sha1=cand.sha1,
            is_non_retail=is_non_retail_title(display_title),
        )
        best_by_title[clean_title] = (rank, entry)

    entries = [pair[1] for pair in best_by_title.values()]
    return apply_1g1r_selection(entries, system)


class CatalogManager:
    """Loads systems config, synchronizes sources into SQLite FTS5, runs 1G1R, and caches boxart."""

    def __init__(
        self,
        paths: AppPaths,
        db: Database,
        source_manager: SourceManager,
    ) -> None:
        self.paths = paths
        self.db = db
        self.source_manager = source_manager
        self.systems: dict[str, SystemConfig] = {}
        self.systems_order: list[SystemConfig] = []
        self._boxart_sem = asyncio.Semaphore(4)
        self._load_systems()

    def _load_systems(self) -> None:
        raw = json.loads(self.paths.systems_config_path.read_text(encoding="utf-8"))
        self.systems_order = [SystemConfig.from_dict(item) for item in raw.get("systems", [])]
        self.systems = {s.id: s for s in self.systems_order}

    def get_system(self, system_id: str) -> SystemConfig | None:
        return self.systems.get(system_id)

    def recompute_system_1g1r(self, system_id: str) -> tuple[int, int]:
        """Recompute 1G1R flags across all stored games for a system in SQLite.

        Returns (total_games, primary_1g1r_count).
        """
        system = self.get_system(system_id)
        if not system:
            return (0, 0)
        games = self.db.get_all_system_games(system_id)
        if not games:
            return (0, 0)
        apply_1g1r_selection(games, system)
        updates = [
            (
                g.canonical_title,
                1 if g.is_primary_1g1r else 0,
                1 if g.is_non_retail else 0,
                int(g.id),
            )
            for g in games
            if g.id is not None
        ]
        self.db.apply_1g1r_updates(updates)
        primary_cnt = sum(1 for g in games if g.is_primary_1g1r and not g.is_non_retail)
        return (len(games), primary_cnt)

    def seed_direct_sources_if_empty(self) -> int:
        """Populate SQLite with preloaded direct/homebrew catalogs on first launch."""
        if self.db.total_games() > 0:
            return 0
        indexed = 0
        touched_systems: set[str] = set()
        for src in self.source_manager.sources:
            if not src.get("enabled", True):
                continue
            if src.get("type") == "direct_catalog":
                entries = self._entries_from_direct_source(src)
                for e in entries:
                    touched_systems.add(e.system_id)
                indexed += self.db.upsert_games(entries)
        for sys_id in touched_systems:
            self.recompute_system_1g1r(sys_id)
        if indexed:
            logger.info("Catálogo inicial precargado con %d juegos Homebrew.", indexed)
        return indexed

    def _entries_from_direct_source(self, source: dict[str, Any]) -> list[GameEntry]:
        source_id = str(source.get("id", "direct"))
        entries: list[GameEntry] = []
        for item in source.get("items", []):
            sys_id = str(item.get("system_id", ""))
            if sys_id not in self.systems:
                continue
            title = str(item.get("title", "")).strip()
            filename = str(item.get("filename", "")).strip()
            url = str(item.get("url", "")).strip()
            if not title or not filename:
                continue
            _, clean = normalize_game_title(title)
            ext = Path(filename).suffix.lower()
            entries.append(
                GameEntry(
                    id=None,
                    system_id=sys_id,
                    title=title,
                    clean_title=clean,
                    canonical_title=extract_canonical_title(title),
                    filename=filename,
                    extension=ext,
                    source_id=source_id,
                    download_url=url,
                    region=str(item.get("region", "")),
                    size_bytes=int(item.get("size_bytes", 0)),
                    description=str(item.get("description", "")),
                    is_primary_1g1r=True,
                    is_non_retail=False,
                )
            )
        return entries

    async def sync_all_sources(
        self,
        on_status: Callable[[str], None] | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> SourceSyncReport:
        """Synchronize all enabled sources from sources.json into SQLite FTS5."""
        self.source_manager.reload()
        report = SourceSyncReport()
        touched_systems: set[str] = set()

        owns_client = client is None
        http_client = client or httpx.AsyncClient(
            timeout=httpx.Timeout(30.0, connect=10.0),
            follow_redirects=True,
        )

        try:
            for src in self.source_manager.sources:
                if not src.get("enabled", True):
                    continue
                src_id = str(src.get("id", "unknown"))
                src_name = str(src.get("name", src_id))
                stype = str(src.get("type", ""))

                if on_status:
                    on_status(f"Sincronizando {src_name}...")

                try:
                    if stype == "direct_catalog":
                        entries = self._entries_from_direct_source(src)
                        for e in entries:
                            touched_systems.add(e.system_id)
                        count = self.db.upsert_games(entries)
                        report.sources_synced += 1
                        report.games_indexed += count

                    elif stype == "dat_file":
                        sys_id = str(src.get("system_id", ""))
                        system = self.get_system(sys_id)
                        if not system:
                            raise ValueError(f"Sistema desconocido '{sys_id}' en fuente '{src_id}'.")
                        dat_path = Path(str(src["dat_path"])).expanduser()
                        if not dat_path.is_file():
                            raise FileNotFoundError(f"No se encontró el archivo DAT: {dat_path}")
                        entries = await asyncio.to_thread(
                            parse_dat_file,
                            dat_path,
                            system,
                            src_id,
                            str(src.get("base_url", "")),
                        )
                        apply_1g1r_selection(entries, system)
                        count = self.db.upsert_games(entries)
                        touched_systems.add(system.id)
                        report.sources_synced += 1
                        report.games_indexed += count

                    elif stype in ("http_index", "archive_org"):
                        sys_id = str(src.get("system_id", ""))
                        system = self.get_system(sys_id)
                        if not system:
                            raise ValueError(f"Sistema desconocido '{sys_id}' en fuente '{src_id}'.")
                        candidates = await self.source_manager.fetch_source_candidates(
                            src, http_client
                        )
                        priority_exts = src.get("priority_extensions")
                        exclude_pats = src.get("exclude_patterns")
                        entries = select_best_candidates_by_priority(
                            candidates=candidates,
                            system=system,
                            source_id=src_id,
                            priority_extensions=priority_exts,
                            exclude_patterns=exclude_pats,
                        )
                        existing_exts = self.db.get_existing_extensions(system.id)
                        filtered_entries = [
                            e
                            for e in entries
                            if e.clean_title not in existing_exts
                            or system.extension_priority(e.extension)
                            <= system.extension_priority(existing_exts[e.clean_title])
                        ]
                        count = self.db.upsert_games(filtered_entries)
                        touched_systems.add(system.id)
                        report.sources_synced += 1
                        report.games_indexed += count

                    elif stype == "torrent_index":
                        # Torrent indexes are queried on-demand by ResolverManager (no forced download)
                        report.sources_synced += 1
                    else:
                        report.errors.append(f"{src_name}: tipo '{stype}' no soportado.")
                except httpx.HTTPError as exc:
                    msg = f"{src_name}: error de red ({exc})"
                    logger.warning(msg)
                    report.errors.append(msg)
                except Exception as exc:
                    msg = f"{src_name}: {exc}"
                    logger.warning(msg)
                    report.errors.append(msg)

            for sys_id in touched_systems:
                self.recompute_system_1g1r(sys_id)
        finally:
            if owns_client:
                await http_client.aclose()

        return report

    def cached_boxart_path(self, game: GameEntry) -> Path | None:
        """Return disk-cached boxart path if already downloaded."""
        if game.boxart_path and Path(game.boxart_path).is_file():
            return Path(game.boxart_path)
        thumb_dir = self.paths.system_thumbnail_dir(game.system_id)
        candidate = thumb_dir / f"{sanitize_thumbnail_name(game.title)}.png"
        if candidate.is_file():
            return candidate
        return None

    async def fetch_boxart(
        self,
        game: GameEntry,
        client: httpx.AsyncClient | None = None,
    ) -> Path | None:
        """Download boxart asynchronously from libretro-thumbnails and cache to disk."""
        existing = self.cached_boxart_path(game)
        if existing:
            return existing

        system = self.get_system(game.system_id)
        if not system or not system.thumbnail_playlist:
            return None

        thumb_dir = self.paths.system_thumbnail_dir(game.system_id)
        sanitized = sanitize_thumbnail_name(game.title)
        target_path = thumb_dir / f"{sanitized}.png"
        miss_marker = thumb_dir / f".{sanitized}.miss"

        if miss_marker.is_file():
            age = time.time() - miss_marker.stat().st_mtime
            if age < _MISS_TTL_SECONDS:
                return None

        candidate_titles = [game.title]
        stripped = re.sub(r"\s*\(Homebrew\)\s*$", "", game.title, flags=re.IGNORECASE).strip()
        if stripped and stripped != game.title:
            candidate_titles.append(stripped)

        owns_client = client is None
        http_client = client or httpx.AsyncClient(
            timeout=httpx.Timeout(12.0, connect=5.0),
            follow_redirects=True,
        )
        try:
            async with self._boxart_sem:
                for title_variant in candidate_titles:
                    url = build_libretro_boxart_url(system.thumbnail_playlist, title_variant)
                    try:
                        resp = await http_client.get(url)
                        if resp.status_code == 200 and resp.content.startswith(b"\x89PNG"):
                            tmp_path = target_path.with_suffix(".png.part")
                            tmp_path.write_bytes(resp.content)
                            tmp_path.replace(target_path)
                            miss_marker.unlink(missing_ok=True)
                            if game.id is not None:
                                self.db.set_boxart_path(game.id, target_path)
                            return target_path
                    except httpx.HTTPError:
                        return None
                miss_marker.write_text("404", encoding="utf-8")
                return None
        finally:
            if owns_client:
                await http_client.aclose()
