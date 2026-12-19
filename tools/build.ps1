# Genera dist\Espectro\Espectro.exe y dist\Espectro-Setup-X.exe
#   python -m pip install -r requirements.txt pyinstaller
#   .\tools\build.ps1 [-Python ruta\python.exe]
# Necesita models\ (python tools\export_model.py models) e Inno Setup 6.
param([string]$Python = "python", [switch]$NoInstaller)
$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")
if (-not (Test-Path models\htdemucs.bin)) { throw "Falta models\: ejecuta tools\export_model.py" }
& $Python -m PyInstaller packaging\espectro.spec --noconfirm --log-level WARN --distpath dist --workpath build
if ($LASTEXITCODE) { throw "PyInstaller ha fallado" }
if ($NoInstaller) { return }
$iscc = @("$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe", "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
          "$env:ProgramFiles\Inno Setup 6\ISCC.exe") | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $iscc) { throw "Falta Inno Setup 6" }
& $iscc /Qp packaging\installer.iss
if ($LASTEXITCODE) { throw "Inno Setup ha fallado" }
Get-ChildItem dist\*.exe | Select-Object Name, Length
