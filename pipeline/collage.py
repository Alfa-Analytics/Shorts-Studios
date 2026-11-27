"""Collage style: builds one HyperFrames project per short from scripts.json scenes + theme + word timings.

Layout (1080x1920): tiny label at y~330, the framed subject in a 760x760 stage (y 400-1160), a ground line at
y~1200, quiet captions in the lower third (y 1290-1480). Safe areas: nothing readable above 250 or below 1520.

Every colour, font and texture comes from the theme as CSS variables (pipeline/theme.py); the scene templates in
compositions/templates/collage/ only use var(--...). Transitions are reusable pieces (TRANSITIONS below), chosen per
scene by meaning. Scene hosts overlap by TRANSITION_S so each scene enters over the previous one.

Cut-outs: until the image library exists (step 3), each subject is a placeholder paper-cut shape in theme colours.
"""

from __future__ import annotations

import hashlib
import html
import json
import random
import re
import shutil
from pathlib import Path

from pipeline import ROOT
from pipeline.motifs import motif_path
from pipeline.schemas import Scene, Script, Theme, TimedWord, WordTimings
from pipeline.theme import theme_css

TEMPLATES = ROOT / "compositions" / "templates" / "collage"
GSAP = ROOT / "node_modules" / "hyperframes" / "dist" / "vendor" / "npm" / "gsap@3.15.0" / "dist" / "gsap.min.js"
W, H = 1080, 1920
STAGE = (160, 400, 760, 760)  # x, y, w, h of the framed subject area
TRANSITION_S = 0.7
CAPTION_MAX_WORDS = 7
CAPTION_MAX_CHARS = 44


# ---------------------------------------------------------------- timing


def _tok(text: str) -> list[str]:
    t = text.lower().replace("’", "'").replace(",", "")
    t = re.sub(r"[-–—/]", " ", t)
    return [x.strip("'") for x in re.sub(r"[^a-z0-9%' ]+", " ", t).split() if x.strip("'")]


def find_phrase(words: list[TimedWord], phrase: str, lo: int = 0) -> int | None:
    target = _tok(phrase)
    if not target:
        return None
    flat = [(t, i) for i, w in enumerate(words) for t in _tok(w.word)]
    n = len(target)
    for k in range(len(flat) - n + 1):
        if flat[k][1] >= lo and [t for t, _ in flat[k : k + n]] == target:
            return flat[k][1]
    return None


def scene_times(script: Script, words: list[TimedWord], duration: float) -> list[tuple[float, float, int | None]]:
    """(start, end, first word index) per scene; scenes whose words can't be found are spaced between neighbours."""
    idx: list[int | None] = []
    lo = 0
    for sc in script.scenes:
        wi = find_phrase(words, sc.starts_at, lo)
        if wi is None:
            wi = find_phrase(words, " ".join(sc.starts_at.split()[:3]), lo)
        idx.append(wi)
        if wi is not None:
            lo = wi + 1
    starts: list[float | None] = [words[i].start if i is not None else None for i in idx]
    starts[0] = 0.0
    for i, t in enumerate(starts):
        if t is None:
            prev = starts[i - 1]
            nxt_j = next((j for j in range(i + 1, len(starts)) if starts[j] is not None), None)
            nxt = starts[nxt_j] if nxt_j is not None else duration
            starts[i] = prev + (nxt - prev) / ((nxt_j if nxt_j is not None else len(starts)) - i + 1)
    clean: list[float] = []
    for t in starts:
        clean.append(min(max(t, clean[-1] + 0.8) if clean else t, duration - 0.5))
    ends = clean[1:] + [duration]
    return [(s, e, i) for s, e, i in zip(clean, ends, idx)]


# ---------------------------------------------------------------- transitions (reusable pieces)


