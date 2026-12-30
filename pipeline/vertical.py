"""9:16 copies for Instagram (OWNER 2026-12-16: "for instagram videos when i download them or when we post them - i
want nine ratio sixteen").

A LinkedIn project short is rendered 4:5 (1080x1350). Stage 07 also builds the same short as a 9:16 HyperFrames
project (house/<sid>/project, next to project_4x5), and every edit rebuilds both, so the 9:16 copy is that project
rendered as it is, with the edit's cut (house/<sid>/overrides.json) applied the same way as the 4:5 video. No GPU and no
Claude: about a minute of CPU per video. Copies live in runs_app/gallery/ig/, one per file version (gallery._key), made
by one low-priority background worker that waits while a Shorts Studio job runs (`BUSY`). Videos that are already 9:16
are used as they are.

OWNER 2026-12-21 (first "make sure the videos are not zooming in or out", then "i dont want to remove the zoom in or out
... on mobile phones the text dont cut since when it zooms ... the text go towards the border"): the zooms stay; the
Instagram copy is rendered with every page shrunk into a SAFE box (`safe_frame()`: each scene at SAFE_SCALE, a little left
of centre, away from Instagram's buttons on the right), so even at the furthest point of a zoom the words keep clear of the
edges. The captions go in the same box (kept at their own height); the background and a full-screen picture page stay full size. That goes for every
short with a 9:16 HyperFrames project, so an educational (lesson) video that is already 9:16 also gets its own safe copy;
a video without a project (no house design) is still used as it is.

OWNER 2026-12-22 ("for instagram videos can u make sure the background is same? not the yellow one the white background";
chose: all of them, dark ones too, the neutral white of "Blog posts for 1.50 each"): every Instagram copy is re-coloured
to ONE light palette (`INSTAGRAM_PALETTE`), each video keeping its own accent colour, darkened until it reads on the white
(`instagram_accent`). It goes through the app's own colour edit (`house.make(keep=True)` with a palette override, the
Colours tab's path: the drawings are re-coloured too, no Claude, no GPU), on a TEMPORARY copy of the run, so the short
itself never changes.
"""

from __future__ import annotations

import json
import os
import re
import shutil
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
COPY_TAG = "phone2"  # OWNER 2026-12-27 (smaller iPhones: boxes under Instagram's buttons): 0.74, left of centre.
# Before: "phone" (0.76, centred, OWNER 2026-12-24), "white" (0.86).
# The tag is in the file name, so older copies (own colours, edge to edge, no zoom, the 0.86 box) are never served again
# OWNER 2026-12-22: the neutral white of "Blog posts for 1.50 each" (pj102643b46) for every Instagram copy
INSTAGRAM_PALETTE = {"bg": "#EEF0EC", "ink": "#1C2321", "muted": "#A9B1AA", "card": "#FAFBF8"}
ACCENT_CONTRAST = 3.2  # the accent on the white: highlighted caption words + numbers are large text (WCAG AA large is 3:1)


def instagram_accent(accent: str, bg: str = INSTAGRAM_PALETTE["bg"]) -> str:
    """The video's own accent, darkened step by step until it reads on the Instagram white (a light accent made for a
    dark page, like mint or coral, would vanish on white)."""
    from pipeline import theme as T

    c = accent.upper()
    r, g, b = T.rgb(c)
    k = 0
    while T.contrast(c, bg) < ACCENT_CONTRAST and k < 40:
        k += 1
        f = 1 - 0.04 * k
        c = "#" + "".join(f"{round(x * f * 255):02X}" for x in (r, g, b))
    return c


def instagram_palette(plan: dict) -> dict:
    return {**INSTAGRAM_PALETTE, "accent": instagram_accent(plan["look"]["palette"]["accent"])}


