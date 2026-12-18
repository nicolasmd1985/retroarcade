# RetroVault - Instalador automatico para Windows 10/11 (x64)
# - Detecta Python 3.13; si no esta instalado (o hay otra version), instala Python 3.13 via winget
#   y crea el entorno virtual .venv exclusivamente con Python 3.13 (sin romper otras versiones).
# - Instala RetroArch, Dolphin y 7-Zip via winget.
# - Crea acceso directo RetroVault en el Escritorio (sin consola negra).

$ErrorActionPreference = "Stop"

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$ProjectRoot = Split-Path -Parent $ScriptDir

function Find-Python313 {
    # 1. Buscar via lanzador oficial py.exe
    if (Get-Command py -ErrorAction SilentlyContinue) {
        $prevPref = $ErrorActionPreference
        $ErrorActionPreference = "Continue"
        $pyPath = & py -3.13 -c "import sys; print(sys.executable)" 2>$null
        $rc = $LASTEXITCODE
        $ErrorActionPreference = $prevPref
        if ($rc -eq 0 -and $pyPath -and (Test-Path $pyPath.Trim())) {
            return $pyPath.Trim()
        }
    }

    # 2. Buscar en rutas estandar de instalacion de Python 3.13 en Windows
    $candidates = @(
        (Join-Path $env:LOCALAPPDATA "Programs\Python\Python313\python.exe"),
        "C:\Program Files\Python313\python.exe",
        "C:\Python313\python.exe"
    )
    foreach ($cand in $candidates) {
        if ($cand -and (Test-Path $cand)) {
            return $cand
        }
    }

    # 3. Revisar si 'python' en PATH ya es 3.13
    if (Get-Command python -ErrorAction SilentlyContinue) {
        $prevPref = $ErrorActionPreference
        $ErrorActionPreference = "Continue"
        $ver = & python -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')" 2>$null
        $exe = & python -c "import sys; print(sys.executable)" 2>$null
        $rc = $LASTEXITCODE
        $ErrorActionPreference = $prevPref
        if ($rc -eq 0 -and $ver -and $ver.Trim() -eq "3.13" -and $exe -and (Test-Path $exe.Trim())) {
            return $exe.Trim()
        }
    }

    return $null
}

Write-Host "============================================================" -ForegroundColor Cyan
Write-Host "  RetroVault - Instalador para Windows x64 (Auto-Hardware)" -ForegroundColor Cyan
Write-Host "============================================================" -ForegroundColor Cyan

# 1. Verificar o instalar Python 3.13 automaticamente
Write-Host "[1/5] Verificando Python 3.13..."
$Python313 = Find-Python313
if ($Python313) {
    Write-Host "  -> Python 3.13 ya esta instalado: $Python313 (se omite instalacion)." -ForegroundColor Green
} else {
    Write-Host "  -> Python 3.13 no encontrado (o solo hay otra version). Instalando Python 3.13 via winget..." -ForegroundColor Yellow
    if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
        throw "winget no esta disponible. Instala Python 3.13 manualmente desde https://www.python.org/downloads/release/python-3130/"
    }
    $prevPref = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    winget install --id Python.Python.3.13 -e --accept-package-agreements --accept-source-agreements
    $ErrorActionPreference = $prevPref

    # Refrescar PATH de la sesion actual para detectar el Python 3.13 recien instalado
    $env:Path = [System.Environment]::GetEnvironmentVariable("Path", "Machine") + ";" + [System.Environment]::GetEnvironmentVariable("Path", "User")
    $Python313 = Find-Python313
    if (-not $Python313) {
        throw "Python 3.13 se instalo pero aun no aparece en PATH. Cierra y vuelve a abrir PowerShell y ejecuta este script de nuevo."
    }
    Write-Host "  -> Python 3.13 instalado correctamente: $Python313" -ForegroundColor Green
}

# 2. Instalar RetroArch y 7-Zip via winget si esta disponible
if (Get-Command winget -ErrorAction SilentlyContinue) {
    Write-Host "[2/5] Instalando RetroArch y 7-Zip via winget..."
    $prevPref = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    winget install --id Libretro.RetroArch -e --accept-package-agreements --accept-source-agreements
    winget install --id 7zip.7zip -e --accept-package-agreements --accept-source-agreements
    $ErrorActionPreference = $prevPref
    Write-Host "  -> Nota: Dolphin (Wii/GC), PCSX2 (PS2) y xemu (Xbox) se descargan automaticamente al abrir tu primer juego." -ForegroundColor DarkCyan
} else {
    Write-Warning "winget no encontrado. Instala manualmente RetroArch, 7-Zip y Dolphin."
}

