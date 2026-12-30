"""Studio S3 + S4: make the scene graph's assets, then composite and animate it as a HyperFrames project.

Assets: every cutout/illustration layer is looked up in the library (pipeline/library.py); missing ones are
generated one element at a time (workers/image/generate.py: FLUX.1 schnell -> BiRefNet), then the theme's photo
treatment and a paper edge are applied for this short (workers/image/treat.py). Line art comes from the scene graph
as SVG paths. Text is tiny labels, one big number, or the quote.

Layout: each template has slots for its objects in the 1080x1920 frame (subject area y 318-1200, captions
1500-1720, the bottom band); a layer's `placement` overrides its slot. The same table is described to Claude at S2 (LAYOUT_BRIEF) so
its line art is drawn around the objects, not through them.

Depth (2.5D): every scene has a slow camera push; layers drift by depth (paper < frame < lines < objects < foreground),
cut-outs turn very slightly in perspective, and nearer objects cast deeper shadows. Calm by design.
Everything visual reads CSS variables from theme.json.
"""

from __future__ import annotations

import html
import json
import re
import shutil
import subprocess
from pathlib import Path

from pipeline import ROOT, collage, library, stage
from pipeline.gpu import free_vram_gb, run_worker
from pipeline.motifs import motif_path
from pipeline.motion import motion_js
from pipeline.schemas import Theme, WordTimings
from pipeline.schemas.studio import SceneGraph, StoryScene
from pipeline.theme import theme_css

TEMPLATES = ROOT / "compositions" / "templates" / "studio"
W, H = 1080, 1920
OVERLAP = 0.35  # seconds each scene starts before its beat, so its transition plays over the previous one
LANDED_BY = 0.8  # scene 1 layers due before this are already on screen at frame 0 (the thumbnail)

# template -> motif box (cx, cy, size) or None, object slots [(cx, cy, size)], how a text layer is shown
LAYOUTS: dict[str, dict] = {
    "hero": {"motif": (540, 780, 780), "slots": [(540, 780, 660), (830, 1020, 340), (250, 1020, 320)], "text": "label"},
    "big-number": {"motif": (540, 930, 560), "slots": [(540, 930, 500), (840, 1050, 300), (240, 1050, 300)], "text": "number"},
    "split-compare": {"motif": None, "slots": [(290, 800, 470), (790, 800, 470)], "text": "label", "divider": True},
    "sequence": {"motif": None, "slots": [(205, 800, 330), (540, 800, 330), (875, 800, 330), (540, 1060, 260)], "text": "label"},
    "zoom-detail": {"motif": (540, 780, 800), "slots": [(540, 780, 1040)], "text": "label", "clip": True},
    "object-presented": {"motif": (540, 660, 540), "slots": [(540, 650, 450), (800, 760, 280), (600, 1000, 470)], "text": "label"},
    "multiply-grid": {"motif": None, "slots": [(540, 790, 270)], "text": "label", "grid": True},
    "diagram": {"motif": None, "slots": [(300, 760, 380), (790, 860, 320), (540, 1080, 240)], "text": "label"},
    "labelled-grid": {"motif": None, "slots": [(310, 610, 320), (770, 610, 320), (310, 960, 320), (770, 960, 320), (540, 785, 300)], "text": "label"},
    "quote": {"motif": None, "slots": [(540, 1060, 260)], "text": "quote"},
}
PLACEMENTS = {"center": (540, 790, 640), "left": (290, 820, 470), "right": (790, 820, 470), "top": (540, 560, 420),
              "bottom": (540, 1040, 420), "foreground": (540, 920, 700), "background": (540, 720, 820)}  # fmt: skip
DEPTH = {"photo": 0.2, "motif": 0.35, "svg": 0.55, "text": 0.15, "cutout": 1.0, "illustration": 0.9, "clip": 1.0}
DEPTH_BY_PLACEMENT = {"foreground": 1.4, "background": 0.6}
# 3D stage (studio.depth: 3d): every layer stands at a z depth inside one perspective; the camera dollies and turns
# through them, so near and far layers really move against each other. Each layer is scaled back by (P - z) / P
# around the perspective origin, so at rest the frame matches the 2D layout exactly.
PERSPECTIVE = 1500
P_ORIGIN = (540, 883)
Z_BY_TYPE = {"photo": -320, "motif": -200, "svg": -90, "text": 70, "cutout": 90, "illustration": 60, "clip": 90}
Z_BY_PLACEMENT = {"foreground": 230, "background": -40}


def asset_name(key: str, variant: str | None) -> str:
    return f"{key}__{library.slug(variant or 'base')}.png"


def layout_brief() -> str:
    """The layout table in words, for the storyboard prompt (so SVG line art avoids the objects)."""
    out = []
    for name, lay in LAYOUTS.items():
        parts = []
        if lay.get("motif"):
            cx, cy, s = lay["motif"]
            parts.append(f"frame shape x {cx - s // 2}-{cx + s // 2}, y {cy - s // 2}-{cy + s // 2}")
        slots = "; ".join(f"object {i + 1} x {cx - s // 2}-{cx + s // 2}, y {cy - s // 2}-{cy + s // 2}" for i, (cx, cy, s) in enumerate(lay["slots"]))
        parts.append(slots)
        if lay["text"] == "number":
            parts.append("big number y 360-580")
        if lay["text"] == "quote":
            parts.append("quote text y 500-950")
        out.append(f"- {name}: " + "; ".join(parts))
    return "\n".join(out)


INNER = 0.76  # share of a slot a trimmed cut-out actually covers (a panel over a scene picture covers all of it)
SAFE_X = (50, 1030)
GAP = 28  # between two objects (panels), always
LABEL_ROOM = 56  # under an object for its label
# objects live between the top text (headline bar / big number / quote) and the caption band at the bottom
TOP_BY_TEXT = {"label": 455, "number": 600, "quote": 980}
PHOTO_PANEL_TOP = 980  # over a scene picture, panels go in the lower zone: the picture's subject sits high (y 445-970)
CAPTION_TOP = 1490  # captions sit in the bottom band, y ~1500-1720 (captions.html: bottom 200px)


def _cover(s: StoryScene) -> float:
    return 1.0 if any(ly.type == "photo" for ly in s.layers) else INNER


def object_boxes(s: StoryScene) -> list[tuple[float, float, float, float]]:
    """The area each object really covers (a panel: its whole box; a cut-out: its trimmed middle)."""
    c = _cover(s) / 2
    return [(cx - size * c, cy - size * c, cx + size * c, cy + size * c) for cx, cy, size in object_slots(s).values()]


