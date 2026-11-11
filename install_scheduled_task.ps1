<#
.SYNOPSIS
    Start the ContentForge worker automatically when you sign in to Windows.

.DESCRIPTION
    Registers a per-user Scheduled Task, "ContentForge Worker", that runs
    worker.py with pythonw.exe (no console window) at logon. Remote commands
    from the Google Sheet then work without the UI open.

    - Runs as you, only while you are signed in, so the dedicated Instagram
      Chrome window can appear on your desktop.
    - Needs no administrator rights.
    - Restarts the worker up to 3 times, a minute apart, if it crashes.
    - Never starts a second copy; the worker's own lock also prevents that.
    - Logs go to logs\worker.log.

.PARAMETER Uninstall
    Stop the worker and remove the Scheduled Task. Nothing else is touched.

.PARAMETER NoStart
    Register the task without starting the worker now.

.EXAMPLE
    powershell -ExecutionPolicy Bypass -File .\install_scheduled_task.ps1
.EXAMPLE
    powershell -ExecutionPolicy Bypass -File .\install_scheduled_task.ps1 -Uninstall
#>
param(
    [switch]$Uninstall,
    [switch]$NoStart
)

$ErrorActionPreference = 'Stop'
$TaskName = 'ContentForge Worker'
$Root = $PSScriptRoot
$PythonW = Join-Path $Root '.venv\Scripts\pythonw.exe'
$WorkerScript = Join-Path $Root 'worker.py'

if ($Uninstall) {
    $task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    if ($null -eq $task) {
        Write-Host "No '$TaskName' task is registered. Nothing to remove."
        exit 0
    }
    Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    Write-Host "Removed '$TaskName'. The worker no longer starts at logon."
    Write-Host "A worker started by run_contentforge.bat is not affected."
    exit 0
}

if (-not (Test-Path $PythonW)) {
    throw "pythonw.exe not found at $PythonW. Run setup_windows.bat first."
}
if (-not (Test-Path $WorkerScript)) {
    throw "worker.py not found at $WorkerScript."
}

$user = "$env:USERDOMAIN\$env:USERNAME"
$action = New-ScheduledTaskAction -Execute $PythonW -Argument "`"$WorkerScript`"" -WorkingDirectory $Root
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $user
# Give the network and the desktop a moment before the first Sheet poll.
$trigger.Delay = 'PT30S'
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -StartWhenAvailable -MultipleInstances IgnoreNew `
    -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) `
    -ExecutionTimeLimit ([TimeSpan]::Zero)

Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger `
    -Principal $principal -Settings $settings `
    -Description 'Runs the ContentForge worker so Google Sheet commands work without the UI open. Remove with install_scheduled_task.ps1 -Uninstall.' `
    -Force | Out-Null

Write-Host "Registered '$TaskName': starts at logon for $user."
if (-not $NoStart) {
    Start-ScheduledTask -TaskName $TaskName
    Write-Host "Started the worker now. Log: $(Join-Path $Root 'logs\worker.log')"
}
Write-Host "Remove it any time with: powershell -ExecutionPolicy Bypass -File `"$PSCommandPath`" -Uninstall"
