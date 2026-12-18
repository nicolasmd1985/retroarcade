"""Main console-mode window orchestrating DB, catalog, downloads, DualSense navigation, and Input Handoff."""

from __future__ import annotations

import asyncio
import logging
import shutil
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QCloseEvent, QKeyEvent, QKeySequence, QResizeEvent, QShortcut
from PySide6.QtWidgets import (
    QHBoxLayout,
    QMainWindow,
    QMessageBox,
    QVBoxLayout,
    QWidget,
)

from retrovault.core.bencode import download_from_torrent_async
from retrovault.core.bios_manager import BiosManager
from retrovault.core.core_manager import CoreManager
from retrovault.core.downloader import (
    CancelToken,
    DownloadCancelledError,
    DownloadError,
    HttpAuthError,
    InvalidRomArchiveError,
    download_file_async,
    extract_archive_async,
)
from retrovault.core.launcher import HybridLauncher, LaunchError
from retrovault.core.resolver_manager import (
    ArchiveAuthRequiredError,
    ResolverManager,
)
from retrovault.data.catalog_manager import CatalogManager
from retrovault.data.database import Database
from retrovault.data.libretro_catalog import LibretroCatalogSyncer
from retrovault.data.models import (
    BackendType,
    DownloadProgress,
    FilterMode,
    GameEntry,
    GamepadState,
    SystemConfig,
)
from retrovault.data.source_manager import SourceManager
from retrovault.input.gamepad_manager import (
    ACTION_BACK,
    ACTION_CONFIRM,
    ACTION_DOWN,
    ACTION_FAVORITE,
    ACTION_LEFT,
    ACTION_NEXT_SYSTEM,
    ACTION_PREV_SYSTEM,
    ACTION_RIGHT,
    ACTION_SEARCH,
    ACTION_SETTINGS,
    ACTION_UP,
    GamepadManager,
)
from retrovault.paths import AppPaths
from retrovault.ui.theme import format_bytes
from retrovault.ui.widgets.detail_panel import DetailPanel
from retrovault.ui.widgets.footer_bar import FooterBar
from retrovault.ui.widgets.game_grid import GameGridWidget
from retrovault.ui.widgets.settings_dialog import SettingsDialog
from retrovault.ui.widgets.sidebar import ConsoleSidebar
from retrovault.ui.widgets.top_bar import TopBar

logger = logging.getLogger("retrovault.ui")

MAX_CONCURRENT_DOWNLOADS = 2


@dataclass
class DownloadJob:
    """Tracked background ROM download or queued item."""

    game_id: int
    game: GameEntry
    system: SystemConfig
    token: CancelToken
    state: str = "queued"  # queued | resolving | downloading | extracting
    stage_text: str = "En cola..."
    stats_text: str = "Esperando turno..."
    percent: int = -1  # -1 = indeterminate, 0..100 = determinate
    auto_launch: bool = False


