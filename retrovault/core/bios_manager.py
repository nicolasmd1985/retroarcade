"""BIOS MD5 verification and automatic download manager."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import shutil
from pathlib import Path
from typing import TYPE_CHECKING

import httpx

from retrovault.core.downloader import (
    CancelToken,
    DownloadCancelledError,
    DownloadError,
    ProgressCallback,
    download_file_async,
    extract_archive_async,
)
from retrovault.data.models import BiosCheckResult, BiosHealthState, BiosSpec, SystemConfig
from retrovault.data.source_manager import SourceManager
from retrovault.paths import AppPaths

if TYPE_CHECKING:
    from retrovault.core.resolver_manager import ResolverManager

logger = logging.getLogger("retrovault.bios")


def compute_md5(file_path: Path) -> str:
    """Compute lowercase hexadecimal MD5 digest for a file in streaming chunks."""
    digest = hashlib.md5()
    with open(file_path, "rb") as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest().lower()


class BiosManager:
    """Verifies MD5 checksums of console BIOS files and downloads missing ones automatically."""

    def __init__(
        self,
        paths: AppPaths,
        source_manager: SourceManager,
        resolver: "ResolverManager | None" = None,
    ) -> None:
        self.paths = paths
        self.source_manager = source_manager
        self.resolver = resolver

    def bios_target_path(self, spec: BiosSpec) -> Path:
        return self.paths.system_dir / spec.relative_path()

    def check_bios(self, spec: BiosSpec) -> BiosCheckResult:
        """Check whether a BIOS file exists and matches its expected MD5 hash."""
        target = self.bios_target_path(spec)
        # Also allow fallback check in root system_dir if subdir is set (e.g. dc_boot.bin)
        actual_path = target
        if not actual_path.is_file() and spec.subdir:
            root_alt = self.paths.system_dir / spec.filename
            if root_alt.is_file():
                actual_path = root_alt

        if not actual_path.is_file():
            state = BiosHealthState.MISSING if spec.required else BiosHealthState.OPTIONAL_MISSING
            return BiosCheckResult(spec=spec, path=target, state=state, actual_md5=None)

        actual_md5 = compute_md5(actual_path)
        actual_size = actual_path.stat().st_size
        if spec.is_valid_file(actual_md5, actual_size):
            # Ensure subdir copy exists for cores like Flycast (system/dc/dc_boot.bin)
            if actual_path != target:
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(actual_path, target)
            self._sync_fbneo_bios_mirrors(spec, target)
            return BiosCheckResult(
                spec=spec, path=target, state=BiosHealthState.OK, actual_md5=actual_md5
            )

        return BiosCheckResult(
            spec=spec,
            path=actual_path,
            state=BiosHealthState.INVALID_MD5,
            actual_md5=actual_md5,
        )

    def check_system_bios(self, system: SystemConfig) -> list[BiosCheckResult]:
        return [self.check_bios(spec) for spec in system.bios]

    def missing_required_bios(self, system: SystemConfig) -> list[BiosCheckResult]:
        """Return required BIOS entries that are missing or have an invalid MD5."""
        results = self.check_system_bios(system)
        return [
            r
            for r in results
            if r.spec.required and r.state in (BiosHealthState.MISSING, BiosHealthState.INVALID_MD5)
        ]

    async def download_and_verify_bios(
        self,
        spec: BiosSpec,
        on_progress: ProgressCallback | None = None,
        cancel_token: CancelToken | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> BiosCheckResult:
        """Download a missing/invalid BIOS from configured bios_sources and verify its MD5."""
        owns_client = client is None
        http_client = client or httpx.AsyncClient(
            timeout=httpx.Timeout(30.0, connect=10.0),
            follow_redirects=True,
        )
        try:
            candidate_urls: list[str] = []
            direct_url = await self.source_manager.find_bios_download_url(
                spec.filename, http_client
            )
            if direct_url:
                candidate_urls.append(direct_url)

            if not candidate_urls and self.resolver is not None:
                candidate_urls = await self.resolver.resolve_bios_urls_async(
                    spec.filename, spec.md5, client=http_client
                )

            if not candidate_urls:
                raise DownloadError(
                    f"No se encontró '{spec.filename}' en ninguna fuente BIOS ni en Internet Archive. "
                    "Añade una fuente en Ajustes > Fuentes (bios_sources) o coloca el archivo "
                    f"manualmente en {self.bios_target_path(spec)}."
                )

            target = self.bios_target_path(spec)
            target.parent.mkdir(parents=True, exist_ok=True)
            last_error: Exception | None = None

            for url in candidate_urls:
                staging_file = target.parent / f".download_{spec.filename}"
                if url.lower().endswith(".zip") and not spec.keep_compressed:
                    staging_file = target.parent / f".download_{spec.filename}.zip"
                elif url.lower().endswith(".7z") and not spec.keep_compressed:
                    staging_file = target.parent / f".download_{spec.filename}.7z"

                req_headers = (
                    self.resolver.build_request_headers(url) if self.resolver is not None else None
                )
                req_cookies = (
                    self.resolver.build_cookie_jar(url) if self.resolver is not None else None
                )
                try:
                    await download_file_async(
                        url=url,
                        dest_path=staging_file,
                        task_id=f"bios:{spec.filename}",
                        label=f"BIOS {spec.filename}",
                        on_progress=on_progress,
                        cancel_token=cancel_token,
                        client=http_client,
                        headers=req_headers,
                        cookies=req_cookies,
                    )

                    candidate = staging_file
                    if staging_file.suffix.lower() in (".zip", ".7z") and not spec.keep_compressed:
                        candidate = await extract_archive_async(
                            archive_path=staging_file,
                            dest_dir=target.parent,
                            preferred_extensions=(Path(spec.filename).suffix.lower(), ".bin", ".rom"),
                            remove_archive=True,
                        )

                    actual_md5 = await asyncio.to_thread(compute_md5, candidate)
                    actual_size = candidate.stat().st_size
                    if not spec.is_valid_file(actual_md5, actual_size):
                        candidate.unlink(missing_ok=True)
                        last_error = DownloadError(
                            f"El archivo BIOS '{spec.filename}' descargado tiene un MD5 inválido "
                            f"(recibido: {actual_md5}, esperado: {spec.md5}). Archivo descartado por seguridad."
                        )
                        continue

                    if candidate != target:
                        candidate.replace(target)
                    self._sync_fbneo_bios_mirrors(spec, target)
                    return BiosCheckResult(
                        spec=spec,
                        path=target,
                        state=BiosHealthState.OK,
                        actual_md5=actual_md5,
                    )
                except DownloadCancelledError:
                    staging_file.unlink(missing_ok=True)
                    raise
                except Exception as exc:
                    last_error = exc
                finally:
                    staging_file.unlink(missing_ok=True)

            if isinstance(last_error, DownloadError):
                raise last_error
            raise DownloadError(
                f"No se pudo verificar y descargar la BIOS '{spec.filename}': {last_error}"
            )
        finally:
            if owns_client:
                await http_client.aclose()

    async def ensure_system_bios(
        self,
        system: SystemConfig,
        on_progress: ProgressCallback | None = None,
        cancel_token: CancelToken | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> list[BiosCheckResult]:
        """Ensure all required BIOS files for a system exist and pass MD5 validation."""
        problems = self.missing_required_bios(system)
        if not problems:
            return self.check_system_bios(system)

        for item in problems:
            await self.download_and_verify_bios(
                spec=item.spec,
                on_progress=on_progress,
                cancel_token=cancel_token,
                client=client,
            )
        return self.check_system_bios(system)

    def _sync_fbneo_bios_mirrors(self, spec: BiosSpec, target: Path) -> None:
        """Mirror neogeo.zip into system/fbneo/ and roms/arcade/ so FBNeo always locates it."""
        if spec.filename.lower() != "neogeo.zip" or not target.is_file():
            return
        for extra_dir in (self.paths.system_dir / "fbneo", self.paths.roms_dir / "arcade"):
            try:
                extra_dir.mkdir(parents=True, exist_ok=True)
                mirror = extra_dir / "neogeo.zip"
                if not mirror.is_file() or mirror.stat().st_size != target.stat().st_size:
                    shutil.copy2(target, mirror)
            except OSError:
                pass