def white_project(run_dir: Path, sid: str, tmp: Path, log=None) -> Path | None:
    """The short's 9:16 project re-coloured to the Instagram white, built in a temporary copy of the run (the short is
    never changed). None when it can't be built (the caller then uses the project in its own colours)."""
    import logging

    from pipeline import house
    from pipeline.gallery import _cfg

    log = log or logging.getLogger("vertical")
    if tmp.exists():
        shutil.rmtree(tmp)
    skip = shutil.ignore_patterns("out", "llm", "edit_backup", "edit_full.mp4", "edited.mp4", "renders", "*.mp4.part", "project_4x5")
    try:
        shutil.copytree(run_dir, tmp, ignore=skip)
        hd = tmp / "house" / sid
        plan = json.loads((hd / "plan.json").read_text(encoding="utf-8"))
        o_path = hd / "overrides.json"
        over = json.loads(o_path.read_text(encoding="utf-8")) if o_path.exists() else {}
        over.setdefault("look", {})["palette"] = instagram_palette(plan)
        o_path.write_text(json.dumps(over, indent=1), encoding="utf-8")
        house.make(_cfg(), tmp, sid, log, render=False, keep=True, check=False)
        proj = hd / "project"
        return proj if (proj / "index.html").exists() else None
    except Exception as e:  # noqa: BLE001  (a failed re-colour must never stop the copy: it keeps its own colours)
        log.warning("Instagram white for %s/%s failed, own colours kept: %s: %s", run_dir.name, sid, type(e).__name__, str(e)[:300])
        return None


# ---------------------------------------------------------------- safe margins (OWNER 2026-12-21)
SAFE_SCALE = 0.74  # OWNER 2026-12-27 ("the boxes and text they dont allign on iphones of smaller sizes"): 0.74, see SAFE_ORIGIN.
# Was 0.76: each page's share of the frame. OWNER 2026-12-24 ("on mobile it still cuts ... zoom out a little so that it
# fits on all type of phones"): a 20:9 phone filling its screen cuts ~10% off each side of a 9:16 video, and the camera push
# + zooms reach further out, so the pages keep ~15% clear at each side (was 0.86: ~10%)
SAFE_ORIGIN = "36% 50%"  # left of centre: a 19.5-20:9 phone cuts ~9% off EACH side, and Instagram / YouTube Shorts lay
# their like / comment / share column over the right ~12% of the lower half, so the pages sit from ~13.5% to ~79% of the width
CAPTION_ORIGIN = "36% 68%"  # the captions shrink around their own line (y ~1300), so they stay at the same height
_HOST = re.compile(r'(<div id="(s\d+|captions)" data-composition-id="\2" [^>]*?style=")([^"]*)(")')
_FULL_PICTURE = re.compile(r"tl\.fromTo\('#[\w-]+-im',\{scale:")  # a full-screen painting page (Ken Burns): stays full size


def safe_frame(index_html: str, full_pages: set[str] = frozenset()) -> str:
    """index.html with every scene page shrunk into the safe box (the zooms inside it are untouched). The scene hosts are
    never animated themselves, so a CSS transform on them is safe."""

    def one(m: re.Match) -> str:
        if m.group(2) in full_pages or "scale(" in m.group(3):
            return m.group(0)
        style = m.group(3).rstrip("; ")
        origin = CAPTION_ORIGIN if m.group(2) == "captions" else SAFE_ORIGIN
        style = (style + "; " if style else "") + f"transform: scale({SAFE_SCALE}); transform-origin: {origin}"
        return m.group(1) + style + m.group(4)

    return _HOST.sub(one, index_html)


def safe_project(src: Path, dst: Path) -> Path:
    """A copy of the HyperFrames project with its pages in the safe box (the original is never changed)."""
    if dst.exists():
        shutil.rmtree(dst)
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns("renders", "out", "*.mp4.part", "render.log"))
    full = {f.stem for f in (dst / "compositions").glob("s*.html") if _FULL_PICTURE.search(f.read_text(encoding="utf-8"))}
    idx = dst / "index.html"
    idx.write_text(safe_frame(idx.read_text(encoding="utf-8"), full), encoding="utf-8")
    return dst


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

    return (cache or _cache()) / "ig" / f"{gallery._key(f)}.{COPY_TAG}.mp4"


