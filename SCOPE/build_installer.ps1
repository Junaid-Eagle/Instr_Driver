param(
    [string]$Python = "python"
)

$ErrorActionPreference = "Stop"
$ScopeDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$DistDir = Join-Path $ScopeDir "Installer"
$BuildDir = Join-Path $ScopeDir "build"
$ConfigFile = Join-Path $ScopeDir "Configuration.txt"
$MainFile = Join-Path $ScopeDir "SCOPE.py"

Set-Location $ScopeDir
if (-not (Test-Path $ConfigFile)) { throw "Missing Configuration.txt: $ConfigFile" }
if (-not (Test-Path $MainFile)) { throw "Missing SCOPE.py: $MainFile" }

& $Python -m pip install --disable-pip-version-check -r $ScopeDir\requirements.txt
if ($LASTEXITCODE -ne 0) { throw "Failed to install runtime dependencies." }
& $Python -m pip install --disable-pip-version-check pyinstaller
if ($LASTEXITCODE -ne 0) { throw "Failed to install PyInstaller." }

if (Test-Path $DistDir) { Remove-Item -LiteralPath $DistDir -Recurse -Force }
if (Test-Path $BuildDir) { Remove-Item -LiteralPath $BuildDir -Recurse -Force }

& $Python -m PyInstaller `
    --noconfirm --clean --windowed --name SCOPE `
    --distpath $DistDir --workpath $BuildDir --specpath $BuildDir `
    --contents-directory _internal `
    --collect-all pyvisa --collect-all pyvisa_py --collect-all serial `
    --add-data "$ConfigFile;." `
    $MainFile

if ($LASTEXITCODE -ne 0) { throw "PyInstaller build failed." }
Copy-Item -LiteralPath $ConfigFile -Destination (Join-Path $DistDir "SCOPE") -Force

@'
SCOPE Portable Application

Keep this entire Installer folder together and run SCOPE.exe.
Edit Configuration.txt beside SCOPE.exe to change models or SCPI commands.
'@ | Set-Content -LiteralPath (Join-Path $DistDir "README.txt") -Encoding ASCII
