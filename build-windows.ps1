param([string]$Python = 'python')
$ErrorActionPreference = 'Stop'
Push-Location $PSScriptRoot
try {
    & $Python -m unittest discover -s tests -v
    if ($LASTEXITCODE -ne 0) { throw 'Tests failed' }
    if (-not (Test-Path -LiteralPath vendor/manifest.json)) { throw 'Run prepare-vendor.ps1 first to download and verify the official prerequisite.' }
    $bridgeUpstreamSource = 'third-party-source/usbipd-win-v5.3.0-source.zip'
    if (-not (Test-Path -LiteralPath $bridgeUpstreamSource)) { throw 'Run prepare-vendor.ps1 to download the upstream source archive.' }
    $bridgeVendorData = (Join-Path $PSScriptRoot 'vendor') + ';vendor'
    $bridgeLicenseData = (Join-Path $PSScriptRoot 'licenses') + ';licenses'
    & $Python -m PyInstaller --noconfirm --clean --windowed --onefile --uac-admin --add-data $bridgeVendorData --add-data $bridgeLicenseData --name USBPortBridge --distpath windows --workpath build --specpath build windows_client.py
    if ($LASTEXITCODE -ne 0) { throw 'Build failed' }
    Copy-Item -LiteralPath README.md,PROTOCOL.md,CHANGELOG.md,THIRD_PARTY.md,LICENSE -Destination windows -Force
    New-Item -ItemType Directory -Force windows/licenses,windows/third-party-source | Out-Null
    Get-ChildItem -LiteralPath licenses -File | Copy-Item -Destination windows/licenses -Force
    Copy-Item -LiteralPath $bridgeUpstreamSource -Destination windows/third-party-source -Force
    Write-Host 'Built windows\USBPortBridge.exe and its accompanying notices and upstream source.'
} finally {
    Pop-Location
}
