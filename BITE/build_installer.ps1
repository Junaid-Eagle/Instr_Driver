param(
    [string]$Python = "D:\Repository\Instr_Driver\CAN\.venv\Scripts\python.exe"
)

$ErrorActionPreference = "Stop"

$BiteDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$DistDir = Join-Path $BiteDir "Installer"
$BuildDir = Join-Path $BiteDir "build"
$ConfigFile = Join-Path $BiteDir "Configuration.txt"
$MainFile = Join-Path $BiteDir "BITE.py"

Set-Location $BiteDir

if (-not (Test-Path $Python)) {
    throw "Python executable not found: $Python"
}
if (-not (Test-Path $ConfigFile)) {
    throw "Missing Configuration.txt: $ConfigFile"
}
if (-not (Test-Path $MainFile)) {
    throw "Missing BITE.py: $MainFile"
}

Write-Host "Installing build dependencies..."
& $Python -m pip install --disable-pip-version-check pyinstaller
if ($LASTEXITCODE -ne 0) {
    throw "Failed to install PyInstaller."
}

if (Test-Path $DistDir) {
    Remove-Item -LiteralPath $DistDir -Recurse -Force
}
if (Test-Path $BuildDir) {
    Remove-Item -LiteralPath $BuildDir -Recurse -Force
}

Write-Host "Building portable BITE application..."
& $Python -m PyInstaller `
    --noconfirm `
    --clean `
    --windowed `
    --name BITE `
    --distpath $DistDir `
    --workpath $BuildDir `
    --specpath $BuildDir `
    --contents-directory _internal `
    --add-data "$ConfigFile;." `
    $MainFile

if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller build failed."
}

$AppDir = Join-Path $DistDir "BITE"
Copy-Item -LiteralPath $ConfigFile -Destination $AppDir -Force

$ReadmePath = Join-Path $DistDir "README.txt"
@'
BITE Portable Application

No Python installation is required.

1. Keep this entire Installer folder together.
2. Run BITE.exe.
3. Edit Configuration.txt next to BITE.exe if needed.

Do not move BITE.exe outside this folder.
'@ | Set-Content -LiteralPath $ReadmePath -Encoding ASCII

Write-Host ""
Write-Host "Build complete:"
Write-Host (Join-Path $AppDir "BITE.exe")