def object_slots(s: StoryScene) -> dict[str, tuple[float, float, float]]:
    """Where each object of a scene goes. Owner 2026-11-15: "make sure no images are overlapping". Start from the
    template slots, then fit them strictly: objects at about the same height form a row, a row is laid out side by side
    with a fixed gap (shrunk to fit the frame), rows are stacked with room for their labels, and everything stays
    between the scene's top text and the caption band. Nothing touches anything. Only explicit foreground/background
    placements overlap (on purpose); multiply-grid and zoom-detail have their own fixed geometry."""
    lay = LAYOUTS[s.template]
    slots, i = {}, 0
    for ly in s.layers:
        if ly.type in ("cutout", "illustration", "clip"):
            slots[ly.id] = _slot(ly, lay, i)
            i += 1
    if lay.get("grid") or lay.get("clip"):
        return slots
    layered = {ly.id for ly in s.layers if ly.placement in ("foreground", "background")}
    ids = [k for k in slots if k not in layered]
    if not ids:
        return slots
    cov = _cover(s)
    if cov == 1.0 and len(ids) == 1:  # a lone panel over a scene picture is shown larger
        cx, cy, sz = slots[ids[0]]
        slots[ids[0]] = (cx, cy, min(sz * 1.18, 780))
    has_label = any(ly.label for ly in s.layers)
    lab = LABEL_ROOM if has_label else 0
    top, bottom = TOP_BY_TEXT.get(lay["text"], 455), CAPTION_TOP
    if cov == 1.0:  # panels over a scene picture never cover its subject (S5, s04: the panel hid the attacker)
        top = max(top, PHOTO_PANEL_TOP)
    room_w = SAFE_X[1] - SAFE_X[0]
    # rows: objects whose centres are closer than half an object vertically
    rows: list[list[str]] = []
    for k in sorted(ids, key=lambda k: slots[k][1]):
        for r in rows:
            if abs(slots[r[0]][1] - slots[k][1]) < max(slots[r[0]][2], slots[k][2]) * cov / 2:
                r.append(k)
                break
        else:
            rows.append([k])
    # each row side by side, in its original left-to-right order, with GAP between, inside the frame
    for r in rows:
        r.sort(key=lambda k: slots[k][0])
        widths = [slots[k][2] * cov for k in r]
        clash = any(slots[r[j]][0] + widths[j] / 2 + GAP > slots[r[j + 1]][0] - widths[j + 1] / 2 for j in range(len(r) - 1))
        total = sum(widths) + GAP * (len(r) - 1)
        if clash or total > room_w:
            f = min(1.0, (room_w - GAP * (len(r) - 1)) / sum(widths))  # only the objects shrink, the gaps stay
            widths = [w * f for w in widths]
            total = sum(widths) + GAP * (len(r) - 1)
            centre = sum(slots[k][0] for k in r) / len(r)
            x = min(max(centre - total / 2, SAFE_X[0]), SAFE_X[1] - total)
            for k, w in zip(r, widths):
                slots[k] = (x + w / 2, slots[k][1], w / cov)
                x += w + GAP
    # rows stacked top to bottom with room for labels; the stack fits between the top text and the captions
    def heights() -> list[float]:
        return [max(slots[k][2] * cov for k in r) + lab for r in rows]

    span = sum(heights()) + GAP * (len(rows) - 1)
    if span > bottom - top:  # too tall: shrink everything (around each object's centre)
        f = (bottom - top - GAP * (len(rows) - 1) - lab * len(rows)) / max(1.0, span - GAP * (len(rows) - 1) - lab * len(rows))
        for k in ids:
            cx, cy, sz = slots[k]
            slots[k] = (cx, cy, sz * max(0.3, f))
    y = top
    hs = heights()
    for r, h in zip(rows, hs):
        want = sum(slots[k][1] for k in r) / len(r)
        body = h - lab
        cy = min(max(want, y + body / 2), bottom - (sum(hs[rows.index(r) + 1 :]) + GAP * (len(rows) - 1 - rows.index(r))) - h + body / 2)
        cy = max(cy, y + body / 2)
        for k in r:
            cx, _, sz = slots[k]
            half = sz * cov / 2
            slots[k] = (min(max(cx, SAFE_X[0] + half), SAFE_X[1] - half) if 2 * half < room_w else W / 2, cy, sz)
        y = cy + body / 2 + lab + GAP
    return slots


def _slot(ly, lay: dict, i: int) -> tuple[float, float, float]:
    if ly.placement in PLACEMENTS:
        return PLACEMENTS[ly.placement]
    if ly.placement == "inside-frame" and lay.get("motif"):
        mx, my, ms = lay["motif"]
        return mx, my, ms * 0.84
    slots = lay["slots"]
    return slots[min(i, len(slots) - 1)]


# ---------------------------------------------------------------- assets


def needed_assets(scenes: list[StoryScene]) -> list[dict]:
    seen, out = set(), []
    for s in scenes:
        for ly in s.layers:
            if ly.type in ("photo", "cutout", "illustration") and ly.consistency_key and ly.asset_query:
                k = (ly.consistency_key, library.vkey(ly.variant, ly.asset_query))
                if k not in seen:
                    seen.add(k)
                    out.append({"key": ly.consistency_key, "variant": ly.variant, "query": ly.asset_query, "kind": ly.type})
    return out


VARIANT_STRENGTH = 0.95  # img2img from the anchor: 0.9-0.97 changes the state (opened, emptied) but keeps colour, material, framing;
# at 0.92 the S5 review could not see the change (a folder "opened" still looked closed)


GLOBAL_CHANGE = {"lit", "unlit", "dark", "darkened", "night", "glowing", "glow", "dim", "dimmed", "bright", "blackout", "shadow",
                 "shadowed", "silhouette", "burning", "burnt", "burned", "charred", "flooded", "frozen", "snow", "wet"}


def variant_strength(anchor_query: str, variant_query: str) -> float:
    """How far a variant may move from its anchor picture. A small change of description (a mark, a slightly
    different angle) stays close; a big one (lit -> dark, whole -> broken) needs strength 1.0: the anchor's own
    noise with the new description, because img2img keeps the old light and state (S5: houses stayed lit)."""
    a, b = set(library.tags(anchor_query)), set(library.tags(variant_query))
    if (a ^ b) & GLOBAL_CHANGE:  # light and darkness change every pixel: img2img would keep the old light
        return 1.0
    j = len(a & b) / max(1, len(a | b))
    return 0.9 if j >= 0.7 else VARIANT_STRENGTH if j >= 0.55 else 1.0


ENGINE = {"flux": ("image", "flux.1-schnell-fp8 + birefnet"), "qwen": ("qwen", "qwen-image q6_k gguf (3d render)")}
PHOTO_SIZE = (928, 1664)  # Qwen-Image's native 9:16 size; shown at 1080x1920+ with a camera move


_HUES = [(15, "red"), (35, "orange"), (50, "amber"), (65, "yellow"), (85, "olive"), (150, "green"), (185, "teal"), (205, "cyan"),
         (245, "blue"), (275, "indigo"), (300, "violet"), (330, "magenta"), (350, "pink"), (361, "red")]


def colour_name(hexv: str) -> str:
    """'#d8404f' -> 'vivid red': words an image model understands, from hue, saturation and lightness."""
    import colorsys

    r, g, b = (int(hexv[i : i + 2], 16) / 255 for i in (1, 3, 5))
    h, lum, sat = colorsys.rgb_to_hls(r, g, b)
    if sat < 0.12 or (max(r, g, b) - min(r, g, b)) < 0.06:
        base = "near-black" if lum < 0.12 else "charcoal grey" if lum < 0.3 else "grey" if lum < 0.65 else "off-white" if lum < 0.93 else "white"
        tint = next(name for top, name in _HUES if h * 360 < top) if max(r, g, b) - min(r, g, b) > 0.02 else ""
        return f"{base} with a slight {tint} tint" if tint and base not in ("white",) else base
    hue = next(name for top, name in _HUES if h * 360 < top)
    tone = "very dark" if lum < 0.18 else "dark" if lum < 0.35 else "pale" if lum > 0.8 else "light" if lum > 0.65 else ""
    chroma = "muted" if sat < 0.35 else "vivid" if sat > 0.7 and 0.35 <= lum <= 0.65 else ""
    return " ".join(w for w in (tone, chroma, hue) if w)


def render_look(theme: Theme) -> str:
    """The ONE look every scene picture of a short shares: the theme's palette as colour names, and its mood."""
    p = theme.palette
    # no accent here: asked to put "the accent on the key object", Qwen invented a red box/figure/tower in nearly every
    # scene (S5, s01 3D, 2026-11-14). The accent lives in the drawings and captions, which the theme controls exactly.
    return (f"Restrained colour palette for the whole image: {colour_name(p.bg_dark)} and {colour_name(p.feature)} for the shadows "
            f"and large areas, {colour_name(p.line)} for mid-tones and details, {colour_name(p.bg_light)} for highlights; harmonious, "
            f"low-saturation colour throughout. Lighting and atmosphere: {', '.join(theme.mood)}.")  # fmt: skip


