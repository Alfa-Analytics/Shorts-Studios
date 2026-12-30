"""Shorts Studio: a small desktop app for the pipeline. Paste a YouTube URL, get ONE short, watch it.

`python -m pipeline app` starts the local server in the background if it is not running yet (127.0.0.1 only, Python
stdlib, no new dependencies) and opens it in an Edge "app mode" window (its own window, no tabs or address bar).
`python -m pipeline app --no-window` is the server itself. `make.ps1 autostart` makes Windows start it at sign-in
(a shortcut in the Startup folder; delete it to stop) and puts a Shorts Studio shortcut on the Desktop. The app:
  - runs `python -m pipeline run --url <url>` with a generated config: the current config.yaml, except
    select.shorts_per_video 3 with select.auto_count (Claude decides 1-3) and runs_dir runs_app/ (so it never touches the shorts in runs/)
  - follows runs_app/<video_id>/pipeline.log for the live step, pictures done and an estimated time left
  - copies the finished short to Downloads/Shorts/ and plays it in a 1080x1920 player.
One job at a time; it refuses to start while another pipeline run is going (the GPU is shared).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import types
import time
from collections import deque
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import yaml

from pipeline import ROOT

APP_RUNS = "runs_app"
SHORTS_DIR = Path.home() / "Downloads" / "Shorts"
APPROVED_DIR = Path.home() / "Desktop" / "Finalized Shorts"  # OWNER 2026-11-28: every new short goes here too
PROJECTS_DIR = Path.home() / "Desktop" / "LinkedIn Project Shorts"  # OWNER 2026-11-30: LinkedIn project shorts go here instead
LESSONS_DIR = Path.home() / "Desktop" / "Educational Shorts"  # OWNER 2026-12-04: the "Explain a topic" tab's shorts
SELF_DIR = Path.home() / "Desktop" / "Self-Explained Shorts"  # OWNER 2026-12-11: the "Self-explanatory videos" tab's shorts
UI_FILE = Path(__file__).with_name("app_ui.html")
EDGE = [Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"), Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe")]

STAGES = [("01", "Download"), ("02", "Transcribe"), ("03", "Find moments"), ("04", "Pick the short"), ("05", "Write script"),
          ("06", "Voice"), ("07", "Design + pictures"), ("08", "Render video"), ("09", "Finish")]  # fmt: skip
# Expected seconds per stage (Claude + Qwen Lightning on one GPU, no review rounds). 05-09 measured 2026-11-20 on the
# Sanders short (20 scenes, 20 Qwen pictures), with art direction and storyboard at one Claude try each.
EXPECTED = {"01": 30, "02": 95, "03": 120, "04": 1, "05": 40, "06": 75, "07": 860, "08": 55, "09": 1}
PICTURE_S, BUILD_S = 27.5, 25  # one Qwen picture on one GPU; grading + build + caption sync after the pictures
TRANSCRIBE_RATE = 0.014  # WhisperX large-v3, no alignment/speakers (OWNER 2026-11-19): ~75 s for an 89-min podcast


def transcribe_seconds(duration_s: float | None) -> float:
    return max(40.0, 20 + TRANSCRIBE_RATE * duration_s) if duration_s else EXPECTED["02"]


EXPECTED_EDIT = {"07": 120, "08": 75, "09": 1}
# video.template house (the motion explainer): design ~1.5 min, Claude's drawings ~1.5 min, briefs + 2-5 Qwen pictures
# ~2.5 min, build; its render is short (estimated from s02-s07, 2026-11-18)
EXPECTED_HOUSE = {"07": 360, "08": 50}
STYLE_NAMES = {"house": "motion explainer (plain background, Claude drawings + Qwen pictures)", "studio": "studio (full-screen 3D scenes)"}
# OWNER 2026-12-30 ("i liked the videos u have to attach them with the shorts studio"): the 2D / 3D stage as a Format of
# Make a short + Explain a topic. The pick is a config of its own for that job; config.yaml keeps the default look.
STAGE_FORMATS = {
    "cutout": {"name": "2D cut-outs", "about": "Paper cut-out objects and a phone or laptop that move with every word, on a plain soft background", "objects3d": "flat"},
    "objects3d": {"name": "3D objects", "about": "The same story with real 3D objects, light and shadows", "objects3d": "3d"},
}
EXPECTED_STAGE = {"06": 95, "07": 620, "08": 630}  # measured on 3 shorts, 2026-12-30 (08 = render + review + fix round)
_tpl_cache: dict = {}


def template() -> str:
    """video.template of config.yaml (re-read when the file changes)."""
    f = ROOT / "config.yaml"
    try:
        m = f.stat().st_mtime
        if _tpl_cache.get("m") != m:
            _tpl_cache.update(m=m, t=(yaml.safe_load(f.read_text(encoding="utf-8")).get("video") or {}).get("template", "studio"))
        return _tpl_cache["t"]
    except (OSError, AttributeError, yaml.YAMLError):
        return "studio"


def expected(fmt: str = "") -> dict:
    if fmt in STAGE_FORMATS:
        return {**EXPECTED, **EXPECTED_STAGE}
    return {**EXPECTED, **(EXPECTED_HOUSE if template() == "house" else {})}  # re-render after manual edits: pictures come from the library, new ones are counted


def eta_seconds(stages: dict, current: str | None, in_stage_s: float, duration_s: float | None = None,
                pictures: tuple[int, int] | None = None, stage_ids: list[str] | None = None, edit: bool = False,
                shorts: int = 1, fmt: str = "") -> float:  # fmt: skip
    """Seconds left: the current stage's expected rest (pictures counted exactly once known) + every later stage.
    edit=True: a re-render with manual edits (pictures mostly from the library)."""
    exp = {**expected(fmt), "02": transcribe_seconds(duration_s), **(EXPECTED_EDIT if edit else {})}
    exp = {k: v * (shorts if k in PER_SHORT_STAGES else 1) for k, v in exp.items()}
    left = 0.0
    for sid, _ in STAGES:
        if stage_ids and sid not in stage_ids:
            continue
        st = stages.get(sid, {}).get("state")
        if st in ("done", "cached"):
            continue
        if sid == current:
            if sid == "07" and pictures and pictures[0]:
                total, done = pictures
                left += (total - done) * PICTURE_S + BUILD_S + (shorts - 1) * exp[sid] / max(1, shorts)
            else:
                left += max(exp[sid] * 0.1, exp[sid] - in_stage_s)  # never claim a running stage is already over
        else:
            left += exp[sid]
    return left


def youtube_url(url: str) -> str | None:
    """The video id if `url` is an http(s) YouTube link, else None."""
    from pipeline.runner import video_id_from_url

    u = (url or "").strip()
    if not re.match(r"^https?://", u) or not re.search(r"(youtube\.com|youtu\.be)/", u):
        return None
    try:
        return video_id_from_url(u)
    except Exception:  # noqa: BLE001
        return None


SETTINGS = "app_settings.json"
PARTS = [  # (part, name in the app, what it does, needs a model that sees images)
    ("analyze", "Analysis", "Reads the transcript: summary, topics, which shorts to make", False),
    ("script", "Scripts", "Writes each short's script and its alternative openings", False),
    ("design", "Video design", "Plans the scenes, layouts and look of each short", False),
    ("drawing", "Drawings", "Draws the icons, maps and diagrams (SVG)", False),
    ("picture", "Picture descriptions", "Describes each picture that Qwen-Image then paints", False),
    ("photo", "Guest photo pick", "Looks at video frames and picks the guest's photo", True),
    ("reddit", "Reddit posts", "Alfa Studio's Reddit screen: turns your engineering notes into a screen-recording script + Reddit post, under the Reddit rules, and picks the Latest news topics", False),
]


def app_settings() -> dict:
    f = ROOT / APP_RUNS / SETTINGS
    try:
        return json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
    except ValueError:
        return {}


def models_view() -> dict:
    """The Models tab: which model does each part, and what LM Studio offers (looking never loads anything)."""
    from pipeline import llm
    from pipeline.config import load_config

    cfg = load_config(app_config())
    lm = [m for m in llm.lmstudio_models(cfg.llm.local.base_url) if m.get("type") in ("llm", "vlm")]
    return {"parts": [{"part": p, "name": n, "what": w, "vision": v, "engine": cfg.llm.engine_for(p)} for p, n, w, v in PARTS],
            "lmstudio": {"running": bool(lm) or bool(llm.lmstudio_models(cfg.llm.local.base_url)), "url": cfg.llm.local.base_url,
                         "models": [{"id": m["id"], "loaded": m.get("state") == "loaded", "vision": m.get("type") == "vlm",
                                     "quant": m.get("quantization"), "arch": m.get("arch")} for m in lm]},
            "codex": codex_view(cfg), "pictures_by": app_settings().get("pictures_by", "qwen"),
            "thinking": bool(app_settings().get("local_thinking", False))}  # fmt: skip


_CODEX_CACHE: dict = {}


def codex_view(cfg) -> dict:
    """Is Codex installed and signed in (checked at most once a minute; `codex login status` sends nothing)."""
    from pipeline import llm

    now = time.time()
    if _CODEX_CACHE.get("at", 0) > now - 300:
        return _CODEX_CACHE["view"]
    exe = llm.find_codex_exe(cfg.llm.codex.exe)
    signed = llm.codex_signed_in(exe)
    view = {"installed": bool(exe), "signed_in": signed, "model": cfg.llm.codex.model or "Codex default",
            "models": llm.codex_models(exe) if signed else []}  # fmt: skip
    _CODEX_CACHE.update(at=now, view=view)
    return view


def save_models(engines: dict, thinking: bool | None = None, pictures_by: str | None = None) -> dict:
    """The owner's choice per part ("claude" or "local:<LM Studio model id>"), checked by the config loader."""
    from pipeline.config import load_config

    valid = {p for p, *_ in PARTS}
    st = app_settings()
    new = {**st.get("engines", {}), **{p: str(e).strip() for p, e in (engines or {}).items() if p in valid}}
    trial = {**st, "engines": new, **({} if thinking is None else {"local_thinking": bool(thinking)}),
             **({} if pictures_by is None else {"pictures_by": str(pictures_by).strip() or "qwen"})}
    f = ROOT / APP_RUNS / SETTINGS
    f.parent.mkdir(parents=True, exist_ok=True)
    old = f.read_text(encoding="utf-8") if f.exists() else None
    f.write_text(json.dumps(trial, indent=1), encoding="utf-8")
    try:
        load_config(app_config())  # an unknown model name is refused here
    except Exception:
        if old is None:
            f.unlink(missing_ok=True)
        else:
            f.write_text(old, encoding="utf-8")
        raise ValueError("that model choice is not valid")
    return models_view()


def agent_view(job_running: bool = False) -> dict:
    """The Calendar tab's Agent line: which model answers Postiz's Agent, can it answer now, and the other choices."""
    from pipeline import agent_llm, qwen_gate
    from pipeline.config import load_config

    cfg = load_config(app_config())
    view = qwen_gate.check(cfg, job_running=job_running)
    cx = codex_view(cfg)
    choices = [{"id": "qwen", "name": "Qwen 3.8 (LM Studio, on this PC)"}, {"id": "claude", "name": "Claude Opus"},
               {"id": "claude:sonnet", "name": "Claude Sonnet"},
               {"id": "codex", "name": "Codex (its default model)" + ("" if cx.get("signed_in") else ": not signed in")}]  # fmt: skip
    choices += [{"id": "codex:" + m["id"], "name": "Codex: " + m["name"]} for m in cx.get("models", [])]
    eng = cfg.social.agent_engine
    if eng not in {c["id"] for c in choices}:
        choices.append({"id": eng, "name": agent_llm.label(eng)})
    return {**view, "engine": eng, "label": agent_llm.label(eng), "choices": choices}


def save_agent_engine(engine: str, job_running: bool = False) -> dict:
    """The owner's pick for the Agent's model (checked by the config loader before it is kept)."""
    from pipeline.config import SocialCfg

    SocialCfg(agent_engine=str(engine))  # raises on a bad value
    st = app_settings()
    st["agent_engine"] = str(engine).strip()
    f = ROOT / APP_RUNS / SETTINGS
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(st, indent=1), encoding="utf-8")
    return agent_view(job_running)


JOB_PARTS = {"analyze": ["analyze"], "script": ["script"], "video": ["design", "drawing", "picture", "photo"],
             "all": ["script", "design", "drawing", "picture", "photo"], "reddit": ["reddit"]}


def local_model_problem(step: str) -> str | None:
    """Before a job: every LM Studio model it will use must be in LM Studio (it is loaded when the job needs it)."""
    from pipeline import llm
    from pipeline.config import load_config
    from pipeline.errors import PipelineError

    try:
        cfg = load_config(app_config())
    except (PipelineError, OSError, ValueError):
        return None  # a broken config fails the job itself, with its own message
    if any(cfg.llm.engine_for(p).startswith("codex") for p in JOB_PARTS.get(step, [])):
        _CODEX_CACHE.clear()
        cv = codex_view(cfg)
        if not cv["installed"]:
            return "Codex is not installed on this PC. Pick another model in the Models tab."
        if not cv["signed_in"]:
            return "Codex is not signed in: open the ChatGPT panel in VS Code and sign in (or run `codex login`), then try again."
    wanted = {cfg.llm.engine_for(p).partition(":")[2] or cfg.llm.local.model for p in JOB_PARTS.get(step, []) if cfg.llm.engine_for(p).startswith("local")}
    if not wanted:
        return None
    models = {m["id"]: m.get("state") for m in llm.lmstudio_models(cfg.llm.local.base_url)}
    if not models:
        return "LM Studio is not answering at " + cfg.llm.local.base_url + ". Start it (or switch those parts to Claude in the Models tab)."
    missing = sorted(m for m in wanted if m not in models)
    if missing:
        return f"LM Studio has no model {', '.join(missing)} any more. Pick another model in the Models tab."
    off = sorted(m for m in wanted if models.get(m) != "loaded")
    if off and not cfg.llm.local.auto_load:
        return f"Load {', '.join(off)} in LM Studio first (auto-load is off), or pick another model in the Models tab."
    if off:  # OWNER 2026-12-07: picking it turns it on: the job loads it when it needs it (pipeline/lmturn.py)
        from pipeline import lmturn

        if not lmturn.lms_exe():
            return "LM Studio's `lms` command is missing, so the app can't turn the model on: load it in LM Studio by hand."
    return None


def app_config(fmt: str = "") -> Path:
    """config.yaml with the app's overrides, validated by the normal loader. fmt: a STAGE_FORMATS look for one job, in a
    file of its own (so the other jobs and the calendar never read it)."""
    from pipeline.config import load_config

    data = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8")) or {}
    data["runs_dir"] = APP_RUNS
    data.setdefault("select", {})
    data["select"]["shorts_per_video"] = APP_MAX_SHORTS  # Claude decides how many (1..3): one per strong topic
    data["select"]["auto_count"] = True
    data["select"]["extra_moments"] = []
    st = app_settings()
    data.setdefault("llm", {}).update({f"{p}_engine": e for p, e in st.get("engines", {}).items()})
    if st.get("agent_engine"):  # the Postiz Agent's model, picked in the Calendar tab or with @claude / @codex / @qwen
        data.setdefault("social", {})["agent_engine"] = st["agent_engine"]
    by = st.get("pictures_by", "qwen")  # "qwen" = Qwen-Image paints them; a model id = that model draws them (no GPU)
    if by != "qwen":
        data.setdefault("house", {})["pictures"] = "claude"
        data["llm"]["picture_engine"] = by
    data["llm"].setdefault("local", {})["thinking"] = bool(st.get("local_thinking", False))  # thinking off: 2026-11-16 test
    if fmt in STAGE_FORMATS:
        data.setdefault("video", {}).update(template="studio", fps=60)
        data.setdefault("studio", {}).update(motion="stage3d", captions="top2", background3d="simple", review_rounds=1,
                                             objects3d=STAGE_FORMATS[fmt]["objects3d"])  # fmt: skip
    out = ROOT / APP_RUNS / (f"app_config.{fmt}.yaml" if fmt in STAGE_FORMATS else "app_config.yaml")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("# written by pipeline/app.py from config.yaml: one short per URL, runs in runs_app/\n" + yaml.safe_dump(data, sort_keys=False, allow_unicode=True),
                   encoding="utf-8")  # fmt: skip
    load_config(out)
    return out


