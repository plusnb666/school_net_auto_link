$ErrorActionPreference = 'Stop'

$TaskName = 'NJUPT_AutoNet'
$Existing = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue

if ($null -eq $Existing) {
    Write-Host "计划任务 $TaskName 不存在，无需卸载。"
    exit 0
}

Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
Write-Host "已卸载开机自启计划任务: $TaskName"
