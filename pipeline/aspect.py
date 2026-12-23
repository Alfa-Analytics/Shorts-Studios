"""Every video in four aspect ratios (OWNER 2026-12-23: "there should be an option to download the videos in different
aspect ratios - our system should be designed in such a way").

RATIOS: 9:16 (Reels, Shorts, TikTok), 4:5 (LinkedIn, Instagram feed), 1:1 (square posts), 16:9 (YouTube, LinkedIn,
websites). A video's own ratio is downloaded as it is. Any other ratio is a COPY, made once per file version when someone
asks for it (runs_app/gallery/ratio/<key>.<ratio>.<TAG>.mp4), by one low-priority background worker that never renders
next to another copy (vertical._LOCK) or the owner's own job (vertical.BUSY):

- 9:16 of a video with a design = the Instagram 9:16 copy (pipeline/vertical.py: safe margins, the one white).
- a short with a house design (lessons, LinkedIn projects, news, podcast house shorts) is REBUILT in that frame from its
  saved design (`house.make(keep=True, frames=(ratio,))`, on a temporary copy of the run: the short never changes; its
  own colours, its text and colour edits, no Claude, no GPU), rendered by HyperFrames, then the editor's cut is applied.
  The design places the 9:16 layout in the frame's content box (house.FIT): nothing reflows, nothing can spill over.
- any other video (self-explanatory videos, studio podcast shorts, full-screen designs) = ffmpeg: the video whole and
  centred on a blurred, darkened copy of itself filling the frame (nothing is cropped away).
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import threading
import time
from pathlib import Path

from pipeline import ROOT

RATIOS = {
    "9x16": {"label": "9:16", "size": (1080, 1920), "for": "Reels, Shorts, TikTok"},
    "4x5": {"label": "4:5", "size": (1080, 1350), "for": "LinkedIn, Instagram feed"},
    "1x1": {"label": "1:1", "size": (1080, 1080), "for": "Square posts"},
    "16x9": {"label": "16:9", "size": (1920, 1080), "for": "YouTube, LinkedIn, websites"},
}
TAG = "v1"  # in the copy's file name: bump it when copies must be made again
_QUEUE: list[tuple[Path, str]] = []
_QLOCK = threading.Lock()
log = logging.getLogger("aspect")


def _cache() -> Path:
    from pipeline import gallery

    return gallery.CACHE


def native(f: Path, cache: Path | None = None) -> str | None:
    """The ratio the file already is ('9x16' ...), None when it matches none of them."""
    from pipeline import gallery

    p = gallery._probe(f, cache or _cache())
    w, h = p.get("width") or 0, p.get("height") or 0
    if not (w and h):
        return None
    return next((r for r, v in RATIOS.items() if abs(w / h - v["size"][0] / v["size"][1]) < 0.01), None)


def copy_file(f: Path, ratio: str, cache: Path | None = None) -> Path:
    from pipeline import gallery

    return (cache or _cache()) / "ratio" / f"{gallery._key(f)}.{ratio}.{TAG}.mp4"


def download_name(f: Path, ratio: str) -> str:
    return f"{f.stem} ({RATIOS[ratio]['label'].replace(':', 'x')}).mp4"


def design_of(f: Path, root: Path = ROOT) -> tuple[Path, str] | None:
    """(run dir, short id) when the video has a house design that can be built in another frame."""
    from pipeline import vertical

    src = vertical.source_of(f, root)
    if not src:
        return None
    plan = src[0] / "house" / src[1] / "plan.json"
    try:
        look = json.loads(plan.read_text(encoding="utf-8")).get("look") or {}
    except (OSError, ValueError):
        return None
    return None if look.get("format") == "fullscreen" else src


def ready(f: Path, ratio: str, cache: Path | None = None, root: Path = ROOT) -> Path | None:
    """The file to download in that ratio, or None while it isn't made yet."""
    from pipeline import vertical

    if native(f, cache) == ratio:
        return f
    if ratio == "9x16":
        ig = vertical.ready(f, cache, root)  # the Instagram 9:16 copy (or the video itself, already 9:16 without a design)
        if ig is not None:
            return ig
    out = copy_file(f, ratio, cache)
    return out if out.exists() else None


def queued(f: Path, ratio: str) -> bool:
    from pipeline import vertical

    with _QLOCK:
        if (f, ratio) in _QUEUE:
            return True
    return ratio == "9x16" and vertical.queued(f)


def state(f: Path, ratio: str, cache: Path | None = None, root: Path = ROOT) -> str:
    """'same' (the video itself) | 'ready' | 'making' | 'can' (made when someone asks)."""
    if native(f, cache) == ratio:
        return "same"
    if ready(f, ratio, cache, root) is not None:
        return "ready"
    return "making" if queued(f, ratio) else "can"


def states(f: Path, cache: Path | None = None, root: Path = ROOT) -> dict[str, str]:
    return {r: state(f, r, cache, root) for r in RATIOS}


def _render(proj: Path, out: Path, run) -> bool:
    from pipeline.doctor import hyperframes_bin

    quality, fps = "looks", 30
    try:
        from pipeline.gallery import _cfg

        c = _cfg()
        quality, fps = c.video.render_quality, c.video.fps
    except Exception:  # noqa: BLE001  (the defaults are fine)
        pass
    flags = (0x00004000 | 0x08000000) if os.name == "nt" else 0  # below-normal priority, no console window
    r = run([hyperframes_bin(), "render", "--quality", str(quality), "--fps", str(fps), "--output", str(out)], cwd=str(proj),
            capture_output=True, text=True, encoding="utf-8", errors="replace", env={**os.environ, "CI": "1"},
            timeout=1800, creationflags=flags)  # fmt: skip
    if getattr(r, "returncode", 1) != 0 or not out.exists():
        log.warning("render of %s failed: %s", proj, ((r.stdout or "") + (r.stderr or ""))[-400:])
        return False
    return True