def parse_range(header: str | None, size: int) -> tuple[int, int] | None:
    """`Range: bytes=a-b` -> (start, end) inclusive, clipped to the file; None = whole file."""
    m = re.match(r"bytes=(\d*)-(\d*)$", (header or "").strip())
    if not m or (not m.group(1) and not m.group(2)) or size == 0:
        return None
    if m.group(1):
        start = int(m.group(1))
        end = int(m.group(2)) if m.group(2) else size - 1
    else:  # suffix range: the last N bytes
        start, end = max(0, size - int(m.group(2))), size - 1
    if start >= size:
        return None
    return start, min(end, size - 1)


APP_MAX_SHORTS = 3
PER_SHORT_STAGES = ("06", "07", "08")  # these take as long again for every extra short


def short_title(run_dir: Path, sid: str) -> str | None:
    f = run_dir / "scripts.json"
    if not f.exists():
        return None
    return next((s.get("title") for s in json.loads(f.read_text(encoding="utf-8")).get("scripts", []) if s.get("short_id") == sid), None)


def short_file_name(root: str, vid: str, sid: str) -> str:
    """Downloads/Shorts file name of one short: '<short title> - s02 (<video id>).mp4' (the main pipeline's: 's02.mp4')."""
    if root != APP_RUNS:
        return f"{sid}.mp4"
    t = re.sub(r"\s+", " ", re.sub(r"[^A-Za-z0-9 ,.'()&%-]+", " ", short_title(ROOT / root / vid, sid) or "")).strip()[:60].strip(" .")
    return f"{t + ' - ' if t else ''}{sid} ({vid}).mp4"


def final_dir(root: str, vid: str) -> Path:
    """The Desktop folder a finished short goes to: LinkedIn project shorts have their own, every other short Finalized Shorts."""
    from pipeline import project, selfvid

    d = ROOT / root / vid
    if selfvid.is_self(d):
        return SELF_DIR
    return LESSONS_DIR if project.is_lesson(d) else PROJECTS_DIR if (d / "project.json").exists() else APPROVED_DIR


PENDING = "pending_final.json"  # OWNER 2026-12-07: made videos waiting for the owner's Keep / Discard


def _pending_file() -> Path:
    return ROOT / APP_RUNS / PENDING


def pending() -> dict:
    """{file name: {"final", "video", "sids", "at", "calendar"}}: videos made but not yet kept or discarded."""
    try:
        return json.loads(_pending_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save_pending(d: dict) -> None:
    f = _pending_file()
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(d, indent=1), encoding="utf-8")


_PENDING_LOCK = threading.Lock()


def hold(name: str, final: Path, video: str = "", sids: list[str] | None = None, calendar: bool = False) -> None:
    with _PENDING_LOCK:
        d = pending()
        d[name] = {"final": str(final), "video": video, "sids": sids or [], "at": time.time(), "calendar": calendar}
        _save_pending(d)


def keep_video(name: str) -> dict:
    """"Keep": the made video goes into its Desktop folder (Finalized / Educational / LinkedIn Project Shorts), where the
    content calendar's Videos screen (review, approval, calendar) picks it up."""
    with _PENDING_LOCK:
        d = pending()
        e = d.get(name)
        if not e:
            raise ValueError("that video is not waiting for your OK (already kept or discarded?)")
        src = SHORTS_DIR / name
        if not src.exists():
            raise ValueError(f"{name} is not in Downloads\\Shorts any more")
        final = Path(e["final"])
        final.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, final / name)
        del d[name]
        _save_pending(d)
    msg = f"Saved to {final.name}"
    if e.get("calendar") and auto_calendar_on():  # a LinkedIn project short with "add every new one" switched on
        job = types.SimpleNamespace(video_id=e["video"], calendar="")
        threading.Thread(target=to_calendar, args=(job, e["sids"]), daemon=True).start()
        msg += "; adding it to the calendar"
    return {"kept": name, "folder": str(final), "message": msg}


def discard_video(name: str) -> dict:
    """"Discard": the made video is thrown away (its Downloads\\Shorts copy); it never reaches the Desktop folder or the
    calendar. The run's own files stay, so the short can still be edited or made again."""
    with _PENDING_LOCK:
        d = pending()
        if name not in d:
            raise ValueError("that video is not waiting for your OK (already kept or discarded?)")
        del d[name]
        _save_pending(d)
        (SHORTS_DIR / name).unlink(missing_ok=True)
    lf = ROOT / APP_RUNS / LAST_OUTPUTS
    if lf.exists():
        try:
            last = json.loads(lf.read_text(encoding="utf-8"))
            last["names"] = [n for n in last.get("names", []) if n != name]
            lf.write_text(json.dumps(last), encoding="utf-8")
        except (OSError, ValueError):
            pass
    return {"discarded": name}


def deliver(mp4: Path, name: str, final: Path | None = None, *, ask: bool = False, video: str = "", sids: list[str] | None = None,
            calendar: bool = False) -> Path:  # fmt: skip
    """Copy a finished short to Downloads/Shorts (the app's library) and to its Desktop folder (`final`, default
    Finalized Shorts). The Desktop copy is best effort: a locked or missing Desktop never fails a finished job.
    ask (OWNER 2026-12-07, "it should ask us before saving it as a finalized product"): the Desktop copy waits for the
    owner's Keep (`keep_video`) or Discard (`discard_video`) in the app."""
    SHORTS_DIR.mkdir(parents=True, exist_ok=True)
    dest = SHORTS_DIR / name
    shutil.copy2(mp4, dest)
    if ask:
        hold(name, final or APPROVED_DIR, video, sids, calendar)
        return dest
    try:
        final = final or APPROVED_DIR
        final.mkdir(parents=True, exist_ok=True)
        shutil.copy2(mp4, final / name)
    except OSError:
        pass
    return dest


def _phone_fit(mp4: Path, final: Path, run_dir: Path, sid: str, job=None) -> Path:
    """OWNER 2026-12-27 ("even the educational shorts i wanted that to be for phone fit"): a short going to Educational
    Shorts is delivered as its phone-fit 9:16 version (white, pages in the safe box; pipeline/vertical.py), ~1 min more."""
    from pipeline import vertical

    if final.name not in vertical.PHONE_FIT_FOLDERS:
        return mp4
    if job is not None:
        job.detail = "Making the phone-fit version…"
    return vertical.phone_version(mp4, run_dir, sid)


def auto_calendar_on() -> bool:
    """Calendar tab switch "Add every new LinkedIn project short to the calendar". OWNER 2026-12-04: every short goes in
    only after the supervisor approves it (pipeline/approvals.py, the gallery), so this is OFF unless switched on."""
    st = app_settings()
    return bool(st.get("auto_calendar", False))


def to_calendar(job, sids: list[str], send=None) -> None:
    """OWNER 2026-12-02: a newly made short goes into the Postiz calendar by itself (texts written by Claude, a DRAFT
    per default platform at its best US time). Runs after the job is done; never fails it. Result in job.calendar."""
    from pipeline import social
    from pipeline.config import load_config
    from pipeline.errors import PipelineError

    try:
        if not auto_calendar_on():
            job.calendar = "Not added to the calendar yet (automatic adding is off): it goes in when it is approved in Alfa Studio > Videos"
            return
        cfg = load_config(app_config())
    except (PipelineError, OSError, ValueError) as e:
        job.calendar = f"Not added to the calendar: {str(e)[:200]}"
        return
    lines = []
    for sid in sids:
        job.calendar = f"Writing the posts and adding {sid} to the calendar…"
        try:
            lines.append((send or social.auto_send)(cfg, job.video_id, sid, root=ROOT))
        except (social.CalendarError, PipelineError, OSError, ValueError) as e:
            job.calendar = f"Not added to the calendar: {str(e)[:300]}. Approve it in Alfa Studio > Videos to add it."
            return
    job.calendar = "In the calendar as drafts: " + "; ".join(lines)


def safe_name(title: str, vid: str) -> str:
    t = re.sub(r"[^A-Za-z0-9 ,.'()&-]+", " ", title or "").strip()
    t = re.sub(r"\s+", " ", t)[:60].strip(" .")
    return f"{t} ({vid}).mp4" if t else f"{vid}.mp4"


def gpu_stats() -> list[dict]:
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=index,memory.used,memory.total,utilization.gpu,power.draw,temperature.gpu",
                              "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=5).stdout  # fmt: skip
    except (OSError, subprocess.SubprocessError):
        return []
    rows = []
    for line in out.strip().splitlines():
        f = [x.strip() for x in line.split(",")]
        if len(f) == 6:
            try:
                rows.append({"gpu": int(f[0]), "mem_gb": round(float(f[1]) / 1024, 1), "total_gb": round(float(f[2]) / 1024, 1), "util": int(float(f[3])),
                             "watts": round(float(f[4])), "temp": int(float(f[5]))})  # fmt: skip
            except ValueError:
                pass
    return rows


def other_pipeline_running(own_pid: int | None = None) -> bool:
    """Another `pipeline run` (e.g. one started from the terminal) is using the GPU."""
    ps = ("Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | Where-Object { $_.CommandLine -match 'pipeline run' } "
          "| ForEach-Object { $_.ProcessId }")  # fmt: skip
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, timeout=20).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    pids = {int(x) for x in out.split() if x.isdigit()}
    return bool(pids - {own_pid or -1})


_STAGE = re.compile(r"stage (\d\d) (\w+)(?:: (running|cached|done in ([\d.]+)s)| FAILED: (.*))")


@dataclass
class Job:
    url: str
    video_id: str
    started: float = field(default_factory=time.time)
    status: str = "running"  # running | done | failed | stopped
    stages: dict = field(default_factory=dict)  # id -> {"state": running|done|cached|failed, "seconds", "t0"}
    current: str | None = None
    detail: str = "Starting"
    pictures: list = field(default_factory=lambda: [0, 0])  # total, done
    finished: float | None = None
    output: str | None = None
    error: str | None = None
    title: str = ""
    duration_s: float | None = None
    log: deque = field(default_factory=lambda: deque(maxlen=14))
    proc: subprocess.Popen | None = None
    run_root: str = APP_RUNS  # runs_app (new shorts) or runs (the main pipeline's shorts, when re-rendering an edit)
    short_id: str = "s01"
    stage_ids: list | None = None  # only these stages run (an edit re-render: 07-09)
    dest: str | None = None  # file name in Downloads/Shorts
    fmt: str = ""  # a STAGE_FORMATS look ("" = the normal one)
    n_shorts: int = 1  # a "new" job makes the shorts the owner ticked
    only: list | None = None  # ... these short ids
    kind: str = "new"  # analyze (01-04, then the owner decides) | new (05-09) | edit | colours
    calendar: str = ""  # OWNER 2026-12-02: what happened when the new short was added to the Postiz calendar
    mp4: Path | None = None  # where the finished video appears (default: <run>/out/<short>.mp4)
    names: dict = field(default_factory=dict)  # step id -> the name shown for it (a LinkedIn project reads files, not a video)
    target: dict | None = None  # vedit / vremake (the supervisor's edit in Postiz > Videos): video_edit.target() of the video
    by: str = ""  # ... who asked for it
    what: str = ""  # ... and what it was, in words

    def feed(self, line: str) -> None:
        """Update the job from one pipeline.log line."""
        msg = line.split(" INFO ", 1)[-1].split(" WARNING ", 1)[-1].split(" ERROR ", 1)[-1].strip()
        m = _STAGE.search(line)
        if m:
            sid, state = m.group(1), m.group(3)
            if m.group(5) is not None:
                self.stages[sid] = {**self.stages.get(sid, {}), "state": "failed"}
                self.error = m.group(5)[:400]
            elif state == "running":
                self.stages[sid] = {"state": "running", "t0": time.time()}
                self.current = sid
                self.detail = self.names.get(sid) or dict(STAGES).get(sid, sid)
            elif state == "cached":
                self.stages[sid] = {"state": "cached", "seconds": 0}
            else:
                self.stages[sid] = {"state": "done", "seconds": float(m.group(4))}
            if sid == "01" and state and state != "running":
                self._read_meta()
        for pat, text in ((r"S1 \S+ attempt (\d+)", "Art direction, attempt {0}"),
                          (r"S2 \S+ attempt (\d+): (\d+) scenes, (\d+) problems", "Storyboard attempt {0}: {1} scenes, {2} problems"),
                          (r"wrote (\d+) picture prompt", "{0} picture prompts written"),
                          (r"qwen-image loaded in (\d+)s", "Picture model loaded ({0} s)"),
                          (r"drawings: (\d+) needed, (\d+) cached, (\d+) to draw", "{2} drawings to make ({1} reused)"),
                          (r"rendering \((\w+), ([\d.]+)s of video\)", "Rendering {1} s of video ({0})")):  # fmt: skip
            pm = re.search(pat, line)
            if pm:
                self.detail = text.format(*pm.groups())
        pm = re.search(r"images: (\d+) picture", line)
        if pm:
            self.pictures = [int(pm.group(1)), 0]
        if '"seconds":' in line and self.pictures[0]:
            self.pictures[1] = min(self.pictures[0], self.pictures[1] + 1)
            self.detail = f"Picture {self.pictures[1]} of {self.pictures[0]}"
        if msg and not msg.startswith("{"):
            self.log.append(msg[:160])

    def _read_meta(self) -> None:
        try:
            meta = json.loads((ROOT / self.run_root / self.video_id / "meta.json").read_text(encoding="utf-8"))
            self.title, self.duration_s = meta.get("title", ""), meta.get("duration_s")
        except (OSError, ValueError):
            pass

    def view(self) -> dict:
        now = time.time()
        cur = self.stages.get(self.current or "", {})
        in_stage = now - cur.get("t0", now) if cur.get("state") == "running" else 0.0
        left = 0.0 if self.status != "running" else eta_seconds(self.stages, self.current, in_stage, self.duration_s, tuple(self.pictures),
                                                               self.stage_ids, edit=self.kind == "edit", shorts=self.n_shorts, fmt=self.fmt)  # fmt: skip
        elapsed = (self.finished or now) - self.started
        done_s = sum(s.get("seconds", 0) for s in self.stages.values())
        steps = [{"id": sid, "name": name, **{k: v for k, v in self.stages.get(sid, {"state": "waiting"}).items() if k != "t0"},
                  **({"running_s": round(in_stage)} if sid == self.current and cur.get("state") == "running" else {})}
                 for sid, name in ((i, self.names.get(i, n)) for i, n in STAGES) if not self.stage_ids or sid in self.stage_ids]  # fmt: skip
        return {"kind": self.kind, "short_id": self.short_id, "url": self.url, "video_id": self.video_id, "title": self.title, "status": self.status, "current": self.current,
                "detail": self.detail, "calendar": self.calendar, "pictures": self.pictures, "elapsed_s": round(elapsed), "eta_s": round(left),
                "progress": round(100 * (elapsed / (elapsed + left)) if self.status == "running" and elapsed + left > 0 else (100 if self.status == "done" else 0), 1),
                "steps": steps, "finished": self.finished, "output": self.output, "error": self.error, "log": list(self.log), "stage_seconds": round(done_s)}  # fmt: skip


