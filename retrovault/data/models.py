"""Typed domain models for RetroVault."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any


class BackendType(str, Enum):
    RETROARCH = "retroarch"
    DOLPHIN = "dolphin"
    PCSX2 = "pcsx2"
    XEMU = "xemu"


class FilterMode(str, Enum):
    ALL = "all"
    DOWNLOADED = "downloaded"
    FAVORITES = "favorites"


class BiosHealthState(str, Enum):
    OK = "ok"
    MISSING = "missing"
    INVALID_MD5 = "invalid_md5"
    OPTIONAL_MISSING = "optional_missing"


@dataclass(frozen=True)
class BiosSpec:
    """Specification for a required or optional console BIOS file."""

    filename: str
    md5: str
    required: bool = True
    subdir: str = ""
    alt_md5: tuple[str, ...] = ()
    valid_sizes: tuple[int, ...] = ()
    keep_compressed: bool = False
    description: str = ""

    def all_valid_md5s(self) -> set[str]:
        hashes = {self.md5.lower().strip()}
        for h in self.alt_md5:
            if h.strip():
                hashes.add(h.lower().strip())
        return hashes

    def is_valid_file(self, actual_md5: str, size_bytes: int) -> bool:
        """Verify strict MD5 match, or exact flash size for user-mutable console flash (e.g. NDS firmware.bin)."""
        if actual_md5.lower() in self.all_valid_md5s():
            return True
        if self.valid_sizes and size_bytes in self.valid_sizes:
            return True
        return False

    def relative_path(self) -> Path:
        return Path(self.subdir) / self.filename if self.subdir else Path(self.filename)


@dataclass(frozen=True)
class SystemConfig:
    """Configuration for a retro console supported by RetroVault."""

    id: str
    name: str
    short_name: str
    manufacturer: str
    year: int
    backend: BackendType
    core: str
    fallback_core: str | None
    extensions: tuple[str, ...]
    keep_compressed: bool
    is_3d_heavy: bool
    accent_color: str
    thumbnail_playlist: str
    bios: tuple[BiosSpec, ...] = ()
    dat_urls: tuple[str, ...] = ()
    archive_queries: tuple[str, ...] = ()

    def extension_priority(self, ext: str) -> int:
        """Lower return value means higher priority."""
        normalized = ext.lower()
        try:
            return self.extensions.index(normalized)
        except ValueError:
            return len(self.extensions) + 100

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "SystemConfig":
        bios_specs = tuple(
            BiosSpec(
                filename=b["filename"],
                md5=b["md5"].lower(),
                required=bool(b.get("required", True)),
                subdir=str(b.get("subdir", "")),
                alt_md5=tuple(h.lower() for h in b.get("alt_md5", [])),
                valid_sizes=tuple(int(sz) for sz in b.get("valid_sizes", [])),
                keep_compressed=bool(b.get("keep_compressed", False)),
                description=str(b.get("description", "")),
            )
            for b in data.get("bios", [])
        )
        return cls(
            id=str(data["id"]),
            name=str(data["name"]),
            short_name=str(data["short_name"]),
            manufacturer=str(data.get("manufacturer", "")),
            year=int(data.get("year", 1990)),
            backend=BackendType(data["backend"]),
            core=str(data["core"]),
            fallback_core=data.get("fallback_core"),
            extensions=tuple(e.lower() for e in data.get("extensions", [])),
            keep_compressed=bool(data.get("keep_compressed", False)),
            is_3d_heavy=bool(data.get("is_3d_heavy", False)),
            accent_color=str(data.get("accent_color", "#3B82F6")),
            thumbnail_playlist=str(data.get("thumbnail_playlist", "")),
            bios=bios_specs,
            dat_urls=tuple(str(u) for u in data.get("dat_urls", [])),
            archive_queries=tuple(str(q) for q in data.get("archive_queries", [])),
        )


@dataclass
class GameEntry:
    """A catalog game record (remote, DAT-indexed, or locally cached)."""

    id: int | None
    system_id: str
    title: str
    clean_title: str
    filename: str
    extension: str
    source_id: str
    download_url: str
    region: str = ""
    size_bytes: int = 0
    description: str = ""
    local_path: str | None = None
    local_size_bytes: int = 0
    is_favorite: bool = False
    boxart_path: str | None = None
    play_count: int = 0
    last_played: str | None = None
    canonical_title: str = ""
    crc32: str = ""
    md5: str = ""
    sha1: str = ""
    is_primary_1g1r: bool = True
    is_non_retail: bool = False
    genre: str = ""

    @property
    def is_downloaded(self) -> bool:
        return bool(self.local_path and Path(self.local_path).is_file())


@dataclass(frozen=True)
class ArchiveAuthConfig:
    """Optional Internet Archive free session cookies (sent strictly to archive.org domains)."""

    logged_in_user: str = ""
    logged_in_sig: str = ""

    @property
    def is_configured(self) -> bool:
        return bool(self.logged_in_user.strip() and self.logged_in_sig.strip())


@dataclass(frozen=True)
class ResolvedSource:
    """Resolved download source produced by the 4-level cascading ResolverManager."""

    source_level: int  # 1=local, 2=sources.json, 3=archive.org search, 4=torrent_index
    source_name: str
    filename: str
    url: str = ""
    local_path: Path | None = None
    size_bytes: int = 0
    torrent_path: Path | None = None
    torrent_file_index: int | None = None
    archive_identifier: str = ""


@dataclass
class SystemCounts:
    """Aggregate game counts and cached size for a system."""

    system_id: str
    total: int = 0
    downloaded: int = 0
    favorites: int = 0
    cache_bytes: int = 0


@dataclass
class BiosCheckResult:
    """Verification result for a single BIOS file."""

    spec: BiosSpec
    path: Path
    state: BiosHealthState
    actual_md5: str | None = None


@dataclass
class DownloadProgress:
    """Live progress snapshot for a streaming download."""

    task_id: str
    label: str
    downloaded_bytes: int
    total_bytes: int
    speed_bps: float
    stage: str = "downloading"  # downloading | extracting | verifying | done | cancelled

    @property
    def percent(self) -> float:
        if self.total_bytes <= 0:
            return 0.0
        return min(100.0, (self.downloaded_bytes / self.total_bytes) * 100.0)


@dataclass
class GamepadState:
    """Current connection and battery status of the DualSense / SDL2 controller."""

    connected: bool = False
    name: str = ""
    battery_percent: int | None = None
    connection_type: str = ""  # USB-C | Bluetooth | Unknown
    is_dualsense: bool = False
    paused: bool = False


@dataclass
class SourceSyncReport:
    """Summary returned after syncing one or more catalog sources."""

    sources_synced: int = 0
    games_indexed: int = 0
    errors: list[str] = field(default_factory=list)
