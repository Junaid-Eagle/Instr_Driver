param(
    [string]$Python = "python"
)

$ErrorActionPreference = "Stop"

$DcpsDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$DistDir = Join-Path $DcpsDir "Installer"
$BuildDir = Join-Path $DcpsDir "build"
$ConfigFile = Join-Path $DcpsDir "Configuration.txt"
$MainFile = Join-Path $DcpsDir "DCPS.py"
$RequirementsFile = Join-Path $DcpsDir "requirements.txt"

Set-Location $DcpsDir

if (-not (Test-Path $ConfigFile)) {
    throw "Missing Configuration.txt: $ConfigFile"
}
if (-not (Test-Path $MainFile)) {
    throw "Missing DCPS.py: $MainFile"
}
if (-not (Test-Path $RequirementsFile)) {
    throw "Missing requirements.txt: $RequirementsFile"
}

Write-Host "Installing build dependencies..."
& $Python -m pip install --disable-pip-version-check -r $RequirementsFile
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

Write-Host "Building portable DCPS application..."
& $Python -m PyInstaller `
    --noconfirm `
    --clean `
    --windowed `
    --name DCPS `
    --distpath $DistDir `
    --workpath $BuildDir `
    --specpath $BuildDir `
    --contents-directory _internal `
    --collect-all serial `
    --add-data "$ConfigFile;." `
    $MainFile

if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller build failed."
}

$AppDir = Join-Path $DistDir "DCPS"
Copy-Item -LiteralPath $ConfigFile -Destination $AppDir -Force
Copy-Item -LiteralPath $MainFile -Destination $AppDir -Force

$ReadmePath = Join-Path $DistDir "README.txt"
@'
DCPS Portable Application

No Python installation is required.

1. Keep this entire Installer folder together.
2. Run DCPS.exe.
3. Edit Configuration.txt next to DCPS.exe if needed.
4. DCPS.py is included beside DCPS.exe for reference.

Do not move DCPS.exe outside this folder.
'@ | Set-Content -LiteralPath $ReadmePath -Encoding ASCII

Write-Host ""
Write-Host "Build complete:"
Write-Host (Join-Path $AppDir "DCPS.exe")
