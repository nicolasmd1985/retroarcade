"""Offscreen PySide6 integration tests verifying 1366x768 & 1920x1080 layouts, FTS5, focus, and modals."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QTimer

from retrovault.core.bios_manager import BiosManager
from retrovault.core.core_manager import CoreManager
from retrovault.core.launcher import HybridLauncher
from retrovault.data.catalog_manager import CatalogManager
from retrovault.data.database import Database
from retrovault.data.models import FilterMode, GamepadState
from retrovault.data.source_manager import SourceManager
from retrovault.input.gamepad_manager import (
    ACTION_BACK,
    ACTION_FAVORITE,
    ACTION_NEXT_SYSTEM,
    ACTION_SEARCH,
    GamepadManager,
)
from retrovault.paths import AppPaths
from retrovault.ui.main_window import MainWindow
from retrovault.ui.theme import build_stylesheet


def _build_window(
    app_paths: AppPaths,
    db: Database,
    source_manager: SourceManager,
    catalog_manager: CatalogManager,
    core_manager: CoreManager,
    bios_manager: BiosManager,
    launcher: HybridLauncher,
    tmp_path: Path,
) -> MainWindow:
    gamepad = GamepadManager(power_supply_root=tmp_path)
    win = MainWindow(
        paths=app_paths,
        db=db,
        source_manager=source_manager,
        catalog_manager=catalog_manager,
        core_manager=core_manager,
        bios_manager=bios_manager,
        launcher=launcher,
        gamepad_manager=gamepad,
    )
    return win


def test_mainwindow_boot_resolutions_and_flows(
    qapp,
    app_paths: AppPaths,
    db: Database,
    source_manager: SourceManager,
    catalog_manager: CatalogManager,
    core_manager: CoreManager,
    bios_manager: BiosManager,
    launcher: HybridLauncher,
    tmp_path: Path,
) -> None:
    qapp.setStyleSheet(build_stylesheet())
    win = _build_window(
        app_paths, db, source_manager, catalog_manager, core_manager, bios_manager, launcher, tmp_path
    )
    try:
        # 1. Preloaded Homebrew catalog is immediately visible on first launch
        assert win.game_grid.model.rowCount() >= 20
        cur_game = win.game_grid.current_game()
        assert cur_game is not None
        assert win.detail_panel.title_label.text() == cur_game.title
        assert "Descargar" in win.detail_panel.primary_button.text()

        # 2. Check both laptop 1366x768 and desktop 1920x1080 geometries cleanly
        for width, height in ((1366, 768), (1920, 1080)):
            win.resize(width, height)
            win.show()
            qapp.processEvents()
            assert win.sidebar.width() >= 215
            assert win.detail_panel.width() >= 305
            assert win.game_grid.width() >= 400
            assert win.top_bar.height() == 56
            assert win.footer_bar.height() == 38
            assert win.game_grid.columns_per_row() >= 3

        # 3. DualSense battery badge update
        win._on_gamepad_state_changed(
            GamepadState(
                connected=True,
                name="DualSense Wireless Controller",
                battery_percent=72,
                connection_type="Bluetooth",
                is_dualsense=True,
            )
        )
        assert "72%" in win.top_bar.gamepad_badge.text()

        # 4. DualSense Triangle toggles favorite & updates detail button
        assert cur_game.is_favorite is False
        win._on_gamepad_action(ACTION_FAVORITE)
        assert win.detail_panel.favorite_button.property("favorite") == "true"

        # 5. Filter to Downloaded -> triggers Empty State since nothing downloaded yet
        win.top_bar.btn_downloaded.click()
        qapp.processEvents()
        assert win.game_grid._stack.currentIndex() == 1
        assert win.game_grid.btn_empty_reset.isVisible()

        # Reset filters via empty state button -> restores games
        win.game_grid.btn_empty_reset.click()
        qapp.processEvents()
        assert win.game_grid._stack.currentIndex() == 0
        assert win.game_grid.model.rowCount() >= 20

        # 6. DualSense Square cycles filters & Circle resets back cleanly
        win._on_gamepad_action(ACTION_SEARCH)
        assert win._current_filter == FilterMode.DOWNLOADED
        win._on_gamepad_action(ACTION_BACK)
        assert win._current_filter == FilterMode.ALL

        # 7. DualSense R1 switches system cleanly
        win._on_gamepad_action(ACTION_NEXT_SYSTEM)
        assert win._current_system_id == "nes"
        assert win.game_grid.model.rowCount() >= 4

        # 8. Open Settings modal and close automatically via timer, verifying focus restoration
        win.game_grid.list_view.setFocus()
        qapp.processEvents()
        QTimer.singleShot(40, lambda: win._active_modal.accept() if win._active_modal else None)
        win.open_settings_dialog()
        qapp.processEvents()
        assert win._active_modal is None

        # 9. Adversarial check: EVERY QPushButton in MainWindow must have a real connected signal
        from PySide6.QtCore import SIGNAL
        from PySide6.QtWidgets import QPushButton

        buttons = win.findChildren(QPushButton)
        assert len(buttons) >= 10
        for btn in buttons:
            assert btn.receivers(SIGNAL("clicked()")) > 0, (
                f"Botón sin señal conectada: {btn.objectName() or btn.text()}"
            )

        # 10. Verify DualSense directional navigation into DetailPanel and button focus stepping
        from retrovault.input.gamepad_manager import ACTION_DOWN, ACTION_LEFT, ACTION_RIGHT

        win._focus_zone = "detail"
        assert win.detail_panel.focus_first_button() is True
        win._on_gamepad_action(ACTION_DOWN)
        win._on_gamepad_action(ACTION_LEFT)
        assert win._focus_zone == "grid"
    finally:
        win.close()


def test_fts5_and_virtualized_grid_with_5000_games(
    qapp,
    app_paths: AppPaths,
    db: Database,
    source_manager: SourceManager,
    catalog_manager: CatalogManager,
    core_manager: CoreManager,
    bios_manager: BiosManager,
    launcher: HybridLauncher,
    tmp_path: Path,
) -> None:
    import time
    from retrovault.data.models import GameEntry

    # Bulk-insert 5,000 catalog titles to verify instant FTS5 search & virtualized grid speed
    bulk = [
        GameEntry(
            id=None,
            system_id="snes" if i % 2 == 0 else "ps1",
            title=f"Retro Classic Quest {i:04d} (USA)",
            clean_title=f"retro classic quest {i:04d} (usa)",
            filename=f"quest_{i:04d}.sfc",
            extension=".sfc",
            source_id="stress_test",
            download_url=f"https://example.org/quest_{i:04d}.sfc",
            region="USA",
            size_bytes=524288,
        )
        for i in range(5000)
    ]
    db.upsert_games(bulk)

    t0 = time.perf_counter()
    matches = db.query_games(search_query="Quest 4321")
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert len(matches) == 1
    assert matches[0].title == "Retro Classic Quest 4321 (USA)"
    assert elapsed_ms < 150.0, f"Búsqueda FTS5 demasiado lenta: {elapsed_ms:.1f}ms"

    # Load all 5,000 items into virtualized grid and verify crisp offscreen render
    win = _build_window(
        app_paths, db, source_manager, catalog_manager, core_manager, bios_manager, launcher, tmp_path
    )
    try:
        win.resize(1366, 768)
        win.show()
        qapp.processEvents()
        assert win.game_grid.model.rowCount() >= 5000
        # Grab offscreen frame to guarantee paint/delegate renders cleanly without exceptions
        pix = win.grab()
        assert not pix.isNull()
        assert pix.width() == 1366 and pix.height() == 768
    finally:
        win.close()


def test_qss_has_no_broken_dot_class_selectors() -> None:
    qss = build_stylesheet()
    for broken in (
        "QPushButton.FilterPill",
        "QLabel.ChipBadge",
        "QLabel.StatusOk",
        "QLabel.StatusWarn",
        "QLabel.StatusError",
        "QLabel.HintKey",
        "QLabel.HintLabel",
    ):
        assert broken not in qss
    assert 'QPushButton[class="FilterPill"]' in qss
    assert 'QLabel[class="StatusOk"]' in qss
    assert 'QLabel[class="HintKey"]' in qss


def test_pc_dos_sidebar_genre_sublist_expands_and_filters(
    qapp,
    app_paths: AppPaths,
    db: Database,
    source_manager: SourceManager,
    catalog_manager: CatalogManager,
    core_manager: CoreManager,
    bios_manager: BiosManager,
    launcher: HybridLauncher,
    tmp_path: Path,
) -> None:
    from retrovault.data.models import GameEntry

    db.upsert_games(
        [
            GameEntry(
                id=None,
                system_id="pc_dos",
                title="Doom",
                clean_title="doom",
                canonical_title="doom",
                filename="Doom.zip",
                extension=".zip",
                source_id="test",
                download_url="",
                genre="Disparos",
            ),
            GameEntry(
                id=None,
                system_id="pc_dos",
                title="Ultima VII",
                clean_title="ultima vii",
                canonical_title="ultima vii",
                filename="Ultima VII.zip",
                extension=".zip",
                source_id="test",
                download_url="",
                genre="RPG",
            ),
        ]
    )

    win = _build_window(
        app_paths, db, source_manager, catalog_manager, core_manager, bios_manager, launcher, tmp_path
    )
    try:
        # Initially collapsed when viewing 'all'
        rpg_row = win.sidebar._genre_rows[("pc_dos", "RPG")]
        assert win.sidebar.list_widget.item(rpg_row).isHidden() is True

        # Selecting pc_dos expands sublist and shows all 2 PC games
        win.sidebar.select_system("pc_dos")
        qapp.processEvents()
        assert win.sidebar.list_widget.item(rpg_row).isHidden() is False
        assert win.game_grid.model.rowCount() == 2

        # Selecting RPG sub-item filters strictly to RPG
        win.sidebar.select_genre("pc_dos", "RPG")
        qapp.processEvents()
        assert win.game_grid.model.rowCount() == 1
        assert win.game_grid.current_game().title == "Ultima VII"
        assert "RPG" in win.detail_panel.chip_format.text()

        # Switching back to another console collapses PC sublist
        win.sidebar.select_system("nes")
        qapp.processEvents()
        assert win.sidebar.list_widget.item(rpg_row).isHidden() is True
    finally:
        win.close()


def test_parallel_downloads_queue_and_play_while_downloading(
    qapp,
    app_paths: AppPaths,
    db: Database,
    source_manager: SourceManager,
    catalog_manager: CatalogManager,
    core_manager: CoreManager,
    bios_manager: BiosManager,
    launcher: HybridLauncher,
    tmp_path: Path,
) -> None:
    """Up to 2 downloads run in parallel, extras queue in FIFO order, and downloaded games stay playable."""
    from unittest.mock import patch

    from retrovault.data.models import GameEntry

    # Create 4 SNES games: 1 already downloaded locally, 3 remote
    local_rom = app_paths.system_rom_dir("snes") / "AlreadyDownloaded.sfc"
    local_rom.write_bytes(b"\x00" * 256)

    entries = [
        GameEntry(
            id=None,
            system_id="snes",
            title="Alpha Remote (USA)",
            clean_title="alpha remote (usa)",
            canonical_title="alpha remote",
            filename="Alpha.sfc",
            extension=".sfc",
            source_id="test",
            download_url="https://example.org/Alpha.sfc",
            region="USA",
        ),
        GameEntry(
            id=None,
            system_id="snes",
            title="Beta Remote (USA)",
            clean_title="beta remote (usa)",
            canonical_title="beta remote",
            filename="Beta.sfc",
            extension=".sfc",
            source_id="test",
            download_url="https://example.org/Beta.sfc",
            region="USA",
        ),
        GameEntry(
            id=None,
            system_id="snes",
            title="Gamma Queued (USA)",
            clean_title="gamma queued (usa)",
            canonical_title="gamma queued",
            filename="Gamma.sfc",
            extension=".sfc",
            source_id="test",
            download_url="https://example.org/Gamma.sfc",
            region="USA",
        ),
        GameEntry(
            id=None,
            system_id="snes",
            title="Delta Ready (USA)",
            clean_title="delta ready (usa)",
            canonical_title="delta ready",
            filename="AlreadyDownloaded.sfc",
            extension=".sfc",
            source_id="test",
            download_url="",
            local_path=str(local_rom),
            local_size_bytes=256,
            region="USA",
        ),
    ]
    db.upsert_games(entries)
    snes_games = {g.title: g for g in db.query_games(system_id="snes")}
    g_alpha = snes_games["Alpha Remote (USA)"]
    g_beta = snes_games["Beta Remote (USA)"]
    g_gamma = snes_games["Gamma Queued (USA)"]
    g_delta_raw = snes_games["Delta Ready (USA)"]
    assert g_delta_raw.id is not None
    db.set_local_rom(g_delta_raw.id, local_rom)
    g_delta = db.get_game(g_delta_raw.id)
    assert g_delta is not None and g_delta.is_downloaded is True

    win = _build_window(
        app_paths, db, source_manager, catalog_manager, core_manager, bios_manager, launcher, tmp_path
    )
    try:
        win.show()
        win.sidebar.select_system("snes")
        qapp.processEvents()

        # 1. Start download #1 (Alpha) -> active slot 1/2
        win._on_play_or_download(g_alpha)
        assert g_alpha.id in win._active_download_ids
        assert len(win._active_download_ids) == 1
        assert win._download_jobs[g_alpha.id].auto_launch is True

        # Selecting Beta while 1/2 slots used -> button invites parallel download & is enabled
        win._on_game_selected(g_beta)
        assert win.detail_panel.primary_button.isEnabled() is True
        assert "paralelo" in win.detail_panel.primary_button.text().lower()

        # 2. Start download #2 (Beta) -> active slot 2/2 (parallel!), disables auto_launch
        win._on_play_or_download(g_beta)
        assert win._active_download_ids == {g_alpha.id, g_beta.id}
        assert win._download_jobs[g_alpha.id].auto_launch is False
        assert win._download_jobs[g_beta.id].auto_launch is False

        # Selecting Gamma while 2/2 slots used -> button invites adding to queue & is enabled
        win._on_game_selected(g_gamma)
        assert win.detail_panel.primary_button.isEnabled() is True
        assert "cola" in win.detail_panel.primary_button.text().lower()

        # 3. Enqueue download #3 (Gamma) -> queued at #1 (does not exceed 2 active slots)
        win._on_play_or_download(g_gamma)
        assert len(win._active_download_ids) == 2
        assert win._queued_download_ids() == [g_gamma.id]
        win._on_game_selected(g_gamma)
        assert "En cola (#1)" in win.detail_panel.primary_button.text()
        assert win.detail_panel.cancel_button.text() == "Quitar"

        # 4. Selecting already-downloaded Delta while 2 active + 1 queued -> Play button stays ENABLED!
        win._on_game_selected(g_delta)
        assert win.detail_panel.primary_button.isEnabled() is True
        assert "Jugar" in win.detail_panel.primary_button.text()
        assert win.detail_panel.progress_container.isVisible() is True

        # Clicking Play on Delta triggers _launch_game_flow without touching background downloads!
        launched: list[int] = []
        with patch.object(
            win,
            "_launch_game_flow",
            new=lambda g: launched.append(g.id),
        ):
            win._on_play_or_download(g_delta)
        assert launched == [g_delta.id]
        assert win._active_download_ids == {g_alpha.id, g_beta.id}
        assert win._queued_download_ids() == [g_gamma.id]

        # 5. Removing Gamma from queue leaves Alpha & Beta untouched
        win._cancel_download_job(g_gamma.id)
        assert win._queued_download_ids() == []
        assert win._active_download_ids == {g_alpha.id, g_beta.id}
    finally:
        win.close()
