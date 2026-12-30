"""Self-explanatory videos (OWNER 2026-12-11, the app's "Self-explanatory videos" tab): the owner uploads their OWN
talking-head recording; the app turns it into a vertical explainer short:

  01 upright     ffmpeg applies the phone's rotation; a sideways recording (no rotation tag, e.g. WhatsApp) is turned by
                 the owner's choice or, on "auto", by Claude looking at one frame (which way the head points)
  02 words       faster-whisper + wav2vec2 word times (workers/asr, GPU 1)
  03 trim        pauses longer than PAUSE_MAX shortened, the start/end silence cut, sound levelled to -14 LUFS (ffmpeg)
  04 gaze        OWNER 2026-12-15 ("make the eyes face towards the camera ... for every video"): LivePortrait on GPU 1
                 pulls the speaker's eyes to the camera, frame by frame. Head, mouth, light and voice are not changed:
                 only the five implicit keypoints LivePortrait's own pipeline treats as "the eyes" (11, 13, 15, 16, 18)
                 are replaced with the keypoints of one anchor frame of the SAME speaker whose eyes are closest to
                 looking at the camera (picked in code: smallest eye-keypoint expression magnitude). The animated face
                 is pasted back into the original frame. Script: C:/lipsync/tools/eye_center.py, runner: C:/lipsync/
                 run_eye_center.sh (Docker image liveportrait:1, built from the LatentSync base). Turned off per video
                 with selfvid.json `gaze: "off"`; a missing Docker image or a tool failure is non-fatal: the original
                 clip goes through, the log says why
  05 cutout      Robust Video Matting cuts the speaker out (workers/camera/matte.py, GPU 1), then track_crop.py keeps
                 the head centred in a wide box, so they sit steady in the box at the bottom
  06 plan        ONE Claude call: scenes (fixed layouts, prompts/self_plan.md, schemas/selfvid.py), checked in code, one repair
  07 pictures    "qwen": Qwen-Image doodles as stickers (workers/qwen, GPU 1, one model at a time) cut off their backdrop
                 (workers/qwen/cutout.py); "claude": Claude drew them as SVG inside the plan (no GPU)
  08 build       the HyperFrames project: scenes on the speaker's word times, captions, the speaker in the wide box
  09 render      hyperframes render -> out/s01.mp4 + out/manifest.json (title, caption, hashtags: Videos + calendar)

OWNER 2026-12-11 / 2026-12-15: no lip-sync, no head turning; eye-gaze centring (step 04) is the ONE allowed face change
in this pipeline (LivePortrait wrapper, animation_region = "eyes" only). LatentSync and LivePortrait head-turning stay in
C:/lipsync for tests only. Runs in runs_app/sv<9 hex>/ (11 chars, like a project, so every app route that takes a video
id works). `python -m pipeline selfvid --run <id>`. Every GPU step goes through gpu.run_worker or gpu.require_vram
(waits for LM Studio, GPU 1 only); Qwen-Image only starts with >= QWEN_MIN_RAM_GB of free RAM (the owner's 80% RAM
rule), else the pictures are drawn by Claude."""

from __future__ import annotations

import html
import json
import logging
import os
import re
import secrets
import shutil
import subprocess
import time
from pathlib import Path

from pipeline.errors import ErrorCode, PipelineError

ROOT = Path(__file__).resolve().parent.parent
APP_RUNS = "runs_app"
META = "selfvid.json"
ID_RE = re.compile(r"^sv[0-9a-f]{9}$")
VIDEO_EXT = {".mp4", ".mov", ".m4v", ".webm", ".mkv", ".3gp"}
UPLOAD_MAX_MB = 2048
PICTURES = ("qwen", "claude")
ROTATE = {"auto": None, "none": "", "left": "transpose=1", "right": "transpose=2", "flip": "transpose=2,transpose=2"}
# "left"/"right" = the way the top of the head points in the recording; turning it upright is the opposite turn
GAZE_MODES = ("fix", "off")  # OWNER 2026-12-15: default "fix" = centre the speaker's eyes on the camera; "off" skips it
STEPS = {"01": "Turn upright", "02": "Write down the words", "03": "Trim pauses + level the sound",
         "04": "Centre your eyes on the camera", "05": "Cut you out", "06": "Plan the scenes",
         "07": "Make the pictures", "08": "Build the video", "09": "Render"}  # fmt: skip
# LivePortrait tools live at C:/lipsync (see CLAUDE.md "self-explanatory videos"); the gaze step is non-fatal
LIPSYNC_ROOT = Path("C:/lipsync")
GAZE_VRAM_GB = 5.0  # LivePortrait wrapper peaks around 3.5-4.5 GB on this PC; the check adds 0.5 GB headroom
GAZE_TIMEOUT_S = 3600
PAUSE_MAX, PAUSE_KEEP = 0.6, 0.3  # a pause longer than PAUSE_MAX s is shortened to PAUSE_KEEP s
FPS = 25
W, H = 1080, 1920
# OWNER 2026-12-12 ("remove the round background and make it wide square"): the speaker in a wide rounded box at the
# bottom, no disc behind them (the page shows through the cut-out), the chest cut fading out at the box's bottom edge
BX, BY, BW, BH = 60, 1215, 960, 640
HOLD_END = 0.4  # the closing scene holds this long after the voice before the brand outro
# OWNER 2026-12-15 ("use the same violet background the one we decided"): the violet-blue gradient panel behind the speaker
SPEAKER_BG = "linear-gradient(135deg, #7b6cf6 0%, #5b8def 100%)"
# OWNER 2026-12-15 ("fit my face inside the box, it looks big"; then "too zoomed out ... still blurry part above the
# head"): the speaker is shown at this share of the full box size; the box itself is as tall as the speaker (kept on the
# same bottom line), so a recording that cuts through the hair is cut by the box's own top edge, never faded; the
# gradient shows at the sides, where the cut-out's left/right edges fade out softly
SPEAKER_SCALE = 0.84
# OWNER 2026-12-17 ("analyze that for the self explanatory videos i want that as a template as well ... it asks for the
# template"): the owner picks the layout before a video is made. "box" = the speaker cut out in the gradient box at the
# bottom (above). "split" = the reference split screen: the visuals on a light grid panel on top, the speaker's own full
# recording (background kept, no cut-out) filling the bottom, and short captions in a dark box on the line between them.
# OWNER 2026-12-30 ("the head is actually out of the background ... not inside of it"): "out" = the speaker box, but the
# violet panel is lower than the speaker: the head rises above its top edge, the shoulders stay inside.
TEMPLATES = ("box", "out", "split")
OUT_H = 600  # out: how tall the speaker's space is (bottom line = the box's; it ends below the captions)
OUT_CAPTION_Y = 1066  # out: the captions sit a little higher, so the space above the head stays free
# OWNER 2026-12-30 ("the borders should be around the whole video not just face and why have u reduced the rectangle"): one
# accent border around the WHOLE video, never around the speaker; the violet panel keeps the speaker box's full width
OUT_LINE, OUT_INSET = 8, 22
OUT_RISE = 0.34  # out: this share of the speaker stands above the violet panel
OUT_TALL, OUT_H_TALL = 1160, 690  # out, an upright recording: cropped 960 x 1160, so the whole head AND shoulders are in it,
# shown a little taller; its shoulders end in a clean round line, the hair is never masked
SPLIT_Y = 860  # split: the line between the visuals (above) and the speaker (below)
SPLIT_FIT = "translateY(-60px) scale(.84)"  # split: the scenes' 960x900 stage, scaled into the top panel (ends at y ~822)
OUTRO_SEC = 3.0  # "Follow Alfa Analytics for more" with the logo, after HOLD_END (OWNER 2026-12-15)
OUTRO_TEXT = "Follow Alfa Analytics for more"
QWEN_MIN_RAM_GB = 24.0  # Qwen-Image's load peaks ~16 GB of RAM above idle: start it only with this much free
INK, ACCENT, TINT, BG = "#17181f", "#5b3df5", "#e4ddf7", "#f4efe6"
CAPTION_HI = "#c24a08"  # OWNER 2026-12-30: the spoken caption words in orange (they were violet, like the panel and the border)
STICKER_STYLE = ("A clean hand-drawn marker doodle in crisp flat vector style, as a die-cut sticker: thick smooth dark navy outlines of one "
                 "even weight with rounded ends, simple friendly shapes, insides plain white or very light lavender, flat and clean, a thick "
                 "white sticker border all around the drawing, on a plain solid dark grey background.")  # fmt: skip
STICKER_COLOURS = ("Every outline is dark navy (#1E1B3A); large areas are white or very light lavender (#E4DDF7); exactly one small part is "
                   "bright violet (#5B3DF5). These are the only colours.")  # fmt: skip
STICKER_PLACE = "One subject, centred, with wide empty background on all four sides; nothing touches the edges. No words, letters or numbers."


# ---------------------------------------------------------------- runs


def run_dir(vid: str, root: Path = ROOT) -> Path:
    if not ID_RE.match(vid or ""):
        raise ValueError("not a self-explanatory video id")
    return root / APP_RUNS / vid


