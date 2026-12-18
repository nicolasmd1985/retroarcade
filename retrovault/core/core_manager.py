"""Libretro core manager and hybrid emulator binary detection (Linux / Windows / macOS)."""

from __future__ import annotations

import logging
import os
import shutil
import struct
import subprocess
import tarfile
import zipfile
from dataclasses import dataclass
from pathlib import Path

import httpx

from retrovault.core.downloader import (
    CancelToken,
    DownloadCancelledError,
    DownloadError,
    ProgressCallback,
    download_file_async,
    extract_7z_archive,
    extract_archive_async,
)
from retrovault.core.hardware_profiler import OSType, detect_arch, detect_os
from retrovault.data.models import BackendType, SystemConfig
from retrovault.paths import AppPaths

logger = logging.getLogger("retrovault.cores")

LIBRETRO_BUILDBOT_BASE = "https://buildbot.libretro.com/nightly/linux/x86_64/latest"
DOLPHIN_FLATPAK_ID = "org.DolphinEmu.dolphin-emu"
RETROARCH_FLATPAK_ID = "org.libretro.RetroArch"
PCSX2_FLATPAK_ID = "net.pcsx2.PCSX2"
PCSX2_VERSION = "2.8.2"
PCSX2_APPIMAGE_URL = (
    f"https://github.com/PCSX2/pcsx2/releases/download/v{PCSX2_VERSION}/"
    f"pcsx2-v{PCSX2_VERSION}-linux-appimage-x64-Qt.AppImage"
)
PCSX2_WINDOWS_7Z_URL = (
    f"https://github.com/PCSX2/pcsx2/releases/download/v{PCSX2_VERSION}/"
    f"pcsx2-v{PCSX2_VERSION}-windows-x64-Qt.7z"
)
PCSX2_MACOS_TAR_URL = (
    f"https://github.com/PCSX2/pcsx2/releases/download/v{PCSX2_VERSION}/"
    f"pcsx2-v{PCSX2_VERSION}-macos-Qt.tar.xz"
)
XEMU_FLATPAK_ID = "app.xemu.xemu"
XEMU_VERSION = "0.8.140"
XEMU_APPIMAGE_URL = (
    f"https://github.com/xemu-project/xemu/releases/download/v{XEMU_VERSION}/"
    f"xemu-{XEMU_VERSION}-x86_64.AppImage"
)
XEMU_WINDOWS_ZIP_URL = (
    f"https://github.com/xemu-project/xemu/releases/download/v{XEMU_VERSION}/"
    f"xemu-{XEMU_VERSION}-windows-x86_64.zip"
)
XEMU_MACOS_ZIP_URL = (
    f"https://github.com/xemu-project/xemu/releases/download/v{XEMU_VERSION}/"
    f"xemu-{XEMU_VERSION}-macos-universal.zip"
)
XEMU_HDD_URL = (
    "https://github.com/xemu-project/xemu-dashboard/releases/download/"
    "v20260516-0955/xbox_hdd.qcow2"
)
XEMU_HDD_FALLBACK_ZIP_URL = (
    "https://github.com/xemu-project/xemu-hdd-image/releases/download/"
    "1.0/xbox_hdd.qcow2.zip"
)
DOLPHIN_VERSION = "2609b"
DOLPHIN_WINDOWS_7Z_URL = (
    f"https://dl.dolphin-emu.org/releases/{DOLPHIN_VERSION}/dolphin-{DOLPHIN_VERSION}-x64.7z"
)
DOLPHIN_MACOS_DMG_URL = (
    f"https://dl.dolphin-emu.org/releases/{DOLPHIN_VERSION}/dolphin-{DOLPHIN_VERSION}-universal.dmg"
)
MANAGED_VERSION_FILE = ".retrovault_version"
_PT_GNU_STACK = 0x6474E551
_PF_X = 0x1


def libretro_core_extension(os_type: OSType | None = None) -> str:
    """Return shared-library extension for Libretro cores on the target OS."""
    target = os_type or detect_os()
    if target == OSType.WINDOWS:
        return ".dll"
    if target == OSType.MACOS:
        return ".dylib"
    return ".so"


def libretro_buildbot_base(os_type: OSType | None = None, arch: str | None = None) -> str:
    """Return official Libretro nightly buildbot directory for Linux, Windows, or macOS."""
    target_os = os_type or detect_os()
    target_arch = arch or detect_arch()
    if target_os == OSType.WINDOWS:
        return "https://buildbot.libretro.com/nightly/windows/x86_64/latest"
    if target_os == OSType.MACOS:
        mac_arch = "arm64" if target_arch == "arm64" else "x86_64"
        return f"https://buildbot.libretro.com/nightly/apple/osx/{mac_arch}/latest"
    return LIBRETRO_BUILDBOT_BASE


