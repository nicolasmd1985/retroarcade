#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
LAUNCHER="${PROJECT_ROOT}/scripts/launch_retrovault.sh"
ICON_PATH="${PROJECT_ROOT}/assets/retrovault.svg"

DESKTOP_DIR="$(xdg-user-dir DESKTOP 2>/dev/null || echo "${HOME}/Desktop")"
APPS_DIR="${HOME}/.local/share/applications"

chmod +x "${LAUNCHER}"
mkdir -p "${DESKTOP_DIR}" "${APPS_DIR}"

DESKTOP_CONTENT="[Desktop Entry]
Version=1.0
Type=Application
Name=RetroVault
GenericName=Consola Retro Arcade
Comment=Lanzador de juegos retro con 23 consolas (RetroArch, Dolphin y PCSX2)
Exec=${LAUNCHER}
Path=${PROJECT_ROOT}
Icon=${ICON_PATH}
Terminal=false
Categories=Game;Emulator;
Keywords=retro;arcade;emulator;retroarch;retrovault;games;
StartupNotify=true
StartupWMClass=RetroVault
"

DESKTOP_FILE="${DESKTOP_DIR}/RetroVault.desktop"
APP_FILE="${APPS_DIR}/retrovault.desktop"

printf '%s' "${DESKTOP_CONTENT}" > "${DESKTOP_FILE}"
printf '%s' "${DESKTOP_CONTENT}" > "${APP_FILE}"

chmod +x "${DESKTOP_FILE}" "${APP_FILE}"

# Marcar como lanzador confiable en GNOME/Ubuntu para que abra directo con doble clic
if command -v gio >/dev/null 2>&1; then
    gio set "${DESKTOP_FILE}" metadata::trusted true 2>/dev/null || true
fi

if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database "${APPS_DIR}" 2>/dev/null || true
fi

echo "Acceso directo creado en: ${DESKTOP_FILE}"
echo "Entrada del menú de apps creada en: ${APP_FILE}"
