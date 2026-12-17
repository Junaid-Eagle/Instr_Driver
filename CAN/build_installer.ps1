param(
    [string]$Python = "D:\Repository\Instr_Driver\CAN\.venv\Scripts\python.exe"
)

$ErrorActionPreference = "Stop"

$CanDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$DistDir = Join-Path $CanDir "Installer"
$BuildDir = Join-Path $CanDir "build"
$ConfigFile = Join-Path $CanDir "Configuration.txt"
$MainFile = Join-Path $CanDir "CAN.py"

Set-Location $CanDir

if (-not (Test-Path $ConfigFile)) {
    throw "Missing Configuration.txt: $ConfigFile"
}

if (-not (Test-Path $MainFile)) {
    throw "Missing CAN.py: $MainFile"
}

Write-Host "Installing build dependencies..."
& $Python -m pip install --disable-pip-version-check -r (Join-Path $CanDir "requirements.txt")
if ($LASTEXITCODE -ne 0) {
    throw "Failed to install runtime dependencies."
}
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

Write-Host "Building portable CAN application..."
& $Python -m PyInstaller `
    --noconfirm `
    --clean `
    --windowed `
    --name CAN `
    --distpath $DistDir `
    --workpath $BuildDir `
    --specpath $BuildDir `
    --contents-directory _internal `
    --collect-all can `
    --add-data "$ConfigFile;." `
    $MainFile

if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller build failed."
}

$AppDir = Join-Path $DistDir "CAN"
Copy-Item -LiteralPath $ConfigFile -Destination $AppDir -Force

$ReadmePath = Join-Path $DistDir "README.txt"
@'
CAN Portable Application

No Python installation is required.

1. Keep this entire Installer folder together.
2. Run CAN.exe.
3. Edit Configuration.txt next to CAN.exe if needed.

Do not move CAN.exe outside this folder.
'@ | Set-Content -LiteralPath $ReadmePath -Encoding ASCII

Write-Host ""
Write-Host "Build complete:"
Write-Host (Join-Path $AppDir "CAN.exe")
