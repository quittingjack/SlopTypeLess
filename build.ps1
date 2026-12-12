$ErrorActionPreference = "Stop"

Write-Host "=== SlopTypeLess Windows EXE Build ===" -ForegroundColor Cyan
Set-Location $PSScriptRoot

Stop-Process -Name SlopTypeLess -Force -ErrorAction SilentlyContinue

$venvPython = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $venvPython)) {
    Write-Host "[1/4] Creating virtual environment..." -ForegroundColor Yellow
    py -m venv .venv
}

Write-Host "[2/4] Installing dependencies..." -ForegroundColor Yellow
& $venvPython -m pip install -r requirements-dev.txt

Write-Host "[3/4] Generating application icon..." -ForegroundColor Yellow
& $venvPython scripts\generate_icon.py

Write-Host "[4/4] Building standalone SlopTypeLess.exe with PyInstaller..." -ForegroundColor Yellow
& $venvPython -m PyInstaller --clean --noconfirm SlopTypeLess.spec

Write-Host "`nBuild succeeded! Output: dist\SlopTypeLess.exe" -ForegroundColor Green