def _has_project(f: Path, root: Path = ROOT) -> bool:
    src = source_of(f, root)
    return bool(src) and project(*src) is not None


PHONE_FIT_FOLDERS = ("Educational Shorts",)  # OWNER 2026-12-27 ("even the educational shorts i wanted that to be for
# phone fit"; chose: replace the Desktop files, white everywhere): these folders' videos ARE the phone-fit 9:16 version
# (white, pages in the safe box): new and edited lessons are saved that way (`phone_version`), so no copy is ever made of them


def is_phone_fit(f: Path) -> bool:
    return Path(f).parent.name in PHONE_FIT_FOLDERS


def phone_version(mp4: Path, run_dir: Path, sid: str, log=None) -> Path:
    """A freshly rendered short as its phone-fit 9:16 version (built from its design, blocking ~1 min), for a video that
    goes to a PHONE_FIT_FOLDERS folder; the render itself when it can't be made."""
    got = make(mp4, run_dir, sid, log=log)
    return got or mp4


def as_is(f: Path, cache: Path | None = None, root: Path = ROOT) -> bool:
    """Posted on Instagram as it is: already 9:16 AND (already the phone-fit version, or no design to make a safe copy from)."""
    if is_phone_fit(f):
        return True
    return is_vertical(f, cache) and not _has_project(f, root)


def ready(f: Path, cache: Path | None = None, root: Path = ROOT) -> Path | None:
    """The file to post on Instagram: its safe 9:16 copy once made, or the video itself when there is no design to make
    one from and it is already 9:16 (else None: still being made)."""
    if is_phone_fit(f):
        return f
    out = copy_file(f, cache)
    if out.exists():
        return out
    return f if as_is(f, cache, root) else None


_LINKS: dict = {"at": 0.0, "map": {}}


def _title_links(root: Path) -> dict[str, str]:
    """Desktop file -> '<run>|<short>' for files named without ids (older podcast shorts), linked by title the way the
    review board links them, and ONLY when no other Desktop file links to the same short (two versions of one short,
    e.g. 'explainer cards' + 'full-screen pictures', can't both be rebuilt from the one design the run holds)."""
    import time

    if time.time() - _LINKS["at"] < 60:
        return _LINKS["map"]
    from pipeline import approvals

    by: dict[str, list[str]] = {}
    for r in approvals.scan(root).values():
        if r.get("link"):
            by.setdefault(r["link"], []).append(str(Path(r["file"])).lower())
    _LINKS.update(at=time.time(), map={files[0]: link for link, files in by.items() if len(files) == 1})
    return _LINKS["map"]


def source_of(f: Path, root: Path = ROOT) -> tuple[Path, str] | None:
    """(run dir, short id) of a Desktop video, from the '(<run id>)' and 's01' in its name, else (a file on the Desktop
    named without ids) from its title (`_title_links`)."""
    from pipeline import gallery

    p = gallery.parse_name(f.name)
    d = gallery._run_dir(p["vid"], root)
    if d and p["sid"]:
        return d, p["sid"]
    if p["vid"] is None:
        try:
            from pipeline import approvals

            if Path(f).resolve().is_relative_to(approvals.DESKTOP.resolve()):
                link = _title_links(root).get(str(Path(f)).lower())
                if link:
                    vid, sid = link.split("|")
                    d = gallery._run_dir(vid, root)
                    return (d, sid) if d else None
        except (OSError, ValueError):
            return None
    return None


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
    return bool(run_dir and sid) and project(run_dir, sid) is not None


