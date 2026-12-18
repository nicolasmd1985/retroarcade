@echo off
setlocal
cd /d "%~dp0.."
if exist ".venv\Scripts\pythonw.exe" (
    start "" ".venv\Scripts\pythonw.exe" -m retrovault %*
) else (
    ".venv\Scripts\python.exe" -m retrovault %*
)
