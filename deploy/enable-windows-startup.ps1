param([Parameter(Mandatory=$true)][string]$Executable)
$ErrorActionPreference = 'Stop'
$bridgeExe = (Resolve-Path -LiteralPath $Executable).Path
if ([IO.Path]::GetFileName($bridgeExe) -ne 'USBPortBridge.exe') {
    throw 'Please pass the absolute path to USBPortBridge.exe.'
}
$bridgeUser = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$bridgeAction = New-ScheduledTaskAction -Execute $bridgeExe -WorkingDirectory ([IO.Path]::GetDirectoryName($bridgeExe))
$bridgeTrigger = New-ScheduledTaskTrigger -AtLogOn -User $bridgeUser
$bridgePrincipal = New-ScheduledTaskPrincipal -UserId $bridgeUser -LogonType Interactive -RunLevel Highest
$bridgeSettings = New-ScheduledTaskSettingsSet -StartWhenAvailable -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew
Register-ScheduledTask -TaskName 'USB Port Bridge' -Action $bridgeAction -Trigger $bridgeTrigger -Principal $bridgePrincipal -Settings $bridgeSettings -Description 'Restore physical USB port mappings after Windows logon.' -Force | Out-Null
Write-Host 'Registered USB Port Bridge for this user at logon. Does not run before logon.'
Write-Host 'Remove with: Unregister-ScheduledTask -TaskName "USB Port Bridge" -Confirm:$false'