class Studio:
    def __init__(self) -> None:
        self.job: Job | None = None
        self.lock = threading.Lock()

    def start(self, url: str) -> tuple[int, dict]:
        vid = youtube_url(url)
        if not vid:
            return 400, {"error": "That is not a YouTube video link (https://www.youtube.com/watch?v=... or https://youtu.be/...)."}
        with self.lock:
            if self.job and self.job.status == "running":
                return 409, {"error": "A short is already being made. Wait for it, or press Stop."}
            if other_pipeline_running():
                return 409, {"error": "Another pipeline run is using the GPU right now (started outside the app). Try again when it has finished."}
            if problem := local_model_problem("analyze"):
                return 409, {"error": problem}
            cfg = app_config()
            job = Job(url=url.strip(), video_id=vid, kind="analyze", stage_ids=ANALYZE_STAGES, detail="Downloading")
            log_path = ROOT / APP_RUNS / vid / "pipeline.log"
            offset = log_path.stat().st_size if log_path.exists() else 0
            out = ROOT / APP_RUNS / f"{vid}.console.txt"
            env = {**os.environ, "COLUMNS": "200", "PYTHONIOENCODING": "utf-8"}
            job.proc = subprocess.Popen([PY, "-m", "pipeline", "run", "--url", job.url, "--until", ANALYZE_STAGES[-1], "--config", str(cfg)],
                                        cwd=str(ROOT), env=env,
                                        stdout=out.open("w", encoding="utf-8"), stderr=subprocess.STDOUT,
                                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))  # fmt: skip
            self.job = job
        threading.Thread(target=self._follow, args=(job, log_path, offset), daemon=True).start()
        return 200, job.view()

    def reanalyze(self, vid: str, notes: str) -> tuple[int, dict]:
        """The owner's instructions after reading the brief: Claude reads the transcript again with them (stage 03) and
        picks again (04). The notes are kept for the script too (stage 05). ~2 min, no GPU."""
        d = ROOT / APP_RUNS / vid
        if not re.fullmatch(r"[A-Za-z0-9_-]{11}", vid or "") or not (d / "transcript.json").exists():
            return 400, {"error": "Analyse the video first."}
        notes = (notes or "").strip()[:3000]
        with self.lock:
            if self.job and self.job.status == "running":
                return 409, {"error": "Something is already being made. Wait for it, or press Stop."}
            if other_pipeline_running():
                return 409, {"error": "Another pipeline run is going right now (started outside the app). Try again when it has finished."}
            if problem := local_model_problem("analyze"):
                return 409, {"error": problem}
            f = d / "owner_notes.txt"
            if notes:
                f.write_text(notes, encoding="utf-8")
            else:
                f.unlink(missing_ok=True)
            cfg = app_config()
            url = json.loads((d / "request.json").read_text(encoding="utf-8")).get("url", vid)
            from pipeline import project

            lesson = project.is_lesson(d)  # a lesson: the notes change the teaching notes too (stage 01)
            first = "01" if lesson else "03"
            job = Job(url=url, video_id=vid, kind="analyze", stage_ids=ANALYZE_STAGES if lesson else ["03", "04"],
                      detail="Claude is rewriting the lesson with your notes" if lesson else "Claude is re-reading the transcript with your notes",
                      names=step_names(vid))  # fmt: skip
            job._read_meta()
            log_path = d / "pipeline.log"
            offset = log_path.stat().st_size if log_path.exists() else 0
            out = ROOT / APP_RUNS / f"{vid}.reanalyze.console.txt"
            env = {**os.environ, "COLUMNS": "200", "PYTHONIOENCODING": "utf-8"}
            job.proc = subprocess.Popen([PY, "-m", "pipeline", "run", "--video", vid, "--from-stage", first, "--until", "04", "--config", str(cfg)],
                                        cwd=str(ROOT), env=env, stdout=out.open("w", encoding="utf-8"), stderr=subprocess.STDOUT,
                                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))  # fmt: skip
            self.job = job
        threading.Thread(target=self._follow, args=(job, log_path, offset), daemon=True).start()
        return 200, job.view()

    def start_project(self, pid: str) -> tuple[int, dict]:
        """A LinkedIn project short, step 1: read the owner's files, Claude writes the project brief and picks the angle
        (stages 01-04 of runs_app/<pid>, made by /api/project/create + uploads). Then the same brief and Make flow as a video."""
        from pipeline import project

        d = ROOT / APP_RUNS / pid
        if not re.fullmatch(r"pj[0-9a-f]{9}", pid or "") or not project.is_project_dir(d):
            return 400, {"error": "Create the project first."}
        with self.lock:
            if self.job and self.job.status == "running":
                return 409, {"error": "Something is already being made. Wait for it, or press Stop."}
            if other_pipeline_running():
                return 409, {"error": "Another pipeline run is going right now (started outside the app). Try again when it has finished."}
            if problem := local_model_problem("analyze"):
                return 409, {"error": problem}
            cfg = app_config()
            info = project.load_info(d)
            lesson = info.kind == "lesson"
            job = Job(url=f"project:{pid}", video_id=pid, kind="analyze", stage_ids=ANALYZE_STAGES,
                      detail="Reading the news articles" if info.news else "Writing the lesson notes" if lesson else "Reading your files",
                      names=NEWS_STEPS if info.news else LESSON_STEPS if lesson else PROJECT_STEPS,
                      title=info.name)  # fmt: skip
            log_path = d / "pipeline.log"
            offset = log_path.stat().st_size if log_path.exists() else 0
            out = ROOT / APP_RUNS / f"{pid}.console.txt"
            env = {**os.environ, "COLUMNS": "200", "PYTHONIOENCODING": "utf-8"}
            job.proc = subprocess.Popen([PY, "-m", "pipeline", "run", "--video", pid, "--until", ANALYZE_STAGES[-1], "--config", str(cfg)],
                                        cwd=str(ROOT), env=env, stdout=out.open("w", encoding="utf-8"), stderr=subprocess.STDOUT,
                                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))  # fmt: skip
            self.job = job
        threading.Thread(target=self._follow, args=(job, log_path, offset), daemon=True).start()
        return 200, job.view()

    def start_self(self, vid: str) -> tuple[int, dict]:
        """OWNER 2026-12-11: a self-explanatory video (pipeline/selfvid.py): the owner's own recording -> explainer short,
        one `pipeline selfvid` run (steps 01-08), then Keep / Discard like every app job (Keep -> Desktop\\Self-Explained Shorts)."""
        from pipeline import selfvid

        try:
            d = selfvid.run_dir(vid)
        except ValueError:
            return 400, {"error": "Upload your recording first."}
        if not selfvid.is_self(d) or not selfvid.meta(d).get("source"):
            return 400, {"error": "Upload your recording first."}
        with self.lock:
            if self.job and self.job.status == "running":
                return 409, {"error": "Something is already being made. Wait for it, or press Stop."}
            if other_pipeline_running():
                return 409, {"error": "Another pipeline run is going right now (started outside the app). Try again when it has finished."}
            if problem := local_model_problem("script"):
                return 409, {"error": problem}
            cfg = app_config()
            m = selfvid.meta(d)
            job = Job(url=f"self:{vid}", video_id=vid, kind="self", stage_ids=list(selfvid.STEPS), detail="Turning the recording upright",
                      names=dict(selfvid.STEPS), title=m.get("name") or m.get("source_name") or "Your recording",
                      mp4=d / "out" / "s01.mp4")  # fmt: skip
            log_path = d / "pipeline.log"
            offset = log_path.stat().st_size if log_path.exists() else 0
            out = ROOT / APP_RUNS / f"{vid}.console.txt"
            env = {**os.environ, "COLUMNS": "200", "PYTHONIOENCODING": "utf-8"}
            job.proc = subprocess.Popen([PY, "-m", "pipeline", "selfvid", "--run", vid, "--config", str(cfg)], cwd=str(ROOT), env=env,
                                        stdout=out.open("w", encoding="utf-8"), stderr=subprocess.STDOUT,
                                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))  # fmt: skip
            self.job = job
        threading.Thread(target=self._follow, args=(job, log_path, offset), daemon=True).start()
        return 200, job.view()

    def make_short(self, vid: str, shorts: list[str] | None = None, design: dict | None = None, step: str = "all") -> tuple[int, dict]:
        """After the owner read the brief, for the shorts they ticked (`shorts`; None = every short of the selection):
        step "script": write the scripts only (stage 05, ~40 s), for the owner's script check;
        step "video": voice, design + pictures, render, finish (06-09) from the checked (maybe edited) scripts;
        step "all": both at once. Shorts not ticked are left exactly as they are."""
        if not re.fullmatch(r"[A-Za-z0-9_-]{11}", vid or "") or not (ROOT / APP_RUNS / vid / "selection.json").exists():
            return 400, {"error": "Analyse the video first."}
        planned = [s["short_id"] for s in json.loads((ROOT / APP_RUNS / vid / "selection.json").read_text(encoding="utf-8")).get("shorts", [])]
        wanted = planned if shorts is None else [s for s in planned if s in set(shorts)]
        if not wanted:
            return 400, {"error": "Tick at least one short to make."}
        if step == "video":
            missing = [sid for sid in wanted if sid not in fresh_scripts(vid)]
            if missing:
                return 400, {"error": f"Write the script{'s' if len(missing) > 1 else ''} first ({', '.join(missing)})."}
        fmt = str((design or {}).get("format") or "")
        fmt = fmt if fmt in STAGE_FORMATS else ""
        if fmt and fmt not in {f["id"] for f in stage_formats(vid)}:
            return 400, {"error": f"{STAGE_FORMATS[fmt]['name']} are made as 9:16 only; a LinkedIn project video is 4:5. Pick Explainer cards."}
        stage_ids = {"script": ["05"], "video": MAKE_STAGES[1:]}.get(step, MAKE_STAGES)
        if problem := local_model_problem(step):
            return 409, {"error": problem}
        with self.lock:
            if self.job and self.job.status == "running":
                return 409, {"error": "Something is already being made. Wait for it, or press Stop."}
            if other_pipeline_running():
                return 409, {"error": "Another pipeline run is using the GPU right now (started outside the app). Try again when it has finished."}
            cfg = app_config(fmt) if fmt else app_config()
            if fmt and step == "video":
                spoken_ending(vid, wanted)
            url = json.loads((ROOT / APP_RUNS / vid / "request.json").read_text(encoding="utf-8")).get("url", vid)
            job = Job(url=url, video_id=vid, kind="script" if step == "script" else "new", stage_ids=stage_ids,
                      detail="Writing the scripts" if step != "video" else "Voicing your scripts")  # fmt: skip
            job.fmt = fmt
            job.n_shorts, job.only, job.names = len(wanted), wanted, step_names(vid)
            write_design_choice(vid, wanted, design)
            job._read_meta()
            log_path = ROOT / APP_RUNS / vid / "pipeline.log"
            offset = log_path.stat().st_size if log_path.exists() else 0
            out = ROOT / APP_RUNS / f"{vid}.make.console.txt"
            env = {**os.environ, "COLUMNS": "200", "PYTHONIOENCODING": "utf-8"}
            where = ["--stage", "05"] if step == "script" else ["--from-stage", stage_ids[0]]
            job.proc = subprocess.Popen([PY, "-m", "pipeline", "run", "--video", vid, *where, "--only", ",".join(wanted), "--config", str(cfg)],
                                        cwd=str(ROOT), env=env, stdout=out.open("w", encoding="utf-8"), stderr=subprocess.STDOUT,
                                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))  # fmt: skip
            self.job = job
        threading.Thread(target=self._follow, args=(job, log_path, offset), daemon=True).start()
        return 200, job.view()

    def start_edit(self, key: str) -> tuple[int, dict]:
        """Rebuild + re-render one finished short with its manual edits (stages 07-09, --only that short)."""
        from pipeline import editor

        try:
            root, vid, sid = editor.resolve(key)
        except ValueError as e:
            return 400, {"error": str(e)}
        with self.lock:
            if self.job and self.job.status == "running":
                return 409, {"error": "Something is already being made. Wait for it, or press Stop."}
            if other_pipeline_running():
                return 409, {"error": "Another pipeline run is using the GPU right now (started outside the app). Try again when it has finished."}
            cfg = app_config() if root == APP_RUNS else ROOT / "config.yaml"
            job = Job(url=f"edit {sid}", video_id=vid, run_root=root, short_id=sid, stage_ids=["07", "08", "09"], kind="edit",
                      detail="Rebuilding with your edits")  # fmt: skip
            job._read_meta()
            job.dest = short_file_name(root, vid, sid)
            log_path = ROOT / root / vid / "pipeline.log"
            offset = log_path.stat().st_size if log_path.exists() else 0
            out = ROOT / APP_RUNS / f"{vid}-{sid}.edit.console.txt"
            out.parent.mkdir(parents=True, exist_ok=True)
            env = {**os.environ, "COLUMNS": "200", "PYTHONIOENCODING": "utf-8"}
            cmd = [PY, "-m", "pipeline", "run", "--video", vid, "--from-stage", "07", "--only", sid, "--config", str(cfg)]
            job.proc = subprocess.Popen(cmd, cwd=str(ROOT), env=env, stdout=out.open("w", encoding="utf-8"), stderr=subprocess.STDOUT,
                                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))  # fmt: skip
            self.job = job
        threading.Thread(target=self._follow, args=(job, log_path, offset), daemon=True).start()
        return 200, job.view()

    def start_colours(self, key: str, restart: bool = False) -> tuple[int, dict]:
        """Re-render one motion-explainer short with its colour edits (`python -m pipeline house --keep-design`:
        recolour + render, about a minute, no GPU, no Claude). restart=True (the app re-renders on every colour change):
        a colour re-render of the SAME short that is still running is stopped and started again with the new colours."""
        from pipeline import house_edit

        try:
            root, vid, sid, hd = house_edit.resolve(key)
        except ValueError as e:
            return 400, {"error": str(e)}
        with self.lock:
            j = self.job
            if j and j.status == "running":
                if restart and j.kind == "colours" and (j.run_root, j.video_id, j.short_id) == (root, vid, sid):
                    self._kill(j)  # out of date: the owner changed the colours again
                else:
                    return 409, {"error": "Something is already being made. Your colours are saved; the video re-renders when it has finished.",
                                 "busy": True}  # fmt: skip
            if other_pipeline_running():
                return 409, {"error": "Another pipeline run is going (started outside the app). Your colours are saved; the video re-renders when it has finished.",
                             "busy": True}  # fmt: skip
            cfg = app_config() if root == APP_RUNS else ROOT / "config.yaml"
            look = json.loads((hd / "plan.json").read_text(encoding="utf-8"))["look"].get("name", "")
            job = Job(url=f"colours {sid}", video_id=vid, run_root=root, short_id=sid, stage_ids=["08"], kind="colours",
                      detail="Recolouring and rendering", mp4=hd / f"{sid}_house.mp4", dest=house_edit.mp4_name(sid, look))  # fmt: skip
            job._read_meta()
            job.stages["08"], job.current = {"state": "running", "t0": time.time()}, "08"
            log_path = ROOT / root / vid / "pipeline.log"
            offset = log_path.stat().st_size if log_path.exists() else 0
            out = ROOT / APP_RUNS / f"{vid}-{sid}.colours.console.txt"
            out.parent.mkdir(parents=True, exist_ok=True)
            env = {**os.environ, "COLUMNS": "200", "PYTHONIOENCODING": "utf-8"}
            cmd = [PY, "-m", "pipeline", "house", "--video", vid, "--short", sid, "--keep-design", "--config", str(cfg)]
            job.proc = subprocess.Popen(cmd, cwd=str(ROOT), env=env, stdout=out.open("w", encoding="utf-8"), stderr=subprocess.STDOUT,
                                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))  # fmt: skip
            self.job = job
        threading.Thread(target=self._follow, args=(job, log_path, offset), daemon=True).start()
        return 200, job.view()

    def busy(self) -> str | None:
        """Why nothing new can start now (None = free)."""
        if self.job and self.job.status == "running":
            return f"Shorts Studio is busy ({self.job.detail or self.job.kind}); try again when it has finished"
        if other_pipeline_running():
            return "another pipeline run is using this PC right now; try again when it has finished"
        return None

    def start_vedit(self, t: dict, *, remake: bool = False, by: str = "", what: str = "") -> tuple[int, dict]:
        """OWNER 2026-12-04: the supervisor's edit from Postiz > Videos (pipeline/video_edit.py). remake=False: the saved
        design + edits re-rendered (`pipeline video-edit`, ~1-2 min, no GPU); remake=True: the spoken words changed, so
        stages 06-09 run for this short (new voice + scenes, same look). Either way the result replaces the file in its
        Desktop folder and goes into the video's calendar drafts (approvals.swap_video)."""
        root = t["run"].parent.name
        vid, sid = t["video"], t["sid"]
        with self.lock:
            why = self.busy()
            if why:
                return 409, {"error": f"Your edits are saved, but {why}."}
            cfg = app_config() if root == APP_RUNS else ROOT / "config.yaml"
            stages = ["06", "07", "08", "09"] if remake else ["08"]
            job = Job(url=f"video edit {sid}", video_id=vid, run_root=root, short_id=sid, stage_ids=stages, kind="vremake" if remake else "vedit",
                      detail="Remaking with the new words" if remake else "Rendering your edits", target=t, by=by, what=what,
                      mp4=t["run"] / "out" / f"{sid}.mp4" if remake else t["hd"] / "edited.mp4")  # fmt: skip
            job._read_meta()
            if not remake:
                job.stages["08"], job.current = {"state": "running", "t0": time.time()}, "08"
            log_path = ROOT / root / vid / "pipeline.log"
            offset = log_path.stat().st_size if log_path.exists() else 0
            out = ROOT / APP_RUNS / f"{vid}-{sid}.{job.kind}.console.txt"
            out.parent.mkdir(parents=True, exist_ok=True)
            env = {**os.environ, "COLUMNS": "200", "PYTHONIOENCODING": "utf-8"}
            cmd = ([PY, "-m", "pipeline", "run", "--video", vid, "--from-stage", "06", "--only", sid, "--config", str(cfg)] if remake
                   else [PY, "-m", "pipeline", "video-edit", "--video", vid, "--short", sid, "--config", str(cfg)])  # fmt: skip
            job.proc = subprocess.Popen(cmd, cwd=str(ROOT), env=env, stdout=out.open("w", encoding="utf-8"), stderr=subprocess.STDOUT,
                                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))  # fmt: skip
            self.job = job
        threading.Thread(target=self._follow, args=(job, log_path, offset), daemon=True).start()
        return 200, job.view()

    def _finish_vedit(self, job: Job) -> None:
        from pipeline import approvals, video_edit
        from pipeline.config import load_config

        t = job.target
        ok = job.proc.returncode == 0 and job.mp4 and job.mp4.exists() and job.mp4.stat().st_mtime >= job.started - 2
        if not ok:
            job.status, job.detail = "failed", "Failed"
            job.error = job.error or f"the edit could not be rendered (code {job.proc.returncode}); see the console file in {APP_RUNS}/"
            video_edit.log_edit(t["id"], job.what, job.by, "failed")
            return
        if job.kind == "vedit":
            job.stages["08"] = {"state": "done", "seconds": round(time.time() - job.started, 1)}
        try:
            video_edit.deliver(t, job.mp4)
        except OSError as e:
            job.status, job.detail, job.error = "failed", "Failed", f"the video could not be replaced in its folder: {e}"
            video_edit.log_edit(t["id"], job.what, job.by, "failed")
            return
        job.output, job.status, job.detail = t["name"], "done", "Done: the edited video is in its folder"
        video_edit.log_edit(t["id"], job.what, job.by, "done")
        try:  # OWNER 2026-12-08: a video fixed after "Needs changes" / "Rejected" goes back to "Under review"
            approvals.reopen(load_config(app_config()), t["id"], job.what or "edited", job.by or "Shorts Studio")
        except Exception as e:  # noqa: BLE001  (the fixed video is in its folder either way: say why it stayed)
            video_edit.log_edit(t["id"], "could not move back to Under review", job.by, "failed", note=str(e)[:300])
        job.calendar = "Swapping the video in its calendar drafts…"

        def swap() -> None:
            try:
                job.calendar = approvals.swap_video(load_config(app_config()), t["id"])["message"]
            except Exception as e:  # noqa: BLE001  (the video is in its folder either way)
                job.calendar = f"The calendar drafts still have the old video: {str(e)[:200]}"

        threading.Thread(target=swap, daemon=True).start()

    def _follow(self, job: Job, log_path: Path, offset: int) -> None:
        buf = ""
        while True:
            alive = job.proc.poll() is None
            if log_path.exists():
                with log_path.open("r", encoding="utf-8", errors="replace") as f:
                    f.seek(offset)
                    chunk = f.read()
                    offset = f.tell()
                buf += chunk
                *lines, buf = buf.split("\n")
                for ln in lines:
                    job.feed(ln)
            if not alive:
                break
            time.sleep(0.5)
        job.finished = time.time()
        if job.status == "stopped":
            return
        if job.kind in ("vedit", "vremake"):
            self._finish_vedit(job)
            return
        if job.kind == "analyze":
            ok = job.proc.returncode == 0 and (ROOT / job.run_root / job.video_id / "selection.json").exists()
            if ok:
                ensure_topics(job)
            job.status, job.detail = ("done", "Analysed: read the summary, then make the short") if ok else ("failed", "Failed")
            if not ok:
                job.error = job.error or f"the analysis exited with code {job.proc.returncode}; see the console file in {APP_RUNS}/"
            return
        if job.kind == "script":
            ok = job.proc.returncode == 0 and record_scripts(job.video_id, job.only or [])
            job.status, job.detail = ("done", "Scripts ready: check them below, then make the video") if ok else ("failed", "Failed")
            if not ok:
                job.error = job.error or f"writing the scripts failed (code {job.proc.returncode}); see the console file in {APP_RUNS}/"
            return
        if job.kind == "new" and job.proc.returncode == 0:
            d = ROOT / job.run_root / job.video_id
            sids = [s["short_id"] for s in json.loads((d / "selection.json").read_text(encoding="utf-8")).get("shorts", [])]
            made = [sid for sid in sids if (not job.only or sid in job.only) and (d / "out" / f"{sid}.mp4").exists()]
            if made:
                job._read_meta()
                if job.fmt:
                    for sid in made:
                        set_old_design_aside(d, sid)
                final = final_dir(job.run_root, job.video_id)
                # OWNER 2026-11-30: one video per short, nothing else (a project's LinkedIn post stays in the app, out/<sid>.linkedin.txt)
                # OWNER 2026-12-07: nothing reaches the Desktop folder (and so the calendar) until the owner presses Keep
                ask = job.run_root == APP_RUNS
                names = [deliver(_phone_fit(d / "out" / f"{sid}.mp4", final, d, sid, job), short_file_name(job.run_root, job.video_id, sid),
                                 final, ask=ask, video=job.video_id, sids=[sid], calendar=final == PROJECTS_DIR).name for sid in made]  # fmt: skip
                job.output, job.status = names[0], "done"
                remember_new(names)
                job.detail = "Done" if len(names) == 1 else f"Done: {len(names)} shorts in Downloads\\Shorts"
                if ask:
                    job.calendar = f"Watch it, then Keep it (saved to {final.name}, then reviewed and put in the calendar) or Discard it"
                return
        mp4 = job.mp4 or ROOT / job.run_root / job.video_id / "out" / f"{job.short_id}.mp4"
        if job.kind == "self" and job.proc.returncode == 0 and mp4.exists():
            from pipeline import selfvid

            try:
                job.title = json.loads((mp4.parent / "manifest.json").read_text(encoding="utf-8")).get("title") or job.title
            except (OSError, ValueError):
                pass
            job.dest = selfvid.final_name(job.title, job.video_id)
        if job.kind == "colours" and job.proc.returncode == 0:
            job.stages["08"] = {"state": "done", "seconds": round(time.time() - job.started, 1)}
        if job.proc.returncode == 0 and mp4.exists():
            job._read_meta()
            final = final_dir(job.run_root, job.video_id)
            ask = job.run_root == APP_RUNS  # OWNER 2026-12-07: a re-made / re-coloured short waits for Keep too
            if job.short_id and job.kind != "self":
                mp4 = _phone_fit(mp4, final, ROOT / job.run_root / job.video_id, job.short_id, job)
            dest = deliver(mp4, job.dest or short_file_name(job.run_root, job.video_id, job.short_id), final, ask=ask,
                           video=job.video_id, sids=[job.short_id])  # fmt: skip
            job.output, job.status, job.detail = dest.name, "done", "Done"
            if ask:
                job.calendar = f"Watch it, then Keep it (saved to {final.name}) or Discard it"
            remember_new([dest.name])
        else:
            job.status = "failed"
            job.error = job.error or f"the pipeline exited with code {job.proc.returncode}; see the console file in {APP_RUNS}/"
            job.detail = "Failed"

    @staticmethod
    def _kill(job: "Job") -> None:
        """Stop a running job and its child processes (the render's browser too) and wait until they are gone."""
        job.status, job.detail = "stopped", "Stopped"
        subprocess.run(["taskkill", "/PID", str(job.proc.pid), "/T", "/F"], capture_output=True)
        try:
            job.proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            pass

    def stop(self) -> dict:
        job = self.job
        if not job or job.status != "running" or not job.proc:
            return {"ok": False}
        job.status, job.detail = "stopped", "Stopped"
        subprocess.run(["taskkill", "/PID", str(job.proc.pid), "/T", "/F"], capture_output=True)  # the pipeline and its GPU workers
        return {"ok": True}


