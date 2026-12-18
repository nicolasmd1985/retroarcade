# RetroVault — Contexto del Proyecto y Estado Actual

> Documento de continuidad técnica para futuras sesiones en `/home/nicolas/Development/retro_arcade`.
> Última actualización: 2026-12-03 · Estado: **Operativo en 25 sistemas (incl. PS2 con PCSX2, Xbox Original con xemu y PC Clásico MS-DOS con DOSBox Pure + sublista por género), soporte multiplataforma Linux/Windows/macOS verificado en vivo en Ubuntu y Windows 11, con detector automático de hardware y 48/48 tests en verde.**

---

## 1. Propósito, Multiplataforma y Reglas de Hardware

- **Aplicación:** **RetroVault**, gestor y lanzador todo-en-uno con interfaz "modo consola" multiplataforma (**Linux x86_64**, **Windows x64** y **macOS Apple Silicon/Intel** — Python 3.11+ / 3.14, PySide6 Qt6, `qasync`, `pygame-ce`, SQLite FTS5, `httpx`, `beautifulsoup4`, `py7zr`).
- **Equipo de desarrollo local:** Toshiba Satellite E45-B4200 — Intel Core i5-4210U (2C/4T), **Intel HD Graphics 4400 (Haswell)**, 16 GB RAM, SSD, Ubuntu Linux.
- **Detección automática de hardware (`retrovault/core/hardware_profiler.py`):**
  - Detecta SO (`linux`/`windows`/`macos`), arquitectura (`x86_64`/`arm64`), CPU, RAM, GPU y soporte Vulkan/Metal.
  - Perfiles seleccionables en *Ajustes → Salud del Sistema → Perfil gráfico* (`Automático`, `Bajo`, `Medio`, `Alto`):
    - **Bajo (Seguro · OpenGL 1x):** aplicado automáticamente a GPUs integradas antiguas (Haswell HD 4400, Broadwell, UHD 6xx, software renderers). **Guardia estricta:** en GPUs Intel Haswell/legacy **NUNCA se activa Vulkan** ni siquiera con override manual.
    - **Medio (HD · 2x):** GPUs integradas modernas (Intel Iris Xe, AMD Radeon 680M/780M/Vega, Apple M1/M2) o dedicadas básicas (GTX 1050/1650) → `Vulkan` / `D3D11-12` / `Metal` a 2x y anisotrópico 4x.
    - **Alto (Ultra · 3x):** GPUs dedicadas potentes (RTX 2060+, RX 6600+, Apple M3/M4/Pro/Max) → `Vulkan` / `Metal` a 3x y anisotrópico 8x.
- **Backends configurados:**
  - **RetroArch (21 consolas + PC Clásico MS-DOS):** `glcore`/`gl` en HD 4400 (o `vulkan`/`d3d11`/`metal` según hardware), menú **Ozone** con `assets_directory` y `libretro_info_path` detectados automáticamente (iconos + fuentes Roboto) y autoconfig DualSense con etiquetas legibles (`Cross`, `Circle`, `Square`, `Triangle`, `PS`, etc.).
  - **Dolphin Standalone (GameCube y Wii; prohibido `dolphin_libretro.so`):** backend `OGL` / `Vulkan` / `D3D` / `Metal` y `InternalResolution` 1x–3x según perfil, compilación asíncrona de shaders (`ShaderCompilationMode = 3`), DualSense + giroscopio Wii.
  - **PCSX2 Standalone (PlayStation 2):** auto-descarga v2.8.2 (`AppImage` extraído en Linux, `.7z` en Windows, `.tar.xz` en macOS), `PCSX2.ini` aislado (`Renderer = 12` OpenGL / `13` D3D12 / `14` Vulkan / `17` Metal), MTVU, BIOS `system/pcsx2/scph39001.bin` y mapeo DualSense `SDL-0`.
  - **xemu Standalone (Microsoft Xbox Original):** auto-descarga v0.8.139 (`AppImage` extraído en Linux, `.zip` en Windows/macOS) + disco duro virtual oficial `xbox_hdd.qcow2` (`xemu-dashboard`), `xemu.toml` aislado (`renderer = "OPENGL"` / `"VULKAN"`, `surface_scale = 1..3`, `auto_bind = true` DualSense), BIOS `system/xbox/mcpx_1.0.bin` + `Complex_4627v1.03.bin`.
  - **PC Clásico MS-DOS (`dosbox_pure_libretro` en RetroArch):** catálogo `dat/DOS.dat` con 9 géneros en español (`RPG`, `Aventura`, `Disparos`, `Estrategia`, `Acción`, `Carreras`, `Simulación`, `Deportes`, `Puzzle y Otros`), `.zip` sin descomprimir (`keep_compressed: true`), override `retroarch_dos_override.cfg` para **mouse + teclado nativo** (`input_auto_game_focus = "1"`, `input_exit_emulator = "nul"` para que `Esc` abra el menú interno de DOOM/Blood, `F11`/`Scroll Lock` para soltar mouse).
