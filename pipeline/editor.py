"""Manual edits for a finished short (Shorts Studio "Edit" tab), CapCut-style.

Edits never change the pipeline's own files: they live next to them in studio/<sid>/edits.json (+ uploads/, inserts/)
and are applied every time the short is rebuilt (studio_run.build) and rendered (stages/render.py). "Revert" = delete.

edits.json (every key optional):
  "layout":   the scene list, in order. Voice segments {"from": <original scene n>, "start": s, "end": e} (original voice
              time; split/merge/delete/drag cuts) and inserted scenes {"insert": "<id>"} (they make the video longer).
  "inserts":  {"<id>": {"kind": "narration", "text": "words the voice speaks", "headline": "...", "picture": "..."}
               | {"kind": "silent", "seconds": 3, "headline": "...", "picture": "...", "upload": ..., "clip": ...}}
  "scenes":   {"<position>": {"texts": {...}, "labels": {...}, "picture": "...", "upload": "uploads/<id>.png",
               "clip": "uploads/<id>.mp4", "transition": "fade", "motion": "zoom-in", "filter": {...}}}  # 1-based position
  "filter":   the whole video's look {"brightness": 1, "contrast": 1, "saturation": 1, "warmth": 0, "vignette": 0}
  "overlays": [{"text", "start", "end", "x", "y", "size", "color", "bg": none|dark|light|accent, "font": caption|number|serif,
                "anim": fade|pop|slide|none}]                                                    # times = the edited timeline
  "captions": {"<word index>": "new text"}         (original word indices)
  "caption_style": {"show", "size_pct", "bottom_px", "color", "key_color", "uppercase"}
  "audio":    {"voice_db": 0, "music": "uploads/<id>.m4a" | "library:<file>", "music_db": -20, "fade_in": 1, "fade_out": 2, "duck": true}
  "trim":     {"start": 0, "end": 0}                (seconds cut off the start / end of the finished video)
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import uuid
import wave
from pathlib import Path

from pipeline import ROOT

EDITS = "edits.json"
PHOTO_SIZE = (928, 1664)
SR = 48000
MIN_SCENE_S = 0.6
CAPTION_DEFAULTS = {"show": True, "size_pct": 100, "bottom_px": 200, "color": None, "key_color": None, "uppercase": True}
TRANSITIONS = ["cut", "fade", "dip", "slide-left", "slide-up", "zoom", "whip", "blur"]
TRANSITION_S = {"fade": 0.5, "dip": 0.45, "slide-left": 0.45, "slide-up": 0.45, "zoom": 0.5, "whip": 0.3, "blur": 0.5}
OVERLAP = {"fade", "slide-left", "slide-up", "zoom", "whip", "blur"}  # the previous scene stays under the incoming one
MOTIONS = ["default", "still", "zoom-in", "zoom-out", "pan-left", "pan-right", "pan-up", "pan-down"]
MOTION_TWEEN = {  # the scene picture's camera move (from, to); default = the build's slow pull-back
    "still": ("{scale:1.04,x:0,y:0}", "{scale:1.04,x:0,y:0}"),
    "zoom-in": ("{scale:1.0,x:0,y:0}", "{scale:1.18,x:0,y:0}"),
    "zoom-out": ("{scale:1.18,x:0,y:0}", "{scale:1.0,x:0,y:0}"),
    "pan-left": ("{scale:1.16,x:80,y:0}", "{scale:1.16,x:-80,y:0}"),
    "pan-right": ("{scale:1.16,x:-80,y:0}", "{scale:1.16,x:80,y:0}"),
    "pan-up": ("{scale:1.16,x:0,y:110}", "{scale:1.16,x:0,y:-110}"),
    "pan-down": ("{scale:1.16,x:0,y:-110}", "{scale:1.16,x:0,y:110}"),
}
FILTER_RANGE = {"brightness": (0.4, 1.6, 1.0), "contrast": (0.4, 1.6, 1.0), "saturation": (0.0, 2.0, 1.0), "warmth": (-1.0, 1.0, 0.0),
                "vignette": (0.0, 1.0, 0.0)}  # fmt: skip
OVERLAY_BG = ["none", "dark", "light", "accent"]
OVERLAY_FONT = {"caption": "var(--font-caption, var(--font-display))", "number": "var(--font-number, var(--font-display))",
                "serif": "Georgia, 'Times New Roman', serif"}  # fmt: skip
OVERLAY_ANIM = ["fade", "pop", "slide", "none"]
AUDIO_DEFAULTS = {"voice_db": 0.0, "music": None, "music_db": -20.0, "fade_in": 1.0, "fade_out": 2.0, "duck": True}
MUSIC_EXT = {".mp3", ".wav", ".m4a", ".ogg", ".flac", ".aac"}
_HEX = re.compile(r"^#[0-9a-fA-F]{6}$")
_UPLOAD = re.compile(r"^uploads/[0-9a-f]{12}\.png$")
_CLIP = re.compile(r"^uploads/[0-9a-f]{12}\.mp4$")
_AUDIO = re.compile(r"^uploads/[0-9a-f]{12}\.m4a$")
_INSERT_ID = re.compile(r"^[0-9a-f]{8}$")
UPLOAD_KEY = "upload-"  # consistency_key prefix of a photo layer replaced by the owner's image or video (never generated)
INSERT_KEY = "insert-"  # consistency_key prefix of an inserted scene's generated picture


def load_edits(sdir: Path) -> dict:
    f = sdir / EDITS
    try:
        return json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
    except ValueError:
        return {}


def _num(v, lo: float, hi: float, nd: int = 2) -> float:
    return round(max(lo, min(hi, float(v))), nd)


def _clean_filter(f) -> dict:
    if not isinstance(f, dict):
        return {}
    out = {}
    for k, (lo, hi, default) in FILTER_RANGE.items():
        if f.get(k) is not None:
            v = _num(f[k], lo, hi)
            if abs(v - default) > 1e-6:
                out[k] = v
    return out


def _clean_media(e: dict, s: dict) -> None:
    if str(e.get("picture") or "").strip():
        s["picture"] = str(e["picture"]).strip()[:600]
    if e.get("upload") and _UPLOAD.match(str(e["upload"])):
        s["upload"] = str(e["upload"])
    if e.get("clip") and _CLIP.match(str(e["clip"])):
        s["clip"] = str(e["clip"])


def clean_edits(edits: dict) -> dict:
    """Keep only well-formed edits (the UI sends them; never trust a file blindly)."""
    out: dict = {}
    caps = {str(int(k)): str(v)[:60] for k, v in (edits.get("captions") or {}).items() if str(k).isdigit() and str(v).strip()}
    if caps:
        out["captions"] = caps
    st = edits.get("caption_style") or {}
    style = {}
    for k in ("show", "uppercase"):
        if k in st:
            style[k] = bool(st[k])
    if st.get("size_pct") is not None:
        style["size_pct"] = int(_num(st["size_pct"], 40, 200, 0))
    if st.get("bottom_px") is not None:
        style["bottom_px"] = int(_num(st["bottom_px"], 0, 1500, 0))
    for k in ("color", "key_color"):
        if st.get(k) and _HEX.match(str(st[k])):
            style[k] = str(st[k])
    if style:
        out["caption_style"] = style
    inserts = {}
    for iid, e in (edits.get("inserts") or {}).items():
        if not _INSERT_ID.match(str(iid)) or not isinstance(e, dict) or e.get("kind") not in ("narration", "silent"):
            continue
        s = {"kind": e["kind"]}
        if e["kind"] == "narration":
            text = " ".join(str(e.get("text") or "").split())[:500]
            if not text:
                continue
            s["text"] = text
        else:
            s["seconds"] = _num(e.get("seconds") or 3, 0.5, 30, 1)
        if str(e.get("headline") or "").strip():
            s["headline"] = str(e["headline"]).strip()[:80]
        _clean_media(e, s)
        inserts[str(iid)] = s
    if inserts:
        out["inserts"] = inserts
    lay = []
    for seg in edits.get("layout") or []:
        try:
            if "insert" in seg:
                if str(seg["insert"]) in inserts:
                    lay.append({"insert": str(seg["insert"])})
                continue
            v = {"from": int(seg["from"]), "start": _num(seg["start"], 0, 3600), "end": _num(seg["end"], 0, 3600)}
            if v["end"] - v["start"] >= MIN_SCENE_S - 1e-6:
                lay.append(v)
        except (KeyError, TypeError, ValueError):
            continue
    if any("from" in s for s in lay):
        out["layout"] = lay
    scenes = {}
    for n, e in (edits.get("scenes") or {}).items():
        if not str(n).isdigit() or not isinstance(e, dict):
            continue
        s = {}
        for kind in ("texts", "labels"):
            d = {str(k): str(v)[:80] for k, v in (e.get(kind) or {}).items() if isinstance(v, str)}
            if d:
                s[kind] = d
        _clean_media(e, s)
        if e.get("transition") in TRANSITIONS and e["transition"] != "cut":
            s["transition"] = e["transition"]
        if e.get("motion") in MOTIONS and e["motion"] != "default":
            s["motion"] = e["motion"]
        f = _clean_filter(e.get("filter"))
        if f:
            s["filter"] = f
        if s:
            scenes[str(int(n))] = s
    if scenes:
        out["scenes"] = scenes
    f = _clean_filter(edits.get("filter"))
    if f:
        out["filter"] = f
    ovs = []
    for o in (edits.get("overlays") or [])[:30]:
        try:
            text = str(o.get("text") or "").strip()[:200]
            start, end = _num(o["start"], 0, 3600), _num(o["end"], 0, 3600)
            if not text or end - start < 0.2:
                continue
            ovs.append({"text": text, "start": start, "end": end, "x": int(_num(o.get("x", 540), 0, 1080, 0)), "y": int(_num(o.get("y", 400), 0, 1920, 0)),
                        "size": int(_num(o.get("size", 72), 20, 240, 0)), "color": o["color"] if _HEX.match(str(o.get("color") or "")) else "#ffffff",
                        "bg": o.get("bg") if o.get("bg") in OVERLAY_BG else "none", "font": o.get("font") if o.get("font") in OVERLAY_FONT else "caption",
                        "anim": o.get("anim") if o.get("anim") in OVERLAY_ANIM else "fade"})  # fmt: skip
        except (KeyError, TypeError, ValueError):
            continue
    if ovs:
        out["overlays"] = ovs
    au = edits.get("audio") or {}
    audio = {}
    if au.get("voice_db") not in (None, 0, 0.0):
        audio["voice_db"] = _num(au["voice_db"], -20, 10, 1)
    m = str(au.get("music") or "")
    if _AUDIO.match(m) or (m.startswith("library:") and Path(m[8:]).name == m[8:] and Path(m[8:]).suffix.lower() in MUSIC_EXT):
        audio["music"] = m
        audio["music_db"] = _num(au.get("music_db", -20), -50, 0, 1)
        audio["fade_in"] = _num(au.get("fade_in", 1), 0, 10, 1)
        audio["fade_out"] = _num(au.get("fade_out", 2), 0, 10, 1)
        audio["duck"] = bool(au.get("duck", True))
    if audio:
        out["audio"] = audio
    tr = edits.get("trim") or {}
    trim = {k: _num(tr[k], 0, 600) for k in ("start", "end") if tr.get(k)}
    if trim:
        out["trim"] = trim
    if edits.get("pictures") == "doodle":
        out["pictures"] = "doodle"
    from pipeline import mograph

    mg = mograph.clean(edits.get("mograph"))
    if mg:
        out["mograph"] = mg
    return out


def save_edits(sdir: Path, edits: dict) -> dict:
    e = clean_edits(edits)
    sdir.mkdir(parents=True, exist_ok=True)
    (sdir / EDITS).write_text(json.dumps(e, indent=1), encoding="utf-8")
    return e


def revert(sdir: Path) -> None:
    (sdir / EDITS).unlink(missing_ok=True)
    if (sdir / "uploads").exists():
        for f in (sdir / "uploads").iterdir():
            f.unlink()


# --- structure: layout + inserted scenes (studio_run.build, before anything is drawn) -----------------------------


def apply_layout(graph, wt, edits: dict):
    """Voice-only layout (no inserts): each segment copies its source scene, with its own times and spoken words."""
    lay = [s for s in (edits.get("layout") or []) if "from" in s]
    if not lay:
        return graph
    src = {s.scene: s for s in graph.scenes}
    dur = graph.scenes[-1].end
    scenes = []
    for i, seg in enumerate(lay, start=1):
        base = src.get(seg["from"]) or graph.scenes[min(len(graph.scenes), max(1, seg["from"])) - 1]
        start, end = max(0.0, seg["start"]), min(dur, seg["end"])
        if i == 1:
            start = 0.0
        if i == len(lay):
            end = dur
        said = " ".join(w.word for w in wt.words if start <= w.start < end) or base.voice
        scenes.append(base.model_copy(update={"scene": i, "start": round(start, 3), "end": round(end, 3), "voice": said}))
    fixed = [s.model_copy(update={"end": scenes[k + 1].start}) if k + 1 < len(scenes) else s for k, s in enumerate(scenes)]
    return graph.model_copy(update={"scenes": fixed})


def narration_key(text: str, cfg) -> str:
    from pipeline import tts

    sig = json.dumps([text, *tts.voice_signature(cfg), cfg.voice.loudness_lufs])
    return hashlib.sha1(sig.encode("utf-8")).hexdigest()[:12]


def _wav_seconds(p: Path) -> float:
    with wave.open(str(p), "rb") as w:
        return w.getnframes() / w.getframerate()


def _silence_wav(path: Path, seconds: float) -> None:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(b"\x00\x00\x00\x00" * int(round(seconds * SR)))


def narration_audio(cfg, run_dir: Path, sid: str, texts: list[str], log) -> dict[str, Path]:
    """Speak each new line with the short's own voice (pipeline/tts.py on cfg.gpus.voice), mastered like stage 06. Cached
    in studio/<sid>/inserts/<key>.wav by text + voice settings."""
    from pipeline import tts
    from pipeline.gpu import run_worker
    from pipeline.tools import find_exe

    vc = cfg.voice
    d = run_dir / "studio" / sid / "inserts"
    d.mkdir(parents=True, exist_ok=True)
    out = {t: d / f"{narration_key(t, cfg)}.wav" for t in texts}
    todo = [t for t, p in out.items() if not p.exists()]
    if todo:
        items = [{"id": f"ins{k:02d}", "text": t, "out": str(d / f"{narration_key(t, cfg)}.tts.wav")} for k, t in enumerate(todo)]
        log.info("%s: speaking %d new narration line(s)", sid, len(items))
        tts.synth(cfg, items, d / "tts_job.json", runner=run_worker, stage="edit", log=log, timeout_s=vc.timeout_s)
        trim = "silenceremove=start_periods=1:start_threshold=-45dB:start_silence=0.03"
        chain = (f"{trim},areverse,{trim},areverse,acompressor=threshold=0.1:ratio=3:attack=10:release=200:makeup=2,highshelf=f=8000:g=-2,"
                 f"loudnorm=I={vc.loudness_lufs}:TP=-1.5:LRA=11,aresample={SR},adelay=250:all=1,apad=pad_dur=0.45")  # fmt: skip
        for t in todo:
            raw = d / f"{narration_key(t, cfg)}.tts.wav"
            subprocess.run([find_exe("ffmpeg"), "-hide_banner", "-loglevel", "error", "-y", "-i", str(raw), "-af", chain, "-ar", str(SR),
                            "-ac", "2", "-c:a", "pcm_s16le", str(out[t])], check=True, capture_output=True)  # fmt: skip
            raw.unlink(missing_ok=True)
    return out


def _insert_scene(graph, iid: str, ins: dict, n: int, start: float, end: float):
    """A new scene from the plainest existing one (full-screen picture + headline): its picture and headline replaced."""
    plain = next((s for s in graph.scenes if any(ly.type == "photo" for ly in s.layers)
                  and all(ly.type in ("photo", "text", "texture") for ly in s.layers)), None)  # fmt: skip
    base = plain or next((s for s in graph.scenes if any(ly.type == "photo" for ly in s.layers)), graph.scenes[0])
    layers = []
    for ly in base.layers:
        if ly.type == "photo":
            media = ins.get("clip") or ins.get("upload")
            key = UPLOAD_KEY + Path(media).stem if media else INSERT_KEY + iid
            desc = ins.get("picture") or ins.get("headline") or ins.get("text") or ly.asset_query
            layers.append(ly.model_copy(update={"consistency_key": key, "asset_query": desc[:400], "variant": None}))
        elif ly.type == "text" and ins.get("headline"):
            layers.append(ly.model_copy(update={"text": ins["headline"]}))
        elif ly.type == "texture":
            layers.append(ly)
    if not any(ly.type == "photo" for ly in layers):  # a short drawn without scene pictures: the added scene still gets one
        from pipeline.schemas.studio import Layer

        media = ins.get("clip") or ins.get("upload")
        layers.insert(0, Layer(id="bg", type="photo", motion="none", consistency_key=UPLOAD_KEY + Path(media).stem if media else INSERT_KEY + iid,
                               asset_query=(ins.get("picture") or ins.get("headline") or ins.get("text") or "an empty, quiet landscape")[:400]))  # fmt: skip
    if ins.get("headline") and not any(ly.type == "text" for ly in layers):
        tx = next((ly for s in graph.scenes for ly in s.layers if ly.type == "text" and ly.text), None)
        if tx:
            layers.append(tx.model_copy(update={"text": ins["headline"]}))
    return base.model_copy(update={"scene": n, "start": round(start, 3), "end": round(end, 3), "voice": ins.get("text", ""), "layers": layers})


def apply_structure(cfg, run_dir: Path, sid: str, graph, wt, audio: Path, edits: dict, log):
    """Layout + inserted scenes -> (graph, word timings, voice audio). With inserts, the voiceover is rebuilt: the
    original voice in its segments' order with each new scene's narration (or silence) spliced in between."""
    lay = edits.get("layout") or []
    inserts = edits.get("inserts") or {}
    if not any("insert" in s for s in lay):
        return apply_layout(graph, wt, edits), wt, audio
    sdir = run_dir / "studio" / sid
    narr = narration_audio(cfg, run_dir, sid, [inserts[s["insert"]]["text"] for s in lay if "insert" in s and inserts[s["insert"]]["kind"] == "narration"], log)
    D = graph.scenes[-1].end
    src = {s.scene: s for s in graph.scenes}
    voice_segs = [s for s in lay if "from" in s]
    for k, s in enumerate(voice_segs):  # the original voice, in order, without gaps
        s["start"] = 0.0 if k == 0 else voice_segs[k - 1]["end"]
        if k == len(voice_segs) - 1:
            s["end"] = D
    with wave.open(str(audio), "rb") as w:
        ch, sw, fr = w.getnchannels(), w.getsampwidth(), w.getframerate()
        pcm = w.readframes(w.getnframes())
    bpf = ch * sw  # bytes per frame
    out = bytearray()
    words, scenes, t = [], [], 0.0
    max_sent = max((w.sentence for w in wt.words), default=0)
    for n, seg in enumerate(lay, start=1):
        if "from" in seg:
            a, b = seg["start"], seg["end"]
            out += pcm[int(a * fr) * bpf : int(b * fr) * bpf]
            shift = t - a
            said = []
            for w in wt.words:
                if a <= w.start < b:
                    words.append(w.model_copy(update={"start": round(w.start + shift, 3), "end": round(min(w.end, b) + shift, 3)}))
                    said.append(w.word)
            base = src.get(seg["from"]) or graph.scenes[0]
            scenes.append(base.model_copy(update={"scene": n, "start": round(t, 3), "end": round(t + b - a, 3), "voice": " ".join(said) or base.voice}))
            t += b - a
            continue
        iid, ins = seg["insert"], inserts[seg["insert"]]
        piece = sdir / "inserts" / f"silent_{int(ins.get('seconds', 3) * 1000)}.wav"
        if ins["kind"] == "narration":
            piece = narr[ins["text"]]
        elif not piece.exists():
            piece.parent.mkdir(parents=True, exist_ok=True)
            _silence_wav(piece, ins.get("seconds", 3))
        with wave.open(str(piece), "rb") as w:
            if (w.getnchannels(), w.getsampwidth(), w.getframerate()) != (ch, sw, fr):
                raise ValueError(f"inserted audio {piece.name} does not match the voiceover format")
            data = w.readframes(w.getnframes())
        dur = len(data) / bpf / fr
        out += data
        if ins["kind"] == "narration":  # the new words, spread over the spoken part by length (captionsync snaps them)
            toks = ins["text"].split()
            lead, tail = 0.25, 0.45
            span = max(0.3, dur - lead - tail)
            weights = [len(x) + 1 for x in toks]
            c = t + lead
            max_sent += 1
            proto = wt.words[0]
            for x, wgt in zip(toks, weights):
                d = span * wgt / sum(weights)
                words.append(proto.model_copy(update={"word": x, "start": round(c, 3), "end": round(c + d * 0.92, 3), "sentence": max_sent, "matched": True}))
                c += d
        scenes.append(_insert_scene(graph, iid, ins, n, t, t + dur))
        t += dur
    fixed = [s.model_copy(update={"end": scenes[k + 1].start}) if k + 1 < len(scenes) else s for k, s in enumerate(scenes)]
    new_audio = sdir / "edit_voice.wav"
    with wave.open(str(new_audio), "wb") as w:
        w.setnchannels(ch)
        w.setsampwidth(sw)
        w.setframerate(fr)
        w.writeframes(bytes(out))
    log.info("%s: %d inserted scene(s); the voiceover is now %.1f s (was %.1f s)", sid, sum("insert" in s for s in lay), t, D)
    return graph.model_copy(update={"scenes": fixed}), wt.model_copy(update={"words": words, "duration_s": round(t, 3)}), new_audio


def apply_graph(graph, edits: dict, wt=None):
    """Per-position content: headlines, labels, new picture descriptions, the owner's images/videos (a copy).
    (`wt` given = also apply a voice-only layout; studio_run.build uses apply_structure for that.)"""
    if wt is not None:
        graph = apply_layout(graph, wt, edits)
    sc_edits = edits.get("scenes") or {}
    if not sc_edits:
        return graph
    scenes = []
    for s in graph.scenes:
        e = sc_edits.get(str(s.scene))
        if not e:
            scenes.append(s)
            continue
        layers = []
        for ly in s.layers:
            upd = {}
            if ly.id in (e.get("texts") or {}) and ly.text is not None:
                upd["text"] = e["texts"][ly.id]
            if ly.id in (e.get("labels") or {}) and ly.label is not None:
                upd["label"] = e["labels"][ly.id]
            media = e.get("clip") or e.get("upload")
            if ly.type == "photo" and media:  # the owner's own image / video: its own key, never generated
                upd["consistency_key"] = UPLOAD_KEY + Path(media).stem
            elif ly.type == "photo" and e.get("picture"):
                upd["asset_query"] = e["picture"]  # a new description = a new picture (the library keys pictures by description)
                upd["consistency_key"] = (ly.consistency_key or "pic") + f"-s{s.scene}"  # this scene only (a split half keeps its twin)
            layers.append(ly.model_copy(update=upd) if upd else ly)
        scenes.append(s.model_copy(update={"layers": layers}))
    return graph.model_copy(update={"scenes": scenes})


def apply_words(wt, edits: dict):
    caps = edits.get("captions") or {}
    if not caps:
        return wt
    words = [w.model_copy(update={"word": caps[str(i)]}) if str(i) in caps else w for i, w in enumerate(wt.words)]
    return wt.model_copy(update={"words": words})


def is_upload(needed_item: dict) -> bool:
    return str(needed_item.get("key", "")).startswith(UPLOAD_KEY)


def apply_uploads(sdir: Path, graph, files: dict, proj: Path) -> tuple[dict, dict]:
    """Copy the owner's images (and the poster frame of their videos) into the project as scene pictures; videos go in
    as moving clips. Returns (files, clips) for build_project."""
    from pipeline import library
    from pipeline.studio_render import asset_name

    files, clips = dict(files), {}
    for s in graph.scenes:
        for ly in s.layers:
            if ly.type != "photo" or not (ly.consistency_key or "").startswith(UPLOAD_KEY):
                continue
            stem = ly.consistency_key[len(UPLOAD_KEY) :]
            png = sdir / "uploads" / f"{stem}.png"
            if not png.exists():
                continue
            k = (ly.consistency_key, library.vkey(ly.variant, ly.asset_query))
            name = asset_name(k[0], k[1])
            el = proj / "assets" / "el"
            el.mkdir(parents=True, exist_ok=True)
            (el / name).write_bytes(png.read_bytes())
            files[k] = name
            mp4 = sdir / "uploads" / f"{stem}.mp4"
            if mp4.exists():
                (el / f"{ly.consistency_key}.mp4").write_bytes(mp4.read_bytes())
                clips[k] = {"file": f"{ly.consistency_key}.mp4", "seconds": _probe_seconds(mp4)}
    return files, clips


def _probe_seconds(p: Path) -> float:
    from pipeline.tools import find_exe

    try:
        return float(subprocess.run([find_exe("ffprobe"), "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(p)],
                                    capture_output=True, text=True).stdout.strip())  # fmt: skip
    except ValueError:
        return 0.0


# --- applied to the built project (studio_run.build, after build_project) ----------------------------------------


def caption_css(edits: dict) -> str:
    st = edits.get("caption_style") or {}
    if not st:
        return ""
    css = []
    if st.get("show") is False:
        css.append(".cap { display: none !important; }")
    if st.get("bottom_px") is not None:
        css.append(f".cap {{ bottom: {int(st['bottom_px'])}px !important; }}")
    if st.get("size_pct") not in (None, 100):
        css.append(f".cap-inner {{ zoom: {int(st['size_pct']) / 100:.2f}; }}")
    if st.get("uppercase") is False:
        css.append(".cap-inner { text-transform: none !important; }")
    if st.get("color"):
        css.append(f".cwi {{ color: {st['color']} !important; }}")
    if st.get("key_color"):
        css.append(f".cwa, .cw.key .cwi {{ color: {st['key_color']} !important; }}")
    return "\n    /* owner edits (Shorts Studio) */\n    " + "\n    ".join(css) + "\n"


def apply_caption_style(proj: Path, edits: dict) -> None:
    css = caption_css(edits)
    f = proj / "compositions" / "captions.html"
    if css and f.exists():
        html = f.read_text(encoding="utf-8")
        i = html.find("</style>")
        if i != -1:
            f.write_text(html[:i] + css + html[i:], encoding="utf-8")


def transition_js(kind: str, sid: str) -> str:
    """GSAP for how a scene comes in (local time 0 of its own timeline)."""
    sc, t = f"#{sid}-scene", TRANSITION_S.get(kind, 0.5)
    return {
        "fade": f'tl.fromTo("{sc}",{{opacity:0}},{{opacity:1,duration:{t},ease:"power1.inOut"}},0);',
        "dip": f'tl.fromTo("{sc}",{{opacity:0}},{{opacity:1,duration:{t},ease:"power2.out"}},0);',
        "slide-left": f'tl.fromTo("{sc}",{{x:1080}},{{x:0,duration:{t},ease:"power3.out"}},0);',
        "slide-up": f'tl.fromTo("{sc}",{{y:1920}},{{y:0,duration:{t},ease:"power3.out"}},0);',
        "zoom": f'tl.fromTo("{sc}",{{scale:1.3,opacity:0}},{{scale:1,opacity:1,duration:{t},ease:"power2.out"}},0);',
        "whip": f'tl.fromTo("{sc}",{{x:700,opacity:0.3,filter:"blur(30px)"}},{{x:0,opacity:1,filter:"blur(0px)",duration:{t},ease:"power2.out"}},0);',
        "blur": f'tl.fromTo("{sc}",{{opacity:0,filter:"blur(24px)"}},{{opacity:1,filter:"blur(0px)",duration:{t},ease:"power2.out"}},0);',
    }.get(kind, "")


def apply_transitions(proj: Path, graph, edits: dict) -> None:
    """Per-cut transitions on a cut-only build: the incoming scene animates in; for the overlapping kinds the
    previous scene's host stays visible underneath for the transition's length (a real crossfade / slide over)."""
    sc_edits = edits.get("scenes") or {}
    kinds = {s.scene: (sc_edits.get(str(s.scene)) or {}).get("transition") for s in graph.scenes}
    if not any(kinds.values()):
        return
    idx_html = (proj / "index.html").read_text(encoding="utf-8")
    for k, s in enumerate(graph.scenes):
        kind = kinds.get(s.scene)
        if not kind or k == 0:
            continue
        sid = f"sc{s.scene:02d}"
        f = proj / "compositions" / f"{sid}.html"
        if f.exists():
            h = f.read_text(encoding="utf-8")
            anchor = "const tl = gsap.timeline({ paused: true });"
            if anchor in h:
                f.write_text(h.replace(anchor, anchor + "\n      " + transition_js(kind, sid), 1), encoding="utf-8")
        if kind in OVERLAP:  # keep the previous scene on screen under the incoming one
            prev = f"sc{graph.scenes[k - 1].scene:02d}"
            m = re.search(rf'(<div id="{prev}" [^>]*data-duration=")([\d.]+)(")', idx_html)
            if m:
                idx_html = idx_html[: m.start(2)] + f"{float(m.group(2)) + TRANSITION_S[kind]:.3f}" + idx_html[m.end(2) :]
    (proj / "index.html").write_text(idx_html, encoding="utf-8")


_PHOTO_MOVE = re.compile(r"tl\.fromTo\('#(sc\d\d-[\w-]+-dp)',\{[^{}]*\},\{[^{}]*?duration:([\d.]+)[^{}]*\},0\);")


def apply_motion(proj: Path, graph, edits: dict) -> None:
    """The camera move on each scene's picture: zoom in/out, pan, or still (default = the build's slow pull-back)."""
    for s in graph.scenes:
        mot = ((edits.get("scenes") or {}).get(str(s.scene)) or {}).get("motion")
        if mot not in MOTION_TWEEN:
            continue
        f = proj / "compositions" / f"sc{s.scene:02d}.html"
        if not f.exists():
            continue
        frm, to = MOTION_TWEEN[mot]
        h = f.read_text(encoding="utf-8")

        def move(m, frm=frm, to=to):
            return f"tl.fromTo('#{m.group(1)}',{frm},{{...{to},duration:{m.group(2)},ease:'sine.inOut'}},0);"

        f.write_text(_PHOTO_MOVE.sub(move, h), encoding="utf-8")


def filter_css(f: dict) -> tuple[str, float]:
    """A look -> (CSS filter value, vignette strength)."""
    parts = []
    if f.get("brightness") is not None:
        parts.append(f"brightness({f['brightness']})")
    if f.get("contrast") is not None:
        parts.append(f"contrast({f['contrast']})")
    if f.get("saturation") is not None:
        parts.append(f"saturate({f['saturation']})")
    w = f.get("warmth") or 0
    if w > 0:
        parts.append(f"sepia({0.35 * w:.2f}) saturate({1 + 0.25 * w:.2f})")
    elif w < 0:
        parts.append(f"hue-rotate({-14 * w:.0f}deg) saturate({1 + 0.1 * w:.2f}) brightness({1 + 0.03 * w:.2f})")
    return " ".join(parts), float(f.get("vignette") or 0)


def apply_filters(proj: Path, graph, edits: dict) -> None:
    """Colour looks on the scene pictures (not on the captions): a scene's own filter, else the whole video's."""
    glob = edits.get("filter") or {}
    per = {s.scene: ((edits.get("scenes") or {}).get(str(s.scene)) or {}).get("filter") for s in graph.scenes}
    if not glob and not any(per.values()):
        return
    idx = (proj / "index.html").read_text(encoding="utf-8")
    css = []
    for s in graph.scenes:
        f = {**glob, **(per.get(s.scene) or {})}  # a scene's own settings override the whole-video look, key by key
        if not f:
            continue
        sid = f"sc{s.scene:02d}"
        value, vig = filter_css(f)
        if value:
            idx = re.sub(rf'(<div id="{sid}" [^>]*style=")([^"]*)(")', lambda m, v=value: f"{m.group(1)}{m.group(2)}; filter: {v}{m.group(3)}", idx, count=1)
        if vig > 0:
            css.append(f"#{sid}::after {{ content: \"\"; position: absolute; inset: 0; pointer-events: none; z-index: 60; "
                       f"background: radial-gradient(ellipse at 50% 45%, rgba(0,0,0,0) {int(62 - 25 * vig)}%, rgba(0,0,0,{0.85 * vig:.2f}) 100%); }}")  # fmt: skip
    if css:
        idx = idx.replace("</head>", "<style>/* owner looks (Shorts Studio) */\n" + "\n".join(css) + "\n</style>\n</head>", 1)
    (proj / "index.html").write_text(idx, encoding="utf-8")


def apply_overlays(proj: Path, edits: dict) -> None:
    """The owner's own text boxes, timed on the edited timeline, drawn above the scenes (in the captions layer)."""
    import html as H

    ovs = edits.get("overlays") or []
    f = proj / "compositions" / "captions.html"
    if not ovs or not f.exists():
        return
    bgs = {"none": "background: none; text-shadow: 0 0 0.12em rgba(0,0,0,.95), 0 0.05em 0.3em rgba(0,0,0,.8);",
           "dark": "background: rgba(10,10,12,.78);", "light": "background: rgba(250,248,240,.92);",
           "accent": "background: var(--accent);"}  # fmt: skip
    els, js = [], []
    for i, o in enumerate(ovs):
        oid = f"ov{i}"
        style = (f"left:{o['x']}px; top:{o['y']}px; font-size:{o['size']}px; color:{o['color']}; font-family:{OVERLAY_FONT[o['font']]}; "
                 + bgs[o["bg"]])  # fmt: skip
        text = H.escape(o["text"]).replace("\n", "<br>")
        # the framework shows/hides the clip host; GSAP only ever animates the text box inside it
        els.append(f'    <div id="{oid}-clip" class="clip ov-host" data-start="{o["start"]:.3f}" data-duration="{o["end"] - o["start"]:.3f}" '
                   f'data-track-index="{20 + i}"><div id="{oid}" class="ov" style="{style}">{text}</div></div>')  # fmt: skip
        s, e = o["start"], o["end"]
        inn = {"fade": ("{opacity:0}", "{opacity:1,duration:0.3,ease:'power1.out'}"),
               "pop": ("{opacity:0,scale:0.6}", "{opacity:1,scale:1,duration:0.35,ease:'back.out(2)'}"),
               "slide": ("{opacity:0,x:-120}", "{opacity:1,x:0,duration:0.4,ease:'power3.out'}"),
               "none": ("{opacity:1}", "{opacity:1,duration:0.01}")}[o["anim"]]  # fmt: skip
        js.append(f"tl.fromTo('#{oid}',{inn[0]},{inn[1]},{s:.3f});")
        if o["anim"] != "none":
            js.append(f"tl.to('#{oid}',{{opacity:0,duration:0.25,ease:'power1.in'}},{max(s + 0.35, e - 0.25):.3f});")
        js.append(f"tl.set('#{oid}',{{opacity:0}},{e:.3f});")
    h = f.read_text(encoding="utf-8")
    css = ("\n    .ov-host { position: absolute; inset: 0; pointer-events: none; z-index: 30; }"
           "\n    .ov { position: absolute; transform: translate(-50%, -50%); max-width: 980px; text-align: center; font-weight: 800; "
           "line-height: 1.15; padding: 0.22em 0.5em; border-radius: 0.28em; white-space: normal; z-index: 30; }\n")
    h = h.replace("</style>", css + "  </style>", 1)
    h = h.replace("  </div>\n  <script>", "\n".join(els) + "\n  </div>\n  <script>", 1)
    h = h.replace('window.__timelines["captions"] = tl;', "\n      ".join(js) + '\n      window.__timelines["captions"] = tl;', 1)
    f.write_text(h, encoding="utf-8")