def is_self(d: Path) -> bool:
    return (d / META).exists()


def meta(d: Path) -> dict:
    return json.loads((d / META).read_text(encoding="utf-8"))


def create(name: str = "", pictures: str = "qwen", rotate: str = "auto", gaze: str = "fix",
           root: Path = ROOT, template: str = "box") -> str:  # fmt: skip
    if template not in TEMPLATES:
        raise ValueError(f"template must be one of {TEMPLATES}")
    if pictures not in PICTURES:
        raise ValueError(f"pictures must be one of {PICTURES}")
    if rotate not in ROTATE:
        raise ValueError(f"rotate must be one of {tuple(ROTATE)}")
    if gaze not in GAZE_MODES:
        raise ValueError(f"gaze must be one of {GAZE_MODES}")
    vid = "sv" + secrets.token_hex(5)[:9]
    d = run_dir(vid, root)
    (d / "src").mkdir(parents=True)
    (d / META).write_text(
        json.dumps(
            {"name": name.strip()[:80], "pictures": pictures, "rotate": rotate, "gaze": gaze, "template": template,
             "source": None, "created": time.time()},
            indent=1,
        ),
        encoding="utf-8",
    )
    return vid


def save_upload(vid: str, name: str, stream, length: int, root: Path = ROOT, chunk: int = 1 << 20) -> Path:
    """Stream the recording to runs_app/<vid>/src/original<ext> (never held whole in RAM)."""
    d = run_dir(vid, root)
    if not is_self(d):
        raise ValueError("no such self-explanatory video")
    ext = Path(name or "").suffix.lower()
    if ext not in VIDEO_EXT:
        raise ValueError(f"a recording must be one of {', '.join(sorted(VIDEO_EXT))}")
    if length <= 0 or length > UPLOAD_MAX_MB * 1024 * 1024:
        raise ValueError(f"the recording must be under {UPLOAD_MAX_MB} MB")
    for old in (d / "src").glob("original.*"):
        old.unlink()
    out = d / "src" / f"original{ext}"
    left = length
    with out.open("wb") as f:
        while left > 0:
            buf = stream.read(min(chunk, left))
            if not buf:
                break
            f.write(buf)
            left -= len(buf)
    if left:
        out.unlink(missing_ok=True)
        raise ValueError("the upload stopped before the whole file arrived")
    m = meta(d)
    m["source"], m["source_name"] = out.name, Path(name).name[:120]
    (d / META).write_text(json.dumps(m, indent=1), encoding="utf-8")
    return out


def listing(root: Path = ROOT) -> list[dict]:
    out = []
    for f in (root / APP_RUNS).glob(f"sv*/{META}"):
        d = f.parent
        try:
            m = meta(d)
        except (OSError, ValueError):
            continue
        man = d / "out" / "manifest.json"
        title = m.get("name") or ""
        if man.exists():
            try:
                title = json.loads(man.read_text(encoding="utf-8")).get("title") or title
            except ValueError:
                pass
        out.append({"id": d.name, "title": title or m.get("source_name") or d.name, "pictures": m.get("pictures"), "template": m.get("template", "box"),
                    "made": (d / "out" / "s01.mp4").exists(), "created": m.get("created", 0)})  # fmt: skip
    return sorted(out, key=lambda x: -x["created"])


def final_name(title: str, vid: str) -> str:
    clean = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", title).strip().rstrip(".") or "Self-explanatory video"
    return f"{clean[:80]} - s01 ({vid}).mp4"  # " - s01 (<run id>)": how Videos, review and the calendar find the run


# ---------------------------------------------------------------- pure helpers (tested)


def words_of(asr: dict) -> list[dict]:
    """asr.json -> [{"text", "start", "end"}]; a word the aligner could not place gets its neighbours' times."""
    ws = [{"text": (w.get("word") or "").strip(), "start": w.get("start"), "end": w.get("end")}
          for s in asr.get("segments", []) for w in s.get("words", [])]  # fmt: skip
    ws = [w for w in ws if w["text"]]
    for i, w in enumerate(ws):
        if w["start"] is None:
            w["start"] = ws[i - 1]["end"] if i and ws[i - 1]["end"] is not None else 0.0
        if w["end"] is None:
            nxt = next((x["start"] for x in ws[i + 1:] if x["start"] is not None), None)
            w["end"] = max(w["start"] + 0.2, nxt if nxt is not None else w["start"] + 0.3)
        w["start"], w["end"] = round(float(w["start"]), 3), round(float(w["end"]), 3)
    return ws


def keep_segments(words: list[dict], total: float) -> list[tuple[float, float]]:
    """The parts of the recording to keep: from just before the first word to just after the last, with every pause
    longer than PAUSE_MAX shortened to PAUSE_KEEP (half of it after one word, half before the next)."""
    if not words:
        return [(0.0, total)]
    a = max(0.0, words[0]["start"] - 0.25)
    segs = []
    for prev, nxt in zip(words, words[1:]):
        if nxt["start"] - prev["end"] > PAUSE_MAX:
            segs.append((a, prev["end"] + PAUSE_KEEP / 2))
            a = nxt["start"] - PAUSE_KEEP / 2
    segs.append((a, min(total, words[-1]["end"] + 0.35)))
    return [(round(x, 3), round(y, 3)) for x, y in segs if y > x]


def remap(t: float, segs: list[tuple[float, float]]) -> float:
    """A time on the original recording -> the same moment on the trimmed one."""
    acc = 0.0
    for a, b in segs:
        if t < a:
            return round(acc, 3)
        if t <= b:
            return round(acc + t - a, 3)
        acc += b - a
    return round(acc, 3)


def sentences(words: list[dict]) -> list[dict]:
    """Words -> sentences (split at . ? !), each {"i", "text", "start", "end", "w0", "w1"} (word index range)."""
    out, cur = [], []
    for i, w in enumerate(words):
        cur.append(i)
        if w["text"][-1:] in ".?!" or i == len(words) - 1:
            out.append({"i": len(out), "text": " ".join(words[j]["text"] for j in cur), "start": words[cur[0]]["start"],
                        "end": words[cur[-1]]["end"], "w0": cur[0], "w1": cur[-1]})  # fmt: skip
            cur = []
    return out


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9%]+", " ", s.lower()).strip()


def cue_time(cue: str, words: list[dict], start: float, end: float) -> float | None:
    """When the cue phrase is said inside [start, end): the start of its first word, else None."""
    target = _norm(cue).split()
    if not target:
        return None
    toks = [(_norm(w["text"]), w["start"]) for w in words if start - 0.01 <= w["start"] < end]
    for i in range(len(toks)):
        if [t for t, _ in toks[i:i + len(target)]] == target:
            return toks[i][1]
    for t, s in toks:  # the first word alone
        if t == target[0]:
            return s
    return None


def plan_problems(plan, n_sentences: int, transcript: str) -> list[str]:
    """Rules Claude's plan must keep (checked in code; one repair call, then the build copes)."""
    from pipeline.schemas.selfvid import LAYOUTS

    probs, ids = [], {p.id for p in plan.pictures}
    if not 2 <= len(plan.scenes) <= 14:
        probs.append(f"scenes: {len(plan.scenes)}; make 2-14")
    prev = -1
    spoken = set(re.findall(r"\d[\d.,]*", transcript))
    for k, s in enumerate(plan.scenes):
        where = f"scene {k + 1} ({s.layout})"
        if k == 0 and s.from_sentence != 0:
            probs.append(f"{where}: the first scene must start at sentence 0")
        if s.from_sentence <= prev or s.from_sentence >= n_sentences:
            probs.append(f"{where}: from_sentence {s.from_sentence} must go up and be below {n_sentences}")
        prev = max(prev, s.from_sentence)
        if k >= 2 and plan.scenes[k - 1].layout == plan.scenes[k - 2].layout == s.layout:
            probs.append(f"{where}: the same layout three scenes in a row")
        for field, cap in (("kicker", 28), ("headline", 44), ("bubble", 40), ("label", 28), ("box", 36), ("strike", 32)):
            if len(getattr(s, field)) > cap + 4:
                probs.append(f"{where}: {field} is {len(getattr(s, field))} characters; at most {cap}")
        n = len(s.rows)
        need = {"list": (2, 4), "flow": (2, 3), "compare": (2, 2)}.get(s.layout)
        if need and not need[0] <= n <= need[1]:
            probs.append(f"{where}: {n} rows; this layout needs {need[0]}-{need[1]}")
        if s.layout == "number" and not s.value:
            probs.append(f"{where}: a number scene needs a value")
        if s.layout == "chips" and not 2 <= len(s.chips) <= 8:
            probs.append(f"{where}: chips needs 2-8 pieces")
        for r in s.rows:
            if len(r.text) > 36:
                probs.append(f"{where}: row '{r.text[:20]}...' is {len(r.text)} characters; at most 32")
        for pid in [s.picture, *(r.picture for r in s.rows)]:
            if pid and pid not in ids:
                probs.append(f"{where}: picture '{pid}' is not in pictures")
        shown = " ".join([s.kicker, s.headline, s.value, s.label, s.box, *s.chips, *(r.text for r in s.rows)])
        made_up = [x for x in re.findall(r"\d[\d.,]*", shown) if x.rstrip(".,") not in {y.rstrip(".,") for y in spoken}]
        if made_up and "example" not in s.note.lower():
            probs.append(f"{where}: shows {', '.join(made_up)}, which the speaker never says (say it, or add note 'Example numbers')")
        if s.layout not in LAYOUTS:
            probs.append(f"{where}: unknown layout")
    return probs