class MainWindow(QMainWindow):
    """RetroVault Console-Mode Main Window."""

    def __init__(
        self,
        paths: AppPaths,
        db: Database,
        source_manager: SourceManager,
        catalog_manager: CatalogManager,
        core_manager: CoreManager,
        bios_manager: BiosManager,
        launcher: HybridLauncher,
        gamepad_manager: GamepadManager,
        libretro_syncer: LibretroCatalogSyncer | None = None,
        resolver_manager: ResolverManager | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("RetroVault — Console Mode")
        self.setMinimumSize(1024, 640)
        self.resize(1366, 768)

        self.paths = paths
        self.db = db
        self.source_manager = source_manager
        self.catalog_manager = catalog_manager
        self.core_manager = core_manager
        self.bios_manager = bios_manager
        self.launcher = launcher
        self.gamepad_manager = gamepad_manager
        self.resolver_manager = resolver_manager or ResolverManager(paths, db, source_manager)
        if self.bios_manager.resolver is None:
            self.bios_manager.resolver = self.resolver_manager
        self.libretro_syncer = libretro_syncer or LibretroCatalogSyncer(paths, db, catalog_manager)

        self._current_system_id: str = "all"
        self._current_genre: str | None = None
        self._current_filter: FilterMode = FilterMode.ALL
        self._current_search: str = ""
        self._only_1g1r: bool = self.resolver_manager.settings.only_1g1r
        self._use_gl_fallback: bool = self.resolver_manager.settings.use_gl_fallback
        self.launcher.set_profile_mode(self.resolver_manager.settings.graphics_profile)
        self._max_concurrent_downloads: int = MAX_CONCURRENT_DOWNLOADS
        self._download_jobs: dict[int, DownloadJob] = {}
        self._active_download_ids: set[int] = set()
        self._launch_cancel_token: CancelToken | None = None
        self._launching_game_id: int | None = None
        self._launch_stage_text: str = ""
        self._launch_stats_text: str = ""
        self._launch_percent: int = -1
        self._asset_fix_token: CancelToken | None = None
        self._asset_fix_stage_text: str = ""
        self._asset_fix_stats_text: str = ""
        self._asset_fix_percent: int = -1
        self._catalog_sync_token: CancelToken | None = None
        self._active_tasks: set[asyncio.Task[object]] = set()
        self._boxart_tasks: set[asyncio.Task[object]] = set()
        self._boxart_generation: int = 0
        self._active_modal: SettingsDialog | None = None
        self._focus_zone: str = "grid"  # sidebar | grid | detail | search
        self._closed: bool = False

        # Debounce timer for live FTS5 search
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(90)
        self._search_timer.timeout.connect(self._reload_grid)

        # Owned auto-sync timer (stopped cleanly on closeEvent)
        self._autosync_timer = QTimer(self)
        self._autosync_timer.setSingleShot(True)
        self._autosync_timer.setInterval(250)
        self._autosync_timer.timeout.connect(self._maybe_auto_sync_official_catalog)

        self._build_ui()
        self._connect_signals()
        self._setup_shortcuts()

        # Reconcile local cache, seed free Homebrew catalog if empty, and populate UI
        self.db.verify_local_files()
        self.catalog_manager.seed_direct_sources_if_empty()
        if self.db.get_meta("arcade_1g1r_parent_v3") != "1":
            self.catalog_manager.recompute_system_1g1r("arcade")
            self.db.clear_archive_cache_for_system("_bios")
            self.db.clear_archive_cache_for_system("arcade")
            self.db.set_meta("arcade_1g1r_parent_v3", "1")
        self.launcher.ensure_retroarch_configs(use_gl_fallback=self._use_gl_fallback)
        self.launcher.ensure_dolphin_configs()
        self.launcher.ensure_pcsx2_configs()
        self.launcher.ensure_xemu_configs()
        self._refresh_sidebar_counts()
        self._reload_grid()

        # Start DualSense/SDL2 background polling safely
        self.gamepad_manager.start()
        self.game_grid.list_view.setFocus()

        # Trigger automatic non-blocking background sync of the 22 official DAT catalogs if not synced yet
        self._autosync_timer.start()

    def _build_ui(self) -> None:
        root = QWidget(self)
        self.setCentralWidget(root)

        main_layout = QVBoxLayout(root)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)

        self.top_bar = TopBar(only_1g1r=self._only_1g1r, parent=self)
        main_layout.addWidget(self.top_bar)

        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)

        self.sidebar = ConsoleSidebar(self.catalog_manager.systems_order, self)
        body.addWidget(self.sidebar)

        self.game_grid = GameGridWidget(
            systems=self.catalog_manager.systems,
            request_boxart=self._schedule_boxart_fetch,
            parent=self,
        )
        body.addWidget(self.game_grid, 1)

        self.detail_panel = DetailPanel(self)
        body.addWidget(self.detail_panel)

        main_layout.addLayout(body, 1)

        self.footer_bar = FooterBar(self)
        main_layout.addWidget(self.footer_bar)

    def _connect_signals(self) -> None:
        self.sidebar.system_selected.connect(self._on_system_selected)
        self.sidebar.genre_selected.connect(self._on_genre_selected)
        self.top_bar.search_changed.connect(self._on_search_changed)
        self.top_bar.filter_changed.connect(self._on_filter_changed)
        self.top_bar.toggle_1g1r_changed.connect(self._on_toggle_1g1r)
        self.top_bar.sync_catalog_requested.connect(self._start_sync_official_catalog)
        self.top_bar.settings_requested.connect(self.open_settings_dialog)

        self.game_grid.game_selected.connect(self._on_game_selected)
        self.game_grid.game_activated.connect(self._on_play_or_download)
        self.game_grid.sync_requested.connect(self._start_sync_official_catalog)
        self.game_grid.settings_requested.connect(self.open_settings_dialog)
        self.game_grid.reset_filters_requested.connect(self._reset_filters)

        self.detail_panel.play_or_download_requested.connect(self._on_play_or_download)
        self.detail_panel.cancel_game_download_requested.connect(self._cancel_download_job)
        self.detail_panel.stop_emulator_requested.connect(self._stop_active_emulator)
        self.detail_panel.favorite_toggled.connect(self._on_toggle_favorite)
        self.detail_panel.delete_cache_requested.connect(self._on_delete_local_cache)
        self.detail_panel.fix_bios_or_core_requested.connect(self._on_fix_system_assets)

        self.gamepad_manager.state_changed.connect(self._on_gamepad_state_changed)
        self.gamepad_manager.action_triggered.connect(self._on_gamepad_action)

    def _setup_shortcuts(self) -> None:
        QShortcut(QKeySequence("Ctrl+F"), self, activated=self._focus_search)
        QShortcut(QKeySequence("Ctrl+,"), self, activated=self.open_settings_dialog)
        QShortcut(QKeySequence("F10"), self, activated=self.open_settings_dialog)
        QShortcut(QKeySequence("PgUp"), self, activated=lambda: self.sidebar.step_system(-1))
        QShortcut(QKeySequence("PgDown"), self, activated=lambda: self.sidebar.step_system(1))

    def _track_task(self, coro: object) -> asyncio.Task[object] | None:
        """Spawn an asyncio task safely on the running qasync loop (graceful fallback in sync tests)."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            logger.debug("No hay bucle asyncio activo; omitiendo tarea asíncrona.")
            # Close unawaited coroutine cleanly to avoid RuntimeWarning
            if hasattr(coro, "close"):
                coro.close()  # type: ignore[union-attr]
            return None
        task = loop.create_task(coro)  # type: ignore[arg-type]
        self._active_tasks.add(task)
        task.add_done_callback(self._active_tasks.discard)
        return task

    def _refresh_sidebar_counts(self) -> None:
        counts = self.db.get_system_counts(only_1g1r=self._only_1g1r)
        self.sidebar.update_counts(counts)
        pc_genres = self.db.get_genre_counts("pc_dos", only_1g1r=self._only_1g1r)
        self.sidebar.update_genre_counts("pc_dos", pc_genres)

    def _cancel_pending_boxart(self) -> None:
        """Cancel all in-flight boxart downloads when changing console, filter, or search."""
        self._boxart_generation += 1
        for task in list(self._boxart_tasks):
            if not task.done():
                task.cancel()
        self._boxart_tasks.clear()

    def _reload_grid(self, preserve_game_id: int | None = None) -> None:
        self._cancel_pending_boxart()
        games = self.db.query_games(
            system_id=self._current_system_id,
            filter_mode=self._current_filter,
            search_query=self._current_search,
            only_1g1r=self._only_1g1r,
            genre=self._current_genre,
        )
        sys_cfg = self.catalog_manager.get_system(self._current_system_id)
        sys_name = sys_cfg.name if sys_cfg else "tu biblioteca"
        if self._current_genre:
            sys_name = f"{sys_name} · {self._current_genre}"
        self.game_grid.set_games(
            games=games,
            filter_mode=self._current_filter,
            search_query=self._current_search,
            system_name=sys_name,
            preserve_game_id=preserve_game_id,
        )

    def _on_toggle_1g1r(self, enabled: bool) -> None:
        self._only_1g1r = enabled
        self.resolver_manager.settings.only_1g1r = enabled
        self._refresh_sidebar_counts()
        self._reload_grid()
        mode_lbl = "1G1R (catálogo limpio)" if enabled else "Todas las regiones y clones"
        self.footer_bar.set_status(f"Modo de catálogo: {mode_lbl}")

    def _on_system_selected(self, system_id: str) -> None:
        self._current_system_id = system_id
        self._current_genre = None
        self._reload_grid()

    def _on_genre_selected(self, system_id: str, genre: str) -> None:
        self._current_system_id = system_id
        self._current_genre = genre or None
        self._reload_grid()
        if genre:
            self.footer_bar.set_status(f"PC Clásico (MS-DOS) · Género: {genre}")

    def _on_search_changed(self, text: str) -> None:
        self._current_search = text
        self._search_timer.start()

    def _on_filter_changed(self, mode: FilterMode) -> None:
        self._current_filter = mode
        self._reload_grid()

    def _reset_filters(self) -> None:
        self.top_bar.search_input.clear()
        self.top_bar.btn_all.setChecked(True)
        self._current_filter = FilterMode.ALL
        self._current_search = ""
        self._current_genre = None
        self.sidebar.select_system("all")
        self._current_system_id = "all"
        self._reload_grid()
        self.game_grid.list_view.setFocus()

    def _on_game_selected(self, game: GameEntry | None) -> None:
        if game is None:
            self.detail_panel.show_empty()
            return
        system = self.catalog_manager.get_system(game.system_id)
        if system is None:
            self.detail_panel.show_empty()
            return

        if system.backend == BackendType.DOLPHIN:
            backend_ok = self.core_manager.detect_dolphin().available
            core_ok = backend_ok
        elif system.backend == BackendType.PCSX2:
            backend_ok = self.core_manager.detect_pcsx2().available
            core_ok = backend_ok
        elif system.backend == BackendType.XEMU:
            backend_ok = self.core_manager.detect_xemu().available
            core_ok = backend_ok
        else:
            backend_ok = self.core_manager.detect_retroarch().available
            core_ok = self.core_manager.resolve_installed_core(system) is not None

        bios_results = self.bios_manager.check_system_bios(system)
        self.detail_panel.show_game(
            game=game,
            system=system,
            core_installed=core_ok,
            backend_available=backend_ok,
            bios_results=bios_results,
            partial_bytes=self._partial_download_bytes(game),
        )
        self._sync_download_ui()

    def _partial_download_bytes(self, game: GameEntry) -> int:
        """Return size in bytes of any resumable .part file on disk for `game`."""
        if game.is_downloaded or not game.filename:
            return 0
        rom_dir = self.paths.roms_dir / game.system_id
        part = rom_dir / f".{Path(game.filename).name}.part"
        if part.is_file():
            try:
                return part.stat().st_size
            except OSError:
                return 0
        return 0

    def _refresh_current_detail(self) -> None:
        cur = self.game_grid.current_game()
        if cur and cur.id is not None:
            fresh = self.db.get_game(cur.id)
            if fresh:
                self.game_grid.update_game(fresh)
                self._on_game_selected(fresh)
                return
        self._on_game_selected(cur)

    def _schedule_boxart_fetch(self, game: GameEntry) -> None:
        gen = self._boxart_generation

        async def _worker() -> None:
            try:
                path = await self.catalog_manager.fetch_boxart(game)
            except asyncio.CancelledError:
                return
            if gen != self._boxart_generation:
                return
            if path and game.id is not None:
                fresh = self.db.get_game(game.id)
                if fresh:
                    self.game_grid.update_game(fresh)
                    cur = self.game_grid.current_game()
                    if cur and cur.id == fresh.id:
                        self._on_game_selected(fresh)

        task = self._track_task(_worker())
        if task is not None:
            self._boxart_tasks.add(task)
            task.add_done_callback(self._boxart_tasks.discard)

    def _on_toggle_favorite(self, game: GameEntry) -> None:
        if game.id is None:
            return
        new_val = self.db.toggle_favorite(game.id)
        fresh = self.db.get_game(game.id)
        if fresh:
            self.game_grid.update_game(fresh)
            if self._current_filter == FilterMode.FAVORITES and not new_val:
                self._reload_grid()
            else:
                self._on_game_selected(fresh)
        self._refresh_sidebar_counts()
        self.footer_bar.set_status(
            f"★ '{game.title}' añadido a Favoritos" if new_val else f"'{game.title}' quitado de Favoritos"
        )

    def _on_delete_local_cache(self, game: GameEntry) -> None:
        if game.id is None or not game.local_path:
            return
        reply = QMessageBox.question(
            self,
            "Eliminar caché local",
            f"¿Eliminar la ROM descargada de «{game.title}» del SSD?\n"
            "Podrás volver a descargarla en cualquier momento.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        target = Path(game.local_path)
        try:
            if target.is_file():
                # If ROM lives inside its own multi-file extracted bundle folder under roms/<sys>/
                sys_rom_dir = self.paths.system_rom_dir(game.system_id).resolve()
                parent = target.parent.resolve()
                if parent != sys_rom_dir and parent.parent == sys_rom_dir:
                    shutil.rmtree(parent, ignore_errors=True)
                else:
                    target.unlink(missing_ok=True)
        except OSError as exc:
            QMessageBox.warning(self, "Error al eliminar caché", f"No se pudo borrar el archivo: {exc}")
            return

        self.db.set_local_rom(game.id, None, 0)
        # Also clear cached download_url for DAT-cataloged titles so next download resolves fresh
        if game.source_id.startswith("libretro_db:"):
            self.db.clear_download_url(game.id)
        self._refresh_sidebar_counts()
        if self._current_filter == FilterMode.DOWNLOADED:
            self._reload_grid()
        else:
            self._refresh_current_detail()
        self.footer_bar.set_status(f"Caché local eliminada para «{game.title}».")

    @property
    def _active_cancel_token(self) -> CancelToken | None:
        """Compatibility view of the primary active cancel token (launch, asset fix, or active download)."""
        if self._launch_cancel_token is not None:
            return self._launch_cancel_token
        if self._asset_fix_token is not None:
            return self._asset_fix_token
        for gid in self._download_jobs:
            if gid in self._active_download_ids:
                return self._download_jobs[gid].token
        return None

    def _queued_download_ids(self) -> list[int]:
        return [gid for gid in self._download_jobs if gid not in self._active_download_ids]

    def _format_progress_fields(self, progress: DownloadProgress) -> tuple[str, str, int]:
        if progress.stage == "extracting":
            return (f"Extrayendo {progress.label}...", "Descomprimiendo archivo...", -1)
        if progress.stage == "verifying":
            return (f"Verificando MD5 de {progress.label}...", "Comprobando integridad...", -1)
        stage = f"Descargando {progress.label}..."
        speed_txt = f"{format_bytes(int(progress.speed_bps))}/s" if progress.speed_bps > 0 else "—"
        if progress.total_bytes > 0:
            pct = int(round(progress.percent))
            stats = (
                f"{format_bytes(progress.downloaded_bytes)} / {format_bytes(progress.total_bytes)} "
                f"· {pct}% · {speed_txt}"
            )
            return (stage, stats, pct)
        stats = f"{format_bytes(progress.downloaded_bytes)} · {speed_txt}"
        return (stage, stats, -1)

    def _sync_download_ui(self) -> None:
        """Keep DetailPanel progress card & primary CTA synchronized with background downloads and launch."""
        queued_ids = self._queued_download_ids()
        active_n = len(self._active_download_ids)
        queued_n = len(queued_ids)
        cur_game = self.detail_panel._game or self.game_grid.current_game()
        cur_id = cur_game.id if cur_game is not None else None

        display_target_id: int | None = None
        stage_text = ""
        stats_text = ""
        percent = -1
        cancel_label = "Cancelar"

        if self._asset_fix_token is not None:
            display_target_id = -1
            stage_text = self._asset_fix_stage_text or "Verificando núcleo y BIOS..."
            stats_text = self._asset_fix_stats_text or "Preparando..."
            percent = self._asset_fix_percent
        elif self._launching_game_id is not None and not self.launcher.is_running:
            display_target_id = self._launching_game_id
            stage_text = self._launch_stage_text or "Preparando emulador..."
            stats_text = self._launch_stats_text or "Verificando BIOS y núcleo..."
            percent = self._launch_percent
        elif cur_id is not None and cur_id in self._download_jobs:
            job = self._download_jobs[cur_id]
            display_target_id = cur_id
            if cur_id in self._active_download_ids:
                badge = self._queue_badge(active_n, queued_n)
                stage_text = f"{badge}{job.stage_text}" if badge else job.stage_text
                stats_text = job.stats_text
                percent = job.percent
                cancel_label = "Cancelar"
            else:
                pos = queued_ids.index(cur_id) + 1
                stage_text = f"En cola (#{pos}) · {job.game.title}"
                stats_text = f"Esperando turno ({active_n} descarga(s) activa(s))"
                percent = 0
                cancel_label = "Quitar"
        elif self._active_download_ids:
            # Show live summary of the first active background download while browsing/playing other titles
            primary_id = next(
                (gid for gid in self._download_jobs if gid in self._active_download_ids),
                None,
            )
            if primary_id is not None:
                job = self._download_jobs[primary_id]
                display_target_id = primary_id
                badge = self._queue_badge(active_n, queued_n)
                stage_text = f"{badge}{job.stage_text}" if badge else job.stage_text
                stats_text = job.stats_text
                percent = job.percent
                cancel_label = "Cancelar"

        self.detail_panel.sync_download_state(
            active_ids=self._active_download_ids,
            queued_ids=queued_ids,
            max_concurrent=self._max_concurrent_downloads,
            launching_game_id=self._launching_game_id,
            asset_fix_active=self._asset_fix_token is not None,
            display_target_id=display_target_id,
            stage_text=stage_text,
            stats_text=stats_text,
            percent=percent,
            cancel_label=cancel_label,
        )

    @staticmethod
    def _queue_badge(active_n: int, queued_n: int) -> str:
        if active_n <= 1 and queued_n == 0:
            return ""
        parts = [f"{active_n} activas" if active_n > 1 else f"{active_n} activa"]
        if queued_n > 0:
            parts.append(f"{queued_n} en cola")
        return f"[{' · '.join(parts)}] "

    def _cancel_active_download(self) -> None:
        cur = self.game_grid.current_game()
        target_id = cur.id if (cur and cur.id in self._download_jobs) else None
        self._cancel_download_job(target_id)

    def _cancel_download_job(self, game_id: int | None) -> None:
        if game_id == -1 and self._asset_fix_token is not None:
            self._asset_fix_token.cancel()
            self.footer_bar.set_status("Cancelando descarga de núcleo/BIOS...")
            return

        if (
            game_id is not None
            and game_id == self._launching_game_id
            and self._launch_cancel_token is not None
            and game_id not in self._download_jobs
        ):
            self._launch_cancel_token.cancel()
            self.footer_bar.set_status("Cancelando preparación del juego...")
            return

        target_id = game_id
        if target_id is None:
            target_id = next(
                (gid for gid in self._download_jobs if gid in self._active_download_ids),
                next(iter(self._download_jobs), None),
            )
        if target_id is None or target_id not in self._download_jobs:
            if self._launch_cancel_token is not None:
                self._launch_cancel_token.cancel()
            return

        job = self._download_jobs[target_id]
        if target_id in self._active_download_ids:
            job.token.cancel()
            self.footer_bar.set_status(
                f"Cancelando descarga de «{job.game.title}» y limpiando archivos temporales..."
            )
        else:
            self._download_jobs.pop(target_id, None)
            self.footer_bar.set_status(f"Quitado de la cola: «{job.game.title}».")
            self._sync_download_ui()

    def _stop_active_emulator(self) -> None:
        if self.launcher.stop_active_emulator():
            self.footer_bar.set_status("Deteniendo emulador y restaurando RetroVault...")
            self.detail_panel.set_emulator_running(False)

    def _on_play_or_download(self, game: GameEntry) -> None:
        if game.id is None:
            return
        system = self.catalog_manager.get_system(game.system_id)
        if system is None:
            return

        fresh = self.db.get_game(game.id) or game

        # 1. Already downloaded -> play immediately EVEN while background downloads are running!
        if fresh.is_downloaded:
            if self._launching_game_id is not None or self.launcher.is_running:
                self.footer_bar.set_status(
                    "Ya hay un juego en ejecución. Ciérralo antes de abrir otro."
                )
                return
            # Prevent any background download from auto-launching over the game we're starting now
            for job in self._download_jobs.values():
                job.auto_launch = False
            self._track_task(self._launch_game_flow(fresh))
            return

        # 2. Not downloaded -> enqueue into background download manager (up to 2 parallel + FIFO queue)
        if fresh.id in self._download_jobs:
            if fresh.id in self._active_download_ids:
                self.footer_bar.set_status(
                    f"«{fresh.title}» ya se está descargando en segundo plano."
                )
            else:
                pos = self._queued_download_ids().index(fresh.id) + 1
                self.footer_bar.set_status(f"«{fresh.title}» ya está en la cola (#{pos}).")
            self._sync_download_ui()
            return

        had_other_jobs = len(self._download_jobs) > 0
        if had_other_jobs:
            # Batch/parallel downloading -> don't surprise-launch an emulator mid-browsing
            for existing in self._download_jobs.values():
                existing.auto_launch = False

        should_auto_launch = (
            not had_other_jobs
            and self._launching_game_id is None
            and not self.launcher.is_running
        )
        job = DownloadJob(
            game_id=fresh.id,
            game=fresh,
            system=system,
            token=CancelToken(),
            auto_launch=should_auto_launch,
        )
        self._download_jobs[fresh.id] = job
        self._pump_download_queue()

        if fresh.id in self._active_download_ids:
            if had_other_jobs:
                self.footer_bar.set_status(
                    f"Descargando en paralelo: «{fresh.title}» "
                    f"({len(self._active_download_ids)} activas). Puedes seguir jugando."
                )
            else:
                self.footer_bar.set_status(f"Buscando fuente para {fresh.title}...")
        else:
            pos = self._queued_download_ids().index(fresh.id) + 1
            self.footer_bar.set_status(
                f"«{fresh.title}» añadido a la cola (#{pos}). Puedes seguir jugando otros títulos."
            )
        self._sync_download_ui()

    def _pump_download_queue(self) -> None:
        """Start queued downloads up to `_max_concurrent_downloads` in FIFO order."""
        if self._closed:
            return
        for gid, job in list(self._download_jobs.items()):
            if len(self._active_download_ids) >= self._max_concurrent_downloads:
                break
            if gid in self._active_download_ids:
                continue
            self._active_download_ids.add(gid)
            job.state = "resolving"
            job.stage_text = f"Buscando fuente para {job.game.title}..."
            job.stats_text = "Revisando caché, sources.json y Archive.org"
            job.percent = -1
            task = self._track_task(self._run_download_job(job))
            if task is None:
                # Synchronous unit tests with no running event loop: keep slot marked active cleanly
                pass

    async def _run_download_job(self, job: DownloadJob) -> None:
        """Resolve, download, and extract one ROM cleanly in the background."""
        game = job.game
        system = job.system
        token = job.token

        def on_progress(progress: DownloadProgress) -> None:
            stage, stats, pct = self._format_progress_fields(progress)
            job.state = "extracting" if progress.stage == "extracting" else "downloading"
            job.stage_text = stage
            job.stats_text = stats
            job.percent = pct
            self._sync_download_ui()

        def on_resolve_status(msg: str) -> None:
            job.state = "resolving"
            job.stage_text = msg
            job.stats_text = game.title
            job.percent = -1
            self._sync_download_ui()
            if len(self._active_download_ids) == 1 and not self.launcher.is_running:
                self.footer_bar.set_status(msg)

        fresh = self.db.get_game(job.game_id) or game
        succeeded = False
        try:
            if not fresh.is_downloaded:
                excluded_archive_ids: set[str] = set()
                final_rom_path: Path | None = None
                last_auth_error: Exception | None = None

                for _attempt in range(3):
                    resolved = await self.resolver_manager.resolve_game_source_async(
                        game=fresh,
                        system=system,
                        on_status=on_resolve_status,
                        cancel_token=token,
                        exclude_identifiers=excluded_archive_ids if excluded_archive_ids else None,
                    )

                    if resolved.source_level == 1 and resolved.local_path is not None:
                        final_rom_path = resolved.local_path
                        break

                    sys_rom_dir = self.paths.system_rom_dir(system.id)
                    if system.keep_compressed and fresh.filename:
                        safe_filename = Path(fresh.filename).name
                    else:
                        safe_filename = Path(resolved.filename or fresh.filename).name
                    job.stage_text = f"Descargando {fresh.title}..."
                    job.stats_text = f"Fuente: {resolved.source_name}"
                    self._sync_download_ui()
                    if not self.launcher.is_running:
                        self.footer_bar.set_status(
                            f"Descargando {fresh.title} ({resolved.source_name})..."
                        )

                    try:
                        if (
                            resolved.source_level == 4
                            and resolved.torrent_path is not None
                            and resolved.torrent_file_index is not None
                        ):
                            downloaded_path = await download_from_torrent_async(
                                torrent_path=resolved.torrent_path,
                                file_index=resolved.torrent_file_index,
                                expected_filename=safe_filename,
                                expected_size=resolved.size_bytes,
                                dest_dir=sys_rom_dir,
                                task_id=f"torrent:{fresh.id}",
                                label=fresh.title,
                                on_progress=on_progress,
                                cancel_token=token,
                            )
                        else:
                            dest_file = sys_rom_dir / safe_filename
                            downloaded_path = await download_file_async(
                                url=resolved.url,
                                dest_path=dest_file,
                                task_id=f"rom:{fresh.id}",
                                label=fresh.title,
                                on_progress=on_progress,
                                cancel_token=token,
                                headers=self.resolver_manager.build_request_headers(resolved.url),
                                cookies=self.resolver_manager.build_cookie_jar(resolved.url),
                            )
                    except HttpAuthError as auth_exc:
                        last_auth_error = auth_exc
                        self.db.clear_download_url(fresh.id)
                        fresh = self.db.get_game(fresh.id) or fresh
                        if resolved.archive_identifier:
                            excluded_archive_ids.add(resolved.archive_identifier)
                            on_resolve_status("Colección restringida, buscando espejo público...")
                            continue
                        raise

                    final_rom_path = downloaded_path
                    if (
                        downloaded_path.suffix.lower() in (".zip", ".7z")
                        and not system.keep_compressed
                    ):
                        on_progress(
                            DownloadProgress(
                                task_id=f"rom:{fresh.id}",
                                label=fresh.title,
                                downloaded_bytes=0,
                                total_bytes=0,
                                speed_bps=0.0,
                                stage="extracting",
                            )
                        )
                        try:
                            final_rom_path = await extract_archive_async(
                                archive_path=downloaded_path,
                                dest_dir=sys_rom_dir,
                                preferred_extensions=system.extensions,
                                remove_archive=True,
                                strict_extensions=True,
                            )
                        except InvalidRomArchiveError as bad_arc_exc:
                            last_auth_error = bad_arc_exc
                            self.db.clear_download_url(fresh.id)
                            fresh = self.db.get_game(fresh.id) or fresh
                            if resolved.archive_identifier:
                                excluded_archive_ids.add(resolved.archive_identifier)
                                on_resolve_status(
                                    "Archivo de otra consola descartado, buscando espejo correcto..."
                                )
                                continue
                            raise
                    break

                if final_rom_path is None:
                    if last_auth_error is not None:
                        raise last_auth_error
                    raise DownloadError(
                        f"No se pudo descargar una fuente válida para «{fresh.title}»."
                    )

                self.db.set_local_rom(fresh.id, final_rom_path)
                self._refresh_sidebar_counts()
                fresh = self.db.get_game(fresh.id) or fresh
                self.game_grid.update_game(fresh)

            succeeded = True
        except DownloadCancelledError:
            self.footer_bar.set_status(
                f"Descarga de «{game.title}» cancelada limpiamente (sin archivos corruptos)."
            )
        except ArchiveAuthRequiredError as exc:
            logger.warning("Sesión Archive.org requerida para '%s': %s", game.title, exc)
            self.footer_bar.set_status(f"«{game.title}» requiere sesión gratuita en Internet Archive.")
            if not self.launcher.is_running and not self._closed:
                QMessageBox.information(self, "Sesión requerida en Internet Archive", str(exc))
        except DownloadError as exc:
            logger.warning("No se pudo descargar '%s': %s", game.title, exc)
            self.footer_bar.set_status(f"No se pudo descargar «{game.title}» — revisa el aviso.")
            if not self.launcher.is_running and not self._closed:
                QMessageBox.warning(self, "No se pudo descargar el juego", str(exc))
        except Exception as exc:
            logger.exception("Error inesperado durante descarga de '%s'", game.title)
            self.footer_bar.set_status(f"Error inesperado descargando «{game.title}».")
            if not self.launcher.is_running and not self._closed:
                QMessageBox.critical(
                    self,
                    "Error inesperado",
                    f"Ocurrió un error al descargar «{game.title}»:\n{exc}\n\n"
                    f"Consulta el registro detallado en {self.paths.logs_dir / 'retrovault.jsonl'}.",
                )
        finally:
            self._active_download_ids.discard(job.game_id)
            self._download_jobs.pop(job.game_id, None)
            self._pump_download_queue()
            self._refresh_current_detail()

        if succeeded and not self._closed:
            if (
                job.auto_launch
                and self._launching_game_id is None
                and not self.launcher.is_running
                and not self._download_jobs
            ):
                self._track_task(self._launch_game_flow(fresh))
            else:
                self.footer_bar.set_status(
                    f"✓ Descarga completada: «{fresh.title}» listo para jugar."
                )

    async def _launch_game_flow(self, game: GameEntry) -> None:
        """Prepare BIOS/core and launch an already-downloaded game without blocking background downloads."""
        system = self.catalog_manager.get_system(game.system_id)
        if system is None or game.id is None:
            return

        fresh = self.db.get_game(game.id) or game
        if not fresh.is_downloaded:
            return

        token = CancelToken()
        self._launch_cancel_token = token
        self._launching_game_id = fresh.id
        self._launch_stage_text = f"Verificando BIOS y núcleo para {system.short_name}..."
        self._launch_stats_text = f"{system.name}"
        self._launch_percent = -1
        self._sync_download_ui()
        self.footer_bar.set_status(f"Verificando BIOS y preparando {fresh.title}...")

        def on_launch_progress(progress: DownloadProgress) -> None:
            stage, stats, pct = self._format_progress_fields(progress)
            self._launch_stage_text = stage
            self._launch_stats_text = stats
            self._launch_percent = pct
            self._sync_download_ui()

        try:
            def before_launch() -> None:
                bg_info = (
                    f" · {len(self._download_jobs)} descarga(s) en segundo plano"
                    if self._download_jobs
                    else ""
                )
                self.footer_bar.set_status(
                    f"Iniciando {fresh.title}... (Esc o Create+Options para salir){bg_info}"
                )
                self.detail_panel.set_emulator_running(True)
                self.gamepad_manager.pause_for_emulator()
                self.hide()

            def after_exit() -> None:
                self.detail_panel.set_emulator_running(False)
                self.show()
                self.raise_()
                self.activateWindow()
                self.gamepad_manager.resume_from_emulator()
                self.game_grid.list_view.setFocus()
                self._sync_download_ui()

            default_sdl_name = (
                "DualSense Wireless Controller"
                if self.launcher.core_manager.os_type.value == "linux"
                else "PS5 Controller"
            )
            sdl_name = (
                self.gamepad_manager.state.name
                if self.gamepad_manager.state.connected and self.gamepad_manager.state.name
                else default_sdl_name
            )
            result = await self.launcher.launch_game_async(
                game=fresh,
                system=system,
                on_progress=on_launch_progress,
                cancel_token=token,
                on_before_launch=before_launch,
                on_after_exit=after_exit,
                sdl_device_name=sdl_name,
                use_gl_fallback=self._use_gl_fallback,
            )

            self.db.record_play(fresh.id)
            if result.return_code != 0:
                self.footer_bar.set_status(
                    f"Sesión finalizada con aviso (código {result.return_code})."
                )
            else:
                self.footer_bar.set_status(f"Listo · Último juego: {fresh.title}")

        except DownloadCancelledError:
            self.footer_bar.set_status("Preparación del juego cancelada.")
        except ArchiveAuthRequiredError as exc:
            logger.warning("Sesión Archive.org requerida para BIOS de '%s': %s", game.title, exc)
            self.footer_bar.set_status("Requiere sesión gratuita en Internet Archive.")
            QMessageBox.information(self, "Sesión requerida en Internet Archive", str(exc))
        except (DownloadError, LaunchError) as exc:
            logger.warning("No se pudo iniciar '%s': %s", game.title, exc)
            self.footer_bar.set_status("Acción requerida — revisa el aviso.")
            QMessageBox.warning(self, "No se pudo iniciar el juego", str(exc))
        except Exception as exc:
            logger.exception("Error inesperado durante lanzamiento de '%s'", game.title)
            self.footer_bar.set_status("Ocurrió un error inesperado.")
            QMessageBox.critical(
                self,
                "Error inesperado",
                f"Ocurrió un error al iniciar «{game.title}»:\n{exc}\n\n"
                f"Consulta el registro detallado en {self.paths.logs_dir / 'retrovault.jsonl'}.",
            )
        finally:
            self._launch_cancel_token = None
            self._launching_game_id = None
            self._launch_stage_text = ""
            self._launch_stats_text = ""
            self._launch_percent = -1
            self.detail_panel.set_emulator_running(False)
            self._refresh_current_detail()

    def _on_fix_system_assets(self, system: SystemConfig) -> None:
        if self._asset_fix_token is not None:
            return
        self._track_task(self._fix_system_assets_async(system))

    async def _fix_system_assets_async(self, system: SystemConfig) -> None:
        token = CancelToken()
        self._asset_fix_token = token
        self._asset_fix_stage_text = f"Verificando núcleo y BIOS de {system.name}..."
        self._asset_fix_stats_text = "Conectando..."
        self._asset_fix_percent = -1
        self._sync_download_ui()

        def on_asset_progress(progress: DownloadProgress) -> None:
            stage, stats, pct = self._format_progress_fields(progress)
            self._asset_fix_stage_text = stage
            self._asset_fix_stats_text = stats
            self._asset_fix_percent = pct
            self._sync_download_ui()

        try:
            if system.backend in (BackendType.RETROARCH, BackendType.PCSX2, BackendType.XEMU):
                await self.core_manager.ensure_core(
                    system,
                    on_progress=on_asset_progress,
                    cancel_token=token,
                )
            await self.bios_manager.ensure_system_bios(
                system,
                on_progress=on_asset_progress,
                cancel_token=token,
            )
            self.footer_bar.set_status(f"Núcleo y BIOS de {system.short_name} listos y verificados.")
        except DownloadCancelledError:
            self.footer_bar.set_status("Descarga de núcleo/BIOS cancelada.")
        except Exception as exc:
            QMessageBox.warning(self, "BIOS / Núcleo pendiente", str(exc))
        finally:
            self._asset_fix_token = None
            self._asset_fix_stage_text = ""
            self._asset_fix_stats_text = ""
            self._asset_fix_percent = -1
            self._refresh_current_detail()
            if self._active_modal is not None:
                self._active_modal.refresh_health_table()

    def _maybe_auto_sync_official_catalog(self) -> None:
        """Auto-sync official libretro-database DATs in background on first startup or new console."""
        if self._closed:
            return
        if not self.libretro_syncer.is_catalog_synced():
            self._start_sync_official_catalog(silent_errors=True)
            return
        counts = self.db.get_system_counts(only_1g1r=False)
        if any(
            sys_cfg.dat_urls and counts.get(sys_cfg.id) is None
            for sys_cfg in self.catalog_manager.systems_order
        ):
            self._start_sync_official_catalog(silent_errors=True)

    def _start_sync_official_catalog(self, silent_errors: bool = False) -> None:
        if self._catalog_sync_token is not None:
            return
        self._track_task(self._sync_official_catalog_async(silent_errors=silent_errors))

    async def _sync_official_catalog_async(self, silent_errors: bool = False) -> None:
        token = CancelToken()
        self._catalog_sync_token = token
        self.top_bar.set_syncing(True)
        total_sys = len(self.catalog_manager.systems_order)
        self.footer_bar.set_status(
            f"Sincronizando catálogo histórico oficial ({total_sys} consolas)..."
        )
        if self._active_modal is not None:
            self._active_modal.set_status_message(
                "Descargando e indexando catálogos oficiales de libretro-database..."
            )

        def on_progress(
            sys_id: str, idx: int, total: int, _count: int, status_msg: str
        ) -> None:
            self.footer_bar.set_status(status_msg)
            if self._active_modal is not None:
                self._active_modal.set_status_message(status_msg)
            self._refresh_sidebar_counts()
            # Refresh grid smoothly if currently viewing this console or 'all'
            if self._current_system_id in ("all", sys_id) and not self._current_search:
                cur = self.game_grid.current_game()
                self._reload_grid(preserve_game_id=cur.id if cur else None)

        try:
            report = await self.libretro_syncer.sync_all_systems(
                on_progress=on_progress,
                cancel_token=token,
            )
            self._refresh_sidebar_counts()
            cur = self.game_grid.current_game()
            self._reload_grid(preserve_game_id=cur.id if cur else None)

            summary = (
                f"Catálogo oficial sincronizado: {report.systems_synced} consolas · "
                f"{report.total_primary_1g1r:,} juegos 1G1R ({report.total_games:,} totales)"
            )
            if report.errors:
                summary += f" · {len(report.errors)} aviso(s)"
            self.footer_bar.set_status(summary)
            if self._active_modal is not None:
                self._active_modal.set_status_message(summary)
                self._active_modal.refresh_storage_summary()
            if report.errors and not silent_errors:
                QMessageBox.warning(
                    self,
                    "Sincronización del catálogo oficial con avisos",
                    summary + "\n\nDetalles:\n• " + "\n• ".join(report.errors[:8]),
                )
        finally:
            self._catalog_sync_token = None
            self.top_bar.set_syncing(False)

    def _start_test_archive_session(self) -> None:
        self._track_task(self._test_archive_session_async())

    async def _test_archive_session_async(self) -> None:
        ok, msg = await self.resolver_manager.test_archive_session_async()
        self.footer_bar.set_status(msg)
        if self._active_modal is not None:
            self._active_modal.set_archive_test_result(ok, msg)
            self._active_modal.set_status_message(msg)

    def _start_sync_sources(self) -> None:
        self.resolver_manager.invalidate_memory_cache()
        self._track_task(self._sync_sources_async())

    async def _sync_sources_async(self) -> None:
        self.footer_bar.set_status("Sincronizando catálogos desde sources.json...")
        if self._active_modal is not None:
            self._active_modal.set_status_message("Sincronizando fuentes configuradas...")

        def on_status(msg: str) -> None:
            self.footer_bar.set_status(msg)
            if self._active_modal is not None:
                self._active_modal.set_status_message(msg)

        report = await self.catalog_manager.sync_all_sources(on_status=on_status)
        self._refresh_sidebar_counts()
        self._reload_grid()

        summary = (
            f"Sincronización completada: {report.sources_synced} fuente(s), "
            f"{report.games_indexed} juegos indexados."
        )
        if report.errors:
            summary += f" ({len(report.errors)} aviso(s))"
        self.footer_bar.set_status(summary)
        if self._active_modal is not None:
            self._active_modal.set_status_message(summary)
            self._active_modal.refresh_storage_summary()

        if report.errors:
            QMessageBox.warning(
                self,
                "Sincronización con avisos",
                summary + "\n\nDetalles:\n• " + "\n• ".join(report.errors[:8]),
            )

    def _start_download_all_missing_assets(self) -> None:
        self._track_task(self._download_all_missing_assets_async())

    async def _download_all_missing_assets_async(self) -> None:
        downloaded_cores = 0
        errors: list[str] = []
        for sys_cfg in self.catalog_manager.systems_order:
            if sys_cfg.backend == BackendType.RETROARCH:
                if self.core_manager.resolve_installed_core(sys_cfg) is None:
                    try:
                        if self._active_modal:
                            self._active_modal.set_status_message(
                                f"Descargando núcleo {sys_cfg.core}..."
                            )
                        await self.core_manager.ensure_core(sys_cfg)
                        downloaded_cores += 1
                    except Exception as exc:
                        errors.append(f"{sys_cfg.short_name} core: {exc}")
            elif sys_cfg.backend == BackendType.XEMU:
                if not self.core_manager.detect_xemu().available:
                    try:
                        if self._active_modal:
                            self._active_modal.set_status_message(
                                "Descargando xemu Standalone y disco virtual Xbox..."
                            )
                        await self.core_manager.ensure_core(sys_cfg)
                        downloaded_cores += 1
                    except Exception as exc:
                        errors.append(f"{sys_cfg.short_name} xemu: {exc}")
            if self.bios_manager.missing_required_bios(sys_cfg):
                try:
                    if self._active_modal:
                        self._active_modal.set_status_message(
                            f"Verificando/descargando BIOS de {sys_cfg.short_name}..."
                        )
                    await self.bios_manager.ensure_system_bios(sys_cfg)
                except Exception as exc:
                    errors.append(f"{sys_cfg.short_name} BIOS: {exc}")

        if self._active_modal:
            self._active_modal.refresh_health_table()
            self._active_modal.refresh_storage_summary()
            self._active_modal.set_status_message(
                f"Auditoría finalizada: {downloaded_cores} núcleo(s) descargados."
            )
        self._refresh_current_detail()
        if errors:
            QMessageBox.information(
                self,
                "Resumen de Núcleos y BIOS",
                f"Núcleos descargados: {downloaded_cores}\n\nElementos pendientes:\n• "
                + "\n• ".join(errors[:8]),
            )

    def open_settings_dialog(self) -> None:
        """Open the Settings/Sources/Health modal while preserving exact keyboard/DualSense focus."""
        if self._active_modal is not None:
            self._active_modal.raise_()
            return

        previous_focus = self.focusWidget() or self.game_grid.list_view
        dialog = SettingsDialog(
            paths=self.paths,
            db=self.db,
            source_manager=self.source_manager,
            catalog_manager=self.catalog_manager,
            core_manager=self.core_manager,
            bios_manager=self.bios_manager,
            launcher=self.launcher,
            resolver_manager=self.resolver_manager,
            use_gl_fallback=self._use_gl_fallback,
            parent=self,
        )
        dialog.sync_sources_requested.connect(self._start_sync_sources)
        dialog.sync_official_catalog_requested.connect(
            lambda: self._start_sync_official_catalog(silent_errors=False)
        )
        dialog.test_archive_session_requested.connect(self._start_test_archive_session)
        dialog.download_missing_assets_requested.connect(self._start_download_all_missing_assets)
        dialog.cache_cleaned.connect(self._on_cache_cleaned_from_modal)
        dialog.gl_fallback_changed.connect(self._on_gl_fallback_changed)
        dialog.graphics_profile_changed.connect(self._on_graphics_profile_changed)

        self._active_modal = dialog
        try:
            dialog.exec()
        finally:
            self._active_modal = None
            self._refresh_sidebar_counts()
            self._refresh_current_detail()
            if previous_focus is not None:
                previous_focus.setFocus()
            else:
                self.game_grid.list_view.setFocus()

    def _on_cache_cleaned_from_modal(self) -> None:
        self._refresh_sidebar_counts()
        self._reload_grid()

    def _on_gl_fallback_changed(self, enabled: bool) -> None:
        self._use_gl_fallback = enabled
        self.resolver_manager.settings.use_gl_fallback = enabled

    def _on_graphics_profile_changed(self, mode: str) -> None:
        self.resolver_manager.settings.graphics_profile = mode
        prof = self.launcher.set_profile_mode(mode)
        self.footer_bar.set_status(f"Perfil gráfico activo: {prof.label}")

    def _focus_search(self) -> None:
        self._focus_zone = "search"
        self.top_bar.search_input.setFocus()
        self.top_bar.search_input.selectAll()

    def _on_gamepad_state_changed(self, state: GamepadState) -> None:
        self.top_bar.update_gamepad_state(state)

    def _on_gamepad_action(self, action: str) -> None:
        """Route PlayStation DualSense buttons across active modal or main console zones."""
        if self._active_modal is not None:
            self._active_modal.handle_gamepad_action(action)
            return

        if action == ACTION_PREV_SYSTEM:
            self.sidebar.step_system(-1)
            return
        if action == ACTION_NEXT_SYSTEM:
            self.sidebar.step_system(1)
            return
        if action == ACTION_SETTINGS:
            self.open_settings_dialog()
            return
        if action == ACTION_FAVORITE:
            cur = self.game_grid.current_game()
            if cur:
                self._on_toggle_favorite(cur)
            return
        if action == ACTION_SEARCH:
            # Square cycles quick filter (Todos -> Descargados -> Favoritos) when on grid,
            # or focuses search when already cycling
            nxt = self.top_bar.cycle_filter()
            self.footer_bar.set_status(f"Filtro activo: {nxt.value.capitalize()}")
            return
        if action == ACTION_BACK:
            cur = self.game_grid.current_game()
            if cur is not None and cur.id in self._download_jobs and self._focus_zone == "detail":
                self._cancel_download_job(cur.id)
                return
            if self._launch_cancel_token is not None and not self.launcher.is_running:
                self._launch_cancel_token.cancel()
                return
            if self._focus_zone == "search":
                self.top_bar.search_input.clear()
                self._focus_zone = "grid"
                self.game_grid.list_view.setFocus()
                return
            if self._focus_zone in ("detail", "sidebar"):
                self._focus_zone = "grid"
                self.game_grid.list_view.setFocus()
                return
            if self._current_search or self._current_filter != FilterMode.ALL:
                self._reset_filters()
            return

        if action == ACTION_CONFIRM:
            if self._focus_zone == "sidebar":
                self._focus_zone = "grid"
                self.game_grid.list_view.setFocus()
                return
            if self._focus_zone == "detail":
                if self.detail_panel.activate_focused_button():
                    return
            if self.game_grid.model.rowCount() == 0:
                if self.game_grid.btn_empty_reset.isVisible():
                    self.game_grid.btn_empty_reset.click()
                else:
                    self.game_grid.btn_empty_sync.click()
                return
            cur = self.game_grid.current_game()
            if cur is not None:
                self._on_play_or_download(cur)
            return

        # Directional D-Pad / Stick navigation across Sidebar <-> Grid <-> Detail
        if action in (ACTION_UP, ACTION_DOWN, ACTION_LEFT, ACTION_RIGHT):
            self._handle_directional_nav(action)

    def _handle_directional_nav(self, direction: str) -> None:
        if self._focus_zone == "sidebar":
            if direction == ACTION_UP:
                self.sidebar.step_system(-1)
            elif direction == ACTION_DOWN:
                self.sidebar.step_system(1)
            elif direction == ACTION_RIGHT:
                self._focus_zone = "grid"
                self.game_grid.list_view.setFocus()
            return

        if self._focus_zone == "detail":
            if direction == ACTION_LEFT:
                self._focus_zone = "grid"
                self.game_grid.list_view.setFocus()
            elif direction == ACTION_UP:
                self.detail_panel.step_button_focus(-1)
            elif direction == ACTION_DOWN:
                self.detail_panel.step_button_focus(1)
            return

        # Grid zone (default)
        moved = self.game_grid.navigate_direction(direction)
        if not moved and direction == ACTION_LEFT:
            self._focus_zone = "sidebar"
            self.sidebar.list_widget.setFocus()
        elif not moved and direction == ACTION_RIGHT:
            if self.detail_panel.focus_first_button():
                self._focus_zone = "detail"

    def keyPressEvent(self, event: QKeyEvent) -> None:
        key = event.key()
        if not self.top_bar.search_input.hasFocus():
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                cur = self.game_grid.current_game()
                if cur:
                    self._on_play_or_download(cur)
                    event.accept()
                    return
            elif key == Qt.Key.Key_F:
                cur = self.game_grid.current_game()
                if cur:
                    self._on_toggle_favorite(cur)
                    event.accept()
                    return
            elif key == Qt.Key.Key_Slash:
                self._focus_search()
                event.accept()
                return
            elif key == Qt.Key.Key_BracketLeft:
                self.sidebar.step_system(-1)
                event.accept()
                return
            elif key == Qt.Key.Key_BracketRight:
                self.sidebar.step_system(1)
                event.accept()
                return
        if key == Qt.Key.Key_Escape:
            self._on_gamepad_action(ACTION_BACK)
            event.accept()
            return
        super().keyPressEvent(event)

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self.game_grid.adapt_for_width(event.size().width())

    def closeEvent(self, event: QCloseEvent) -> None:
        self._closed = True
        self._autosync_timer.stop()
        self._search_timer.stop()
        self.launcher.stop_active_emulator()
        # Preserve partial .part files on app close so downloads resume from saved progress next time!
        for job in list(self._download_jobs.values()):
            job.token.cancel(preserve_partial=True)
        self._download_jobs.clear()
        self._active_download_ids.clear()
        if self._launch_cancel_token is not None:
            self._launch_cancel_token.cancel()
        if self._asset_fix_token is not None:
            self._asset_fix_token.cancel()
        if self._catalog_sync_token is not None:
            self._catalog_sync_token.cancel()
        self._cancel_pending_boxart()
        self.gamepad_manager.stop()
        self.db.close()
        super().closeEvent(event)