ANALYZE_STAGES, MAKE_STAGES = ["01", "02", "03", "04"], ["05", "06", "07", "08", "09"]
PROJECT_STEPS = {"01": "Read your files", "02": "Number the paragraphs", "03": "Project brief", "04": "Pick the angle",
                 "08": "Render 9:16 + 4:5"}  # fmt: skip  (a LinkedIn project short's step names)
LESSON_STEPS = {"01": "Write the lesson notes", "02": "Number the paragraphs", "03": "Lesson brief", "04": "Pick the angle",
                "07": "Design + doodles", "08": "Render 9:16"}  # fmt: skip  (an educational short's step names)
NEWS_STEPS = {**LESSON_STEPS, "01": "Read the news articles", "03": "News brief", "07": "Design + pictures"}  # a news short (OWNER 2026-12-07)


def step_names(vid: str) -> dict:
    from pipeline import project

    d = ROOT / APP_RUNS / vid
    return NEWS_STEPS if project.is_news(d) else LESSON_STEPS if project.is_lesson(d) else PROJECT_STEPS if project.is_project_dir(d) else {}


def ensure_topics(job) -> None:
    """An analysis without topics gets them from its summary + moments (one small Claude call); never fails the job."""
    from pipeline import topics
    from pipeline.config import load_config
    from pipeline.runner import get_logger

    d = ROOT / job.run_root / job.video_id
    try:
        analysis = json.loads((d / "analysis.json").read_text(encoding="utf-8"))
        if not topics.saved(d, analysis):
            job.detail = "Grouping the moments into topics"
            topics.backfill(load_config(app_config()), d, get_logger(d))
        if not all(topics.saved_pitches(d, analysis).values()):
            job.detail = "Describing the shorts"
            topics.backfill_pitches(load_config(app_config()), d, get_logger(d))
    except Exception as e:  # noqa: BLE001
        job.log.append(f"topics skipped: {type(e).__name__}: {str(e)[:160]}")


def _fmt_ts(s: float) -> str:
    s = int(s)
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"


def _overlap(a0: float, a1: float, b0: float, b1: float) -> float:
    return max(0.0, min(a1, b1) - max(a0, b0))


def shorts_made(vid: str, moments: list[dict]) -> list[dict]:
    """Every finished short of this video (the app's runs_app/ and the main pipeline's runs/), with the moment it was
    built on (matched to `moments` by time overlap) and its copies in Downloads/Shorts (newest first)."""
    files = sorted(SHORTS_DIR.glob("*.mp4"), key=lambda p: p.stat().st_mtime, reverse=True) if SHORTS_DIR.exists() else []
    out = []
    for root in (APP_RUNS, "runs"):
        d = ROOT / root / vid
        if not (d / "selection.json").exists():
            continue
        sel = json.loads((d / "selection.json").read_text(encoding="utf-8"))
        titles = {}
        if (d / "scripts.json").exists():
            titles = {s["short_id"]: s.get("title") for s in json.loads((d / "scripts.json").read_text(encoding="utf-8")).get("scripts", [])}
        for sh in sel.get("shorts", []):
            sid, m = sh["short_id"], sh["moment"]
            mp4 = d / "out" / f"{sid}.mp4"
            if not mp4.exists():
                continue
            if root == APP_RUNS:
                copies = [f.name for f in files if f.name.endswith(f"{sid} ({vid}).mp4")
                          or (sid == "s01" and f.name.endswith(f"({vid}).mp4") and not re.search(r"\bs\d\d \(", f.name))]  # fmt: skip
            else:
                copies = [f.name for f in files if f.name == f"{sid}.mp4" or f.name.startswith(f"{sid} (")]
            best = max(moments, key=lambda x: _overlap(x["start"], x["end"], m["start"], m["end"]), default=None)
            match = best["id"] if best and _overlap(best["start"], best["end"], m["start"], m["end"]) > 0 else None
            out.append({"short_id": sid, "where": "app" if root == APP_RUNS else "pipeline", "title": titles.get(sid) or m["topic"],
                        "topic": m["topic"], "at": f"{_fmt_ts(m['start'])}-{_fmt_ts(m['end'])}", "start": m["start"], "moment": match,
                        "files": copies, "made": time.strftime("%d %b %H:%M", time.localtime(mp4.stat().st_mtime))})  # fmt: skip
    return sorted(out, key=lambda x: x["start"])


LOOK_ROOTS = (APP_RUNS, "runs")


def looks_library() -> list[dict]:
    """Every motion-explainer look the owner has a finished short of (its plan.json + video), newest first, one per
    look name: what the app offers as "the look of a short I liked"."""
    out, seen = [], set()
    plans = [p for root in LOOK_ROOTS for p in (ROOT / root).glob("*/house/s*/plan.json")]
    for p in sorted(plans, key=lambda f: f.stat().st_mtime, reverse=True):
        hd = p.parent
        if not (hd / f"{hd.name}_house.mp4").exists():
            continue
        try:
            look = json.loads(p.read_text(encoding="utf-8"))["look"]
        except (OSError, ValueError, KeyError):
            continue
        if look.get("name") in seen:
            continue
        seen.add(look.get("name"))
        root, vid, sid = hd.parents[2].name, hd.parents[1].name, hd.name
        out.append({"key": f"{root}/{vid}/{sid}", "name": look.get("name"), "short": short_title(ROOT / root / vid, sid) or sid,
                    "art_style": look.get("art_style"), "motion": look.get("motion"), "background": look.get("background"),
                    "bg": (look.get("palette") or {}).get("bg"), "accent": (look.get("palette") or {}).get("accent")})  # fmt: skip
    return out