def apply_mograph(proj: Path, edits: dict, duration: float) -> None:
    """The motion-graphics layer (pipeline/mograph.py): its own sub-composition, mounted above the scenes and under
    the captions, for the whole length of the short."""
    from pipeline import mograph

    items = edits.get("mograph") or []
    idx_f = proj / "index.html"
    if not items or not idx_f.exists():
        return
    accent = None
    try:
        accent = json.loads((proj / "theme.json").read_text(encoding="utf-8")).get("palette", {}).get("accent")
    except (OSError, ValueError):
        pass
    (proj / "compositions" / "mograph.html").write_text(mograph.composition(items, duration, accent), encoding="utf-8")
    idx = idx_f.read_text(encoding="utf-8")
    host = (f'      <div id="mograph" data-composition-id="mograph" data-composition-src="compositions/mograph.html" data-start="0" '
            f'data-duration="{duration:.3f}" data-track-index="4" data-track-kind="graphics" data-width="1080" data-height="1920" style="z-index: 500"></div>' + chr(10))
    anchor = '      <div id="captions" '
    idx = idx.replace(anchor, host + anchor, 1) if anchor in idx else idx.replace("</body>", host + "</body>", 1)
    idx_f.write_text(idx, encoding="utf-8")


DOODLE_JS = """
      (function () {  /* doodles draw themselves (owner edits: pictures = doodle): every stroke of every drawing is
                         drawn on in the order it was drawn, then its wash fills in. Lengths are measured once, here. */
        const scene = document.querySelector("#%(sid)s-scene");
        if (!scene) return;
        const sel = "path, line, polyline, polygon, circle, ellipse, rect";
        scene.querySelectorAll(".art-box").forEach(function (box, b) {
          const shapes = Array.prototype.slice.call(box.querySelectorAll(sel));
          const bg = !!box.closest(".ly-photo");
          const t0 = bg ? 0.05 : 0.35 + 0.15 * b, span = bg ? %(bg_span).2f : %(obj_span).2f;
          const step = shapes.length ? span / shapes.length : 0;
          shapes.forEach(function (el, k) {
            const cs = getComputedStyle(el);
            const stroked = cs.stroke && cs.stroke !== "none" && parseFloat(cs.strokeWidth) > 0;
            const filled = cs.fill && cs.fill !== "none" && cs.fillOpacity !== "0";
            const t = t0 + k * step;
            if (stroked && el.getTotalLength) {
              const L = Math.max(1, el.getTotalLength());
              tl.fromTo(el, { strokeDasharray: L + " " + L, strokeDashoffset: L }, { strokeDashoffset: 0, duration: Math.min(0.6, 0.15 + L / 2400), ease: "power1.inOut" }, t);
            }
            if (filled) tl.fromTo(el, { fillOpacity: 0 }, { fillOpacity: 1, duration: 0.35, ease: "power1.out" }, t + (stroked ? 0.25 : 0));
            if (el.tagName.toLowerCase() === "text") tl.fromTo(el, { opacity: 0 }, { opacity: 1, duration: 0.25 }, t);
          });
          box.querySelectorAll("text").forEach(function (tx) { tl.fromTo(tx, { opacity: 0 }, { opacity: 1, duration: 0.25 }, t0 + span * 0.8); });
        });
      })();
"""