def clear_macos_quarantine(target_path: Path) -> None:
    """Strip macOS Gatekeeper quarantine xattr from downloaded cores/apps (no-op off macOS)."""
    if detect_os() != OSType.MACOS or not target_path.exists():
        return
    if shutil.which("xattr"):
        try:
            subprocess.run(
                ["xattr", "-dr", "com.apple.quarantine", str(target_path)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=10.0,
                check=False,
            )
        except Exception:
            pass


def ensure_macos_app_executable(app_root: Path) -> None:
    """Ensure all binaries inside macOS .app/Contents/MacOS/ carry +x permissions."""
    if not app_root.exists():
        return
    for macos_dir in app_root.rglob("MacOS"):
        if macos_dir.is_dir() and macos_dir.parent.name == "Contents":
            for bin_file in macos_dir.iterdir():
                if bin_file.is_file():
                    try:
                        bin_file.chmod(bin_file.stat().st_mode | 0o755)
                    except OSError:
                        pass


def extract_macos_zip(zip_path: Path, target_dir: Path) -> None:
    """Extract macOS .app .zip preserving symlinks, code signatures, and +x permissions via ditto."""
    target_dir.mkdir(parents=True, exist_ok=True)
    if shutil.which("ditto"):
        res = subprocess.run(
            ["ditto", "-xk", str(zip_path), str(target_dir)],
            capture_output=True,
            text=True,
            timeout=120.0,
            check=False,
        )
        if res.returncode == 0:
            ensure_macos_app_executable(target_dir)
            return
    if shutil.which("unzip"):
        res = subprocess.run(
            ["unzip", "-oq", str(zip_path), "-d", str(target_dir)],
            capture_output=True,
            text=True,
            timeout=120.0,
            check=False,
        )
        if res.returncode == 0:
            ensure_macos_app_executable(target_dir)
            return
    with zipfile.ZipFile(zip_path, "r") as zf:
        zf.extractall(target_dir)
    ensure_macos_app_executable(target_dir)


def clear_elf_execstack(so_path: Path) -> bool:
    """Clear the ELF64 PT_GNU_STACK PF_X (executable stack) flag in-place if set.

    Ubuntu 25.04+/26.04+ (glibc 2.41+) rejects dlopen() on shared libraries marked
    with PT_GNU_STACK RWE ('cannot enable executable stack as shared object requires').
    Some Libretro buildbot cores (e.g. melonds_libretro.so) still ship with PF_X set
    from assembly units lacking .note.GNU-stack; clearing PF_X matches `execstack -c`.
    Returns True if the file was patched, False otherwise.
    """
    if not so_path.is_file():
        return False
    try:
        with open(so_path, "r+b") as handle:
            ident = handle.read(64)
            if len(ident) < 64 or ident[:4] != b"\x7fELF" or ident[4] != 2 or ident[5] != 1:
                return False  # Only 64-bit little-endian ELF (x86_64)
            (e_phoff,) = struct.unpack_from("<Q", ident, 32)
            e_phentsize, e_phnum = struct.unpack_from("<HH", ident, 54)
            if e_phentsize < 8 or e_phnum == 0 or e_phnum > 512:
                return False

            for idx in range(e_phnum):
                off = e_phoff + idx * e_phentsize
                handle.seek(off)
                hdr = handle.read(8)
                if len(hdr) < 8:
                    break
                p_type, p_flags = struct.unpack_from("<II", hdr, 0)
                if p_type == _PT_GNU_STACK:
                    if p_flags & _PF_X:
                        new_flags = p_flags & ~_PF_X
                        handle.seek(off + 4)
                        handle.write(struct.pack("<I", new_flags))
                        handle.flush()
                        logger.info(
                            "Corregida bandera PT_GNU_STACK (noexecstack para glibc 2.41+) en %s",
                            so_path.name,
                        )
                        return True
                    return False
    except OSError as exc:
        logger.warning("No se pudo inspeccionar/parchear PT_GNU_STACK en %s: %s", so_path, exc)
    return False


@dataclass(frozen=True)
class EmulatorBinary:
    """Resolved emulator invocation prefix (native binary or Flatpak)."""

    backend: BackendType
    available: bool
    is_flatpak: bool
    command_prefix: tuple[str, ...]
    display_label: str


class CoreManager:
    """Resolves RetroArch/Dolphin binaries and downloads missing Libretro cores."""

    def __init__(self, paths: AppPaths, os_type: OSType | None = None, arch: str | None = None) -> None:
        self.paths = paths
        self.os_type: OSType = os_type or detect_os()
        self.arch: str = arch or detect_arch()
        self._dolphin_cache: EmulatorBinary | None = None
        self._pcsx2_cache: EmulatorBinary | None = None
        self._xemu_cache: EmulatorBinary | None = None

    def core_path(self, core_name: str) -> Path:
        """Return full path for a Libretro core (.so/.dll/.dylib) inside cores_dir."""
        ext = libretro_core_extension(self.os_type)
        base = core_name
        for known in (".so", ".dll", ".dylib"):
            if base.endswith(known):
                base = base[: -len(known)]
                break
        return self.paths.cores_dir / f"{base}{ext}"

    @staticmethod
    def core_download_url(
        core_name: str,
        os_type: OSType | None = None,
        arch: str | None = None,
    ) -> str:
        """Build official Libretro buildbot core URL for Linux (.so), Windows (.dll), or macOS (.dylib)."""
        target_os = os_type or detect_os()
        ext = libretro_core_extension(target_os)
        base = core_name
        for known in (".so", ".dll", ".dylib"):
            if base.endswith(known):
                base = base[: -len(known)]
                break
        return f"{libretro_buildbot_base(target_os, arch)}/{base}{ext}.zip"

    def _find_first_existing(self, candidates: tuple[Path, ...]) -> Path | None:
        for cand in candidates:
            if cand.is_file():
                return cand
        return None

    @staticmethod
    def _is_managed_outdated(
        emu_dir: Path,
        expected_version: str,
        existing: EmulatorBinary,
    ) -> bool:
        """Return True if `existing` is a RetroVault-managed install whose version stamp is missing or older."""
        if not existing.available or existing.is_flatpak or not existing.command_prefix:
            return False
        try:
            bin_path = Path(existing.command_prefix[0]).resolve()
            dir_resolved = emu_dir.resolve()
            if dir_resolved not in bin_path.parents and bin_path != dir_resolved:
                return False
        except OSError:
            return False
        stamp = emu_dir / MANAGED_VERSION_FILE
        if not stamp.is_file():
            return True
        try:
            current = stamp.read_text(encoding="utf-8").strip()
            return current != expected_version
        except OSError:
            return True

    @staticmethod
    def _write_version_stamp(emu_dir: Path, version: str) -> None:
        try:
            emu_dir.mkdir(parents=True, exist_ok=True)
            (emu_dir / MANAGED_VERSION_FILE).write_text(f"{version}\n", encoding="utf-8")
        except OSError as exc:
            logger.debug("No se pudo guardar marca de versión en %s: %s", emu_dir, exc)

    def detect_retroarch(self) -> EmulatorBinary:
        """Detect native RetroArch binary (Linux / Windows / macOS) or Linux Flatpak."""
        if self.os_type == OSType.WINDOWS:
            prog = Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
            local = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local")))
            win_cands = (
                self.paths.emulators_dir / "retroarch" / "retroarch.exe",
                Path(r"C:\RetroArch-Win64\retroarch.exe"),
                prog / "RetroArch" / "retroarch.exe",
                local / "RetroArch" / "retroarch.exe",
            )
            found = self._find_first_existing(win_cands)
            native = str(found) if found else shutil.which("retroarch")
            if native:
                return EmulatorBinary(
                    backend=BackendType.RETROARCH,
                    available=True,
                    is_flatpak=False,
                    command_prefix=(native,),
                    display_label=f"RetroArch Windows ({Path(native).name})",
                )
        elif self.os_type == OSType.MACOS:
            mac_cands = (
                Path("/Applications/RetroArch.app/Contents/MacOS/RetroArch"),
                Path.home() / "Applications" / "RetroArch.app" / "Contents" / "MacOS" / "RetroArch",
                self.paths.emulators_dir / "retroarch" / "RetroArch.app" / "Contents" / "MacOS" / "RetroArch",
            )
            found = self._find_first_existing(mac_cands)
            native = str(found) if found else shutil.which("retroarch")
            if native:
                return EmulatorBinary(
                    backend=BackendType.RETROARCH,
                    available=True,
                    is_flatpak=False,
                    command_prefix=(native,),
                    display_label="RetroArch macOS (Metal)",
                )
        else:
            native = shutil.which("retroarch")
            if native:
                return EmulatorBinary(
                    backend=BackendType.RETROARCH,
                    available=True,
                    is_flatpak=False,
                    command_prefix=(native,),
                    display_label=f"RetroArch nativo ({native})",
                )

            if self._is_flatpak_installed(RETROARCH_FLATPAK_ID):
                return EmulatorBinary(
                    backend=BackendType.RETROARCH,
                    available=True,
                    is_flatpak=True,
                    command_prefix=("flatpak", "run", RETROARCH_FLATPAK_ID),
                    display_label=f"RetroArch Flatpak ({RETROARCH_FLATPAK_ID})",
                )

        return EmulatorBinary(
            backend=BackendType.RETROARCH,
            available=False,
            is_flatpak=False,
            command_prefix=(),
            display_label="RetroArch no instalado",
        )

    @staticmethod
    def _binary_runs_cleanly(binary_path: str) -> bool:
        """Verify an emulator binary runs --version without crashing (e.g. Ubuntu 26.04 Qt6 ABI segfault)."""
        try:
            res = subprocess.run(
                [binary_path, "--version"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=4.0,
                check=False,
            )
            return res.returncode == 0
        except Exception:
            return False

    def detect_dolphin(self, refresh: bool = False) -> EmulatorBinary:
        """Detect working native Dolphin Standalone binary or Flatpak (never dolphin_libretro.so).

        On distros where the Qt GUI wrapper `dolphin-emu` segfaults due to Qt ABI mismatch
        (such as Ubuntu 26.04's dolphin-emu 2512 + Qt 6.10.2), automatically falls back to
        Flatpak (native Wayland Qt6) or `dolphin-emu-nogui`.
        """
        if self._dolphin_cache is not None and not refresh:
            return self._dolphin_cache

        if self.os_type == OSType.WINDOWS:
            prog = Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
            local = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local")))
            dolphin_dir = self.paths.emulators_dir / "dolphin"
            win_cands = (
                dolphin_dir / "Dolphin.exe",
                dolphin_dir / "Dolphin-x64" / "Dolphin.exe",
                prog / "Dolphin" / "Dolphin.exe",
                prog / "Dolphin-x64" / "Dolphin.exe",
                local / "Dolphin" / "Dolphin.exe",
            )
            found = self._find_first_existing(win_cands)
            if not found and dolphin_dir.is_dir():
                matches = list(dolphin_dir.rglob("Dolphin.exe"))
                found = matches[0] if matches else None
            native_win = str(found) if found else shutil.which("Dolphin")
            if native_win:
                self._dolphin_cache = EmulatorBinary(
                    backend=BackendType.DOLPHIN,
                    available=True,
                    is_flatpak=False,
                    command_prefix=(native_win,),
                    display_label="Dolphin Standalone (Windows)",
                )
                return self._dolphin_cache
            return EmulatorBinary(
                backend=BackendType.DOLPHIN,
                available=False,
                is_flatpak=False,
                command_prefix=(),
                display_label="Dolphin Standalone (se descargará automáticamente)",
            )

        if self.os_type == OSType.MACOS:
            dolphin_dir = self.paths.emulators_dir / "dolphin"
            mac_cands = (
                dolphin_dir / "Dolphin.app" / "Contents" / "MacOS" / "Dolphin",
                Path("/Applications/Dolphin.app/Contents/MacOS/Dolphin"),
                Path.home() / "Applications" / "Dolphin.app" / "Contents" / "MacOS" / "Dolphin",
            )
            found = self._find_first_existing(mac_cands)
            if not found and dolphin_dir.is_dir():
                matches = list(dolphin_dir.rglob("Contents/MacOS/Dolphin"))
                found = matches[0] if matches else None
            native_mac = str(found) if found else shutil.which("dolphin-emu")
            if native_mac:
                if found:
                    ensure_macos_app_executable(found.parent.parent.parent)
                self._dolphin_cache = EmulatorBinary(
                    backend=BackendType.DOLPHIN,
                    available=True,
                    is_flatpak=False,
                    command_prefix=(native_mac,),
                    display_label="Dolphin Standalone (macOS)",
                )
                return self._dolphin_cache
            return EmulatorBinary(
                backend=BackendType.DOLPHIN,
                available=False,
                is_flatpak=False,
                command_prefix=(),
                display_label="Dolphin Standalone (se descargará automáticamente)",
            )

        native_gui = shutil.which("dolphin-emu")
        native_nogui = shutil.which("dolphin-emu-nogui")

        if native_gui and self._binary_runs_cleanly(native_gui):
            self._dolphin_cache = EmulatorBinary(
                backend=BackendType.DOLPHIN,
                available=True,
                is_flatpak=False,
                command_prefix=(native_gui,),
                display_label=f"Dolphin Standalone ({native_gui})",
            )
            return self._dolphin_cache

        if self._is_flatpak_installed(DOLPHIN_FLATPAK_ID):
            if native_gui:
                logger.info(
                    "El binario Qt '%s' falló la prueba --version; usando Dolphin Flatpak (%s) con Wayland nativo.",
                    native_gui,
                    DOLPHIN_FLATPAK_ID,
                )
            self._dolphin_cache = EmulatorBinary(
                backend=BackendType.DOLPHIN,
                available=True,
                is_flatpak=True,
                command_prefix=("flatpak", "run", DOLPHIN_FLATPAK_ID),
                display_label=f"Dolphin Flatpak ({DOLPHIN_FLATPAK_ID})",
            )
            return self._dolphin_cache

        if native_nogui and self._binary_runs_cleanly(native_nogui):
            if native_gui:
                logger.warning(
                    "El binario Qt '%s' falló la prueba --version; usando '%s' (sin GUI Qt).",
                    native_gui,
                    native_nogui,
                )
            self._dolphin_cache = EmulatorBinary(
                backend=BackendType.DOLPHIN,
                available=True,
                is_flatpak=False,
                command_prefix=(native_nogui,),
                display_label=f"Dolphin Standalone Directo ({native_nogui})",
            )
            return self._dolphin_cache

        return EmulatorBinary(
            backend=BackendType.DOLPHIN,
            available=False,
            is_flatpak=False,
            command_prefix=(),
            display_label="Dolphin Standalone no instalado",
        )

    async def ensure_dolphin_binary(
        self,
        on_progress: ProgressCallback | None = None,
        cancel_token: CancelToken | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> EmulatorBinary:
        """Ensure Dolphin Standalone is available (and up to date if managed) on Windows and macOS."""
        extract_target = self.paths.emulators_dir / "dolphin"
        existing = self.detect_dolphin()
        is_upgrade = self._is_managed_outdated(extract_target, DOLPHIN_VERSION, existing)
        if existing.available and not is_upgrade:
            return existing

        self.paths.emulators_dir.mkdir(parents=True, exist_ok=True)

        if self.os_type == OSType.WINDOWS:
            archive_path = self.paths.emulators_dir / "dolphin-win.7z"
            try:
                logger.info(
                    "%s Dolphin Standalone Windows v%s desde %s",
                    "Actualizando" if is_upgrade else "Descargando",
                    DOLPHIN_VERSION,
                    DOLPHIN_WINDOWS_7Z_URL,
                )
                await download_file_async(
                    url=DOLPHIN_WINDOWS_7Z_URL,
                    dest_path=archive_path,
                    task_id="emulator:dolphin",
                    label=f"Emulador Dolphin Standalone v{DOLPHIN_VERSION} (Windows x64)",
                    on_progress=on_progress,
                    cancel_token=cancel_token,
                    client=client,
                )
                if extract_target.exists():
                    shutil.rmtree(extract_target, ignore_errors=True)
                extract_target.mkdir(parents=True, exist_ok=True)
                extract_7z_archive(archive_path, extract_target)
                archive_path.unlink(missing_ok=True)
                self._write_version_stamp(extract_target, DOLPHIN_VERSION)
            except DownloadCancelledError:
                archive_path.unlink(missing_ok=True)
                raise
            except Exception as exc:
                archive_path.unlink(missing_ok=True)
                if is_upgrade and existing.available:
                    logger.warning("No se pudo actualizar Dolphin (%s); usando versión local actual.", exc)
                    return existing
                raise DownloadError(f"No se pudo descargar/instalar Dolphin Windows: {exc}") from exc

            detected = self.detect_dolphin(refresh=True)
            if not detected.available:
                raise DownloadError("Dolphin Windows se descargó pero no se encontró Dolphin.exe.")
            return detected

        if self.os_type == OSType.MACOS:
            dmg_path = self.paths.emulators_dir / "dolphin-macos.dmg"
            mount_point = self.paths.emulators_dir / ".dolphin_dmg_mnt"
            try:
                logger.info(
                    "%s Dolphin Standalone macOS v%s desde %s",
                    "Actualizando" if is_upgrade else "Descargando",
                    DOLPHIN_VERSION,
                    DOLPHIN_MACOS_DMG_URL,
                )
                await download_file_async(
                    url=DOLPHIN_MACOS_DMG_URL,
                    dest_path=dmg_path,
                    task_id="emulator:dolphin",
                    label=f"Emulador Dolphin Standalone v{DOLPHIN_VERSION} (macOS Universal)",
                    on_progress=on_progress,
                    cancel_token=cancel_token,
                    client=client,
                )
                if extract_target.exists():
                    shutil.rmtree(extract_target, ignore_errors=True)
                extract_target.mkdir(parents=True, exist_ok=True)
                mount_point.mkdir(parents=True, exist_ok=True)
                att = subprocess.run(
                    [
                        "hdiutil",
                        "attach",
                        "-nobrowse",
                        "-readonly",
                        "-mountpoint",
                        str(mount_point),
                        str(dmg_path),
                    ],
                    capture_output=True,
                    text=True,
                    timeout=60.0,
                    check=False,
                )
                if att.returncode != 0:
                    raise DownloadError(f"hdiutil attach falló: {att.stderr.strip()}")
                try:
                    src_app = mount_point / "Dolphin.app"
                    if not src_app.is_dir():
                        matches = list(mount_point.glob("*.app"))
                        src_app = matches[0] if matches else src_app
                    if not src_app.is_dir():
                        raise DownloadError("No se encontró Dolphin.app dentro de la imagen DMG.")
                    dst_app = extract_target / "Dolphin.app"
                    subprocess.run(
                        ["ditto", str(src_app), str(dst_app)],
                        capture_output=True,
                        text=True,
                        timeout=120.0,
                        check=True,
                    )
                finally:
                    subprocess.run(
                        ["hdiutil", "detach", str(mount_point), "-quiet"],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=30.0,
                        check=False,
                    )
                    shutil.rmtree(mount_point, ignore_errors=True)
                dmg_path.unlink(missing_ok=True)
                ensure_macos_app_executable(extract_target)
                clear_macos_quarantine(extract_target)
                self._write_version_stamp(extract_target, DOLPHIN_VERSION)
            except DownloadCancelledError:
                dmg_path.unlink(missing_ok=True)
                raise
            except Exception as exc:
                dmg_path.unlink(missing_ok=True)
                if is_upgrade and existing.available:
                    logger.warning("No se pudo actualizar Dolphin macOS (%s); usando versión local actual.", exc)
                    return existing
                raise DownloadError(f"No se pudo descargar/instalar Dolphin macOS: {exc}") from exc

            detected = self.detect_dolphin(refresh=True)
            if not detected.available:
                raise DownloadError("Dolphin macOS se descargó pero no se encontró Dolphin.app.")
            return detected

        return existing

    def detect_pcsx2(self, refresh: bool = False) -> EmulatorBinary:
        """Detect PCSX2 Standalone across Linux, Windows, and macOS."""
        if self._pcsx2_cache is not None and not refresh:
            return self._pcsx2_cache

        if self.os_type == OSType.WINDOWS:
            prog = Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
            win_cands = (
                self.paths.emulators_dir / "pcsx2" / "pcsx2-qt.exe",
                self.paths.emulators_dir / "pcsx2" / "pcsx2-qtx64.exe",
                prog / "PCSX2" / "pcsx2-qt.exe",
            )
            found = self._find_first_existing(win_cands)
            if not found and (self.paths.emulators_dir / "pcsx2").is_dir():
                matches = list((self.paths.emulators_dir / "pcsx2").rglob("pcsx2-qt*.exe"))
                found = matches[0] if matches else None
            native_win = str(found) if found else shutil.which("pcsx2-qt")
            if native_win:
                self._pcsx2_cache = EmulatorBinary(
                    backend=BackendType.PCSX2,
                    available=True,
                    is_flatpak=False,
                    command_prefix=(native_win,),
                    display_label="PCSX2 Standalone (Windows)",
                )
                return self._pcsx2_cache
            return EmulatorBinary(
                backend=BackendType.PCSX2,
                available=False,
                is_flatpak=False,
                command_prefix=(),
                display_label="PCSX2 Standalone (se descargará automáticamente)",
            )

        if self.os_type == OSType.MACOS:
            mac_cands: list[Path] = [
                Path("/Applications/PCSX2.app/Contents/MacOS/PCSX2"),
                Path.home() / "Applications" / "PCSX2.app" / "Contents" / "MacOS" / "PCSX2",
            ]
            pcsx2_dir = self.paths.emulators_dir / "pcsx2"
            if pcsx2_dir.is_dir():
                for app_dir in sorted(pcsx2_dir.glob("PCSX2*.app")):
                    mac_cands.insert(0, app_dir / "Contents" / "MacOS" / "PCSX2")
            found = self._find_first_existing(tuple(mac_cands))
            if found:
                ensure_macos_app_executable(found.parent.parent.parent)
                self._pcsx2_cache = EmulatorBinary(
                    backend=BackendType.PCSX2,
                    available=True,
                    is_flatpak=False,
                    command_prefix=(str(found),),
                    display_label="PCSX2 Standalone (macOS)",
                )
                return self._pcsx2_cache
            return EmulatorBinary(
                backend=BackendType.PCSX2,
                available=False,
                is_flatpak=False,
                command_prefix=(),
                display_label="PCSX2 Standalone (se descargará automáticamente)",
            )

        # 1. Managed extracted AppImage (instant startup, zero FUSE dependency)
        extracted_apprun = self.paths.emulators_dir / "pcsx2" / "AppRun"
        if extracted_apprun.is_file():
            self._pcsx2_cache = EmulatorBinary(
                backend=BackendType.PCSX2,
                available=True,
                is_flatpak=False,
                command_prefix=(str(extracted_apprun),),
                display_label=f"PCSX2 Standalone ({extracted_apprun.parent.name})",
            )
            return self._pcsx2_cache

        # 2. Managed AppImage directly
        managed_appimage = self.paths.emulators_dir / "pcsx2.AppImage"
        if managed_appimage.is_file():
            self._pcsx2_cache = EmulatorBinary(
                backend=BackendType.PCSX2,
                available=True,
                is_flatpak=False,
                command_prefix=(str(managed_appimage),),
                display_label="PCSX2 Standalone (AppImage)",
            )
            return self._pcsx2_cache

        # 3. System native binary
        for bin_name in ("pcsx2-qt", "pcsx2"):
            native = shutil.which(bin_name)
            if native and self._binary_runs_cleanly(native):
                self._pcsx2_cache = EmulatorBinary(
                    backend=BackendType.PCSX2,
                    available=True,
                    is_flatpak=False,
                    command_prefix=(native,),
                    display_label=f"PCSX2 Standalone ({native})",
                )
                return self._pcsx2_cache

        # 4. Flatpak
        if self._is_flatpak_installed(PCSX2_FLATPAK_ID):
            self._pcsx2_cache = EmulatorBinary(
                backend=BackendType.PCSX2,
                available=True,
                is_flatpak=True,
                command_prefix=("flatpak", "run", PCSX2_FLATPAK_ID),
                display_label=f"PCSX2 Flatpak ({PCSX2_FLATPAK_ID})",
            )
            return self._pcsx2_cache

        return EmulatorBinary(
            backend=BackendType.PCSX2,
            available=False,
            is_flatpak=False,
            command_prefix=(),
            display_label="PCSX2 Standalone (se descargará automáticamente)",
        )

    async def ensure_pcsx2_binary(
        self,
        on_progress: ProgressCallback | None = None,
        cancel_token: CancelToken | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> EmulatorBinary:
        """Ensure PCSX2 Standalone is available (and up to date if managed) across Linux/Windows/macOS."""
        extract_target = self.paths.emulators_dir / "pcsx2"
        existing = self.detect_pcsx2()
        is_upgrade = self._is_managed_outdated(extract_target, PCSX2_VERSION, existing)
        if existing.available and not is_upgrade:
            return existing

        self.paths.emulators_dir.mkdir(parents=True, exist_ok=True)

        if self.os_type == OSType.WINDOWS:
            archive_path = self.paths.emulators_dir / "pcsx2-win.7z"
            try:
                await download_file_async(
                    url=PCSX2_WINDOWS_7Z_URL,
                    dest_path=archive_path,
                    task_id="emulator:pcsx2",
                    label=f"Emulador PCSX2 Standalone v{PCSX2_VERSION} (Windows x64)",
                    on_progress=on_progress,
                    cancel_token=cancel_token,
                    client=client,
                )
                if extract_target.exists():
                    shutil.rmtree(extract_target, ignore_errors=True)
                extract_target.mkdir(parents=True, exist_ok=True)
                extract_7z_archive(archive_path, extract_target)
                archive_path.unlink(missing_ok=True)
                self._write_version_stamp(extract_target, PCSX2_VERSION)
            except DownloadCancelledError:
                archive_path.unlink(missing_ok=True)
                raise
            except Exception as exc:
                archive_path.unlink(missing_ok=True)
                if is_upgrade and existing.available:
                    logger.warning("No se pudo actualizar PCSX2 (%s); usando versión local actual.", exc)
                    return existing
                raise DownloadError(f"No se pudo descargar/instalar PCSX2 Windows: {exc}") from exc
            detected = self.detect_pcsx2(refresh=True)
            if not detected.available:
                raise DownloadError("PCSX2 Windows se descargó pero no se encontró pcsx2-qt.exe.")
            return detected

        if self.os_type == OSType.MACOS:
            archive_path = self.paths.emulators_dir / "pcsx2-macos.tar.xz"
            try:
                await download_file_async(
                    url=PCSX2_MACOS_TAR_URL,
                    dest_path=archive_path,
                    task_id="emulator:pcsx2",
                    label=f"Emulador PCSX2 Standalone v{PCSX2_VERSION} (macOS)",
                    on_progress=on_progress,
                    cancel_token=cancel_token,
                    client=client,
                )
                if extract_target.exists():
                    shutil.rmtree(extract_target, ignore_errors=True)
                extract_target.mkdir(parents=True, exist_ok=True)
                with tarfile.open(archive_path, mode="r:xz") as tf:
                    tf.extractall(path=extract_target, filter="data")
                archive_path.unlink(missing_ok=True)
                ensure_macos_app_executable(extract_target)
                clear_macos_quarantine(extract_target)
                self._write_version_stamp(extract_target, PCSX2_VERSION)
            except DownloadCancelledError:
                archive_path.unlink(missing_ok=True)
                raise
            except Exception as exc:
                archive_path.unlink(missing_ok=True)
                if is_upgrade and existing.available:
                    logger.warning("No se pudo actualizar PCSX2 macOS (%s); usando versión local actual.", exc)
                    return existing
                raise DownloadError(f"No se pudo descargar/instalar PCSX2 macOS: {exc}") from exc
            detected = self.detect_pcsx2(refresh=True)
            if not detected.available:
                raise DownloadError("PCSX2 macOS se descargó pero no se encontró PCSX2.app.")
            return detected

        appimage_path = self.paths.emulators_dir / "pcsx2.AppImage"
        try:
            logger.info("Descargando PCSX2 Standalone AppImage desde %s", PCSX2_APPIMAGE_URL)
            await download_file_async(
                url=PCSX2_APPIMAGE_URL,
                dest_path=appimage_path,
                task_id="emulator:pcsx2",
                label=f"Emulador PCSX2 Standalone v{PCSX2_VERSION} (x86_64)",
                on_progress=on_progress,
                cancel_token=cancel_token,
                client=client,
            )
            appimage_path.chmod(0o755)
            # Extract AppImage once so it runs cleanly without needing FUSE2/3 mounts
            extract_parent = self.paths.emulators_dir
            squashfs_root = extract_parent / "squashfs-root"
            if squashfs_root.exists():
                shutil.rmtree(squashfs_root, ignore_errors=True)
            res = subprocess.run(
                [str(appimage_path), "--appimage-extract"],
                cwd=str(extract_parent),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=60.0,
                check=False,
            )
            if res.returncode == 0 and (squashfs_root / "AppRun").is_file():
                if extract_target.exists():
                    shutil.rmtree(extract_target, ignore_errors=True)
                squashfs_root.rename(extract_target)
                appimage_path.unlink(missing_ok=True)
                self._write_version_stamp(extract_target, PCSX2_VERSION)
        except DownloadCancelledError:
            appimage_path.unlink(missing_ok=True)
            raise
        except Exception as exc:
            appimage_path.unlink(missing_ok=True)
            if is_upgrade and existing.available:
                logger.warning("No se pudo actualizar PCSX2 (%s); usando versión local actual.", exc)
                return existing
            raise DownloadError(f"No se pudo descargar/instalar PCSX2 Standalone: {exc}") from exc

        detected = self.detect_pcsx2(refresh=True)
        if not detected.available:
            raise DownloadError("PCSX2 se descargó pero no se encontró un ejecutable válido.")
        return detected

    def detect_xemu(self, refresh: bool = False) -> EmulatorBinary:
        """Detect xemu Standalone across Linux, Windows, and macOS."""
        if self._xemu_cache is not None and not refresh:
            return self._xemu_cache

        if self.os_type == OSType.WINDOWS:
            prog = Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
            win_cands = (
                self.paths.emulators_dir / "xemu" / "xemu.exe",
                prog / "xemu" / "xemu.exe",
            )
            found = self._find_first_existing(win_cands)
            if not found and (self.paths.emulators_dir / "xemu").is_dir():
                matches = list((self.paths.emulators_dir / "xemu").rglob("xemu.exe"))
                found = matches[0] if matches else None
            native_win = str(found) if found else shutil.which("xemu")
            if native_win:
                self._xemu_cache = EmulatorBinary(
                    backend=BackendType.XEMU,
                    available=True,
                    is_flatpak=False,
                    command_prefix=(native_win,),
                    display_label="xemu Standalone (Windows)",
                )
                return self._xemu_cache
            return EmulatorBinary(
                backend=BackendType.XEMU,
                available=False,
                is_flatpak=False,
                command_prefix=(),
                display_label="xemu Standalone (se descargará automáticamente)",
            )

        if self.os_type == OSType.MACOS:
            mac_cands = (
                self.paths.emulators_dir / "xemu" / "xemu.app" / "Contents" / "MacOS" / "xemu",
                Path("/Applications/xemu.app/Contents/MacOS/xemu"),
                Path.home() / "Applications" / "xemu.app" / "Contents" / "MacOS" / "xemu",
            )
            found = self._find_first_existing(mac_cands)
            if found:
                ensure_macos_app_executable(found.parent.parent.parent)
                self._xemu_cache = EmulatorBinary(
                    backend=BackendType.XEMU,
                    available=True,
                    is_flatpak=False,
                    command_prefix=(str(found),),
                    display_label="xemu Standalone (macOS)",
                )
                return self._xemu_cache
            return EmulatorBinary(
                backend=BackendType.XEMU,
                available=False,
                is_flatpak=False,
                command_prefix=(),
                display_label="xemu Standalone (se descargará automáticamente)",
            )

        # 1. Managed extracted AppImage (instant startup, zero FUSE dependency)
        extracted_apprun = self.paths.emulators_dir / "xemu" / "AppRun"
        if extracted_apprun.is_file():
            self._xemu_cache = EmulatorBinary(
                backend=BackendType.XEMU,
                available=True,
                is_flatpak=False,
                command_prefix=(str(extracted_apprun),),
                display_label=f"xemu Standalone ({extracted_apprun.parent.name})",
            )
            return self._xemu_cache

        # 2. Managed AppImage directly
        managed_appimage = self.paths.emulators_dir / "xemu.AppImage"
        if managed_appimage.is_file():
            self._xemu_cache = EmulatorBinary(
                backend=BackendType.XEMU,
                available=True,
                is_flatpak=False,
                command_prefix=(str(managed_appimage),),
                display_label="xemu Standalone (AppImage)",
            )
            return self._xemu_cache

        # 3. System native binary
        native = shutil.which("xemu")
        if native and self._binary_runs_cleanly(native):
            self._xemu_cache = EmulatorBinary(
                backend=BackendType.XEMU,
                available=True,
                is_flatpak=False,
                command_prefix=(native,),
                display_label=f"xemu Standalone ({native})",
            )
            return self._xemu_cache

        # 4. Flatpak
        if self._is_flatpak_installed(XEMU_FLATPAK_ID):
            self._xemu_cache = EmulatorBinary(
                backend=BackendType.XEMU,
                available=True,
                is_flatpak=True,
                command_prefix=("flatpak", "run", XEMU_FLATPAK_ID),
                display_label=f"xemu Flatpak ({XEMU_FLATPAK_ID})",
            )
            return self._xemu_cache

        return EmulatorBinary(
            backend=BackendType.XEMU,
            available=False,
            is_flatpak=False,
            command_prefix=(),
            display_label="xemu Standalone (se descargará automáticamente)",
        )

    async def ensure_xemu_binary(
        self,
        on_progress: ProgressCallback | None = None,
        cancel_token: CancelToken | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> EmulatorBinary:
        """Ensure xemu Standalone is available (and up to date if managed) across Linux/Windows/macOS."""
        extract_target = self.paths.emulators_dir / "xemu"
        existing = self.detect_xemu()
        is_upgrade = self._is_managed_outdated(extract_target, XEMU_VERSION, existing)
        if existing.available and not is_upgrade:
            return existing

        self.paths.emulators_dir.mkdir(parents=True, exist_ok=True)

        if self.os_type in (OSType.WINDOWS, OSType.MACOS):
            url = XEMU_WINDOWS_ZIP_URL if self.os_type == OSType.WINDOWS else XEMU_MACOS_ZIP_URL
            label = (
                f"Emulador xemu Standalone v{XEMU_VERSION} (Windows x64)"
                if self.os_type == OSType.WINDOWS
                else f"Emulador xemu Standalone v{XEMU_VERSION} (macOS)"
            )
            zip_path = self.paths.emulators_dir / "xemu.zip"
            try:
                logger.info(
                    "%s xemu Standalone v%s desde %s",
                    "Actualizando" if is_upgrade else "Descargando",
                    XEMU_VERSION,
                    url,
                )
                await download_file_async(
                    url=url,
                    dest_path=zip_path,
                    task_id="emulator:xemu",
                    label=label,
                    on_progress=on_progress,
                    cancel_token=cancel_token,
                    client=client,
                )
                if extract_target.exists():
                    shutil.rmtree(extract_target, ignore_errors=True)
                extract_target.mkdir(parents=True, exist_ok=True)
                if self.os_type == OSType.MACOS:
                    extract_macos_zip(zip_path, extract_target)
                    clear_macos_quarantine(extract_target)
                else:
                    with zipfile.ZipFile(zip_path, "r") as zf:
                        zf.extractall(extract_target)
                zip_path.unlink(missing_ok=True)
                self._write_version_stamp(extract_target, XEMU_VERSION)
            except DownloadCancelledError:
                zip_path.unlink(missing_ok=True)
                raise
            except Exception as exc:
                zip_path.unlink(missing_ok=True)
                if is_upgrade and existing.available:
                    logger.warning("No se pudo actualizar xemu (%s); usando versión local actual.", exc)
                    return existing
                raise DownloadError(f"No se pudo descargar/instalar xemu: {exc}") from exc
            detected = self.detect_xemu(refresh=True)
            if not detected.available:
                raise DownloadError("xemu se descargó pero no se encontró un ejecutable válido.")
            return detected

        appimage_path = self.paths.emulators_dir / "xemu.AppImage"
        try:
            logger.info(
                "%s xemu Standalone AppImage v%s desde %s",
                "Actualizando" if is_upgrade else "Descargando",
                XEMU_VERSION,
                XEMU_APPIMAGE_URL,
            )
            await download_file_async(
                url=XEMU_APPIMAGE_URL,
                dest_path=appimage_path,
                task_id="emulator:xemu",
                label=f"Emulador xemu Standalone v{XEMU_VERSION} (Xbox x86_64)",
                on_progress=on_progress,
                cancel_token=cancel_token,
                client=client,
            )
            appimage_path.chmod(0o755)
            # Extract AppImage once so it runs cleanly without needing FUSE2/3 mounts
            extract_parent = self.paths.emulators_dir
            squashfs_root = extract_parent / "squashfs-root"
            if squashfs_root.exists():
                shutil.rmtree(squashfs_root, ignore_errors=True)
            res = subprocess.run(
                [str(appimage_path), "--appimage-extract"],
                cwd=str(extract_parent),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=60.0,
                check=False,
            )
            if res.returncode == 0 and (squashfs_root / "AppRun").is_file():
                if extract_target.exists():
                    shutil.rmtree(extract_target, ignore_errors=True)
                squashfs_root.rename(extract_target)
                appimage_path.unlink(missing_ok=True)
                self._write_version_stamp(extract_target, XEMU_VERSION)
        except DownloadCancelledError:
            appimage_path.unlink(missing_ok=True)
            raise
        except Exception as exc:
            appimage_path.unlink(missing_ok=True)
            if is_upgrade and existing.available:
                logger.warning("No se pudo actualizar xemu (%s); usando versión local actual.", exc)
                return existing
            raise DownloadError(f"No se pudo descargar/instalar xemu Standalone: {exc}") from exc

        detected = self.detect_xemu(refresh=True)
        if not detected.available:
            raise DownloadError("xemu se descargó pero no se encontró un ejecutable válido.")
        return detected

    async def ensure_xemu_hdd(
        self,
        on_progress: ProgressCallback | None = None,
        cancel_token: CancelToken | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> Path:
        """Ensure pre-formatted blank Xbox HDD image (xbox_hdd.qcow2) exists for xemu."""
        hdd_path = self.paths.xemu_hdd_path
        if hdd_path.is_file() and hdd_path.stat().st_size > 100_000:
            return hdd_path

        hdd_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            logger.info("Descargando imagen de disco duro Xbox (xemu-dashboard) desde %s", XEMU_HDD_URL)
            await download_file_async(
                url=XEMU_HDD_URL,
                dest_path=hdd_path,
                task_id="emulator:xemu_hdd",
                label="Disco duro virtual Xbox (xbox_hdd.qcow2)",
                on_progress=on_progress,
                cancel_token=cancel_token,
                client=client,
            )
            if hdd_path.is_file() and hdd_path.stat().st_size > 100_000:
                return hdd_path
        except DownloadCancelledError:
            hdd_path.unlink(missing_ok=True)
            raise
        except Exception as exc:
            logger.warning("Fallo descargando xemu-dashboard HDD (%s); intentando respaldo xemu-hdd-image.", exc)
            hdd_path.unlink(missing_ok=True)

        zip_path = hdd_path.parent / "xbox_hdd.qcow2.zip"
        try:
            await download_file_async(
                url=XEMU_HDD_FALLBACK_ZIP_URL,
                dest_path=zip_path,
                task_id="emulator:xemu_hdd",
                label="Disco duro virtual Xbox (xbox_hdd.qcow2)",
                on_progress=on_progress,
                cancel_token=cancel_token,
                client=client,
            )
            extracted = await extract_archive_async(
                archive_path=zip_path,
                dest_dir=hdd_path.parent,
                preferred_extensions=(".qcow2",),
                remove_archive=True,
            )
            if extracted != hdd_path:
                extracted.replace(hdd_path)
            return hdd_path
        except DownloadCancelledError:
            zip_path.unlink(missing_ok=True)
            raise
        except Exception as exc:
            zip_path.unlink(missing_ok=True)
            raise DownloadError(f"No se pudo descargar la imagen HDD de Xbox (xbox_hdd.qcow2): {exc}") from exc

    @staticmethod
    def _is_flatpak_installed(app_id: str) -> bool:
        flatpak = shutil.which("flatpak")
        if not flatpak:
            return False
        try:
            res = subprocess.run(
                [flatpak, "info", app_id],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=4.0,
                check=False,
            )
            return res.returncode == 0
        except Exception:
            return False

    def resolve_installed_core(self, system: SystemConfig) -> Path | None:
        """Return installed Libretro core path (primary or fallback) if already present."""
        if system.backend != BackendType.RETROARCH:
            return None
        if "dolphin_libretro" in system.core:
            raise ValueError("Prohibido usar dolphin_libretro.so; GameCube/Wii usan Dolphin Standalone.")

        primary = self.core_path(system.core)
        if primary.is_file():
            if self.os_type == OSType.LINUX:
                clear_elf_execstack(primary)
            return primary
        if system.fallback_core:
            fallback = self.core_path(system.fallback_core)
            if fallback.is_file():
                if self.os_type == OSType.LINUX:
                    clear_elf_execstack(fallback)
                return fallback
        return None

    async def ensure_core(
        self,
        system: SystemConfig,
        on_progress: ProgressCallback | None = None,
        cancel_token: CancelToken | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> Path | None:
        """Ensure the required Libretro core or managed standalone emulator exists locally."""
        if system.backend == BackendType.DOLPHIN:
            await self.ensure_dolphin_binary(
                on_progress=on_progress,
                cancel_token=cancel_token,
                client=client,
            )
            return None
        if system.backend == BackendType.PCSX2:
            await self.ensure_pcsx2_binary(
                on_progress=on_progress,
                cancel_token=cancel_token,
                client=client,
            )
            return None
        if system.backend == BackendType.XEMU:
            await self.ensure_xemu_binary(
                on_progress=on_progress,
                cancel_token=cancel_token,
                client=client,
            )
            await self.ensure_xemu_hdd(
                on_progress=on_progress,
                cancel_token=cancel_token,
                client=client,
            )
            return None
        if "dolphin_libretro" in system.core:
            raise ValueError("Prohibido usar dolphin_libretro.so; usa Dolphin Standalone.")

        existing = self.resolve_installed_core(system)
        if existing:
            return existing

        candidates = [system.core]
        if system.fallback_core:
            candidates.append(system.fallback_core)

        ext = libretro_core_extension(self.os_type)
        last_error: Exception | None = None
        for core_name in candidates:
            url = self.core_download_url(core_name, os_type=self.os_type, arch=self.arch)
            zip_dest = self.paths.cores_dir / f"{core_name}{ext}.zip"
            try:
                logger.info("Descargando núcleo Libretro %s desde %s", core_name, url)
                await download_file_async(
                    url=url,
                    dest_path=zip_dest,
                    task_id=f"core:{core_name}",
                    label=f"Núcleo {core_name}",
                    on_progress=on_progress,
                    cancel_token=cancel_token,
                    client=client,
                )
                extracted = await extract_archive_async(
                    archive_path=zip_dest,
                    dest_dir=self.paths.cores_dir,
                    preferred_extensions=(ext,),
                    remove_archive=True,
                )
                target = self.core_path(core_name)
                if extracted != target and extracted.suffix == ext:
                    extracted.replace(target)
                if target.is_file():
                    if self.os_type == OSType.LINUX:
                        clear_elf_execstack(target)
                    elif self.os_type == OSType.MACOS:
                        clear_macos_quarantine(target)
                    return target
            except DownloadCancelledError:
                zip_dest.unlink(missing_ok=True)
                raise
            except Exception as exc:
                last_error = exc
                zip_dest.unlink(missing_ok=True)
                logger.warning("Fallo descargando núcleo %s: %s", core_name, exc)

        raise DownloadError(
            f"No se pudo descargar el núcleo de emulación ({system.core}) para {system.name}. "
            f"Detalle: {last_error}"
        )

    async def sync_managed_emulators(self, install_missing_dolphin: bool = True) -> list[str]:
        """Update already-installed managed emulators (xemu/PCSX2/Dolphin) and optionally install Dolphin."""
        actions: list[str] = []

        # 1. xemu: upgrade if managed folder exists and is outdated
        xemu_dir = self.paths.emulators_dir / "xemu"
        xemu_cur = self.detect_xemu(refresh=True)
        if xemu_cur.available and self._is_managed_outdated(xemu_dir, XEMU_VERSION, xemu_cur):
            print(f"  -> Actualizando xemu a v{XEMU_VERSION}...")
            await self.ensure_xemu_binary()
            actions.append(f"xemu actualizado a v{XEMU_VERSION}")
        elif xemu_cur.available:
            actions.append(f"xemu ya esta al dia (v{XEMU_VERSION})")

        # 2. PCSX2: upgrade if managed folder exists and is outdated
        pcsx2_dir = self.paths.emulators_dir / "pcsx2"
        pcsx2_cur = self.detect_pcsx2(refresh=True)
        if pcsx2_cur.available and self._is_managed_outdated(pcsx2_dir, PCSX2_VERSION, pcsx2_cur):
            print(f"  -> Actualizando PCSX2 a v{PCSX2_VERSION}...")
            await self.ensure_pcsx2_binary()
            actions.append(f"PCSX2 actualizado a v{PCSX2_VERSION}")
        elif pcsx2_cur.available:
            actions.append(f"PCSX2 ya esta al dia (v{PCSX2_VERSION})")

        # 3. Dolphin: upgrade if managed & outdated, or install on Windows if missing
        dolphin_dir = self.paths.emulators_dir / "dolphin"
        dolphin_cur = self.detect_dolphin(refresh=True)
        if dolphin_cur.available and self._is_managed_outdated(dolphin_dir, DOLPHIN_VERSION, dolphin_cur):
            print(f"  -> Actualizando Dolphin a v{DOLPHIN_VERSION}...")
            await self.ensure_dolphin_binary()
            actions.append(f"Dolphin actualizado a v{DOLPHIN_VERSION}")
        elif not dolphin_cur.available and install_missing_dolphin and self.os_type == OSType.WINDOWS:
            print(f"  -> Descargando Dolphin Standalone v{DOLPHIN_VERSION} (Windows x64)...")
            await self.ensure_dolphin_binary()
            actions.append(f"Dolphin v{DOLPHIN_VERSION} instalado")
        elif dolphin_cur.available:
            actions.append(f"Dolphin listo ({dolphin_cur.display_label})")

        return actions


if __name__ == "__main__":
    import argparse
    import asyncio

    parser = argparse.ArgumentParser(description="Gestiona emuladores standalone de RetroVault.")
    parser.add_argument(
        "--update-emulators",
        action="store_true",
        help="Actualiza emuladores gestionados desactualizados (xemu/PCSX2/Dolphin).",
    )
    cli_args = parser.parse_args()
    if cli_args.update_emulators:
        paths = AppPaths.default()
        paths.ensure_dirs()
        cm = CoreManager(paths)
        results = asyncio.run(cm.sync_managed_emulators())
        if results:
            for item in results:
                print(f"  OK: {item}")
        else:
            print("  Sin emuladores standalone previos por actualizar (se bajaran al abrir un juego).")
