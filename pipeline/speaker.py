"""The guest's REAL photo in a motion-explainer short (OWNER 2026-11-20: "Kevin's picture in HD where it's relevant,
the real one taken from the video frame, not AI generated").

For one short: ~1 s pieces of the episode's own video (HD, video only) at 8 moments inside the stretch the short is
about -> one frame each -> Claude picks the frame that shows the guest best and marks head + shoulders -> ffmpeg crops
an HD portrait: house/<sid>/speaker/speaker.png (+ speaker.json: name, role, time). Cached by video, moment and prompt.
Nothing is generated: it is a frame of the episode. The owner accepted that this uses the podcast's footage.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path

from pipeline import llm

PROMPT = "speaker_pick.md"
N_FRAMES = 8
CLIP_S = 1.2
FACE_ZOOM = 1.9  # the portrait square is this many face-heights tall: the face fills about half of the round crop
CROP = f"face x{FACE_ZOOM}"  # stored with the photo: a new framing re-crops the saved frame, no new Claude pick


def _sha(*parts: str) -> str:
    return hashlib.sha1("\x00".join(parts).encode("utf-8")).hexdigest()


def _read(p: Path, default):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def source(run_dir: Path, sid: str) -> tuple[str, float, float, str] | None:
    """(video url, moment start, end, who-text for Claude) of a short, or None when unknown."""
    url = _read(run_dir / "request.json", {}).get("url") or _read(run_dir / "meta.json", {}).get("url")
    sh = next((s for s in _read(run_dir / "selection.json", {}).get("shorts", []) if s.get("short_id") == sid), None)
    if not url or not sh:
        return None
    meta = _read(run_dir / "meta.json", {})
    summary = _read(run_dir / "analysis.json", {}).get("summary") or {}
    script = next((s for s in _read(run_dir / "scripts.json", {}).get("scripts", []) if s.get("short_id") == sid), {})
    quote = (script.get("verbatim_quote") or {}).get("attribution")
    lines = [f"Episode: \"{meta.get('title', '')}\" ({meta.get('channel', '')})."]
    lines += [f"People: {'; '.join(summary.get('people') or [])}"] if summary.get("people") else []
    lines += [f"The short quotes: {quote}"] if quote else []
    lines.append(f"The short is about: {sh['moment'].get('topic')} ({sh['moment'].get('claim')}), said by {sh['moment'].get('speaker')}.")
    return url, float(sh["moment"]["start"]), float(sh["moment"]["end"]), "\n".join(lines)


def frame_times(start: float, end: float, n: int = N_FRAMES) -> list[float]:
    """n moments spread over the stretch (a little inside its edges, where the cut to the guest usually is)."""
    a, b = start + 2.0, max(start + 3.0, end - 2.0)
    return [round(a + (b - a) * (k + 0.5) / n, 1) for k in range(n)]


def grab(url: str, times: list[float], d: Path, log) -> list[tuple[float, Path]]:
    """One ~1 s HD video piece per time (yt-dlp download sections, video only) -> a full-size PNG frame each."""
    import yt_dlp
    from yt_dlp.utils import download_range_func

    from pipeline.tools import find_exe

    d.mkdir(parents=True, exist_ok=True)
    todo = [t for t in times if not (d / f"frame_{t:.1f}.png").exists()]
    if todo:
        opts = {"format": "bv*[height<=1080][ext=mp4]/bv*[height<=1080]/b[height<=1080]", "quiet": True, "no_warnings": True, "noprogress": True,
                "download_ranges": download_range_func(None, [(t, t + CLIP_S) for t in todo]), "force_keyframes_at_cuts": True,
                "outtmpl": {"default": str(d / "clip_%(section_start).1f.%(ext)s")}}  # fmt: skip
        if deno := find_exe("deno"):
            opts["js_runtimes"] = {"deno": {"path": deno}}
        for attempt in range(3):  # YouTube sometimes refuses one stream link (HTTP 403): a new attempt gets a fresh one
            try:
                with yt_dlp.YoutubeDL(opts) as ydl:
                    ydl.download([url])
                break
            except yt_dlp.utils.DownloadError as e:
                log.warning("speaker frames: download attempt %d failed: %s", attempt + 1, str(e)[:160])
        ffmpeg = find_exe("ffmpeg") or "ffmpeg"
        for t in todo:
            clip = next(iter(sorted(d.glob(f"clip_{t:.1f}.*"))), None)
            if clip:
                subprocess.run([ffmpeg, "-v", "error", "-y", "-ss", "0.4", "-i", str(clip), "-frames:v", "1", str(d / f"frame_{t:.1f}.png")],
                               capture_output=True)  # fmt: skip
                clip.unlink(missing_ok=True)
    return [(t, d / f"frame_{t:.1f}.png") for t in times if (d / f"frame_{t:.1f}.png").exists()]


def _size(png: Path) -> tuple[int, int]:
    head = png.read_bytes()[:24]
    return int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")


def crop_box(box: list[float], w: int, h: int) -> tuple[int, int, int]:
    """A portrait square around Claude's FACE box, inside the frame: (side, x, y) in pixels. The face fills about half
    the square's height and sits a little above its middle, so a round crop shows the face, neck and the top of the
    shoulders."""
    x0, y0, x1, y1 = (min(1.0, max(0.0, float(v))) for v in box)
    face_h = max((y1 - y0) * h, (x1 - x0) * w * 1.2, 40.0)
    side = int(min(min(w, h), face_h * FACE_ZOOM))
    cx, cy = (x0 + x1) / 2 * w, (y0 + y1) / 2 * h + side * 0.06
    x = int(min(max(0, cx - side / 2), w - side))
    y = int(min(max(0, cy - side / 2), h - side))
    return side, x, y


def crop(frame: Path, face: list[float], out: Path) -> int | None:
    """Cut the round-portrait square out of a full frame -> out (PNG); returns its size in pixels."""
    from pipeline.tools import find_exe

    w, h = _size(frame)
    side, x, y = crop_box(face, w, h)
    r = subprocess.run([find_exe("ffmpeg") or "ffmpeg", "-v", "error", "-y", "-i", str(frame), "-vf",
                        f"crop={side}:{side}:{x}:{y},scale='min({side},1080)':-2", str(out)], capture_output=True, text=True)  # fmt: skip
    return min(side, 1080) if r.returncode == 0 else None


def make_speaker(cfg, run_dir: Path, sid: str, log) -> dict | None:
    """{file, name, role, t} of the guest's HD portrait for this short, or None (no video, no clear frame)."""
    from pipeline.schemas.house import SpeakerPick
    from pipeline.tools import find_exe

    src = source(run_dir, sid)
    if not src:
        return None
    url, start, end, who = src
    d = run_dir / "house" / sid / "speaker"
    key = _sha(url, f"{start:.1f}", f"{end:.1f}", (llm.PROMPTS_DIR / PROMPT).read_text(encoding="utf-8"), who)
    meta_p = d / "speaker.json"
    meta = _read(meta_p, {})
    if meta.get("key") == key:
        if not meta.get("name"):
            return None
        if meta.get("crop") != CROP and meta.get("face") and (d / f"frame_{meta['t']:.1f}.png").exists():  # new framing only
            meta |= {"px": crop(d / f"frame_{meta['t']:.1f}.png", meta["face"], d / "speaker.png"), "crop": CROP}
            meta_p.write_text(json.dumps(meta, indent=1, ensure_ascii=False), encoding="utf-8")
        return {**meta, "file": d / "speaker.png"} if (d / "speaker.png").exists() else None
    frames = grab(url, frame_times(start, end), d, log)
    if not frames:
        log.warning("speaker photo: no frames could be taken from the video")
        return None
    ffmpeg = find_exe("ffmpeg") or "ffmpeg"
    previews = []
    for t, f in frames:  # Claude looks at small copies; the crop comes from the full frame
        p = f.with_suffix(".preview.jpg")
        if not p.exists():
            subprocess.run([ffmpeg, "-v", "error", "-y", "-i", str(f), "-vf", "scale=768:-2", "-q:v", "4", str(p)], capture_output=True)
        previews.append(p)
    text = "Frames, in the order of the images: " + ", ".join(f"{k + 1}: at {int(t // 60)}:{int(t % 60):02d}" for k, (t, _) in enumerate(frames))
    rep = llm.complete(PROMPT, text, SpeakerPick, engine=llm.engine_for(cfg, "photo"), config=cfg, variables={"who": who}, images=previews)
    meta = {"key": key, "name": None, "reason": rep.reason}
    if rep.best and 1 <= rep.best <= len(frames) and len(rep.box) == 4:
        t, f = frames[rep.best - 1]
        px = crop(f, rep.box, d / "speaker.png")
        if px:
            meta |= {"name": rep.name.strip(), "role": rep.role.strip(), "t": t, "px": px, "face": rep.box, "crop": CROP,
                     "source": f"{url} at {int(t // 60)}:{int(t % 60):02d}"}  # fmt: skip
            log.info("speaker photo: %s (%s) from %s, %d px: %s", meta["name"], meta["role"], meta["source"], meta["px"], rep.reason[:120])
    if not meta.get("name"):
        log.warning("speaker photo: no frame shows the guest clearly (%s)", rep.reason[:160])
    meta_p.write_text(json.dumps(meta, indent=1, ensure_ascii=False), encoding="utf-8")
    return {**meta, "file": d / "speaker.png"} if meta.get("name") else None


