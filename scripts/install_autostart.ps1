param(
    [Parameter(Mandatory = $true)][string]$Pythonw,
    [Parameter(Mandatory = $true)][string]$ProjectRoot,
    [string]$TaskName = "NoticeAssistant",
    [int]$DelaySeconds = 25
)

$ErrorActionPreference = "Stop"

if (-not (Test-Path -LiteralPath $Pythonw)) {
    throw "pythonw.exe not found: $Pythonw"
}
$packaged = (Split-Path -Leaf $Pythonw) -ieq "Daybook.exe"
$daemonArgs = if ($packaged) { "daemon" } else { "-m notice_app daemon" }
if (-not $packaged -and -not (Test-Path -LiteralPath (Join-Path $ProjectRoot "notice_app\__main__.py"))) {
    throw "notice_app not found under: $ProjectRoot"
}

$userId = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$action = New-ScheduledTaskAction `
    -Execute $Pythonw `
    -Argument $daemonArgs `
    -WorkingDirectory $ProjectRoot
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $userId
$trigger.Delay = "PT$($DelaySeconds)S"
$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -RestartCount 3 `
    -RestartInterval (New-TimeSpan -Minutes 1) `
    -ExecutionTimeLimit (New-TimeSpan -Seconds 0) `
    -MultipleInstances IgnoreNew
$principal = New-ScheduledTaskPrincipal `
    -UserId $userId `
    -LogonType Interactive `
    -RunLevel Limited

Register-ScheduledTask `
    -TaskName $TaskName `
    -Action $action `
    -Trigger $trigger `
    -Settings $settings `
    -Principal $principal `
    -Description "Notice Assistant: start local notice sync after Windows logon. Closing the web page does not stop the daemon." `
    -Force | Out-Null

Write-Output "Installed logon task '$TaskName' for $userId (delay $($DelaySeconds)s)."
