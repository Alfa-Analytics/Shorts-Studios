# Windows equivalent of the Makefile:  .\make.ps1 <target> [-Url <url>] [-Video <id>]
param(
    [Parameter(Position = 0)][ValidateSet('setup', 'doctor', 'run', 'review', 'test', 'update-ytdlp', 'cleanup', 'autostart', 'autostart-off', 'calendar-shortcut', 'review-shortcut')]
    [string]$Target = 'doctor',
    [string]$Url,
    [string]$Video
)
# 'Continue': native tools (uv, winget) write progress to stderr; we check $LASTEXITCODE instead.
$ErrorActionPreference = 'Continue'
Set-Location $PSScriptRoot

function Invoke-Checked([scriptblock]$Block) {
    & $Block
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}

switch ($Target) {
    'setup' {
        Invoke-Checked { uv sync }
        # GPU workers: separate envs (WhisperX and Chatterbox pin incompatible torch versions)
        Invoke-Checked { uv sync --project workers/asr }
        Invoke-Checked { uv sync --project workers/tts }
        Invoke-Checked { npm install --no-fund --no-audit }
        & .\node_modules\.bin\hyperframes.cmd telemetry disable | Out-Null
        if (-not (Test-Path .claude\skills\hyperframes)) {
            New-Item -ItemType Directory -Force .claude\skills | Out-Null
            Copy-Item -Recurse node_modules\hyperframes\dist\skills\* .claude\skills\
        }
        if (-not (Get-Command deno -ErrorAction SilentlyContinue)) {
            Invoke-Checked { winget install --id DenoLand.Deno -e --accept-source-agreements --accept-package-agreements }
        }
        if (-not (Test-Path .env)) {
            Copy-Item .env.example .env
            # chmod 600 equivalent: only the current user can read .env
            icacls .env /inheritance:r /grant:r "$($env:USERNAME):(R,W)" | Out-Null
            Write-Host 'Created .env from .env.example (restricted to your user). Fill in the tokens.'
        }
    }
    'doctor' { Invoke-Checked { uv run python -m pipeline doctor } }
    'run' {
        if (-not $Url) { throw 'usage: .\make.ps1 run -Url <youtube_url>' }
        Invoke-Checked { uv run python -m pipeline run --url $Url }
    }
    'review' {
        if (-not $Video) { throw 'usage: .\make.ps1 review -Video <video_id>' }
        Invoke-Checked { uv run python -m pipeline review --video $Video }
    }
    'test' { Invoke-Checked { uv run python -m pytest } }  # not `uv run pytest`: SAC blocks the pytest.exe launcher (2026-12-28)
    'update-ytdlp' {
        $now = (Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ')
        # pyproject pins yt-dlp exactly, so move the pin to the newest release first (yt-dlp is exempt from the cooldown)
        $latest = (Invoke-RestMethod 'https://pypi.org/pypi/yt-dlp/json').info.version
        $py = Join-Path $PSScriptRoot 'pyproject.toml'
        $text = [IO.File]::ReadAllText($py) -replace 'yt-dlp\[default\]==[0-9.]+', "yt-dlp[default]==$latest"
        [IO.File]::WriteAllText($py, $text, (New-Object Text.UTF8Encoding $false))
        Write-Host "yt-dlp pinned to $latest"
        Invoke-Checked { uv lock --upgrade-package yt-dlp --exclude-newer-package "yt-dlp=$now" }
        Invoke-Checked { uv sync }
    }
    'cleanup' { Invoke-Checked { uv run python -m pipeline cleanup } }
    'autostart' {
        # Shorts Studio starts at Windows sign-in (server in the background + the app window) and has a Desktop shortcut.
        # Both run the windowless Python of this project: no console window. Undo: .\make.ps1 autostart-off
        $pyw = Join-Path $PSScriptRoot '.venv\Scripts\pythonw.exe'
        if (-not (Test-Path $pyw)) { throw "missing $pyw (run .\make.ps1 setup first)" }
        $shell = New-Object -ComObject WScript.Shell
        $startup = [Environment]::GetFolderPath('Startup')
        $desktop = [Environment]::GetFolderPath('Desktop')
        foreach ($lnk in @((Join-Path $startup 'Shorts Studio.lnk'), (Join-Path $desktop 'Shorts Studio.lnk'))) {
            $s = $shell.CreateShortcut($lnk)
            $s.TargetPath = $pyw
            $s.Arguments = '-m pipeline app'
            $s.WorkingDirectory = $PSScriptRoot
            $s.IconLocation = (Join-Path $PSScriptRoot 'assets\app\shorts_studio.ico') + ',0'
            $s.Description = 'Shorts Studio: paste a YouTube link, get a short'
            $s.Save()
            Write-Host "shortcut: $lnk"
        }
    }
    'calendar-shortcut' {
        # OWNER 2026-12-02: "Content Calendar" desktop app (named "Alfa Studio" since 2026-12-09) = Postiz (C:\postiz) in its own window, started on demand.
        $pyw = Join-Path $PSScriptRoot '.venv\Scripts\pythonw.exe'
        if (-not (Test-Path $pyw)) { throw "missing $pyw (run .\make.ps1 setup first)" }
        $lnk = Join-Path ([Environment]::GetFolderPath('Desktop')) 'Alfa Studio.lnk'
        $s = (New-Object -ComObject WScript.Shell).CreateShortcut($lnk)
        $s.TargetPath = $pyw
        $s.Arguments = '-m pipeline calendar-app'
        $s.WorkingDirectory = $PSScriptRoot
        $s.IconLocation = (Join-Path $PSScriptRoot 'assets\app\content_calendar.ico') + ',0'
        $s.Description = 'Alfa Studio: make videos, approve them and plan posts (drafts only, nothing is posted by itself)'
        $s.Save()
        Write-Host "shortcut: $lnk"
    }
    'review-shortcut' {
        # OWNER 2026-12-04: "Review Shorts" desktop app = the supervisor's Review screen (/review) in its own window.
        $pyw = Join-Path $PSScriptRoot '.venv\Scripts\pythonw.exe'
        if (-not (Test-Path $pyw)) { throw "missing $pyw (run .\make.ps1 setup first)" }
        $lnk = Join-Path ([Environment]::GetFolderPath('Desktop')) 'Review Shorts.lnk'
        $s = (New-Object -ComObject WScript.Shell).CreateShortcut($lnk)
        $s.TargetPath = $pyw
        $s.Arguments = '-m pipeline review-app'
        $s.WorkingDirectory = $PSScriptRoot
        $s.IconLocation = (Join-Path $PSScriptRoot 'assets\app\shorts_studio.ico') + ',0'
        $s.Description = 'Review Shorts: watch each finished short and approve it, ask for changes or reject it'
        $s.Save()
        Write-Host "shortcut: $lnk"
    }
    'autostart-off' {
        $lnk = Join-Path ([Environment]::GetFolderPath('Startup')) 'Shorts Studio.lnk'
        if (Test-Path $lnk) { Remove-Item $lnk; Write-Host "removed $lnk (the Desktop shortcut stays)" } else { Write-Host 'autostart was not on' }
    }
}
