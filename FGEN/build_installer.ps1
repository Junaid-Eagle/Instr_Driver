param(
    [string]$Python = "python"
)

$ErrorActionPreference = "Stop"

$FgenDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$DistDir = Join-Path $FgenDir "Installer"
$BuildDir = Join-Path $FgenDir "build"
$ConfigFile = Join-Path $FgenDir "Configuration.txt"
$MainFile = Join-Path $FgenDir "FGEN.py"

Set-Location $FgenDir

if (-not (Test-Path $ConfigFile)) {
    throw "Missing Configuration.txt: $ConfigFile"
}

if (-not (Test-Path $MainFile)) {
    throw "Missing FGEN.py: $MainFile"
}

Write-Host "Installing build dependencies..."
& $Python -m pip install --disable-pip-version-check -r (Join-Path $FgenDir "requirements.txt")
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

Write-Host "Building portable Function Generator application..."
& $Python -m PyInstaller `
    --noconfirm `
    --clean `
    --windowed `
    --name FGEN `
    --distpath $DistDir `
    --workpath $BuildDir `
    --specpath $BuildDir `
    --contents-directory _internal `
    --collect-all pyvisa `
    --collect-all pyvisa_py `
    --collect-all serial `
    --add-data "$ConfigFile;." `
    $MainFile

if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller build failed."
}

$AppDir = Join-Path $DistDir "FGEN"
Copy-Item -LiteralPath $ConfigFile -Destination $AppDir -Force
Copy-Item -LiteralPath $MainFile -Destination $AppDir -Force

$ReadmePath = Join-Path $DistDir "README.txt"
@'
FGEN Portable Application

No Python installation is required.

1. Keep this entire Installer folder together.
2. Run FGEN.exe.
3. Edit Configuration.txt next to FGEN.exe if needed.
4. Add or change instrument models and SCPI commands in Configuration.txt.
5. FGEN.py is included beside FGEN.exe for reference.

Do not move FGEN.exe outside this folder.
'@ | Set-Content -LiteralPath $ReadmePath -Encoding ASCII

Write-Host ""
Write-Host "Build complete:"
Write-Host (Join-Path $AppDir "FGEN.exe")
