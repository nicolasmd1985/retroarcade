#!/usr/bin/env python3
"""Package RetroVault source into a clean cross-platform ZIP (<1 MB) without .venv or caches."""

from __future__ import annotations

import shutil
import zipfile
from pathlib import Path

EXCLUDE_DIRS = {
    ".venv",
    "venv",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".git",
    "dist",
    "build",
}
EXCLUDE_SUFFIXES = {".pyc", ".pyo", ".pyd"}
EXCLUDE_FILES = {".DS_Store", "publish_gcp.py"}


def build_release_zip(project_root: Path, output_zip: Path) -> tuple[int, int]:
    output_zip.parent.mkdir(parents=True, exist_ok=True)
    file_count = 0
    with zipfile.ZipFile(output_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for path in sorted(project_root.rglob("*")):
            if not path.is_file():
                continue
            rel = path.relative_to(project_root)
            if any(part in EXCLUDE_DIRS for part in rel.parts):
                continue
            if path.suffix.lower() in EXCLUDE_SUFFIXES or path.name in EXCLUDE_FILES:
                continue
            zf.write(path, arcname=str(Path("retro_arcade") / rel))
            file_count += 1
    return file_count, output_zip.stat().st_size


if __name__ == "__main__":
    root = Path(__file__).resolve().parent.parent
    out = root / "dist" / "RetroVault_multiplataforma.zip"
    count, size = build_release_zip(root, out)
    guide_src = root / "INSTALAR_WINDOWS_MAC_LINUX.md"
    if guide_src.is_file():
        shutil.copy2(guide_src, root / "dist" / "INSTALAR_WINDOWS_MAC_LINUX.md")
    print(f"ZIP generado: {out} ({count} archivos, {size / 1024:.1f} KB)")
