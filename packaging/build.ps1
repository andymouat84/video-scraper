# Builds VideoScraper.exe on Windows.
#
#   cd packaging
#   .\build.ps1
#
# The finished app lands in dist\VideoScraper.exe. It needs no Python on the
# machine you give it to -- ffmpeg and Deno are fetched on first run.

$ErrorActionPreference = "Stop"

$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

if (-not (Test-Path ".venv")) {
    Write-Host "Creating build environment..." -ForegroundColor Cyan
    python -m venv .venv
}

Write-Host "Installing build dependencies..." -ForegroundColor Cyan
& .\.venv\Scripts\python.exe -m pip install --upgrade pip
& .\.venv\Scripts\python.exe -m pip install -r requirements.txt -r requirements-dev.txt

Write-Host "Building..." -ForegroundColor Cyan
& .\.venv\Scripts\python.exe -m PyInstaller --noconfirm --clean packaging\videoscraper.spec

$exe = Join-Path $root "dist\VideoScraper.exe"
if (Test-Path $exe) {
    $size = [math]::Round((Get-Item $exe).Length / 1MB, 1)
    Write-Host "`nBuilt dist\VideoScraper.exe ($size MB)" -ForegroundColor Green
    Write-Host "Send that single file to anyone -- nothing else needs installing."
} else {
    throw "Build finished but $exe is missing."
}
