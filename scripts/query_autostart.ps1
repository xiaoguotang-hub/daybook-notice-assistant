param(
    [string]$TaskName = "NoticeAssistant"
)

$ErrorActionPreference = "SilentlyContinue"
$t = Get-ScheduledTask -TaskName $TaskName
if ($null -eq $t) {
    Write-Output '{"installed":false}'
    exit 0
}
$i = $t | Get-ScheduledTaskInfo
$last = $null
if ($i.LastRunTime) { $last = $i.LastRunTime.ToString('o') }
$next = $null
if ($i.NextRunTime) { $next = $i.NextRunTime.ToString('o') }
[pscustomobject]@{
    installed = $true
    state = [string]$t.State
    last_run = $last
    next_run = $next
    last_result = [int]$i.LastTaskResult
} | ConvertTo-Json -Compress

