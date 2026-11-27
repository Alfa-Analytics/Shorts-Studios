"""`python -m pipeline doctor`: verify every external dependency and print one table.

Status levels:
  PASS  ok
  WARN  works, but something needs attention (old yt-dlp, missing cookies, ...)
  FAIL  a full run will fail until this is fixed
  TODO  belongs to a stage that is not built yet
"""

from __future__ import annotations

import os
import platform
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from rich.console import Console
from rich.table import Table

from pipeline import ROOT
from pipeline.config import Config
from pipeline.tools import worker_python


@dataclass
class Check:
    name: str
    status: str
    detail: str


def _run(cmd: list[str], timeout: int = 60) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)


def _which(*names: str) -> str | None:
    from pipeline.tools import find_exe

    return find_exe(*names)


def check_platform() -> Check:
    return Check("platform", "PASS", f"{platform.system()} {platform.release()} ({platform.version()}), Python {sys.version.split()[0]}")


def check_gpus(cfg: Config) -> Check:
    smi = _which("nvidia-smi")
    if not smi:
        return Check("nvidia-smi", "FAIL", "nvidia-smi not found")
    try:
        q = _run([smi, "--query-gpu=index,name,memory.total,memory.free,driver_version", "--format=csv,noheader,nounits"])
        head = _run([smi])
    except (OSError, subprocess.TimeoutExpired) as e:
        return Check("nvidia-smi", "FAIL", str(e))
    if q.returncode != 0:
        return Check("nvidia-smi", "FAIL", q.stderr.strip()[:200])
    cuda = re.search(r"CUDA (?:UMD )?Version:\s*([\d.]+)", head.stdout)
    gpus = [line.split(", ") for line in q.stdout.strip().splitlines()]
    lines = [f"GPU {i}: {n}, {int(t) / 1024:.0f} GB total, {int(f) / 1024:.1f} GB free" for i, n, t, f, _ in gpus]
    lines.append(f"driver {gpus[0][4]}, CUDA {cuda.group(1) if cuda else '?'}")
    wanted = {cfg.gpus.transcribe, cfg.gpus.voice, cfg.gpus.voice_transcribe}
    missing = sorted(w for w in wanted if w >= len(gpus))
    if missing:
        return Check("nvidia-smi", "FAIL", "; ".join(lines) + f"; config.gpus refers to missing GPU(s) {missing}")
    return Check("nvidia-smi", "PASS", "; ".join(lines))


WORKERS = {"asr": "faster_whisper", "tts": "chatterbox.tts", "qwen_tts": "qwen_tts"}  # worker env -> module that must import


def check_worker(name: str) -> Check:
    """Each GPU tool lives in its own env (they pin incompatible torch versions)."""
    py = worker_python(name)
    label = f"worker {name} ({WORKERS[name]})"
    if not py.exists():
        return Check(label, "FAIL", f"env missing: uv sync --project workers/{name}")
    code = (
        "import torch, importlib; importlib.import_module(%r); "
        "print(torch.__version__, torch.version.cuda, torch.cuda.is_available(), torch.cuda.device_count())"
    ) % WORKERS[name]
    try:
        out = _run([str(py), "-c", code], timeout=180)
    except subprocess.TimeoutExpired:
        return Check(label, "FAIL", "import timed out")
    if out.returncode != 0:
        return Check(label, "FAIL", (out.stderr.strip().splitlines() or ["?"])[-1][:200])
    ver, cuda, avail, count = out.stdout.strip().splitlines()[-1].split()
    ok = avail == "True"
    return Check(label, "PASS" if ok else "FAIL", f"torch {ver}, CUDA {cuda}, sees {count} GPU(s)" + ("" if ok else " - CUDA NOT AVAILABLE"))