def look_of(key: str) -> dict | None:
    """The look of a finished short, by its library key 'root/video/short' (only shorts in the library)."""
    if not any(x["key"] == key for x in looks_library()):
        return None
    root, vid, sid = key.split("/")
    return json.loads((ROOT / root / vid / "house" / sid / "plan.json").read_text(encoding="utf-8"))["look"]


def look_thumb(key: str) -> Path:
    """A still of that short (about a third in), cached in runs_app/_looks/."""
    if not any(x["key"] == key for x in looks_library()):
        raise ValueError("unknown look")
    root, vid, sid = key.split("/")
    mp4 = ROOT / root / vid / "house" / sid / f"{sid}_house.mp4"
    out = ROOT / APP_RUNS / "_looks" / f"{root}_{vid}_{sid}_{int(mp4.stat().st_mtime)}.jpg"
    if not out.exists():
        out.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", "9", "-i", str(mp4), "-frames:v", "1", "-vf", "scale=216:-2", "-q:v", "4", str(out)],
                       check=True, capture_output=True)  # fmt: skip
    return out


def write_design_choice(vid: str, sids: list[str], design: dict | None) -> None:
    """The owner's design pick for the shorts about to be made -> runs_app/<vid>/design_choice.json (read at stage 07).
    design: {"look": library key or "", "hint": "a few words"}; empty = Claude designs a new look."""
    from pipeline.house import DESIGN_CHOICE

    f = ROOT / APP_RUNS / vid / DESIGN_CHOICE
    data = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
    design = design or {}
    key, hint = str(design.get("look") or ""), str(design.get("hint") or "").strip()[:400]
    fmt = design.get("format") if design.get("format") in ("explainer", "fullscreen", *STAGE_FORMATS) else None
    look = look_of(key) if key else None
    for sid in sids:
        entry = {k: v for k, v in (("look", look), ("look_from", key if look else None), ("hint", hint), ("format", fmt)) if v}
        if entry:
            data[sid] = entry
        else:
            data.pop(sid, None)
    if data:
        f.write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")
    else:
        f.unlink(missing_ok=True)


def stage_formats(vid: str) -> list[dict]:
    """The 2D / 3D looks this video can have (not a LinkedIn project: its one video is 4:5, these are 9:16)."""
    from pipeline import project

    d = ROOT / APP_RUNS / vid
    if project.is_project_dir(d) and not project.is_lesson(d):
        return []
    exp = expected("cutout")
    return [{"id": k, "name": v["name"], "about": v["about"], "per_short_s": sum(exp[s] for s in PER_SHORT_STAGES)} for k, v in STAGE_FORMATS.items()]


def spoken_ending(vid: str, sids: list[str]) -> None:
    """A 2D / 3D short ends on the spoken "Follow Alfa Analytics for more", also when its script was written for another
    look (or as a lesson). Set in Claude's copy too, so the script check does not call it the owner's edit."""
    from pipeline.stage3d import OUTRO_LINE

    d = ROOT / APP_RUNS / vid
    p, f = d / "scripts.json", d / SCRIPT_CHECK
    data, rec = json.loads(p.read_text(encoding="utf-8")), json.loads(f.read_text(encoding="utf-8"))
    todo = [s for s in data["scripts"] if s["short_id"] in sids and s.get("cta") != OUTRO_LINE]
    if not todo:
        return
    for s in todo:
        s["cta"] = OUTRO_LINE
        if s["short_id"] in rec:
            rec[s["short_id"]]["claude"]["cta"] = OUTRO_LINE
    for path, obj in ((p, data), (f, rec)):
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(obj, indent=1, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)


def set_old_design_aside(run_dir: Path, sid: str) -> None:
    """A short re-made as 2D / 3D has no explainer design any more: the old one moves to house_before/, else the phone
    copy, the other sizes and the editor would still be built from it."""
    old = run_dir / "house" / sid
    if old.is_dir():
        to = run_dir / "house_before" / f"{sid}-{int(time.time())}"
        to.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(old), str(to))


SCRIPT_CHECK = "script_check.json"  # sid -> {"moment": id the script was written for, "claude": Claude's own script}


def _selection_moments(vid: str) -> dict[str, str]:
    sel = json.loads((ROOT / APP_RUNS / vid / "selection.json").read_text(encoding="utf-8"))
    return {s["short_id"]: s["moment"]["id"] for s in sel.get("shorts", [])}


def record_scripts(vid: str, sids: list[str]) -> bool:
    """After stage 05: each new script with the moment it is about and Claude's version (for "undo my edits")."""
    d = ROOT / APP_RUNS / vid
    if not (d / "scripts.json").exists():
        return False
    scripts = {s["short_id"]: s for s in json.loads((d / "scripts.json").read_text(encoding="utf-8")).get("scripts", [])}
    moments = _selection_moments(vid)
    f = d / SCRIPT_CHECK
    rec = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
    for sid in sids:
        if sid in scripts and sid in moments:
            rec[sid] = {"moment": moments[sid], "claude": scripts[sid], "at": time.time()}
    f.write_text(json.dumps(rec, indent=1, ensure_ascii=False), encoding="utf-8")
    return all(sid in rec for sid in sids)


def fresh_scripts(vid: str) -> dict[str, dict]:
    """sid -> current script, for shorts whose script was written for the moment the selection has now."""
    d = ROOT / APP_RUNS / vid
    f, sp = d / SCRIPT_CHECK, d / "scripts.json"
    if not f.exists() or not sp.exists() or not (d / "selection.json").exists():
        return {}
    rec, moments = json.loads(f.read_text(encoding="utf-8")), _selection_moments(vid)
    scripts = {s["short_id"]: s for s in json.loads(sp.read_text(encoding="utf-8")).get("scripts", [])}
    return {sid: scripts[sid] for sid, r in rec.items() if sid in scripts and moments.get(sid) == r.get("moment")}


def _lint(vid: str, script: dict) -> dict:
    from pipeline.config import load_config
    from pipeline.schemas import Script
    from pipeline.scriptlint import lint_script

    sel = json.loads((ROOT / APP_RUNS / vid / "selection.json").read_text(encoding="utf-8"))
    ctx = next((s.get("context_text", "") for s in sel.get("shorts", []) if s["short_id"] == script["short_id"]), "")
    is_doc = sel.get("source", {}).get("url", "").startswith("project:")
    lint = lint_script(Script.model_validate(script), load_config(app_config()), ctx, is_doc)
    return {"words": lint.word_count, "seconds": lint.seconds_est, "errors": lint.errors, "warnings": lint.warnings}


def script_view(vid: str) -> dict:
    """The script check: every fresh script with its alternative hooks and its rule check."""
    from pipeline import hooks as hook_cards

    if not re.fullmatch(r"[A-Za-z0-9_-]{11}", vid or ""):
        raise ValueError("unknown video")
    rec = json.loads((ROOT / APP_RUNS / vid / SCRIPT_CHECK).read_text(encoding="utf-8")) if (ROOT / APP_RUNS / vid / SCRIPT_CHECK).exists() else {}
    out = []
    for sid, s in fresh_scripts(vid).items():
        claude = rec[sid]["claude"]
        hooks = [h for h in [claude["hook"], *(claude.get("hook_options") or [])] if h and h.strip() != s["hook"].strip()]
        mp4 = ROOT / APP_RUNS / vid / "out" / f"{sid}.mp4"
        pending = not mp4.exists() or rec[sid].get("at", 0) > mp4.stat().st_mtime  # written or edited after its last video
        out.append({"short_id": sid, "pending": pending, "title": s["title"], "hook": s["hook"], "hook_options": hooks, "body": s["body"], "payoff": s["payoff"],
                    "caption": s.get("caption", ""), "hashtags": s.get("hashtags", []),
                    "hooks": hook_cards.cards(ROOT / APP_RUNS / vid, sid, claude), "cta": s.get("cta") or "", "edited": {k: s.get(k) for k in EDITABLE} != {k: claude.get(k) for k in EDITABLE},
                    "lint": _lint(vid, s)})  # fmt: skip
    return {"scripts": sorted(out, key=lambda x: x["short_id"])}


EDITABLE = ("title", "hook", "body", "payoff", "cta", "caption", "hashtags")  # caption + hashtags: the LinkedIn post


def save_script(vid: str, sid: str, fields: dict) -> dict:
    """The owner's edit of one script (title, hook, body parts, payoff, cta) -> scripts.json; returns its rule check.
    Stage 06 voices exactly this text; the script stage is not run again, so the edit is never overwritten."""
    from pipeline.schemas import Script

    if not re.fullmatch(r"[A-Za-z0-9_-]{11}", vid or "") or sid not in fresh_scripts(vid):
        raise ValueError("no script to edit for that short (write the scripts first)")
    clean = lambda t: re.sub(r"\s+", " ", str(t or "")).strip()[:600]  # noqa: E731
    body = [clean(b) for b in (fields.get("body") or []) if clean(b)]
    if not 3 <= len(body) <= 6:
        raise ValueError("the script needs 3-6 middle parts")
    if not clean(fields.get("hook")) or not clean(fields.get("payoff")) or not clean(fields.get("title")):
        raise ValueError("the title, hook and ending cannot be empty")
    p = ROOT / APP_RUNS / vid / "scripts.json"
    data = json.loads(p.read_text(encoding="utf-8"))
    for i, s in enumerate(data["scripts"]):
        if s["short_id"] == sid:
            new = {**s, "title": clean(fields["title"]), "hook": clean(fields["hook"]), "body": body, "payoff": clean(fields["payoff"]),
                   "cta": clean(fields.get("cta")) or None}  # fmt: skip
            if "caption" in fields:  # the LinkedIn post of a project short (line breaks kept)
                new["caption"] = str(fields.get("caption") or "").replace("\r\n", "\n").strip()[:3000]
            if isinstance(fields.get("hashtags"), list):
                new["hashtags"] = [t if t.startswith("#") else "#" + t for t in (re.sub(r"[^\w#]", "", str(x)) for x in fields["hashtags"]) if t.strip("#")][:8]
            spoken_changed = any(new[k] != s[k] for k in ("title", "hook", "body", "payoff", "cta"))
            Script.model_validate(new)
            data["scripts"][i] = new
            lint = _lint(vid, new)
            data.setdefault("lint", {}).setdefault(sid, {}).update(errors=lint["errors"], warnings=lint["warnings"], word_count=lint["words"],
                                                                     seconds_est=lint["seconds"])  # fmt: skip
            tmp = p.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")
            tmp.replace(p)
            f = ROOT / APP_RUNS / vid / SCRIPT_CHECK
            rec = json.loads(f.read_text(encoding="utf-8"))
            if spoken_changed:  # only the post edited: the video stays as it is
                rec[sid]["at"] = time.time()  # edited after its last video: the page ticks it to be made again
            f.write_text(json.dumps(rec, indent=1, ensure_ascii=False), encoding="utf-8")
            post = ROOT / APP_RUNS / vid / "out" / f"{sid}.linkedin.txt"
            if post.exists():  # the post next to a made video follows the edit at once (stage 09 writes it the same way)
                from pipeline.stages.publish import linkedin_post

                post.write_text(linkedin_post(Script.model_validate(new)), encoding="utf-8")
            return lint
    raise ValueError("no such short")


def revert_script(vid: str, sid: str) -> dict:
    """Back to Claude's script for that short."""
    rec = json.loads((ROOT / APP_RUNS / vid / SCRIPT_CHECK).read_text(encoding="utf-8"))
    if sid not in fresh_scripts(vid):
        raise ValueError("no script to revert for that short")
    return save_script(vid, sid, {k: rec[sid]["claude"].get(k) for k in EDITABLE})


def analysed_videos() -> list[dict]:
    """Every video analysed in the app, newest first (to open its brief again). LinkedIn projects are listed on their
    own tab (projects_list)."""
    out = []
    for f in (ROOT / APP_RUNS).glob("*/analysis.json"):
        d = f.parent
        if (d / "project.json").exists():
            continue
        try:
            meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        out.append({"video_id": d.name, "title": meta.get("title") or d.name, "channel": meta.get("channel"), "mtime": f.stat().st_mtime,
                    "analysed": time.strftime("%d %b %H:%M", time.localtime(f.stat().st_mtime))})  # fmt: skip
    return sorted(out, key=lambda x: -x["mtime"])


# ---------------------------------------------------------------- LinkedIn project shorts (pipeline/project.py)

PROJECT_UPLOAD_MB = 60


def create_project(data: dict) -> dict:
    """/api/project/create: the project's name, who tells it, the audience, links, pasted text and the owner's notes.
    Files come after it, one /api/project/upload each; then /api/project/analyse."""
    from pipeline import project

    links = data.get("links") or []
    if isinstance(links, str):
        links = re.split(r"[\s,]+", links)
    pid = project.create(ROOT / APP_RUNS, str(data.get("name", "")), perspective=str(data.get("perspective", "we")),
                         audience=str(data.get("audience", "")), links=[str(x) for x in links], text=str(data.get("text", ""))[:200_000],
                         kind="lesson" if data.get("kind") == "lesson" else "project", level=str(data.get("level", "beginner")),
                         news=bool(data.get("news")), art_style=str(data.get("art_style") or "auto"))  # fmt: skip
    notes = str(data.get("notes", "")).strip()[:3000]
    if notes:
        (ROOT / APP_RUNS / pid / "owner_notes.txt").write_text(notes, encoding="utf-8")
    return {"project": pid}


def save_project_upload(pid: str, name: str, raw: bytes) -> dict:
    from pipeline import project

    d = ROOT / APP_RUNS / pid
    if not re.fullmatch(r"pj[0-9a-f]{9}", pid or "") or not project.is_project_dir(d):
        raise ValueError("unknown project")
    fname = project.safe_name(name)
    if Path(fname).suffix.lower() not in project.DOC_EXT | project.IMAGE_EXT:
        raise ValueError(f"{name}: use PDF, Word (.docx), Markdown, text, HTML or a PNG/JPG/WEBP picture")
    if len(raw) > PROJECT_UPLOAD_MB * 1_000_000:
        raise ValueError(f"{name} is larger than {PROJECT_UPLOAD_MB} MB")
    (d / project.SOURCES / fname).write_bytes(raw)
    return {"file": fname}


def projects_list(kind: str = "project") -> list[dict]:
    """Every LinkedIn project (kind "project") or educational lesson (kind "lesson") made in the app, newest first, with
    how far it got."""
    from pipeline import project

    out = []
    for f in (ROOT / APP_RUNS).glob("pj*/project.json"):
        d = f.parent
        try:
            info = project.load_info(d)
        except (OSError, ValueError):
            continue
        if info.kind != kind:
            continue
        made = sorted(x.name for x in (d / "out").glob("s*.mp4") if "." not in x.stem) if (d / "out").exists() else []
        state = "made" if made else "analysed" if (d / "analysis.json").exists() else "new"
        out.append({"project": d.name, "name": info.name, "created": info.created, "state": state, "mtime": f.stat().st_mtime, "level": "news" if info.news else info.level,
                    "sources": len([x for x in (d / project.SOURCES).iterdir()]) if (d / project.SOURCES).exists() else 0})  # fmt: skip
    return sorted(out, key=lambda x: -x["mtime"])