def apply_doodle_motion(proj: Path, graph) -> None:
    """Doodle shorts: every drawing in every scene draws itself on (strokes in order, then washes). The dark scrim that
    keeps captions readable over a photograph is switched off: on paper it only greys the lower half."""
    idx_f = proj / "index.html"
    if idx_f.exists():
        idx = idx_f.read_text(encoding="utf-8")
        if "/* doodle */" not in idx:
            idx_f.write_text(idx.replace("</head>", "<style>/* doodle */ .photo-scrim { display: none !important; }</style>\n</head>", 1), encoding="utf-8")
    for s in graph.scenes:
        sid = f"sc{s.scene:02d}"
        f = proj / "compositions" / f"{sid}.html"
        if not f.exists():
            continue
        dur = s.end - s.start
        js = DOODLE_JS % {"sid": sid, "bg_span": min(1.6, max(0.6, dur * 0.45)), "obj_span": min(1.1, max(0.5, dur * 0.3))}
        h = f.read_text(encoding="utf-8")
        anchor = f'window.__timelines["{sid}"] = tl;'
        if anchor in h:
            f.write_text(h.replace(anchor, js.strip() + "\n      " + anchor, 1), encoding="utf-8")


# --- applied after the render (stages/render.py) -------------------------------------------------------------------


