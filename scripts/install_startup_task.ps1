# Registers the scheduled task "Alfa Studio startup": runs scripts\start_at_logon.ps1 30 s after the owner signs in,
# hidden, with the owner's normal rights (no admin). Run again any time: it replaces the task. Remove it with
#   Unregister-ScheduledTask -TaskName 'Alfa Studio startup' -Confirm:$false
$script = Join-Path $PSScriptRoot 'start_at_logon.ps1'
$user = "$env:USERDOMAIN\$env:USERNAME"
$action = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$script`""
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $user
$trigger.Delay = 'PT30S'
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 30) -MultipleInstances IgnoreNew
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
Register-ScheduledTask -TaskName 'Alfa Studio startup' -Action $action -Trigger $trigger -Settings $settings -Principal $principal `
    -Description 'Starts Docker (Postiz), the Shorts Studio app server and checks the public links after sign-in. C:\orchestration\scripts\start_at_logon.ps1' -Force | Out-Null
Get-ScheduledTask -TaskName 'Alfa Studio startup' | Select-Object TaskName, State