def project_view(d: Path) -> dict | None:
    """The brief's project part: who tells it, the sources Claude read, the pictures, and any file it could not read."""
    from pipeline import project

    if not project.is_project_dir(d):
        return None
    info = project.load_info(d)
    doc = json.loads((d / project.DOCUMENT).read_text(encoding="utf-8")) if (d / project.DOCUMENT).exists() else {}
    paras = doc.get("paragraphs", [])
    sources: dict[str, int] = {}
    for it in paras:
        sources[it["source"]] = sources.get(it["source"], 0) + len(it["text"].split())
    out_d = d / "out"
    posts = {f.name.split(".")[0]: f.read_text(encoding="utf-8") for f in out_d.glob("s*.linkedin.txt")} if out_d.exists() else {}
    return {"name": info.name, "kind": info.kind, "level": info.level, "perspective": info.perspective, "audience": info.audience, "links": info.links,
            "sources": [{"name": k, "words": v} for k, v in sources.items()], "paragraphs": len(paras),
            "pictures": [f.name for f in project.images(d)], "problems": doc.get("problems", []), "posts": posts}  # fmt: skip


def brief(vid: str) -> dict:
    """What the owner reads about a video: what the transcript is about (Claude's summary of the whole of it), every
    topic with every moment found in it, the shorts already made from it, the moment the next short will be built on
    and why, and how long making it will take."""
    from pipeline import topics as topics_mod
    from pipeline import tts
    from pipeline.config import load_config

    if not re.fullmatch(r"[A-Za-z0-9_-]{11}", vid or ""):
        raise ValueError("unknown video")
    d = ROOT / APP_RUNS / vid
    read = lambda n: json.loads((d / n).read_text(encoding="utf-8"))  # noqa: E731
    meta, analysis, selection = read("meta.json"), read("analysis.json"), read("selection.json")
    tf = next((f for f in (d / "transcript.json", ROOT / "runs" / vid / "transcript.json") if f.exists()), None)
    tr = json.loads(tf.read_text(encoding="utf-8")) if tf else {"engine": "whisperx", "segments": [], "language": None}
    words = sum(len(s["text"].split()) for s in tr["segments"])
    speakers = sorted({s["speaker"] for s in tr["segments"] if s.get("speaker", "UNKNOWN") != "UNKNOWN"})
    picked = {p["moment_id"] for p in analysis.get("selection") or []}
    sh = selection["shorts"][0] if selection.get("shorts") else None
    made = shorts_made(vid, analysis["moments"])
    made_by_moment: dict[str, list[str]] = {}
    for s in made:
        if s["moment"]:
            made_by_moment.setdefault(s["moment"], []).append(s["short_id"])
    chosen = sh["moment"]["id"] if sh else None

    def mom(m: dict) -> dict:
        return {"id": m["id"], "topic": m["topic"], "claim": m["claim"], "at": ts(m["start"]), "hook": m["hook_potential"],
                "chosen": m["id"] == chosen, "picked": m["id"] in picked, "made": made_by_moment.get(m["id"], [])}  # fmt: skip

    proj = project_view(d)
    # a LinkedIn project: places are paragraph numbers of its documents (¶12), not times in an episode
    ts = (lambda x: f"¶{x:.0f}") if proj else _fmt_ts  # noqa: E731
    groups = topics_mod.group(topics_mod.saved(d, analysis), analysis["moments"])
    topic_view = [{"name": g["name"], "about": g["about"], "at": f"{ts(g['start'])}-{ts(g['end'])}" if g["end"] else "",
                   "moments": [mom(m) for m in g["moments"]]} for g in groups]  # fmt: skip
    style, exp = template(), expected()
    try:
        voice = tts.voice_name(load_config(ROOT / "config.yaml"))
    except Exception:  # noqa: BLE001
        voice = "the channel voice"
    # the shorts this video will make: one per strong topic (Claude decided how many), each with the topic it comes from
    def topic_of(m: dict) -> str:
        return next((g["name"] for g in groups if any(x["id"] == m["id"] for x in g["moments"])), m["topic"])

    plan = []
    pitches = topics_mod.saved_pitches(d, analysis)
    dc = d / "design_choice.json"
    design_picks = json.loads(dc.read_text(encoding="utf-8")) if dc.exists() else {}
    for s in selection.get("shorts", []):
        m = s["moment"]
        done = next((x for x in made if x["moment"] == m["id"] and x["files"]), None)
        plan.append({"short_id": s["short_id"], "look": (design_picks.get(s["short_id"]) or {}).get("look_from"),
                     "format": (design_picks.get(s["short_id"]) or {}).get("format"), "topic": topic_of(m), "idea": m["topic"], "claim": m["claim"], "why": m["why_it_matters"], "pitch": pitches.get(m["id"], ""),
                     "angle": s["angle"], "at": f"{ts(m['start'])}-{ts(m['end'])}", "made": done["files"][0] if done else None})  # fmt: skip
    n = max(1, len(plan))
    per = lambda k: exp[k] * n  # noqa: E731
    steps = [(f"Write the script{'s' if n > 1 else ''} (Claude)", exp["05"]), (f"Voice ({voice}, GPU 1)", per("06")),
             ("Design + drawings (Claude) + pictures (Qwen)" if style == "house" else "Design + pictures (Claude + Qwen-Image)", per("07")),
             ("Render (HyperFrames)", per("08")), ("Finish", exp["09"])]  # fmt: skip
    return {
        "video_id": vid, "title": meta.get("title"), "channel": meta.get("channel"), "duration": ts(meta.get("duration_s") or 0),
        "transcript": {"engine": ("Whisper large-v3" + (" with speakers" if speakers else "")) if tr["engine"] == "whisperx" else "YouTube captions", "words": words,
                       "speakers": len(speakers), "language": tr.get("language")},
        "summary": analysis.get("summary"),
        "project": proj,
        "short": None if not sh else {
            "topic": sh["moment"]["topic"], "claim": sh["moment"]["claim"], "why": sh["moment"]["why_it_matters"],
            "quote": sh["moment"]["quote_verbatim"], "speaker": sh["moment"]["speaker"], "angle": sh["angle"], "reason": sh["reason"],
            "at": f"{ts(sh['moment']['start'])}-{ts(sh['moment']['end'])}", "standalone": sh["moment"]["standalone"]},
        "topics": topic_view,
        "plan": plan,
        "grouped": len(groups) > 1 or bool(groups and groups[0]["end"]),
        "shorts_made": made,
        "found": len(analysis["moments"]),
        "notes": (d / "owner_notes.txt").read_text(encoding="utf-8") if (d / "owner_notes.txt").exists() else "",
        "style": STYLE_NAMES.get(style, style),
        "formats": stage_formats(vid),
        "estimate": {"steps": [{"name": n, "seconds": s} for n, s in steps], "total_s": sum(s for _, s in steps),
                     "fixed_s": exp["05"] + exp["09"], "per_short_s": exp["06"] + exp["07"] + exp["08"], "script_s": exp["05"]},
    }  # fmt: skip


# the pipeline runs the app starts use python.exe even when the app itself runs windowless under pythonw.exe
# (CREATE_NO_WINDOW keeps them invisible; pythonw has no stdout for their logs)
PY = str(Path(sys.executable).with_name("python.exe")) if Path(sys.executable).name.lower() == "pythonw.exe" else sys.executable
SERVER_LOG = "app_server.log"


def server_up(port: int) -> bool:
    import urllib.request

    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/status", timeout=2) as r:
            return r.status == 200
    except OSError:
        return False


def open_window(url: str) -> bool:
    edge = next((e for e in EDGE if e.exists()), None)
    if not edge:
        return False
    profile = ROOT / APP_RUNS / "edge-profile"  # its own profile: the app window is independent of your normal Edge
    subprocess.Popen([str(edge), f"--app={url}", "--window-size=1500,1000", f"--user-data-dir={profile}", "--no-first-run",
                      "--no-default-browser-check"])  # fmt: skip
    return True


def launch(port: int = 8765, window: bool = True) -> bool:
    """What the Desktop shortcut and Windows sign-in run: start the app server in the background if it is not running
    yet (no console window; it keeps running when the app window is closed), then open the app window. Returns once
    the window is open; False if the server did not come up (see runs_app/app_server.log)."""
    if not server_up(port):
        log = ROOT / APP_RUNS / SERVER_LOG
        log.parent.mkdir(parents=True, exist_ok=True)
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        subprocess.Popen([PY, "-m", "pipeline", "app", "--no-window", "--port", str(port)], cwd=str(ROOT), stdin=subprocess.DEVNULL,
                         stdout=log.open("a", encoding="utf-8"), stderr=subprocess.STDOUT, creationflags=flags, close_fds=True)  # fmt: skip
        for _ in range(60):
            time.sleep(0.5)
            if server_up(port):
                break
        else:
            return False
    if window and not open_window(f"http://127.0.0.1:{port}/"):
        print(f"Edge not found: open http://127.0.0.1:{port}/ in a browser", flush=True)
    return True


LAST_OUTPUTS = "last_outputs.json"  # the file names the latest job put in Downloads/Shorts: the library's "New" section


def remember_new(names: list[str]) -> None:
    f = ROOT / APP_RUNS / LAST_OUTPUTS
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps({"names": names, "at": time.time()}), encoding="utf-8")


def _podcast_title(vid: str) -> str | None:
    for root in (APP_RUNS, "runs"):
        m = ROOT / root / vid / "meta.json"
        if m.exists():
            try:
                return json.loads(m.read_text(encoding="utf-8")).get("title")
            except ValueError:
                return None
    return None


def list_videos() -> dict:
    """Downloads/Shorts for the library: "new" = what the latest job made; "groups" = every other short, grouped by the
    podcast it came from (newest group first); shorts whose podcast is unknown go under "Other versions"."""
    if not SHORTS_DIR.exists():
        return {"new": [], "groups": []}
    files = sorted(SHORTS_DIR.glob("*.mp4"), key=lambda p: p.stat().st_mtime, reverse=True)
    lf = ROOT / APP_RUNS / LAST_OUTPUTS
    latest = set(json.loads(lf.read_text(encoding="utf-8")).get("names", [])) if lf.exists() else set()
    waiting = pending()
    item = lambda p: {"name": p.name, "mb": round(p.stat().st_size / 1e6, 1), "modified": time.strftime("%d %b %H:%M", time.localtime(p.stat().st_mtime)),  # noqa: E731
                      **({"pending": Path(waiting[p.name]["final"]).name} if p.name in waiting else {})}  # fmt: skip
    new = [item(p) for p in files if p.name in latest]
    groups: dict[str, dict] = {}
    main_vids = [d.name for d in (ROOT / "runs").glob("*") if d.is_dir() and re.fullmatch(r"[A-Za-z0-9_-]{11}", d.name)]
    for p in files:
        if p.name in latest:
            continue
        m = re.search(r"\(([A-Za-z0-9_-]{11})\)", p.name)
        vid = m.group(1) if m else ""
        if not vid and re.match(r"s\d\d(\.mp4| \()", p.name) and len(main_vids) == 1:  # the main pipeline names its shorts s01.mp4
            vid = main_vids[0]
        title = (_podcast_title(vid) if vid else None) or ("Other versions" if not vid else vid)
        g = groups.setdefault(vid or "_other", {"video_id": vid, "title": title, "files": []})
        g["files"].append(item(p))
    ordered = sorted(groups.values(), key=lambda g: (g["video_id"] == "", -max(SHORTS_DIR.joinpath(f["name"]).stat().st_mtime for f in g["files"])))
    return {"new": new, "groups": ordered}


def calendar_view() -> dict:
    """The Calendar tab: each platform's section (from Postiz) + the finished shorts that can go in."""
    from pipeline import social
    from pipeline.config import load_config

    return {"overview": social.overview(load_config(app_config())), "shorts": social.finished_shorts(ROOT), "auto": auto_calendar_on()}


def calendar_plan(video: str, sid: str) -> dict:
    """One short: the text per platform (one Claude call the first time, then cached) + the next best US times."""
    from pipeline import social
    from pipeline.config import load_config
    from pipeline.runner import get_logger

    d = social.run_dir_for(video, ROOT)
    return social.plan(load_config(app_config()), video, sid, root=ROOT, log=get_logger(d))