def music_path(sdir: Path, m: str | None) -> Path | None:
    if not m:
        return None
    if m.startswith("library:"):
        p = ROOT / "assets" / "music" / Path(m[8:]).name
    else:
        p = sdir / m
    return p if p.exists() else None


def post_render(run_dir: Path, sid: str, mp4: Path, ffmpeg: str, ffprobe: str) -> None:
    """Trim, voice volume and background music on the finished video, in one ffmpeg pass (video is only re-encoded when
    trimmed). Writes out/<sid>.trim.json so thumbnails and the editor's playhead line up."""
    sdir = run_dir / "studio" / sid
    edits = load_edits(sdir)
    tr, au = edits.get("trim") or {}, edits.get("audio") or {}
    side = run_dir / "out" / f"{sid}.trim.json"
    music = music_path(sdir, au.get("music"))
    vdb = float(au.get("voice_db") or 0)
    start, end = float(tr.get("start", 0)), float(tr.get("end", 0))
    if not (start or end or music or vdb):
        side.unlink(missing_ok=True)
        return
    dur = float(subprocess.run([ffprobe, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(mp4)],
                               capture_output=True, text=True).stdout.strip() or 0)  # fmt: skip
    keep = dur - start - end
    if keep < 1.0:
        start = end = 0.0
        keep = dur
    cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y"]
    if start:
        cmd += ["-ss", f"{start:.3f}"]
    cmd += ["-i", str(mp4)]
    if music:
        cmd += ["-stream_loop", "-1", "-i", str(music)]
        fi, fo = float(au.get("fade_in", 1)), float(au.get("fade_out", 2))
        mchain = f"[1:a]aresample={SR},aformat=channel_layouts=stereo,volume={float(au.get('music_db', -20))}dB"
        if fi > 0:
            mchain += f",afade=t=in:st=0:d={fi}"
        if fo > 0:
            mchain += f",afade=t=out:st={max(0.0, keep - fo):.3f}:d={fo}"
        if au.get("duck", True):
            graph = (f"[0:a]volume={vdb}dB,asplit=2[v][sc];{mchain}[m];[m][sc]sidechaincompress=threshold=0.03:ratio=8:attack=20:release=400[md];"
                     "[v][md]amix=inputs=2:duration=first:normalize=0[a]")  # fmt: skip
        else:
            graph = f"[0:a]volume={vdb}dB[v];{mchain}[m];[v][m]amix=inputs=2:duration=first:normalize=0[a]"
    else:
        graph = f"[0:a]volume={vdb}dB[a]"
    cmd += ["-filter_complex", graph, "-map", "0:v", "-map", "[a]", "-t", f"{keep:.3f}"]
    cmd += ["-c:v", "libx264", "-crf", "15", "-preset", "medium", "-pix_fmt", "yuv420p"] if start or end else ["-c:v", "copy"]
    tmp = mp4.with_name(mp4.stem + ".post.mp4")
    cmd += ["-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(tmp)]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode == 0 and tmp.exists() and tmp.stat().st_size > 0:
        tmp.replace(mp4)
        if start or end:
            side.write_text(json.dumps({"start": start, "end": end, "source_s": dur}), encoding="utf-8")
        else:
            side.unlink(missing_ok=True)
    else:
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"post-render (trim/music) failed: {r.stderr.strip()[-400:]}")