- **Estado del sistema local del usuario (Ubuntu):**
  - RetroArch: `/usr/bin/retroarch` (1.22.2) + `retroarch-assets` en `/usr/share/libretro/assets`
  - Dolphin Standalone: `/usr/games/dolphin-emu-nogui` (fallback automático frente al segfault Qt 6.10.2 de `/usr/games/dolphin-emu`)
  - PCSX2 Standalone: `~/.local/share/retrovault/emulators/pcsx2/AppRun` (v2.8.2)
  - xemu Standalone: `~/.local/share/retrovault/emulators/xemu/AppRun` (v0.8.139) + `xemu/xbox_hdd.qcow2` + BIOS Xbox verificadas por MD5
  - DOSBox Pure: `~/.local/share/retrovault/cores/dosbox_pure_libretro.so` + **14,537 juegos 1G1R** indexados por género
  - Acceso directo instalado: `~/Desktop/RetroVault.desktop` y `~/.local/share/applications/retrovault.desktop`
  - Mando verificado en SDL2: **PlayStation 5 DualSense** (`VID 1356 / PID 3302`, `054c:0ce6`)
  - Entorno virtual Python: `/home/nicolas/Development/retro_arcade/.venv`

---

## 2. Arquitectura de Carpetas y Módulos

```text
/home/nicolas/Development/retro_arcade/
├── .gitignore                           # Excluye .venv/, __pycache__/, .pytest_cache/, dist/, *.zip
├── pyproject.toml                       # Dependencias y configuración pytest (pythonpath=["."], asyncio_mode="auto")
├── requirements.txt
├── README.md
├── GUIA_UBUNTU_Y_FIRESTICK.md           # Guía Ubuntu + Fire TV Stick (Sunshine + Moonlight)
├── INSTALAR_WINDOWS_MAC_LINUX.md        # Guía rápida de instalación multiplataforma (incluida en el ZIP)
├── PROJECT_CONTEXT.md                   # Este documento de contexto
├── assets/
│   └── retrovault.svg                   # Icono vectorial de escritorio/menú
├── config/
│   ├── systems.json                     # 25 sistemas (incl. PS2, Xbox y PC MS-DOS) con dat_urls, archive_queries y BIOS+MD5
│   ├── sources.json                     # Catálogo Homebrew gratuito precargado + fuente archive_org opcional
│   └── sources.example.json             # Plantilla documentada: http_index, archive_org, dat_file, torrent_index, bios_sources
├── retrovault/
│   ├── __main__.py                      # Entrada `python -m retrovault` (Qt6 + qasync)
│   ├── paths.py                         # Rutas nativas (XDG Linux / %LOCALAPPDATA% Windows / App Support macOS) y atomic_write_text()
│   ├── logging_setup.py                 # Logs JSON rotativos en logs/retrovault.jsonl
│   ├── data/
│   │   ├── models.py                    # BackendType (RETROARCH, DOLPHIN, PCSX2, XEMU), SystemConfig, BiosSpec, GameEntry (+genre)
│   │   ├── database.py                  # SQLite + FTS5, migraciones no destructivas (+genre), get_genre_counts(), caché Archive.org
│   │   ├── source_manager.py            # Adaptadores http_index/archive_org, parser DAT XML y ClrMamePro (+géneros PC MS-DOS)
│   │   ├── catalog_manager.py           # Motor 1G1R (padre-primero solo en Arcade/FBNeo), carátulas libretro-thumbnails
│   │   └── libretro_catalog.py          # Sincronizador oficial de 25 sistemas con caché ETag/If-Modified-Since (HTTP 304)
│   ├── core/
│   │   ├── hardware_profiler.py         # Detección OS/CPU/RAM/GPU/Vulkan/Metal (`python -m retrovault.core.hardware_profiler`) y perfiles Bajo/Medio/Alto
│   │   ├── downloader.py                # Descarga streaming httpx (.part atómico, cancelación, cookies jar, ZIP/7z anti-ZipSlip, py7zr opcional + fallback 7-Zip)
│   │   ├── bencode.py                   # Parser bencode + descarga selectiva aria2c --select-file=<index> --seed-time=0
│   │   ├── core_manager.py              # Cores .so/.dll/.dylib (Linux/Win/macOS ARM64+x64), parche ELF PT_GNU_STACK, xattr macOS, PCSX2 & xemu auto-install
│   │   ├── bios_manager.py              # Verificación MD5/valid_sizes, auto-descarga en cascada y réplica de neogeo.zip
│   │   ├── resolver_manager.py          # Cascada 4 niveles: Caché -> sources.json -> Archive.org (XISO Xbox + MS-DOS 8.3) -> torrent_index
│   │   └── launcher.py                  # Perfiles adaptativos RetroArch/Dolphin/PCSX2/xemu, assets Ozone, overrides PSP y PC DOS mouse+teclado
│   ├── input/
│   │   └── gamepad_manager.py           # pygame-ce SDL2 GameController (QTimer en hilo principal), batería sysfs Linux, Input Handoff
│   └── ui/
│       ├── theme.py                     # QSS modo consola oscuro (selectores [class="..."] válidos en Qt6)
│       ├── boxart_generator.py          # Tarjetas vectoriales fallback
│       ├── main_window.py               # Auto-Sync (incl. consolas nuevas), filtro por género PC, perfil gráfico, botón Detener emulador
│       └── widgets/                     # sidebar.py (+sublista desplegable géneros PC), top_bar.py, game_grid.py, detail_panel.py, footer_bar.py, settings_dialog.py (+selector Perfil gráfico)
├── scripts/
│   ├── setup_ubuntu.sh                  # Instalador Ubuntu x86_64 (retroarch, retroarch-assets, dolphin-emu, udev DualSense, .venv)
│   ├── setup_windows.ps1                # Instalador Windows x64 ASCII+CRLF (auto-instala Python 3.13, RetroArch y 7-Zip vía winget, .venv 3.13, RetroVault.lnk)
│   ├── setup_macos.sh                   # Instalador macOS (Homebrew RetroArch Metal/Dolphin, xattr Gatekeeper, RetroVault.command)
│   ├── launch_retrovault.sh             # Lanzador bash Linux/macOS
│   ├── launch_retrovault.bat            # Lanzador Windows (pythonw sin consola)
│   ├── install_desktop_shortcut.sh      # Crea RetroVault.desktop + entrada en menú de apps de Ubuntu
│   └── package_release.py               # Empaqueta dist/RetroVault_multiplataforma.zip (~174 KB) + copia dist/INSTALAR_WINDOWS_MAC_LINUX.md
├── dist/                                # Salida generada (ignorada en git): RetroVault_multiplataforma.zip + INSTALAR_WINDOWS_MAC_LINUX.md
└── tests/                               # 48 pruebas pytest automatizadas (todas pasan en ~14s)
```

