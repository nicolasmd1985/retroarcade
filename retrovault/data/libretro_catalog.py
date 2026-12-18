"""Official libretro-database .dat downloader, ETag/Last-Modified cache, and progressive 1G1R indexer."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable
from urllib.parse import unquote, urlparse

import httpx

from retrovault.core.downloader import CancelToken
from retrovault.data.catalog_manager import CatalogManager, apply_1g1r_selection
from retrovault.data.database import Database
from retrovault.data.models import GameEntry, SystemConfig
from retrovault.data.source_manager import parse_dat_file
from retrovault.paths import AppPaths, atomic_write_text

logger = logging.getLogger("retrovault.libretro_catalog")

ProgressHook = Callable[[str, int, int, int, str], None]
# Args: (system_id, current_index_1based, total_systems, games_indexed_in_system, status_text)


@dataclass
class SystemDatSyncResult:
    """Result of syncing official libretro-database DAT(s) for one console."""

    system_id: str
    total_entries: int = 0
    primary_1g1r_entries: int = 0
    from_cache: bool = False
    error: str | None = None


@dataclass
class FullCatalogSyncReport:
    """Aggregate summary of syncing official libretro-database catalogs across consoles."""

    systems_synced: int = 0
    total_games: int = 0
    total_primary_1g1r: int = 0
    results: list[SystemDatSyncResult] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


class LibretroCatalogSyncer:
    """Downloads, caches (ETag/If-Modified-Since), and indexes official libretro-database DATs."""

    META_SYNCED_KEY = "libretro_catalog_synced"

    def __init__(
        self,
        paths: AppPaths,
        db: Database,
        catalog_manager: CatalogManager,
    ) -> None:
        self.paths = paths
        self.db = db
        self.catalog_manager = catalog_manager

    def is_catalog_synced(self) -> bool:
        return self.db.get_meta(self.META_SYNCED_KEY) == "1"

    def dat_cache_path(self, system_id: str, url: str) -> Path:
        """Return deterministic cache path under ~/.local/share/retrovault/dats/<system_id>/."""
        parsed = urlparse(url)
        raw_name = unquote(Path(parsed.path).name)
        if not raw_name or not raw_name.lower().endswith(".dat"):
            digest = hashlib.md5(url.encode("utf-8")).hexdigest()[:10]
            raw_name = f"{system_id}_{digest}.dat"
        safe_name = raw_name.replace("/", "_").replace("\\", "_")
        target_dir = self.paths.dats_dir / system_id
        target_dir.mkdir(parents=True, exist_ok=True)
        return target_dir / safe_name

    @staticmethod
    def _meta_path(dat_path: Path) -> Path:
        return dat_path.with_name(f"{dat_path.name}.meta.json")

    def _read_cache_headers(self, dat_path: Path) -> dict[str, str]:
        meta_file = self._meta_path(dat_path)
        if not dat_path.is_file() or not meta_file.is_file():
            return {}
        try:
            data = json.loads(meta_file.read_text(encoding="utf-8"))
        except Exception:
            return {}
        headers: dict[str, str] = {}
        if data.get("etag"):
            headers["If-None-Match"] = str(data["etag"])
        if data.get("last_modified"):
            headers["If-Modified-Since"] = str(data["last_modified"])
        return headers

    def _write_cache_headers(self, dat_path: Path, response: httpx.Response) -> None:
        meta = {
            "etag": response.headers.get("etag", ""),
            "last_modified": response.headers.get("last-modified", ""),
            "url": str(response.url),
        }
        atomic_write_text(self._meta_path(dat_path), json.dumps(meta, indent=2))

    async def fetch_dat_file(
        self,
        system_id: str,
        url: str,
        client: httpx.AsyncClient,
        force_refresh: bool = False,
    ) -> tuple[Path, bool]:
        """Fetch a .dat file with ETag/If-Modified-Since revalidation.

        Returns (local_dat_path, served_from_cache).
        Falls back gracefully to existing local cache if network is unreachable.
        """
        cache_path = self.dat_cache_path(system_id, url)
        headers = {"User-Agent": "RetroVault/1.1 (+https://github.com/libretro/libretro-database)"}
        if not force_refresh:
            headers.update(self._read_cache_headers(cache_path))

        try:
            resp = await client.get(url, headers=headers, follow_redirects=True, timeout=45.0)
            if resp.status_code == 304 and cache_path.is_file():
                return cache_path, True
            resp.raise_for_status()
            if not resp.content:
                raise ValueError(f"Archivo DAT vacío recibido desde {url}")

            tmp_path = cache_path.with_suffix(".dat.part")
            tmp_path.write_bytes(resp.content)
            tmp_path.replace(cache_path)
            self._write_cache_headers(cache_path, resp)
            return cache_path, False
        except httpx.HTTPError as exc:
            if cache_path.is_file():
                logger.warning(
                    "Red no disponible para %s (%s); usando DAT cacheado localmente.",
                    system_id,
                    exc,
                )
                return cache_path, True
            raise

    async def sync_system(
        self,
        system: SystemConfig,
        client: httpx.AsyncClient | None = None,
        force_refresh: bool = False,
    ) -> SystemDatSyncResult:
        """Download, parse, apply 1G1R, and index official libretro-database DATs for one console."""
        if not system.dat_urls:
            return SystemDatSyncResult(system_id=system.id)

        owns_client = client is None
        http_client = client or httpx.AsyncClient(
            timeout=httpx.Timeout(45.0, connect=12.0),
            follow_redirects=True,
        )
        all_entries: list[GameEntry] = []
        dat_paths: list[Path] = []
        any_downloaded = False
        source_id = f"libretro_db:{system.id}"
        try:
            for url in system.dat_urls:
                dat_path, from_cache = await self.fetch_dat_file(
                    system.id, url, http_client, force_refresh=force_refresh
                )
                dat_paths.append(dat_path)
                if not from_cache:
                    any_downloaded = True

            # Fast path: HTTP 304 Not Modified and DB already indexed -> skip redundant re-parsing!
            if (
                not any_downloaded
                and not force_refresh
                and self.db.count_games_by_source(source_id) > 0
            ):
                counts_all = self.db.get_system_counts(only_1g1r=False).get(system.id)
                counts_1g1r = self.db.get_system_counts(only_1g1r=True).get(system.id)
                return SystemDatSyncResult(
                    system_id=system.id,
                    total_entries=counts_all.total if counts_all else 0,
                    primary_1g1r_entries=counts_1g1r.total if counts_1g1r else 0,
                    from_cache=True,
                )

            for dat_path in dat_paths:
                parsed = await asyncio.to_thread(
                    parse_dat_file,
                    dat_path,
                    system,
                    source_id,
                    "",
                )
                all_entries.extend(parsed)

            if not all_entries:
                return SystemDatSyncResult(
                    system_id=system.id,
                    total_entries=0,
                    primary_1g1r_entries=0,
                    from_cache=not any_downloaded,
                )

            # Deduplicate identical clean_titles across multi-DAT consoles (e.g., NGP + NGPC)
            deduped: dict[str, GameEntry] = {}
            for entry in all_entries:
                prev = deduped.get(entry.clean_title)
                if prev is None or system.extension_priority(entry.extension) < system.extension_priority(prev.extension):
                    deduped[entry.clean_title] = entry

            entries_list = list(deduped.values())
            await asyncio.to_thread(apply_1g1r_selection, entries_list, system)
            await asyncio.to_thread(self.db.upsert_games, entries_list)
            total_all, primary_cnt = await asyncio.to_thread(
                self.catalog_manager.recompute_system_1g1r, system.id
            )
            return SystemDatSyncResult(
                system_id=system.id,
                total_entries=total_all,
                primary_1g1r_entries=primary_cnt,
                from_cache=not any_downloaded,
            )
        except Exception as exc:
            logger.warning("Error sincronizando DAT de %s: %s", system.id, exc)
            return SystemDatSyncResult(system_id=system.id, error=str(exc))
        finally:
            if owns_client:
                await http_client.aclose()

    async def sync_all_systems(
        self,
        systems: list[SystemConfig] | None = None,
        on_progress: ProgressHook | None = None,
        cancel_token: CancelToken | None = None,
        client: httpx.AsyncClient | None = None,
        force_refresh: bool = False,
    ) -> FullCatalogSyncReport:
        """Progressively sync all 22 consoles without blocking the Qt UI thread."""
        target_systems = systems if systems is not None else self.catalog_manager.systems_order
        total_sys = len(target_systems)
        report = FullCatalogSyncReport()

        owns_client = client is None
        http_client = client or httpx.AsyncClient(
            timeout=httpx.Timeout(45.0, connect=12.0),
            follow_redirects=True,
        )
        try:
            for idx, sys_cfg in enumerate(target_systems, start=1):
                if cancel_token and cancel_token.is_cancelled:
                    break
                if on_progress:
                    on_progress(
                        sys_cfg.id,
                        idx,
                        total_sys,
                        report.total_primary_1g1r,
                        f"Sincronizando catálogo oficial ({idx}/{total_sys}): {sys_cfg.short_name}...",
                    )
                res = await self.sync_system(
                    sys_cfg, client=http_client, force_refresh=force_refresh
                )
                report.results.append(res)
                if res.error:
                    report.errors.append(f"{sys_cfg.short_name}: {res.error}")
                else:
                    report.systems_synced += 1
                    report.total_games += res.total_entries
                    report.total_primary_1g1r += res.primary_1g1r_entries
                    if on_progress:
                        on_progress(
                            sys_cfg.id,
                            idx,
                            total_sys,
                            res.primary_1g1r_entries,
                            f"Catálogo {sys_cfg.short_name}: {res.primary_1g1r_entries} juegos 1G1R ({res.total_entries} totales)",
                        )
                # Yield cleanly to Qt/asyncio event loop so UI & DualSense stay 60fps responsive
                await asyncio.sleep(0)

            if report.systems_synced > 0 and not (cancel_token and cancel_token.is_cancelled):
                self.db.set_meta(self.META_SYNCED_KEY, "1")
        finally:
            if owns_client:
                await http_client.aclose()

        return report
