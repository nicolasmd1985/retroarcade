"""Shared pytest fixtures for RetroVault tests."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

# Ensure Qt runs cleanly headless in CI / sandbox environments
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("SDL_AUDIODRIVER", "dummy")

from retrovault.core.bios_manager import BiosManager
from retrovault.core.core_manager import CoreManager
from retrovault.core.launcher import HybridLauncher
from retrovault.data.catalog_manager import CatalogManager
from retrovault.data.database import Database
from retrovault.data.source_manager import SourceManager
from retrovault.paths import AppPaths, project_root


@pytest.fixture
def app_paths(tmp_path: Path) -> AppPaths:
    paths = AppPaths.default(data_root=tmp_path / "retrovault_data", config_root=project_root() / "config")
    paths.ensure_dirs()
    return paths


@pytest.fixture
def db(app_paths: AppPaths) -> Database:
    database = Database(app_paths.db_path)
    yield database
    database.close()


@pytest.fixture
def source_manager(app_paths: AppPaths) -> SourceManager:
    user_sources = app_paths.data_dir / "config" / "sources.json"
    return SourceManager(app_paths.sources_config_path, user_sources_path=user_sources)


@pytest.fixture
def catalog_manager(
    app_paths: AppPaths, db: Database, source_manager: SourceManager
) -> CatalogManager:
    return CatalogManager(app_paths, db, source_manager)


@pytest.fixture
def core_manager(app_paths: AppPaths) -> CoreManager:
    return CoreManager(app_paths)


@pytest.fixture
def bios_manager(app_paths: AppPaths, source_manager: SourceManager) -> BiosManager:
    return BiosManager(app_paths, source_manager)


@pytest.fixture
def launcher(
    app_paths: AppPaths, core_manager: CoreManager, bios_manager: BiosManager
) -> HybridLauncher:
    return HybridLauncher(app_paths, core_manager, bios_manager)


@pytest.fixture(scope="session")
def qapp():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app
