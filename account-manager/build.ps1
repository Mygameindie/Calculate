# Build AccountManager.exe and AccountManagerCLI.exe on Windows 10/11 x64.
# Usage:  powershell -ExecutionPolicy Bypass -File build.ps1 [-Smoke]
param([switch]$Smoke)
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
if (-not (Test-Path ".venv")) { py -3.13 -m venv .venv }
& .\.venv\Scripts\python.exe -m pip install --upgrade pip
& .\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
& .\.venv\Scripts\python.exe -m pytest -q
if ($LASTEXITCODE -ne 0) { throw "Tests failed" }
if ($Smoke) { & .\.venv\Scripts\python.exe tools\build.py --smoke }
else { & .\.venv\Scripts\python.exe tools\build.py }
if ($LASTEXITCODE -ne 0) { throw "Build failed" }
Write-Host "Built: dist\AccountManager.exe and dist\AccountManagerCLI.exe"
