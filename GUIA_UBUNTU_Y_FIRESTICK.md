# Guía Rápida: RetroVault en Ubuntu y en TV con Fire TV Stick

Esta guía explica paso a paso cómo abrir y usar **RetroVault** en Ubuntu (en este equipo o en otro PC Linux x86_64) y cómo proyectarlo al televisor usando un **Amazon Fire TV Stick** con **Sunshine + Moonlight**.

---

## Parte 1: Cómo correr RetroVault en Ubuntu

### 1.1 Iniciar RetroVault (uso diario en este equipo)
Abre una terminal y ejecuta:

```bash
cd /home/nicolas/Development/retro_arcade
.venv/bin/python -m retrovault
```

> **Consejo:** conecta tu mando **PS5 DualSense** (por cable USB-C o Bluetooth) antes o después de abrir la app; RetroVault lo detecta automáticamente.

### 1.2 Instalar RetroVault en otro PC con Ubuntu (x86_64)
Si copias la carpeta `retro_arcade` a otro computador con Ubuntu:

```bash
cd /ruta/a/retro_arcade
chmod +x scripts/setup_ubuntu.sh
./scripts/setup_ubuntu.sh
.venv/bin/python -m retrovault
```

Al abrir por primera vez, RetroVault descarga automáticamente:
- El catálogo oficial de las **23 consolas** (NES, SNES, GB/GBC/GBA, N64, NDS, GameCube, Wii, PS1, PS2, PSP, Master System, Game Gear, Mega Drive, Sega CD, Sega 32X, Dreamcast, Arcade/Neo Geo, Neo Geo Pocket, PC Engine, Atari 2600 y Atari 7800).
- Los núcleos de **RetroArch**, el emulador **PCSX2 Standalone** (PS2) y las **BIOS** verificadas por MD5.

### 1.3 Controles con el mando PS5 DualSense

| Acción | En RetroVault | En RetroArch (8/16-bit, PS1, N64, NDS, PSP, DC, Arcade...) | En Dolphin (GameCube / Wii) | En PCSX2 (PlayStation 2) |
| :--- | :--- | :--- | :--- | :--- |
| **Elegir / Jugar** | `✕` (Cruz) o `Enter` | Controles del juego | Controles del juego | Controles del juego |
| **Cambiar consola** | `L1` / `R1` | — | — | — |
| **Buscar juego** | `□` (Cuadrado) o `Ctrl+F` | — | — | — |
| **Menú de pausa** | — | **Botón PS central** (o `L3 + R3`) | **Botón PS central** | **Botón PS central** |
| **Salir del juego y volver a RetroVault** | — | **`Create + Options`** (o tecla `Esc`) | **`Create + Options`** | **`Create + Options`** |
| **Guardar / Cargar estado** | — | Menú rápido (`Botón PS`) | `Create + R1` / `Create + L1` | `Create + R1` / `Create + L1` |
| **Puntero Wii (IR)** | — | — | Giroscopio del mando (`R3` recentra) | — |

### 1.4 Dónde se guardan tus juegos y partidas
Todo se guarda fuera de la carpeta del código, en:

```text
~/.local/share/retrovault/
├── roms/        # Juegos descargados por consola
├── saves/       # Partidas guardadas de RetroArch
├── states/      # Save states de RetroArch
├── dolphin/     # Configuración y memory cards de GameCube / Wii
├── pcsx2_xdg/   # Configuración y memory cards de PlayStation 2
└── system/      # Archivos BIOS verificados
```

### 1.5 Si algún emulador se queda abierto
En caso de que necesites cerrar un emulador a la fuerza:
- Usa el botón rojo **`■ Detener emulador en ejecución`** dentro de RetroVault, o
- Ejecuta en terminal:

```bash
killall -9 retroarch dolphin-emu-nogui AppRun
```

---

## Parte 2: Proyectar RetroVault al televisor con Fire TV Stick

