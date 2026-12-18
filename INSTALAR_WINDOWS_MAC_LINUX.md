# Cómo instalar RetroVault en Windows, macOS o Linux

RetroVault detecta automáticamente tu sistema operativo, CPU, RAM y GPU para aplicar la mejor configuración gráfica en cada equipo (**OpenGL 1x** seguro en GPUs antiguas, **Vulkan/D3D12 2x–3x** en PCs modernos con Windows/Linux y **Metal 2x–3x** en Mac Apple Silicon).

---

## Windows 10 / 11 (x64)

1. Descomprime esta carpeta (por ejemplo en `C:\RetroVault`).
2. Abre **PowerShell** dentro de `retro_arcade` y ejecuta:
   ```powershell
   powershell -ExecutionPolicy Bypass -File scripts\setup_windows.ps1
   ```
3. El instalador se encarga de todo automáticamente:
   - Verifica si tienes **Python 3.13**; si no está instalado (o si el PC tiene otra versión), lo instala vía `winget` y crea `.venv` con Python 3.13 sin romper otras versiones.
   - Instala **RetroArch**, **Dolphin** y **7-Zip** vía `winget` y todas las librerías de RetroVault.
   - Crea el acceso directo **RetroVault** en tu Escritorio (también puedes usar `scripts\launch_retrovault.bat`).

---

## macOS (Apple Silicon M1/M2/M3/M4 e Intel)

1. Asegúrate de tener **Homebrew** instalado ([brew.sh](https://brew.sh)).
2. Descomprime esta carpeta (por ejemplo en `~/RetroVault`).
3. Abre **Terminal** dentro de esa carpeta y ejecuta:
   ```bash
   chmod +x scripts/setup_macos.sh && ./scripts/setup_macos.sh
   ```
4. Listo: el instalador instala **RetroArch (Metal)**, **Dolphin**, limpia la cuarentena de Gatekeeper y crea **RetroVault.command** en tu Escritorio.

---

## Ubuntu / Linux (x86_64)

1. Descomprime esta carpeta y abre una terminal dentro de ella.
2. Ejecuta:
   ```bash
   chmod +x scripts/setup_ubuntu.sh scripts/install_desktop_shortcut.sh
   ./scripts/setup_ubuntu.sh
   ./scripts/install_desktop_shortcut.sh
   ```
3. Abre **RetroVault** desde el icono de tu escritorio o menú de aplicaciones.

---

## Dónde se guardan tus juegos y partidas

- **Windows:** `%LOCALAPPDATA%\RetroVault\`
- **macOS:** `~/Library/Application Support/RetroVault/`
- **Linux:** `~/.local/share/retrovault/`

*(Puedes ajustar el perfil gráfico manualmente en cualquier momento desde **Ajustes → Salud del Sistema → Perfil gráfico**).*