def make_handler(studio: Studio):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a) -> None:  # quiet console
            pass

        def _json(self, code: int, obj) -> None:
            body = json.dumps(obj).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _calendar_api(self, method: str, u, body: bytes = b"") -> None:
            """OWNER 2026-12-03: the Content Calendar's own inbound API (/calendar/v1/*, pipeline/calendar_api.py)."""
            from pipeline import calendar_api
            from pipeline.config import load_config

            code, out = calendar_api.handle(load_config(app_config()), method, u.path, parse_qs(u.query), self.headers, body, root=ROOT)
            self._json(code, out)

        def _news_scripts_run(self, body: bytes) -> None:
            """OWNER 2026-12-17: the n8n weekday trigger (Docker -> host.docker.internal:8765). Writes today's one
            ~1-minute news script (pipeline/newsscripts.py) and saves it to runs_app/news_scripts/<date>/. Protected by
            the calendar API key; makes no videos and posts nothing."""
            from pipeline import calendar_api, newsscripts
            from pipeline.config import load_config

            try:
                ok = calendar_api.authorized(self.headers)
            except calendar_api.ApiError as e:  # no key configured
                self._json(e.code, {"error": str(e)})
                return
            if not ok:
                self._json(401, {"error": f"missing or wrong key: Authorization: Bearer <{calendar_api.KEY_ENV} from .env>"})
                return
            try:
                data = json.loads(body or b"{}")
                if not isinstance(data, dict):
                    raise ValueError
            except ValueError:
                self._json(400, {"error": "the body must be a JSON object"})
                return
            picked = data.get("domains") or None
            if isinstance(picked, str):
                picked = [d.strip() for d in picked.split(",") if d.strip()]
            daily = bool(data.get("daily", not picked))  # default: today's one category (weekends do nothing)
            try:
                rec = newsscripts.run(load_config(app_config()), daily=daily, domains=picked, per_domain=data.get("per_domain"))
            except newsscripts.NewsScriptError as e:
                self._json(409, {"error": str(e)})
                return
            self._json(200, {"total": rec["total"], "folder": rec.get("folder"), "skipped": rec.get("skipped"),
                             "areas": [d["domain"] for d in rec["domains"]]})  # fmt: skip

        def _review_get(self, u) -> None:
            """OWNER 2026-12-04: the supervisor's Review screen and the owner's Timeline (pipeline/approvals.py)."""
            from pipeline import approvals, social
            from pipeline.config import load_config

            if u.path == "/review":
                body = (Path(__file__).with_name("review_board.html")).read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)
            elif u.path == "/api/review/ratios":  # OWNER 2026-12-23: the video's aspect-ratio copies (same|ready|making|can)
                from pipeline import aspect

                try:
                    f = approvals.video_path(parse_qs(u.query).get("id", [""])[0], ROOT)
                except approvals.ReviewError as e:
                    self._json(404, {"error": str(e)})
                    return
                self._json(200, aspect.states(f))
            elif u.path == "/api/review/video":
                q = parse_qs(u.query)
                try:
                    f = approvals.video_path(q.get("id", [""])[0], ROOT)
                except approvals.ReviewError as e:
                    self._json(404, {"error": str(e)})
                    return
                ar = q.get("ar", [""])[0]
                if ar:  # OWNER 2026-12-23: the video in another aspect ratio (pipeline/aspect.py)
                    from pipeline import aspect

                    if ar not in aspect.RATIOS:
                        self._json(400, {"error": "unknown aspect ratio"})
                        return
                    got = aspect.ready(f, ar)
                    if got is None:
                        self._json(409, {"state": aspect.later(f, ar), "error": "being made, about a minute"})
                        return
                    self._mp4(got)  # the page names the download (its download attribute)
                    return
                if "ig" in q:  # OWNER 2026-12-16: Instagram's 9:16 copy of a 4:5 video (pipeline/vertical.py)
                    from pipeline import vertical

                    ig = vertical.ready(f)
                    if ig is None:
                        vertical.later(f)
                        self._json(409, {"error": "the 9:16 copy is still being made, try again in a minute"})
                        return
                    f = ig
                elif "orig" not in q:  # OWNER 2026-12-27: every download is the phone-fit 9:16 copy once made (?orig=1: the file)
                    from pipeline import vertical

                    f = vertical.phone(f)
                self._mp4(f)
            else:  # /api/review/items
                views = approvals.items(load_config(app_config()), ROOT)
                self._json(200, {"items": views, "summary": approvals.summary(views),
                                 "platforms": {k: v["label"] for k, v in social.PLATFORMS.items()},
                                 "folders": [f for f, _ in approvals.FOLDERS.values()]})  # fmt: skip

        def _review_post(self, path: str, data: dict) -> None:
            from pipeline import approvals
            from pipeline.config import load_config

            cfg = load_config(app_config())
            iid = str(data.get("id", ""))
            try:
                if path == "/api/review/verdict":
                    out = approvals.review(cfg, iid, str(data.get("verdict", "")), str(data.get("comment", "")), str(data.get("by", "")), root=ROOT)
                    if out["status"] == "approved" or out["calendar"]["state"] in ("added", "failed"):
                        if out["status"] == "approved":
                            out["calendar"] = {"state": "adding", "message": "Writing the captions and adding the drafts…"}
                        threading.Thread(target=approvals.after_review, args=(cfg, iid, out["status"]), kwargs={"root": ROOT}, daemon=True).start()
                elif path == "/api/review/calendar":  # try again after a failure
                    threading.Thread(target=approvals.add_to_calendar, args=(cfg, iid), kwargs={"root": ROOT}, daemon=True).start()
                    out = {"ok": True}
                else:  # /api/timeline/posted
                    out = approvals.set_posted(cfg, iid, str(data.get("platform", "")), bool(data.get("posted")), data.get("at") or None, root=ROOT)
                self._json(200, out)
            except approvals.ReviewError as e:
                self._json(400, {"error": str(e)})

        # The Today tab (pipeline/publish.py): what to post today. OWNER 2026-12-09: the owner posts by hand, nothing
        # posts by itself; "Mark posted" goes through /api/timeline/posted.
        def _today_get(self, u) -> None:
            from pipeline import publish
            from pipeline.config import load_config

            from pipeline import analytics

            out = publish.today(load_config(app_config()), root=ROOT)
            # OWNER 2026-12-10 ("add the views to the today tab too"): an old copy of the YouTube numbers is fetched again
            out["refreshing_views"] = analytics.refresh_later(lambda: load_config(app_config()), root=ROOT) or analytics.busy()
            self._json(200, out)

        # OWNER 2026-12-09: the one exception to posting by hand: YouTube through its official API, on the owner's click.
        # Only from this app's own page on this PC (JSON + our Origin): no other website can make this PC post.
        def _today_post(self, path: str, body: bytes) -> None:
            from pipeline import approvals, publish, youtube
            from pipeline.config import load_config

            if not publish.allowed(self.headers.get("Content-Type", ""), self.headers.get("Origin", ""), self.headers.get("Host", "")):
                self._json(403, {"error": "this only works from Shorts Studio's own Today page on this PC"})
                return
            try:
                data = json.loads(body or b"{}")
            except ValueError:
                data = {}
            try:
                if path == "/api/today/youtube":
                    self._json(200, publish.post_youtube(load_config(app_config()), str(data.get("id", "")), root=ROOT))
                elif path == "/api/today/facebook":  # OWNER 2026-12-10: one video per click, Chrome with the saved sign-in
                    self._json(200, publish.post_facebook(load_config(app_config()), str(data.get("id", "")), root=ROOT))
                elif path == "/api/today/reddit":  # OWNER 2026-12-10: one video per click, to the subreddit the owner picked
                    self._json(200, publish.post_reddit(load_config(app_config()), str(data.get("id", "")), str(data.get("subreddit", "")),
                                                        root=ROOT, dry=bool(data.get("check"))))
                elif path == "/api/today/x":  # OWNER 2026-12-10: one video per click, Chrome with the saved sign-in
                    self._json(200, publish.post_x(load_config(app_config()), str(data.get("id", "")), root=ROOT, dry=bool(data.get("check"))))
                elif path == "/api/today/youtube/connect":
                    youtube.client()  # says what is missing in .env
                    youtube.connect_later(ROOT)
                    self._json(200, {"ok": True, "message": "Google's sign-in page is opening in your browser on this PC"})
                else:
                    self._json(404, {"error": "not found"})
            except (publish.PublishError, youtube.YouTubeError, approvals.ReviewError, OSError) as e:
                self._json(400, {"error": str(e)})

        # OWNER 2026-12-07: the Reddit tab (pipeline/reddit.py): engineering notes -> screen-recording script + Reddit
        # post under the owner's Reddit rules. POSTs only from this app's own page (they spend model time).
        def _reddit(self, method: str, u, body: bytes = b"") -> None:
            from pipeline import news, publish, reddit, social
            from pipeline.config import load_config

            cfg = load_config(app_config())
            try:
                if method == "GET":
                    if u.path == "/api/news":  # OWNER 2026-12-07: "Latest news" inside the Reddit tab (pipeline/news.py)
                        rec = news.load(ROOT)
                        self._json(200, {**rec, "stale": news.stale(rec, cfg), "busy": news.busy(), "engine": cfg.llm.engine_for("reddit")})
                        return
                    if u.path == "/api/reddit/item":
                        self._json(200, reddit.load(parse_qs(u.query).get("id", [""])[0], ROOT))
                        return
                    try:
                        nxt = social.labels(social.next_slot(cfg, "reddit", []))
                    except social.CalendarError:
                        nxt = None
                    eng = cfg.llm.engine_for("reddit")
                    self._json(200, {"items": reddit.items(ROOT), "domains": reddit.DOMAINS, "rules": reddit.rules_text(),
                                     "engine": eng, "beats": reddit.BEAT_LABEL, "next": nxt})  # fmt: skip
                    return
                if not publish.allowed(self.headers.get("Content-Type", ""), self.headers.get("Origin", ""), self.headers.get("Host", "")):
                    self._json(403, {"error": "this only works from Shorts Studio's own page on this PC"})
                    return
                data = json.loads(body or b"{}")
                if u.path == "/api/news/refresh":
                    prob = local_model_problem("reddit")
                    if prob:
                        self._json(400, {"error": prob})
                        return
                    self._json(200, news.refresh(cfg, root=ROOT))
                elif u.path == "/api/news/make":  # "Make the video": the topic -> a news short project (then /api/project/analyse)
                    pid = news.make_project(ROOT / APP_RUNS, int(data.get("index", -1)), str(data.get("prompt") or ""),
                                            str(data.get("art_style") or "auto"), root=ROOT)  # fmt: skip
                    self._json(200, {"project": pid})
                elif u.path == "/api/reddit/write":
                    prob = local_model_problem("reddit")
                    if prob:
                        self._json(400, {"error": prob})
                        return
                    rec = reddit.write(cfg, data.get("form") or {}, answers=data.get("answers") or [], rid=data.get("id") or None, root=ROOT)
                    self._json(200, rec)
                elif u.path == "/api/reddit/calendar":
                    self._json(200, reddit.to_calendar(cfg, str(data.get("id", "")), str(data.get("title", "")), data.get("media") or [],
                                                       str(data.get("et", "")), root=ROOT))  # fmt: skip
                else:
                    self._json(404, {"error": "not found"})
            except (reddit.RedditError, news.NewsError, social.CalendarError, ValueError) as e:
                self._json(400, {"error": str(e)})
            except Exception as e:  # noqa: BLE001  (a model that failed: say so, keep the server up)
                self._json(500, {"error": f"the model did not answer: {str(e)[:300]}"})

        def do_GET(self) -> None:  # noqa: N802
            u = urlparse(self.path)
            if u.path in ("/api/reddit", "/api/reddit/item", "/api/news"):
                self._reddit("GET", u)
                return
            if u.path == "/api/today":
                self._today_get(u)
                return
            if u.path in ("/review", "/api/review/items", "/api/review/video", "/api/review/ratios"):
                self._review_get(u)
                return
            if u.path == "/calendar/v1" or u.path.startswith("/calendar/v1/"):
                self._calendar_api("GET", u)
                return
            if u.path in ("/", "/index.html"):
                body = UI_FILE.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)
            elif u.path in ("/postiz-nav.js", "/agent-picker"):  # Postiz's left menu > Content, and the Agent's model picker
                js = u.path.endswith(".js")
                body = (Path(__file__).with_name("postiz_nav.js" if js else "agent_picker.html")).read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "text/javascript; charset=utf-8" if js else "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)
            elif u.path == "/favicon.ico":
                body = (ROOT / "assets" / "app" / "shorts_studio.ico").read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "image/x-icon")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif u.path == "/api/customers":  # OWNER 2026-12-09: the customer site at a glance (this PC only: 8765 is never published)
                from pipeline import customer_app

                self._json(200, customer_app.overview())
            elif u.path == "/api/status":
                self._json(200, {"job": studio.job.view() if studio.job else None, "gpus": gpu_stats()})
            elif u.path == "/api/videos":
                self._json(200, list_videos())
            elif u.path == "/api/scripts":
                try:
                    self._json(200, script_view(parse_qs(u.query).get("v", [""])[0]))
                except (ValueError, OSError, KeyError) as e:
                    self._json(400, {"error": str(e)[:200]})
            elif u.path == "/api/models":
                self._json(200, models_view())
            elif u.path == "/api/looks":
                self._json(200, looks_library())
            elif u.path == "/api/look-thumb":
                try:
                    body = look_thumb(parse_qs(u.query).get("k", [""])[0]).read_bytes()
                except (ValueError, OSError, subprocess.CalledProcessError) as e:
                    self._json(404, {"error": str(e)[:120]})
                    return
                self.send_response(200)
                self.send_header("Content-Type", "image/jpeg")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "max-age=3600")
                self.end_headers()
                self.wfile.write(body)
            elif u.path == "/api/analysed":
                self._json(200, analysed_videos())
            elif u.path in ("/api/calendar/agent", "/qwen-gate/v1/models"):  # can Qwen 3.8 answer the Postiz Agent now?
                from pipeline import qwen_gate
                from pipeline.config import load_config

                if u.path.endswith("/models"):
                    self._json(200, qwen_gate.models_list(load_config(app_config())))
                else:
                    self._json(200, agent_view(bool(studio.job and studio.job.status == "running")))
            elif u.path == "/api/content/media":  # Postiz's Media library, to pick from in "Add content"
                from pipeline import social
                from pipeline.config import load_config

                try:
                    self._json(200, {"media": social.media_library(social.client(load_config(app_config())))})
                except social.CalendarError as e:
                    self._json(400, {"error": str(e)[:400]})
            elif u.path == "/api/content":  # the Content tab: every post of one platform, with caption, media and fields
                from pipeline import social
                from pipeline.config import load_config

                try:
                    self._json(200, social.content(load_config(app_config()), parse_qs(u.query).get("platform", ["linkedin"])[0]))
                except social.CalendarError as e:
                    self._json(400, {"error": str(e)[:400]})
            elif u.path in ("/api/calendar", "/api/calendar/plan"):
                from pipeline.errors import PipelineError
                from pipeline.social import CalendarError

                q = parse_qs(u.query)
                try:
                    self._json(200, calendar_view() if u.path == "/api/calendar" else
                               calendar_plan(q.get("v", [""])[0], q.get("s", [""])[0]))  # fmt: skip
                except (CalendarError, PipelineError, ValueError, OSError, KeyError) as e:
                    self._json(400, {"error": str(e)[:400]})
            elif u.path == "/api/news-scripts":  # OWNER 2026-12-18: the "News scripts" tab (pipeline/newsvideos.py)
                from pipeline import newsvideos

                waiting = pending()
                items = newsvideos.scripts()
                for it in items:
                    it["waiting_ok"] = bool(it["output"]) and it["output"] in waiting
                j = studio.job
                job = ({"video_id": j.video_id, "detail": j.detail, "progress": j.view().get("progress", 0), "eta_s": j.view().get("eta_s", 0)}
                       if j and j.status == "running" else None)  # fmt: skip
                self._json(200, {"scripts": items, "busy": studio.busy() or "", "job": job})
            elif u.path == "/api/self/list":  # OWNER 2026-12-11: the "Self-explanatory videos" tab's earlier videos
                from pipeline import selfvid

                self._json(200, selfvid.listing())
            elif u.path == "/api/self/templates":  # the page offers only the templates this server knows
                from pipeline import selfvid

                self._json(200, list(selfvid.TEMPLATES))
            elif u.path == "/api/projects":  # ?kind=lesson: the "Explain a topic" tab's lessons
                self._json(200, projects_list("lesson" if parse_qs(u.query).get("kind", [""])[0] == "lesson" else "project"))
            elif u.path == "/api/brief":
                try:
                    self._json(200, brief(parse_qs(u.query).get("v", [""])[0]))
                except (ValueError, OSError, KeyError) as e:
                    self._json(400, {"error": f"no analysis for that video yet ({str(e)[:120]})"})
            elif u.path == "/video":
                self._video(parse_qs(u.query).get("f", [""])[0])
            elif u.path.startswith("/api/edit/"):
                self._edit_get(u.path[len("/api/edit/"):], parse_qs(u.query))
            elif u.path.startswith("/api/colours/"):
                self._colours_get(u.path[len("/api/colours/"):], parse_qs(u.query))
            else:
                self._json(404, {"error": "not found"})

        def _edit_get(self, what: str, q: dict) -> None:
            from pipeline import editor

            key = q.get("k", [""])[0]
            try:
                if what == "shorts":
                    self._json(200, editor.editable_shorts())
                elif what == "load":
                    self._json(200, editor.describe(key))
                elif what in ("thumb", "preview"):
                    f = editor.thumb(key, float(q.get("t", ["0"])[0])) if what == "thumb" else editor.upload_preview(key, q.get("p", [""])[0])
                    body = f.read_bytes()
                    self.send_response(200)
                    self.send_header("Content-Type", "image/jpeg" if f.suffix == ".jpg" else "image/png")
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    self.wfile.write(body)
                else:
                    self._json(404, {"error": "not found"})
            except (ValueError, OSError, StopIteration) as e:
                self._json(400, {"error": str(e)[:300]})

        def _colours_get(self, what: str, q: dict) -> None:
            from pipeline import house_edit

            key = q.get("k", [""])[0]
            try:
                if what == "shorts":
                    self._json(200, house_edit.shorts())
                elif what == "load":
                    self._json(200, house_edit.describe(key))
                elif what == "picture":
                    body, ctype = house_edit.picture(key, q.get("id", [""])[0])
                    self.send_response(200)
                    self.send_header("Content-Type", ctype)
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    self.wfile.write(body)
                else:
                    self._json(404, {"error": "not found"})
            except (ValueError, OSError, KeyError) as e:
                self._json(400, {"error": str(e)[:300]})

        def _colours_post(self, what: str, raw: bytes) -> None:
            from pipeline import house_edit

            try:
                data = json.loads(raw or b"{}")
                key = str(data.get("k", ""))
                if what == "save":
                    self._json(200, house_edit.save(key, data.get("palette"), data.get("art_colors")))
                elif what == "revert":
                    house_edit.revert(key)
                    self._json(200, {"ok": True})
                elif what == "render":
                    house_edit.save(key, data.get("palette"), data.get("art_colors"))
                    self._json(*studio.start_colours(key, restart=bool(data.get("restart"))))
                else:
                    self._json(404, {"error": "not found"})
            except (ValueError, OSError, KeyError) as e:
                self._json(400, {"error": str(e)[:300]})

        def _edit_post(self, what: str, q: dict, raw: bytes) -> None:
            from pipeline import editor

            try:
                if what == "upload":  # raw file bytes, ?k=<short>&kind=image|video|audio
                    root, vid, sid = editor.resolve(q.get("k", [""])[0])
                    kind = q.get("kind", ["image"])[0]
                    limit = {"image": 40, "video": 600, "audio": 150}.get(kind, 40)
                    if len(raw) > limit * 1_000_000:
                        raise ValueError(f"the file is larger than {limit} MB")
                    path = editor.save_upload(ROOT / root / vid / "studio" / sid, raw, kind)
                    self._json(200, {"upload": path})
                    return
                data = json.loads(raw or b"{}")
                root, vid, sid = editor.resolve(str(data.get("k", "")))
                sdir = ROOT / root / vid / "studio" / sid
                if what == "save":
                    self._json(200, {"edits": editor.save_edits(sdir, data.get("edits") or {})})
                elif what == "revert":
                    editor.revert(sdir)
                    self._json(200, {"ok": True})
                elif what == "render":
                    if data.get("edits") is not None:
                        editor.save_edits(sdir, data["edits"])
                    self._json(*studio.start_edit(str(data["k"])))
                else:
                    self._json(404, {"error": "not found"})
            except (ValueError, OSError, KeyError) as e:
                self._json(400, {"error": str(e)[:300]})

        def do_POST(self) -> None:  # noqa: N802
            u = urlparse(self.path)
            n = int(self.headers.get("Content-Length") or 0)
            if u.path.startswith("/calendar/v1/"):
                self._calendar_api("POST", u, self.rfile.read(n) if n else b"")
                return
            if u.path.startswith("/api/today/"):
                self._today_post(u.path, self.rfile.read(n) if n else b"")
                return
            if u.path.startswith("/api/reddit/") or u.path in ("/api/news/refresh", "/api/news/make"):
                self._reddit("POST", u, self.rfile.read(n) if n else b"")
                return
            if u.path == "/api/news-scripts/run":  # OWNER 2026-12-17: the n8n weekday trigger
                self._news_scripts_run(self.rfile.read(n) if n else b"")
                return
            if u.path.startswith("/api/edit/"):
                self._edit_post(u.path[len("/api/edit/"):], parse_qs(u.query), self.rfile.read(n) if n else b"")
                return
            if u.path.startswith("/api/colours/"):
                self._colours_post(u.path[len("/api/colours/"):], self.rfile.read(n) if n else b"")
                return
            if u.path.startswith("/qwen-gate/v1/"):  # Postiz's Agent -> local Qwen 3.8 (only when there is room)
                from pipeline import qwen_gate
                from pipeline.config import load_config

                from pipeline import agent_llm

                raw = self.rfile.read(n) if n else b""
                busy = bool(studio.job and studio.job.status == "running")
                path = u.path[len("/qwen-gate/v1"):]
                try:  # kept for debugging (local only); "@claude ..." in the chat switches the Agent's model
                    body = json.loads(raw or b"{}")
                    keep = agent_llm.last_request_file()
                    keep.parent.mkdir(parents=True, exist_ok=True)
                    keep.write_text(json.dumps({"path": path, "body": body}, indent=1), encoding="utf-8")
                    pick = agent_llm.switch_in_chat(path, body)
                    if pick and pick != load_config(app_config()).social.agent_engine:
                        save_agent_engine(pick, busy)
                except (ValueError, OSError, AttributeError):
                    pass
                code, headers, chunks = qwen_gate.handle(load_config(app_config()), path, raw, job_running=busy)
                self.send_response(code)
                for k, v in headers.items():
                    self.send_header(k, v)
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                try:
                    for c in chunks:
                        self.wfile.write(c)
                        self.wfile.flush()
                except OSError:
                    pass  # Postiz closed the stream
                self.close_connection = True
                return
            if u.path == "/api/calendar/media":  # raw file bytes, ?name=<file name> -> straight into Postiz's media library
                from pipeline import social
                from pipeline.config import load_config

                try:
                    pz = social.client(load_config(app_config()))
                    self._json(200, social.upload_media(pz, parse_qs(u.query).get("name", ["file"])[0], self.rfile.read(n) if n else b""))
                except (social.CalendarError, ValueError, OSError) as e:
                    self._json(400, {"error": str(e)[:400]})
                return
            if u.path == "/api/self/upload":  # OWNER 2026-12-11: the owner's recording, raw bytes, ?s=<id>&name=<file name>
                from pipeline import selfvid

                q = parse_qs(u.query)
                try:  # streamed to disk in 1 MB pieces: a recording can be a few hundred MB
                    f = selfvid.save_upload(q.get("s", [""])[0], q.get("name", ["video.mp4"])[0], self.rfile, n)
                    self._json(200, {"ok": True, "file": f.name, "mb": round(f.stat().st_size / 1e6, 1)})
                except (ValueError, OSError) as e:
                    self.close_connection = True  # the rest of the body (if any) is not read
                    self._json(400, {"error": str(e)[:300]})
                return
            if u.path == "/api/project/upload":  # raw file bytes, ?p=<project>&name=<file name>
                q = parse_qs(u.query)
                try:
                    self._json(200, save_project_upload(q.get("p", [""])[0], q.get("name", ["file"])[0], self.rfile.read(n) if n else b""))
                except (ValueError, OSError) as e:
                    self._json(400, {"error": str(e)[:300]})
                return
            try:
                data = json.loads(self.rfile.read(n) or b"{}")
            except ValueError:
                data = {}
            if self.path in ("/api/review/verdict", "/api/review/calendar", "/api/timeline/posted"):  # OWNER 2026-12-04
                self._review_post(self.path, data if isinstance(data, dict) else {})
                return
            if self.path == "/api/generate":  # step 1: download, transcribe, analyse (then the owner reads the brief)
                self._json(*studio.start(str(data.get("url", ""))))
            elif self.path == "/api/project/create":  # a LinkedIn project short: name, voice, links, text (files follow)
                try:
                    self._json(200, create_project(data))
                except (ValueError, OSError) as e:
                    self._json(400, {"error": str(e)[:300]})
            elif self.path == "/api/self/create":  # OWNER 2026-12-11: a self-explanatory video: name, pictures, rotation
                from pipeline import selfvid

                try:
                    self._json(200, {"id": selfvid.create(str(data.get("name", "")), str(data.get("pictures", "qwen")),
                                                          str(data.get("rotate", "auto")), str(data.get("gaze", "fix")),
                                                          template=str(data.get("template", "box")))})
                except (ValueError, OSError) as e:
                    self._json(400, {"error": str(e)[:300]})
            elif self.path in ("/api/news-scripts/attach", "/api/news-scripts/queue", "/api/news-scripts/mark"):
                # OWNER 2026-12-18: a news script's recording -> the Self-explanatory pipeline, one at a time
                from pipeline import newsvideos

                key = str(data.get("key", ""))
                try:
                    if self.path.endswith("attach"):
                        self._json(200, {"id": newsvideos.attach(key, str(data.get("template", newsvideos.TEMPLATE)), str(data.get("pictures", "qwen")))})
                    elif self.path.endswith("queue"):
                        self._json(200, newsvideos.queue(key))
                    else:
                        self._json(200, newsvideos.mark(key, bool(data.get("done"))))
                except (ValueError, OSError) as e:
                    self._json(400, {"error": str(e)[:300]})
            elif self.path == "/api/self/start":  # ... after the upload: make it
                self._json(*studio.start_self(str(data.get("id", ""))))
            elif self.path == "/api/project/analyse":  # read the files, Claude's project brief (then the same brief page)
                self._json(*studio.start_project(str(data.get("project", ""))))
            elif self.path in ("/api/final/keep", "/api/final/discard"):  # OWNER 2026-12-07: a made video, Keep or Discard
                from pipeline import publish

                if not publish.allowed(self.headers.get("Content-Type", ""), self.headers.get("Origin", ""), self.headers.get("Host", "")):
                    self._json(403, {"error": "this only works from Shorts Studio's own page on this PC"})
                    return
                try:
                    name = Path(str(data.get("name", ""))).name
                    self._json(200, keep_video(name) if self.path.endswith("keep") else discard_video(name))
                except (ValueError, OSError) as e:
                    self._json(400, {"error": str(e)[:300]})
            elif self.path == "/api/reanalyze":  # the owner's notes -> Claude reads the transcript again, picks again
                self._json(*studio.reanalyze(str(data.get("video", "")), str(data.get("notes", ""))))
            elif self.path == "/api/make":  # step 2: write the scripts (step "script"), then make the video (step "video")
                picked, design, step = data.get("shorts"), data.get("design"), str(data.get("step") or "all")
                self._json(*studio.make_short(str(data.get("video", "")), [str(x) for x in picked] if isinstance(picked, list) else None,
                                              design if isinstance(design, dict) else None, step if step in ("all", "script", "video") else "all"))  # fmt: skip
            elif self.path == "/api/models":
                try:
                    self._json(200, save_models(data.get("engines") or {}, data.get("thinking"), data.get("pictures_by")))
                except ValueError as e:
                    self._json(400, {"error": str(e)})
            elif self.path in ("/api/scripts/save", "/api/scripts/revert"):
                try:
                    vid, sid = str(data.get("video", "")), str(data.get("short", ""))
                    lint = save_script(vid, sid, data) if self.path.endswith("save") else revert_script(vid, sid)
                    self._json(200, {"lint": lint})
                except (ValueError, KeyError, OSError) as e:
                    self._json(400, {"error": str(e)[:300]})
            elif self.path == "/api/content/add":  # the Content tab: one draft (a short, pictures, a carousel ...)
                from pipeline import social
                from pipeline.config import load_config
                from pipeline.errors import PipelineError

                try:
                    self._json(200, {"added": social.add_content(load_config(app_config()), data, root=ROOT)})
                except (social.CalendarError, PipelineError, ValueError, OSError, KeyError) as e:
                    self._json(400, {"error": str(e)[:600]})
            elif self.path == "/api/calendar/auto":  # the owner's switch: new shorts go into the calendar by themselves
                st = app_settings()
                st["auto_calendar"] = bool(data.get("on"))
                f = ROOT / APP_RUNS / SETTINGS
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_text(json.dumps(st, indent=1), encoding="utf-8")
                self._json(200, {"auto": auto_calendar_on()})
            elif self.path == "/api/calendar/agent":  # the owner picks the Postiz Agent's model
                try:
                    self._json(200, save_agent_engine(str(data.get("engine", "")), bool(studio.job and studio.job.status == "running")))
                except ValueError as e:
                    self._json(400, {"error": str(e)[:300]})
            elif self.path == "/api/calendar/compose":  # the owner's own post: drafts on the ticked platforms
                from pipeline import social
                from pipeline.config import load_config

                try:
                    posts = [x for x in data.get("posts") or [] if isinstance(x, dict)]
                    self._json(200, {"added": social.compose(load_config(app_config()), posts, data.get("media") or [], root=ROOT)})
                except (social.CalendarError, ValueError, OSError, KeyError) as e:
                    self._json(400, {"error": str(e)[:600]})
            elif self.path in ("/api/calendar/texts", "/api/calendar/send"):  # drafts only: Postiz never publishes them
                from pipeline import social
                from pipeline.config import load_config

                try:
                    vid, sid = str(data.get("video", "")), str(data.get("short", ""))
                    if self.path.endswith("texts"):
                        social.save_texts(vid, sid, data.get("texts") or {}, ROOT)
                        self._json(200, {"ok": True})
                    else:
                        items = [x for x in data.get("items") or [] if isinstance(x, dict)]
                        self._json(200, {"sent": social.send(load_config(app_config()), vid, sid, items, root=ROOT)})
                except (social.CalendarError, ValueError, OSError, KeyError) as e:
                    self._json(400, {"error": str(e)[:400]})
            elif self.path == "/api/stop":
                self._json(200, studio.stop())
            else:
                self._json(404, {"error": "not found"})

        def _video(self, name: str) -> None:
            p = SHORTS_DIR / Path(name).name  # only files directly in Downloads/Shorts
            if not name or Path(name).name != name or p.suffix.lower() != ".mp4" or not p.is_file():
                self._json(404, {"error": "no such video"})
                return
            self._mp4(p)

        def _mp4(self, p: Path) -> None:
            size = p.stat().st_size
            rng = parse_range(self.headers.get("Range"), size)
            start, end = rng if rng else (0, size - 1)
            self.send_response(206 if rng else 200)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(end - start + 1))
            if rng:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.end_headers()
            try:
                with p.open("rb") as f:
                    f.seek(start)
                    left = end - start + 1
                    while left > 0:
                        chunk = f.read(min(1 << 20, left))
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        left -= len(chunk)
            except (ConnectionResetError, BrokenPipeError, ConnectionAbortedError):
                pass  # the player seeks by dropping a request and asking for another range

    return Handler