La forma más fluida (60 FPS, baja latencia y con soporte para las **23 consolas**, incluidas GameCube, Wii y PS2) es usar **streaming en red local**:
- **Sunshine** corre en tu Ubuntu y envía video/audio por Wi-Fi.
- **Moonlight** corre en tu Fire TV Stick y recibe la pantalla en el televisor.

> **Requisito importante:** la laptop Ubuntu y el Fire TV Stick deben estar conectados a la **misma red Wi-Fi** (preferiblemente banda **5 GHz** o cable Ethernet en la laptop).

---

### Paso 1: Instalar Sunshine en Ubuntu

#### Opción A — Flatpak (más rápida)
```bash
flatpak install flathub dev.lizardbyte.app.Sunshine
```

Para iniciar Sunshine cuando quieras jugar en el TV:
```bash
flatpak run dev.lizardbyte.app.Sunshine
```

#### Opción B — Paquete `.deb` nativo (recomendada si quieres captura directa Wayland/KMS y soporte completo de mandos virtuales)
1. Descarga el archivo `sunshine-ubuntu-*.deb` desde:
   `https://github.com/LizardByte/Sunshine/releases/latest`
2. Instálalo en terminal:
   ```bash
   sudo apt install ./sunshine-ubuntu-*.deb
   ```
3. Inícialo con:
   ```bash
   sunshine
   ```

---

### Paso 2: Configurar Sunshine (solo la primera vez)

1. Con Sunshine ejecutándose, abre tu navegador en Ubuntu y entra a:
   **`https://localhost:47990`**
   *(El navegador mostrará un aviso de certificado local autofirmado: haz clic en **Avanzado → Continuar**).*
2. Crea un **usuario y contraseña** para el panel de Sunshine.
3. **Ajuste gráfico clave para tu Intel HD Graphics 4400:**
   - Ve a **Configuration → Audio/Video** (o **Video**).
   - Selecciona el codificador **VA-API**.
   - Usa **H.264** (tu GPU Haswell acelera H.264 por hardware; **no** actives HEVC/H.265 ni AV1).
   - Guarda cambios y reinicia Sunshine si lo solicita.
4. **Añadir acceso directo a RetroVault (opcional, muy cómodo):**
   - Ve a la pestaña **Applications → Add New**.
   - **Application Name:** `RetroVault`
   - **Command:**
     ```bash
     /home/nicolas/Development/retro_arcade/.venv/bin/python -m retrovault
     ```
   - **Working Directory:**
     ```text
     /home/nicolas/Development/retro_arcade
     ```
   - Haz clic en **Save**.
   *(También puedes usar la opción **Desktop** que ya viene por defecto y abrir RetroVault normalmente).*

5. **Si tienes el firewall `ufw` activado en Ubuntu**, abre los puertos locales de Sunshine:
   ```bash
   sudo ufw status
   ```
   Si dice `Status: active`, ejecuta:
   ```bash
   sudo ufw allow 47984,47989,47990,48010/tcp
   sudo ufw allow 47998:48000/udp
   sudo ufw allow 48002/udp
   sudo ufw allow 48010/udp
   ```

6. Anota la **IP local** de tu laptop (por si el Fire Stick la pide):
   ```bash
   hostname -I
   ```
   *(Ejemplo: `192.168.1.25`).*

---

### Paso 3: Instalar Moonlight en el Fire TV Stick

#### Opción A — Desde la tienda de Amazon
1. En el Fire TV Stick ve a **Buscar** y busca **`Moonlight Game Streaming`**.
2. Instálala y ábrela.

#### Opción B — Si no aparece en la tienda (instalación con Downloader)
1. En el Fire TV Stick, instala la app gratuita **Downloader** desde Amazon Appstore.
2. Activa los permisos de instalación:
   - Ve a **Configuración → Mi Fire TV → Opciones para desarrolladores**.
   - *(Si no ves "Opciones para desarrolladores", entra a **Acerca de** y pulsa **7 veces** el botón central sobre el nombre de tu Fire TV Stick).*
   - Entra a **Instalar apps desconocidas** y activa **Downloader**.
