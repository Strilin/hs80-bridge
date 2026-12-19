# Builds dist\HS80Bridge\HS80Bridge.exe (one folder, no console) with PyInstaller.
# Run from anywhere: powershell -ExecutionPolicy Bypass -File build.ps1
$ErrorActionPreference = "Stop"
$root = $PSScriptRoot
$py = Join-Path $root ".venv\Scripts\python.exe"
& $py -m PyInstaller --noconfirm --windowed --name HS80Bridge `
    --add-data "$root\hs80bridge\locales;hs80bridge\locales" `
    --add-data "$root\hs80bridge\help;hs80bridge\help" `
    --collect-all accessible_output2 --collect-all uiautomation `
    --collect-submodules comtypes --hidden-import win32com.client `
    --exclude-module numpy --exclude-module PIL `
    --distpath "$root\dist" --workpath "$root\build\work" --specpath "$root\build" `
    "$root\run_bridge.py"
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed" }
Write-Host "Built: $root\dist\HS80Bridge\HS80Bridge.exe"