_SVG_BAD = re.compile(r"<\s*(script|foreignObject|iframe|image|use|a)\b|\bon\w+\s*=|javascript:|href\s*=|url\s*\(", re.I)


def clean_svg(svg: str | None) -> str | None:
    """Claude's SVG, if it is a plain drawing: no script, events, links, images or external references."""
    if not svg:
        return None
    s = svg.strip()
    if not s.lower().startswith("<svg") or not s.lower().endswith("</svg>") or len(s) > 20000 or _SVG_BAD.search(s):
        return None
    s = re.sub(r"\s(width|height)\s*=\s*\"[^\"]*\"", "", s, count=2)
    return s.replace("<svg", '<svg width="100%" height="100%" preserveAspectRatio="xMidYMid meet"', 1)


def scene_times(plan, sents: list[dict], speech: float) -> list[tuple[float, float]]:
    """Each scene's [start, end) on the trimmed timeline: from its first sentence to the next scene; the last scene
    holds HOLD_END after the voice."""
    starts = [0.0] + [max(0.0, sents[s.from_sentence]["start"] - 0.15) for s in plan.scenes[1:]]
    ends = starts[1:] + [speech + HOLD_END]
    return [(round(a, 2), round(b, 2)) for a, b in zip(starts, ends)]


# ---------------------------------------------------------------- steps


def _stage(log: logging.Logger, sid: str, name: str, fn):
    log.info("stage %s %s: running", sid, name)
    t0 = time.monotonic()
    try:
        out = fn()
    except Exception as e:  # noqa: BLE001  (the app shows the reason; the traceback goes to the log)
        log.exception("stage %s %s FAILED: %s", sid, name, str(e).splitlines()[0][:300] if str(e) else type(e).__name__)
        raise
    log.info("stage %s %s: done in %.1fs", sid, name, time.monotonic() - t0)
    return out


def _ff(args: list[str]) -> None:
    r = subprocess.run(["ffmpeg", "-v", "error", "-y", *args], capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        raise RuntimeError(f"ffmpeg failed: {r.stderr.strip()[-400:]}")


def _duration(p: Path) -> float:
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(p)], capture_output=True, text=True)
    return float(r.stdout.strip() or 0)


def free_ram_gb() -> float:
    import ctypes

    class MS(ctypes.Structure):
        _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong), ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong), ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong), ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]  # fmt: skip

    m = MS()
    m.dwLength = ctypes.sizeof(MS)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)):
        return 0.0
    return m.ullAvailPhys / 1e9


def step_upright(cfg, d: Path, log) -> str:
    """-> the ffmpeg filter that turns the recording upright ("" = already upright)."""
    m = meta(d)
    rot = ROTATE[m.get("rotate", "auto")]
    if rot is not None:
        log.info("rotation chosen by the owner: %s", m.get("rotate"))
        return rot
    from pipeline import llm
    from pipeline.schemas.common import Strict

    class Upright(Strict):
        head: str  # up | left | right | down: where the top of the speaker's head points in the picture

    src = d / "src" / m["source"]
    frame = d / "work" / "frame.jpg"
    frame.parent.mkdir(exist_ok=True)
    _ff(["-ss", f"{max(0.0, _duration(src) / 2):.2f}", "-i", str(src), "-frames:v", "1", "-vf", "scale=512:-2", str(frame)])
    ans = llm.complete("self_upright.md", "Where does the top of the speaker's head point in this picture?", Upright,
                       engine="claude", config=cfg, images=[frame])  # fmt: skip
    head = ans.head.strip().lower()
    log.info("Claude: the head points %s", head)
    return {"left": ROTATE["left"], "right": ROTATE["right"], "down": ROTATE["flip"]}.get(head, "")


def step_words(cfg, d: Path, turn: str, log) -> tuple[list[dict], float]:
    from pipeline.gpu import run_worker

    m = meta(d)
    src, work = d / "src" / m["source"], d / "work"
    work.mkdir(exist_ok=True)
    up = work / "upright.mp4"
    vf = ",".join(x for x in (turn, f"fps={FPS}", "scale=trunc(iw/2)*2:trunc(ih/2)*2") if x)
    _ff(["-i", str(src), "-vf", vf, "-c:v", "libx264", "-crf", "16", "-preset", "fast", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", str(up)])
    wav = work / "a16.wav"
    _ff(["-i", str(up), "-ac", "1", "-ar", "16000", str(wav)])
    asr = work / "asr.json"
    run_worker("asr", "transcribe.py", [str(wav), str(asr)], gpu=cfg.gpus.transcribe, stage="self words", log=log, timeout_s=1800)
    words = words_of(json.loads(asr.read_text(encoding="utf-8")))
    if len(words) < 5:
        raise PipelineError(ErrorCode.MISSING_INPUT, "no speech found in the recording", stage="self words")
    return words, _duration(up)


def step_trim(d: Path, words: list[dict], total: float, log) -> tuple[list[dict], float]:
    work, assets = d / "work", d / "project" / "assets"
    assets.mkdir(parents=True, exist_ok=True)
    segs = keep_segments(words, total)
    parts = "".join(f"[0:v]trim={a}:{b},setpts=PTS-STARTPTS[v{i}];[0:a]atrim={a}:{b},asetpts=PTS-STARTPTS[a{i}];" for i, (a, b) in enumerate(segs))
    joined = "".join(f"[v{i}][a{i}]" for i in range(len(segs)))
    fc = f"{parts}{joined}concat=n={len(segs)}:v=1:a=1[v][a0];[a0]highpass=f=70,loudnorm=I=-14:TP=-1.5:LRA=7,aresample=48000[a]"
    cut = work / "cut.mp4"
    _ff(["-i", str(work / "upright.mp4"), "-filter_complex", fc, "-map", "[v]", "-map", "[a]", "-c:v", "libx264", "-crf", "16",
         "-preset", "fast", "-pix_fmt", "yuv420p", "-r", str(FPS), "-c:a", "aac", "-b:a", "192k", str(cut)])  # fmt: skip
    _ff(["-i", str(cut), "-vn", "-c:a", "copy", str(assets / "voice.m4a")])
    new = [{**w, "start": remap(w["start"], segs), "end": remap(w["end"], segs)} for w in words]
    (work / "words.json").write_text(json.dumps(new), encoding="utf-8")
    speech = _duration(cut)
    log.info("kept %d part(s): %.1f s of %.1f s", len(segs), speech, total)
    return new, speech


def step_gaze(cfg, d: Path, log) -> None:
    """OWNER 2026-12-15: centre the speaker's eyes on the camera (LivePortrait wrapper on GPU 1). Non-fatal: a missing
    Docker image or a tool failure leaves the original clip in place and the pipeline keeps going. Writes a backup to
    work/cut_pre_gaze.mp4 so the owner can A/B the look."""
    from pipeline import lmturn
    from pipeline.gpu import _local_cfg, require_vram

    m = meta(d)
    if m.get("gaze", "fix") == "off":
        log.info("gaze: 'off' in selfvid.json — skipping")
        return
    work = d / "work"
    cut = work / "cut.mp4"
    if not cut.exists():
        raise RuntimeError("step_gaze needs work/cut.mp4 (step_trim first)")
    tools = LIPSYNC_ROOT / "tools" / "eye_center.py"
    lp_weights = LIPSYNC_ROOT / "LivePortrait" / "pretrained_weights" / "liveportrait"
    if not tools.exists() or not lp_weights.exists():
        log.warning("gaze: skipping — %s or LivePortrait weights are missing", tools)
        return
    require_vram(cfg.gpus.transcribe, GAZE_VRAM_GB, stage="self gaze", log=log)
    backup = work / "cut_pre_gaze.mp4"
    if not backup.exists():
        shutil.copy2(cut, backup)
    out = work / "cut_eye.mp4"
    out.unlink(missing_ok=True)
    cmd = [
        "docker", "run", "--rm", "--gpus", "all",
        "-e", f"CUDA_VISIBLE_DEVICES={cfg.gpus.transcribe}",
        "-e", "LIPSYNC_VRAM_FRACTION=0.75",
        "--shm-size=4g",
        "-v", f"{LIPSYNC_ROOT / 'LivePortrait'}:/lp",
        "-v", f"{LIPSYNC_ROOT / 'tools'}:/tools",
        "-v", f"{work}:/work",
        "-w", "/lp", "liveportrait:1",
        "python", "/tools/eye_center.py", "/work/cut_pre_gaze.mp4", "/work/cut_eye.mp4",
    ]
    env = {**os.environ, "MSYS_NO_PATHCONV": "1"}
    log.info("gaze: LivePortrait eye-centre on GPU %d (liveportrait:1)", cfg.gpus.transcribe)
    with lmturn.gpu_turn(_local_cfg(), "LivePortrait eye-center (self gaze)", log, strict=True):
        r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=GAZE_TIMEOUT_S, env=env)  # fmt: skip
    for line in (r.stdout or "").splitlines()[-6:]:
        log.info("gaze: %s", line)
    if r.returncode != 0:
        tail = ((r.stdout or "") + "\n" + (r.stderr or "")).strip().splitlines()[-25:]
        log.warning("gaze: LivePortrait failed (%d) — keeping the original clip. Last lines:\n%s",
                    r.returncode, "\n".join(tail))  # fmt: skip
        out.unlink(missing_ok=True)
        return
    if not out.exists() or out.stat().st_size == 0:
        log.warning("gaze: no output file — keeping the original clip")
        return
    shutil.move(out, cut)
    log.info("gaze: eyes centred on the camera (backup at %s)", backup.name)


def _size(f: Path) -> tuple[int, int]:
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height", "-of", "csv=p=0", str(f)],
                       capture_output=True, text=True)  # fmt: skip
    try:
        w, h = r.stdout.strip().split(",")[:2]
        return int(w), int(h)
    except ValueError:
        return BW, BH


