<#
.SYNOPSIS
    Build a portable, window-only Windows bundle for ncmp-auto (no real user configs/data/logs included).
#>
param(
    [string]$PythonExe = "python"
)

$ErrorActionPreference = "Stop"
$RepoRoot = Resolve-Path (Join-Path $PSScriptRoot "..")
Set-Location -LiteralPath $RepoRoot

$Version = (& $PythonExe -c "import sys; sys.path.insert(0, 'src'); import ncmp_auto; print(ncmp_auto.__version__)").Trim()
if (-not $Version) {
    throw "Failed to detect ncmp_auto.__version__"
}

Write-Host "Building ncmp-auto v$Version portable Windows package..."
& $PythonExe -m PyInstaller `
    --noconfirm `
    --clean `
    --windowed `
    --onedir `
    --name "ncmp-auto" `
    --paths "src" `
    --collect-submodules "ncmp_auto" `
    "gui.pyw"

$DistApp = Join-Path $RepoRoot "dist\ncmp-auto"
if (-not (Test-Path $DistApp)) {
    throw "PyInstaller output not found: $DistApp"
}

# Copy ONLY safe template config and README (NEVER copy setting.yaml, data/, or logs/)
$CfgDir = Join-Path $DistApp "config"
New-Item -ItemType Directory -Force -Path $CfgDir | Out-Null
Copy-Item -LiteralPath (Join-Path $RepoRoot "config\setting.example.yaml") -Destination (Join-Path $CfgDir "setting.example.yaml") -Force
Copy-Item -LiteralPath (Join-Path $RepoRoot "README.md") -Destination (Join-Path $DistApp "README.md") -Force

$Forbidden = @("config\setting.yaml", "config\setting.json", ".env", "data", "logs", ".git")
foreach ($rel in $Forbidden) {
    $checkPath = Join-Path $DistApp $rel
    if (Test-Path $checkPath) {
        Remove-Item -LiteralPath $checkPath -Recurse -Force
    }
}
Get-ChildItem -LiteralPath $CfgDir -Filter "*.bak" -ErrorAction SilentlyContinue | Remove-Item -Force
Get-ChildItem -LiteralPath $DistApp -Filter ".env.*" -Force -ErrorAction SilentlyContinue | Remove-Item -Force

foreach ($rel in $Forbidden) {
    $checkPath = Join-Path $DistApp $rel
    if (Test-Path $checkPath) {
        throw "Security gate failed: forbidden path present in $checkPath"
    }
}

$ZipPath = Join-Path $RepoRoot "dist\ncmp-auto-v$Version-windows.zip"
if (Test-Path $ZipPath) {
    Remove-Item -LiteralPath $ZipPath -Force
}
Compress-Archive -Path (Join-Path $DistApp "*") -DestinationPath $ZipPath -CompressionLevel Optimal
Write-Host "Done! Portable package written to: $ZipPath"
