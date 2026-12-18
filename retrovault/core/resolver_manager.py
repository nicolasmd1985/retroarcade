"""4-Level cascading ROM & BIOS download resolver with Internet Archive search cache & cookie auth."""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote, urlparse

import httpx

from retrovault.core.bencode import TorrentFileEntry, parse_torrent_files
from retrovault.core.downloader import CancelToken, DownloadError, download_file_async
from retrovault.data.catalog_manager import extract_canonical_title
from retrovault.data.database import CachedArchiveFile, Database
from retrovault.data.models import ArchiveAuthConfig, GameEntry, ResolvedSource, SystemConfig
from retrovault.data.source_manager import (
    RemoteFileCandidate,
    SourceManager,
    normalize_game_title,
    parse_archive_org_metadata,
)
from retrovault.paths import AppPaths, atomic_write_text

logger = logging.getLogger("retrovault.resolver")

ARCHIVE_SEARCH_URL = "https://archive.org/advancedsearch.php"
ARCHIVE_METADATA_BASE = "https://archive.org/metadata"
ARCHIVE_ACCOUNT_CHECK_URL = "https://archive.org/services/user.php?op=whoami"

XBOX_XISO_MAGIC = b"MICROSOFT*XBOX*MEDIA"
XBOX_XISO_OFFSET = 0x10000
XBOX_REDUMP_PARTITION_OFFSET = 0x18300000
XBOX_REDUMP_MAGIC_OFFSET = XBOX_REDUMP_PARTITION_OFFSET + XBOX_XISO_OFFSET

_XBOX_FORBIDDEN_RE = re.compile(
    r"(?:\b(?:slus|sles|scus|sces|slps|scps|slpm|ps1|ps2|ps3|psx|psp|playstation|"
    r"gamecube|ngc|wii|gba|nds|n64|snes|nes|dreamcast|saturn|"
    r"pc[\s_-]?dvd|pc[\s_-]?cd|pcdvd|ms-dos|dosbox|windows|steam|gog|"
    r"xbox[\s_-]?360|x360|xbox[\s_-]?one|"
    r"soundtrack|ost|magazine|manual|emulator|slayers|evox|xdvdmulleter|redump2x|xiso-convert)\b|"
    r"\(pc\)|\[pc\]|:\s*pc\b|-pc_)",
    re.IGNORECASE,
)
_XBOX_POSITIVE_RE = re.compile(r"\b(?:xbox|xiso|xemu)\b", re.IGNORECASE)
_PS2_FORBIDDEN_RE = re.compile(
    r"\b(?:xbox|xbox[\s_-]?360|gamecube|ngc|wii|ps3|psp|pc[\s_-]?dvd|pcdvd|gba)\b",
    re.IGNORECASE,
)
_NINTENDO_DISC_FORBIDDEN_RE = re.compile(
    r"\b(?:slus|sles|scus|sces|ps1|ps2|ps3|playstation|xbox|xbox[\s_-]?360|pc[\s_-]?dvd|pcdvd|gba)\b",
    re.IGNORECASE,
)


def is_valid_archive_item_for_system(
    identifier: str,
    title: str,
    system_id: str,
    *,
    require_positive_match: bool = True,
) -> bool:
    """Reject obvious cross-console Archive.org items (e.g. PS2 SLUS-20333 matched under Xbox)."""
    combined = f"{identifier} {title}".strip()
    if not combined:
        return False

    if system_id == "xbox":
        if _XBOX_FORBIDDEN_RE.search(combined):
            return False
        if require_positive_match and not _XBOX_POSITIVE_RE.search(combined):
            return False
        return True

    if system_id == "ps2":
        if _PS2_FORBIDDEN_RE.search(combined) and not re.search(
            r"\b(?:ps2|playstation\s*2|slus|sles|scus|sces)\b", combined, re.IGNORECASE
        ):
            return False
        return True

    if system_id in ("gamecube", "wii"):
        if _NINTENDO_DISC_FORBIDDEN_RE.search(combined):
            return False
        return True

    return True


class ArchiveAuthRequiredError(DownloadError):
    """Raised when an Internet Archive item returns HTTP 401/403 requiring free session cookies."""


def _normalize_dos_search_title(title: str) -> str:
    """Convert inverted DAT titles like 'Secret of Monkey Island, The' -> 'The Secret of Monkey Island'."""
    cleaned = title.strip()
    for suffix, prefix in ((", the", "The "), (", a", "A "), (", an", "An ")):
        if cleaned.lower().endswith(suffix):
            cleaned = prefix + cleaned[: -len(suffix)].strip()
            break
    return cleaned


def _strip_dos_archive_noise(title: str) -> str:
    """Strip common MS-DOS Archive.org prefixes/suffixes so item titles match DOS.dat cleanly."""
    t = title.strip()
    for prefix in ("MS-DOS:", "MS-DOS ", "DOS:", "DOS - "):
        if t.lower().startswith(prefix.lower()):
            t = t[len(prefix) :].strip()
    return _normalize_dos_search_title(t)


def is_archive_org_url(url: str) -> bool:
    """Return True strictly for archive.org and its subdomains (never leaks cookies elsewhere)."""
    try:
        host = (urlparse(url).hostname or "").lower()
    except Exception:
        return False
    return host == "archive.org" or host.endswith(".archive.org")


