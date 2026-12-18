"""Centralized filesystem paths and atomic file utilities for RetroVault."""

from __future__ import annotations

import os
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path


def project_root() -> Path:
    """Return the root directory of the RetroVault repository/package."""
    return Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class AppPaths:
    """Resolved filesystem paths used by RetroVault."""

    data_dir: Path
    config_dir: Path
    cores_dir: Path
    system_dir: Path
    roms_dir: Path
    thumbnails_dir: Path
    dats_dir: Path
    torrents_dir: Path
    logs_dir: Path
    dolphin_dir: Path
    dolphin_config_dir: Path
    pcsx2_dir: Path
    pcsx2_config_dir: Path
    xemu_dir: Path
    xemu_config_path: Path
    xemu_hdd_path: Path
    xemu_eeprom_path: Path
    emulators_dir: Path
    retroarch_cfg: Path
    db_path: Path
    settings_path: Path
    systems_config_path: Path
    sources_config_path: Path
    sources_example_path: Path

    @classmethod
    def default(
        cls,
        data_root: Path | None = None,
        config_root: Path | None = None,
        platform_override: str | None = None,
    ) -> "AppPaths":
        """Build default OS-native data paths (XDG Linux / %LOCALAPPDATA% Windows / App Support macOS)."""
        if data_root is None:
            plat = (platform_override or sys.platform).lower()
            if plat.startswith("win"):
                local_app = os.environ.get("LOCALAPPDATA")
                base_data = Path(local_app) if local_app else Path.home() / "AppData" / "Local"
                data_dir = base_data / "RetroVault"
            elif plat == "darwin":
                data_dir = Path.home() / "Library" / "Application Support" / "RetroVault"
            else:
                xdg_data = os.environ.get("XDG_DATA_HOME")
                base_data = Path(xdg_data) if xdg_data else Path.home() / ".local" / "share"
                data_dir = base_data / "retrovault"
        else:
            data_dir = Path(data_root)

        repo_config = project_root() / "config"
        config_dir = Path(config_root) if config_root is not None else repo_config

        # Prefer user-editable sources.json in data_dir if present, else repo config
        user_sources = data_dir / "config" / "sources.json"
        sources_path = user_sources if user_sources.exists() else config_dir / "sources.json"

        return cls(
            data_dir=data_dir,
            config_dir=config_dir,
            cores_dir=data_dir / "cores",
            system_dir=data_dir / "system",
            roms_dir=data_dir / "roms",
            thumbnails_dir=data_dir / "thumbnails",
            dats_dir=data_dir / "dats",
            torrents_dir=data_dir / "torrents",
            logs_dir=data_dir / "logs",
            dolphin_dir=data_dir / "dolphin",
            dolphin_config_dir=data_dir / "dolphin" / "Config",
            pcsx2_dir=data_dir / "pcsx2_xdg" / "PCSX2",
            pcsx2_config_dir=data_dir / "pcsx2_xdg" / "PCSX2" / "inis",
            xemu_dir=data_dir / "xemu",
            xemu_config_path=data_dir / "xemu" / "xemu.toml",
            xemu_hdd_path=data_dir / "xemu" / "xbox_hdd.qcow2",
            xemu_eeprom_path=data_dir / "xemu" / "eeprom.bin",
            emulators_dir=data_dir / "emulators",
            retroarch_cfg=data_dir / "retroarch_retrovault.cfg",
            db_path=data_dir / "retrovault.db",
            settings_path=data_dir / "config" / "settings.json",
            systems_config_path=config_dir / "systems.json",
            sources_config_path=sources_path,
            sources_example_path=config_dir / "sources.example.json",
        )

    def ensure_dirs(self) -> None:
        """Create all runtime directories if they do not exist."""
        for directory in (
            self.data_dir,
            self.cores_dir,
            self.system_dir,
            self.system_dir / "dc",
            self.system_dir / "pcsx2",
            self.system_dir / "xbox",
            self.roms_dir,
            self.thumbnails_dir,
            self.dats_dir,
            self.torrents_dir,
            self.logs_dir,
            self.dolphin_dir,
            self.dolphin_config_dir,
            self.pcsx2_dir,
            self.pcsx2_config_dir,
            self.xemu_dir,
            self.emulators_dir,
            self.data_dir / "saves",
            self.data_dir / "states",
            self.data_dir / "screenshots",
            self.data_dir / "config",
        ):
            directory.mkdir(parents=True, exist_ok=True)

    def system_rom_dir(self, system_id: str) -> Path:
        """Return and create the ROM cache directory for a given system."""
        path = self.roms_dir / system_id
        path.mkdir(parents=True, exist_ok=True)
        return path

    def system_thumbnail_dir(self, system_id: str) -> Path:
        """Return and create the boxart thumbnail cache directory for a given system."""
        path = self.thumbnails_dir / system_id
        path.mkdir(parents=True, exist_ok=True)
        return path


def atomic_write_text(path: Path, content: str, encoding: str = "utf-8") -> None:
    """Write text atomically via a temporary file in the same directory."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding=encoding) as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise
