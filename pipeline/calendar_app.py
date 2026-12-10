"""The "Content Calendar" desktop app (OWNER 2026-12-02): the owner's Postiz calendar in its own window, like Shorts
Studio. The Desktop shortcut runs `pythonw -m pipeline calendar-app`:

1. Postiz answers -> open the window on its calendar at once.
2. Otherwise open the window on a small "starting" page (it pings Postiz and switches to the calendar when it is up),
   then start Docker Desktop if its engine is not running and `docker compose up -d` in `social.postiz_dir`.

The window is an Edge --app window with its own profile (<postiz_dir>/edge-profile), so the Postiz login is kept and
it is independent of the owner's normal Edge. Nothing here ever stops Docker or any container.
"""

from __future__ import annotations

import subprocess
import time
import urllib.request
from pathlib import Path
from typing import Callable

from pipeline import ROOT

DOCKER_DESKTOP = Path(r"C:\Program Files\Docker\Docker\Docker Desktop.exe")
APP_RUNS = "runs_app"
START_PAGE = "calendar_starting.html"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def up(url: str, opener: Callable = urllib.request.urlopen) -> bool:
    try:
        with opener(url.rstrip("/") + "/api/", timeout=3) as r:
            return r.status < 500
    except OSError:
        return False


def docker_running(run: Callable = subprocess.run) -> bool:
    try:
        return run(["docker", "info"], capture_output=True, timeout=20, creationflags=NO_WINDOW).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def start_page(url: str, root: Path = ROOT, web: str = "") -> Path:
    """A page that waits for Postiz (an <img> ping of its favicon at url needs no CORS) and then opens the calendar at
    web (its tailnet address) or url."""
    target = (web or url).rstrip("/") + "/launches"
    page = root / APP_RUNS / START_PAGE
    page.parent.mkdir(parents=True, exist_ok=True)
    page.write_text(f"""<!doctype html><html><head><meta charset="utf-8"><title>Alfa Studio</title>
<style>html,body{{margin:0;height:100%;background:#101114;color:#e9eaee;font:15px/1.5 "Segoe UI",system-ui,sans-serif}}
body{{display:flex;align-items:center;justify-content:center;text-align:center}}
.s{{width:34px;height:34px;border:3px solid #2b2f38;border-top-color:#ff8a1f;border-radius:50%;margin:0 auto 18px;animation:r 1s linear infinite}}
@keyframes r{{to{{transform:rotate(360deg)}}}} p{{color:#9aa0ab;max-width:460px;margin:8px auto}} b{{font-size:18px}}</style></head>
<body><div><div class="s"></div><b>Starting Alfa Studio…</b>
<p id="m">Starting Docker and Postiz. After a restart of the PC this takes about 1-2 minutes.</p></div>
<script>
const t0 = Date.now();
function ping() {{
  const i = new Image();
  i.onload = () => location.replace({target!r});
  i.onerror = () => {{
    if (Date.now() - t0 > 240000) document.getElementById("m").textContent =
      "Postiz is still not answering. Open Docker Desktop and check that the postiz containers are running, then close and reopen this window.";
    setTimeout(ping, 2000);
  }};
  i.src = {url.rstrip("/") + "/favicon.ico"!r} + "?t=" + Date.now();
}}
ping();
</script></body></html>""", encoding="utf-8")  # fmt: skip
    return page


def open_window(url: str, profile: Path, edge: list[Path] | None = None, popen: Callable = subprocess.Popen) -> bool:
    from pipeline.app import EDGE

    exe = next((e for e in (edge or EDGE) if e.exists()), None)
    if not exe:
        return False
    popen([str(exe), f"--app={url}", "--window-size=1500,1000", f"--user-data-dir={profile}", "--no-first-run",
           "--no-default-browser-check"])  # fmt: skip
    return True


def ensure_studio_server() -> None:
    """Postiz's Agent talks to the Qwen gate inside the Shorts Studio server: start that server (no window) if it is off."""
    from pipeline.app import launch as studio_launch
    from pipeline.app import server_up

    if not server_up(8765):
        studio_launch(8765, window=False)


def launch(cfg, *, opener: Callable = urllib.request.urlopen, run: Callable = subprocess.run, popen: Callable = subprocess.Popen,
           root: Path = ROOT, sleep: Callable = time.sleep, docker_exe: Path = DOCKER_DESKTOP,
           gate: Callable = ensure_studio_server) -> str:  # fmt: skip
    """Open the calendar window, starting Docker Desktop + Postiz first when needed. Returns what it did."""
    try:
        gate()
    except OSError:
        pass  # the calendar still opens; only the Agent would be unavailable
    url, pdir = cfg.social.postiz_url, Path(cfg.social.postiz_dir)
    profile = pdir / "edge-profile"
    web = getattr(cfg.social, "postiz_web_url", "") or url  # OWNER 2026-12-04: Postiz is opened at its tailnet address
    if up(url, opener):
        open_window(web.rstrip("/") + "/launches", profile, popen=popen)
        return "open"
    open_window(start_page(url, root, web).as_uri(), profile, popen=popen)
    if not docker_running(run):
        if not docker_exe.exists():
            return "no-docker"
        popen([str(docker_exe)])
        for _ in range(90):  # up to 3 min for the engine
            sleep(2)
            if docker_running(run):
                break
        else:
            return "docker-slow"
    if (pdir / "docker-compose.yaml").exists():
        run(["docker", "compose", "up", "-d"], cwd=str(pdir), capture_output=True, timeout=300, creationflags=NO_WINDOW)
    return "started"


REVIEW_URL = "http://127.0.0.1:8765/review"


def review_app(*, root: Path = ROOT, popen: Callable = subprocess.Popen, gate: Callable = ensure_studio_server) -> bool:
    """OWNER 2026-12-04: the supervisor's "Review Shorts" window (Desktop shortcut `make.ps1 review-shortcut`): starts
    the Shorts Studio server (no window) if it is off, then opens /review in its own Edge --app window. On this PC only."""
    gate()
    return open_window(REVIEW_URL, root / APP_RUNS / "review-profile", popen=popen)
