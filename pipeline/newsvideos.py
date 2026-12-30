"""OWNER 2026-12-18: the "News scripts" tab. The daily news scripts (pipeline/newsscripts.py, written to
runs_app/news_scripts/<YYYY-MM-DD>/) are listed for the owner to record; next to each script the owner uploads the
recording of themselves reading it, and that recording goes through the Self-explanatory pipeline (pipeline/selfvid.py)
on its own: one video at a time, the next one starting when Shorts Studio is free. A script can also be marked done by
hand (recorded elsewhere, or skipped).

State per script lives in runs_app/news_scripts/videos.json, keyed "<date>/<file>.md" (a same-day re-run of the script
writer replaces the .md files, never this file):
  {"run": "sv...", "status": "uploading|queued|making|made|failed", "template", "pictures", "at", "queued_at",
   "output": "<file in Downloads\\Shorts>", "error", "done": bool, "done_at"}
"""

from __future__ import annotations

import json
import re
import threading
import time
from pathlib import Path

from pipeline import ROOT, newsscripts, selfvid

STATE = "videos.json"
KEY_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})/([a-z0-9][a-z0-9-]{0,120}\.md)$")
_LOCK = threading.Lock()


def folder(root: Path = ROOT) -> Path:
    return root / "runs_app" / newsscripts.DIR


def _state_file(root: Path) -> Path:
    return folder(root) / STATE


def state(root: Path = ROOT) -> dict:
    try:
        d = json.loads(_state_file(root).read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(d: dict, root: Path) -> None:
    f = _state_file(root)
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, indent=1), encoding="utf-8")
    tmp.replace(f)


def _update(key: str, root: Path, **kw) -> dict:
    with _LOCK:
        d = state(root)
        e = d.setdefault(key, {})
        e.update(kw)
        _save(d, root)
        return dict(e)