def _upright(f: Path) -> bool:
    w, h = _size(f)
    return h > w


def _hair_cut(d: Path) -> bool:
    f = d / "work" / "hair_cut.json"
    return f.exists() and json.loads(f.read_text(encoding="utf-8")) is True


def _speaker_html(proj: Path, speech: float, out: bool, hair_cut: bool = False) -> tuple[str, str]:
    """-> (css, html) of the cut-out speaker at the bottom: inside the violet box, or ("out") with the head above it."""
    video = (f'<video id="presenter" class="clip" src="assets/presenter.webm" data-start="0" data-duration="{speech:.2f}" data-track-index="0" '
             'muted playsinline data-layout-allow-occlusion data-layout-allow-overflow></video>')  # fmt: skip
    fade = "linear-gradient(to right, transparent 0, #000 9%, #000 91%, transparent 100%)"
    mask = f"-webkit-mask-image: {fade}; mask-image: {fade};"
    if not out:
        css = f"""#pwrap {{ position: absolute; left: {BX}px; top: {BY + round(BH * (1 - SPEAKER_SCALE))}px; width: {BW}px; height: {round(BH * SPEAKER_SCALE)}px; border-radius: 36px; overflow: hidden; z-index: 2;
                background: {SPEAKER_BG}; box-shadow: 0 18px 40px rgba(23,24,31,.18); }}
      #pwrap video {{ position: absolute; left: {round(BW * (1 - SPEAKER_SCALE) / 2)}px; top: 0; width: {round(BW * SPEAKER_SCALE)}px;
                     height: 100%; object-fit: cover; {mask} }}"""
        return css, f'<div id="pwrap">{video}</div>'
    vw, vh = _size(proj / "assets" / "presenter.webm")
    tall = vh > vw
    high = OUT_H_TALL if tall else OUT_H
    show_w, up = round(high * vw / vh), 0 if hair_cut else round(high * OUT_RISE)
    if tall:  # the recording's own sides cut the shoulders: a round, clean shoulder line instead of a straight cut
        fade = "linear-gradient(to bottom, #000 67%, transparent 68%), radial-gradient(ellipse 50% 42% at 50% 100%, #000 98%, transparent 100%)"
    else:
        fade = "linear-gradient(to bottom, #000 52%, transparent 66%), linear-gradient(to right, transparent 0, #000 9%, #000 91%, transparent 100%)"
    mask = f"-webkit-mask-image: {fade}; mask-image: {fade};"
    # #pwrap is as tall as the speaker and clips only its lower corners; the panel fills the part under the head
    css = f"""#pwrap {{ position: absolute; left: {BX}px; top: {BY + BH - high}px; width: {BW}px; height: {high}px; z-index: 2; }}
      #panel {{ position: absolute; left: 0; right: 0; top: {up}px; bottom: 0; border-radius: 36px; background: {SPEAKER_BG}; box-shadow: 0 18px 40px rgba(23,24,31,.18); }}
      #pclip {{ position: absolute; inset: 0; border-radius: 0 0 36px 36px; overflow: hidden; }}
      #pwrap video {{ position: absolute; left: {round((BW - show_w) / 2)}px; top: 0; width: {show_w}px; height: 100%; object-fit: cover; {mask} }}
      #frame {{ position: absolute; inset: {OUT_INSET}px; border: {OUT_LINE}px solid {ACCENT}; border-radius: 44px; z-index: 4; pointer-events: none; }}"""
    return css, f'<div id="pwrap"><div id="panel"></div><div id="pclip">{video}</div></div>\n      <div id="frame"></div>'


