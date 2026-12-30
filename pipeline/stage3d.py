"""3D stage shorts (studio motion "stage3d", OWNER 2026-12-28: "make it dynamic"): ONE Claude call writes a per-word
motion plan (schemas/stage3d.Plan3D, prompts/stage3d_plan.md) on the voice's real word timings; code checks it
(`plan_problems`, one repair call, then anything still broken is dropped by `sanitize`), turns word numbers into seconds
(`resolve`) and builds a HyperFrames project whose picture is one three.js canvas
(compositions/templates/stage3d/engine3d.js, a general engine: nothing in it is written for a topic) plus the top2
captions (pipeline/stage.py). Opt-in test path; podcast/studio defaults are unchanged."""

from __future__ import annotations

import colorsys
import hashlib
import html
import json
import re
import shutil
import subprocess
import time
import contextvars
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from pipeline import objects3d
from pipeline.errors import ErrorCode, PipelineError
from pipeline.palette3d import harmonize, harmonize_world, ink_on, mode_of, to_oklch
from pipeline.schemas.stage3d import PANELS, UNIQUE, Plan3D, Review3D, World3D

ROOT = Path(__file__).resolve().parent.parent
TEMPLATE = ROOT / "compositions" / "templates" / "stage3d"
THREE = ROOT / "node_modules" / "three"
THREE_FILES = {
    "three.module.js": "build/three.module.js",
    "three.core.js": "build/three.core.js",
    "addons/geometries/RoundedBoxGeometry.js": "examples/jsm/geometries/RoundedBoxGeometry.js",
    "addons/environments/RoomEnvironment.js": "examples/jsm/environments/RoomEnvironment.js",
    "addons/objects/Reflector.js": "examples/jsm/objects/Reflector.js",
    "addons/loaders/SVGLoader.js": "examples/jsm/loaders/SVGLoader.js",
    "addons/loaders/HDRLoader.js": "examples/jsm/loaders/HDRLoader.js",
}
# REALISM (OWNER 2026-12-29): photographed light (Poly Haven HDRIs, CC0) per world mood + surface maps (assets/env3d)
ENV_DIR = ROOT / "assets" / "env3d"
ENV_FILES = {"studio": "studio_small_09", "warm_studio": "brown_photostudio_02", "soft_window": "photo_studio_loft_hall",
             "neon": "neon_photostudio", "warehouse": "empty_warehouse_01", "night_office": "unfinished_office_night",
             "dusk": "qwantani_dusk_2", "overcast": "kloofendal_overcast"}
ENV_FOR_SET = {"cyclorama": ("studio", "warm_studio"), "grid_void": ("neon", "night_office"), "pillar_hall": ("warehouse", "dusk"),
               "floating_isles": ("overcast", "dusk"), "water_floor": ("dusk", "night_office"), "slab_canyon": ("warehouse", "dusk"),
               "diorama": ("warm_studio", "studio"), "paper_studio": ("soft_window", "overcast")}


def env_for(world) -> str:
    """The world's light environment: its own pick, else one that suits its set (and light worlds get daylight)."""
    if world is None:
        return "studio"
    if getattr(world, "env", ""):
        return world.env
    g = world.palette.ground.lstrip("#")
    lin = [(v / 255 / 12.92) if v / 255 <= 0.04045 else ((v / 255 + 0.055) / 1.055) ** 2.4 for v in (int(g[i:i + 2], 16) for i in (0, 2, 4))]
    light = 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2] > 0.35
    opts = ("soft_window", "overcast", "studio") if light else ENV_FOR_SET.get(world.set, ("studio",))
    return opts[int(hashlib.sha1(world.name.encode("utf-8")).hexdigest(), 16) % len(opts)]
MAX_GAP = 1.5  # seconds without any event (rule 1 of the prompt)
MAX_ALIVE = 4
BIG = ("center", "left", "right")
FONTS = ["Montserrat", "Anton", "JetBrains Mono"]
HOOKS = ("screen", "hero")


# ---------------------------------------------------------------- words


def word_list(words) -> str:
    return "\n".join(f"{i} {w.word}@{w.start:.2f}" for i, w in enumerate(words))


def _t(words, i: int) -> float:
    return float(words[max(0, min(i, len(words) - 1))].start)


# ---------------------------------------------------------------- checks


def _bounds(plan: Plan3D, words, duration: float) -> list[float]:
    b = [_t(words, s.word) for s in plan.sections]
    if plan.recap is not None:
        b.append(_t(words, plan.recap))
    return sorted(b) + [duration]


def _spans(plan: Plan3D, words, duration: float) -> dict[str, tuple[float, float]]:
    """id -> (t0, t1) on the stage: t1 = its leave word, else the end of the section it entered in."""
    b = _bounds(plan, words, duration)
    out = {}
    for o in plan.objects:
        t0 = _t(words, o.enter) - 0.1
        t1 = _t(words, o.leave) if o.leave is not None else next((x for x in b if x > t0 + 0.15), duration)
        fi = next((x for x in plan.beats if x.obj == o.id and x.do == "fly_into"), None)
        if fi is not None:
            t1 = min(t1, _t(words, fi.word) + 0.45)
        out[o.id] = (t0, t1)
    return out


def layout_of(plan: Plan3D, o) -> str:
    if o.kind == "stamp" or o.slot == "front":
        return "stage"
    lay = "stage"
    for s in plan.sections:
        if s.word <= o.enter:
            lay = s.layout
    return lay


def _clash(a: str, b: str, ka: str, kb: str) -> bool:
    if a == b:
        return True
    pair = {a, b}
    if "center" in pair and pair & {"left", "right"}:
        return True
    for side in ("left", "right"):  # a big panel on a side covers that side's small slots
        if side in pair:
            other = (pair - {side}).pop()
            panel = ka if a == side else kb
            if panel in PANELS and other in (f"upper_{side}", f"lower_{side}"):
                return True
    return False


MAX_SOUNDS, SOUND_GAP = 10, 1.2


def _seen_times(plan: Plan3D, words) -> list[float]:
    """When something visible happens that a sound could belong to: a beat, an object entering, a screen change."""
    n = len(words)
    return [_t(words, w) for w in (*[b.word for b in plan.beats], *[o.enter for o in plan.objects], *[s.word for s in plan.screen]) if 0 <= w < n]


def sound_problems(plan: Plan3D, words) -> list[str]:
    """OWNER 2026-12-30 ("you yourself have to analyze where the sounds are required"): few, spaced, each on something seen."""
    probs, n, seen, last = [], len(words), _seen_times(plan, words), None
    if len(plan.sounds) > MAX_SOUNDS:
        probs.append(f"{len(plan.sounds)} sounds: at most {MAX_SOUNDS}, keep only the moments that need one")
    for s in sorted(plan.sounds, key=lambda s: s.word):
        if not 0 <= s.word < n:
            probs.append(f"sound {s.kind}: word {s.word} is not in the list (0-{n - 1})")
            continue
        t = _t(words, s.word)
        if not any(abs(t - x) <= 0.5 for x in seen):
            probs.append(f"sound {s.kind} at word {s.word}: nothing happens on screen there")
        if last is not None and t - last < SOUND_GAP:
            probs.append(f"sound {s.kind} at word {s.word} is only {t - last:.1f} s after the one before: keep one of them")
        last = t
    return probs


