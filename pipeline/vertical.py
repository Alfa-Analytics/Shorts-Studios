"""9:16 copies for Instagram (OWNER 2026-12-16: "for instagram videos when i download them or when we post them - i
want nine ratio sixteen").

A LinkedIn project short is rendered 4:5 (1080x1350). Stage 07 also builds the same short as a 9:16 HyperFrames
project (house/<sid>/project, next to project_4x5), and every edit rebuilds both, so the 9:16 copy is that project
rendered as it is, with the edit's cut (house/<sid>/overrides.json) applied the same way as the 4:5 video. No GPU and no
Claude: about a minute of CPU per video. Copies live in runs_app/gallery/ig/, one per file version (gallery._key), made
by one low-priority background worker that waits while a Shorts Studio job runs (`BUSY`). Videos that are already 9:16
are used as they are.
"""

from __future__ import annotations

import os
import subprocess
import threading
import time
from pathlib import Path

from pipeline import ROOT

IG_W, IG_H = 1080, 1920
_LOCK = threading.Lock()
_QUEUE: list[tuple[Path, Path, str]] = []
_QLOCK = threading.Lock()
BUSY = None  # set by gallery.start: () -> bool, True while a Shorts Studio job runs (the worker waits)
STALE_S = 900  # the 9:16 project must be built within 15 min of the 4:5 one (else it is from an older version)


def _cache() -> Path:
    from pipeline import gallery

    return gallery.CACHE


def is_vertical(f: Path, cache: Path | None = None) -> bool:
    """Is the video 9:16? From the gallery's saved probe when there is one, else ffprobe (nothing saved)."""
    import json

    from pipeline import gallery

    c = cache or _cache()
    if (c / f"{gallery._key(f)}.json").exists():
        p = gallery._probe(f, c)
    else:
        try:
            r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height", "-of", "json", str(f)],
                               capture_output=True, text=True, timeout=30)  # fmt: skip
            p = (json.loads(r.stdout or "{}").get("streams") or [{}])[0]
        except (OSError, ValueError, subprocess.SubprocessError):
            p = {}
    w, h = p.get("width") or 0, p.get("height") or 0
    return bool(w and h) and abs(w / h - IG_W / IG_H) < 0.01


def copy_file(f: Path, cache: Path | None = None) -> Path:
    from pipeline import gallery

    return (cache or _cache()) / "ig" / f"{gallery._key(f)}.mp4"


def ready(f: Path, cache: Path | None = None) -> Path | None:
    """The file to post on Instagram: the video itself when it is 9:16, else its 9:16 copy once made (else None)."""
    if is_vertical(f, cache):
        return f
    out = copy_file(f, cache)
    return out if out.exists() else None


def source_of(f: Path, root: Path = ROOT) -> tuple[Path, str] | None:
    """(run dir, short id) of a Desktop video, from the '(<run id>)' and 's01' in its name."""
    from pipeline import gallery

    p = gallery.parse_name(f.name)
    d = gallery._run_dir(p["vid"], root)
    return (d, p["sid"]) if d and p["sid"] else None


def project(run_dir: Path, sid: str) -> Path | None:
    """The short's 9:16 HyperFrames project, if it is there and as new as its 4:5 one."""
    hd = run_dir / "house" / sid
    p, p45 = hd / "project" / "index.html", hd / "project_4x5" / "index.html"
    if not p.exists():
        return None
    if p45.exists() and p45.stat().st_mtime - p.stat().st_mtime > STALE_S:
        return None
    return p.parent


def can_make(f: Path, run_dir: Path | None, sid: str | None, cache: Path | None = None) -> bool:
    return bool(run_dir and sid) and not is_vertical(f, cache) and project(run_dir, sid) is not None