# 3. Crear o recrear entorno virtual .venv usando Python 3.13
Write-Host "[3/5] Preparando entorno virtual .venv con Python 3.13 e instalando dependencias..."
Set-Location $ProjectRoot
$VenvPython = Join-Path $ProjectRoot ".venv\Scripts\python.exe"
$VenvPythonW = Join-Path $ProjectRoot ".venv\Scripts\pythonw.exe"

$NeedRecreateVenv = -not (Test-Path $VenvPython)
if (-not $NeedRecreateVenv) {
    $prevPref = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    $venvVer = & $VenvPython -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')" 2>$null
    $rc = $LASTEXITCODE
    $ErrorActionPreference = $prevPref
    if ($rc -ne 0 -or -not $venvVer -or $venvVer.Trim() -ne "3.13") {
        Write-Host "  -> .venv existente usa otra version de Python ($venvVer). Recreando con Python 3.13..." -ForegroundColor Yellow
        Remove-Item -Recurse -Force ".venv"
        $NeedRecreateVenv = $true
    }
}

if ($NeedRecreateVenv) {
    & $Python313 -m venv .venv
    if ($LASTEXITCODE -ne 0) {
        throw "Fallo la creacion del entorno virtual .venv con Python 3.13 (codigo $LASTEXITCODE)."
    }
}

& $VenvPython --version
& $VenvPython -m pip install --upgrade pip
if ($LASTEXITCODE -ne 0) {
    throw "Fallo la actualizacion de pip (codigo $LASTEXITCODE)."
}

& $VenvPython -m pip install -r requirements.txt
if ($LASTEXITCODE -ne 0) {
    throw "Fallo la instalacion de requirements.txt (codigo $LASTEXITCODE). Revisa el error arriba."
}

# Verificar que todas las dependencias criticas importan correctamente
& $VenvPython -c "import PySide6, qasync, httpx, bs4, py7zr, pygame; print('  Dependencias OK')"
if ($LASTEXITCODE -ne 0) {
    throw "Faltan dependencias criticas de Python en .venv."
}

# 4. Detectar hardware y actualizar emuladores standalone (Dolphin/xemu/PCSX2)
Write-Host "[4/5] Detectando GPU/CPU/RAM y actualizando emuladores standalone..."
& $VenvPython -m retrovault.core.hardware_profiler
if ($LASTEXITCODE -ne 0) {
    throw "Fallo la verificacion inicial de RetroVault (codigo $LASTEXITCODE)."
}
& $VenvPython -m retrovault.core.core_manager --update-emulators
if ($LASTEXITCODE -ne 0) {
    Write-Host "  -> Aviso: no se pudieron actualizar emuladores ahora; se actualizaran al abrir un juego." -ForegroundColor Yellow
}

# 5. Crear acceso directo en el Escritorio (sin ventana negra de consola usando pythonw.exe)
Write-Host "[5/5] Creando acceso directo RetroVault en tu Escritorio..."
$DesktopPath = [Environment]::GetFolderPath("Desktop")
$ShortcutPath = Join-Path $DesktopPath "RetroVault.lnk"
$WshShell = New-Object -ComObject WScript.Shell
$Shortcut = $WshShell.CreateShortcut($ShortcutPath)
$Shortcut.TargetPath = $VenvPythonW
$Shortcut.Arguments = "-m retrovault"
$Shortcut.WorkingDirectory = $ProjectRoot
$Shortcut.Description = "RetroVault - Consola Retro Multiplataforma (25 sistemas)"
$Shortcut.Save()

Write-Host ""
Write-Host "============================================================" -ForegroundColor Green
Write-Host "  Instalacion completada con Python 3.13." -ForegroundColor Green
Write-Host "  Acceso directo creado en: $ShortcutPath" -ForegroundColor Green
Write-Host "  Tambien puedes abrirlo con: scripts\launch_retrovault.bat" -ForegroundColor Green
Write-Host "============================================================" -ForegroundColor Green