def embed(texts: list[str], images: list[str], work: Path, gpu: int, log, worker: str = "image") -> dict:
    """CLIP vectors for descriptions and library images (workers/image/embed.py)."""
    job = work / "embed_job.json"
    res = work / "embed_out.json"
    job.write_text(json.dumps({"texts": texts, "images": images, "out": str(res)}), encoding="utf-8")
    run_worker(worker, "embed.py", [str(job)], gpu=gpu, stage="studio S3", log=log, timeout_s=1200)
    return json.loads(res.read_text(encoding="utf-8"))


def search_library(anchors: list[dict], work: Path, gpu: int, log, exclude_keys: set[str], engine: str = "flux", look: str = "",
                   pstyle: str = "2d", reuse_text: float = library.REUSE_TEXT, any_style: bool = False) -> dict[int, dict]:  # fmt: skip
    """Library search by meaning for each key's anchor -> {index in anchors: entry}. Also embeds any library file
    that has no vectors yet (new assets from earlier runs), so the index stays complete."""
    entries = library.load_index()
    emb = library.load_embeddings()
    todo = [e for e in entries if e["file"] not in emb and (library.LIB / e["file"]).exists()]
    if not anchors and not todo:
        return {}
    if not entries and not todo:
        return {}
    out = embed([a["query"] for a in anchors] + [e["query"] for e in todo], [str(library.LIB / e["file"]) for e in todo], work, gpu, log,
                worker=ENGINE[engine][0])
    qv, tv = out["texts"][: len(anchors)], out["texts"][len(anchors) :]
    for e, t, i in zip(todo, tv, out["images"]):
        emb[e["file"]] = {"q": [round(x, 5) for x in t], "img": [round(x, 5) for x in i]}
    library.save_embeddings(emb)
    hits = {}
    for k, (a, v) in enumerate(zip(anchors, qv)):
        style = None if any_style else library.style_of(a["kind"], engine, look if a["kind"] == "photo" else "", pstyle)
        e, t, i = library.best_match(v, a["kind"], emb, exclude_keys - {a["key"]}, style=style, reuse_text=reuse_text)  # never another object of this short
        log.info("library search %s: best text %.3f image %.3f -> %s", a["key"], t, i, f"reuse {e['file']}" if e else "generate")
        if e:
            hits[k] = e
    return hits


def make_assets(needed: list[dict], work: Path, log, *, gpu: int | None = None, timeout_s: int = 3600, search: bool = True,
                min_free_gb: float = 14, engine: str = "flux", look: str = "", lightning: bool = False, multi_gpu: bool = True, pstyle: str = "2d",
                guardrails: str = "", reuse_text: float = library.REUSE_TEXT, any_style: bool = False) -> dict:  # fmt: skip
    """Library first; generate the rest in one worker run. Returns {(key, variant-slug): library entry}.

    Per consistency key, the first variant in scene order is the anchor: found exactly, found by meaning (CLIP), or
    generated from text. The key's other variants reuse the anchor when the description is the same, otherwise they
    are generated FROM the anchor image (img2img), so a recurring object keeps its look."""
    found: dict = {}
    anchors: dict[str, dict] = {}
    for n in needed:
        anchors.setdefault(n["key"], n)
        e = library.find(n["key"], n["variant"], n["query"], style=library.style_of(n["kind"], engine, look if n["kind"] == "photo" else "", pstyle))
        if e:
            found[(n["key"], library.vkey(n["variant"], n["query"]))] = e
    if gpu is None:  # the card with the most free memory (shared with LM Studio / llama-server)
        gpu = max((0, 1), key=lambda i: free_vram_gb(i) or 0)
    work.mkdir(parents=True, exist_ok=True)
    k_of = lambda n: (n["key"], library.vkey(n["variant"], n["query"]))  # noqa: E731
    open_anchors = [a for a in anchors.values() if k_of(a) not in found]
    if search and (open_anchors or library.load_index()):
        try:
            hits = search_library(open_anchors, work, gpu, log, exclude_keys=set(anchors), engine=engine, look=look, pstyle=pstyle,
                                  reuse_text=reuse_text, any_style=any_style)  # fmt: skip
        except Exception as e:  # search is an optimisation: never block a render on it
            log.warning("library search skipped: %s", e)
            hits = {}
        for i, e in hits.items():
            found[k_of(open_anchors[i])] = e
    todo, items, same = [], [], []
    for n in needed:
        k = k_of(n)
        if k in found:
            continue
        a = anchors[n["key"]]
        if n is not a and library._norm_query(n["query"]) == library._norm_query(a["query"]):
            same.append(n)  # same description: the same picture (the scene adds the change with line art)
            continue
        todo.append(n)
    reused = sum(1 for n in needed if k_of(n) in found) + len(same)
    log.info("assets: %d needed, %d from the library or the same picture, %d to generate", len(needed), reused, len(todo))
    if not todo:
        return _alias(found, same, anchors, k_of)
    free = free_vram_gb(gpu) or 0
    if free < min_free_gb:  # keep what the library has; the caller draws the missing pictures instead
        log.warning("GPU %d has %.1f GB free; image generation needs ~%.0f GB: %d picture(s) not generated", gpu, free, min_free_gb, len(todo))
        return _alias(found, same, anchors, k_of)
    for n in todo:
        out = library.path_for(n["key"], n["variant"], n["query"])
        n["out"] = out
        out.parent.mkdir(parents=True, exist_ok=True)
        subject = n.get("claude_prompt") or n["query"]  # S2b: Claude's prompt for this picture, else the storyboard brief
        n["prompt"] = library.image_prompt(n["kind"], subject, engine, look=look if n["kind"] == "photo" else "", pstyle=pstyle)
        if lightning and guardrails:  # Lightning has no negative prompt: the guardrails ride at the END of the positive prompt
            n["prompt"] = n["prompt"].rstrip() + " " + guardrails.strip()
        n["seed"] = library.seed_for(n["key"], library.rejections(n["query"]))
        item = {"id": f"{n['key']}/{library.vkey(n['variant'], n['query'])}", "prompt": n["prompt"], "prompt_clip": library.clip_prompt(n["query"]),
                "out": str(out), "seed": n["seed"], "key": library.key_colour(n["query"])}  # fmt: skip
        if n["kind"] == "photo":  # a full-screen scene: native 9:16, no cut-out
            item |= {"plate": True, "width": PHOTO_SIZE[0], "height": PHOTO_SIZE[1]}
            if not lightning:  # Lightning (CFG 1.0) has no negative prompt at all: none is sent, so nothing can mis-configure the worker
                item["negative"] = library.photo_negatives(n["query"], pstyle)
        a = anchors[n["key"]]
        if n is not a and library.rejections(n["query"]) == 0 and engine == "flux":  # img2img variants: FLUX worker only  # a rejected variant starts fresh: its anchor may carry the flaw
            if k_of(a) in found:
                item["init"] = str(library.raw_for(found[k_of(a)]))
            elif a in todo:  # the anchor is generated earlier in this same job
                item["init"] = str(a["out"]) + ".raw.png"
            if "init" in item:
                item["strength"] = variant_strength(a["query"], n["query"])
                n["made_from"] = a["key"] + "/" + library.slug(a["variant"] or "base")
        items.append(item)
    head = {"min_alpha": 0.03, "max_alpha": 0.95, "min_px": 560, "retries": 3, "lightning": lightning}
    (work / "image_job.json").write_text(json.dumps({"items": items, **head}, indent=1), encoding="utf-8")  # the whole batch
    # both cards (owner, 2026-11-14): one worker process per GPU, each sees only its own card (CUDA_VISIBLE_DEVICES), so
    # there is no CUDA conflict; a second card joins only if it has the free memory (GPU 0 is shared with LM Studio).
    # FLUX img2img variants depend on anchors made earlier in the same job, so those batches stay on one card.
    gpus = [gpu]
    if multi_gpu and len(items) > 1 and not any("init" in it for it in items):
        gpus += [i for i in (0, 1) if i != gpu and (free_vram_gb(i) or 0) >= min_free_gb]
    shards = {g: items[k :: len(gpus)] for k, g in enumerate(gpus)}
    log.info("images: %d picture(s) on GPU %s", len(items), " + ".join(f"{g} ({len(v)})" for g, v in shards.items()))

    def one(g: int, its: list) -> list[str]:
        job = work / f"image_job_gpu{g}.json"
        job.write_text(json.dumps({"items": its, **head}, indent=1), encoding="utf-8")
        return run_worker(ENGINE[engine][0], "generate.py", [str(job)], gpu=g, stage="studio S3", log=log, timeout_s=timeout_s)

    import contextvars
    from concurrent.futures import ThreadPoolExecutor

    lines: list[str] = []
    with ThreadPoolExecutor(max_workers=len(gpus)) as ex:
        futs = {g: ex.submit(contextvars.copy_context().run, one, g, its) for g, its in shards.items() if its}
        for g, f in futs.items():
            try:
                lines += f.result()
            except Exception as e:  # e.g. Windows blocked a DLL: keep what the other card and the library made; the caller draws the rest
                log.warning("image worker on GPU %d failed (%s); its %d picture(s) not generated", g, str(e).splitlines()[0][:200], len(shards[g]))
    results = {}
    for ln in lines:
        if ln.startswith("{") and '"ok"' in ln:
            r = json.loads(ln)
            results[r["id"]] = r
    for n in todo:
        rid = f"{n['key']}/{library.vkey(n['variant'], n['query'])}"
        r = results.get(rid)
        if r and r["ok"]:
            found[k_of(n)] = library.add(n["key"], n["variant"], n["query"], n["prompt"], r["seed"], n["kind"], r["alpha"],
                                         ENGINE[engine][1] + (" (img2img from anchor)" if n.get("made_from") else ""),
                                         made_from=n.get("made_from"), file=n["out"], engine=engine, look=look, pstyle=pstyle)  # fmt: skip
        else:
            log.warning("asset %s failed (%s); it will render as a placeholder", rid, r)
    return _alias(found, same, anchors, k_of)


