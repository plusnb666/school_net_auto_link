$ErrorActionPreference = 'Stop'

$TaskName = 'NJUPT_AutoNet'
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$ConfigPath = Join-Path $ScriptDir 'config.json'
$PyScript = Join-Path $ScriptDir 'njupt_net.py'

if (-not (Test-Path $ConfigPath)) {
    Write-Warning "未找到 config.json。请先在该目录下运行：python njupt_net.py --init"
    exit 1
}

$PythonW = (Get-Command pythonw.exe -ErrorAction SilentlyContinue).Source
if (-not $PythonW) {
    $Python = (Get-Command python.exe -ErrorAction SilentlyContinue).Source
    if (-not $Python) {
        Write-Error "未在 PATH 中找到 pythonw.exe 或 python.exe。"
        exit 1
    }
    $Candidate = Join-Path (Split-Path -Parent $Python) 'pythonw.exe'
    if (Test-Path $Candidate) {
        $PythonW = $Candidate
    } else {
        $PythonW = $Python
    }
}

$CurrentUser = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$EscUser = [System.Security.SecurityElement]::Escape($CurrentUser)
$EscPythonW = [System.Security.SecurityElement]::Escape($PythonW)
$EscPyScript = [System.Security.SecurityElement]::Escape($PyScript)
$EscScriptDir = [System.Security.SecurityElement]::Escape($ScriptDir)

$TaskXml = @"
<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.3" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>NJUPT 校园网以太网连接自动认证（检测到网络接入或登录时触发）</Description>
  </RegistrationInfo>
  <Triggers>
    <EventTrigger>
      <Enabled>true</Enabled>
      <Subscription>&lt;QueryList&gt;&lt;Query Id="0" Path="Microsoft-Windows-NetworkProfile/Operational"&gt;&lt;Select Path="Microsoft-Windows-NetworkProfile/Operational"&gt;*[System[(EventID=10000)]]&lt;/Select&gt;&lt;/Query&gt;&lt;/QueryList&gt;</Subscription>
      <Delay>PT3S</Delay>
    </EventTrigger>
    <LogonTrigger>
      <Enabled>true</Enabled>
      <UserId>$EscUser</UserId>
      <Delay>PT5S</Delay>
    </LogonTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <UserId>$EscUser</UserId>
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>Queue</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate>
    <StartWhenAvailable>true</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>
    <IdleSettings>
      <StopOnIdleEnd>false</StopOnIdleEnd>
      <RestartOnIdle>false</RestartOnIdle>
    </IdleSettings>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <Hidden>false</Hidden>
    <RunOnlyIfIdle>false</RunOnlyIfIdle>
    <DisallowStartOnRemoteAppSession>false</DisallowStartOnRemoteAppSession>
    <UseUnifiedSchedulingEngine>true</UseUnifiedSchedulingEngine>
    <WakeToRun>false</WakeToRun>
    <ExecutionTimeLimit>PT2M</ExecutionTimeLimit>
    <Priority>7</Priority>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>$EscPythonW</Command>
      <Arguments>"$EscPyScript" --on-ethernet</Arguments>
      <WorkingDirectory>$EscScriptDir</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"@

Register-ScheduledTask -TaskName $TaskName -Xml $TaskXml -Force | Out-Null
Write-Host "已注册以太网触发自动认证计划任务: $TaskName"
Write-Host "触发条件: 网络事件 EventID 10000 (延迟 3s) + 用户登录 ($CurrentUser, 延迟 5s)"
Write-Host "执行命令: `"$PythonW`" `"$PyScript`" --on-ethernet"
Write-Host "如需立即测试一次，可运行: Start-ScheduledTask -TaskName $TaskName"