3. Abre **Downloader**, escribe en la barra de URL:
   `https://github.com/moonlight-stream/moonlight-android/releases`
4. Descarga e instala el archivo **`app-nonRoot-release.apk`** de la versión más reciente.

---

### Paso 4: Emparejar Fire TV Stick con Ubuntu (solo la primera vez)

1. Verifica que **Sunshine** esté corriendo en tu Ubuntu.
2. Abre **Moonlight** en el Fire TV Stick.
3. Tu laptop debería aparecer automáticamente en pantalla.
   - Si no aparece, pulsa el icono **`+`** (Añadir PC manualmente) y escribe la IP local que obtuviste con `hostname -I`.
4. Selecciona tu laptop: Moonlight mostrará un **PIN de 4 dígitos** en el televisor.
5. En tu laptop, abre **`https://localhost:47990` → pestaña `PIN`**, escribe los 4 dígitos y dale a **Send**.
6. ¡Listo! Ya verás **RetroVault** y **Desktop** en el televisor.

---

### Paso 5: Ajustes recomendados en Moonlight (para que vaya fluido)

Antes de entrar al juego, abre el icono de **Ajustes (engranaje)** dentro de Moonlight en el Fire Stick y configura:
- **Resolución de video:** `720p` o `1080p` *(si notas tirones en PS2/GameCube, baja a `720p`)*.
- **Cuadros por segundo (FPS):** `60 FPS`.
- **Tasa de bits (Bitrate):** `10 Mbps` (720p) o `15 Mbps` (1080p).
- **Códec preferido:** `H.264` (NO HEVC).

---

### Paso 6: Conectar el mando PS5 DualSense

Tienes **2 opciones**:

1. **Opción 1 — Conectado directo a tu laptop (recomendada si la laptop está cerca):**
   - Mantén el DualSense conectado por cable o Bluetooth a tu Ubuntu como siempre.
   - Ventaja: **latencia mínima**, vibración completa en PS2/GameCube y **giroscopio nativo para Wii**.
2. **Opción 2 — Conectado por Bluetooth al Fire TV Stick (si la laptop está lejos):**
   - En el Fire Stick ve a **Configuración → Controles y dispositivos Bluetooth → Controles de juego → Agregar nuevo control**.
   - En el DualSense, mantén presionados **`Create` + `Botón PS`** al mismo tiempo durante ~5 segundos hasta que las luces azules parpadeen rápido.
   - Selecciónalo en el televisor. Moonlight reenviará automáticamente los controles a tu Ubuntu.

---

## Parte 3: Solución de problemas frecuentes

| Problema | Solución rápida |
| :--- | :--- |
| **Moonlight no encuentra el PC** | Revisa que ambos estén en la misma red Wi-Fi, que Sunshine esté abierto, y añade la IP manual (`hostname -I`). Si usas `ufw`, abre los puertos del Paso 2.5. |
| **Pantalla negra al conectar (Ubuntu Wayland)** | Al conectar desde Moonlight, revisa la pantalla de tu laptop: Ubuntu suele mostrar una ventana pidiendo permiso para **compartir pantalla**; acéptala. Si prefieres no aceptar cada vez, instala el `.deb` nativo de Sunshine. |
| **Tirones o retraso en el video** | Conecta ambos equipos al Wi-Fi de **5 GHz** (o la laptop por cable Ethernet), y en Moonlight pon **720p / 60 FPS / 10 Mbps / H.264**. |
| **El sonido sale por la laptop y no por el TV** | En Moonlight → Ajustes, verifica que **Audio en el PC** (*Play audio on PC*) esté **desactivado**. En Ubuntu, verifica en *Configuración → Sonido* que la salida seleccionada sea el dispositivo virtual de Sunshine mientras transmites. |
| **El mando no responde cuando está en el Fire Stick** | Asegúrate de haber instalado Sunshine con permiso a `/dev/uinput` (paquete `.deb` nativo o añadiendo tu usuario al grupo `input`: `sudo usermod -aG input $USER` y reiniciar sesión). |
