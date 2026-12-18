#!/usr/bin/env bash
set -euo pipefail

# RetroVault — Instalador para macOS (Apple Silicon M1/M2/M3/M4 y Mac Intel)
# Instala RetroArch (Metal) y Dolphin vía Homebrew, crea .venv y limpia cuarentena Gatekeeper.
# PCSX2 (PS2 Metal) y xemu (Xbox) se descargan automáticamente al lanzar un juego.

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

echo "============================================================"
echo "  RetroVault — Instalador para macOS (Metal · Auto-Hardware)"
echo "============================================================"

if ! command -v brew >/dev/null 2>&1; then
    echo "[ERROR] Homebrew no está instalado. Instálalo primero desde https://brew.sh"
    exit 1
fi

echo "[1/4] Instalando RetroArch (Metal), Dolphin y utilidades vía Homebrew..."
brew install --cask retroarch-metal || true
brew install --cask dolphin || true
brew install python@3.12 aria2 || true

# Quitar cuarentena de Gatekeeper en las apps instaladas
for app in "/Applications/RetroArch.app" "/Applications/Dolphin.app"; do
    if [[ -d "${app}" ]]; then
        xattr -dr com.apple.quarantine "${app}" 2>/dev/null || true
    fi
done

echo "[2/4] Creando entorno virtual Python e instalando dependencias..."
cd "${PROJECT_ROOT}"
PYTHON_BIN="$(command -v python3.12 || command -v python3)"
if [[ ! -d ".venv" ]]; then
    "${PYTHON_BIN}" -m venv .venv
fi
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -r requirements.txt

echo "[3/4] Detectando hardware de tu Mac y actualizando emuladores standalone..."
.venv/bin/python -m retrovault.core.hardware_profiler
.venv/bin/python -m retrovault.core.core_manager --update-emulators || true

echo "[4/4] Creando lanzador RetroVault.command en tu Escritorio..."
DESKTOP_CMD="${HOME}/Desktop/RetroVault.command"
cat > "${DESKTOP_CMD}" <<EOF
#!/usr/bin/env bash
cd "${PROJECT_ROOT}"
exec "${PROJECT_ROOT}/.venv/bin/python" -m retrovault "\$@"
EOF
chmod +x "${DESKTOP_CMD}" "${PROJECT_ROOT}/scripts/launch_retrovault.sh"

echo ""
echo "============================================================"
echo "  Instalación completada."
echo "  Abre RetroVault haciendo doble clic en: ${DESKTOP_CMD}"
echo "============================================================"