def plan_problems(plan: Plan3D, words, duration: float) -> list[str]:
    n, probs = len(words), []
    ids = [o.id for o in plan.objects]
    objs = {o.id: o for o in plan.objects}
    if len(set(ids)) != len(ids):
        probs.append("object ids must be unique")
    if len(plan.objects) > 24:
        probs.append(f"{len(plan.objects)} objects: at most 24")
    if len(plan.sections) > 6:
        probs.append(f"{len(plan.sections)} sections: at most 6")

    def bad(i, what):
        if i is None or not 0 <= i < n:
            probs.append(f"{what}: word {i} is not in the list (0-{n - 1})")
            return True
        return False

    for s in plan.sections:
        bad(s.word, f"section '{s.title}'")
        if len(s.title) > 16:
            probs.append(f"section title '{s.title}' is longer than 16 characters")
    if [s.word for s in plan.sections] != sorted(s.word for s in plan.sections):
        probs.append("sections must be in word order")
    if plan.recap is not None:
        bad(plan.recap, "recap")
        if plan.recap is not None and len(plan.sections) < 2:
            probs.append("recap needs at least 2 sections")
    for o in plan.objects:
        bad(o.enter, f"object '{o.id}' enter")
        if o.leave is not None and not bad(o.leave, f"object '{o.id}' leave") and o.leave <= o.enter:
            probs.append(f"object '{o.id}': leave ({o.leave}) must be after enter ({o.enter})")
        if len(o.label) > 22:
            probs.append(f"object '{o.id}': label '{o.label}' is longer than 22 characters")
        if o.kind == "list" and not 2 <= len(o.items) <= 5:
            probs.append(f"list '{o.id}' needs 2-5 items")
        if o.kind == "stamp" and not (o.text or o.label):
            probs.append(f"stamp '{o.id}' needs text")
        probs += _made_problems(o)
    for s in plan.screen:
        if s.show == "shot":
            why = objects3d.safe_url(s.url, dns=False) if s.url else "it needs the url of the product's public page"
            if why:
                probs.append(f"screen shot at word {s.word}: {why}")
    lays = [s.layout for s in plan.sections]
    for i in range(1, len(lays)):
        if lays[i] == lays[i - 1]:
            probs.append(f"sections {i} and {i + 1} both use layout '{lays[i]}': give each section a different layout")
    if len(plan.objects) >= 6:
        uniq = sum(o.kind in UNIQUE for o in plan.objects)
        if uniq < 3:
            probs.append(f"only {uniq} objects are made for this short (shape, picture, logo, window): use at least 3, the stock props look the same in every video")
        panels = sum(o.kind in PANELS for o in plan.objects)
        if panels > max(3, len(plan.objects) // 3):
            probs.append(f"{panels} text panels (card/list/terminal): at most {max(3, len(plan.objects) // 3)}; show things as objects instead")
    probs += sound_problems(plan, words)
    if probs:
        return probs
    spans = _spans(plan, words, duration)
    alive = lambda oid, t: oid in spans and spans[oid][0] - 0.2 <= t <= spans[oid][1] + 0.05  # noqa: E731
    lists_seen: dict[str, int] = {}
    last = -1
    for b in plan.beats:
        if bad(b.word, f"beat {b.do}"):
            continue
        if b.word < last:
            probs.append(f"beat {b.do} at word {b.word}: beats must be in word order")
        last = b.word
        t = _t(words, b.word)
        if b.do == "press":
            if plan.hero == "none":
                probs.append(f"press at word {b.word} needs a hero")
            if not b.text:
                probs.append(f"press at word {b.word} needs text (a key or a word)")
            continue
        if b.obj not in objs:
            probs.append(f"beat {b.do} at word {b.word}: object '{b.obj}' does not exist")
            continue
        o = objs[b.obj]
        if b.do == "launch_from":
            if abs(b.word - o.enter) > 1:
                probs.append(f"launch_from '{b.obj}' must be on its enter word ({o.enter})")
        elif not alive(b.obj, t):
            probs.append(f"beat {b.do} at word {b.word}: '{b.obj}' is not on the stage then")
        if b.do in ("fly_into", "launch_from", "bounce", "connect"):
            if b.target in HOOKS:
                if plan.hero == "none":
                    probs.append(f"beat {b.do} at word {b.word}: target '{b.target}' needs a hero")
            elif b.target not in objs:
                probs.append(f"beat {b.do} at word {b.word}: target '{b.target}' does not exist")
            elif not alive(b.target, t):
                probs.append(f"beat {b.do} at word {b.word}: target '{b.target}' is not on the stage then")
            elif b.target == b.obj:
                probs.append(f"beat {b.do} at word {b.word}: an object can't target itself")
        if b.do == "move_to" and b.target not in ("center", "left", "right", "upper_left", "upper_right", "lower_left", "lower_right", "front"):
            probs.append(f"move_to at word {b.word}: target must be a slot name")
        if b.do == "type" and o.kind not in ("terminal", "card"):
            probs.append(f"type at word {b.word}: '{b.obj}' is a {o.kind}; type works on terminal or card")
        if b.do == "type" and not b.text:
            probs.append(f"type at word {b.word} needs text")
        if b.do == "next_item":
            if o.kind != "list":
                probs.append(f"next_item at word {b.word}: '{b.obj}' is not a list")
            lists_seen[b.obj] = lists_seen.get(b.obj, 0) + 1
            if lists_seen[b.obj] > len(o.items):
                probs.append(f"list '{b.obj}' has {len(o.items)} items but more next_item beats")
        if b.do == "count" and (o.kind != "counter" or b.value is None):
            probs.append(f"count at word {b.word} needs a counter object and a value")
    # slots: one object per slot at a time (move_to is followed approximately: the object holds its first slot)
    obs = [(o, *spans[o.id]) for o in plan.objects if o.id in spans]
    lay = {o.id: layout_of(plan, o) for o in plan.objects}
    for i, (a, a0, a1) in enumerate(obs):
        for b, b0, b1 in obs[i + 1:]:
            if lay[a.id] != "stage" and lay[b.id] != "stage":
                continue  # a layout places its objects by their order, not by slot
            if a0 < b1 - 0.1 and b0 < a1 - 0.1 and _clash(a.slot, b.slot, a.kind, b.kind):
                probs.append(f"'{a.id}' ({a.slot}) and '{b.id}' ({b.slot}) are on the stage at the same time in clashing slots")
    for o, t0, _t1 in obs:
        live = [x.id for x, s0, s1 in obs if s0 <= t0 + 0.05 < s1]
        if len(live) > MAX_ALIVE:
            probs.append(f"at word {o.enter} there are {len(live)} objects on the stage ({', '.join(live)}): at most {MAX_ALIVE}")
    # density
    ev = sorted({_t(words, b.word) for b in plan.beats if 0 <= b.word < n}
                | {spans[o.id][0] + 0.1 for o in plan.objects if o.id in spans}
                | {_t(words, s.word) for s in plan.screen if 0 <= s.word < n}
                | {_t(words, s.word) for s in plan.sections}
                | ({_t(words, plan.recap)} if plan.recap is not None else set()))
    pts = [0.4] + [e for e in ev if 0.4 < e < duration - 0.6] + [duration - 0.6]
    for a, b in zip(pts, pts[1:]):
        if b - a > MAX_GAP:
            ia = min(range(n), key=lambda i: abs(words[i].start - a))
            ib = min(range(n), key=lambda i: abs(words[i].start - b))
            probs.append(f"nothing happens for {b - a:.1f} s between word {ia} and word {ib}: add beats there")
    return probs


def _made_problems(o) -> list[str]:
    if o.kind == "shape" and not o.draw.strip():
        return [f"shape '{o.id}' needs `draw`: what the object is"]
    if o.kind == "shape" and len(o.draw) > 80:
        return [f"shape '{o.id}': draw is longer than 80 characters"]
    if o.kind == "picture" and not o.paint.strip():
        return [f"picture '{o.id}' needs `paint`: what Qwen-Image paints"]
    if o.kind == "logo" and not objects3d.find_logo(o.brand):
        return [f"logo '{o.id}': there is no logo for '{o.brand}' in the logo library: use a shape of the product instead"]
    if o.kind == "window":
        why = objects3d.safe_url(o.url, dns=False) if o.url else "it needs the url of the product's public page"
        if why:
            return [f"window '{o.id}': {why}"]
    return []


def sanitize(plan: Plan3D, words, duration: float) -> tuple[Plan3D, list[str]]:
    """Drop whatever still breaks a hard rule after the repair (a soft rule, like density, is only reported)."""
    n, dropped = len(words), []
    ok = lambda i: i is not None and 0 <= i < n  # noqa: E731
    objs = [o for o in plan.objects if ok(o.enter) and (o.leave is None or (ok(o.leave) and o.leave > o.enter))]
    ids = {o.id for o in objs}
    secs = [s for s in plan.sections if ok(s.word)][:6]
    plan = plan.model_copy(update={"objects": objs[:24], "sections": secs,
                                   "recap": plan.recap if ok(plan.recap) and len(secs) >= 2 else None,
                                   "screen": [s for s in plan.screen if ok(s.word)] if plan.hero != "none" else [],
                                   "hero_moves": [m for m in plan.hero_moves if ok(m.word)] if plan.hero != "none" else []})
    spans = _spans(plan, words, duration)
    keep = []
    for b in plan.beats:
        if not ok(b.word):
            continue
        if b.do == "press":
            if plan.hero != "none" and b.text:
                keep.append(b)
            continue
        if b.obj not in ids:
            dropped.append(f"{b.do}@{b.word}")
            continue
        if b.do in ("fly_into", "launch_from", "bounce", "connect") and not (b.target in ids or (b.target in HOOKS and plan.hero != "none")):
            dropped.append(f"{b.do}@{b.word}")
            continue
        t0, t1 = spans[b.obj]
        if b.do != "launch_from" and not t0 - 0.2 <= _t(words, b.word) <= t1 + 0.05:
            dropped.append(f"{b.do}@{b.word}")
            continue
        keep.append(b)
    keep.sort(key=lambda b: b.word)
    plan = plan.model_copy(update={"beats": keep})
    seen, sounds = _seen_times(plan, words), []
    for s in sorted((s for s in plan.sounds if ok(s.word)), key=lambda s: s.word):
        t = _t(words, s.word)
        if len(sounds) < MAX_SOUNDS and any(abs(t - x) <= 0.5 for x in seen) and (not sounds or t - _t(words, sounds[-1].word) >= SOUND_GAP):
            sounds.append(s)
        else:
            dropped.append(f"sound {s.kind}@{s.word}")
    return plan.model_copy(update={"sounds": sounds}), dropped


# ---------------------------------------------------------------- resolve: word numbers -> seconds


def hero_poses(plan: Plan3D, words, spans: dict, duration: float) -> list[dict]:
    """Where the hero stands and when it moves (OWNER 2026-12-30: "the phone is static ... make it dynamic"). The plan's own moves; a
    plan without them: beside the objects (sides alternate), close when only its screen matters, away while the screen has nothing new."""
    if plan.hero == "none":
        return []
    if plan.hero_moves:
        out = [{"t": round(max(0.0, _t(words, m.word) - 0.05), 3), "pose": m.pose} for m in sorted(plan.hero_moves, key=lambda m: m.word)]
        out[0]["t"] = 0.0
        return out
    shows = sorted(_t(words, s.word) for s in plan.screen)
    uses = sorted(shows + [_t(words, b.word) for b in plan.beats if b.do == "press" or b.target in HOOKS])
    alone = lambda a, b: not any(t0 - 0.5 < b and t1 + 0.4 > a for t0, t1 in spans.values())  # noqa: E731
    out, side = [], 0
    for i, t in enumerate(uses or [0.0]):
        end = uses[i + 1] if i + 1 < len(uses) else duration
        if t in shows and end - t > 1.4 and alone(t, end):
            pose = "close"
        elif out and out[-1]["pose"] in ("left", "right") and t - out[-1]["t"] < 5:
            pose = out[-1]["pose"]
        else:
            pose, side = ("left", "right")[side % 2], side + 1
        if not out or (pose != out[-1]["pose"] and t - out[-1]["t"] > 1.0):
            out.append({"t": round(t, 3), "pose": pose})
        if end - t > 4.5 and not alone(t + 3, end):
            out.append({"t": round(t + 2.8, 3), "pose": "away"})
    out[0]["t"] = 0.0
    return out


def resolve(plan: Plan3D, words, duration: float) -> dict:
    spans = _spans(plan, words, duration)
    keys, beats = [], []
    for b in plan.beats:
        t = _t(words, b.word)
        if b.do == "press":
            k = b.text.strip().lower()
            if k in ("enter", "space", "ctrl", "y", "n") or len(k) == 1:
                keys.append({"key": k, "t": round(t, 3)})
            else:  # a word typed key by key, ending just after the word is said
                chars = [c for c in k if c.isalnum() or c in " -./"][:16]
                for j, c in enumerate(chars):
                    keys.append({"key": "space" if c == " " else c, "t": round(t + j * 0.085, 3)})
            continue
        beats.append({"do": b.do, "obj": b.obj, "target": b.target, "text": b.text, "value": b.value, "t": round(t, 3)})
    objects = []
    for o in plan.objects:
        t0, t1 = spans[o.id]
        objects.append({"id": o.id, "kind": o.kind, "slot": o.slot, "label": o.label, "icon": o.icon, "text": o.text,
                        "items": o.items, "tone": o.tone, "t0": round(max(0.0, t0), 3), "t1": round(min(duration, t1), 3),
                        "draw": o.draw, "paint": o.paint, "brand": o.brand, "url": o.url})
    screen = [{"show": s.show, "text": s.text, "items": s.items, "icon": s.icon, "url": s.url, "t": round(max(0.0, _t(words, s.word) - 0.05), 3)}
              for s in plan.screen]
    if screen:
        screen[0]["t"] = 0.0
    return {"duration": round(duration, 3), "hero": plan.hero, "poses": hero_poses(plan, words, spans, duration),
            "sections": [{"title": s.title, "icon": s.icon, "layout": s.layout, "t": round(max(0.0, _t(words, s.word) - 0.05), 3)} for s in plan.sections],
            "sounds": [{"kind": s.kind, "t": round(_t(words, s.word), 3)} for s in plan.sounds],
            "objects": objects, "beats": beats, "screen": screen, "keys": sorted(keys, key=lambda k: k["t"]),
            "recap": round(_t(words, plan.recap) - 0.05, 3) if plan.recap is not None else None}




# ---------------------------------------------------------------- the world (Claude), with the variety guard

HISTORY = ROOT / "assets" / "library" / "stage3d_history.json"
HERO_TEXT = {
    "laptop": "an open laptop at the bottom for the whole short; you drive its screen and its keys.",
    "monitor": "a desktop monitor with a keyboard in front, at the bottom for the whole short; you drive its screen and keys.",
    "phone": "a phone standing in a dock at the bottom for the whole short; you drive its screen; press = a tap on it.",
    "server_rack": "a server rack with blinking lights and a small front display, at the bottom; you drive the display; press = its lights flash.",
    "none": "no hero: the objects own the whole stage; do not use screen or press.",
}


def history(n: int = 10) -> list[dict]:
    try:
        return json.loads(HISTORY.read_text(encoding="utf-8"))[-n:]
    except (OSError, ValueError):
        return []


def remember(world: World3D, title: str, plan: Plan3D | None = None) -> None:
    from pipeline.theme import hls

    h = [x for x in history(50) if x.get("title") != title]
    h.append({"title": title, "set": world.set, "hero": world.hero, "camera": world.camera, "material": world.material,
              "tone": mode_of(world.palette.ground), "accent_hue": round(hls(world.palette.accent)[0]), "font": world.caption_font, "sound": world.sound, "name": world.name,
              **({"layouts": [s.layout for s in plan.sections], "kinds": sorted({o.kind for o in plan.objects})} if plan else {})})
    HISTORY.parent.mkdir(parents=True, exist_ok=True)
    HISTORY.write_text(json.dumps(h[-50:], indent=1), encoding="utf-8")


def _hue_gap(a: float, b: float) -> float:
    d = abs(a - b) % 360
    return min(d, 360 - d)


def world_problems(w: World3D, hist: list[dict], title: str = "") -> list[str]:
    from pipeline.theme import contrast, hls

    probs, hexre = [], __import__("re").compile(r"^#[0-9a-fA-F]{6}$")
    for k, v in w.palette.model_dump().items():
        if not hexre.match(v):
            probs.append(f"palette.{k} '{v}' is not #rrggbb")
    if probs:
        return probs
    if contrast(w.palette.text, w.palette.ground) < 4.5:
        probs.append(f"caption text {w.palette.text} on ground {w.palette.ground}: contrast {contrast(w.palette.text, w.palette.ground):.1f} < 4.5")
    if to_oklch(w.palette.accent)[1] < 0.05:
        probs.append(f"accent {w.palette.accent} is grey: pick a clear hue (the code softens it to a comfortable level)")
    if contrast(w.palette.accent, w.palette.ground) < 1.8:
        probs.append(f"accent {w.palette.accent} disappears on the ground {w.palette.ground}")
    hist = [x for x in hist if x.get("title") != title]
    if w.background == "simple" and mode_of(w.palette.ground) == "dark" and hist and hist[-1].get("tone", "dark") == "dark":
        probs.append("the last short had a dark ground: use a soft paper-light ground (#ece9f1, #efece4 ...) with dark text")
    if w.objects == "flat" and w.hero == "none":  # OWNER 2026-12-30: the device moves with the story, never an empty stage
        probs.append("hero none leaves the stage empty in the cut-out look: pick laptop, phone or monitor")
    if w.background == "simple":  # no set is shown: only the hero, camera and colours have to differ
        if w.hero != "none" and hist and hist[-1].get("hero") == w.hero:
            probs.append(f"hero {w.hero} was used by the last short: pick another")
        hist = [{k: v for k, v in x.items() if k != "set"} for x in hist]
    last3, last2 = hist[-3:], hist[-2:]
    if any(x.get("set") == w.set and x.get("hero") == w.hero for x in last3):
        probs.append(f"set {w.set} with hero {w.hero} was used in the last 3 shorts: change the set or the hero")
    if hist and hist[-1].get("set") == w.set:
        probs.append(f"set {w.set} was used by the last short: pick another set")
    if hist and hist[-1].get("camera") == w.camera:
        probs.append(f"camera {w.camera} was used by the last short: pick another")
    ah = hls(w.palette.accent)[0]
    for x in last2:
        if "accent_hue" in x and _hue_gap(ah, x["accent_hue"]) < 30:
            probs.append(f"accent hue {ah:.0f} is too close to a recent short's ({x['accent_hue']}): pick a clearly different colour")
    for i, b in enumerate(w.backdrops):
        if any(word in b.lower() for word in ("text", "logo", "letters", "people", "person", "brand")):
            probs.append(f"backdrop {i + 1} mentions text/logos/people: atmosphere only")
    return probs


def force_variety(w: World3D, hist: list[dict]) -> World3D:
    """Last resort after the repair call: rotate to the least used set / camera (the palette stays Claude's)."""
    from pipeline.schemas.stage3d import CAMERAS, SETS

    used = [x.get("set") for x in hist]
    if hist and (hist[-1].get("set") == w.set or any(x.get("set") == w.set and x.get("hero") == w.hero for x in hist[-3:])):
        w = w.model_copy(update={"set": min((s for s in SETS if s != hist[-1].get("set")), key=used.count)})
    if hist and hist[-1].get("camera") == w.camera:
        cams = [x.get("camera") for x in hist]
        w = w.model_copy(update={"camera": min((c for c in CAMERAS if c != hist[-1].get("camera")), key=cams.count)})
    if w.objects == "flat" and w.hero == "none":
        w = w.model_copy(update={"hero": "laptop" if hist and hist[-1].get("hero") == "phone" else "phone"})
    return w


# OWNER 2026-12-30: "the script should have proper starting and ending -- including follow alfa analytics for more"
OUTRO_LINE = "Follow Alfa Analytics for more."  # spoken last (script.cta, stage 05) over the end card
OUTRO_HOLD = 1.5  # the end card stays this long after the last word
OPENING_RULE = """
- OPENING (this look): the `hook` must work as a proper start: one concrete thing the viewer knows or has seen, then the
  topic BY NAME with a promise ("That's GitHub Actions, and here's how it works."). 2 sentences.
- ENDING (this look): the `payoff` closes the story in one sentence that starts like a conclusion ("So ..."). `cta`: null
  (the code adds the spoken line "Follow Alfa Analytics for more." and the end card)."""


def with_outro(script):
    return script.model_copy(update={"cta": OUTRO_LINE})


def timing(script, words) -> tuple[list, float, float, float]:
    """(the words the plan is made for, the 3D scene's length, when the end card comes, the short's whole length)."""
    norm = lambda s: "".join(c for c in s.lower() if c.isalnum())  # noqa: E731
    k, body = len(OUTRO_LINE.split()), list(words)
    if len(body) > k and norm("".join(w.word for w in body[-k:])) == norm(OUTRO_LINE):  # the line is spoken
        at, end = body[-k].start - 0.2, body[-1].end + OUTRO_HOLD
        body = body[:-k]
    else:  # an older voice without it: the card comes after the last word, silent
        at = body[-1].end + 0.35
        end = at + OUTRO_HOLD + 1.0
    at = max(at, body[-1].end + 0.05)
    if 60 <= end < 60.4:  # a hair over a minute: a slightly shorter end card, never a cut word
        end = 59.9
    return body, round(at + 0.35, 3), round(at, 3), round(end, 3)


def script_text(script) -> str:
    parts = [script.hook, *script.body, script.payoff, script.cta]
    return " ".join(p for p in parts if p)


def make_world(cfg, out_dir: Path, title: str, text: str, log, engine: str | None = None) -> World3D:
    from pipeline import llm

    def dressed(w: World3D) -> World3D:  # the background is the config's choice, then the colours are tuned for it
        return harmonize_world(w.model_copy(update={"background": cfg.studio.background3d, "objects": cfg.studio.objects3d}))

    out_dir.mkdir(parents=True, exist_ok=True)
    prompt = ROOT / "pipeline" / "prompts" / "stage3d_world.md"
    hist = history()
    htext = "\n".join(f"- {x.get('name', '')}: set {x.get('set')}, hero {x.get('hero')}, camera {x.get('camera')}, material {x.get('material')}, "
                      f"accent hue {x.get('accent_hue')}, font {x.get('font')}, sound {x.get('sound')}" for x in hist if x.get("title") != title) or "(none yet)"
    key = hashlib.sha256((prompt.read_text(encoding="utf-8") + title + text).encode()).hexdigest()[:16]
    cache = out_dir / "world3d.json"
    if cache.exists():
        d = json.loads(cache.read_text(encoding="utf-8"))
        if d.get("key") == key:
            log.info("stage3d: world reused (%s)", d["world"]["name"])
            return dressed(World3D.model_validate(d["world"]))
    engine = engine or llm.engine_for(cfg, "design")
    tok = llm.debug_dir.set(out_dir / "llm")
    try:
        variables = {"title": title, "script": text, "history": htext}
        w = dressed(llm.complete(prompt, "Design the world.", World3D, engine=engine, config=cfg, variables=variables))
        probs = world_problems(w, hist, title)
        if probs:
            log.info("stage3d: world %r has %d problems, repairing", w.name, len(probs))
            fix = "Your world below breaks these rules. Return the WHOLE world again with every problem fixed.\n\nPROBLEMS:\n- " + "\n- ".join(probs) + "\n\nYOUR WORLD:\n" + w.model_dump_json()
            w = dressed(llm.complete(prompt, fix, World3D, engine=engine, config=cfg, variables=variables))
            probs = world_problems(w, hist, title)
        if probs:
            w = force_variety(w, hist)
            log.warning("stage3d: world still has problems after repair: %s", "; ".join(probs[:4]))
    finally:
        llm.debug_dir.reset(tok)
    log.info("stage3d: world %r: set %s, hero %s, camera %s, material %s, accent %s, font %s, sound %s", w.name, w.set, w.hero, w.camera,
             w.material, w.palette.accent, w.caption_font, w.sound)
    cache.write_text(json.dumps({"key": key, "world": w.model_dump()}, indent=1), encoding="utf-8")
    return w


# ---------------------------------------------------------------- the plan (Claude), cached by its inputs


def make_plan(cfg, out_dir: Path, words, duration: float, log, engine: str | None = None, world: World3D | None = None,
              notes: str = "", title: str = "") -> tuple[Plan3D, list[str]]:
    from pipeline import llm

    out_dir.mkdir(parents=True, exist_ok=True)
    prompt = ROOT / "pipeline" / "prompts" / "stage3d_plan.md"
    wl = word_list(words)
    hero = world.hero if world else "laptop"
    wdesc = (f"'{world.name}' (set {world.set}, camera {world.camera}, {world.material} objects)" if world else "a dark stage")
    key = hashlib.sha256((prompt.read_text(encoding="utf-8") + wl + f"{duration:.3f}" + hero + wdesc + notes).encode()).hexdigest()[:16]
    cache = out_dir / ("plan3d.json" if not notes else "plan3d.review.json")
    if cache.exists():
        d = json.loads(cache.read_text(encoding="utf-8"))
        if d.get("key") == key:
            log.info("stage3d: plan reused (%s)", cache.name)
            return Plan3D.model_validate(d["plan"]), d.get("problems", [])
    engine = engine or llm.engine_for(cfg, "design")
    tok = llm.debug_dir.set(out_dir / "llm")
    try:
        recent = [x for x in history(4) if x.get("layouts")]
        lay_hist = "\n".join(f"- {x['title'][:50]}: layouts {', '.join(x['layouts'])}; kinds {', '.join(x.get('kinds', []))}" for x in recent) or "(none yet)"
        variables = {"words": wl, "duration": f"{duration:.1f}", "hero": hero, "hero_text": HERO_TEXT[hero], "world": wdesc, "recent": lay_hist,
                     "title": title or ""}
        ask = "Write the motion plan." + (f"\n\nTHE ART DIRECTOR REVIEWED THE LAST RENDER. Fix these notes in your new plan:\n{notes}" if notes else "")
        if notes and (out_dir / "plan3d.json").exists():  # outlines drawn for the first plan are free to reuse
            try:
                first = Plan3D.model_validate(json.loads((out_dir / "plan3d.json").read_text(encoding="utf-8"))["plan"])
                ask += ("\n\nTHE PLAN HE REVIEWED is below. Keep it: change only the objects, words and screens the notes are about, and return "
                        "the WHOLE plan. The owner's rules stay above any note: the hero is on stage from word 0 and moves through the whole "
                        "short, real pages stay readable on it, no text cards in place of drawings or pages.\n" + first.model_dump_json())
                drawn = sorted({o.draw.strip() for o in first.objects if o.kind == "shape" and o.draw.strip()})
                if drawn:
                    ask += ("\n\nThese shape outlines are ALREADY BUILT: to use one again, copy its `draw` text exactly (a new "
                            "description costs a new drawing; only change the shapes the notes are about):\n- " + "\n- ".join(drawn))
            except (OSError, ValueError, KeyError):
                pass
        t0 = time.monotonic()
        plan = llm.complete(prompt, ask, Plan3D, engine=engine, config=cfg, variables=variables)
        plan = plan.model_copy(update={"hero": hero})
        probs = plan_problems(plan, words, duration)
        log.info("stage3d: plan in %.0fs, %d objects, %d beats, %d problems", time.monotonic() - t0, len(plan.objects), len(plan.beats), len(probs))
        if probs:
            fix = ("Your plan below breaks these rules. Return the WHOLE plan again with every problem fixed and nothing "
                   "else changed.\n\nPROBLEMS:\n- " + "\n- ".join(probs[:40]) + "\n\nYOUR PLAN:\n" + plan.model_dump_json())
            plan = llm.complete(prompt, fix, Plan3D, engine=engine, config=cfg, variables=variables).model_copy(update={"hero": hero})
            probs = plan_problems(plan, words, duration)
            log.info("stage3d: repaired, %d problems left", len(probs))
    finally:
        llm.debug_dir.reset(tok)
    cache.write_text(json.dumps({"key": key, "plan": plan.model_dump(), "problems": probs}, indent=1), encoding="utf-8")
    return plan, probs


# ---------------------------------------------------------------- Qwen-Image: the world's backdrops + surface texture

PLATE_RULE = (", an empty uninhabited place with nobody in it, wide cinematic background plate, atmospheric depth, soft light, "
              "no text, no letters, no numbers, no logos, "
              "no people, no screens, no interface")
TEX_RULE = ", seamless tileable surface texture, flat even light, seen straight on, no text, no objects"


def make_backdrops(cfg, out_dir: Path, world: World3D, log) -> tuple[list[Path], Path | None]:
    """1-3 wide backdrop paintings + an optional surface texture, cached by prompt. On any failure (GPU busy, an LM Studio
    model loaded, worker error) the short goes on with the procedural set only."""
    from pipeline.gpu import require_vram, run_worker

    if world.background == "simple":
        return [], None  # a plain background: nothing to paint
    d = out_dir / "backdrops"
    d.mkdir(parents=True, exist_ok=True)
    items, outs, tex = [], [], None
    for i, b in enumerate(world.backdrops[:3]):
        prompt = b.strip().rstrip(".") + PLATE_RULE
        f = d / f"bd{i}-{hashlib.sha256(prompt.encode()).hexdigest()[:10]}.png"
        outs.append(f)
        if not f.exists():
            items.append({"id": f"bd{i}", "prompt": prompt, "out": str(f), "seed": int(hashlib.sha256(prompt.encode()).hexdigest()[:7], 16),
                          "plate": True, "width": 1664, "height": 928})
    if world.texture.strip():
        prompt = world.texture.strip().rstrip(".") + TEX_RULE
        tex = d / f"tex-{hashlib.sha256(prompt.encode()).hexdigest()[:10]}.png"
        if not tex.exists():
            items.append({"id": "tex", "prompt": prompt, "out": str(tex), "seed": 7, "plate": True, "width": 1024, "height": 1024})
    if items:
        try:
            gpu = cfg.studio.image_gpu if cfg.studio.image_gpu is not None else 1
            require_vram(gpu, cfg.studio.image_min_free_vram_gb, stage="stage3d backdrops", log=log)
            job = d / "_job.json"
            job.write_text(json.dumps({"items": items, "lightning": cfg.studio.lightning, "low_ram": True}), encoding="utf-8")
            t0 = time.monotonic()
            run_worker("qwen", "generate.py", [str(job)], gpu=gpu, stage="stage3d backdrops", log=log, timeout_s=1800)
            log.info("stage3d: Qwen-Image painted %d backdrop picture(s) in %.0fs", len(items), time.monotonic() - t0)
        except Exception as e:  # noqa: BLE001 - the short still renders with the procedural set
            log.warning("stage3d: Qwen-Image backdrops skipped (%s)", str(e).splitlines()[0][:200])
    return [f for f in outs if f.exists()], (tex if tex and tex.exists() else None)


# ---------------------------------------------------------------- objects made for this short -> the project


def _host(url: str) -> str:
    from urllib.parse import urlsplit

    u = urlsplit(url)
    path = u.path.rstrip("/")
    return ((u.hostname or "").removeprefix("www.") + (path if len(path) < 28 else path[:26] + "..."))[:44]


def attach(resolved: dict, made: dict | None, proj: Path, ground: str) -> dict:
    """Outlines, logos, paintings and screenshots into the plan the engine reads; anything missing becomes a labelled
    tile (or, for a window, a card with its address), so the short always renders."""
    made = made or {}
    shapes, pics, screens = made.get("shapes", {}), made.get("pictures", {}), made.get("screens", {})
    odir = proj / "assets" / "obj"
    odir.mkdir(parents=True, exist_ok=True)
    objs = []
    for o in resolved["objects"]:
        o = dict(o)
        k = o["kind"]
        if k == "shape":
            if shapes.get(o["id"]):
                o["svg"] = shapes[o["id"]]
            else:
                o.update(kind="tile", icon=o.get("icon") or "star", label=o["label"] or o["draw"][:22])
        elif k == "logo":
            lg = objects3d.find_logo(o["brand"])
            if lg:
                fg, plate = objects3d.logo_colours(lg["hex"], ground)
                o["logo"] = {"d": lg["d"], "fg": fg, "plate": plate}
                o["label"] = o["label"] or lg["title"][:22]
            else:
                o.update(kind="tile", icon=o.get("icon") or "star", label=(o["label"] or o["brand"])[:22])
        elif k == "picture":
            f = pics.get(o["id"])
            if f:
                shutil.copy2(f, odir / f"{o['id']}.png")
                o["img"] = f"assets/obj/{o['id']}.png"
            else:
                o.update(kind="tile", icon=o.get("icon") or "star", label=o["label"] or o["paint"][:22])
        elif k == "window":
            f = screens.get(f"{o['url'].strip()}|0")
            o["text"] = _host(o["url"])
            if f:
                shutil.copy2(f, odir / f"{o['id']}.png")
                o["img"] = f"assets/obj/{o['id']}.png"
            else:
                o.update(kind="card", icon=o.get("icon") or "link", label=(o["label"] or o["brand"] or "website")[:22])
        objs.append(o)
    scr = []
    for i, s in enumerate(resolved.get("screen") or []):
        s = dict(s)
        if s["show"] == "shot":
            f = screens.get(f"{s['url'].strip()}|{int(resolved.get('hero') == 'phone')}")
            s["text"] = s["text"] or _host(s["url"])
            if f:
                shutil.copy2(f, odir / f"screen{i}.png")
                s["img"] = f"assets/obj/screen{i}.png"
            else:
                s.update(show="icon", icon=s.get("icon") or "link")
        scr.append(s)
    return {**resolved, "objects": objs, "screen": scr}


# ---------------------------------------------------------------- build + render


def accent_for(title: str) -> str:
    """Fallback accent when there is no world: its hue comes from the title."""
    h = int(hashlib.sha256(title.encode()).hexdigest()[:6], 16) / 0xFFFFFF
    r, g, b = colorsys.hls_to_rgb(h, 0.6, 0.85)
    return "#%02x%02x%02x" % (round(r * 255), round(g * 255), round(b * 255))


def build(proj: Path, resolved: dict, words, wav: Path, duration: float, title: str, fps: int = 60, accent: str | None = None,
          world: World3D | None = None, backdrops: list[Path] | None = None, texture: Path | None = None, sound: bool = True,
          log=None, made: dict | None = None, outro_at: float | None = None) -> dict:
    """duration = the whole short; outro_at = when the end card covers the 3D scene (None = no end card)."""
    from pipeline import captionsync, collage, sfx, stage
    from pipeline.tools import find_exe
    from pipeline.fonts import font_face_css

    if proj.exists():
        shutil.rmtree(proj)
    (proj / "compositions").mkdir(parents=True)
    vend = proj / "assets" / "vendor"
    (vend / "three").mkdir(parents=True)
    shutil.copy2(collage.GSAP, vend / "gsap.min.js")
    for dst, src in THREE_FILES.items():
        (vend / "three" / dst).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(THREE / src, vend / "three" / dst)
    for sub in ("postprocessing", "shaders", "math"):  # math: GTAOPass needs SimplexNoise
        shutil.copytree(THREE / "examples" / "jsm" / sub, vend / "three" / "addons" / sub)
    shutil.copytree(ROOT / "assets" / "fonts", proj / "assets" / "fonts")
    shutil.copy2(TEMPLATE / "engine3d.js", proj / "assets" / "engine3d.js")
    resolved = dict(resolved)
    if world:
        world = harmonize_world(world)
        resolved["world"] = world.model_dump(exclude={"backdrops", "texture"})
        resolved["world"]["palette"] = harmonize(world.palette.model_dump(), max(2, len(resolved.get("sections") or [])), simple=world.background == "simple")
    if ENV_DIR.exists():  # realism: the world's photographed light + the surface maps
        mood = env_for(world)
        (proj / "assets" / "env3d").mkdir(parents=True, exist_ok=True)
        hdr = ENV_DIR / "hdri" / f"{ENV_FILES[mood]}.hdr"
        if hdr.exists():
            shutil.copy2(hdr, proj / "assets" / "env3d" / "env.hdr")
            resolved["env_map"] = "assets/env3d/env.hdr"
        surf = ENV_DIR / "surface"
        if surf.exists():
            shutil.copytree(surf, proj / "assets" / "env3d" / "surface", dirs_exist_ok=True)
            resolved["surfaces"] = "assets/env3d/surface/"
    resolved = attach(resolved, made, proj, world.palette.ground if world else "#141417")
    resolved["env"] = sfx.envelope(wav)
    resolved["seed"] = int(hashlib.sha256(title.encode()).hexdigest()[:4], 16) % 7  # each short its own order of shot types
    resolved["backdrops"] = []
    for i, b in enumerate(backdrops or []):
        shutil.copy2(b, proj / "assets" / f"bd{i}.png")
        resolved["backdrops"].append(f"assets/bd{i}.png")
    if texture:
        shutil.copy2(texture, proj / "assets" / "texture.png")
        resolved["texture"] = "assets/texture.png"
    audio = proj / "assets" / "voice.wav"
    shutil.copy2(wav, audio)
    if sound and world:
        try:
            ffmpeg = find_exe("ffmpeg")
            sfx.make(resolved | {"duration": duration}, world.model_dump(), wav, proj / "assets" / "mix.wav", int(hashlib.sha256(title.encode()).hexdigest()[:6], 16), ffmpeg, log)
            audio = proj / "assets" / "mix.wav"
        except Exception as e:  # noqa: BLE001 - the voice alone is still a finished short
            if log:
                log.warning("stage3d: sound effects skipped (%s)", str(e)[:200])
    pal = world.palette if world else None
    acc = pal.accent if pal else (accent or accent_for(title))
    font = world.caption_font if world else "Montserrat"
    on_acc = ink_on(acc)
    root_vars = (f"--accent: {acc}; --on-accent: {on_acc}; --ground: {pal.ground if pal else '#141417'}; --text: {pal.text if pal else '#edebe6'}; "
                 f"--feature: #2a2a30; --ink: #0e0e10; --line: #8a8a94; "
                 f'--font-caption: "{font}", sans-serif; --font-number: "Anton", sans-serif; --font-label: "JetBrains Mono", monospace; '
                 f'--font-display: "{font}", sans-serif')
    common = {"W": "1080", "H": "1920", "DURATION": f"{duration:.3f}", "FPS": str(fps), "TITLE": html.escape(title)}
    plan_json = json.dumps(resolved, separators=(",", ":")).replace("</", "<\\/")
    (proj / "index.html").write_text(collage.fill(TEMPLATE / "index.html", common | {
        "PLAN_JSON": plan_json, "FONTS_CSS": font_face_css(list(dict.fromkeys([*FONTS, font]))), "ROOT_VARS": root_vars,
        "AUDIO": f"assets/{audio.name}", "OUTRO": _outro_host(outro_at, duration)}), encoding="utf-8")
    if outro_at is not None:
        light = mode_of(pal.ground) == "light" if pal else False
        shutil.copy2(ROOT / "assets" / "brand" / ("alfa_analytics_logo.svg" if light else "alfa_analytics_logo_light.svg"), proj / "assets" / "brand-logo.svg")
        (proj / "compositions" / "outro.html").write_text(collage.fill(TEMPLATE / "outro.html", common | {
            "LINE": html.escape(OUTRO_LINE.rstrip(".")).replace("Follow Alfa Analytics", "Follow&nbsp;Alfa&nbsp;Analytics")}), encoding="utf-8")
    from pipeline.studio_render import TEMPLATES
    cw = [w for w in words if w.start < (duration if outro_at is None else outro_at)]  # the end card shows its own line
    cw, _snapped = captionsync.snap_words(wav, cw)
    groups = stage.top_groups(cw, duration if outro_at is None else outro_at + 0.3)
    cap = collage.fill(TEMPLATES / "captions_top.html", common | {"GROUPS": stage.top_captions_html(groups, cw),
                                                                  "CAP_CLASS": f"legible hl-{world.highlight}" if world else "legible"})
    (proj / "compositions" / "captions.html").write_text(cap, encoding="utf-8")
    (proj / "plan3d.resolved.json").write_text(json.dumps(resolved, indent=1), encoding="utf-8")
    if world and world.objects == "flat":
        phone_fit(proj)
    return captionsync.check(wav, cw, groups)


# OWNER 2026-12-31 ("make the 2d videos phone fit as well"): the box of the other phone-fit videos (pipeline/vertical.py):
# a tall phone cuts ~9% off each side, and the apps lay their buttons over the right of the lower half.
PHONE_CENTRE_Y = 720.0  # the stage shrinks towards here (above the middle: the bottom belongs to the apps)
PHONE_TEXT = 0.84  # captions + end card: their widest line (TOP_WIDTH 920 px) stays inside the middle 80%
_RENDER_CALL = "composer.render();"
_PHONE_HOOK = """if (window.__plan3d.safe) { const q = window.__plan3d.safe, z = 1 / q.scale; // phone-fit: the finished frame seen from further back
    camera.setViewOffset(1080, 1920, q.x * (1 - z), q.y * (1 - z), 1080 * z, 1920 * z); }
  composer.render(); if (window.__plan3d.safe) camera.clearViewOffset(); // the layout above always measures the full frame"""


def phone_fit(proj: Path) -> bool:
    """A 2D cut-out project drawn inside the phone-safe box, on the same full-size ground (no edge to see). Changes only how
    the frame is shown, never the layout or the timing. Works on a project built before this existed; False = done already."""
    from pipeline.vertical import SAFE_ORIGIN, SAFE_SCALE

    idx, eng = proj / "index.html", proj / "assets" / "engine3d.js"
    page, js = idx.read_text(encoding="utf-8"), eng.read_text(encoding="utf-8")
    if "window.__plan3d.safe = " in page:
        return False
    if "window.__plan3d.safe" not in js:
        if js.count(_RENDER_CALL) != 1:
            raise ValueError("this project's engine cannot be made phone-fit")
        eng.write_text(js.replace(_RENDER_CALL, _PHONE_HOOK), encoding="utf-8")
    x = float(SAFE_ORIGIN.split("%")[0]) / 100 * 1080
    shift = (x - 540) * (1 - SAFE_SCALE)  # the captions sit over the middle of the shrunk stage
    m = re.search(r"window\.__plan3d = .*;\n", page)
    page = page[: m.end()] + f"      window.__plan3d.safe = {{scale: {SAFE_SCALE}, x: {x:g}, y: {PHONE_CENTRE_Y:g}}};\n" + page[m.end():]
    css = f"transform: translateX({shift:.1f}px) scale({PHONE_TEXT}); transform-origin: 50% 380px"
    page = re.sub(r'(<div id="captions"[^>]*style="[^"]*)"', rf'\1; {css}"', page, count=1)
    idx.write_text(page, encoding="utf-8")
    card = proj / "compositions" / "outro.html"
    if card.exists():  # its ground stays full size, only the logo and the line shrink
        card.write_text(card.read_text(encoding="utf-8").replace("#logo { width: 720px;", f"#logo {{ width: {720 * PHONE_TEXT:.0f}px;")
                        .replace("font-size: 74px;", f"font-size: {74 * PHONE_TEXT:.0f}px;").replace("max-width: 940px;", f"max-width: {940 * PHONE_TEXT:.0f}px;"), encoding="utf-8")  # fmt: skip
    return True


def _outro_host(at: float | None, duration: float) -> str:
    if at is None:
        return ""
    return (f'<div id="outro" data-composition-id="outro" data-composition-src="compositions/outro.html" data-start="{at:.3f}" '
            f'data-duration="{duration - at:.3f}" data-track-index="7" data-track-kind="graphics" data-width="1080" data-height="1920" style="z-index: 900"></div>')


def render(proj: Path, out: Path, fps: int = 60, quality: str = "delivery", timeout: int = 1800) -> Path:
    from pipeline.doctor import hyperframes_bin

    out = out.resolve()  # the render runs inside the project folder
    tmp = out.with_suffix(".part.mp4")
    tmp.unlink(missing_ok=True)
    out.parent.mkdir(parents=True, exist_ok=True)
    cmd = [hyperframes_bin(), "render", "--quality", quality, "--fps", str(fps), "--output", str(tmp)]
    r = subprocess.run(cmd, cwd=str(proj), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
    (proj / "render.log").write_text((r.stdout or "") + "\n" + (r.stderr or ""), encoding="utf-8")
    if r.returncode != 0 or not tmp.exists():
        raise PipelineError(ErrorCode.STAGE_FAILED, f"hyperframes render failed (see {proj / 'render.log'})", stage="stage3d")
    tmp.replace(out)
    return out


# ---------------------------------------------------------------- review: Claude looks at one frame per part


def review_frames(mp4: Path, resolved: dict, words, out_dir: Path) -> list[tuple[Path, str]]:
    from pipeline.tools import find_exe

    dur = resolved["duration"]
    marks = [0.0, *[s["t"] for s in resolved["sections"]], *([resolved["recap"]] if resolved.get("recap") is not None else []), dur]
    times = []
    for a, b in zip(marks, marks[1:]):
        if b - a > 1.2:
            times.append(round(a + (b - a) * 0.6, 2))
    times = times[:9]
    out_dir.mkdir(parents=True, exist_ok=True)
    ffmpeg, frames = find_exe("ffmpeg"), []
    for i, t in enumerate(times):
        f = out_dir / f"f{i:02d}.jpg"
        subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{t}", "-i", str(mp4), "-frames:v", "1", "-vf", "scale=540:-1", "-q:v", "3", str(f)])
        said = " ".join(w.word for w in words if t - 1.6 <= w.start <= t + 0.4)
        if f.exists():
            frames.append((f, f"frame {i + 1} at {t:.1f}s: \"{said}\""))
    return frames


def review(cfg, out_dir: Path, mp4: Path, resolved: dict, words, log, engine: str | None = None) -> Review3D | None:
    from pipeline import llm

    frames = review_frames(mp4, resolved, words, out_dir / "review")
    if not frames:
        return None
    engine = engine or llm.engine_for(cfg, "design")
    tok = llm.debug_dir.set(out_dir / "llm")
    try:
        rv = llm.complete(ROOT / "pipeline" / "prompts" / "stage3d_review.md", "Review the frames.", Review3D, engine=engine, config=cfg,
                          variables={"frames": "\n".join(d for _f, d in frames)}, images=[f for f, _d in frames])
    finally:
        llm.debug_dir.reset(tok)
    (out_dir / "review.json").write_text(rv.model_dump_json(indent=1), encoding="utf-8")
    log.info("stage3d: review scores %s (mean %.1f), %d problems", rv.scores, sum(rv.scores) / max(1, len(rv.scores)), len(rv.problems))
    return rv


# ---------------------------------------------------------------- one short, end to end (used by the CLI and stage 07/08)


def make_short(cfg, run_dir: Path, script, wt, wav: Path, proj: Path, log, fps: int | None = None, do_render: bool = True,
               mp4: Path | None = None) -> dict:
    spoken = list(wt.words)
    words, duration, outro_at, total = timing(script, spoken)
    out_dir = run_dir / "studio3d" / script.short_id
    fps = fps or cfg.video.fps
    t0 = time.monotonic()
    world = make_world(cfg, out_dir, script.title, script_text(script), log)
    with ThreadPoolExecutor(max_workers=1) as ex:  # Qwen paints the backdrops while Claude writes the plan
        fb = ex.submit(contextvars.copy_context().run, make_backdrops, cfg, out_dir, world, log)
        plan, probs = make_plan(cfg, out_dir, words, duration, log, world=world, title=script.title)
        plan, dropped = sanitize(plan, words, duration)
        made = objects3d.make_all(cfg, out_dir, plan, world, log)
        bds, tex = fb.result()
    resolved = resolve(plan, words, duration)
    sync = build(proj, resolved, spoken, wav, total, script.title, fps=fps, world=world, backdrops=bds, texture=tex, log=log, made=made, outro_at=outro_at)
    info = {"world": world, "plan": plan, "problems": probs, "dropped": dropped, "caption_sync": sync, "duration": total,
            "backdrops": len(bds), "texture": bool(tex), "seconds": round(time.monotonic() - t0, 1),
            "made": {k: len(v) for k, v in made.items()}}
    if do_render:
        mp4 = mp4 or (run_dir / "out" / f"{script.short_id}.3d.mp4")
        render(proj, mp4, fps=fps)
        rounds = min(2, getattr(cfg.studio, "review_rounds", 1))
        for rnd in range(rounds):
            rv = review(cfg, out_dir, mp4, resolved, words, log)
            if rv is None or (min(rv.scores, default=5) >= 4 and not rv.plan_notes.strip()):
                break
            plan, probs = make_plan(cfg, out_dir, words, duration, log, world=world, notes=rv.plan_notes or "; ".join(rv.problems), title=script.title)
            plan, dropped = sanitize(plan, words, duration)
            made = objects3d.make_all(cfg, out_dir, plan, world, log)
            resolved = resolve(plan, words, duration)
            build(proj, resolved, spoken, wav, total, script.title, fps=fps, world=world, backdrops=bds, texture=tex, log=log, made=made, outro_at=outro_at)
            render(proj, mp4, fps=fps)
            info["review_round"] = rnd + 1
        info["mp4"] = mp4
    remember(world, script.title, plan)
    return info


def _mean(rv) -> float:
    return sum(rv.scores) / max(1, len(rv.scores))


def improve(cfg, run_dir: Path, script, wt, wav: Path, proj: Path, mp4: Path, log, rerender, undo=None) -> int:
    """Stage 08's review for a 3D short: Claude scores the rendered frames; a weak render is re-planned with the notes,
    rebuilt (world + backdrops come from their caches) and rendered again by `rerender()`. Returns the rounds used."""
    spoken = list(wt.words)
    words, duration, outro_at, total = timing(script, spoken)
    out_dir = run_dir / "studio3d" / script.short_id
    world = make_world(cfg, out_dir, script.title, script_text(script), log)
    resolved = json.loads((proj / "plan3d.resolved.json").read_text(encoding="utf-8"))
    used = 0
    rv = review(cfg, out_dir, mp4, resolved, words, log) if cfg.studio.review_rounds > 0 else None
    for _ in range(min(2, cfg.studio.review_rounds)):
        if rv is None or (min(rv.scores, default=5) >= 4 and not rv.plan_notes.strip()):
            break
        best = out_dir / "before_fix"
        shutil.rmtree(best, ignore_errors=True)
        shutil.copytree(proj, best / "project")
        shutil.copy2(mp4, best / "short.mp4")
        bds, tex = make_backdrops(cfg, out_dir, world, log)
        plan, _p = make_plan(cfg, out_dir, words, duration, log, world=world, notes=rv.plan_notes or "; ".join(rv.problems), title=script.title)
        plan, _d = sanitize(plan, words, duration)
        made = objects3d.make_all(cfg, out_dir, plan, world, log)
        resolved = resolve(plan, words, duration)
        build(proj, resolved, spoken, wav, total, script.title, fps=cfg.video.fps, world=world, backdrops=bds, texture=tex, log=log, made=made, outro_at=outro_at)
        rerender()
        used += 1
        after = review(cfg, out_dir, mp4, resolved, words, log)
        if after is not None and _mean(after) < _mean(rv):  # OWNER 2026-12-30: a fix round once made a good short worse
            log.warning("stage3d: the fix round scored lower (%.1f, was %.1f): the version before it stays", _mean(after), _mean(rv))
            shutil.rmtree(proj)
            shutil.move(str(best / "project"), str(proj))
            shutil.copy2(best / "short.mp4", mp4)
            if (out_dir / "plan3d.review.json").exists():
                (out_dir / "plan3d.review.json").replace(out_dir / "plan3d.rejected.json")
            if undo:
                undo()
            break
        remember(world, script.title, plan)
        rv = after
    return used