# --- uploads -------------------------------------------------------------------------------------------------------


def save_upload(sdir: Path, data: bytes, kind: str = "image") -> str:
    """The owner's file -> uploads/<id>.png (picture, 928x1664 crop), .mp4 (video clip, 1080x1920, max 30 s, silent,
    plus a .png poster) or .m4a (music). Returns the path used in edits.json."""
    from pipeline.tools import find_exe

    ff = find_exe("ffmpeg")
    up = sdir / "uploads"
    up.mkdir(parents=True, exist_ok=True)
    uid = uuid.uuid4().hex[:12]
    raw = up / f"{uid}.upload"
    raw.write_bytes(data)
    w, h = PHOTO_SIZE
    q = ["-hide_banner", "-loglevel", "error", "-y", "-i", str(raw)]
    try:
        if kind == "image":
            out = up / f"{uid}.png"
            r = subprocess.run([ff, *q, "-frames:v", "1", "-vf", f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h}", str(out)],
                               capture_output=True, text=True)  # fmt: skip
        elif kind == "video":
            out = up / f"{uid}.mp4"
            r = subprocess.run([ff, *q, "-t", "30", "-an", "-vf", "scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,fps=30",
                                "-c:v", "libx264", "-crf", "18", "-preset", "medium", "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(out)],
                               capture_output=True, text=True)  # fmt: skip
            if r.returncode == 0:
                r = subprocess.run([ff, "-hide_banner", "-loglevel", "error", "-y", "-i", str(out), "-frames:v", "1", "-vf",
                                    f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h}", str(up / f"{uid}.png")],
                                   capture_output=True, text=True)  # fmt: skip
        elif kind == "audio":
            out = up / f"{uid}.m4a"
            r = subprocess.run([ff, *q, "-vn", "-ac", "2", "-ar", str(SR), "-c:a", "aac", "-b:a", "192k", str(out)], capture_output=True, text=True)
        else:
            raise ValueError("unknown upload kind")
    finally:
        raw.unlink(missing_ok=True)
    if r.returncode != 0 or not out.exists() or out.stat().st_size == 0:
        out.unlink(missing_ok=True)
        raise ValueError(f"that file is not a {kind} ffmpeg can read")
    return f"uploads/{out.name}"


def music_tracks(sdir: Path) -> list[dict]:
    lib = ROOT / "assets" / "music"
    out = [{"value": f"library:{p.name}", "name": p.name} for p in sorted(lib.glob("*")) if p.suffix.lower() in MUSIC_EXT] if lib.exists() else []
    up = sdir / "uploads"
    if up.exists():
        out += [{"value": f"uploads/{p.name}", "name": f"uploaded {p.stem[:6]} ({_probe_seconds(p):.0f} s)"} for p in sorted(up.glob("*.m4a"))]
    return out


# --- what the Edit tab shows -------------------------------------------------------------------------------------


def editable_shorts() -> list[dict]:
    """Every finished studio short: runs/ (the main pipeline) and runs_app/ (made in the app)."""
    out = []
    for root in ("runs", "runs_app"):
        base = ROOT / root
        if not base.exists():
            continue
        for g in sorted(base.glob("*/studio/s*/scene_graph.json")):
            sdir, vid = g.parent, g.parents[2].name
            sid = sdir.name
            mp4 = base / vid / "out" / f"{sid}.mp4"
            if not mp4.exists():
                continue
            title = ""
            try:
                title = json.loads((base / vid / "meta.json").read_text(encoding="utf-8")).get("title", "")
            except (OSError, ValueError):
                pass
            out.append({"key": f"{root}/{vid}/{sid}", "root": root, "video_id": vid, "short_id": sid, "title": title,
                        "edited": (sdir / EDITS).exists(), "modified": mp4.stat().st_mtime})  # fmt: skip
    return sorted(out, key=lambda e: e["modified"], reverse=True)


def resolve(key: str) -> tuple[str, str, str]:
    """'runs/<vid>/<sid>' -> (root, vid, sid), validated so a request can never point outside the run folders."""
    m = re.match(r"^(runs|runs_app)/([A-Za-z0-9_-]{11})/(s\d{2})$", key or "")
    if not m:
        raise ValueError("unknown short")
    return m.group(1), m.group(2), m.group(3)


def describe(key: str) -> dict:
    from pipeline.config import load_config
    from pipeline.schemas import WordTimings
    from pipeline.schemas.studio import SceneGraph

    root, vid, sid = resolve(key)
    run = ROOT / root / vid
    sdir = run / "studio" / sid
    graph = SceneGraph.model_validate_json((sdir / "scene_graph.json").read_text(encoding="utf-8"))
    wt = WordTimings.model_validate_json((run / "audio" / f"{sid}.words.json").read_text(encoding="utf-8"))
    edits = load_edits(sdir)
    orig = [{"n": s.scene, "start": s.start, "end": s.end, "voice": s.voice,
             "texts": [{"id": ly.id, "text": ly.text} for ly in s.layers if ly.type == "text" and ly.text],
             "labels": [{"id": ly.id, "label": ly.label} for ly in s.layers if ly.label],
             "picture": next((ly.asset_query for ly in s.layers if ly.type == "photo"), None)} for s in graph.scenes]  # fmt: skip
    layout = edits.get("layout") or [{"from": s.scene, "start": s.start, "end": s.end} for s in graph.scenes]
    words = [{"i": i, "word": w.word, "start": round(w.start, 2), "end": round(w.end, 2), "edited": (edits.get("captions") or {}).get(str(i))}
             for i, w in enumerate(wt.words)]  # fmt: skip
    rendered_trim = {}
    side = run / "out" / f"{sid}.trim.json"
    if side.exists():
        try:
            rendered_trim = json.loads(side.read_text(encoding="utf-8"))
        except ValueError:
            pass
    vc = load_config().voice
    ins_s = {}
    for iid, ins in (edits.get("inserts") or {}).items():
        if ins["kind"] == "silent":
            ins_s[iid] = ins.get("seconds", 3)
        else:
            p = sdir / "inserts" / f"{narration_key(ins['text'], vc)}.wav"
            if p.exists():
                ins_s[iid] = round(_wav_seconds(p), 2)
    return {"key": key, "short_id": sid, "video_id": vid, "duration": graph.scenes[-1].end, "orig": orig, "layout": layout,
            "inserts": edits.get("inserts") or {}, "insert_seconds": ins_s, "rendered_trim": rendered_trim,
            "scene_edits": edits.get("scenes") or {}, "words": words, "edits": edits, "transitions": TRANSITIONS, "motions": MOTIONS,
            "filter": edits.get("filter") or {}, "overlays": edits.get("overlays") or [], "audio": AUDIO_DEFAULTS | (edits.get("audio") or {}),
            "music_tracks": music_tracks(sdir), "caption_style": CAPTION_DEFAULTS | (edits.get("caption_style") or {}),
            "trim": edits.get("trim") or {}}  # fmt: skip


def thumb(key: str, t: float) -> Path:
    """A frame of the current video at time t of the edited, untrimmed short (cached until the video changes)."""
    from pipeline.tools import find_exe

    root, vid, sid = resolve(key)
    run = ROOT / root / vid
    mp4 = run / "out" / f"{sid}.mp4"
    side = run / "out" / f"{sid}.trim.json"
    shift = 0.0
    if side.exists():
        try:
            shift = float(json.loads(side.read_text(encoding="utf-8")).get("start", 0))
        except ValueError:
            pass
    at = max(0.0, t - shift)
    out = run / "studio" / sid / "edit_thumbs" / f"t{int(round(at * 10)):05d}.jpg"
    if out.exists() and out.stat().st_mtime >= mp4.stat().st_mtime:
        return out
    out.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run([find_exe("ffmpeg"), "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{at:.2f}", "-i", str(mp4), "-frames:v", "1",
                    "-vf", "scale=180:-2", "-q:v", "5", str(out)], capture_output=True)  # fmt: skip
    if not out.exists():
        raise ValueError("no frame at that time")
    return out


def upload_preview(key: str, path: str) -> Path:
    """An uploaded picture (or a video's poster) for the scene card."""
    root, vid, sid = resolve(key)
    p = str(path)
    if not (_UPLOAD.match(p) or _CLIP.match(p)):
        raise ValueError("unknown upload")
    f = ROOT / root / vid / "studio" / sid / "uploads" / (Path(p).stem + ".png")
    if not f.exists():
        raise ValueError("no such upload")
    return f