def _torn_polygon(sid: str, edge_y: float, jag: float = 26) -> str:
    rnd = random.Random(sid)
    pts = [f"{x}% {max(-10.0, edge_y + rnd.uniform(-jag, jag) / 19.2):.2f}%" for x in range(0, 101, 4)]
    return "polygon(" + ", ".join(pts + ["100% 110%", "0% 110%"]) + ")"


def _crack_points(sid: str) -> list[tuple[float, float]]:
    rnd = random.Random("crack" + sid)
    y = 48.0
    pts = []
    for x in range(0, 101, 5):
        y = min(70.0, max(30.0, y + rnd.uniform(-5, 5)))
        pts.append((x, y))
    return pts


def _crack_polygon(sid: str, open_pct: float) -> str:
    pts = _crack_points(sid)
    top = [f"{x}% {y - open_pct:.2f}%" for x, y in pts]
    bottom = [f"{x}% {y + open_pct:.2f}%" for x, y in reversed(pts)]
    return "polygon(" + ", ".join(top + bottom) + ")"


def transition_markup(kind: str, sid: str) -> str:
    from pipeline.schemas.theme import TRANSITION_ALIASES

    kind = TRANSITION_ALIASES.get(kind, kind)
    if kind == "brush":
        rnd = random.Random("brush" + sid)
        top = " ".join(f"L{x},{rnd.uniform(0, 40):.0f}" for x in range(60, 1260, 60))
        bot = " ".join(f"L{x},{rnd.uniform(560, 600):.0f}" for x in range(1200, 0, -60))
        d = f"M0,{rnd.uniform(0, 40):.0f} {top} L1260,300 {bot} L0,580 Z"
        return (f'<svg id="{sid}-brush" class="tr-brush" width="1260" height="600" viewBox="0 0 1260 600">'
                f'<path d="{d}"/></svg>')  # fmt: skip
    if kind == "crack":
        pts = " ".join(f"{x * W / 100:.0f},{y * H / 100:.0f}" for x, y in _crack_points(sid))
        return f'<svg id="{sid}-crack" class="tr-crack" width="{W}" height="{H}"><polyline points="{pts}"/></svg>'
    return ""


def transition_js(kind: str, sid: str, first: bool) -> str:
    """GSAP for how the scene wrapper (#sid-scene) enters. Runs at local time 0 of the scene."""
    from pipeline.schemas.theme import TRANSITION_ALIASES

    kind = TRANSITION_ALIASES.get(kind, kind)
    T = TRANSITION_S
    sc = f"#{sid}-scene"
    if first or kind == "none":
        return ""
    if kind == "focus":
        return f'tl.fromTo("{sc}", {{opacity: 0, filter: "blur(18px)"}}, {{opacity: 1, filter: "blur(0px)", duration: {T}, ease: "power2.out"}}, 0);'
    if kind == "grow":
        return (f'tl.fromTo("{sc}", {{clipPath: "circle(0% at 50% 42%)"}}, '
                f'{{clipPath: "circle(120% at 50% 42%)", duration: {T * 1.2:.2f}, ease: "power2.inOut"}}, 0);')  # fmt: skip
    if kind == "ink":
        return (f'tl.fromTo("{sc}", {{clipPath: "circle(0% at 18% 82%)", filter: "blur(6px)"}}, '
                f'{{clipPath: "circle(150% at 18% 82%)", filter: "blur(0px)", duration: {T * 1.3:.2f}, ease: "power1.inOut"}}, 0);')  # fmt: skip
    if kind == "fold":  # a page turning in from its left edge, shaded while it is angled away from the light
        return (f'tl.fromTo("{sc}", {{rotationY: 100, transformPerspective: 2200, transformOrigin: "0% 50%", filter: "brightness(0.72)"}}, '
                f'{{rotationY: 0, filter: "brightness(1)", duration: {T * 1.3:.2f}, ease: "power2.inOut"}}, 0);')  # fmt: skip
    if kind == "torn":
        return (f'tl.fromTo("{sc}", {{clipPath: "{_torn_polygon(sid, 104)}"}}, '
                f'{{clipPath: "{_torn_polygon(sid, -6)}", duration: {T * 1.1:.2f}, ease: "power2.inOut"}}, 0);')  # fmt: skip
    if kind == "brush":
        return (f'tl.fromTo("#{sid}-brush", {{x: -1300}}, {{x: 1150, duration: {T * 1.2:.2f}, ease: "power2.inOut"}}, 0);\n'
                f'    tl.fromTo("{sc}", {{clipPath: "inset(0% 100% 0% 0%)"}}, {{clipPath: "inset(0% 0% 0% 0%)", duration: {T:.2f}, ease: "power2.inOut"}}, {T * 0.25:.2f});')  # fmt: skip
    if kind == "crack":
        return (f'tl.fromTo("#{sid}-crack polyline", {{strokeDasharray: 2400, strokeDashoffset: 2400}}, {{strokeDashoffset: 0, duration: 0.35, ease: "power2.in"}}, 0);\n'
                f'    tl.fromTo("{sc}", {{clipPath: "{_crack_polygon(sid, 0)}"}}, {{clipPath: "{_crack_polygon(sid, 75)}", duration: {T:.2f}, ease: "power2.inOut"}}, 0.3);\n'
                f'    tl.to("#{sid}-crack", {{opacity: 0, duration: 0.2}}, 0.55);')  # fmt: skip
    raise ValueError(f"unknown transition {kind!r}")