class UserSettingsStore:
    """Persistent user settings stored in ~/.local/share/retrovault/config/settings.json."""

    def __init__(self, settings_path: Path) -> None:
        self.settings_path = settings_path
        self._data: dict[str, Any] = {}
        self.load()

    def load(self) -> dict[str, Any]:
        if self.settings_path.is_file():
            try:
                loaded = json.loads(self.settings_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    self._data = loaded
            except Exception as exc:
                logger.warning("No se pudo leer settings.json (%s); usando valores por defecto.", exc)
                self._data = {}
        return self._data

    def save(self) -> None:
        atomic_write_text(
            self.settings_path,
            json.dumps(self._data, indent=2, ensure_ascii=False) + "\n",
        )

    def get_archive_auth(self) -> ArchiveAuthConfig:
        return ArchiveAuthConfig(
            logged_in_user=str(self._data.get("archive_logged_in_user", "")).strip(),
            logged_in_sig=str(self._data.get("archive_logged_in_sig", "")).strip(),
        )

    def set_archive_auth(self, user: str, sig: str) -> None:
        self._data["archive_logged_in_user"] = user.strip()
        self._data["archive_logged_in_sig"] = sig.strip()
        self.save()

    @property
    def only_1g1r(self) -> bool:
        return bool(self._data.get("only_1g1r", True))

    @only_1g1r.setter
    def only_1g1r(self, enabled: bool) -> None:
        self._data["only_1g1r"] = bool(enabled)
        self.save()

    @property
    def use_gl_fallback(self) -> bool:
        return bool(self._data.get("use_gl_fallback", False))

    @use_gl_fallback.setter
    def use_gl_fallback(self, enabled: bool) -> None:
        self._data["use_gl_fallback"] = bool(enabled)
        self.save()

    @property
    def graphics_profile(self) -> str:
        val = str(self._data.get("graphics_profile", "auto")).strip().lower()
        return val if val in ("auto", "low", "medium", "high") else "auto"

    @graphics_profile.setter
    def graphics_profile(self, mode: str) -> None:
        normalized = mode.strip().lower()
        self._data["graphics_profile"] = (
            normalized if normalized in ("auto", "low", "medium", "high") else "auto"
        )
        self.save()


class ResolverManager:
    """Resolves ROM & BIOS download sources across 4 cascading levels:

    1. Local cache (~/.local/share/retrovault/roms/<system>/)
    2. Configured sources in sources.json (http_index / archive_org by hash or name)
    3. Internet Archive auto-discovery (advancedsearch.php + metadata/<id> + SQLite cache)
    4. Selective single-file BitTorrent sources (torrent_index + bencode + aria2c)
    """

    def __init__(
        self,
        paths: AppPaths,
        db: Database,
        source_manager: SourceManager,
        settings: UserSettingsStore | None = None,
    ) -> None:
        self.paths = paths
        self.db = db
        self.source_manager = source_manager
        self.settings = settings or UserSettingsStore(paths.settings_path)
        self._source_candidates_cache: dict[str, list[RemoteFileCandidate]] = {}
        self._torrent_files_cache: dict[str, list[TorrentFileEntry]] = {}

    def invalidate_memory_cache(self) -> None:
        self._source_candidates_cache.clear()
        self._torrent_files_cache.clear()

    def build_cookie_jar(self, url: str) -> httpx.Cookies | None:
        """Build domain-scoped httpx.Cookies jar so Archive.org cookies survive 302 redirects to ia*.archive.org."""
        if not is_archive_org_url(url):
            return None
        auth = self.settings.get_archive_auth()
        if not auth.is_configured:
            return None
        jar = httpx.Cookies()
        jar.set("logged-in-user", auth.logged_in_user, domain=".archive.org", path="/")
        jar.set("logged-in-sig", auth.logged_in_sig, domain=".archive.org", path="/")
        return jar

    def build_request_headers(self, url: str) -> dict[str, str]:
        """Return HTTP headers, attaching Internet Archive session cookies ONLY for archive.org."""
        headers = {"User-Agent": "RetroVault/1.1 (+https://github.com/retrovault)"}
        if is_archive_org_url(url):
            auth = self.settings.get_archive_auth()
            if auth.is_configured:
                headers["Cookie"] = (
                    f"logged-in-user={auth.logged_in_user}; "
                    f"logged-in-sig={auth.logged_in_sig}"
                )
        return headers

    async def test_archive_session_async(
        self,
        client: httpx.AsyncClient | None = None,
    ) -> tuple[bool, str]:
        """Verify whether the configured Internet Archive cookies authenticate cleanly."""
        auth = self.settings.get_archive_auth()
        if not auth.is_configured:
            return (
                False,
                "Introduce las cookies 'logged-in-user' y 'logged-in-sig' de archive.org primero.",
            )

        owns = client is None
        http_client = client or httpx.AsyncClient(timeout=15.0, follow_redirects=True)
        try:
            headers = self.build_request_headers(ARCHIVE_ACCOUNT_CHECK_URL)
            resp = await http_client.get(ARCHIVE_ACCOUNT_CHECK_URL, headers=headers)
            if resp.status_code in (401, 403):
                return (
                    False,
                    "Sesión rechazada por archive.org (HTTP 401/403). Renueva tus cookies.",
                )
            resp.raise_for_status()
            data = resp.json()
            if data.get("success") and data.get("value"):
                screenname = data["value"].get("screenname") or auth.logged_in_user
                return (True, f"Sesión válida en Internet Archive como «{screenname}».")
            return (
                False,
                "Las cookies no corresponden a una sesión activa de Internet Archive.",
            )
        except httpx.HTTPError as exc:
            return (False, f"No se pudo conectar con archive.org: {exc}")
        except Exception as exc:
            return (False, f"Error verificando sesión de archive.org: {exc}")
        finally:
            if owns:
                await http_client.aclose()

    async def resolve_game_source_async(
        self,
        game: GameEntry,
        system: SystemConfig,
        on_status: Callable[[str], None] | None = None,
        cancel_token: CancelToken | None = None,
        client: httpx.AsyncClient | None = None,
        exclude_identifiers: set[str] | None = None,
    ) -> ResolvedSource:
        """Execute the 4-level cascade to locate a downloadable or cached ROM for `game`."""
        # --- LEVEL 1: Local Cache ---
        local = self._find_local_rom(game, system)
        if local is not None:
            return ResolvedSource(
                source_level=1,
                source_name="Caché local SSD",
                filename=local.name,
                local_path=local,
                size_bytes=local.stat().st_size,
            )

        owns = client is None
        http_client = client or httpx.AsyncClient(
            timeout=httpx.Timeout(30.0, connect=10.0),
            follow_redirects=True,
            cookies=self.build_cookie_jar("https://archive.org/"),
        )
        try:
            # --- LEVEL 2: Already known URL or configured sources.json ---
            if game.download_url and not exclude_identifiers:
                cached_url_ok = True
                if is_archive_org_url(game.download_url):
                    parts = [p for p in urlparse(game.download_url).path.split("/") if p]
                    arch_ident = parts[1] if len(parts) >= 2 and parts[0] == "download" else ""
                    if arch_ident and not is_valid_archive_item_for_system(
                        arch_ident, game.filename, system.id, require_positive_match=False
                    ):
                        logger.warning(
                            "Descartando URL previa incompatible (%s) para %s; re-resolviendo fuente.",
                            game.download_url,
                            system.id,
                        )
                        cached_url_ok = False
                if cached_url_ok:
                    return ResolvedSource(
                        source_level=2,
                        source_name=f"Fuente {game.source_id}",
                        filename=game.filename,
                        url=game.download_url,
                        size_bytes=game.size_bytes,
                    )

            if on_status:
                on_status("Buscando fuente en sources.json...")
            level2 = await self._resolve_from_configured_sources(
                game, system, http_client, cancel_token
            )
            if level2 is not None:
                if game.id is not None and level2.url:
                    self.db.set_download_url(
                        game.id,
                        level2.url,
                        level2.filename,
                        Path(level2.filename).suffix.lower(),
                        level2.size_bytes,
                    )
                return level2

            # --- LEVEL 3: Internet Archive Auto-Discovery (with SQLite Collection Cache) ---
            if on_status:
                on_status("Buscando fuente en Internet Archive...")
            level3 = await self._resolve_from_archive_search(
                game,
                system,
                http_client,
                cancel_token,
                exclude_identifiers=exclude_identifiers,
            )
            if level3 is not None:
                if game.id is not None and level3.url:
                    self.db.set_download_url(
                        game.id,
                        level3.url,
                        level3.filename,
                        Path(level3.filename).suffix.lower(),
                        level3.size_bytes,
                    )
                return level3

            # --- LEVEL 4: Selective Single-File Torrent (torrent_index -> aria2c) ---
            if on_status:
                on_status("Buscando coincidencia en fuentes torrent_index...")
            level4 = await self._resolve_from_torrent_sources(
                game, system, http_client, cancel_token
            )
            if level4 is not None:
                return level4

            raise DownloadError(
                f"No se encontró ninguna fuente automática disponible para «{game.title}» "
                f"({system.short_name}). Puedes añadir un espejo HTTP (Myrient/Apache/Nginx), "
                "una colección de Internet Archive o un índice .torrent en Ajustes > Fuentes."
            )
        finally:
            if owns:
                await http_client.aclose()

    def _find_local_rom(self, game: GameEntry, system: SystemConfig) -> Path | None:
        if game.local_path and Path(game.local_path).is_file():
            return Path(game.local_path)
        sys_dir = self.paths.roms_dir / system.id
        if not sys_dir.is_dir():
            return None

        direct = sys_dir / Path(game.filename).name
        if direct.is_file():
            return direct

        target_canon = game.canonical_title or extract_canonical_title(game.title)
        allowed = set(system.extensions)
        matches: list[Path] = []
        for path in sys_dir.rglob("*"):
            if not path.is_file() or path.name.startswith("."):
                continue
            if path.suffix.lower() not in allowed:
                continue
            if (
                path.name.lower() == game.filename.lower()
                or extract_canonical_title(path.name) == target_canon
            ):
                matches.append(path)
        if not matches:
            return None
        matches.sort(key=lambda p: system.extension_priority(p.suffix.lower()))
        return matches[0]

    async def _resolve_from_configured_sources(
        self,
        game: GameEntry,
        system: SystemConfig,
        client: httpx.AsyncClient,
        cancel_token: CancelToken | None,
    ) -> ResolvedSource | None:
        target_clean = game.clean_title.lower()
        target_canon = (game.canonical_title or extract_canonical_title(game.title)).lower()

        for src in self.source_manager.sources:
            if cancel_token and cancel_token.is_cancelled:
                return None
            if not src.get("enabled", True):
                continue
            stype = str(src.get("type", ""))
            if stype not in ("http_index", "archive_org"):
                continue
            if src.get("system_id") and src.get("system_id") != system.id:
                continue

            src_id = str(src.get("id", stype))
            candidates = self._source_candidates_cache.get(src_id)
            if candidates is None:
                try:
                    extra_hdrs = (
                        self.build_request_headers("https://archive.org/metadata/")
                        if stype == "archive_org"
                        else None
                    )
                    candidates = await self.source_manager.fetch_source_candidates(
                        src, client, extra_headers=extra_hdrs
                    )
                    self._source_candidates_cache[src_id] = candidates
                except Exception as exc:
                    logger.warning("Error consultando fuente '%s': %s", src_id, exc)
                    continue

            match = self._pick_best_candidate(
                candidates=candidates,
                system=system,
                target_clean=target_clean,
                target_canon=target_canon,
                target_filename=game.filename,
                crc32=game.crc32,
                md5=game.md5,
                sha1=game.sha1,
                exact_filename_only=(system.id == "arcade"),
            )
            if match is not None:
                return ResolvedSource(
                    source_level=2,
                    source_name=str(src.get("name", src_id)),
                    filename=match.filename,
                    url=match.url,
                    size_bytes=match.size_bytes,
                )
        return None

    async def _resolve_from_archive_search(
        self,
        game: GameEntry,
        system: SystemConfig,
        client: httpx.AsyncClient,
        cancel_token: CancelToken | None,
        exclude_identifiers: set[str] | None = None,
    ) -> ResolvedSource | None:
        target_clean = game.clean_title.lower()
        target_canon = (game.canonical_title or extract_canonical_title(game.title)).lower()
        if system.id == "pc_dos":
            dos_norm = _normalize_dos_search_title(game.title)
            target_canon = extract_canonical_title(dos_norm).lower()
        excluded = set(exclude_identifiers or ())
        auth_ok = self.settings.get_archive_auth().is_configured

        rejected_urls: set[str] = set()

        def _usable_hits(hits: list[CachedArchiveFile]) -> list[CachedArchiveFile]:
            filtered = [
                h
                for h in hits
                if h.download_url not in rejected_urls
                and is_valid_archive_item_for_system(
                    h.identifier, h.filename, system.id, require_positive_match=False
                )
            ]
            if auth_ok:
                return filtered
            return [h for h in filtered if not h.is_private]

        async def _probe_xbox_hit(hit: CachedArchiveFile) -> str:
            """Return 'xiso', 'redump', 'invalid', or 'unknown' via 20-byte HTTP Range probe."""
            if system.id != "xbox" or hit.extension not in (".iso", ".xiso"):
                return "unknown"
            return await self._probe_remote_xbox_iso(hit.download_url, client)

        # 3a. Instant SQLite lookup in previously discovered Internet Archive collections
        cached_hits = self.db.find_cached_archive_files(
            system_id=system.id,
            clean_name=target_clean,
            canonical_name=target_canon,
            filename=game.filename,
            crc32=game.crc32,
            md5=game.md5,
            sha1=game.sha1,
            exact_filename_only=(system.id == "arcade"),
            exclude_identifiers=excluded,
        )
        usable_cached = _usable_hits(cached_hits)
        if usable_cached:
            remaining = list(usable_cached)
            fallback_redump: CachedArchiveFile | None = None
            while remaining:
                best = self._pick_best_cached_archive(remaining, system, target_clean)
                if best is None:
                    break
                remaining = [h for h in remaining if h.download_url != best.download_url]
                kind = await _probe_xbox_hit(best)
                if kind == "invalid":
                    rejected_urls.add(best.download_url)
                    logger.warning(
                        "Descartando ISO en caché '%s' (%s): no contiene firma Xbox XISO válida.",
                        best.filename,
                        best.identifier,
                    )
                    continue
                if kind == "redump":
                    if fallback_redump is None:
                        fallback_redump = best
                    continue
                return ResolvedSource(
                    source_level=3,
                    source_name=f"Internet Archive ({best.identifier})",
                    filename=best.filename,
                    url=best.download_url,
                    size_bytes=best.size_bytes,
                    archive_identifier=best.identifier,
                )
            if fallback_redump is not None:
                return ResolvedSource(
                    source_level=3,
                    source_name=f"Internet Archive ({fallback_redump.identifier})",
                    filename=fallback_redump.filename,
                    url=fallback_redump.download_url,
                    size_bytes=fallback_redump.size_bytes,
                    archive_identifier=fallback_redump.identifier,
                )

        # 3b. Query archive.org/advancedsearch.php:
        #     Split into (A) public console collections (sorted by downloads) and
        #     (B) targeted per-game query (sorted by relevance so exact uploads rank #1!)
        #     so console bundles NEVER crowd out/truncate per-game matches!
        collection_queries: list[str] = []
        base_queries = list(system.archive_queries) or [f'"{system.name}" romset']
        for q in base_queries[:2]:
            collection_queries.append(
                f"({q}) AND NOT access-restricted-item:true AND mediatype:(software OR data)"
            )

        game_queries: list[str] = []
        if system.id == "arcade":
            rom_stem = Path(game.filename).stem
            game_queries.append(
                f'("{game.filename}" OR "{rom_stem}") AND ("fbneo" OR "neogeo" OR "neo-geo" OR "arcade") '
                "AND NOT access-restricted-item:true AND mediatype:(software OR data)"
            )
        elif system.id == "pc_dos":
            dos_title = _normalize_dos_search_title(game.title).replace('"', "").strip()
            short_dos = " ".join(dos_title.split()[:5])
            if short_dos:
                game_queries.append(
                    f'collection:softwarelibrary_msdos_games AND title:"{short_dos}" '
                    "AND NOT access-restricted-item:true"
                )
                game_queries.append(
                    f'title:"{short_dos}" AND ("MS-DOS" OR "DOSBox" OR "eXoDOS") '
                    "AND NOT access-restricted-item:true AND mediatype:(software OR data)"
                )
        else:
            search_title = target_canon.replace('"', "").strip()
            if search_title:
                short_search = " ".join(search_title.split()[:5])
                raw_parts = [p.strip() for p in system.name.split("/") if p.strip()]
                sys_terms: list[str] = []
                if raw_parts:
                    sys_terms.append(raw_parts[0])
                    for part in raw_parts[1:]:
                        if len(part.split()) == 1 and len(raw_parts[0].split()) >= 2:
                            sys_terms.append(f"{raw_parts[0]} {part}")
                        elif len(part) >= 3:
                            sys_terms.append(part)
                if system.short_name and system.short_name not in sys_terms:
                    sys_terms.append(system.short_name)
                sys_expr = " OR ".join(f'"{t}"' for t in sys_terms[:3])
                if system.id == "xbox":
                    game_queries.append(
                        f'title:"{short_search}" AND title:("Xbox" OR "XISO") '
                        'AND NOT title:("Xbox 360" OR "PS2" OR "PlayStation" OR "GameCube" OR "Wii") '
                        "AND NOT access-restricted-item:true AND mediatype:(software OR data)"
                    )
                    game_queries.append(
                        f'"{short_search}" AND ("Microsoft Xbox" OR "Xbox") AND ("xiso" OR "xemu" OR "redump") '
                        'AND NOT title:("Xbox 360" OR "PS2" OR "PlayStation" OR "GameCube" OR "Wii") '
                        "AND NOT access-restricted-item:true AND mediatype:(software OR data)"
                    )
                else:
                    if system.is_3d_heavy and system.id in ("wii", "gamecube", "ps1", "ps2", "psp", "dreamcast"):
                        fmt_terms = " OR ".join(
                            f'"{ext.lstrip(".")}"'
                            for ext in system.extensions[:3]
                            if ext not in (".zip", ".7z")
                        )
                        game_queries.append(
                            f'"{short_search}" AND ({sys_expr}) '
                            f"AND ({fmt_terms}) AND NOT access-restricted-item:true AND mediatype:(software OR data)"
                        )
                    game_queries.append(
                        f'"{short_search}" AND ({sys_expr}) '
                        "AND NOT access-restricted-item:true AND mediatype:(software OR data)"
                    )

        if auth_ok:
            collection_queries.append(f"({base_queries[0]}) AND mediatype:(software OR data)")

        discovered_collection_ids: list[tuple[str, str]] = []
        discovered_game_ids: list[tuple[str, str]] = []
        seen_ids: set[str] = set(excluded)

        async def _run_search(
            full_q: str, target_list: list[tuple[str, str]], sort_by_downloads: bool, rows: int
        ) -> None:
            params: dict[str, Any] = {
                "q": full_q,
                "fl[]": ["identifier", "title"],
                "rows": str(rows),
                "output": "json",
            }
            if sort_by_downloads:
                params["sort[]"] = "downloads desc"
            try:
                resp = await client.get(
                    ARCHIVE_SEARCH_URL,
                    params=params,
                    headers=self.build_request_headers(ARCHIVE_SEARCH_URL),
                    timeout=20.0,
                )
                resp.raise_for_status()
                docs = resp.json().get("response", {}).get("docs", [])
                for doc in docs:
                    ident = str(doc.get("identifier", "")).strip()
                    if ident and ident not in seen_ids:
                        seen_ids.add(ident)
                        target_list.append((ident, str(doc.get("title", ident))))
            except httpx.HTTPError as exc:
                logger.warning("Error consultando archive.org advancedsearch: %s", exc)

        for q in collection_queries:
            if cancel_token and cancel_token.is_cancelled:
                return None
            await _run_search(q, discovered_collection_ids, sort_by_downloads=True, rows=5)

        for q in game_queries:
            if cancel_token and cancel_token.is_cancelled:
                return None
            await _run_search(q, discovered_game_ids, sort_by_downloads=False, rows=8)

        # Guarantee BOTH top per-game uploads AND top console collections are inspected!
        discovered_ids = discovered_game_ids[:12] + discovered_collection_ids[:8]

        # 3c. Inspect metadata/<identifier>, cache file indexes in SQLite, prefer native public hits
        allowed_exts = set(system.extensions)
        saw_locked_auth = False
        locked_ident = ""
        deferred_archive_hit: CachedArchiveFile | None = None
        deferred_redump_hit: CachedArchiveFile | None = None
        deferred_private_hit: CachedArchiveFile | None = None

        for identifier, col_title in discovered_ids[:20]:
            if cancel_token and cancel_token.is_cancelled:
                return None
            if not is_valid_archive_item_for_system(
                identifier, col_title, system.id, require_positive_match=True
            ):
                logger.debug(
                    "Omitiendo ítem '%s' (%s) por no corresponder a %s.",
                    identifier,
                    col_title,
                    system.id,
                )
                continue
            if self.db.has_cached_archive_collection(identifier):
                continue

            meta_url = f"{ARCHIVE_METADATA_BASE}/{quote(identifier, safe='')}"
            try:
                resp = await client.get(
                    meta_url,
                    headers=self.build_request_headers(meta_url),
                    timeout=25.0,
                )
                if resp.status_code in (401, 403):
                    saw_locked_auth = True
                    locked_ident = identifier
                    continue
                resp.raise_for_status()
                payload = resp.json()
            except Exception as exc:
                logger.debug("No se pudo leer metadata de %s: %s", identifier, exc)
                continue

            raw_candidates = parse_archive_org_metadata(payload, identifier)
            valid_files: list[CachedArchiveFile] = []
            dos_zip_cands = (
                [
                    c
                    for c in raw_candidates
                    if Path(c.filename).suffix.lower() in (".zip", ".dosz")
                    and not any(
                        bad in c.filename.lower()
                        for bad in ("_jp2.zip", "manual", "soundtrack", "screenshot", "cover")
                    )
                ]
                if system.id == "pc_dos"
                else []
            )
            col_title_low = col_title.lower()
            is_single_dos_item = (
                system.id == "pc_dos"
                and 1 <= len(dos_zip_cands) <= 3
                and not any(
                    pack_kw in col_title_low
                    for pack_kw in ("collection", "exodos", "romset", "complete", "pack")
                )
            )
            item_dos_canon = (
                extract_canonical_title(_strip_dos_archive_noise(col_title))
                if is_single_dos_item
                else ""
            )

            for cand in raw_candidates:
                ext = Path(cand.filename).suffix.lower()
                if ext not in allowed_exts:
                    continue
                if system.id == "pc_dos":
                    fn_low = cand.filename.lower()
                    if ext not in (".zip", ".dosz", ".7z") or any(
                        bad in fn_low
                        for bad in ("_jp2.zip", "manual", "soundtrack", "screenshot", "cover", "_thumb")
                    ):
                        continue
                # For heavy 3D disc systems (Wii/GC/PS1/PS2/PSP/DC/Xbox), skip obvious non-game or other-console files
                if system.is_3d_heavy:
                    fn_low = cand.filename.lower()
                    if system.id == "xbox" and any(
                        bad in fn_low for bad in ("xbox 360", "xbox360", "(x360)", "[x360]", "manual", "_jp2.zip")
                    ):
                        continue
                    if ext in (".zip", ".7z") and any(
                        bad in fn_low
                        for bad in (
                            "(super nintendo)",
                            "(super nes)",
                            "(snes)",
                            "(nes)",
                            "(famicom)",
                            "(super famicom)",
                            "[ps3]",
                            "_jp2.zip",
                            "manual",
                        )
                    ):
                        continue
                _, clean_n = normalize_game_title(cand.filename)
                canon_n = extract_canonical_title(cand.filename)
                if is_single_dos_item and item_dos_canon and canon_n != target_canon:
                    # Single-game MS-DOS Archive.org items often use 8.3 zip names like MONKEY.zip
                    canon_n = item_dos_canon
                    _, clean_n = normalize_game_title(_strip_dos_archive_noise(col_title))
                valid_files.append(
                    CachedArchiveFile(
                        identifier=identifier,
                        system_id=system.id,
                        filename=cand.filename,
                        clean_name=clean_n,
                        canonical_name=canon_n,
                        extension=ext,
                        download_url=cand.url,
                        size_bytes=cand.size_bytes,
                        crc32=cand.crc32,
                        md5=cand.md5,
                        sha1=cand.sha1,
                        is_private=cand.is_private,
                    )
                )

            if valid_files:
                self.db.cache_archive_collection(identifier, system.id, col_title, valid_files)
                hits = self.db.find_cached_archive_files(
                    system_id=system.id,
                    clean_name=target_clean,
                    canonical_name=target_canon,
                    filename=game.filename,
                    crc32=game.crc32,
                    md5=game.md5,
                    sha1=game.sha1,
                    exact_filename_only=(system.id == "arcade"),
                    exclude_identifiers=excluded,
                )
                public_hits = [
                    h
                    for h in hits
                    if not h.is_private
                    and h.download_url not in rejected_urls
                    and is_valid_archive_item_for_system(
                        h.identifier, h.filename, system.id, require_positive_match=False
                    )
                ]
                if public_hits:
                    remaining_pub = list(public_hits)
                    while remaining_pub:
                        best = self._pick_best_cached_archive(remaining_pub, system, target_clean)
                        if best is None:
                            break
                        remaining_pub = [h for h in remaining_pub if h.download_url != best.download_url]
                        xbox_kind = await _probe_xbox_hit(best)
                        if xbox_kind == "invalid":
                            rejected_urls.add(best.download_url)
                            logger.warning(
                                "Descartando '%s' (%s): no es una ISO Xbox válida para xemu.",
                                best.filename,
                                best.identifier,
                            )
                            continue
                        if xbox_kind == "redump":
                            if deferred_redump_hit is None:
                                deferred_redump_hit = best
                            continue
                        if system.keep_compressed or best.extension not in (".zip", ".7z"):
                            # Native format (e.g. .rvz, .wbfs, .chd, verified .iso/.xiso) or arcade .zip
                            return ResolvedSource(
                                source_level=3,
                                source_name=f"Internet Archive ({best.identifier})",
                                filename=best.filename,
                                url=best.download_url,
                                size_bytes=best.size_bytes,
                                archive_identifier=best.identifier,
                            )
                        if deferred_archive_hit is None:
                            deferred_archive_hit = best
                        break
                else:
                    private_hits = [
                        h
                        for h in hits
                        if h.is_private
                        and h.download_url not in rejected_urls
                        and is_valid_archive_item_for_system(
                            h.identifier, h.filename, system.id, require_positive_match=False
                        )
                    ]
                    if private_hits:
                        saw_locked_auth = True
                        locked_ident = identifier
                        if auth_ok and deferred_private_hit is None:
                            deferred_private_hit = self._pick_best_cached_archive(
                                private_hits, system, target_clean
                            )

        if deferred_redump_hit is not None:
            return ResolvedSource(
                source_level=3,
                source_name=f"Internet Archive ({deferred_redump_hit.identifier})",
                filename=deferred_redump_hit.filename,
                url=deferred_redump_hit.download_url,
                size_bytes=deferred_redump_hit.size_bytes,
                archive_identifier=deferred_redump_hit.identifier,
            )

        if deferred_archive_hit is not None:
            return ResolvedSource(
                source_level=3,
                source_name=f"Internet Archive ({deferred_archive_hit.identifier})",
                filename=deferred_archive_hit.filename,
                url=deferred_archive_hit.download_url,
                size_bytes=deferred_archive_hit.size_bytes,
                archive_identifier=deferred_archive_hit.identifier,
            )

        if deferred_private_hit is not None:
            return ResolvedSource(
                source_level=3,
                source_name=f"Internet Archive ({deferred_private_hit.identifier})",
                filename=deferred_private_hit.filename,
                url=deferred_private_hit.download_url,
                size_bytes=deferred_private_hit.size_bytes,
                archive_identifier=deferred_private_hit.identifier,
            )

        if saw_locked_auth:
            raise ArchiveAuthRequiredError(
                f"La colección '{locked_ident}' en Internet Archive requiere sesión gratuita o está restringida. "
                "Configura tus cookies (logged-in-user y logged-in-sig) en Ajustes > Internet Archive."
            )
        return None

    async def _probe_remote_xbox_iso(self, url: str, client: httpx.AsyncClient) -> str:
        """Probe 20 bytes at 0x10000 (XISO) and 0x18310000 (Redump) before downloading a multi-GB Xbox ISO."""
        base_headers = self.build_request_headers(url)
        cookies = self.build_cookie_jar(url)
        magic_len = len(XBOX_XISO_MAGIC)

        async def _read_range(offset: int) -> tuple[int, bytes]:
            hdrs = dict(base_headers)
            hdrs["Range"] = f"bytes={offset}-{offset + magic_len - 1}"
            try:
                resp = await client.get(
                    url,
                    headers=hdrs,
                    cookies=cookies,
                    timeout=12.0,
                    follow_redirects=True,
                )
                return resp.status_code, resp.content[:magic_len]
            except Exception as exc:
                logger.debug("No se pudo verificar cabecera XISO remota (%s): %s", url, exc)
                return 0, b""

        status, chunk = await _read_range(XBOX_XISO_OFFSET)
        if status != 206 or len(chunk) < magic_len:
            return "unknown"
        if chunk == XBOX_XISO_MAGIC:
            return "xiso"

        # Check Redump full Xbox DVD offset (387 MiB video partition + 0x10000)
        status_r, chunk_r = await _read_range(XBOX_REDUMP_MAGIC_OFFSET)
        if status_r == 206 and chunk_r == XBOX_XISO_MAGIC:
            return "redump"
        return "invalid"

    async def _resolve_from_torrent_sources(
        self,
        game: GameEntry,
        system: SystemConfig,
        client: httpx.AsyncClient,
        cancel_token: CancelToken | None,
    ) -> ResolvedSource | None:
        target_clean = game.clean_title.lower()
        target_canon = (game.canonical_title or extract_canonical_title(game.title)).lower()
        allowed_exts = set(system.extensions)

        for src in self.source_manager.sources:
            if cancel_token and cancel_token.is_cancelled:
                return None
            if not src.get("enabled", True) or src.get("type") != "torrent_index":
                continue
            if src.get("system_id") and src.get("system_id") != system.id:
                continue

            torrent_path = await self._ensure_torrent_file(src, client, cancel_token)
            if torrent_path is None:
                continue

            cache_key = str(torrent_path.resolve())
            entries = self._torrent_files_cache.get(cache_key)
            if entries is None:
                try:
                    entries = parse_torrent_files(torrent_path)
                    self._torrent_files_cache[cache_key] = entries
                except Exception as exc:
                    logger.warning("Error leyendo archivo torrent '%s': %s", torrent_path, exc)
                    continue

            matches: list[tuple[int, int, TorrentFileEntry]] = []
            for entry in entries:
                ext = Path(entry.filename).suffix.lower()
                if ext not in allowed_exts:
                    continue
                _, clean_n = normalize_game_title(entry.filename)
                canon_n = extract_canonical_title(entry.filename)
                if entry.filename.lower() == game.filename.lower() or clean_n == target_clean:
                    match_tier = 0
                elif canon_n == target_canon:
                    match_tier = 1
                else:
                    continue
                matches.append((match_tier, system.extension_priority(ext), entry))

            if matches:
                matches.sort(key=lambda tup: (tup[0], tup[1], tup[2].file_index))
                chosen = matches[0][2]
                return ResolvedSource(
                    source_level=4,
                    source_name=f"Torrent ({src.get('name', torrent_path.name)})",
                    filename=chosen.filename,
                    size_bytes=chosen.size_bytes,
                    torrent_path=torrent_path,
                    torrent_file_index=chosen.file_index,
                )
        return None

    async def _ensure_torrent_file(
        self,
        src: dict[str, Any],
        client: httpx.AsyncClient,
        cancel_token: CancelToken | None,
    ) -> Path | None:
        local_raw = str(src.get("torrent_path", "")).strip()
        if local_raw:
            local_p = Path(local_raw).expanduser()
            if local_p.is_file():
                return local_p

        url = str(src.get("url", "")).strip()
        if not url:
            return None

        src_id = str(src.get("id", "source"))
        cached_torrent = self.paths.torrents_dir / f"{src_id}.torrent"
        if cached_torrent.is_file():
            return cached_torrent

        try:
            return await download_file_async(
                url=url,
                dest_path=cached_torrent,
                task_id=f"torrent_meta:{src_id}",
                label=f"Índice {src_id}.torrent",
                cancel_token=cancel_token,
                client=client,
                headers=self.build_request_headers(url),
            )
        except Exception as exc:
            logger.warning("No se pudo descargar el índice torrent %s: %s", url, exc)
            return None

    async def resolve_bios_urls_async(
        self,
        filename: str,
        expected_md5: str,
        client: httpx.AsyncClient | None = None,
    ) -> list[str]:
        """Auto-discover candidate BIOS URLs via bios_sources and public Internet Archive items."""
        urls: list[str] = []
        owns = client is None
        http_client = client or httpx.AsyncClient(
            timeout=25.0,
            follow_redirects=True,
            cookies=self.build_cookie_jar("https://archive.org/"),
        )
        try:
            # 1. Configured bios_sources in sources.json
            direct = await self.source_manager.find_bios_download_url(filename, http_client)
            if direct:
                urls.append(direct)

            # 2. Cached PUBLIC Internet Archive BIOS files in SQLite
            cached_public = self.db.find_cached_archive_bios(filename, expected_md5, only_public=True)
            for item in cached_public:
                if item.download_url not in urls:
                    urls.append(item.download_url)
            if urls:
                return urls

            # 3. Search Internet Archive: exact BIOS filename first, then targeted RetroArch/Libretro BIOS packs
            # (avoid unquoted/broad stem OR queries where underscores like "bios_CD_U" match Windows/OS X ISOs!)
            stem = Path(filename).stem
            bios_queries = [
                f'"{filename}" AND NOT access-restricted-item:true AND mediatype:(software OR data)',
                'title:("RetroArch" OR "Libretro") AND title:"BIOS" AND NOT access-restricted-item:true AND mediatype:(software OR data)',
                f'title:"{stem}" AND NOT access-restricted-item:true AND mediatype:(software OR data)',
            ]
            # Support hyphenated PlayStation BIOS model codes (e.g. scph39001 -> "SCPH-39001")
            stem_low = stem.lower()
            if stem_low.startswith("scph") and stem_low[4:].isdigit():
                hyphen_code = f"SCPH-{stem_low[4:]}"
                bios_queries.insert(
                    1,
                    f'"{hyphen_code}" AND NOT access-restricted-item:true AND mediatype:(software OR data)',
                )
            # Support Xbox / xemu BIOS packs (mcpx_1.0.bin, Complex_4627v1.03.bin)
            if "mcpx" in stem_low or "4627" in stem_low:
                bios_queries.insert(
                    1,
                    'title:("XBOX BIOS" OR "XEMU") AND NOT access-restricted-item:true AND mediatype:(software OR data)',
                )
            discovered: list[tuple[str, str]] = []
            seen_ids: set[str] = set()

            for q_expr in bios_queries:
                params = {
                    "q": q_expr,
                    "fl[]": ["identifier", "title"],
                    "sort[]": "downloads desc",
                    "rows": "6",
                    "output": "json",
                }
                try:
                    resp = await http_client.get(
                        ARCHIVE_SEARCH_URL,
                        params=params,
                        headers=self.build_request_headers(ARCHIVE_SEARCH_URL),
                        timeout=20.0,
                    )
                    resp.raise_for_status()
                    docs = resp.json().get("response", {}).get("docs", [])
                    for doc in docs:
                        ident = str(doc.get("identifier", "")).strip()
                        if ident and ident not in seen_ids:
                            seen_ids.add(ident)
                            discovered.append((ident, str(doc.get("title", ident))))
                except Exception as exc:
                    logger.debug("Error buscando BIOS en archive.org (%s): %s", q_expr[:40], exc)

            for ident, title in discovered[:12]:
                if self.db.has_cached_archive_collection(ident):
                    continue
                meta_url = f"{ARCHIVE_METADATA_BASE}/{quote(ident, safe='')}"
                try:
                    m_resp = await http_client.get(
                        meta_url,
                        headers=self.build_request_headers(meta_url),
                        timeout=20.0,
                    )
                    if m_resp.status_code != 200:
                        continue
                    cands = parse_archive_org_metadata(m_resp.json(), ident)
                except Exception:
                    continue

                bios_files: list[CachedArchiveFile] = []
                for c in cands:
                    ext = Path(c.filename).suffix.lower()
                    if ext not in (".bin", ".rom", ".zip", ".7z", ".bios"):
                        continue
                    _, clean_n = normalize_game_title(c.filename)
                    bios_files.append(
                        CachedArchiveFile(
                            identifier=ident,
                            system_id="_bios",
                            filename=c.filename,
                            clean_name=clean_n,
                            canonical_name=extract_canonical_title(c.filename),
                            extension=ext,
                            download_url=c.url,
                            size_bytes=c.size_bytes,
                            crc32=c.crc32,
                            md5=c.md5,
                            sha1=c.sha1,
                            is_private=c.is_private,
                        )
                    )
                if bios_files:
                    self.db.cache_archive_collection(ident, "_bios", title, bios_files)

            # Return public matches first, then private only as fallback
            for item in self.db.find_cached_archive_bios(filename, expected_md5, only_public=False):
                if item.download_url not in urls:
                    urls.append(item.download_url)
            return urls
        finally:
            if owns:
                await http_client.aclose()

    @staticmethod
    def _pick_best_candidate(
        candidates: list[RemoteFileCandidate],
        system: SystemConfig,
        target_clean: str,
        target_canon: str,
        target_filename: str = "",
        crc32: str = "",
        md5: str = "",
        sha1: str = "",
        exact_filename_only: bool = False,
    ) -> RemoteFileCandidate | None:
        allowed_exts = set(system.extensions)
        scored: list[tuple[int, int, RemoteFileCandidate]] = []
        crc_l, md5_l, sha1_l = crc32.lower(), md5.lower(), sha1.lower()
        fn_l = target_filename.lower()

        for cand in candidates:
            ext = Path(cand.filename).suffix.lower()
            if ext not in allowed_exts:
                continue
            if exact_filename_only:
                if fn_l and cand.filename.lower() == fn_l:
                    tier = 0
                elif (
                    (sha1_l and cand.sha1 == sha1_l)
                    or (md5_l and cand.md5 == md5_l)
                    or (crc_l and cand.crc32 == crc_l)
                ):
                    tier = 0
                else:
                    continue
            elif (
                (sha1_l and cand.sha1 == sha1_l)
                or (md5_l and cand.md5 == md5_l)
                or (crc_l and cand.crc32 == crc_l)
            ):
                tier = 0
            else:
                _, clean_n = normalize_game_title(cand.filename)
                canon_n = extract_canonical_title(cand.filename)
                if clean_n == target_clean:
                    tier = 1
                elif canon_n == target_canon:
                    tier = 2
                else:
                    continue
            xiso_bonus = 0 if (system.id == "xbox" and (".xiso." in cand.filename.lower() or cand.filename.lower().endswith(".xiso"))) else (1 if system.id == "xbox" else 0)
            scored.append((tier, xiso_bonus, system.extension_priority(ext), cand))

        if not scored:
            return None
        scored.sort(key=lambda t: (t[0], t[1], t[2]))
        return scored[0][3]

    @staticmethod
    def _pick_best_cached_archive(
        hits: list[CachedArchiveFile],
        system: SystemConfig,
        target_clean: str,
    ) -> CachedArchiveFile | None:
        if not hits:
            return None
        non_retail_tags = ("(demo)", "(beta)", "(proto)", "(sample)", "(pirate)", "(bootleg)")
        hits_sorted = sorted(
            hits,
            key=lambda f: (
                1 if f.is_private else 0,
                0 if f.clean_name == target_clean else 1,
                1 if any(tag in f.filename.lower() for tag in non_retail_tags) else 0,
                0
                if (
                    system.id == "xbox"
                    and (".xiso." in f.filename.lower() or f.filename.lower().endswith(".xiso"))
                )
                else (1 if system.id == "xbox" else 0),
                system.extension_priority(f.extension),
                f.filename.lower(),
            ),
        )
        return hits_sorted[0]