def rebuild(run_dir: Path, sid: str, ratio: str, tmp: Path) -> Path | None:
    """The short's design built in `ratio`, in a temporary copy of the run (the short never changes)."""
    from pipeline import house
    from pipeline.gallery import _cfg

    if tmp.exists():
        shutil.rmtree(tmp)
    skip = shutil.ignore_patterns("out", "llm", "edit_backup", "edit_full.mp4", "edited.mp4", "renders", "*.mp4.part")
    shutil.copytree(run_dir, tmp, ignore=skip)
    info = house.make(_cfg(), tmp, sid, log, render=False, keep=True, check=False, frames=(ratio,))
    p = (info.get("frames") or {}).get(ratio)
    return Path(p) if p and (Path(p) / "index.html").exists() else None


def fit_ffmpeg(f: Path, out: Path, ratio: str, run) -> bool:
    """Any video in `ratio`: whole and centred on a blurred, darkened copy of itself (nothing cropped away)."""
    from pipeline.tools import find_exe

    w, h = RATIOS[ratio]["size"]
    vf = (f"[0:v]scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},gblur=sigma=40,eq=brightness=-0.12[bg];"
          f"[0:v]scale={w}:{h}:force_original_aspect_ratio=decrease[fg];[bg][fg]overlay=(W-w)/2:(H-h)/2,format=yuv420p[v]")
    flags = (0x00004000 | 0x08000000) if os.name == "nt" else 0
    r = run([find_exe("ffmpeg") or "ffmpeg", "-v", "error", "-y", "-i", str(f), "-filter_complex", vf, "-map", "[v]", "-map", "0:a?",
             "-c:v", "libx264", "-preset", "medium", "-crf", "19", "-c:a", "copy", "-movflags", "+faststart", str(out)],
            capture_output=True, text=True, timeout=1800, creationflags=flags)  # fmt: skip
    if getattr(r, "returncode", 1) != 0 or not out.exists():
        log.warning("ffmpeg %s copy of %s failed: %s", ratio, f.name, (r.stderr or "")[-400:])
        return False
    return True


def make(f: Path, ratio: str, cache: Path | None = None, root: Path = ROOT, *, run=None) -> Path | None:
    """Make (blocking: ~1 min) and return the copy of `f` in `ratio`; None when it can't be made."""
    from pipeline import vertical

    run = run or subprocess.run
    got = ready(f, ratio, cache, root)
    if got is not None:
        return got
    if ratio == "9x16":
        src = vertical.source_of(f, root)
        if src and vertical.can_make(f, *src, cache):
            got = vertical.make(f, *src, cache, log=log)
            if got is not None:
                return got
    out = copy_file(f, ratio, cache)
    with vertical._LOCK:  # one render at a time, with the Instagram copies too
        if out.exists():
            return out
        out.parent.mkdir(parents=True, exist_ok=True)
        full, tmp, tmp_run = (out.with_name(out.stem + s) for s in (".full.mp4", ".part.mp4", ".run"))
        try:
            src = design_of(f, root)
            proj = None
            if src:
                try:
                    proj = rebuild(*src, ratio, tmp_run)
                except Exception as e:  # noqa: BLE001  (a design that can't be rebuilt falls back to ffmpeg)
                    log.warning("%s design of %s failed, ffmpeg instead: %s: %s", ratio, f.name, type(e).__name__, str(e)[:300])
            if proj is not None and _render(proj, full, run):
                vertical.apply_short_cut(full, tmp, *src)
            elif not fit_ffmpeg(f, tmp, ratio, run):
                return None
            tmp.replace(out)
        except (OSError, subprocess.SubprocessError, RuntimeError) as e:
            log.warning("%s copy of %s failed: %s", ratio, f.name, e)
            return None
        finally:
            full.unlink(missing_ok=True)
            tmp.unlink(missing_ok=True)
            shutil.rmtree(tmp_run, ignore_errors=True)
    return out if out.exists() else None


def _drain(cache: Path | None, root: Path) -> None:
    from pipeline import vertical

    while True:
        with _QLOCK:
            if not _QUEUE:
                return
            f, ratio = _QUEUE[0]
        try:
            while vertical.BUSY is not None and vertical.BUSY():  # never next to the owner's own job
                time.sleep(30)
            if f.exists():
                make(f, ratio, cache, root)
        except Exception:  # noqa: BLE001  (one bad file never stops the others)
            log.exception("%s copy of %s", ratio, f.name)
        finally:
            with _QLOCK:
                _QUEUE.pop(0)


def later(f: Path, ratio: str, cache: Path | None = None, root: Path = ROOT) -> str:
    """Ask for the copy: returns its state ('same' | 'ready' | 'making'). One background worker makes them in order."""
    st = state(f, ratio, cache, root)
    if st != "can":
        return st
    with _QLOCK:
        if (f, ratio) not in _QUEUE:
            _QUEUE.append((f, ratio))
            if len(_QUEUE) == 1:
                threading.Thread(target=_drain, args=(cache, root), name="aspect-copies", daemon=True).start()
    return "making"
