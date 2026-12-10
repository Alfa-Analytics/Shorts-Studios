# Alfa Studio: bring the public links back after a restart (OWNER 2026-12-10, "accessible to all even when the system
# reboots"). Run at sign-in by the scheduled task "Alfa Studio startup" (scripts\install_startup_task.ps1).
#
# WHY: on 2026-12-10 the PC restarted and Windows ran some startup apps but never launched Docker Desktop (no error,
# no log), so Postiz (https://alfa.tail3294ae.ts.net) answered 502 until Docker was started by hand.
#
# Safe to run any number of times: it starts only what is not running and never stops anything.
# Log: runs_app\startup.log

$ErrorActionPreference = 'Continue'
$root = Split-Path -Parent $PSScriptRoot
$log = Join-Path $root 'runs_app\startup.log'
$dockerExe = 'C:\Program Files\Docker\Docker\Docker Desktop.exe'
$python = Join-Path $root '.venv\Scripts\pythonw.exe'

function Log($msg) {
    Add-Content -Path $log -Value ('{0} | {1}' -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $msg) -Encoding utf8
}

function Test-Port($port) {
    $c = New-Object System.Net.Sockets.TcpClient
    try { $ar = $c.BeginConnect('127.0.0.1', $port, $null, $null); return ($ar.AsyncWaitHandle.WaitOne(1500) -and $c.Connected) }
    catch { return $false } finally { $c.Close() }
}

function Test-Docker {
    docker info --format '{{.ServerVersion}}' *> $null
    return ($LASTEXITCODE -eq 0)
}

function Wait-Until($minutes, [scriptblock]$check) {
    $deadline = (Get-Date).AddMinutes($minutes)
    while ((Get-Date) -lt $deadline) { if (& $check) { return $true }; Start-Sleep -Seconds 5 }
    return $false
}

Log 'sign-in: checking Docker, Postiz, the app server and the public links'

# 1. Docker Desktop (Postiz, its databases, Plane and postgres-db all have restart policies: they follow Docker).
$engine = Test-Docker
for ($try = 1; -not $engine -and $try -le 3; $try++) {
    if (-not (Get-Process 'Docker Desktop' -ErrorAction SilentlyContinue)) {
        Log "Docker Desktop not running: starting it (try $try)"
        Start-Process -FilePath $dockerExe
    } else {
        Log "Docker Desktop is running, waiting for its engine (try $try)"
    }
    $engine = Wait-Until 4 { Test-Docker }
}
if (-not $engine) { Log 'ERROR: Docker engine not ready after 3 tries: Postiz and the databases are down' }
else { Log 'Docker engine ready' }

# 2. Postiz (the public link https://alfa.tail3294ae.ts.net); its containers start themselves once Docker is up.
if ($engine) {
    if (-not (Wait-Until 1 { Test-Port 4007 })) {
        Log 'Postiz not answering yet: docker compose up -d'
        Push-Location 'C:\postiz'; docker compose up -d *> $null; Pop-Location
    }
    if (Wait-Until 5 { Test-Port 4007 }) { Log 'Postiz answering on 4007' } else { Log 'ERROR: Postiz not answering on 4007 after 5 minutes' }
}

# 3. The app server (8765) also runs Videos (8766) and the customer site (8767), which waits for Postgres by itself.
if (-not (Test-Port 8765)) {
    Log 'app server not running: starting it'
    Start-Process -FilePath $python -ArgumentList '-m', 'pipeline', 'app', '--no-window' -WorkingDirectory $root
    if (Wait-Until 2 { Test-Port 8765 }) { Log 'app server started' } else { Log 'ERROR: app server did not start' }
}

# 4. The public links. Tailscale keeps these across restarts; put back only one that is missing.
$status = (tailscale funnel status 2>&1) -join "`n"
$want = [ordered]@{
    'https://alfa.tail3294ae.ts.net (Funnel on)'       = @('--https=443', 'http://127.0.0.1:4007')
    'https://alfa.tail3294ae.ts.net:10000 (Funnel on)' = @('--https=10000', 'http://127.0.0.1:8766')
}
foreach ($k in $want.Keys) {
    if ($status -notlike "*$k*") {
        Log "public link missing, adding it back: $k"
        tailscale funnel --bg @($want[$k]) *> $null
    }
}
if ($status -notmatch '/app\s+proxy http://127.0.0.1:8767') {
    Log 'customer site link missing, adding it back: :10000/app'
    tailscale funnel --bg --https=10000 --set-path=/app http://127.0.0.1:8767 *> $null
}

Start-Sleep -Seconds 20
$ports = [ordered]@{ 'Postiz' = 4007; 'app' = 8765; 'Videos' = 8766; 'customer site' = 8767; 'Postgres' = 5432 }
Log ('ports: ' + (($ports.Keys | ForEach-Object { '{0} {1}={2}' -f $_, $ports[$_], $(if (Test-Port $ports[$_]) { 'up' } else { 'DOWN' }) }) -join ', '))
