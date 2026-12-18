"""Entry point for `python -m retrovault`."""

from __future__ import annotations

import asyncio
import logging
import sys

import qasync
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from retrovault import __app_name__, __version__
from retrovault.core.bios_manager import BiosManager
from retrovault.core.core_manager import CoreManager
from retrovault.core.launcher import HybridLauncher
from retrovault.core.resolver_manager import ResolverManager
from retrovault.data.catalog_manager import CatalogManager
from retrovault.data.database import Database
from retrovault.data.libretro_catalog import LibretroCatalogSyncer
from retrovault.data.source_manager import SourceManager
from retrovault.input.gamepad_manager import GamepadManager
from retrovault.logging_setup import configure_logging
from retrovault.paths import AppPaths
from retrovault.ui.main_window import MainWindow
from retrovault.ui.theme import build_stylesheet


def create_application_stack(
    paths: AppPaths | None = None,
) -> tuple[
    AppPaths,
    Database,
    SourceManager,
    CatalogManager,
    CoreManager,
    BiosManager,
    HybridLauncher,
    GamepadManager,
]:
    """Assemble all core services cleanly (also reused by integration tests)."""
    app_paths = paths or AppPaths.default()
    app_paths.ensure_dirs()
    configure_logging(app_paths.logs_dir)

    db = Database(app_paths.db_path)
    user_sources = app_paths.data_dir / "config" / "sources.json"
    source_manager = SourceManager(app_paths.sources_config_path, user_sources_path=user_sources)
    catalog_manager = CatalogManager(app_paths, db, source_manager)
    core_manager = CoreManager(app_paths)
    resolver_manager = ResolverManager(app_paths, db, source_manager)
    bios_manager = BiosManager(app_paths, source_manager, resolver=resolver_manager)
    launcher = HybridLauncher(app_paths, core_manager, bios_manager)
    gamepad_manager = GamepadManager()
    return (
        app_paths,
        db,
        source_manager,
        catalog_manager,
        core_manager,
        bios_manager,
        launcher,
        gamepad_manager,
    )


def main() -> int:
    """Launch RetroVault desktop application with Qt6 + qasync event loop."""
    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )
    app = QApplication(sys.argv)
    app.setApplicationName(__app_name__)
    app.setApplicationVersion(__version__)
    app.setStyleSheet(build_stylesheet())

    loop = qasync.QEventLoop(app)
    asyncio.set_event_loop(loop)

    (
        paths,
        db,
        source_manager,
        catalog_manager,
        core_manager,
        bios_manager,
        launcher,
        gamepad_manager,
    ) = create_application_stack()

    logger = logging.getLogger("retrovault.main")
    logger.info("Iniciando RetroVault v%s (datos en %s)", __version__, paths.data_dir)

    window = MainWindow(
        paths=paths,
        db=db,
        source_manager=source_manager,
        catalog_manager=catalog_manager,
        core_manager=core_manager,
        bios_manager=bios_manager,
        launcher=launcher,
        gamepad_manager=gamepad_manager,
    )
    window.show()

    with loop:
        return int(loop.run_forever())


if __name__ == "__main__":
    raise SystemExit(main())