def scripts(root: Path = ROOT) -> list[dict]:
    """Every script of every day, newest day first (in each day: the index's order), with its video state."""
    st = state(root)
    out = []
    days = sorted((p for p in folder(root).glob("*/index.json") if re.fullmatch(r"\d{4}-\d{2}-\d{2}", p.parent.name)),
                  key=lambda p: p.parent.name, reverse=True)  # fmt: skip
    for idx in days:
        day = idx.parent.name
        try:
            data = json.loads(idx.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for dom in data.get("domains") or []:
            for s in dom.get("scripts") or []:
                file = str(s.get("file") or "")
                key = f"{day}/{file}"
                if not KEY_RE.match(key) or not (idx.parent / file).exists():
                    continue
                text = str(s.get("script") or "")
                srcs = [{"title": str(x.get("title") or ""), "url": str(x.get("url") or ""), "source": str(x.get("source") or "")}
                        for x in s.get("sources") or [] if isinstance(x, dict)]  # fmt: skip
                out.append({"key": key, "date": day, "domain": str(dom.get("domain") or ""), "title": str(s.get("title") or ""),
                            "hook": str(s.get("hook") or ""), "script": text, "words": len(text.split()), "sources": srcs,
                            **_view(st.get(key) or {})})  # fmt: skip
    return out


def _view(e: dict) -> dict:
    """What the tab shows for one script's video."""
    status = e.get("status") or ""
    if status == "uploading" and time.time() - float(e.get("at") or 0) > 3 * 3600:
        status = ""  # an upload that never finished: offer the upload again
    return {"status": status, "run": e.get("run") or "", "template": e.get("template") or "box", "pictures": e.get("pictures") or "qwen",
            "queued_at": float(e.get("queued_at") or 0), "output": e.get("output") or "", "error": e.get("error") or "", "done": bool(e.get("done")), "done_at": e.get("done_at") or ""}  # fmt: skip


def _script(key: str, root: Path) -> dict:
    if not KEY_RE.match(key or ""):
        raise ValueError("not a news script")
    for s in scripts(root):
        if s["key"] == key:
            return s
    raise ValueError("that script is not in runs_app/news_scripts any more")


# OWNER 2026-12-30: a news script's recording gets the head-out-of-the-box style (the wide violet panel, one border around the video)
TEMPLATE = "out"


def attach(key: str, template: str = TEMPLATE, pictures: str = "qwen", root: Path = ROOT) -> str:
    """Start a recording for this script: a new Self-explanatory run named after it (the upload follows)."""
    s = _script(key, root)
    if s["status"] in ("queued", "making"):
        raise ValueError("this script's video is already waiting or being made")
    vid = selfvid.create(s["title"], pictures, "auto", "fix", root=root, template=template)
    _update(key, root, run=vid, status="uploading", template=template, pictures=pictures, at=time.time(), output="", error="")
    return vid


def queue(key: str, root: Path = ROOT) -> dict:
    """The upload arrived: the video waits for its turn (the app's worker starts it when Shorts Studio is free)."""
    s = _script(key, root)
    vid = s["run"]
    if not vid:
        raise ValueError("upload the recording first")
    d = selfvid.run_dir(vid, root)
    if not selfvid.is_self(d) or not selfvid.meta(d).get("source"):
        raise ValueError("the recording did not arrive; upload it again")
    return _update(key, root, status="queued", queued_at=time.time(), error="")


def mark(key: str, done: bool, root: Path = ROOT) -> dict:
    _script(key, root)
    return _update(key, root, done=bool(done), done_at=time.strftime("%Y-%m-%d") if done else "")


def next_queued(root: Path = ROOT) -> tuple[str, str] | None:
    """(key, run id) of the oldest script waiting for its video."""
    waiting = [(float(e.get("queued_at") or 0), k, e.get("run") or "") for k, e in state(root).items() if e.get("status") == "queued"]
    if not waiting:
        return None
    _, key, vid = min(waiting)
    return key, vid


def making(root: Path = ROOT) -> list[tuple[str, str]]:
    return [(k, e.get("run") or "") for k, e in state(root).items() if e.get("status") == "making"]


def set_status(key: str, status: str, root: Path = ROOT, **kw) -> dict:
    extra = {"done": True, "done_at": time.strftime("%Y-%m-%d")} if status == "made" else {}
    return _update(key, root, status=status, **extra, **kw)


def tick(studio, root: Path = ROOT) -> str | None:
    """One step of the app's worker: settle a finished video, then start the next waiting one if Shorts Studio is free.
    Returns what it did (for the log), or None."""
    job = studio.job
    for key, vid in making(root):
        if job and job.video_id == vid and job.status == "running":
            return None  # still being made
        if job and job.video_id == vid and job.status == "done":
            set_status(key, "made", root, output=job.output or "")
            return f"made {key}"
        mp4 = selfvid.run_dir(vid, root) / "out" / "s01.mp4"
        if job and job.video_id == vid:
            set_status(key, "failed", root, error=(job.error or f"the video stopped ({job.status})")[:300])
        elif mp4.exists():  # the app restarted after the video was made
            set_status(key, "made", root)
        else:
            set_status(key, "failed", root, error="the app restarted while this video was being made; upload again to retry")
        return f"settled {key}"
    nxt = next_queued(root)
    if not nxt or studio.busy():
        return None
    key, vid = nxt
    code, body = studio.start_self(vid)
    if code == 200:
        set_status(key, "making", root)
        return f"started {key}"
    if code == 400:  # the run is broken (no recording): nothing to wait for
        set_status(key, "failed", root, error=str(body.get("error") or "could not start")[:300])
    return None  # 409: something else runs or a local model is loaded; try again on the next tick


def worker(studio, every: float = 15.0, root: Path = ROOT) -> threading.Thread:
    def loop():
        while True:
            try:
                tick(studio, root)
            except Exception:  # noqa: BLE001 - the worker must never die; the next tick tries again
                pass
            time.sleep(every)

    t = threading.Thread(target=loop, name="news-videos", daemon=True)
    t.start()
    return t