def _tok(w: str) -> str:
    w = w.lower().replace("’", "'").replace("‘", "'")
    w = "".join(c for c in w if c.isalnum() or c == "'").strip("'")
    return w[:-2] if w.endswith("'s") else w


def first_mention(words: list[dict], name: str | None) -> float | None:
    """Start time of the first spoken word that names this person (surname, or first name + surname, possessives
    too: "O'Leary's", "Pape"), or None when the narration never says the name."""
    parts = [_tok(p) for p in (name or "").split() if len(_tok(p)) > 1]
    if not parts:
        return None
    first, last = parts[0], parts[-1]
    toks = [_tok(w["word"]) for w in words]
    for i, t in enumerate(toks):
        if t == last:
            return float(words[i - 1]["start"]) if i and toks[i - 1] == first and len(parts) > 1 else float(words[i]["start"])
        if len(parts) > 1 and t == first and i + 1 < len(toks) and toks[i + 1] == last:
            return float(words[i]["start"])
    return None


def is_them(attribution: str | None, name: str | None) -> bool:
    """Does a quote's attribution name this person? ('Kevin O'Leary, investor' vs 'Kevin O'Leary': yes)."""
    if not attribution or not name:
        return False
    norm = lambda s: {w for w in "".join(c.lower() if c.isalnum() else " " for c in s).split() if len(w) > 2}  # noqa: E731
    last = norm(name.split()[-1])
    return bool(last and last <= norm(attribution))
