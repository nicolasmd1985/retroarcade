#!/usr/bin/env bash
set -euo pipefail

# RetroVault — Script de instalación de dependencias para Ubuntu Linux x86_64
# Hardware objetivo: Toshiba Satellite E45-B4200 (Intel Core i5-4210U, Intel HD Graphics 4400 Haswell)
# Fuerza stack OpenGL Mesa (sin Vulkan) y soporte completo para Sony DualSense (USB-C y Bluetooth).

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

echo "============================================================"
echo "  RetroVault — Instalador para Ubuntu Linux x86_64 (OpenGL)"
echo "============================================================"

if [[ "$(uname -m)" != "x86_64" ]]; then
    echo "[AVISO] RetroVault está optimizado para x86_64 (arquitectura detectada: $(uname -m))."
fi

echo "[1/5] Actualizando índices APT e instalando emuladores y librerías OpenGL/SDL2/Qt6..."
sudo apt-get update
sudo apt-get install -y \
    python3 \
    python3-venv \
    python3-pip \
    retroarch \
    retroarch-assets \
    mesa-utils \
    libgl1 \
    libegl1 \
    libxkbcommon-x11-0 \
    libxcb-cursor0 \
    libxcb-icccm4 \
    libxcb-image0 \
    libxcb-keysyms1 \
    libxcb-randr0 \
    libxcb-render-util0 \
    libxcb-shape0 \
    libxcb-xinerama0 \
    libsdl2-2.0-0 \
    libhidapi-hidraw0 \
    bluez \
    p7zip-full \
    aria2 \
    flatpak

echo "[2/5] Instalando Dolphin Standalone (GameCube y Wii — nunca dolphin_libretro.so)..."
if sudo apt-get install -y dolphin-emu && dolphin-emu --version >/dev/null 2>&1; then
    echo "  -> Dolphin Standalone nativo instalado vía APT."
else
    echo "  -> Instalando Dolphin Standalone vía Flatpak (org.DolphinEmu.dolphin-emu con Qt6/Wayland nativo)..."
    flatpak remote-add --if-not-exists --user flathub https://dl.flathub.org/repo/flathub.flatpakrepo
    flatpak install --user -y flathub org.DolphinEmu.dolphin-emu
fi

echo "[3/5] Configurando permisos udev para PlayStation 5 DualSense (USB-C, Bluetooth, Giroscopio)..."
UDEV_RULE="/etc/udev/rules.d/70-retrovault-dualsense.rules"
sudo tee "${UDEV_RULE}" > /dev/null <<'EOF'
# Sony DualSense (PS5) USB-C & Bluetooth hidraw permissions for RetroVault, RetroArch, and Dolphin (gyro/rumble)
KERNEL=="hidraw*", SUBSYSTEM=="hidraw", ATTRS{idVendor}=="054c", ATTRS{idProduct}=="0ce6", MODE="0660", TAG+="uaccess"
KERNEL=="hidraw*", SUBSYSTEM=="hidraw", KERNELS=="*054C:0CE6*", MODE="0660", TAG+="uaccess"
# Sony DualSense Edge
KERNEL=="hidraw*", SUBSYSTEM=="hidraw", ATTRS{idVendor}=="054c", ATTRS{idProduct}=="0df2", MODE="0660", TAG+="uaccess"
KERNEL=="hidraw*", SUBSYSTEM=="hidraw", KERNELS=="*054C:0DF2*", MODE="0660", TAG+="uaccess"
EOF
sudo udevadm control --reload-rules
sudo udevadm trigger || true

echo "[4/5] Creando entorno virtual Python e instalando dependencias de RetroVault..."
cd "${PROJECT_ROOT}"
if [[ ! -d ".venv" ]]; then
    python3 -m venv .venv
fi
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -r requirements.txt

echo "[5/5] Verificando soporte OpenGL Mesa en Intel HD Graphics..."
if command -v glxinfo >/dev/null 2>&1; then
    glxinfo | grep -iE "OpenGL vendor|OpenGL renderer|OpenGL core profile version" || true
else
    echo "  -> glxinfo disponible tras iniciar sesión gráfica."
fi

echo ""
echo "============================================================"
echo "  Instalación completada."
echo "  Para ejecutar pruebas:  .venv/bin/pytest -v"
echo "  Para abrir RetroVault:  .venv/bin/python -m retrovault"
echo "============================================================"