def check_binary(name: str, args: list[str], *, needed_for: str, fail: bool = True) -> Check:
    exe = _which(name)
    if not exe:
        return Check(name, "FAIL" if fail else "WARN", f"not on PATH (needed for {needed_for})")
    try:
        out = _run([exe, *args])
        first = (out.stdout or out.stderr).strip().splitlines()[0]
    except (OSError, subprocess.TimeoutExpired, IndexError) as e:
        return Check(name, "FAIL", f"{exe}: {e}")
    return Check(name, "PASS", first[:120])


def check_ytdlp() -> Check:
    try:
        from yt_dlp.version import __version__ as v
    except ImportError:
        return Check("yt-dlp", "FAIL", "python package yt-dlp not installed (uv sync)")
    m = re.match(r"(\d{4})\.(\d{2})\.(\d{2})", v)
    if not m:
        return Check("yt-dlp", "WARN", f"version {v} (could not parse its date)")
    age = (date.today() - date(int(m[1]), int(m[2]), int(m[3]))).days
    if age > 30:
        return Check("yt-dlp", "WARN", f"version {v} is {age} days old; YouTube breaks old versions. Run: make update-ytdlp")
    return Check("yt-dlp", "PASS", f"version {v} ({age} days old)")


def check_env(cfg: Config) -> list[Check]:
    checks = []
    env_file = ROOT / ".env"
    checks.append(Check(".env", "PASS" if env_file.exists() else "WARN", str(env_file) if env_file.exists() else "missing; copy .env.example to .env"))
    needs_hf = cfg.transcribe.source == "whisper" and cfg.transcribe.diarize
    if os.environ.get("HF_TOKEN"):
        checks.append(Check("HF_TOKEN", "PASS", "set"))
    else:
        checks.append(Check("HF_TOKEN", "FAIL" if needs_hf else "WARN", "not set (pyannote diarization in stage 02 needs it; accept the model terms on Hugging Face)"))
    cookies = cfg.path(cfg.ingest.cookies_file)
    checks.append(
        Check("youtube cookies", "PASS" if cookies.exists() else "WARN",
              str(cookies) if cookies.exists() else f"{cookies} missing; YouTube may bot-check downloads. Export Netscape-format cookies there.")
    )  # fmt: skip
    if cfg.assets.broll == "pexels" and not os.environ.get("PEXELS_API_KEY"):
        checks.append(Check("PEXELS_API_KEY", "FAIL", "assets.broll is pexels but the key is not set"))
    return checks


def check_disk(cfg: Config) -> Check:
    target = cfg.runs_path if cfg.runs_path.exists() else ROOT
    free_gb = shutil.disk_usage(target).free / 1024**3
    return Check("disk", "PASS" if free_gb > 20 else "FAIL", f"{free_gb:.0f} GB free at {target.anchor or target} (need > 20 GB)")


def check_claude(cfg: Config, *, call: bool = True) -> Check:
    from pipeline.llm import ClaudeBackend, LLMError, find_claude_exe

    exe = find_claude_exe()
    if not exe:
        return Check("claude CLI", "FAIL", "not on PATH (npm i -g @anthropic-ai/claude-code)")
    auth = (
        "CLAUDE_CODE_OAUTH_TOKEN" if os.environ.get("CLAUDE_CODE_OAUTH_TOKEN")
        else "ANTHROPIC_API_KEY" if os.environ.get("ANTHROPIC_API_KEY")
        else "interactive login (no token in .env; run `claude setup-token` before unattended use)"
    )  # fmt: skip
    if not call:
        return Check("claude CLI", "PASS", f"{exe}; auth: {auth} (call skipped)")
    try:
        reply = ClaudeBackend(cfg.llm.claude).raw("You are a health check.", "reply with OK")
    except LLMError as e:
        return Check("claude CLI", "FAIL", f"{exe}; auth: {auth}; {e}")
    ok = reply.text.strip().upper().startswith("OK")
    cost = f", cost ${reply.cost_usd:.4f}" if reply.cost_usd is not None else ""
    return Check("claude CLI", "PASS" if ok else "FAIL", f"model {cfg.llm.claude.model} replied {reply.text.strip()[:40]!r}{cost}; auth: {auth}")