def step_cutout(cfg, d: Path, log) -> None:
    from pipeline.gpu import run_worker

    work = d / "work"
    raw = work / "presenter_raw.webm"
    out = is_self(d) and meta(d).get("template") == "out"  # the head stands free on the light page: a cleaner edge
    run_worker("camera", "matte.py", [str(work / "cut.mp4"), str(raw), *(["--firm"] if out else [])], gpu=cfg.gpus.transcribe, stage="self cutout", log=log, timeout_s=3600)
    py = ROOT / "workers" / "camera" / ".venv" / "Scripts" / "python.exe"
    size = [str(BW), str(OUT_TALL if out and _upright(work / "cut.mp4") else BH)] + (["out"] if out else [])
    r = subprocess.run([str(py), "-I", str(ROOT / "workers" / "camera" / "track_crop.py"), str(raw), str(d / "project" / "assets" / "presenter.webm"), *size],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")  # fmt: skip
    if r.returncode != 0:
        raise RuntimeError(f"centring the speaker failed: {(r.stdout + r.stderr).strip()[-300:]}")
    if out:
        cut = '"hair_cut": true' in r.stdout
        work.mkdir(parents=True, exist_ok=True)
        (work / "hair_cut.json").write_text(json.dumps(cut), encoding="utf-8")
        if cut:
            log.warning("the camera cut off the top of the hair in this recording: the head stays inside the box (leave space above it next time)")
    log.info("speaker centred: %s", r.stdout.strip().splitlines()[-1][:200] if r.stdout.strip() else "")


def step_plan(cfg, d: Path, words: list[dict], speech: float, log):
    from pipeline import llm
    from pipeline.schemas.selfvid import SelfPlan

    m = meta(d)
    sents = sentences(words)
    text_in = (f"Video length: {speech:.1f} s\n" + (f"The speaker's title idea: {m['name']}\n" if m.get("name") else "")
               + "Transcript sentences:\n" + "\n".join(f"[{s['i']}] {s['start']:.1f}-{s['end']:.1f}s: {s['text']}" for s in sents))  # fmt: skip
    rule = ("Draw every picture yourself: `svg` = a complete <svg viewBox=\"0 0 200 200\"> line drawing, stroke #17181f width 6-8, "
            "round caps and joins, fills only #ffffff or #e4ddf7, exactly one small part #5b3df5; no text, no <image>, no scripts, no links."
            if m["pictures"] == "claude" else "Leave `svg` null: an image model draws each picture from its brief.")  # fmt: skip
    n = len(sents)
    var = {"min_scenes": max(2, min(n, round(speech / 8))), "max_scenes": max(3, min(n, round(speech / 4))), "pictures_rule": rule}
    engine = llm.engine_for(cfg, "script")
    token = llm.debug_dir.set(d / "llm" / "plan")
    try:
        plan = llm.complete("self_plan.md", text_in, SelfPlan, engine=engine, config=cfg, variables=var)
        probs = plan_problems(plan, n, " ".join(w["text"] for w in words))
        if probs:
            log.info("plan: %d problem(s), one repair: %s", len(probs), "; ".join(probs)[:400])
            fix = (text_in + "\n\nYour last plan breaks these rules. Fix every one and answer again in full:\n- " + "\n- ".join(probs)
                   + "\n\nYour last plan:\n" + plan.model_dump_json(indent=1))  # fmt: skip
            plan = llm.complete("self_plan.md", fix, SelfPlan, engine=engine, config=cfg, variables=var)
            left = plan_problems(plan, n, " ".join(w["text"] for w in words))
            if left:
                log.warning("plan still has %d problem(s); building it anyway: %s", len(left), "; ".join(left)[:400])
    finally:
        llm.debug_dir.reset(token)
    plan = _repair_order(plan, n)
    (d / "plan.json").write_text(plan.model_dump_json(indent=1), encoding="utf-8")
    log.info("plan: %d scenes, %d pictures (%s)", len(plan.scenes), len(plan.pictures), m["pictures"])
    return plan


def _repair_order(plan, n: int):
    """Code safety net: scenes with a sentence number out of order or range are dropped; the first starts at 0."""
    keep, prev = [], -1
    for s in plan.scenes:
        if prev < s.from_sentence < n:
            keep.append(s)
            prev = s.from_sentence
    if not keep:
        keep = plan.scenes[:1]
    keep[0] = keep[0].model_copy(update={"from_sentence": 0})
    return plan.model_copy(update={"scenes": keep})


def step_pictures(cfg, d: Path, plan, log) -> dict[str, str]:
    """-> {picture id: HTML for it} (an <img> of a cut-out Qwen sticker, or Claude's SVG)."""
    used = {p for s in plan.scenes for p in [s.picture, *(r.picture for r in s.rows)] if p}
    pics = [p for p in plan.pictures if p.id in used]
    mode = meta(d)["pictures"]
    out: dict[str, str] = {}
    if mode == "qwen":
        free = free_ram_gb()
        if free < QWEN_MIN_RAM_GB:
            log.warning("only %.0f GB of RAM free (Qwen-Image needs %.0f): drawing the pictures with Claude instead", free, QWEN_MIN_RAM_GB)
            mode = "claude"
        else:
            out = _qwen_pictures(cfg, d, pics, log)
    missing = [p for p in pics if p.id not in out]
    if missing and mode == "claude" and any(not clean_svg(p.svg) for p in missing):
        missing = _claude_svgs(cfg, d, missing, log)
    for p in missing:
        svg = clean_svg(p.svg)
        if svg:
            out[p.id] = f'<div class="svg">{svg}</div>'
    log.info("pictures ready: %d of %d", len(out), len(pics))
    return out


def _qwen_pictures(cfg, d: Path, pics, log) -> dict[str, str]:
    from pipeline.gpu import require_vram, run_worker

    pd, ad = d / "pictures", d / "project" / "assets" / "pictures"
    pd.mkdir(exist_ok=True)
    ad.mkdir(parents=True, exist_ok=True)
    out: dict[str, str] = {}
    todo = list(pics)
    for rnd, seed0 in enumerate((4100, 9300)):  # a picture whose backdrop can't be cut off is drawn once more
        if not todo:
            break
        items = [{"id": p.id, "prompt": " ".join(f"{STICKER_STYLE} {p.brief} {STICKER_COLOURS} {STICKER_PLACE}".split()),
                  "out": str(pd / f"{p.id}-{rnd}.png"), "seed": seed0 + i, "plate": True, "width": 1024, "height": 1024}
                 for i, p in enumerate(todo) if not (pd / f"{p.id}-{rnd}.png").exists()]  # fmt: skip
        if items:
            job = pd / f"_job{rnd}.json"
            job.write_text(json.dumps({"items": items, "lightning": cfg.studio.lightning, "low_ram": True}), encoding="utf-8")
            require_vram(cfg.studio.image_gpu, cfg.studio.image_min_free_vram_gb, stage="self pictures", log=log)
            log.info("images: %d picture(s) for Qwen-Image (round %d)", len(items), rnd + 1)
            run_worker("qwen", "generate.py", [str(job)], gpu=cfg.studio.image_gpu, stage="self pictures", log=log, timeout_s=3600)
        cut_job = pd / f"_cut{rnd}.json"
        cut_job.write_text(json.dumps({"items": [{"id": p.id, "src": str(pd / f"{p.id}-{rnd}.png"), "out": str(ad / f"{p.id}.png")}
                                                 for p in todo if (pd / f"{p.id}-{rnd}.png").exists()]}), encoding="utf-8")  # fmt: skip
        py = ROOT / "workers" / "qwen" / ".venv" / "Scripts" / "python.exe"
        r = subprocess.run([str(py), "-I", str(ROOT / "workers" / "qwen" / "cutout.py"), str(cut_job)], capture_output=True, text=True,
                           encoding="utf-8", errors="replace")  # fmt: skip
        ok = set()
        for line in r.stdout.splitlines():
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if rec.get("ok"):
                if rec.get("cut_off") and rnd == 0:  # drawn off the picture's edge: once more; this one only if that fails
                    log.info("picture %s runs off its edge: drawn again", rec["id"])
                else:
                    ok.add(rec["id"])
                out[rec["id"]] = f'<img class="png" src="assets/pictures/{rec["id"]}.png">'
        todo = [p for p in todo if p.id not in ok]
        if todo:
            log.info("pictures not cut cleanly (round %d): %s", rnd + 1, ", ".join(p.id for p in todo))
    return out


def _claude_svgs(cfg, d: Path, pics, log):
    """Pictures without a usable SVG: Claude draws them in one call."""
    from pipeline import llm
    from pipeline.schemas.common import Strict
    from pipeline.schemas.selfvid import SvPicture

    class Drawings(Strict):
        pictures: list[SvPicture]

    text = "\n".join(f"- {p.id}: {p.brief}" for p in pics)
    token = llm.debug_dir.set(d / "llm" / "drawings")
    try:
        got = llm.complete("self_drawings.md", text, Drawings, engine=llm.engine_for(cfg, "script"), config=cfg)
    finally:
        llm.debug_dir.reset(token)
    by = {p.id: p for p in got.pictures}
    return [by.get(p.id, p) for p in pics]


# ---------------------------------------------------------------- build (HyperFrames)

CSS = f"""
  * {{ box-sizing: border-box; margin: 0; }}
  .stage {{ position: absolute; left: 60px; top: 150px; width: 960px; height: 900px; display: flex; flex-direction: column;
           align-items: center; justify-content: center; gap: 26px; font-family: Inter, sans-serif; color: {INK}; }}
  .card {{ background: #fff; border-radius: 28px; box-shadow: 0 18px 50px rgba(23,24,31,.12); padding: 26px 32px; }}
  .kick {{ font-size: 34px; font-weight: 700; letter-spacing: .14em; text-transform: uppercase; color: {ACCENT}; text-align: center; }}
  .head {{ font-size: 56px; font-weight: 700; line-height: 1.1; text-align: center; max-width: 940px; }}
  .v {{ color: {ACCENT}; }}
  .note {{ font-size: 28px; color: #6b6f78; font-weight: 500; }}
  .pic {{ display: flex; align-items: center; justify-content: center; }}
  .pic .png {{ max-width: 100%; max-height: 100%; object-fit: contain; display: block; }}
  .pic .svg {{ width: 100%; height: 100%; }}
  .bubble {{ background: {ACCENT}; color: #fff; font-size: 40px; font-weight: 500; padding: 20px 30px; border-radius: 30px; border-bottom-right-radius: 8px; }}
  .row {{ display: flex; align-items: center; gap: 28px; width: 860px; padding: 18px 30px; }}
  .row .pic {{ width: 120px; height: 120px; flex: none; }}
  .row b {{ font-size: 42px; font-weight: 700; flex: 1; }}
  .flow {{ display: flex; align-items: center; gap: 14px; }}
  .step {{ display: flex; flex-direction: column; align-items: center; gap: 12px; width: 260px; }}
  .step .pic {{ width: 240px; height: 240px; }}
  .step b, .side b {{ font-size: 36px; font-weight: 700; text-align: center; }}
  .side {{ position: relative; width: 430px; display: flex; flex-direction: column; align-items: center; gap: 12px; }}
  .side .pic {{ width: 260px; height: 240px; }}
  .big {{ font-size: 120px; font-weight: 700; color: {ACCENT}; line-height: 1; }}
  .chip {{ white-space: nowrap; font-size: 46px; font-weight: 700; padding: 12px 24px; border: 5px solid; border-radius: 18px; background: #fff; }}
  .strike {{ position: relative; font-size: 44px; font-weight: 700; color: #6b6f78; }}
  .final {{ background: {ACCENT}; color: #fff; font-size: 64px; font-weight: 700; line-height: 1.08; text-align: center; padding: 36px 44px; border-radius: 28px; max-width: 900px; }}
  .final .v {{ color: #fff6cc; }}  /* OWNER 2026-12-15: the highlighted word on the violet closing card, not violet (which would be invisible) */
"""
HELPERS = """
      const tl = gsap.timeline({ paused: true });
      const pop = (s, t) => tl.fromTo(s, {opacity: 0, scale: .8}, {opacity: 1, scale: 1, duration: .45, ease: "back.out(1.6)"}, t);
      const rise = (s, t) => tl.fromTo(s, {opacity: 0, y: 50}, {opacity: 1, y: 0, duration: .45, ease: "power3.out"}, t);
      const fade = (s, t) => tl.fromTo(s, {opacity: 0}, {opacity: 1, duration: .3, ease: "none"}, t);
      const draw = (s, t) => document.querySelectorAll(s).forEach((el) => { const L = el.getTotalLength ? el.getTotalLength() : 400;
        tl.fromTo(el, {strokeDasharray: L, strokeDashoffset: L, opacity: 0}, {strokeDashoffset: 0, opacity: 1, duration: .35, ease: "power2.inOut"}, t); });
"""
CHIP_COLS = ["#5b3df5", "#c24a08", "#157a42", "#c2367f"]
X_SVG = ('<svg class="mk" width="84" height="84" viewBox="0 0 90 90"><path class="ln" d="M14 14 L76 76 M76 14 L14 76" stroke="#d64545" '
         'stroke-width="12" stroke-linecap="round" fill="none"/></svg>')  # fmt: skip
CHECK_SVG = ('<svg class="mk" width="84" height="84" viewBox="0 0 90 90"><path class="ln" d="M12 48 L36 72 L78 18" stroke="#157a42" '
             'stroke-width="12" stroke-linecap="round" stroke-linejoin="round" fill="none"/></svg>')  # fmt: skip


def _e(s: str) -> str:
    return html.escape(s or "", quote=True)


def _headline(s) -> str:
    text = _e(s.headline)
    hl = (s.highlight or "").strip()
    if hl:
        i = s.headline.lower().find(hl.lower())
        if i >= 0:
            text = _e(s.headline[:i]) + f'<span class="v">{_e(s.headline[i:i + len(hl)])}</span>' + _e(s.headline[i + len(hl):])
    return text


def _pic(pics: dict[str, str], pid: str | None, w: int, h: int) -> str:
    if not pid or pid not in pics:
        return ""
    return f'<div class="pic" style="width:{w}px;height:{h}px">{pics[pid]}</div>'


def scene_html(s, k: int, pics: dict[str, str]) -> tuple[str, list[tuple[str, str, str]]]:
    """-> (body HTML, [(css selector, animation, cue)]) for one scene; ids are prefixed s<k>-."""
    p, parts, anim = f"s{k}", [], []

    def add(html_: str, sel: str, how: str, cue: str = "") -> None:
        parts.append(html_)
        anim.append((sel, how, cue))

    if s.kicker:
        add(f'<div class="kick" id="{p}-k">{_e(s.kicker)}</div>', f"#{p}-k", "fade")
    lay = s.layout
    if lay in ("intro", "picture", "number") and s.picture:
        size = {"intro": (540, 480), "picture": (880, 520), "number": (300, 260)}[lay]
        pic = _pic(pics, s.picture, *size)
        if pic:
            add(f'<div id="{p}-pic">{pic}</div>', f"#{p}-pic", "pop")
    if lay == "intro" and s.bubble:
        add(f'<div class="bubble" id="{p}-b">{_e(s.bubble)}</div>', f"#{p}-b", "pop")
    if lay == "number":
        add(f'<div class="card" id="{p}-n" style="display:flex;flex-direction:column;align-items:center;gap:8px;padding:30px 60px">'
            f'<div class="big">{_e(s.value)}</div><div style="font-size:40px;font-weight:700">{_e(s.label)}</div></div>', f"#{p}-n", "pop", s.cue)  # fmt: skip
    if lay == "list":
        for i, r in enumerate(s.rows):
            mark = X_SVG if r.mark == "x" else CHECK_SVG if r.mark == "check" else ""
            add(f'<div class="card row" id="{p}-r{i}">{_pic(pics, r.picture, 120, 120)}<b>{_e(r.text)}</b>{mark}</div>', f"#{p}-r{i}", "rise", r.cue)
    if lay == "flow":
        steps = []
        for i, r in enumerate(s.rows):
            if i:
                steps.append(f'<svg id="{p}-a{i}" width="60" height="60" viewBox="0 0 60 60"><path d="M6 30 H48 M32 14 L50 30 L32 46" stroke="{INK}" '
                             'stroke-width="7" fill="none" stroke-linecap="round" stroke-linejoin="round"/></svg>')  # fmt: skip
            steps.append(f'<div class="step" id="{p}-r{i}">{_pic(pics, r.picture, 240, 240)}<b>{_e(r.text)}</b></div>')
        parts.append(f'<div class="flow">{"".join(steps)}</div>')
        for i, r in enumerate(s.rows):
            if i:
                anim.append((f"#{p}-a{i}", "fade", r.cue))
            anim.append((f"#{p}-r{i}", "pop", r.cue))
    if lay == "compare":
        sides = []
        for i, r in enumerate(s.rows[:2]):
            x = (f'<svg class="abs-x" style="position:absolute;left:115px;top:10px" width="200" height="230" viewBox="0 0 200 230">'
                 f'<path class="ln" d="M10 10 L190 220 M190 10 L10 220" stroke="#d64545" stroke-width="12" stroke-linecap="round" fill="none"/></svg>'
                 if r.mark == "x" else "")  # fmt: skip
            sides.append(f'<div class="card side" id="{p}-r{i}">{_pic(pics, r.picture, 260, 240)}<b>{_e(r.text)}</b>{x}</div>')
        parts.append(f'<div style="display:flex;gap:26px">{"".join(sides)}</div>')
        for i, r in enumerate(s.rows[:2]):
            anim.append((f"#{p}-r{i}", "pop", r.cue))
    if lay == "chips":
        add(f'<div class="card" id="{p}-box" style="font-size:48px;font-weight:500;text-align:center;min-width:600px">{_e(s.box)}</div>', f"#{p}-box", "rise")
        chips = "".join(f'<span class="chip" style="border-color:{CHIP_COLS[i % 4]};color:{CHIP_COLS[i % 4]}">{_e(c)}</span>' for i, c in enumerate(s.chips))
        add(f'<div id="{p}-chips" style="display:flex;gap:14px;flex-wrap:wrap;justify-content:center;max-width:940px">{chips}</div>', f"#{p}-chips .chip", "chips", s.cue)
    if lay == "closing":
        if s.strike:
            add(f'<div class="card strike" id="{p}-sk">{_e(s.strike)}<svg style="position:absolute;left:20px;top:50%" width="94%" height="14">'
                f'<line class="ln" x1="0" y1="7" x2="100%" y2="7" stroke="#d64545" stroke-width="10" stroke-linecap="round"/></svg></div>', f"#{p}-sk", "strike")  # fmt: skip
            # OWNER 2026-12-15 end-of-video blur fix: the strike card id was `{p}-st`, same as the stage wrapper below
            # in scene_html's template; that collision let the strike's "rise" / "fade-in" animations hit the whole
            # scene, and read as subtle double-bounce on the closing card. `-sk` disambiguates the two.
        pic = _pic(pics, s.picture, 600, 300)
        if pic:
            add(f'<div id="{p}-pic">{pic}</div>', f"#{p}-pic", "pop")
        add(f'<div class="final" id="{p}-h">{_headline(s)}</div>', f"#{p}-h", "pop", s.cue)
    elif s.headline:
        add(f'<div class="head" id="{p}-h">{_headline(s)}</div>', f"#{p}-h", "rise", s.cue)
    if s.note:
        add(f'<div class="note" id="{p}-note">{_e(s.note)}</div>', f"#{p}-note", "fade")
    return "\n".join(parts), anim


def _anim_js(anim: list[tuple[str, str, str]], start: float, end: float, words: list[dict], texts: dict[str, int]) -> str:
    """Each element appears on its cue word (else spread over the scene's first part), early enough to be read."""
    n = len(anim)
    js = []
    for i, (sel, how, cue) in enumerate(anim):
        t = cue_time(cue, words, start, end) if cue else None
        default = start + 0.15 + i * min(0.9, max(0.25, (end - start) * 0.55 / max(1, n)))
        t = default if t is None else max(start + 0.1, t - 0.1)
        t = min(t, end - 0.3 - (0.5 + 0.3 * texts.get(sel, 3)))  # held long enough to read before the scene ends
        t = max(start + 0.05, t) - start
        js.append({"fade": f'fade("{sel}", {t:.2f});', "pop": f'pop("{sel}", {t:.2f});', "rise": f'rise("{sel}", {t:.2f});',
                   "chips": f'tl.fromTo("{sel}", {{opacity: 0, y: -30, scale: .7}}, {{opacity: 1, y: 0, scale: 1, duration: .3, stagger: .1, ease: "back.out(1.8)"}}, {t:.2f});',
                   "strike": f'rise("{sel}", {t:.2f}); draw("{sel} .ln", {t + 1.0:.2f});'}[how])  # fmt: skip
        if how == "rise" and sel.split("-")[-1].startswith("r"):
            js.append(f'draw("{sel} .ln", {t + 0.6:.2f});')
        if how == "pop" and "-r" in sel:
            js.append(f'draw("{sel} .ln", {t + 0.6:.2f});')
    return "\n      ".join(js)


def build(d: Path, plan, pics: dict[str, str], words: list[dict], speech: float, log) -> Path:
    proj = d / "project"
    (proj / "compositions").mkdir(parents=True, exist_ok=True)
    (proj / "assets" / "vendor").mkdir(parents=True, exist_ok=True)
    from pipeline import collage

    shutil.copy2(collage.GSAP, proj / "assets" / "vendor" / "gsap.min.js")
    fonts = proj / "assets" / "fonts"
    fonts.mkdir(exist_ok=True)
    for w in (400, 500, 700):
        shutil.copy2(ROOT / "assets" / "fonts" / "inter" / f"inter-latin-{w}-normal.woff2", fonts / f"inter-{w}.woff2")
    shutil.copy2(ROOT / "assets" / "brand" / "alfaanalytics-mark.svg", proj / "assets" / "brand-mark.svg")
    template = (meta(d) if is_self(d) else {}).get("template", "box")
    split = template == "split"
    if split:  # the speaker's own (trimmed, gaze-fixed) recording, background kept; the voice plays from voice.m4a
        shutil.copy2(d / "work" / "cut.mp4", proj / "assets" / "speaker.mp4")
    sents = sentences(words)
    times = scene_times(plan, sents, speech)
    dur = round(speech + HOLD_END + OUTRO_SEC, 2)
    outro_at = round(speech + HOLD_END, 2)
    hosts = []
    for k, (s, (a, b)) in enumerate(zip(plan.scenes, times)):
        body, anim = scene_html(s, k, pics)
        texts = {sel: _text_words(body, sel) for sel, _, _ in anim}
        js = _anim_js(anim, a, b, words, texts)
        # OWNER 2026-12-15 end-of-video blur fix: the fade-out used to fire for the closing scene too, so it faded to
        # the dotted beige background while the purple outro was still popping in — the frame around outro_at looked
        # washed out. Scenes that end right at outro_at (the closing scene) now stay opaque; the z-index-5 outro
        # covers them in one clean cut. Between scenes nothing changes — they still crossfade through the shared
        # backdrop as before.
        last_before_outro = b >= outro_at - 0.01
        fit_css = (f" .fit {{ position: absolute; left: 0; top: 0; width: {W}px; height: {H}px; transform-origin: 50% 0; transform: {SPLIT_FIT}; }}"
                   if split else "")
        fit_open, fit_close = ('<div class="fit">', "</div>") if split else ("", "")
        fade_out = ("" if b >= dur - 0.01 or last_before_outro
                    else f'tl.to("#s{k}-st", {{opacity: 0, duration: .25, ease: "power2.in"}}, {max(0.3, b - a - 0.28):.2f});')
        (proj / "compositions" / f"s{k}.html").write_text(f"""<template>
  <style>#root {{ position: absolute; inset: 0; }} {CSS}{fit_css}</style>
  <div id="root" data-composition-id="s{k}" data-width="{W}" data-height="{H}">
    {fit_open}<div class="stage" id="s{k}-st">{body}</div>{fit_close}
  </div>
  <script>
    (function () {{{HELPERS}
      tl.fromTo("#s{k}-st", {{opacity: 0}}, {{opacity: 1, duration: .25}}, 0);
      {js}
      {fade_out}
      window.__timelines["s{k}"] = tl;
    }})();
  </script>
</template>
""", encoding="utf-8")
        hosts.append((f"s{k}", a, b))
    _outro(proj, OUTRO_SEC)
    _captions(proj, words, outro_at, split=split, top=OUT_CAPTION_Y if template == "out" else 1100)  # captions stop before the brand outro starts
    if split:
        _index_split(proj, d, host_html_of(hosts), speech, dur, outro_at)
        log.info("built %d scenes (%.1f s, split screen)", len(hosts), dur)
        return proj
    host_html = host_html_of(hosts)
    spk_css, spk_html = _speaker_html(proj, speech, template == "out", _hair_cut(d))
    faces = "".join(f'@font-face {{ font-family: "Inter"; src: url("assets/fonts/inter-{w}.woff2") format("woff2"); font-weight: {w}; }}\n      '
                    for w in (400, 500, 700))  # fmt: skip
    (proj / "index.html").write_text(f"""<!doctype html>
<!-- A self-explanatory video: the speaker's own recording, cut out in a wide box, with a visual per idea and captions. -->
<html lang="en" data-resolution="portrait">
  <head>
    <meta charset="UTF-8" /><meta name="viewport" content="width={W}, height={H}" />
    <script src="assets/vendor/gsap.min.js"></script>
    <style>
      {faces}body {{ margin: 0; background: {BG}; font-family: Inter, sans-serif; }}
      #bg {{ position: absolute; inset: 0; background: {BG}; background-image: radial-gradient(#d9d1c3 2px, transparent 2px); background-size: 44px 44px; }}
      {spk_css}
    </style>
  </head>
  <body>
    <div id="root" data-composition-id="main" data-start="0" data-duration="{dur}" data-width="{W}" data-height="{H}">
      <div id="bg"></div>
      {spk_html}
      <audio id="voice" class="clip" src="assets/voice.m4a" data-start="0" data-duration="{speech:.2f}" data-track-index="2" data-volume="1"></audio>
{host_html}      <div id="outro" data-composition-id="outro" data-composition-src="compositions/outro.html"
        data-start="{outro_at}" data-duration="{OUTRO_SEC}" data-track-index="1" data-track-kind="graphics"
        data-width="{W}" data-height="{H}" style="z-index:5"></div>
      <div id="captions" data-composition-id="captions" data-composition-src="compositions/captions.html" data-start="0" data-duration="{outro_at}"
        data-track-index="3" data-track-kind="captions" data-width="{W}" data-height="{H}" style="z-index:4"></div>
    </div>
    <script>
      const tl = gsap.timeline({{ paused: true }});
      tl.to("#pwrap", {{opacity: 0, duration: .4, ease: "power2.in"}}, {max(0.0, outro_at - 0.45):.2f});
      tl.to("#bg", {{opacity: 0, duration: .4, ease: "power2.in"}}, {max(0.0, outro_at - 0.1):.2f});
      window.__timelines["main"] = tl;
    </script>
  </body>
</html>
""", encoding="utf-8")
    (proj / "hyperframes.json").write_text(json.dumps({"name": d.name}), encoding="utf-8")
    log.info("built %d scenes (%.1f s)", len(hosts), dur)
    return proj


def host_html_of(hosts: list[tuple[str, float, float]]) -> str:
    return "".join(f'      <div id="{s}" data-composition-id="{s}" data-composition-src="compositions/{s}.html" data-start="{a}" '
                   f'data-duration="{round(b - a, 2)}" data-track-index="1" data-track-kind="graphics" data-width="{W}" data-height="{H}" '
                   f'style="z-index:3"></div>\n' for s, a, b in hosts)  # fmt: skip


def _index_split(proj: Path, d: Path, host_html: str, speech: float, dur: float, outro_at: float) -> None:
    """The split-screen template (OWNER 2026-12-17): the visuals on a light grid panel above SPLIT_Y, the speaker's own
    full recording below it (cropped to fill, the head near the top), captions on the line between."""
    faces = "".join(f'@font-face {{ font-family: "Inter"; src: url("assets/fonts/inter-{w}.woff2") format("woff2"); font-weight: {w}; }}\n      '
                    for w in (400, 500, 700))  # fmt: skip
    (proj / "index.html").write_text(f"""<!doctype html>
<!-- A self-explanatory video, split screen: the visuals on top, the speaker's own recording below, captions on the line between. -->
<html lang="en" data-resolution="portrait">
  <head>
    <meta charset="UTF-8" /><meta name="viewport" content="width={W}, height={H}" />
    <script src="assets/vendor/gsap.min.js"></script>
    <style>
      {faces}body {{ margin: 0; background: #0d0d10; font-family: Inter, sans-serif; }}
      #top {{ position: absolute; left: 0; top: 0; width: {W}px; height: {SPLIT_Y}px; background-color: #fafafa;
              background-image: linear-gradient(#e7e7ea 2px, transparent 2px), linear-gradient(90deg, #e7e7ea 2px, transparent 2px);
              background-size: 90px 90px; background-position: -1px -1px; }}
      #spk {{ position: absolute; left: 0; top: {SPLIT_Y}px; width: {W}px; height: {H - SPLIT_Y}px; overflow: hidden; background: #0d0d10; z-index: 2; }}
      #spk video {{ position: absolute; left: 0; top: 0; width: 100%; height: 100%; object-fit: cover; object-position: 50% 22%; }}
    </style>
  </head>
  <body>
    <div id="root" data-composition-id="main" data-start="0" data-duration="{dur}" data-width="{W}" data-height="{H}">
      <div id="top"></div>
      <div id="spk"><video id="speaker" class="clip" src="assets/speaker.mp4" data-start="0" data-duration="{speech:.2f}" data-track-index="0" muted playsinline data-layout-allow-occlusion data-layout-allow-overflow></video></div>
      <audio id="voice" class="clip" src="assets/voice.m4a" data-start="0" data-duration="{speech:.2f}" data-track-index="2" data-volume="1"></audio>
{host_html}      <div id="outro" data-composition-id="outro" data-composition-src="compositions/outro.html"
        data-start="{outro_at}" data-duration="{OUTRO_SEC}" data-track-index="1" data-track-kind="graphics"
        data-width="{W}" data-height="{H}" style="z-index:5"></div>
      <div id="captions" data-composition-id="captions" data-composition-src="compositions/captions.html" data-start="0" data-duration="{outro_at}"
        data-track-index="3" data-track-kind="captions" data-width="{W}" data-height="{H}" style="z-index:4"></div>
    </div>
    <script>
      const tl = gsap.timeline({{ paused: true }});
      tl.to("#spk", {{opacity: 0, duration: .4, ease: "power2.in"}}, {max(0.0, outro_at - 0.45):.2f});
      tl.to("#top", {{opacity: 0, duration: .4, ease: "power2.in"}}, {max(0.0, outro_at - 0.1):.2f});
      window.__timelines["main"] = tl;
    </script>
  </body>
</html>
""", encoding="utf-8")
    (proj / "hyperframes.json").write_text(json.dumps({"name": d.name}), encoding="utf-8")


def _text_words(body: str, sel: str) -> int:
    """Words inside the element with this id (reading time)."""
    m = re.match(r"#([\w-]+)", sel)
    if not m:
        return 3
    i = body.find(f'id="{m.group(1)}"')
    if i < 0:
        return 3
    end = body.find("\n", i)
    chunk = body[i:end if end > 0 else None]
    return max(1, len(re.sub(r"<[^>]+>", " ", chunk.split(">", 1)[-1]).split()))


def _outro(proj: Path, dur: float) -> None:
    """OWNER 2026-12-15: the end card every self-explanatory video closes on. The Alfa Analytics square mark grows in,
    then "Follow Alfa Analytics for more" rises under it. Full-screen brand tile with the brand gradient; no voice."""
    (proj / "compositions" / "outro.html").write_text(f"""<template>
  <style>
    #root {{ position: absolute; inset: 0; background: #5b3df5; display: flex; flex-direction: column;
            align-items: center; justify-content: center; gap: 48px; }}
    #mark {{ width: 360px; height: 360px; border-radius: 80px; box-shadow: 0 30px 80px rgba(0,0,0,.25); }}
    #tx {{ color: #fff; font-family: Inter, sans-serif; font-weight: 700; font-size: 72px; letter-spacing: -0.5px;
          text-align: center; max-width: 920px; line-height: 1.15; margin: 0; }}
    #handle {{ color: #e4ddf7; font-family: Inter, sans-serif; font-weight: 500; font-size: 42px;
              text-align: center; margin-top: -18px; }}
  </style>
  <div id="root" data-composition-id="outro" data-width="{W}" data-height="{H}">
    <img id="mark" src="../assets/brand-mark.svg" alt="Alfa Analytics" />
    <div id="tx">{OUTRO_TEXT}</div>
    <div id="handle">@alfaanalytics</div>
  </div>
  <script>
    (function () {{
      const tl = gsap.timeline({{ paused: true }});
      tl.fromTo("#mark", {{opacity: 0, scale: .6}}, {{opacity: 1, scale: 1, duration: .55, ease: "back.out(1.6)"}}, 0.10);
      tl.fromTo("#tx", {{opacity: 0, y: 40}}, {{opacity: 1, y: 0, duration: .45, ease: "power3.out"}}, 0.55);
      tl.fromTo("#handle", {{opacity: 0, y: 30}}, {{opacity: 1, y: 0, duration: .40, ease: "power3.out"}}, 0.85);
      window.__timelines["outro"] = tl;
    }})();
  </script>
</template>
""", encoding="utf-8")


def _captions(proj: Path, words: list[dict], dur: float, split: bool = False, top: int = 1100) -> None:
    """Captions: groups of up to 4 words / 24 characters, broken at punctuation; each word lights up as it is said.
    split: up to 3 words / 18 characters, white in a dark box on the line between the visuals and the speaker."""
    n_max, c_max = (3, 18) if split else (4, 24)
    groups, cur = [], []
    for w in words:
        if cur and (len(cur) >= n_max or sum(len(x["text"]) + 1 for x in cur) + len(w["text"]) > c_max):
            groups.append(cur)
            cur = []
        cur.append(w)
        if w["text"][-1:] in ".,?!…":
            groups.append(cur)
            cur = []
    if cur:
        groups.append(cur)
    cap_html, cap_js = "", ""
    for gi, g in enumerate(groups):
        g0 = max(0.1, g[0]["start"] - 0.08)
        nxt = groups[gi + 1][0]["start"] - 0.08 if gi + 1 < len(groups) else dur - 0.05
        g1 = min(max(g[-1]["end"] + 0.25, g0 + 0.5), nxt, dur - 0.05)
        spans = " ".join(f'<span id="cw{gi}_{k}">{_e(w["text"])}</span>' for k, w in enumerate(g))
        cap_html += f'    <div class="grp" id="cg{gi}">{f'<span class="bx">{spans}</span>' if split else spans}</div>\n'
        cap_js += f'      tl.fromTo("#cg{gi}", {{opacity: 0, y: 16}}, {{opacity: 1, y: 0, duration: .12}}, {g0:.2f});\n'
        hi = "#ffd84a" if split else CAPTION_HI  # split: the spoken word in yellow on the dark box
        cap_js += "".join(f'      tl.to("#cw{gi}_{k}", {{color: "{hi}", duration: .06}}, {w["start"]:.2f});\n' for k, w in enumerate(g))
        cap_js += f'      tl.to("#cg{gi}", {{opacity: 0, duration: .1}}, {g1 - 0.1:.2f}); tl.set("#cg{gi}", {{visibility: "hidden"}}, {g1:.2f});\n'
    grp_css = (f".grp {{ position: absolute; left: 0; right: 0; top: {SPLIT_Y - 44}px; text-align: center; font-family: Inter, sans-serif; "
               f"font-weight: 700; font-size: 56px; line-height: 1.1; color: #fff; opacity: 0; padding: 0 70px; }} "
               ".grp .bx { display: inline-block; background: rgba(16,16,20,.86); padding: 10px 26px 14px; border-radius: 14px; }"
               if split else
               f".grp {{ position: absolute; left: 0; right: 0; top: {top}px; text-align: center; font-family: Inter, sans-serif; font-weight: 700; "
               f"font-size: 64px; line-height: 1.1; color: {INK}; opacity: 0; padding: 0 70px; }}")
    (proj / "compositions" / "captions.html").write_text(f"""<template>
  <style>#root {{ position: absolute; inset: 0; }}
    {grp_css}</style>
  <div id="root" data-composition-id="captions" data-width="{W}" data-height="{H}">
{cap_html}  </div>
  <script>
    (function () {{
      const tl = gsap.timeline({{ paused: true }});
{cap_js}      window.__timelines["captions"] = tl;
    }})();
  </script>
</template>
""", encoding="utf-8")


def render(d: Path, proj: Path, plan, words: list[dict], speech: float, log) -> Path:
    from pipeline.doctor import hyperframes_bin

    import os

    env = {**os.environ, "CI": "1"}
    hf = hyperframes_bin()
    if not hf:
        raise RuntimeError("HyperFrames is not installed (node_modules/.bin/hyperframes)")
    chk = subprocess.run([hf, "check", str(proj), "--json"], capture_output=True, text=True, encoding="utf-8", errors="replace", env=env)
    try:
        log.info("hyperframes check: ok=%s", json.loads(chk.stdout).get("ok"))
    except ValueError:
        log.info("hyperframes check: no JSON (%s)", (chk.stdout + chk.stderr).strip()[-200:])
    out = d / "out"
    out.mkdir(exist_ok=True)
    mp4 = out / "s01.mp4"
    log.info("rendering (delivery, %.1fs of video)", speech + HOLD_END)
    r = subprocess.run([hf, "render", "--quality", "delivery", "--output", str(mp4)], cwd=str(proj), capture_output=True, text=True,
                       encoding="utf-8", errors="replace", env=env)  # fmt: skip
    if r.returncode != 0 or not mp4.exists():
        raise RuntimeError(f"render failed: {(r.stdout + r.stderr).strip()[-600:]}")
    title = (meta(d).get("name") or plan.title).strip()[:80]
    script = " ".join(w["text"] for w in words)
    tags = [t if t.startswith("#") else f"#{t}" for t in plan.hashtags][:5]
    (out / "manifest.json").write_text(json.dumps({"video_id": d.name, "title": title, "kind": "self", "shorts": [
        {"short_id": "s01", "file": "s01.mp4", "title": title, "caption": plan.caption, "hashtags": tags, "script_text": script,
         "duration_s": round(_duration(mp4), 2)}]}, indent=1), encoding="utf-8")  # fmt: skip
    return mp4


# ---------------------------------------------------------------- the whole run


def run(cfg, vid: str, log: logging.Logger) -> Path:
    d = run_dir(vid)
    m = meta(d)
    if not m.get("source") or not (d / "src" / m["source"]).exists():
        raise PipelineError(ErrorCode.MISSING_INPUT, "no recording uploaded yet", stage="self")
    turn = _stage(log, "01", "upright", lambda: step_upright(cfg, d, log))
    words, total = _stage(log, "02", "words", lambda: step_words(cfg, d, turn, log))
    words, speech = _stage(log, "03", "trim", lambda: step_trim(d, words, total, log))
    _stage(log, "04", "gaze", lambda: step_gaze(cfg, d, log))
    if m.get("template", "box") != "split":  # split shows the speaker's own frame: no cut-out
        _stage(log, "05", "cutout", lambda: step_cutout(cfg, d, log))
    plan = _stage(log, "06", "plan", lambda: step_plan(cfg, d, words, speech, log))
    pics = _stage(log, "07", "pictures", lambda: step_pictures(cfg, d, plan, log))
    proj = _stage(log, "08", "build", lambda: build(d, plan, pics, words, speech, log))
    return _stage(log, "09", "render", lambda: render(d, proj, plan, words, speech, log))