def make(f: Path, run_dir: Path, sid: str, cache: Path | None = None, *, run=None, log=None) -> Path | None:
    """Render the 9:16 copy of `f` (blocking, ~1 min). None when it can't be made."""
    from pipeline import video_edit
    from pipeline.doctor import hyperframes_bin
    from pipeline.tools import find_exe

    run = run or subprocess.run
    if is_vertical(f, cache):
        return f
    out = copy_file(f, cache)
    if out.exists():
        return out
    proj = project(run_dir, sid)
    if proj is None:
        return None
    with _LOCK:
        if out.exists():
            return out
        out.parent.mkdir(parents=True, exist_ok=True)
        full = out.with_name(out.stem + ".full.mp4")
        tmp = out.with_name(out.stem + ".part.mp4")
        quality, fps = "looks", 30
        try:
            from pipeline.gallery import _cfg

            c = _cfg()
            quality, fps = c.video.render_quality, c.video.fps
        except Exception:  # noqa: BLE001  (the defaults are fine)
            pass
        flags = (0x00004000 | 0x08000000) if os.name == "nt" else 0  # below-normal priority, no console window
        try:
            r = run([hyperframes_bin(), "render", "--quality", str(quality), "--fps", str(fps), "--output", str(full)], cwd=str(proj),
                    capture_output=True, text=True, encoding="utf-8", errors="replace", env={**os.environ, "CI": "1"},
                    timeout=1800, creationflags=flags)  # fmt: skip
            if getattr(r, "returncode", 1) != 0 or not full.exists():
                if log:
                    log.warning("9:16 copy of %s failed: %s", f.name, ((r.stdout or "") + (r.stderr or ""))[-400:])
                return None
            hd = run_dir / "house" / sid
            over = video_edit._json(hd / "overrides.json", {})
            cut = over.get("cut") or {}
            if cut:
                from pipeline.gallery import _probe

                total = float(_probe(full, hd / "probe").get("duration") or 0)
                ranges = video_edit.keep_ranges(total, cut, video_edit.scene_times({"hd": hd, "run": run_dir, "sid": sid}))
                video_edit.apply_cut(full, tmp, ranges, total, find_exe("ffmpeg") or "ffmpeg")
            else:
                full.replace(tmp)
            tmp.replace(out)
        except (OSError, subprocess.SubprocessError, RuntimeError) as e:
            if log:
                log.warning("9:16 copy of %s failed: %s", f.name, e)
            return None
        finally:
            full.unlink(missing_ok=True)
            tmp.unlink(missing_ok=True)
    return out if out.exists() else None


def queued(f: Path) -> bool:
    with _QLOCK:
        return any(x[0] == f for x in _QUEUE)


def _drain(cache: Path | None) -> None:
    while True:
        with _QLOCK:
            if not _QUEUE:
                return
            f, d, sid = _QUEUE[0]
        try:
            while BUSY is not None and BUSY():  # never next to the owner's own job
                time.sleep(30)
            if f.exists():
                make(f, d, sid, cache)
        except Exception:  # noqa: BLE001  (one bad file never stops the others)
            pass
        finally:
            with _QLOCK:
                _QUEUE.pop(0)


def later(f: Path, cache: Path | None = None, root: Path = ROOT) -> bool:
    """Queue the 9:16 copy of a Desktop video (one background worker makes them in order). True when queued or made."""
    if is_vertical(f, cache) or copy_file(f, cache).exists():
        return True
    src = source_of(f, root)
    if not src or not can_make(f, *src, cache):
        return False
    with _QLOCK:
        if any(x[0] == f for x in _QUEUE):
            return True
        _QUEUE.append((f, *src))
        first = len(_QUEUE) == 1
    if first:
        threading.Thread(target=_drain, args=(cache,), name="instagram-9x16", daemon=True).start()
    return True


def state(f: Path, cache: Path | None = None, root: Path = ROOT) -> str:
    """'same' (already 9:16) | 'ready' | 'making' | 'none' (no 9:16 project for it)."""
    if is_vertical(f, cache):
        return "same"
    if copy_file(f, cache).exists():
        return "ready"
    return "making" if later(f, cache, root) else "none"


def for_instagram(f: Path, run_dir: Path | None = None, sid: str | None = None, cache: Path | None = None, root: Path = ROOT) -> Path:
    """The file to upload for an Instagram draft: the 9:16 copy (made now if needed), else the file itself."""
    if is_vertical(f, cache):
        return f
    if not (run_dir and sid):
        src = source_of(f, root)
        if src:
            run_dir, sid = src
    if run_dir and sid:
        got = make(f, run_dir, sid, cache)
        if got:
            return got
    return f
