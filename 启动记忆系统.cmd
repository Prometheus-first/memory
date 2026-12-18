@echo off
chcp 65001 >nul
setlocal
set "PYTHONUTF8=1"
cd /d "%~dp0"
if exist "model.local.json" (
    set "MEMORY_LLM_CONFIG=%~dp0model.local.json"
    python -B app.py --port 8877 --open
) else (
    python -B app.py --open
)
if errorlevel 1 pause
