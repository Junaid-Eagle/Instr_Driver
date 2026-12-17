param(
    [string]$Python = "python"
)

$ErrorActionPreference = "Stop"

$DmmDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$DistDir = Join-Path $DmmDir "Installer"
$BuildDir = Join-Path $DmmDir "build"
$ConfigFile = Join-Path $DmmDir "Configuration.txt"
$MainFile = Join-Path $DmmDir "DMM.py"

Set-Location $DmmDir

if (-not (Test-Path $ConfigFile)) {
    throw "Missing Configuration.txt: $ConfigFile"
}

if (-not (Test-Path $MainFile)) {
    throw "Missing DMM.py: $MainFile"
}

Write-Host "Installing build dependencies..."
& $Python -m pip install --disable-pip-version-check -r $DmmDir\requirements.txt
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

Write-Host "Building portable DMM application..."
& $Python -m PyInstaller `
    --noconfirm `
    --clean `
    --windowed `
    --name DMM `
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

$AppDir = Join-Path $DistDir "DMM"
Copy-Item -LiteralPath $ConfigFile -Destination $AppDir -Force

$ReadmePath = Join-Path $DistDir "README.txt"
@'
DMM Portable Application

No Python installation is required.

1. Keep this entire Installer folder together.
2. Run DMM.exe.
3. Edit Configuration.txt next to DMM.exe if needed.

Do not move DMM.exe outside this folder.
'@ | Set-Content -LiteralPath $ReadmePath -Encoding ASCII

Write-Host ""
Write-Host "Build complete:"
Write-Host (Join-Path $DistDir "DMM\DMM.exe")
