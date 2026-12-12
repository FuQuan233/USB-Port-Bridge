$ErrorActionPreference = 'Stop'
Push-Location $PSScriptRoot
try {
    New-Item -ItemType Directory -Force vendor,build/vendor,third-party-source | Out-Null
    $bridgeMsi = Join-Path $PSScriptRoot 'vendor/usbipd-win_5.3.0_x64.msi'
    $bridgeExpected = '1C984914AEC944DE19B64EFF232421439629699F8138E3DDC29301175BC6D938'
    if (-not (Test-Path -LiteralPath $bridgeMsi)) {
        Invoke-WebRequest 'https://github.com/dorssel/usbipd-win/releases/download/v5.3.0/usbipd-win_5.3.0_x64.msi' -OutFile $bridgeMsi
    }
    if ((Get-FileHash -LiteralPath $bridgeMsi -Algorithm SHA256).Hash -ne $bridgeExpected) { throw 'Official MSI SHA-256 mismatch' }
    if ((Get-AuthenticodeSignature -LiteralPath $bridgeMsi).Status -ne 'Valid') { throw 'Official MSI signature invalid' }
    $bridgeSource = Join-Path $PSScriptRoot 'third-party-source/usbipd-win-v5.3.0-source.zip'
    $bridgeSourceExpected = 'BA590C5F73A209683E8285A6FE6FF852F696BD433893CD6081E6D4223C893DA4'
    if (-not (Test-Path -LiteralPath $bridgeSource)) {
        Invoke-WebRequest 'https://codeload.github.com/dorssel/usbipd-win/zip/refs/tags/v5.3.0' -OutFile $bridgeSource
    }
    if ((Get-FileHash -LiteralPath $bridgeSource -Algorithm SHA256).Hash -ne $bridgeSourceExpected) {
        throw 'Upstream usbipd-win source SHA-256 mismatch'
    }
    $bridgeWorking = Join-Path $PSScriptRoot 'build/vendor/working.msi'
    Copy-Item -LiteralPath $bridgeMsi -Destination $bridgeWorking -Force
    $bridgeInstaller = New-Object -ComObject WindowsInstaller.Installer
    $bridgeReference = $bridgeInstaller.OpenDatabase($bridgeMsi,0)
    $bridgeChanged = $bridgeInstaller.OpenDatabase($bridgeWorking,1)
    $bridgeDelete = $bridgeChanged.OpenView('DELETE FROM `Wix5FirewallException`')
    $bridgeDelete.Execute()
    $bridgeDelete.Close()
    $bridgeChanged.Commit()
    $bridgeTransform = Join-Path $PSScriptRoot 'vendor/no-firewall.mst'
    $bridgeChanged.GenerateTransform($bridgeReference,$bridgeTransform) | Out-Null
    $bridgeChanged.CreateTransformSummaryInfo($bridgeReference,$bridgeTransform,0,0) | Out-Null
    $bridgeMetadata = @{
        version='5.3.0'
        source='https://github.com/dorssel/usbipd-win/releases/tag/v5.3.0'
        msi_sha256=$bridgeExpected.ToLowerInvariant()
        no_firewall_transform_sha256=(Get-FileHash -LiteralPath $bridgeTransform -Algorithm SHA256).Hash.ToLowerInvariant()
        transform_description='Remove only Wix5FirewallException rows; preserve all driver and service installation actions.'
    }
    [IO.File]::WriteAllText((Join-Path $PSScriptRoot 'vendor/manifest.json'),($bridgeMetadata | ConvertTo-Json),[Text.UTF8Encoding]::new($false))
    Write-Host 'Official MSI verified; firewall-free installation transform prepared.'
} finally { Pop-Location }