def check_node_hyperframes() -> list[Check]:
    node = _which("node")
    if not node:
        return [Check("node", "FAIL", "Node 22+ not on PATH (needed for HyperFrames)")]
    v = _run([node, "--version"]).stdout.strip()
    major = int(re.match(r"v(\d+)", v).group(1)) if re.match(r"v(\d+)", v) else 0
    checks = [Check("node", "PASS" if major >= 22 else "FAIL", f"{v} (need 22+)")]
    hf = hyperframes_bin()
    if not hf:
        checks.append(Check("hyperframes", "FAIL", "not installed: npm install (repo root)"))
        return checks
    try:
        out = _run([hf, "doctor"], timeout=180)
    except (OSError, subprocess.TimeoutExpired) as e:
        checks.append(Check("hyperframes", "FAIL", str(e)))
        return checks
    lines = [ln.strip() for ln in (out.stdout + out.stderr).splitlines()]
    version = next((ln.split(None, 2)[-1] for ln in lines if ln.startswith("✓ Version")), "?")
    chrome = next((ln.split(None, 2)[-1] for ln in lines if ln.startswith("✓ Chrome")), None)
    # whisper-cpp / Kokoro / MusicGen are HyperFrames' own optional tools; we use WhisperX/Chatterbox instead.
    # A "newer version available" ✗ is expected: we pin an older release on purpose (14-day cooldown).
    required_fail = [ln for ln in lines if ln.startswith("✗") and "optional" not in ln and "available" not in ln]
    version = version if version != "?" else next((ln.split(None, 2)[-1] for ln in lines if "Version" in ln), "?")
    if required_fail or not chrome:
        checks.append(Check("hyperframes", "FAIL", "; ".join(required_fail) or "headless Chrome not found"))
    else:
        checks.append(Check("hyperframes", "PASS", f"{version}; Chrome: {chrome}"))
    return checks


def hyperframes_bin() -> str | None:
    local = ROOT / "node_modules" / ".bin"
    for name in ("hyperframes.cmd", "hyperframes"):
        if (local / name).exists():
            return str(local / name)
    return None


def check_voice(cfg: Config) -> list[Check]:
    checks = []
    sample = cfg.path(cfg.voice.sample)
    checks.append(Check("voice sample", "PASS" if sample.exists() else "WARN",
                        str(sample) if sample.exists() else f"{sample} missing (needed by stage 06; 10-30 s of clean speech)"))  # fmt: skip
    return checks


def run_doctor(cfg: Config, *, call_claude: bool = True) -> int:
    checks: list[Check] = [
        check_platform(),
        check_gpus(cfg),
        check_worker("asr"),
        check_worker("qwen_tts" if cfg.voice.engine == "qwen" else "tts"),
        check_binary("ffmpeg", ["-version"], needed_for="audio extraction and mixing"),
        check_binary("ffprobe", ["-version"], needed_for="render verification"),
        check_binary("deno", ["--version"], needed_for="yt-dlp's YouTube JS challenges"),
        check_ytdlp(),
        *check_env(cfg),
        check_disk(cfg),
        check_claude(cfg, call=call_claude),
        *check_node_hyperframes(),
        *check_voice(cfg),
    ]
    table = Table(title="pipeline doctor", show_lines=False)
    table.add_column("check")
    table.add_column("status")
    table.add_column("detail", overflow="fold")
    colors = {"PASS": "green", "WARN": "yellow", "FAIL": "red", "TODO": "cyan"}
    for c in checks:
        table.add_row(c.name, f"[{colors[c.status]}]{c.status}[/]", c.detail)
    Console().print(table)
    fails = [c.name for c in checks if c.status == "FAIL"]
    if fails:
        Console().print(f"[red]{len(fails)} check(s) failed:[/] {', '.join(fails)}")
    return 1 if fails else 0