def hide_child_consoles() -> None:
    """Every program the server starts (nvidia-smi each status poll, powershell, taskkill, the pipeline) gets no
    console window. Without this, a server started without a console of its own (pythonw.exe) makes Windows open a
    terminal window for each of them, popping up behind the app every few seconds."""
    if os.name != "nt" or getattr(subprocess.Popen, "_no_window", False):
        return
    flag = subprocess.CREATE_NO_WINDOW
    real_init = subprocess.Popen.__init__

    def init(self, *args, creationflags: int = 0, **kw):  # type: ignore[no-untyped-def]
        if not creationflags & (subprocess.CREATE_NEW_CONSOLE | subprocess.DETACHED_PROCESS):
            creationflags |= flag
        real_init(self, *args, creationflags=creationflags, **kw)

    subprocess.Popen.__init__ = init  # type: ignore[method-assign]
    subprocess.Popen._no_window = True  # type: ignore[attr-defined]


def serve(port: int = 8765) -> None:
    """The app server, running until it is stopped (started in the background by `launch` / at Windows sign-in). It
    does not depend on the app window: closing the window never interrupts a short being made."""
    hide_child_consoles()
    studio = Studio()
    srv = ThreadingHTTPServer(("127.0.0.1", port), make_handler(studio))
    if port == 8765:  # the read-only shorts gallery for the tailnet runs next to the real app server (pipeline/gallery.py)
        from pipeline import gallery

        gallery.start(studio=studio)
        # OWNER 2026-12-09: the customer site (logins, Free + Premium, its own queue), 127.0.0.1:customers.port
        from pipeline import customer_app

        try:
            customer_app.start(studio=studio)
        except Exception as e:  # noqa: BLE001 - the owner's app must start even if the customer site can't
            print(f"customer site not started: {e!r}", flush=True)
        # OWNER 2026-12-18: news-script recordings wait their turn and are made one by one (pipeline/newsvideos.py)
        from pipeline import newsvideos

        newsvideos.worker(studio)
        # OWNER 2026-12-18 ("add the catch up"): a daily news script missed at 7:00 New York time (PC off / not signed
        # in, so n8n could not ask) is written when the app is up again
        from pipeline import newsscripts
        from pipeline.config import load_config

        newsscripts.catch_up(lambda: load_config(app_config()), log=lambda m: print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {m}", flush=True))
    print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} Shorts Studio server on http://127.0.0.1:{port}/", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    srv.shutdown()