def make(f: Path, run_dir: Path, sid: str, cache: Path | None = None, *, run=None, log=None) -> Path | None:
    """Render the 9:16 copy of `f` (blocking, ~1 min). None when it can't be made."""
    from pipeline.doctor import hyperframes_bin

    run = run or subprocess.run
    out = copy_file(f, cache)
    if out.exists():
        return out
    proj = project(run_dir, sid)
    if proj is None:
        return f if is_vertical(f, cache) else None
    with _LOCK:
        if out.exists():
            return out
        out.parent.mkdir(parents=True, exist_ok=True)
        full = out.with_name(out.stem + ".full.mp4")
        tmp = out.with_name(out.stem + ".part.mp4")
        work = out.with_name(out.stem + ".project")  # the safe-box copy of the design (OWNER 2026-12-21)
        tmp_run = out.with_name(out.stem + ".run")  # the run copy re-coloured to the Instagram white (OWNER 2026-12-22)
        quality, fps = "looks", 30
        try:
            from pipeline.gallery import _cfg

            c = _cfg()
            quality, fps = c.video.render_quality, c.video.fps
        except Exception:  # noqa: BLE001  (the defaults are fine)
            pass
        flags = (0x00004000 | 0x08000000) if os.name == "nt" else 0  # below-normal priority, no console window
        try:
            safe_project(white_project(run_dir, sid, tmp_run, log) or proj, work)
            r = run([hyperframes_bin(), "render", "--quality", str(quality), "--fps", str(fps), "--output", str(full)], cwd=str(work),
                    capture_output=True, text=True, encoding="utf-8", errors="replace", env={**os.environ, "CI": "1"},
                    timeout=1800, creationflags=flags)  # fmt: skip
            if getattr(r, "returncode", 1) != 0 or not full.exists():
                if log:
                    log.warning("9:16 copy of %s failed: %s", f.name, ((r.stdout or "") + (r.stderr or ""))[-400:])
                return None
            apply_short_cut(full, tmp, run_dir, sid)
            tmp.replace(out)
        except (OSError, subprocess.SubprocessError, RuntimeError) as e:
            if log:
                log.warning("9:16 copy of %s failed: %s", f.name, e)
            return None
        finally:
            full.unlink(missing_ok=True)
            tmp.unlink(missing_ok=True)
            shutil.rmtree(work, ignore_errors=True)
            shutil.rmtree(tmp_run, ignore_errors=True)
    return out if out.exists() else None


def apply_short_cut(full: Path, out: Path, run_dir: Path, sid: str) -> None:
    """`full` (a fresh render of the short's design) -> `out` with the editor's cut (house/<sid>/overrides.json) applied
    the same way as the short itself, else just moved."""
    from pipeline import video_edit
    from pipeline.tools import find_exe

    hd = run_dir / "house" / sid
    cut = video_edit._json(hd / "overrides.json", {}).get("cut") or {}
    if cut:
        from pipeline.gallery import _probe

        total = float(_probe(full, hd / "probe").get("duration") or 0)
        ranges = video_edit.keep_ranges(total, cut, video_edit.scene_times({"hd": hd, "run": run_dir, "sid": sid}))
        video_edit.apply_cut(full, out, ranges, total, find_exe("ffmpeg") or "ffmpeg")
    else:
        full.replace(out)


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
    if is_phone_fit(f) or copy_file(f, cache).exists():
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


def phone(f: Path, cache: Path | None = None, root: Path = ROOT) -> Path:
    """OWNER 2026-12-27 ("rerender all of the videos in such a way that we make it for mobile phones so that it fits"; chose
    the phone-fit version everywhere): the file every download gives: the phone-fit 9:16 copy once made (queued when it
    isn't), else the video itself (no design to make one from, or still being made)."""
    if is_phone_fit(f):
        return f
    out = copy_file(f, cache)
    if out.exists():
        return out
    later(f, cache, root)
    return f


def state(f: Path, cache: Path | None = None, root: Path = ROOT) -> str:
    """'same' (9:16, no design: posted as it is) | 'ready' | 'making' | 'none' (no 9:16 project for it)."""
    if is_phone_fit(f):
        return "same"
    if copy_file(f, cache).exists():
        return "ready"
    if as_is(f, cache, root):
        return "same"
    return "making" if later(f, cache, root) else "none"


def for_instagram(f: Path, run_dir: Path | None = None, sid: str | None = None, cache: Path | None = None, root: Path = ROOT) -> Path:
    """The file to upload for an Instagram draft: the safe 9:16 copy (made now if needed), else the file itself."""
    if is_phone_fit(f):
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