def common_js(sid: str, first: bool) -> str:
    """Motion every scene shares: label settles in, ground line draws on, cut-outs rise then drift and slowly zoom.
    Slow and smooth by design: no bounce, no shake."""
    t0 = 0.0 if first else TRANSITION_S * 0.5
    return f"""const T0 = {t0:.2f};
      tl.fromTo("#{sid}-label", {{opacity: 0, y: 8}}, {{opacity: 0.78, y: 0, duration: 0.6, ease: "power2.out"}}, T0 + 0.15);
      tl.fromTo("#{sid}-gl", {{strokeDasharray: 840, strokeDashoffset: 840}}, {{strokeDashoffset: 0, duration: 1.2, ease: "power2.inOut"}}, T0);
      document.querySelectorAll("#{sid}-scene .cut:not(.cell):not(.grid-cut)").forEach(function (c, i) {{
        tl.fromTo(c, {{opacity: 0, y: 40}}, {{opacity: 1, y: 0, duration: 1.0, ease: "expo.out"}}, T0 + 0.25 + i * 0.15);
        tl.to(c, {{y: -16, scale: 1.035, duration: Math.max(0.6, D - T0 - 1.3), ease: "none"}}, T0 + 1.25 + i * 0.15);
      }});"""


# ---------------------------------------------------------------- cut-outs (placeholders until the library exists)


def cutout_html(sid: str, n: int, key: str, x: float, y: float, w: float, h: float, cls: str = "") -> str:
    """A cut-out subject. Placeholder: a paper-cut organic shape seeded by its key, white paper edge, soft shadow."""
    d = motif_path("blob", w * 0.84, h * 0.84, seed=key)
    return (f'<div id="{sid}-cut{n}" class="cut {cls}" data-key="{html.escape(key)}" style="left:{x:.0f}px; top:{y:.0f}px; width:{w:.0f}px; height:{h:.0f}px">'
            f'<svg width="{w:.0f}" height="{h:.0f}" viewBox="{-w * 0.08:.0f} {-h * 0.08:.0f} {w:.0f} {h:.0f}">'
            f'<path class="cut-paper" d="{d}"/><path class="cut-body" d="{d}" transform="translate({w * 0.04:.0f},{h * 0.04:.0f}) scale(0.92)"/></svg>'
            f'</div>')  # fmt: skip


# ---------------------------------------------------------------- scenes


