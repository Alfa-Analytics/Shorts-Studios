"""The supervisor edits a video inside the content calendar (Postiz's left menu > Videos), OWNER 2026-12-04:
"can we add video editing so that my supervisor can edit the videos himself, with the changes, inside the content
calendar". He picked all four kinds of edit and "swap the video" for the calendar.

Works on the motion-explainer shorts (pipeline/house.py) in the three Desktop folders (approvals.FOLDERS):

- on-screen text: every text field of every scene (`texts` {scene: {path: text}}) and the caption words
  (`captions` {scene: [chunk, ...]}: shown words only, the spoken words still time them);
- cut: trim the start / end, remove scenes (`cut` {start, end, scenes}), done with ffmpeg on the rendered video;
- colours: the palette (overrides.json look.palette, as the app's Colours tab);
- a picture drawn again from a new description (`art_desc` {art id: description}, Claude in the short's art style);
- describe changes: Claude turns his words into those edits (prompts/video_edit.md), shown in the editor first;
- what the voice says: a script change remakes the short from stage 06 (new voice, new scenes, the same look).

Edits live in house/<sid>/overrides.json (house.apply_text_edits), so the design Claude made stays as it was. The
first edit backs up the short's files (house/<sid>/edit_backup/: the video as it was, the design, pictures, voice,
script) so "Revert to original" puts everything back. A render (`python -m pipeline video-edit`, ~1-2 min, no GPU)
rebuilds the saved design with the edits, renders it, applies the cut and writes house/<sid>/edited.mp4; the app
then copies it over the file in its Desktop folder (same name, so the review and calendar records stay) and swaps it
into the video's calendar drafts (approvals.swap_video).
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

from pipeline import ROOT, approvals, llm
from pipeline.house_edit import HEX, PALETTE_ROLES, contrast_notes

PROMPT = "video_edit.md"
BACKUP = "edit_backup"
EDITED = "edited.mp4"
FIELD_LABEL = {"text": "Headline", "swap_text": "Second headline (replaces the first)", "label": "Label", "prefix": "Before the number",
               "suffix": "After the number", "value": "Number", "symbol": "Symbol", "lo": "Low end", "hi": "High end", "quote": "Quote",
               "attribution": "Quote by"}  # fmt: skip
FIELD_MAX = {"text": 40, "swap_text": 40, "label": 30, "lo": 14, "hi": 14, "quote": 220, "attribution": 60, "symbol": 4, "prefix": 8,
             "suffix": 12, "value": 14, "lines": 40, "item": 30, "note": 28, "side_label": 30, "side_value": 14, "callout": 18}  # fmt: skip
REDRAWABLE = ("wide", "square", "icon", "panorama", "map")  # Claude draws these; full-screen paintings (tall) are Qwen's
MIN_SECONDS = 5.0
CAPTION_MAX = 60


class EditError(ValueError):
    """Something the page shows the supervisor."""


# --------------------------------------------------------------------------- which short


def target(iid: str, *, root: Path = ROOT, desktop: Path | None = None) -> dict:
    """The Desktop video -> its short: {id, file, name, kind, title, video, sid, run, hd}."""
    try:
        live, video, sid = approvals._live_link(iid, root, desktop)
    except approvals.ReviewError as e:
        raise EditError(str(e)) from e
    run = next((d for d in (root / "runs_app" / video, root / "runs" / video) if d.is_dir()), None)
    hd = run / "house" / sid if run else None
    if not hd or not (hd / "plan.json").exists():
        raise EditError("this video was made before the editable design existed, so it can't be edited here")
    return {"id": iid, "file": Path(live["file"]), "name": live["name"], "kind": live["kind"], "title": live["title"], "video": video,
            "sid": sid, "run": run, "hd": hd}  # fmt: skip


def _json(p: Path, default):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _num(v) -> str:
    return "" if v is None else (str(int(v)) if float(v) == int(v) else str(v))


def scene_fields(sc: dict) -> list[dict]:
    """The text fields of one scene of the design: [{path, label, text, max}] (values as designed)."""
    out = []
    for f in ("text", "swap_text", "label", "prefix", "value", "suffix", "symbol", "lo", "hi", "quote", "attribution"):
        v = sc.get(f)
        if v is None or (f == "value" and sc.get("device") not in ("big-number",)):
            continue
        out.append({"path": f, "label": FIELD_LABEL[f], "text": _num(v) if f == "value" else str(v), "max": FIELD_MAX[f]})
    for i, ln in enumerate(sc.get("lines") or []):
        out.append({"path": f"lines.{i}", "label": f"Line {i + 1}", "text": ln, "max": FIELD_MAX["lines"]})
    for i, it in enumerate(sc.get("items") or []):
        if it.get("label") is not None:
            out.append({"path": f"items.{i}.label", "label": f"Item {i + 1}", "text": it["label"], "max": FIELD_MAX["item"]})
        if it.get("note") is not None:
            out.append({"path": f"items.{i}.note", "label": f"Item {i + 1}: note", "text": it["note"], "max": FIELD_MAX["note"]})
    for side in ("left", "right"):
        s = sc.get(side) or {}
        if s.get("label") is not None:
            out.append({"path": f"{side}.label", "label": f"{side.title()} label", "text": s["label"], "max": FIELD_MAX["side_label"]})
        if s.get("value") is not None:
            out.append({"path": f"{side}.value", "label": f"{side.title()} value", "text": s["value"], "max": FIELD_MAX["side_value"]})
    for i, c in enumerate(sc.get("callouts") or []):
        out.append({"path": f"callouts.{i}.label", "label": f"Callout {i + 1}", "text": c["label"], "max": FIELD_MAX["callout"]})
    return out


def _full_seconds(t: dict) -> float:
    """The length of the short as rendered before any cut (stage 08's out/<sid>.mp4, else the voice + outro)."""
    from pipeline.gallery import _probe

    for f in (t["run"] / "out" / f"{t['sid']}.mp4", t["hd"] / "edit_full.mp4"):
        if f.exists():
            d = _probe(f, t["hd"] / "probe").get("duration")
            if d:
                return float(d)
    wj = _json(t["run"] / "audio" / f"{t['sid']}.words.json", {})
    return float(wj.get("duration_s") or 60) + 4.5


def _script(t: dict) -> dict | None:
    s = next((x for x in _json(t["run"] / "scripts.json", {}).get("scripts", []) if x.get("short_id") == t["sid"]), None)
    return {k: s.get(k) for k in ("hook", "body", "payoff", "cta")} if s else None


def describe(cfg, iid: str, *, root: Path = ROOT, desktop: Path | None = None) -> dict:
    """Everything the editor shows: the scenes (times on the rendered video, the words spoken, their texts as designed
    and as edited), caption chunks, palette, pictures, the cut, what the voice says, and whether it was edited."""
    from pipeline import house

    t = target(iid, root=root, desktop=desktop)
    plan = _json(t["hd"] / "plan.json", {})
    over = _json(t["hd"] / "overrides.json", {})
    shown = house.hold_reveals(plan)  # the scene cuts as rendered
    words = _json(t["run"] / "audio" / f"{t['sid']}.words.json", {}).get("words", [])
    full = _full_seconds(t)
    uses: dict[str, list[int]] = {}
    for sc in plan["scenes"]:
        for ref in [sc.get("art"), *[(sc.get(s) or {}).get("art") for s in ("left", "right")], *[i.get("art") for i in sc.get("items") or []]]:
            if ref:
                uses.setdefault(ref, []).append(sc["scene"])
    scenes = []
    for k, sc in enumerate(plan["scenes"]):
        a, b = shown["scenes"][k]["start"], shown["scenes"][k]["end"]
        now = (over.get("texts") or {}).get(str(sc["scene"])) or {}
        caps_now = (over.get("captions") or {}).get(str(sc["scene"])) or []
        caps = [c.replace("*", "") for c in sc.get("captions") or []]
        scenes.append({"n": sc["scene"], "start": round(a, 2), "end": round(b, 2), "device": sc["device"],
                       "said": " ".join(w["word"] for w in words if a - 0.05 <= w["start"] < b),
                       "fields": [{**f, "now": now.get(f["path"], f["text"])} for f in scene_fields(sc)],
                       "captions": [{"orig": c, "now": caps_now[i] if i < len(caps_now) and caps_now[i] else c} for i, c in enumerate(caps)],
                       "art": sorted({r for r, ns in uses.items() if sc["scene"] in ns})})  # fmt: skip
    base = plan["look"]["palette"]
    pal = {**base, **((over.get("look") or {}).get("palette") or {})}
    desc = over.get("art_desc") or {}
    art = [{"id": a["id"], "kind": a["kind"], "orig": a["description"], "now": desc.get(a["id"], a["description"]),
            "scenes": uses.get(a["id"], []), "can_redraw": a["kind"] in REDRAWABLE} for a in plan["art"]]  # fmt: skip
    rec = approvals._load(root).get(iid, {})
    return {"id": iid, "title": t["title"], "kind": t["kind"], "name": t["name"], "duration": round(full, 2), "scenes": scenes,
            "palette": pal, "palette_orig": base, "palette_notes": contrast_notes(pal), "art": art,
            "cut": {"start": 0, "end": 0, "scenes": [], **(over.get("cut") or {})}, "script": _script(t),
            "edited": edited(t), "has_original": (t["hd"] / BACKUP / "original.mp4").exists(),
            "edits": rec.get("video_edits", [])[-10:]}  # fmt: skip


def edited(t: dict) -> bool:
    over = _json(t["hd"] / "overrides.json", {})
    return bool(over.get("texts") or over.get("captions") or over.get("cut") or over.get("art_desc") or (over.get("look") or {}).get("palette"))


# --------------------------------------------------------------------------- saving


def backup(t: dict) -> None:
    """Once, before the first edit: the short as it was (the video, its design, pictures, voice and script)."""
    b = t["hd"] / BACKUP
    if (b / "done").exists():
        return
    b.mkdir(parents=True, exist_ok=True)
    run, sid = t["run"], t["sid"]
    for src, name in ((t["file"], "original.mp4"), (t["hd"] / "plan.json", "plan.json"), (t["hd"] / "pictures.json", "pictures.json"),
                      (t["hd"] / "overrides.json", "overrides.json"), (run / "audio" / f"{sid}.wav", "voice.wav"),
                      (run / "audio" / f"{sid}.words.json", "words.json"), (run / "scripts.json", "scripts.json"),
                      (run / "design_choice.json", "design_choice.json"), (run / "out" / f"{sid}.mp4", "out.mp4")):  # fmt: skip
        if src.exists():
            shutil.copy2(src, b / name)
    (b / "done").write_text("1", encoding="utf-8")


def clean(t: dict, edits: dict) -> dict:
    """The supervisor's edits checked against the design: only real changes are kept. Raises EditError."""
    plan = _json(t["hd"] / "plan.json", {})
    by_n = {str(sc["scene"]): sc for sc in plan["scenes"]}
    texts: dict[str, dict] = {}
    for n, fields in (edits.get("texts") or {}).items():
        sc = by_n.get(str(n))
        if not sc:
            raise EditError(f"there is no scene {n}")
        known = {f["path"]: f for f in scene_fields(sc)}
        for path, val in (fields or {}).items():
            f = known.get(path)
            if not f:
                raise EditError(f"scene {n} has no text '{path}'")
            v = " ".join(str(val or "").split())
            if not v and f["text"].strip() and path not in ("prefix", "suffix"):  # an empty headline would leave a hole
                raise EditError(f"scene {n}, {f['label'].lower()}: the text can't be empty")
            if len(v) > f["max"]:
                raise EditError(f"scene {n}, {f['label'].lower()}: {len(v)} characters, at most {f['max']} fit")
            if path == "value" and not re.fullmatch(r"-?[\d,]*\.?\d+", v):
                raise EditError(f"scene {n}: the number must be a number")
            if v != f["text"]:
                texts.setdefault(str(n), {})[path] = v
    caps: dict[str, list[str]] = {}
    for n, chunks in (edits.get("captions") or {}).items():
        sc = by_n.get(str(n))
        if not sc:
            raise EditError(f"there is no scene {n}")
        orig = [c.replace("*", "") for c in sc.get("captions") or []]
        new = [" ".join(str(c or "").split()) for c in (chunks or [])][: len(orig)]
        new += orig[len(new):]
        for i, c in enumerate(new):
            if len(c) > CAPTION_MAX:
                raise EditError(f"scene {n}: a caption line is {len(c)} characters, at most {CAPTION_MAX}")
            if not c:
                new[i] = orig[i]
        if new != orig:
            caps[str(n)] = new
    full = _full_seconds(t)
    cut_in = edits.get("cut") or {}
    try:
        cs, ce = round(max(0.0, float(cut_in.get("start") or 0)), 2), round(max(0.0, float(cut_in.get("end") or 0)), 2)
    except (TypeError, ValueError) as e:
        raise EditError("the trim must be seconds") from e
    drop = sorted({int(x) for x in cut_in.get("scenes") or [] if str(x).isdigit() and str(int(x)) in by_n})
    if len(drop) >= len(plan["scenes"]):
        raise EditError("every scene would be removed")
    cut = {k: v for k, v in (("start", cs), ("end", ce), ("scenes", drop)) if v}
    if cut and keep_ranges(full, cut, scene_times(t)) and sum(b - a for a, b in keep_ranges(full, cut, scene_times(t))) < MIN_SECONDS:
        raise EditError(f"less than {MIN_SECONDS:g} seconds of video would be left")
    pal = None
    if edits.get("palette"):
        base = plan["look"]["palette"]
        pal = {r: str(edits["palette"].get(r) or base[r]).upper() for r in PALETTE_ROLES}
        bad = [r for r, c in pal.items() if not HEX.match(c)]
        if bad:
            raise EditError(f"not a colour: {', '.join(bad)}")
        if all(pal[r] == base[r].upper() for r in PALETTE_ROLES):
            pal = None
    desc = {}
    pieces = {a["id"]: a for a in plan["art"]}
    for aid, d in (edits.get("art_desc") or {}).items():
        a = pieces.get(aid)
        if not a:
            raise EditError(f"there is no picture '{aid}'")
        d = " ".join(str(d or "").split())
        if d == a["description"] or not d:
            continue
        if a["kind"] not in REDRAWABLE:
            raise EditError(f"'{aid}' is a full-screen painting: it can't be drawn again here")
        if not 10 <= len(d) <= 400:
            raise EditError(f"'{aid}': describe the picture in 10-400 characters")
        desc[aid] = d
    return {"texts": texts, "captions": caps, "cut": cut, "palette": pal, "art_desc": desc}


def save(cfg, iid: str, edits: dict, by: str = "", *, root: Path = ROOT, desktop: Path | None = None) -> dict:
    """Write the edits into overrides.json (other overrides, e.g. picture colours from the app, are kept)."""
    t = target(iid, root=root, desktop=desktop)
    c = clean(t, edits)
    backup(t)
    o_path = t["hd"] / "overrides.json"
    over = _json(o_path, {})
    for k in ("texts", "captions", "cut", "art_desc"):
        if c[k]:
            over[k] = c[k]
        else:
            over.pop(k, None)
    look = over.setdefault("look", {})
    if c["palette"]:
        look["palette"] = c["palette"]
    else:
        look.pop("palette", None)
    if not look:
        over.pop("look", None)
    o_path.write_text(json.dumps(over, indent=1, ensure_ascii=False), encoding="utf-8")
    return {"saved": True, "edited": edited(t), "palette_notes": contrast_notes(c["palette"] or _json(t["hd"] / "plan.json", {})["look"]["palette"])}


def log_edit(iid: str, what: str, by: str, state: str, *, root: Path = ROOT, note: str = "") -> None:
    from datetime import datetime

    with approvals._LOCK:
        store = approvals._load(root)
        rec = store.setdefault(iid, {})
        rec.setdefault("video_edits", []).append({"at": datetime.now().astimezone().isoformat(timespec="seconds"), "what": what,
                                                  "by": str(by or "Supervisor").strip()[:60], "state": state, "note": note[:300]})  # fmt: skip
        rec["video_edits"] = rec["video_edits"][-50:]
        approvals._save(root, store)


# --------------------------------------------------------------------------- the cut


def scene_times(t: dict) -> dict[int, tuple[float, float]]:
    from pipeline import house

    shown = house.hold_reveals(_json(t["hd"] / "plan.json", {}))
    return {sc["scene"]: (sc["start"], sc["end"]) for sc in shown["scenes"]}


def keep_ranges(total: float, cut: dict, times: dict[int, tuple[float, float]]) -> list[tuple[float, float]]:
    """The parts of the video that stay: [start trim, total - end trim] without the removed scenes."""
    a, b = float(cut.get("start") or 0), total - float(cut.get("end") or 0)
    out = [(a, b)] if b > a else []
    for n in sorted(cut.get("scenes") or []):
        if n not in times:
            continue
        s0, s1 = times[n]
        nxt = []
        for x, y in out:
            if s1 <= x or s0 >= y:
                nxt.append((x, y))
                continue
            if s0 > x:
                nxt.append((x, s0))
            if s1 < y:
                nxt.append((s1, y))
        out = nxt
    return [(round(x, 3), round(y, 3)) for x, y in out if y - x >= 0.05]


def apply_cut(src: Path, dst: Path, ranges: list[tuple[float, float]], total: float, ffmpeg: str = "ffmpeg") -> None:
    """ffmpeg: keep only `ranges` of the video (re-encoded; 20 ms audio fades at every join, no clicks)."""
    if ranges == [(0.0, round(total, 3))] or not ranges:
        shutil.copy2(src, dst)
        return
    parts, labels = [], []
    for i, (a, b) in enumerate(ranges):
        fo = max(0.0, b - a - 0.02)
        parts.append(f"[0:v]trim=start={a}:end={b},setpts=PTS-STARTPTS[v{i}];"
                     f"[0:a]atrim=start={a}:end={b},asetpts=PTS-STARTPTS,afade=t=in:d=0.02,afade=t=out:st={fo:.3f}:d=0.02[a{i}];")  # fmt: skip
        labels.append(f"[v{i}][a{i}]")
    fc = "".join(parts) + "".join(labels) + f"concat=n={len(ranges)}:v=1:a=1[v][a]"
    r = subprocess.run([ffmpeg, "-v", "error", "-y", "-i", str(src), "-filter_complex", fc, "-map", "[v]", "-map", "[a]", "-c:v", "libx264",
                        "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart",
                        str(dst)], capture_output=True, text=True, encoding="utf-8", errors="replace")  # fmt: skip
    if r.returncode != 0 or not dst.exists():
        raise RuntimeError(f"the cut failed: {r.stderr[-400:]}")


def render(cfg, run_dir: Path, sid: str, log) -> Path:
    """`python -m pipeline video-edit`: the saved design + the edits -> house/<sid>/edited.mp4 (no GPU; Claude only
    for a picture asked to be drawn again)."""
    import os

    from pipeline import house
    from pipeline.doctor import hyperframes_bin
    from pipeline.tools import find_exe

    hd = house.house_dir(run_dir, sid)
    info = house.make(cfg, run_dir, sid, log, render=False, keep=True, check=False)
    proj = info.get("project_4x5") or info["project"]  # a LinkedIn project short: its one video is the 4:5 one
    full = hd / "edit_full.mp4"
    full.unlink(missing_ok=True)
    log.info("video edit %s: rendering", sid)
    r = subprocess.run([hyperframes_bin(), "render", "--quality", cfg.video.render_quality, "--fps", str(cfg.video.fps), "--output", str(full)],
                       cwd=str(proj), capture_output=True, text=True, encoding="utf-8", errors="replace", env={**os.environ, "CI": "1"})  # fmt: skip
    if r.returncode != 0 or not full.exists():
        raise RuntimeError(f"render failed: {(r.stdout + r.stderr)[-800:]}")
    t = {"hd": hd, "run": run_dir, "sid": sid}
    over = _json(hd / "overrides.json", {})
    from pipeline.gallery import _probe

    total = float(_probe(full, hd / "probe").get("duration") or info["duration"])
    out = hd / EDITED
    apply_cut(full, out, keep_ranges(total, over.get("cut") or {}, scene_times(t)), total, find_exe("ffmpeg") or "ffmpeg")
    log.info("video edit %s: done (%s)", sid, out.name)
    return out


# --------------------------------------------------------------------------- delivery, revert


def deliver(t: dict, mp4: Path) -> Path:
    """The edited video replaces the file in its Desktop folder (same name: the review and calendar records stay).
    OWNER 2026-12-27: an educational short is saved as its phone-fit 9:16 version (pipeline/vertical.py)."""
    from pipeline import vertical

    if vertical.is_phone_fit(t["file"]):
        mp4 = vertical.phone_version(mp4, t["run"], t["sid"])
    backup(t)
    tmp = t["file"].with_name(t["file"].name + ".editing")  # not *.mp4: the gallery never lists a half-copied file
    shutil.copy2(mp4, tmp)
    tmp.replace(t["file"])
    return t["file"]


def revert(cfg, iid: str, *, root: Path = ROOT, desktop: Path | None = None) -> dict:
    """Back to the video as it was before the first edit: its files, and the original video in its folder."""
    t = target(iid, root=root, desktop=desktop)
    b = t["hd"] / BACKUP
    if not (b / "done").exists():
        raise EditError("this video has not been edited")
    run, sid = t["run"], t["sid"]
    for name, dst in (("plan.json", t["hd"] / "plan.json"), ("pictures.json", t["hd"] / "pictures.json"), ("overrides.json", t["hd"] / "overrides.json"),
                      ("voice.wav", run / "audio" / f"{sid}.wav"), ("words.json", run / "audio" / f"{sid}.words.json"),
                      ("scripts.json", run / "scripts.json"), ("design_choice.json", run / "design_choice.json"), ("out.mp4", run / "out" / f"{sid}.mp4")):  # fmt: skip
        if (b / name).exists():
            shutil.copy2(b / name, dst)
        elif name in ("overrides.json", "design_choice.json"):
            dst.unlink(missing_ok=True)
    if (b / "original.mp4").exists():
        tmp = t["file"].with_name(t["file"].name + ".editing")
        shutil.copy2(b / "original.mp4", tmp)
        tmp.replace(t["file"])
    shutil.rmtree(b, ignore_errors=True)
    for f in (EDITED, "edit_full.mp4"):
        (t["hd"] / f).unlink(missing_ok=True)
    return {"reverted": True}


# --------------------------------------------------------------------------- what the voice says (a remake)


def prepare_remake(cfg, iid: str, script: dict, *, root: Path = ROOT, desktop: Path | None = None, again: bool = False,
                   retake: bool = False) -> dict:
    """A change to the spoken words: the script is saved (Shorts Studio's own script editor rules), the look is pinned
    so the remade short looks the same, and the scene edits (which belong to the old scenes) are dropped. The app then
    runs stages 06-09 for this short (new voice, new scenes and pictures: several minutes, GPU). again (OWNER 2026-12-08, a
    word said wrong): the same words may be spoken again, e.g. after a voice.say_as pronunciation fix. retake (OWNER
    2026-12-09, "He" heard for "You"): a NEW take of the voice (another seed for this short), not the same audio again."""
    from pipeline import app, house

    t = target(iid, root=root, desktop=desktop)
    if t["run"].parent.name != app.APP_RUNS:
        raise EditError("only shorts made in Shorts Studio can have their words changed here")
    cur = _script(t) or {}
    body = [" ".join(str(x).split()) for x in (script.get("body") or []) if str(x).strip()]
    new = {"hook": " ".join(str(script.get("hook") or "").split()), "body": body, "payoff": " ".join(str(script.get("payoff") or "").split()),
           "cta": " ".join(str(script.get("cta") or "").split()) or None}  # fmt: skip
    again = again or retake
    if new == {**cur, "cta": cur.get("cta") or None} and not again:
        raise EditError("the words are the same as now")
    backup(t)
    s = next(x for x in _json(t["run"] / "scripts.json", {})["scripts"] if x["short_id"] == t["sid"])
    try:
        lint = app.save_script(t["video"], t["sid"], {**{k: s.get(k) for k in app.EDITABLE}, **new})
    except ValueError as e:
        raise EditError(str(e)) from e
    if retake:
        sp = t["run"] / "scripts.json"
        data = _json(sp, {})
        for x in data.get("scripts", []):
            if x["short_id"] == t["sid"]:
                x["voice_seed"] = int(x.get("voice_seed") or 0) + 1
        sp.write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")
    plan = house.apply_overrides(t["run"], t["sid"], _json(t["hd"] / "plan.json", {}))
    f = t["run"] / house.DESIGN_CHOICE
    choice = _json(f, {})
    entry = choice.get(t["sid"]) or {}
    entry.update({"look": plan["look"], "look_from": f"{t['video']}/{t['sid']} (before the supervisor's edit)"})
    if plan["look"].get("format") == "fullscreen":
        entry["format"] = "fullscreen"
    choice[t["sid"]] = entry
    f.write_text(json.dumps(choice, indent=1, ensure_ascii=False), encoding="utf-8")
    o_path = t["hd"] / "overrides.json"
    over = _json(o_path, {})
    for k in ("texts", "captions", "cut", "art_desc"):
        over.pop(k, None)
    o_path.write_text(json.dumps(over, indent=1, ensure_ascii=False), encoding="utf-8")
    return {"lint": lint, "target": t}


# --------------------------------------------------------------------------- describe changes (Claude)


def suggest(cfg, iid: str, request: str, *, root: Path = ROOT, desktop: Path | None = None, complete=llm.complete) -> dict:
    """The supervisor's words -> edits in the editor's own terms (not saved: the page fills the editor with them)."""
    from pipeline.schemas.house import EditSuggestion

    request = " ".join(str(request or "").split())[:1500]
    if len(request) < 4:
        raise EditError("say what you want changed")
    d = describe(cfg, iid, root=root, desktop=desktop)
    brief = {"title": d["title"], "kind": d["kind"], "seconds": d["duration"],
             "scenes": [{"scene": s["n"], "from": s["start"], "to": s["end"], "device": s["device"], "spoken": s["said"],
                         "texts": [{"field": f["path"], "label": f["label"], "text": f["now"], "max": f["max"]} for f in s["fields"]],
                         "captions": [c["now"] for c in s["captions"]], "pictures": s["art"]} for s in d["scenes"]],
             "palette": d["palette"], "pictures": [{"id": a["id"], "description": a["now"], "can_redraw": a["can_redraw"]} for a in d["art"]],
             "cut": d["cut"], "script": d["script"]}  # fmt: skip
    text = "THE VIDEO:\n" + json.dumps(brief, indent=1, ensure_ascii=False) + "\n\nTHE SUPERVISOR ASKS:\n" + request
    rep = complete(PROMPT, text, EditSuggestion, config=cfg)
    edits = {"texts": {}, "captions": {}, "palette": None, "cut": dict(d["cut"]), "art_desc": {}}
    for c in rep.texts:
        edits["texts"].setdefault(str(c.scene), {})[c.field] = c.text
    for c in rep.captions:
        sc = next((s for s in d["scenes"] if s["n"] == c.scene), None)
        if sc and 0 <= c.chunk < len(sc["captions"]):
            cur = edits["captions"].setdefault(str(c.scene), [x["now"] for x in sc["captions"]])
            cur[c.chunk] = c.text
    if rep.colors:
        edits["palette"] = {**d["palette"], **{c.role: c.color.upper() for c in rep.colors}}
    if rep.remove_scenes:
        edits["cut"]["scenes"] = sorted(set(edits["cut"].get("scenes") or []) | set(rep.remove_scenes))
    if rep.trim_start is not None:
        edits["cut"]["start"] = rep.trim_start
    if rep.trim_end is not None:
        edits["cut"]["end"] = rep.trim_end
    for r in rep.redraw:
        edits["art_desc"][r.art] = r.description
    t = target(iid, root=root, desktop=desktop)
    problems = []
    try:
        clean(t, {**edits, "texts": {**{str(s["n"]): {f["path"]: f["now"] for f in s["fields"]} for s in d["scenes"]}, **edits["texts"]}})
    except EditError as e:
        problems.append(str(e))
    script = rep.script.model_dump() if rep.script else None
    return {"reply": rep.reply, "edits": edits, "script": script, "cannot": rep.cannot, "problems": problems}


def preview_svg(t: dict, svg: bytes) -> bytes:
    """One of Claude's drawings shown on its own in the editor: painted like the renderer paints it (house.root_css's
    .art rules) in the video's current colours, on its background."""
    from pipeline import house

    plan = _json(t["hd"] / "plan.json", {})
    pal = {**plan["look"]["palette"], **((_json(t["hd"] / "overrides.json", {}).get("look") or {}).get("palette") or {})}
    d = house.draw_palette(pal)
    shapes = "path,line,polyline,polygon,circle,ellipse,rect"
    css = (f"svg{{background:{pal['bg']}}}{shapes}{{fill:none;stroke:none;stroke-width:5;stroke-linecap:round;stroke-linejoin:round}}"
           f":is({shapes}):not([class]){{stroke:{d['ink']}}}.c{{stroke:{d['ink']}}}.g{{stroke:{d['muted']}}}.a{{stroke:{d['accent']}}}"
           f".f{{fill:{d['tint']}}}.m{{fill:{d['muted']}}}.i{{fill:{d['ink']}}}.af{{fill:{d['accent']}}}.dash{{stroke-dasharray:10 9}}")  # fmt: skip
    text = svg.decode("utf-8", "replace")
    end = text.find(">", text.find("<svg"))
    return (text[: end + 1] + f"<style>{css}</style>" + text[end + 1:]).encode() if end > 0 else svg
