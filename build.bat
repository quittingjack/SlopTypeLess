@echo off
setlocal enabledelayedexpansion

echo === SlopTypeLess Windows EXE Build ===
cd /d "%~dp0"

taskkill /F /IM SlopTypeLess.exe >nul 2>&1

if not exist ".venv\Scripts\python.exe" (
    echo [1/4] Creating virtual environment...
    py -m venv .venv
    if errorlevel 1 (
        echo Failed to create virtual environment. Ensure Python 3.10+ is installed.
        exit /b 1
    )
)

echo [2/4] Installing dependencies...
".venv\Scripts\python.exe" -m pip install -r requirements-dev.txt
if errorlevel 1 exit /b 1

echo [3/4] Generating application icon...
".venv\Scripts\python.exe" scripts\generate_icon.py
if errorlevel 1 exit /b 1

echo [4/4] Building standalone SlopTypeLess.exe with PyInstaller...
".venv\Scripts\python.exe" -m PyInstaller --clean --noconfirm SlopTypeLess.spec
if errorlevel 1 exit /b 1

echo.
echo Build succeeded! Output: dist\SlopTypeLess.exe
endlocal