def scene_values(sid: str, sc: Scene, theme: Theme, script: Script, words: list[TimedWord], start: float, duration: float,
                 first: bool, quote_words: list[int]) -> dict[str, str]:  # fmt: skip
    x0, y0, sw, sh = STAGE
    v = {"SID": sid, "LABEL": html.escape(sc.label.upper()), "DURATION": f"{duration:.3f}",
         "TRANSITION_MARKUP": transition_markup(sc.transition, sid), "ENTRANCE_JS": transition_js(sc.transition, sid, first),
         "COMMON_JS": common_js(sid, first), "T0": "0" if first else f"{TRANSITION_S * 0.5:.2f}",
         "MOTIF_D": motif_path(theme.motif, sw, sh, seed=script.short_id), "W": str(W), "H": str(H)}  # fmt: skip
    subs = sc.subjects
    t = sc.template
    if t == "hero":
        if len(subs) <= 1:
            v["CUTS"] = cutout_html(sid, 0, subs[0].key if subs else "object", x0 + 120, y0 + 110, 520, 520)
        else:
            v["CUTS"] = cutout_html(sid, 0, subs[0].key, x0 + 30, y0 + 160, 420, 420) + cutout_html(sid, 1, subs[1].key, x0 + 330, y0 + 260, 400, 400)
    elif t == "hand":
        v["CUTS"] = cutout_html(sid, 0, subs[0].key if subs else "object", x0 + 210, y0 + 90, 340, 340)
    elif t == "compare":
        a, b = (subs + subs)[:2] if subs else (None, None)
        v["CUTS"] = cutout_html(sid, 0, a.key if a else "left", 70, y0 + 170, 400, 400) + cutout_html(sid, 1, b.key if b else "right", 610, y0 + 170, 400, 400)
        v["LABEL_A"] = html.escape((a.label or a.key.replace("-", " ")) if a else "")
        v["LABEL_B"] = html.escape((b.label or b.key.replace("-", " ")) if b else "")
    elif t == "multiply":
        key = subs[0].key if subs else "object"
        cells = []
        for r in range(3):
            for c in range(3):
                cells.append(cutout_html(sid, r * 3 + c, key, x0 + 20 + c * 245, y0 + 20 + r * 245, 230, 230, "cell"))
        v["CUTS"] = "".join(cells)
    elif t == "grid":
        n = max(3, min(6, len(subs)))
        cols = 2 if n <= 4 else 3
        rows = -(-n // cols)
        cw, ch = sw / cols, sh / rows
        items = []
        for i in range(n):
            s = subs[i] if i < len(subs) else None
            cx, cy = x0 + (i % cols) * cw, y0 + (i // cols) * ch
            shape = motif_path(theme.motif, cw - 40, ch - 80, seed=f"{sid}{i}")
            items.append(
                f'<div class="grid-cell" id="{sid}-g{i}" style="left:{cx + 20:.0f}px; top:{cy + 10:.0f}px; width:{cw - 40:.0f}px; height:{ch - 20:.0f}px">'
                f'<svg width="{cw - 40:.0f}" height="{ch - 80:.0f}"><path class="grid-shape{" alt" if i % 2 else ""}" d="{shape}"/></svg>'
                f'<div class="grid-label">{html.escape((s.label or s.key.replace("-", " ")) if s else "")}</div></div>'
            )  # fmt: skip
            if s:
                items.append(cutout_html(sid, i, s.key, cx + cw * 0.22, cy + 10 + (ch - 80) * 0.12, cw * 0.56, (ch - 80) * 0.76, "grid-cut"))
        v["CUTS"] = "".join(items)
    elif t == "diagram":
        nodes = sc.nodes or [s.label or s.key for s in subs] or ["", ""]
        n = len(nodes)
        pts = [(x0 + 90 + i * (sw - 180) / max(1, n - 1), y0 + (230 if i % 2 == 0 else 470)) for i in range(n)]
        path = "M" + " L".join(f"{x - x0:.0f},{y - y0:.0f}" for x, y in pts)
        v["DIAGRAM_PATH"] = path
        v["NODES"] = "".join(
            f'<div class="node{" last" if i == n - 1 else ""}" id="{sid}-n{i}" style="left:{x - 34:.0f}px; top:{y - 34:.0f}px">'
            f'<div class="node-dot"></div><div class="node-label">{html.escape(lbl)}</div></div>'
            for i, ((x, y), lbl) in enumerate(zip(pts, nodes))
        )
        v["CUTS"] = cutout_html(sid, 0, subs[0].key, x0 + 520, y0 + 520, 220, 220) if subs else ""
    elif t == "number":
        num = sc.number or ""
        v["NUMBER"] = html.escape(num.upper())
        longest = max(len(num), 1)
        v["NUMBER_SIZE"] = str(max(120, min(300, int(820 / (0.62 * longest)))))
        v["CUTS"] = cutout_html(sid, 0, subs[0].key, x0 + 470, y0 + 470, 260, 260) if subs else ""
    elif t == "quote":
        q = script.verbatim_quote
        spans = " ".join(
            f'<span class="qw" data-t0="{max(0.0, words[i].start - start):.3f}">{html.escape(words[i].word.strip(chr(34) + "“”"))}</span>'
            for i in quote_words
        ) if quote_words else html.escape(q.text if q else sc.label)  # fmt: skip
        v["QUOTE_WORDS"] = spans
        n = len(q.text) if q else 30
        v["QUOTE_SIZE"] = str(76 if n <= 40 else 66 if n <= 70 else 56)
        v["ATTRIBUTION"] = html.escape(q.attribution if q else "")
    return v


def fill(template: Path, values: dict[str, str]) -> str:
    text = template.read_text(encoding="utf-8")
    for k, val in values.items():
        text = text.replace("{{" + k + "}}", val)
    left = re.findall(r"\{\{([A-Z_]+)\}\}", text)
    if left:  # optional slots a template doesn't need are emptied
        for k in left:
            text = text.replace("{{" + k + "}}", "")
    return text


# ---------------------------------------------------------------- captions


def caption_groups(words: list[TimedWord], hidden: set[int], duration: float | None = None) -> list[dict]:
    """Quiet captions: up to 7 words / 2 lines, break at sentence ends and pauses; words of the quote card are hidden."""
    groups: list[list[int]] = []
    cur: list[int] = []
    for i, w in enumerate(words):
        if i in hidden:
            if cur:
                groups.append(cur)
                cur = []
            continue
        if cur:
            prev = words[cur[-1]]
            chars = sum(len(words[j].word) + 1 for j in cur) + len(w.word)
            if len(cur) >= CAPTION_MAX_WORDS or chars > CAPTION_MAX_CHARS or w.sentence != prev.sentence or w.start - prev.end > 0.35:
                groups.append(cur)
                cur = []
        cur.append(i)
    if cur:
        groups.append(cur)
    out = []
    for gi, g in enumerate(groups):
        start = max(0.15, words[g[0]].start - 0.08)
        end = words[g[-1]].end + 0.3
        if gi + 1 < len(groups):
            end = min(end, max(0.15, words[groups[gi + 1][0]].start - 0.08))
        if gi == len(groups) - 1 and duration:
            end = max(end, duration - 0.05)  # the closing line stays up to the end (>= 2 s reads as an ending)
        out.append({"words": g, "start": round(start, 3), "duration": round(max(0.3, end - start), 3)})
    return out


def captions_html(groups: list[dict], words: list[TimedWord]) -> str:
    out = []
    for gi, g in enumerate(groups):
        spans = " ".join(
            f'<span class="cw" data-t0="{words[i].start:.3f}" data-t1="{words[i].end:.3f}">{html.escape(words[i].word)}</span>' for i in g["words"]
        )
        out.append(f'    <div id="cap-g{gi}" class="clip cap" data-start="{g["start"]}" data-duration="{g["duration"]}" data-track-index="0">'
                   f'<div class="cap-inner">{spans}</div></div>')  # fmt: skip
    return "\n".join(out)


# ---------------------------------------------------------------- project


def build(proj: Path, script: Script, theme: Theme, wt: WordTimings, audio: Path, duration: float, fps: int) -> dict:
    """Write the HyperFrames project; returns a summary for compose.json."""
    (proj / "compositions").mkdir(parents=True, exist_ok=True)
    (proj / "assets" / "vendor").mkdir(parents=True, exist_ok=True)
    shutil.copy2(audio, proj / "assets" / "voice.wav")
    shutil.copy2(GSAP, proj / "assets" / "vendor" / "gsap.min.js")
    if (proj / "assets" / "fonts").exists():
        shutil.rmtree(proj / "assets" / "fonts")
    shutil.copytree(ROOT / "assets" / "fonts", proj / "assets" / "fonts")
    (proj / "hyperframes.json").write_text(json.dumps({"paths": {"blocks": "compositions", "assets": "assets"}}, indent=2), encoding="utf-8")
    (proj / "theme.json").write_text(theme.model_dump_json(indent=2), encoding="utf-8")

    words = wt.words
    times = scene_times(script, words, duration)
    quote_words: list[int] = []
    if script.verbatim_quote:
        q = script.verbatim_quote.text
        qi = find_phrase(words, " ".join(_tok(q)[:4]))
        if qi is not None:
            need, got, i = len(_tok(q)), 0, qi
            while i < len(words) and got < need:
                got += len(_tok(words[i].word)) or 1
                quote_words.append(i)
                i += 1
    hosts, used = [], []
    for k, (sc, (start, end, _)) in enumerate(zip(script.scenes, times)):
        sid = f"s{k + 1:02d}-{sc.template}"
        host_start = 0.0 if k == 0 else max(0.0, start - TRANSITION_S * 0.5)
        host_end = duration if k == len(times) - 1 else end + TRANSITION_S
        dur = round(min(duration, host_end) - host_start, 3)
        kind = sc.transition if sc.transition in theme.transitions else theme.transitions[k % len(theme.transitions)]
        sc = sc.model_copy(update={"transition": kind})
        qw = quote_words if sc.template == "quote" else []
        vals = scene_values(sid, sc, theme, script, words, host_start, dur, k == 0, qw)
        (proj / "compositions" / f"{sid}.html").write_text(fill(TEMPLATES / f"{sc.template}.html", vals), encoding="utf-8")
        hosts.append(
            f'      <div id="{sid}" data-composition-id="{sid}" data-composition-src="compositions/{sid}.html" data-start="{host_start:.3f}" '
            f'data-duration="{dur:.3f}" data-track-index="{1 + k % 2}" data-track-kind="graphics" data-width="{W}" data-height="{H}" '
            f'style="z-index: {10 + k}"></div>'
        )
        used.append({"scene": sid, "template": sc.template, "transition": kind, "start": round(host_start, 3), "duration": dur})
    hidden = set(quote_words) if any(sc.template == "quote" for sc in script.scenes) else set()
    groups = caption_groups(words, hidden, duration)
    common = {"W": str(W), "H": str(H), "DURATION": f"{duration:.3f}", "FPS": str(fps), "TITLE": html.escape(script.title)}
    (proj / "compositions" / "captions.html").write_text(fill(TEMPLATES / "captions.html", common | {"GROUPS": captions_html(groups, words)}), encoding="utf-8")
    (proj / "index.html").write_text(fill(TEMPLATES / "index.html", common | {"THEME_CSS": theme_css(theme), "SCENE_HOSTS": "\n".join(hosts)}), encoding="utf-8")
    return {"scenes": used, "caption_groups": len(groups)}


def short_hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:8]