def _alias(found: dict, same: list[dict], anchors: dict, k_of) -> dict:
    for n in same:
        a = k_of(anchors[n["key"]])
        if a in found:
            found[k_of(n)] = found[a]
    return found


WAN_FPS = 24
WAN_MAX_FRAMES = 121  # TI2V-5B's longest clip (5 s)


def clip_frames(seconds: float, min_rate: float) -> int:
    """Frames (4k+1, as Wan needs) for a clip that fills `seconds` when played no slower than `min_rate`."""
    need = max(1.0, seconds * min_rate) * WAN_FPS
    return min(WAN_MAX_FRAMES, int(-(-(need - 1) // 4)) * 4 + 1)


def photo_uses(scenes: list[StoryScene]) -> dict:
    """{(key, vkey): longest on-screen seconds} for every photo layer (scene beat + the transition overlaps)."""
    out: dict = {}
    for s in scenes:
        for ly in s.layers:
            if ly.type == "photo" and ly.consistency_key and ly.asset_query:
                k = (ly.consistency_key, library.vkey(ly.variant, ly.asset_query))
                out[k] = max(out.get(k, 0.0), (s.end - s.start) + 2 * OVERLAP + 0.4)
    return out


def animate_photos(uses: dict, found: dict, queries: dict, work: Path, log, *, gpu: int | None = None, steps: int = 30,
                   min_rate: float = 0.75, min_free_gb: float = 15, timeout_s: int = 7200) -> dict:  # fmt: skip
    """Wan 2.2: each scene render -> a moving clip (cached next to the render in the library, by the render's bytes,
    the motion prompt, the length and the steps). Returns {(key, vkey): {"path": Path, "seconds": float}}."""
    import hashlib

    out, items = {}, []
    for k, secs in uses.items():
        e = found.get(k)
        if not e:
            continue
        src = library.LIB / e["file"]
        frames = clip_frames(secs, min_rate)
        prompt = library.photo_subject(queries[k])
        h = hashlib.sha1(src.read_bytes() + f"|{prompt}|{frames}|{steps}|wan2.2-ti2v-5b-q8".encode()).hexdigest()[:10]
        clip = src.with_name(f"{src.stem}.wan-{h}.mp4")
        out[k] = {"path": clip, "seconds": (frames - 1) / WAN_FPS}
        if not clip.exists():
            items.append({"id": f"{k[0]}/{k[1]}", "image": str(src), "prompt": prompt, "out": str(clip), "seed": library.seed_for(k[0], 0),
                          "frames": frames, "fps": WAN_FPS})  # fmt: skip
    log.info("motion: %d scene render(s), %d clip(s) cached, %d to make with Wan 2.2", len(out), len(out) - len(items), len(items))
    if items:
        # Qwen-Image ran as its own process and has exited (run_worker waits for it), so its memory is released; wait
        # until the driver shows it free before Wan loads: the two models are never on a GPU at the same time
        import time as _time

        free, waited = 0.0, 0
        while True:
            if gpu is None or waited:
                pick = max((0, 1), key=lambda i: free_vram_gb(i) or 0) if gpu is None else gpu
            else:
                pick = gpu
            free = free_vram_gb(pick) or 0
            if free >= min_free_gb or waited >= 120:
                break
            _time.sleep(5)
            waited += 5
        gpu = pick
        log.info("motion: GPU %d has %.1f GB free (image model unloaded) -> loading Wan 2.2", gpu, free)
        if free < min_free_gb:
            raise RuntimeError(f"GPU {gpu} has {free:.1f} GB free; Wan 2.2 needs ~{min_free_gb:.0f} GB")
        work.mkdir(parents=True, exist_ok=True)
        # low-RAM Wan needs ~11.4 GB of GPU and little system RAM: when the other card also has room (GPU 0 is shared with
        # LM Studio), split the clips over both cards, longest first, so they finish together
        gpus = [gpu] + [i for i in (0, 1) if i != gpu and (free_vram_gb(i) or 0) >= min_free_gb]
        loads = {g_: [] for g_ in gpus}
        for it in sorted(items, key=lambda x: -x["frames"]):
            min(loads.values(), key=lambda lst: sum(x["frames"] for x in lst)).append(it)
        log.info("motion: %d clip(s) on GPU %s", len(items), " + ".join(f"{g_} ({len(v)})" for g_, v in loads.items() if v))

        def one(g_: int, its: list) -> None:
            job = work / f"motion_job_gpu{g_}.json"
            job.write_text(json.dumps({"items": its, "width": 704, "height": 1280, "steps": steps, "guidance": 5.0, "low_ram": True},
                                      indent=1), encoding="utf-8")  # fmt: skip
            run_worker("qwen", "animate.py", [str(job)], gpu=g_, stage="studio S3 motion", log=log, timeout_s=timeout_s)

        import contextvars
        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(max_workers=len(gpus)) as ex:
            futs = [ex.submit(contextvars.copy_context().run, one, g_, its) for g_, its in loads.items() if its]
            errors = [f.exception() for f in futs if f.exception()]
        if errors and all(not v["path"].exists() for v in out.values()):
            raise errors[0]
        for e in errors:  # one card failed: its scenes stay still, the others move
            log.warning("motion: a Wan worker failed (%s); those scenes stay still", str(e).splitlines()[0][:200])
    return {k: v for k, v in out.items() if v["path"].exists()}


GRADE_STRENGTH = 0.68  # share of the theme gradient in a graded render (the rest keeps the original's colour)


def grade_photos(items: list[dict], theme: Theme, dest: Path, log) -> None:
    """Map every scene render onto the theme palette (workers/qwen/grade.py, Pillow + numpy). Owner 2026-11-14: "there
    is no consistency of the theme or design": Qwen only loosely follows a palette in the prompt, so it is enforced here.
    If grading fails, the plain render is used."""
    job = dest / "_grade_job.json"
    job.write_text(json.dumps({"palette": theme.palette.model_dump(), "strength": GRADE_STRENGTH, "items": items}), encoding="utf-8")
    py = ROOT / "workers" / "qwen" / ".venv" / "Scripts" / "python.exe"
    out = subprocess.run([str(py), "-I", str(ROOT / "workers" / "qwen" / "grade.py"), str(job)], capture_output=True, text=True,
                         encoding="utf-8", errors="replace")  # fmt: skip
    job.unlink(missing_ok=True)
    if out.returncode != 0:
        log.warning("palette grade failed (%s); using the plain renders", out.stderr.strip().splitlines()[-1][:200] if out.stderr.strip() else out.returncode)
        for it in items:
            shutil.copy2(it["src"], it["out"])
    else:
        log.info("graded %d scene render(s) onto the theme palette", len(items))


def treat_assets(found: dict, theme: Theme, dest: Path, log) -> dict:
    """Apply this short's photo treatment + paper edge to each library asset -> dest/<key>__<variant>.png."""
    dest.mkdir(parents=True, exist_ok=True)
    photos = [{"src": str(library.LIB / e["file"]), "out": str(dest / asset_name(k[0], k[1]))} for k, e in found.items() if e.get("kind") == "photo"]
    if photos:  # full-screen renders: graded onto the theme palette, so every scene (and the captions) share one colour
        grade_photos(photos, theme, dest, log)
    items = [{"src": str(library.LIB / e["file"]), "out": str(dest / asset_name(k[0], k[1]))} for k, e in found.items() if e.get("kind") != "photo"]
    if not items:
        return {k: asset_name(k[0], k[1]) for k in found}
    job = dest / "_treat_job.json"
    job.write_text(json.dumps({"theme": theme.palette.model_dump(), "treatment": theme.photo_treatment, "items": items}), encoding="utf-8")
    py = ROOT / "workers" / "image" / ".venv" / "Scripts" / "python.exe"
    if not py.exists():  # treat.py needs only numpy + Pillow: the Qwen worker's env has both (workers/image may not be installed)
        py = ROOT / "workers" / "qwen" / ".venv" / "Scripts" / "python.exe"
    out = subprocess.run([str(py), "-I", str(ROOT / "workers" / "image" / "treat.py"), str(job)], capture_output=True, text=True,
                         encoding="utf-8", errors="replace")  # fmt: skip
    if out.returncode != 0:
        raise RuntimeError(f"photo treatment failed: {out.stderr[-600:]}")
    job.unlink()
    log.info("treated %d assets (%s)", len(items), theme.photo_treatment)
    return {k: asset_name(k[0], k[1]) for k in found}


# ---------------------------------------------------------------- layers -> html + motion


def _box(cx: float, cy: float, size: float) -> str:
    return f"left:{cx - size / 2:.0f}px; top:{cy - size / 2:.0f}px; width:{size:.0f}px; height:{size:.0f}px"


def scene_parts(s: StoryScene, sid: str, theme: Theme, host_start: float, dur: float, files: dict, short_seed: str,
                quote_text: str | None, first: bool, direction: int, depth3d: bool = False, clips: dict | None = None) -> tuple[str, str]:  # fmt: skip
    lay = LAYOUTS[s.template]
    local = lambda t: max(0.0, (t if t is not None else s.start) - host_start)  # noqa: E731
    t0 = local(s.start)
    html_parts, js = [], []
    obj_slots = object_slots(s)
    focus = None  # where the camera pushes in: the first object
    motif_d = None
    if lay.get("motif"):
        mx, my, ms = lay["motif"]
        motif_d = motif_path(theme.motif, ms, ms, seed=short_seed)
    for z, ly in enumerate(s.layers):
        lid = f"{sid}-{ly.id}"
        at = local(ly.at) if ly.at is not None else t0
        landed = first and at <= LANDED_BY  # the thumbnail shows the scene already composed
        mot = "none" if landed and ly.type != "svg" else ly.motion
        depth = DEPTH_BY_PLACEMENT.get(ly.placement or "", DEPTH.get(ly.type, 0.5))
        zpx = Z_BY_PLACEMENT.get(ly.placement or "", Z_BY_TYPE.get(ly.type, 0))
        n_before = len(html_parts)
        if ly.type == "texture":
            continue  # the scene's paper ground + the full-frame grain
        if ly.type == "photo":  # the full-screen scene photo, deep behind everything; a slow pull-back reveals it
            f = files.get((ly.consistency_key, library.vkey(ly.variant, ly.asset_query))) if ly.consistency_key else None
            if f and f.lstrip().startswith("<svg"):
                from pipeline.svgart import place

                inner = f'<div class="art-box">{place(f, lid)}</div>'
            elif f:
                inner = f'<img src="assets/el/{f}" alt="">'
                clip = (clips or {}).get((ly.consistency_key, library.vkey(ly.variant, ly.asset_query)))
                if clip:  # the render, moving (Wan 2.2): slowed to fill the scene, never paused or seeked by script
                    rate = max(0.1, min(1.0, clip["seconds"] / max(dur, 0.1)))
                    inner = (f'<video id="{lid}-v" class="clip" src="assets/el/{clip["file"]}" data-start="0" data-duration="{dur:.3f}" '
                             f'data-track-index="0" data-playback-rate="{rate:.3f}" muted playsinline></video>')  # fmt: skip
            else:
                inner = f'<div class="ly-placeholder">{html.escape(ly.consistency_key or ly.id)}</div>'
            html_parts.append(f'<div id="{lid}" class="ly ly-photo" style="z-index:0"><div id="{lid}-dp" class="dp">{inner}</div></div>')
            sx = direction * 30
            js.append(f"tl.fromTo('#{lid}-dp',{{scale:1.14,x:{-sx}}},{{scale:1.0,x:{sx},duration:{dur:.2f},ease:'sine.out'}},0);")
            _wrap_z(html_parts, n_before, zpx, depth3d)
            continue
        if ly.type == "motif":
            if not motif_d:
                continue
            cx, cy, size = lay["motif"]
            html_parts.append(f'<div id="{lid}" class="ly ly-motif" style="{_box(cx, cy, size)}; z-index:{z}"><div id="{lid}-dp" class="dp">'
                              f'<svg width="{size}" height="{size}"><path class="shape" d="{motif_d}"/><path id="{lid}-o" class="outline" d="{motif_d}"/></svg>'
                              f'</div></div>')  # fmt: skip
            js.append(motion_js(f"#{lid}", mot if mot != "none" or landed else "fade-up", at, dur, drift=False))
            js.append(motion_js(f"#{lid}-o", "draw-on", 0.0 if landed else at + 0.1, dur, path=True))
            js.append(_parallax(f"#{lid}-dp", depth, dur, direction, soft=depth3d))
            _wrap_z(html_parts, n_before, zpx, depth3d)
            continue
        if ly.type in ("cutout", "illustration", "clip"):
            cx, cy, size = obj_slots[ly.id]
            # size and place come from object_slots: enlarged when alone, never overlapping, inside the frame and bands
            on_photo = any(x.type == "photo" for x in s.layers) and not lay.get("grid") and not lay.get("clip")
            focus = focus or (cx, cy)
            f = files.get((ly.consistency_key, library.vkey(ly.variant, ly.asset_query))) if ly.consistency_key else None
            if lay.get("grid"):
                cells = []
                for i in range(9):
                    gx, gy = 240 + (i % 3) * 300, 490 + (i // 3) * 300
                    img = (place_svg(f, f"{lid}-c{i}") if f and f.lstrip().startswith("<svg") else f'<img src="assets/el/{f}" alt="">') if f else \
                        f'<div class="ly-placeholder">{html.escape(ly.consistency_key or "")}</div>'
                    cells.append(f'<div class="cell" style="position:absolute; {_box(gx, gy, 260)}">{img}</div>')
                html_parts.append(f'<div id="{lid}" class="ly ly-cut ly-grid" style="left:0; top:0; width:{W}px; height:{H}px; z-index:{z}">{"".join(cells)}</div>')
                js.append(_grid_js(f"#{lid}", at, dur))
                _wrap_z(html_parts, n_before, zpx, depth3d)
                continue
            if f and f.lstrip().startswith("<svg"):
                from pipeline.svgart import place

                inner = f'<div id="{lid}-img" class="art-box">{place(f, lid)}</div>'
            else:
                inner = f'<img id="{lid}-img" src="assets/el/{f}" alt="">' if f else (
                    f'<div id="{lid}-img" class="ly-placeholder">{html.escape(ly.consistency_key or ly.id)}<br><small>{html.escape(ly.variant or "")}</small></div>')
            if lay.get("clip") and motif_d:  # zoom-detail: a close-up seen through the frame shape
                mx, my, ms = lay["motif"]
                clip = motif_path(theme.motif, ms, ms, seed=short_seed)
                inner = f'<div style="position:absolute; left:{(size - ms) / 2:.0f}px; top:{(size - ms) / 2:.0f}px; width:{ms}px; height:{ms}px; clip-path: path(\'{clip}\'); overflow:hidden">' \
                        f'<div style="position:absolute; left:{(ms - size) / 2:.0f}px; top:{(ms - size) / 2:.0f}px; width:{size}px; height:{size}px">{inner}</div></div>'
            shadow = "deep" if depth > 1.1 else "soft"
            label = f'<div class="ly-objlabel">{html.escape(ly.label)}</div>' if ly.label else ""
            html_parts.append(f'<div id="{lid}" class="ly ly-cut {shadow}{" on-photo" if on_photo else ""}" style="{_box(cx, cy, size)}; z-index:{z}"><div id="{lid}-fly" class="fly">'
                              f'<div id="{lid}-dp" class="dp">{inner}{label}</div></div></div>')  # fmt: skip
            js.append(motion_js(f"#{lid}", mot, at, dur, drift=False))
            if depth3d and not landed and not lay.get("clip"):  # the object swings in from deep in the stage
                js.append(f"tl.fromTo('#{lid}-fly',{{z:-420,rotationY:{-26 * direction},rotationX:14}},"
                          f"{{z:0,rotationY:0,rotationX:0,duration:1.1,ease:'expo.out'}},{at:.2f});")  # fmt: skip
            js.append(_parallax(f"#{lid}-dp", depth, dur, direction, turn=f is not None and not lay.get("clip"), soft=depth3d))
            _wrap_z(html_parts, n_before, zpx, depth3d)
            continue
        if ly.type == "svg" and ly.svg_d:
            stroke = {"accent": "st-accent", "ink": "st-ink"}.get(ly.stroke or "line", "st-line")
            html_parts.append(f'<svg id="{lid}" class="ly ly-svg" width="{W}" height="{H}" style="z-index:{z}"><path id="{lid}-p" class="{stroke}" d="{html.escape(ly.svg_d)}"/></svg>')
            js.append(motion_js(f"#{lid}-p", "draw-on", at, dur, path=True))
            js.append(_parallax(f"#{lid}", depth, dur, direction, soft=depth3d))
            _wrap_z(html_parts, n_before, zpx, depth3d)
            continue
        if ly.type == "text" and ly.text:
            mode = lay["text"]
            if mode == "number":
                size = max(90, min(210, int(860 / (0.68 * max(len(ly.text), 1)))))  # fits wide display fonts too (S5: overflow)
                html_parts.append(f'<div id="{lid}" class="ly ly-number" style="top:{470 - size // 2}px; font-size:{size}px; z-index:{z + 20}">{html.escape(ly.text.upper())}</div>')
            elif mode == "quote" and quote_text:
                html_parts.append(f'<div id="{lid}" class="ly ly-quote" style="top:520px; font-size:64px; z-index:{z + 20}">&ldquo;{html.escape(quote_text)}&rdquo;</div>')
            else:
                html_parts.append(f'<div id="{lid}" class="ly ly-label" style="z-index:{z + 20}">{html.escape(ly.text)}</div>')
            js.append(motion_js(f"#{lid}", mot if mot != "none" else ("none" if landed else "fade-up"), at, dur, drift=False))
            _wrap_z(html_parts, n_before, zpx, depth3d)
    if lay.get("divider") and not any(ly.type == "svg" and ly.svg_d and _is_centre_line(ly.svg_d) for ly in s.layers):
        html_parts.append(f'<svg class="ly ly-svg" width="{W}" height="{H}" style="z-index:30"><path id="{sid}-div" class="st-line" d="M540 470 L540 1160"/></svg>')
    if any(ly.type == "photo" for ly in s.layers):  # captions and drawings stay readable over a photograph
        html_parts.insert(1, '<div class="photo-scrim"></div>')
        js.append(motion_js(f"#{sid}-div", "draw-on", t0, dur, path=True))
    # camera: a slow push towards the main object for the whole scene; in 3D a dolly that also turns, so the layers'
    # depths show
    fx, fy = focus or (540, 790)
    if depth3d:
        js.append(f"tl.fromTo('#{sid}-cam',{{z:0,rotationY:{-4 * direction},rotationX:2}},{{z:130,rotationY:{4 * direction},rotationX:-1.5,"
                  f"duration:{dur:.2f},ease:'sine.inOut',transformOrigin:'{fx}px {fy}px'}},0);")  # fmt: skip
    else:
        js.append(f"tl.fromTo('#{sid}-cam',{{scale:1}},{{scale:1.05,duration:{dur:.2f},ease:'none',transformOrigin:'{fx}px {fy}px'}},0);")
    return "\n".join("        " + p for p in html_parts), "\n      ".join(js)


def place_svg(svg: str, prefix: str) -> str:
    from pipeline.svgart import place

    return f'<div class="art-box">{place(svg, prefix)}</div>'


def _is_centre_line(d: str) -> bool:
    """A near-vertical line down the middle of the frame (a hand-drawn divider)."""
    xs = [float(x) for x in re.findall(r"[ML]\s*(-?\d+(?:\.\d+)?)", d)]
    return bool(xs) and all(480 <= x <= 600 for x in xs)


def _wrap_z(parts: list[str], i: int, z: float, on: bool) -> None:
    """Stand the layer markup added since index i at depth z on the 3D stage (scaled back so it keeps its 2D size)."""
    if not on or i >= len(parts) or not z:
        return
    k = (PERSPECTIVE - z) / PERSPECTIVE
    parts[i:] = [f'<div class="zw" style="transform: translateZ({z:.0f}px) scale({k:.4f})">' + "".join(parts[i:]) + "</div>"]


def _parallax(sel: str, depth: float, dur: float, direction: int, turn: bool = False, soft: bool = False) -> str:
    """Layers drift by depth: near things move further than far things. Objects also turn a few degrees.
    `soft`: on the 3D stage the camera already gives real parallax, so the drift is halved."""
    dx, dy = direction * 26 * depth * (0.5 if soft else 1), -12 * depth * (0.5 if soft else 1)
    rot = f",rotationY:{direction * 5 * depth:.1f},transformPerspective:1400" if turn else ""
    start_rot = f",rotationY:{-direction * 3 * depth:.1f},transformPerspective:1400" if turn else ""
    return f"tl.fromTo('{sel}',{{x:0,y:0{start_rot}}},{{x:{dx:.1f},y:{dy:.1f}{rot},duration:{dur:.2f},ease:'none'}},0);"


def _grid_js(sel: str, at: float, dur: float) -> str:
    return (f"(function(){{const cells=document.querySelectorAll('{sel} .cell'); const order=[4,1,3,5,7,0,2,6,8];"
            f" order.forEach(function(ci,k){{const c=cells[ci]; if(!c) return;"
            f" if(k===0){{tl.fromTo(c,{{opacity:0,scale:1.7}},{{opacity:1,scale:1.7,duration:0.5,ease:'power2.out'}},{at:.2f});"
            f" tl.to(c,{{scale:1,duration:0.9,ease:'power3.inOut'}},{at + 0.7:.2f});}}"
            f" else {{tl.fromTo(c,{{opacity:0,scale:0.6}},{{opacity:1,scale:1,duration:0.6,ease:'expo.out'}},{at + 1.2:.2f}+k*0.09);}}}});}})();")  # fmt: skip


# 3D camera transitions (studio.depth: 3d): every cut is one continuous camera move. The outgoing scene leaves the
# way the camera moves (rushes past, whips aside, swings around, tilts away) while the incoming scene arrives along the
# same move. The theme's transition (chosen by meaning at S2) picks the move.
CAMERA_MOVES = {"focus-pull": "dolly-through", "motif-iris": "dolly-through", "ink-bleed": "dolly-through", "torn-paper": "whip-pan",
                "brush-reveal": "whip-pan", "fold": "orbit-swing", "crack-split": "tilt-drop", "focus": "dolly-through", "grow": "dolly-through",
                "ink": "dolly-through", "torn": "whip-pan", "brush": "whip-pan", "crack": "tilt-drop"}  # fmt: skip
CAM_IN = 0.8
P3 = "transformPerspective:1500"


def camera_move(kind: str) -> str:
    from pipeline.schemas.theme import TRANSITION_ALIASES

    return CAMERA_MOVES.get(kind, CAMERA_MOVES.get(TRANSITION_ALIASES.get(kind, kind), "dolly-through"))


def camera_in(kind: str, sid: str, d: int) -> str:
    sc, m = f"#{sid}-scene", camera_move(kind)
    if m == "whip-pan":
        return (f"tl.fromTo('{sc}',{{x:{1250 * d},rotationY:{-14 * d},filter:'blur(24px)',{P3}}},"
                f"{{x:0,rotationY:0,filter:'blur(0px)',duration:0.62,ease:'expo.out'}},0);")  # fmt: skip
    if m == "orbit-swing":
        return (f"tl.fromTo('{sc}',{{rotationY:{70 * d},x:{560 * d},z:-420,opacity:0.25,transformOrigin:'50% 50%',{P3}}},"
                f"{{rotationY:0,x:0,z:0,opacity:1,duration:{CAM_IN + 0.1:.2f},ease:'power3.out'}},0);")  # fmt: skip
    if m == "tilt-drop":
        return (f"tl.fromTo('{sc}',{{rotationX:-55,y:-980,filter:'blur(10px)',transformOrigin:'50% 0%',{P3}}},"
                f"{{rotationX:0,y:0,filter:'blur(0px)',duration:{CAM_IN:.2f},ease:'power3.out'}},0);")  # fmt: skip
    return (f"tl.fromTo('{sc}',{{z:-950,opacity:0,filter:'blur(16px)',{P3}}},"
            f"{{z:0,opacity:1,filter:'blur(0px)',duration:{CAM_IN:.2f},ease:'power3.out'}},0);")  # fmt: skip


def camera_out(kind: str, sid: str, at: float, dur: float, d: int) -> str:
    """How the outgoing scene leaves when the NEXT scene arrives with `kind` (same camera move, continued)."""
    sc, m = f"#{sid}-scene", camera_move(kind)
    dur = max(0.2, min(0.7, dur))
    if m == "whip-pan":
        return f"tl.to('{sc}',{{x:{-1250 * d},rotationY:{14 * d},filter:'blur(24px)',{P3},duration:{dur:.2f},ease:'expo.in'}},{at:.2f});"
    if m == "orbit-swing":
        return (f"tl.to('{sc}',{{rotationY:{-70 * d},x:{-560 * d},z:-420,opacity:0.25,transformOrigin:'50% 50%',{P3},"
                f"duration:{dur:.2f},ease:'power2.in'}},{at:.2f});")  # fmt: skip
    if m == "tilt-drop":
        return f"tl.to('{sc}',{{rotationX:48,y:980,filter:'blur(10px)',transformOrigin:'50% 100%',{P3},duration:{dur:.2f},ease:'power2.in'}},{at:.2f});"
    return f"tl.to('{sc}',{{z:720,opacity:0,filter:'blur(18px)',{P3},duration:{dur:.2f},ease:'power2.in'}},{at:.2f});"


CAP_MAX_WORDS, CAP_MAX_CHARS, CAP_WIDTH = 4, 24, 900
CAP_CHAR_EM = 0.70  # average width of one caption character in em: bold all-caps Montserrat (was 0.54 for the theme fonts)


def fixed_font_css(fonts: dict | None) -> str:
    """The fonts every short shares (studio.caption_font / number_font): @font-face rules + --font-caption / --font-number."""
    if not fonts:
        return ""
    from pipeline.fonts import FONTS, font_face_css

    fams = [f for f in (fonts.get("caption"), fonts.get("number")) if f in FONTS]
    vars_ = []
    if fonts.get("caption") in FONTS:
        vars_.append(f'--font-caption: "{fonts["caption"]}", sans-serif')
    if fonts.get("number") in FONTS:
        vars_.append(f'--font-number: "{fonts["number"]}", sans-serif')
    return "\n" + font_face_css(fams) + "\n:root { " + "; ".join(vars_) + "; }\n"


def kinetic_groups(words, duration: float) -> list[dict]:
    """2-4 word groups for animated captions: break at a sentence end, a pause of 250 ms, 4 words or 24 characters."""
    groups, cur = [], []
    for i, w in enumerate(words):
        if cur:
            prev = words[cur[-1]]
            chars = sum(len(words[j].word) + 1 for j in cur) + len(w.word)
            if len(cur) >= CAP_MAX_WORDS or chars > CAP_MAX_CHARS or w.sentence != prev.sentence or w.start - prev.end > 0.25:
                groups.append(cur)
                cur = []
        cur.append(i)
    if cur:
        groups.append(cur)
    out = []
    for gi, g in enumerate(groups):
        start = max(0.15, words[g[0]].start - 0.1)
        end = words[g[-1]].end + 0.35
        if gi + 1 < len(groups):
            end = min(end, max(start + 0.3, words[groups[gi + 1][0]].start - 0.1))
        else:
            end = min(end, duration - 0.05)  # the last caption leaves with the voice, not with the video
        out.append({"words": g, "start": round(start, 3), "duration": round(max(0.3, end - start), 3)})
    return out


def is_key_word(word: str, first_in_sentence: bool) -> bool:
    """Words that come in big and stay in the accent colour: numbers, names (capitalised mid-sentence), long words."""
    core = re.sub(r"[^\w'-]", "", word)
    return bool(re.search(r"\d", core)) or (core[:1].isupper() and not first_in_sentence and len(core) > 1) or len(core) >= 9


def kinetic_captions_html(groups: list[dict], words) -> str:
    out = []
    for gi, grp in enumerate(groups):
        g = grp["words"]
        keys = [is_key_word(words[i].word, i == 0 or words[i - 1].sentence != words[i].sentence) for i in g]
        chars = sum(len(words[i].word) + 1 for i in g) + sum(len(words[i].word) * 0.3 for i, k in zip(g, keys) if k)
        size = max(56, min(92, int(CAP_WIDTH / (CAP_CHAR_EM * max(chars, 1)))))
        spans = " ".join(f'<span class="cw{" key" if k else ""}" data-t0="{words[i].start:.3f}" data-t1="{words[i].end:.3f}">'
                         f'<span class="cwi">{html.escape(words[i].word)}<span class="cwa" aria-hidden="true">{html.escape(words[i].word)}</span></span></span>' for i, k in zip(g, keys))  # fmt: skip
        out.append(f'    <div id="cap-g{gi}" class="clip cap" data-start="{grp["start"]}" data-duration="{grp["duration"]}" data-track-index="0">'
                   f'<div class="cap-inner" style="font-size:{size}px">{spans}</div></div>')  # fmt: skip
    return "\n".join(out)


def build_project(proj: Path, graph: SceneGraph, theme: Theme, wt: WordTimings, audio: Path, files: dict, *,
                  upto: int | None = None, quote_text: str | None = None, fps: int = 30, depth3d: bool = True,
                  captions: str = "kinetic3d", clips: dict | None = None, fonts: dict | None = None,
                  transitions: str = "cut", motion: str = "camera") -> dict:  # fmt: skip
    scenes = graph.scenes[:upto] if upto else graph.scenes
    duration = round(scenes[-1].end, 3)
    if proj.exists():
        for child in proj.iterdir():
            if child.name != "assets":
                shutil.rmtree(child) if child.is_dir() else child.unlink()
    (proj / "compositions").mkdir(parents=True, exist_ok=True)
    (proj / "assets" / "vendor").mkdir(parents=True, exist_ok=True)
    shutil.copy2(audio, proj / "assets" / "voice.wav")
    shutil.copy2(collage.GSAP, proj / "assets" / "vendor" / "gsap.min.js")
    # always sync: a project built before a font was added must still get it (s01/s03 fell back to a generic sans)
    shutil.copytree(ROOT / "assets" / "fonts", proj / "assets" / "fonts", dirs_exist_ok=True)
    (proj / "theme.json").write_text(theme.model_dump_json(indent=2), encoding="utf-8")
    (proj / "scene_graph.json").write_text(graph.model_copy(update={"scenes": scenes}).model_dump_json(indent=2), encoding="utf-8")
    hosts = []
    staged = motion == "stage"  # one stage that never cuts: objects flip, sink and rise (pipeline/stage.py)
    cut = transitions == "cut" and not staged  # owner 2026-11-15: no animation between scenes, a clean cut on the beat
    hk = stage.hero_key(scenes) if staged else None
    for k, s in enumerate(scenes):
        sid = f"sc{s.scene:02d}"
        if staged:  # scenes overlap by one flip, centred on each cut
            host_start = 0.0 if k == 0 else max(0.0, s.start - stage.FLIP_H)
            host_end = duration if k == len(scenes) - 1 else min(duration, scenes[k + 1].start + stage.FLIP_H)
        elif cut:  # scenes abut exactly: no overlap window, nothing plays across the change
            host_start = 0.0 if k == 0 else s.start
            host_end = duration if k == len(scenes) - 1 else scenes[k + 1].start
        else:
            host_start = 0.0 if k == 0 else max(0.0, s.start - OVERLAP)
            host_end = duration if k == len(scenes) - 1 else min(duration, scenes[k + 1].start + OVERLAP + 0.4)
        dur = round(host_end - host_start, 3)
        if staged:
            layers_html, js = stage.scene_parts(scenes, k, sid, host_start, dur, files, duration, hk, quote_text, LANDED_BY)
        else:
            layers_html, js = scene_parts(s, sid, theme, host_start, dur, files, graph.short_id, quote_text, k == 0, 1 if k % 2 == 0 else -1,
                                          depth3d=depth3d, clips=clips)
        d = 1 if k % 2 == 0 else -1
        if cut or staged:
            entrance, markup = "", ""
        elif depth3d:  # one continuous camera move per cut: this scene arrives, and leaves the way the next one arrives
            entrance = camera_in(s.transition_in, sid, d) if k else ""
            if k + 1 < len(scenes):
                t_out = max(0.0, scenes[k + 1].start - OVERLAP - host_start)
                js += "\n      " + camera_out(scenes[k + 1].transition_in, sid, t_out, dur - t_out - 0.02, -d)
            markup = ""
        else:
            entrance = collage.transition_js(s.transition_in, sid, k == 0)
            markup = collage.transition_markup(s.transition_in, sid) if k else ""
        vals = {"SID": sid, "W": str(W), "H": str(H), "DURATION": f"{dur:.3f}", "LAYERS": layers_html, "MOTION_JS": js,
                "TRANSITION_MARKUP": markup, "ENTRANCE_JS": entrance}  # fmt: skip
        (proj / "compositions" / f"{sid}.html").write_text(collage.fill(TEMPLATES / "scene.html", vals), encoding="utf-8")
        hosts.append(f'      <div id="{sid}" data-composition-id="{sid}" data-composition-src="compositions/{sid}.html" data-start="{host_start:.3f}" '
                     f'data-duration="{dur:.3f}" data-track-index="{1 + k % 2}" data-track-kind="graphics" data-width="{W}" data-height="{H}" '
                     f'style="z-index:{10 + k}"></div>')  # fmt: skip
    words = [w for w in wt.words if w.start < duration]
    sync = None
    if captions in ("kinetic3d", "top2"):  # captions follow the voice: word starts snapped to the real sound, then measured
        from pipeline import captionsync

        words, snapped = captionsync.snap_words(audio, words)
        try:
            groups = stage.top_groups(words, duration) if captions == "top2" else kinetic_groups(words, duration)
            sync = captionsync.check(audio, words, groups) | {"snapped_words": snapped}
            (proj / "caption_sync.json").write_text(json.dumps(sync, indent=1), encoding="utf-8")
        except Exception as e:  # noqa: BLE001 - measuring must never break a build
            sync = {"ok": None, "error": str(e)[:200]}
    common = {"W": str(W), "H": str(H), "DURATION": f"{duration:.3f}", "FPS": str(fps), "TITLE": html.escape(graph.metaphor)}
    if captions == "top2":
        cap = collage.fill(TEMPLATES / "captions_top.html", common | {"GROUPS": stage.top_captions_html(stage.top_groups(words, duration), words)})
    elif captions == "kinetic3d":
        cap = collage.fill(TEMPLATES / "captions.html", common | {"GROUPS": kinetic_captions_html(kinetic_groups(words, duration), words)})
    else:
        cap = collage.fill(collage.TEMPLATES / "captions.html", common | {"GROUPS": collage.captions_html(collage.caption_groups(words, set(), duration), words)})
    (proj / "compositions" / "captions.html").write_text(cap, encoding="utf-8")
    (proj / "index.html").write_text(collage.fill(TEMPLATES / "index.html", common | {"THEME_CSS": theme_css(theme) + fixed_font_css(fonts),
                                                                                     "SCENE_HOSTS": "\n".join(hosts),
                                                                                     "STAGE_CSS": stage.CSS if staged else "",
                                                                                     "STAGE": stage.MARKUP if staged else ""}),
                                     encoding="utf-8")  # fmt: skip
    return {"duration": duration, "scenes": [s.scene for s in scenes], "caption_sync": sync}