---

## 3. Rutas en Tiempo de Ejecución

- **Linux:** `~/.local/share/retrovault/`
- **Windows:** `%LOCALAPPDATA%\RetroVault\`
- **macOS:** `~/Library/Application Support/RetroVault/`

Contenido dentro del directorio de datos:
- `retrovault.db`: SQLite + FTS5 + columna `genre` + caché `archive_collections` / `archive_files`.
- `config/settings.json`: `archive_logged_in_user`, `archive_logged_in_sig`, `only_1g1r`, `use_gl_fallback`, `graphics_profile`.
- `config/sources.json`: Fuentes personalizadas editadas desde *Ajustes > Fuentes*.
- `dats/<system_id>/`: `.dat` de `libretro-database` (`metadat/` y `dat/DOS.dat`) + `.meta.json` (`ETag`/`Last-Modified`).
- `cores/`: Núcleos Libretro (`.so` / `.dll` / `.dylib`).
- `emulators/{dolphin,pcsx2,xemu}/`: Binarios gestionados con marca `.retrovault_version` (Dolphin `2609b`, PCSX2 `2.8.2`, xemu `0.8.140`); se actualizan automáticamente (y con fallback offline seguro).
- `system/` (y `system/dc/`, `system/fbneo/`, `system/pcsx2/`, `system/xbox/`): BIOS verificadas por MD5.
- `roms/<system_id>/`, `thumbnails/<system_id>/`, `saves/`, `states/`, `autoconfig/sdl2/`.
- `retroarch_retrovault.cfg`, `retroarch_psp_override.cfg`, `retroarch_dos_override.cfg`, `dolphin/Config/*.ini`, `pcsx2_xdg/PCSX2/inis/PCSX2.ini` y `xemu/{xemu.toml,xbox_hdd.qcow2,eeprom.bin}`.
- `logs/retrovault.jsonl`: Logs estructurados en JSON.

---

## 4. Decisiones Clave y Problemas Reales Ya Resueltos (No Regresar)

1. **`pygame-ce` / SDL2 y Qt6 (`gamepad_manager.py`):**
   - `pygame.display` se inicia bajo `SDL_VIDEODRIVER=dummy` de forma transitoria (restaurando `os.environ` en `finally:`) y `launcher.py` limpia `SDL_VIDEODRIVER` en procesos hijos. Polling en hilo principal mediante `QTimer` (seguro en Linux, Windows y macOS).
2. **Qt6 QSS (`theme.py`):**
   - Usar siempre `Widget[class="Nombre"]` (nunca `.Nombre`) y `::item:selected` / `::item:selected:!active`.
3. **Parser ClrMamePro `.dat` (`source_manager.py`):**
   - Extractor balanceado consciente de comillas (`_extract_balanced_blocks`). En `pc_dos` (`dat/DOS.dat`), extrae `genre`, `developer` y `releaseyear`, omite entradas `Adult`, clasifica en 9 géneros en español (`normalize_pc_genre`) y normaliza extensión a `.zip` para DOSBox Pure.
4. **Internet Archive (`downloader.py`, `resolver_manager.py`):**
   - Cookies con `domain=".archive.org"` (solo en dominios `archive.org`), priorización de ítems públicos (`is_private = 0`) y retry automático en 401/403.
   - **Xbox (`xbox`):** prioriza `.xiso` / `.xiso.iso` (con soporte de doble extensión `.xiso.iso` en `normalize_game_title` / `extract_canonical_title`), filtra ítems de otras consolas (`is_valid_archive_item_for_system`, bloqueando PS2 `SLUS/SLES`, GameCube, PC, Xbox 360), verifica la firma `MICROSOFT*XBOX*MEDIA` vía HTTP `Range` de 20 bytes (`_probe_remote_xbox_iso`) y auto-recorta ISOs Redump de 387 MiB a XISO (`validate_or_prepare_xbox_xiso`). Auto-descubre BIOS en `xbox-bios` (`mcpx_1.0.bin` + `Complex_4627v1.03.bin`).
   - **PC MS-DOS (`pc_dos`):** busca en `collection:softwarelibrary_msdos_games`, normaliza títulos con artículo invertido (`"Secret of Monkey Island, The"` → `"The Secret of Monkey Island"`) y asocia nombres cortos 8.3 (`MONKEY.zip`) con el título del ítem de Archive.org.
5. **Arcade / FBNeo (`catalog_manager.py`, `resolver_manager.py`, `bios_manager.py`):**
   - Coincidencia exacta por nombre corto y selección padre-primero **exclusivamente** para `system.id == "arcade"` (no usar `system.keep_compressed` genérico, porque `pc_dos` también tiene `keep_compressed = true` para DOSBox Pure).
   - Réplica automática de `neogeo.zip` en `system/`, `system/fbneo/` y `roms/arcade/`.
6. **RetroArch Ozone, Linux Ubuntu 26.04 y PC DOS Mouse+Teclado (`launcher.py`, `core_manager.py`):**
   - `assets_directory` (`/usr/share/libretro/assets`) y `libretro_info_path` (`/usr/share/libretro/info`) siempre inyectados en `retroarch_retrovault.cfg` para renderizar iconos de botones y fuente Roboto en Ozone (sin cuadros negros).
   - `clear_elf_execstack()` limpia `PF_X` de `PT_GNU_STACK` en núcleos Linux `.so` para glibc 2.41+ (omitido en Windows/macOS).
   - `CoreManager.detect_dolphin()` prioriza **Dolphin Flatpak (`org.DolphinEmu.dolphin-emu`)** con `--socket=wayland --env=QT_QPA_PLATFORM=wayland` sobre `dolphin-emu-nogui` cuando el paquete APT `dolphin-emu` falla `--version` (evita el supersampling 4K de XWayland bajo escalado fraccional de GNOME). En Windows y macOS descarga automáticamente Dolphin `2609b`.
   - **Dolphin (`launcher.py`):** `RenderToMain = False`, `BorderlessFullscreen = True`, `BackendMultithreading = True`, `DisableCopyFilter = True`, `FastTextureSampling = True`, `EarlyXFBOutput = True`, `[Analytics] Enabled = False / PermissionAsked = True`, `[Input] BackgroundInput = True`, `[General] HotkeysRequireFocus = False`. En perfil Bajo aplica underclock de CPU emulada al 60% (`OverclockEnable = True`, `Overclock = 0.60`). En DualSense: botón PS pausa/sale de fullscreen para menú de Dolphin, `Create+Options` cierra Dolphin a RetroVault, y `Cuadrado/R2` = botón `B` (correr en Mario Wii).
   - **xemu (`launcher.py`, `hardware_profiler.py`):** usa `OPENGL` en perfiles `LOW` y `MEDIUM` (evita rayas blancas y congelamientos de Vulkan en portátiles híbridos Optimus como NVIDIA MX110; `VULKAN` solo en `HIGH`), `vsync = true` siempre (evita bucle `glFinish()` sin freno), `mesa_glthread=true` en Linux, `ensure_windows_high_perf_gpu()` (`GpuPreference=2` en HKCU) + `ABOVE_NORMAL_PRIORITY_CLASS` en Windows.
   - **PSP en Linux:** `retroarch_psp_override.cfg` (`gl` + `x` + unthreaded) solo en `OSType.LINUX`.
   - **PC DOS (`pc_dos`):** `retroarch_dos_override.cfg` activa `input_auto_game_focus = "1"`, `input_exit_emulator = "nul"` (`Esc` libre para menús de DOOM/Blood), `F11`/`Scroll Lock` para mouse grab, y `video_context_driver = "x"` + `input_driver = "x"` en Linux.
7. **Guardia de hardware (`hardware_profiler.py`):**
   - GPUs Intel integradas antiguas (Haswell HD 4400, etc.) y renderizadores por software quedan bloqueados a OpenGL (sin Vulkan) incluso si el usuario cambia el perfil en Ajustes.
   - `_MEDIUM_GPU_RE` incluye `NVIDIA GeForce MX110/130/150/230/250/330/350/450/550`, `Iris Xe/Plus`, `GTX 950–1650`, `RTX 2050`, `Radeon Vega/680M/780M` y `Apple M1/M2`. En Windows/macOS perfil Bajo, Dolphin usa `D3D`/`Metal` (nunca OpenGL lento).
8. **Compatibilidad Windows 10/11 y PowerShell 5.1 (`setup_windows.ps1`, `downloader.py`, `core_manager.py`):**
   - Mantener `setup_windows.ps1` en **ASCII puro + CRLF** (PowerShell 5.1 sin BOM interpreta bytes UTF-8 como `—` en Windows-1252 como comilla de cierre `”` y rompe el parser).
   - Validar siempre `$LASTEXITCODE` tras `venv` y `pip` (PowerShell no detiene en códigos != 0 de `.exe` externos) y usar `python -m retrovault.core.hardware_profiler` en vez de `python -c "..."` (PowerShell 5.1 recorta comillas dobles internas).
   - `setup_windows.ps1` verifica/instala **Python 3.13** automáticamente vía `winget` (evita fallos de compilación C de `inflate64`/`pyppmd`/`pybcj` en Python 3.15 sin MSVC) y recrea `.venv` si venía de otra versión.
   - `py7zr` es opcional en `downloader.py` / `core_manager.py` con fallback automático a `7-Zip` del sistema (`extract_7z_archive`).
   - `setup_windows.ps1` y `setup_macos.sh` ejecutan `python -m retrovault.core.core_manager --update-emulators` para actualizar automáticamente emuladores gestionados desactualizados (`xemu`/`PCSX2`/`Dolphin`) e instalar Dolphin `2609b` en Windows.
9. **Publicación en GCP (`scripts/publish_gcp.py`):**
   - Script opcional para reempaquetar y subir `dist/RetroVault_multiplataforma.zip` a Google Cloud Storage (API HMAC S3) usando `--env-file` o variables de entorno (sin credenciales en el repo y excluido del ZIP).

---

## 5. Comandos Rápidos

```bash
cd /home/nicolas/Development/retro_arcade

# Iniciar RetroVault (Linux/macOS)
.venv/bin/python -m retrovault

# Ejecutar todos los tests automatizados
QT_QPA_PLATFORM=offscreen .venv/bin/pytest -v

# Actualizar emuladores gestionados (Dolphin/xemu/PCSX2)
.venv/bin/python -m retrovault.core.core_manager --update-emulators

# Regenerar paquete ZIP multiplataforma (<200 KB, sin .venv)
.venv/bin/python scripts/package_release.py

# Reinstalar icono de escritorio en Ubuntu
./scripts/install_desktop_shortcut.sh

# Si algún emulador externo quedara abierto en Linux
killall -9 retroarch dolphin-emu-nogui AppRun
```

---

## 6. Ideas Naturales para Futuras Sesiones (Opcionales)

- Implementar modo **`--portable`** (rutas relativas en SQLite) para llevar RetroVault + ROMs + partidas en un disco externo/USB entre distintos PCs.
- Empaquetar instaladores standalone con **PyInstaller / Nuitka** (`.exe` para Windows / `.app` para macOS) sin requerir instalar Python previamente.
- Configurar **Sunshine + Moonlight** en Ubuntu para streamear RetroVault al televisor vía Fire TV Stick (guía lista en `GUIA_UBUNTU_Y_FIRESTICK.md`).
- Añadir gestión visual de **Save States / Memory Cards** e historial de partidas recientes.
- Opcional: añadir **ScummVM** o catálogo curado de juegos PC Open Source/Freeware en la sección PC.
