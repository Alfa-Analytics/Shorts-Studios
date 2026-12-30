"""Stage style for studio shorts (studio.motion: stage; owner 2026-12-28, "align the graphics and motions" with the
reference shorts the owner showed).

The whole short plays on ONE stage that never cuts: the ground (a vignette and a floor spot) is drawn once at the
root, and only the objects change. A HERO object (the short's recurring cut-out) stands still at the bottom-centre;
above it a PANEL (what this beat is about) FLIPS in place on the Y axis at every beat (~0.36 s, motion blur). A new
hero sinks out and the next rises with a small bounce (a section change). Things that happen on a cue word POP in on
that word. The camera only pushes in slowly over the whole short (linear in time, so it never jumps at a cut).

Captions (studio.captions: top2) sit at the top, at most two lines: each word sharpens out of a blur as it is spoken,
the previous line dims above the current one, and one key word per line gets a selection box with corner handles.

Only the theme's CSS variables are used: no colour or font is named here.
"""

from __future__ import annotations

import html
import itertools
import re
from collections import Counter

from pipeline import library

W, H = 1080, 1920
FLIP_H = 0.18  # half of a panel flip: scenes overlap by 2 * FLIP_H, centred on each cut
ON_AT_START = 0.25  # a layer due within this of its scene's start is "on at the start" (it takes part in the change)
PUSH = 0.045  # the camera's slow push over the whole short (scale 1 -> 1 + PUSH)
ORIGIN = "540px 1100px"

# object boxes (centre x, centre y, size) in the 1080x1920 frame. Captions own y ~250-420 (top band; the current line
# sits inside the 4:5 feed preview that starts at y 285), the section label y ~450-495, the platforms' buttons the bottom ~280 px.
HERO = (540, 1300, 740)
SOLO = (540, 1060, 820)
PANELS = {
    True: {1: [(540, 790, 560)], 2: [(300, 840, 470), (780, 840, 470)], 3: [(200, 860, 330), (540, 860, 330), (880, 860, 330)]},
    False: {1: [SOLO], 2: [(300, 1000, 480), (780, 1000, 480)], 3: [(200, 1000, 340), (540, 1000, 340), (880, 1000, 340)]},
}  # fmt: skip
LABEL_TOP = 446
OBJECT_TYPES = ("cutout", "illustration", "clip")

CSS = """
      /* stage style (pipeline/stage.py): one ground for the whole short, scenes are transparent over it */
      .sc-scene { background: transparent; }
      #stage-ground { position: absolute; inset: 0; z-index: 1; pointer-events: none;
        background: radial-gradient(ellipse 92% 62% at 50% 44%, color-mix(in srgb, var(--feature) 16%, var(--ground)) 0%, var(--ground) 58%,
                    color-mix(in srgb, var(--ink) 55%, var(--ground)) 100%); }
      #stage-floor { position: absolute; left: 150px; top: 1560px; width: 780px; height: 150px; z-index: 2; pointer-events: none;
        background: radial-gradient(ellipse at 50% 50%, color-mix(in srgb, var(--ink) 52%, transparent) 0%, transparent 68%); }
      .st-obj .dp img, .st-obj .art-box { position: absolute; inset: 0; width: 100%; height: 100%; object-fit: contain; }
      .st-obj.deep img, .st-obj.deep .art-box { filter: drop-shadow(0 30px 34px color-mix(in srgb, var(--ink) 45%, transparent)); }
      .st-obj.panel img, .st-obj.panel .art-box { filter: drop-shadow(0 22px 30px color-mix(in srgb, var(--ink) 40%, transparent)); }
      .st-label { left: 90px; width: 900px; text-align: center; font-family: var(--font-label); font-size: 38px; font-weight: 700;
        letter-spacing: 0.12em; text-transform: uppercase; line-height: 1.15; color: var(--accent);
        text-shadow: 0 0.06em 0.4em color-mix(in srgb, var(--ground) 85%, transparent); }
      .st-number { left: 0; width: 100%; text-align: center; font-family: var(--font-number, var(--font-display)); line-height: 1;
        color: var(--text); text-shadow: 0 0.04em 0.3em color-mix(in srgb, var(--ink) 50%, transparent); }
"""
MARKUP = '      <div id="stage-ground" data-layout-ignore></div>\n      <div id="stage-floor" data-layout-ignore></div>'


def objects(s) -> list:
    objs = [ly for ly in s.layers if ly.type in OBJECT_TYPES]
    return objs or [ly for ly in s.layers if ly.type == "photo"][:1]  # a lone scene photo still shows, as an object


def hero_key(scenes) -> str | None:
    """The short's recurring object: the cut-out key seen in the most scenes (at least two)."""
    seen = Counter()
    for s in scenes:
        keys = {ly.consistency_key for ly in s.layers if ly.type == "cutout" and ly.consistency_key}
        seen.update(keys)
    if not seen:
        for s in scenes:
            seen.update({ly.consistency_key for ly in objects(s) if ly.consistency_key})
    key, n = seen.most_common(1)[0] if seen else (None, 0)
    return key if n >= 2 else None


def roles(s, hk: str | None) -> dict[str, tuple]:
    """role -> (layer, box). Roles: hero (the recurring object), p0..p2 (panels), solo (one non-hero object)."""
    objs = objects(s)
    hero = next((ly for ly in objs if hk and ly.consistency_key == hk), None)
    if hero is None and len(objs) >= 2:
        hero = next((ly for ly in objs if ly.type == "cutout"), None)
    rest = [ly for ly in objs if ly is not hero][:3]
    out: dict[str, tuple] = {}
    if hero is not None:
        out["hero"] = (hero, HERO)  # always the same place, so it can stay put across cuts
    boxes = PANELS[hero is not None].get(len(rest), [])
    for i, (ly, box) in enumerate(zip(rest, boxes)):
        out["solo" if hero is None and len(rest) == 1 else f"p{i}"] = (ly, box)
    return out


def _sig(ly) -> tuple:
    return (ly.consistency_key, library.vkey(ly.variant, ly.asset_query))


def change(role: str, a: tuple | None, b: tuple | None) -> str:
    """How role `role` goes from (layer, box) a to b at a cut: stay | morph (the hero changes state: cross-fade in place)
    | flip (a panel turns to its next content) | swap (a sinks, b rises) | in | out."""
    if a is None and b is None:
        return "none"
    if a is None:
        return "in"
    if b is None:
        return "out"
    (la, ba), (lb, bb) = a, b
    if ba != bb:
        return "swap"
    if _sig(la) == _sig(lb):
        return "stay"
    if role == "hero":  # the base never turns over: a new state cross-fades, a different hero is a section change
        return "morph" if la.consistency_key == lb.consistency_key else "swap"
    return "flip"


def on_at_start(ly, s) -> bool:
    return ly.at is None or ly.at <= s.start + ON_AT_START


def _local(t: float, host_start: float) -> float:
    return max(0.0, t - host_start)


def scale_at(t: float, total: float) -> float:
    return 1 + PUSH * max(0.0, min(1.0, t / max(total, 0.1)))


def scene_parts(scenes: list, k: int, sid: str, host_start: float, dur: float, files: dict, total: float,
                hk: str | None, quote_text: str | None = None, landed_by: float = 0.8) -> tuple[str, str]:  # fmt: skip
    """Markup + GSAP for scene k on the stage. Local time 0 = host_start."""
    from pipeline.svgart import place

    s = scenes[k]
    prev, nxt = (scenes[k - 1] if k else None), (scenes[k + 1] if k + 1 < len(scenes) else None)
    mine = roles(s, hk)
    before = roles(prev, hk) if prev else {}
    after = roles(nxt, hk) if nxt else {}
    cut_in = _local(s.start, host_start)  # the cut this scene arrives on (local)
    cut_out = _local(nxt.start, host_start) if nxt else None  # the cut it leaves on
    d = 1 if k % 2 == 0 else -1
    parts, js = [], []

    def obj_html(lid: str, ly, box, role: str) -> str:
        cx, cy, size = box
        f = files.get(_sig(ly)) if ly.consistency_key else None
        if f and f.lstrip().startswith("<svg"):
            inner = f'<div class="art-box">{place(f, lid)}</div>'
        elif f:
            inner = f'<img src="assets/el/{f}" alt="">'
        else:
            inner = (f'<div class="ly-placeholder">{html.escape(ly.consistency_key or ly.id)}<br>'
                     f'<small>{html.escape(ly.variant or "")}</small></div>')  # fmt: skip
        cls = "deep" if role == "hero" else "panel"
        z = 20 if role == "hero" else 30
        return (f'<div id="{lid}" class="ly st-obj {cls}" style="left:{cx - size / 2:.0f}px; top:{cy - size / 2:.0f}px; '
                f'width:{size:.0f}px; height:{size:.0f}px; z-index:{z}"><div id="{lid}-fl" class="fly"><div class="dp">{inner}</div></div></div>')  # fmt: skip

    for role, (ly, box) in mine.items():
        lid = f"{sid}-{ly.id}"
        fl = f"#{lid}-fl"
        parts.append(obj_html(lid, ly, box, role))
        at = _local(ly.at, host_start) if ly.at is not None else cut_in
        if not on_at_start(ly, s):  # it happens on its cue word: a pop, exactly then
            js.append(f"tl.set('{fl}',{{opacity:0}},0);")
            js.append(f"tl.fromTo('{fl}',{{opacity:0,scale:0.35,filter:'blur(8px)'}},{{opacity:1,scale:1,filter:'blur(0px)',"
                      f"duration:0.42,ease:'back.out(2.2)'}},{at:.3f});")  # fmt: skip
        elif k == 0:
            if (ly.at or 0) <= landed_by:  # the thumbnail shows the stage already set
                js.append(f"tl.set('{fl}',{{opacity:1}},0);")
            else:
                js.append(f"tl.fromTo('{fl}',{{opacity:0,y:150,scale:0.86}},{{opacity:1,y:0,scale:1,duration:0.55,ease:'back.out(1.6)'}},{at:.3f});")
        else:
            how = change(role, before.get(role), (ly, box))
            if how == "stay":
                js.append(f"tl.set('{fl}',{{opacity:1}},0);")
            elif how == "morph":  # fades in over the old state, which holds underneath until the host ends
                js.append(f"tl.fromTo('{fl}',{{opacity:0,scale:0.97}},{{opacity:1,scale:1,duration:{2 * FLIP_H:.2f},ease:'power1.inOut'}},0);")
            elif how == "flip":  # edge-on at the cut, then turns to face us
                js.append(f"tl.set('{fl}',{{opacity:0}},0);")
                js.append(f"tl.set('{fl}',{{opacity:1,rotationY:{-90 * d},filter:'blur(8px)'}},{cut_in:.3f});")
                js.append(f"tl.to('{fl}',{{rotationY:0,filter:'blur(0px)',duration:{FLIP_H:.2f},ease:'power2.out'}},{cut_in:.3f});")
            else:  # in / swap: rises with a small bounce from below
                t = max(0.0, cut_in - FLIP_H)
                js.append(f"tl.fromTo('{fl}',{{opacity:0,y:150,scale:0.86}},{{opacity:1,y:0,scale:1,duration:0.55,ease:'back.out(1.6)'}},{t:.3f});")
        if cut_out is not None:
            nb = after.get(role)
            how = change(role, (ly, box), nb if nb and on_at_start(nb[0], nxt) else None)
            if how == "flip":
                t = max(0.0, cut_out - FLIP_H)
                js.append(f"tl.to('{fl}',{{rotationY:{90 * -d},filter:'blur(8px)',duration:{FLIP_H:.2f},ease:'power2.in'}},{t:.3f});")
                js.append(f"tl.set('{fl}',{{opacity:0}},{cut_out:.3f});")
            elif how in ("swap", "out"):
                t = max(0.0, cut_out - FLIP_H)
                js.append(f"tl.to('{fl}',{{opacity:0,y:130,scale:0.9,duration:0.3,ease:'power2.in'}},{t:.3f});")
            # stay: held to the end of the host; the next scene shows the same picture in the same place

    has_panel = any(r != "hero" for r in mine)
    prev_text = next((ly.text for ly in (prev.layers if prev else []) if ly.type == "text"), None)
    next_text = next((ly.text for ly in (nxt.layers if nxt else []) if ly.type == "text"), None)
    for ly in s.layers:
        lid = f"{sid}-{ly.id}"
        at = _local(ly.at, host_start) if ly.at is not None else cut_in
        if ly.type == "text" and ly.text:
            number = s.template == "big-number"
            text = quote_text if s.template == "quote" and quote_text else ly.text
            if number and not has_panel:  # shown huge where the panel goes (over the hero's head), or centred without a hero
                size = max(120, min(300, int(900 / (0.62 * max(len(text), 1)))))
                cy = PANELS[True][1][0][1] if "hero" in mine else SOLO[1]
                parts.append(f'<div id="{lid}" class="ly st-number" style="top:{cy - size // 2}px; font-size:{size}px; z-index:40">{html.escape(text.upper())}</div>')
                js.append(f"tl.fromTo('#{lid}',{{opacity:0,scale:0.4}},{{opacity:1,scale:1,duration:0.45,ease:'back.out(2)'}},{at:.3f});")
            else:
                parts.append(f'<div id="{lid}" class="ly st-label" style="top:{LABEL_TOP}px; z-index:40">{html.escape(text)}</div>')
                if k and text == prev_text and on_at_start(ly, s):
                    js.append(f"tl.set('#{lid}',{{opacity:1}},0);")
                elif k == 0 and (ly.at or 0) <= landed_by:
                    js.append(f"tl.set('#{lid}',{{opacity:1}},0);")
                else:
                    js.append(f"tl.fromTo('#{lid}',{{opacity:0,y:14,filter:'blur(10px)'}},{{opacity:1,y:0,filter:'blur(0px)',"
                              f"duration:0.32,ease:'power2.out'}},{at:.3f});")  # fmt: skip
            if cut_out is not None and (text != next_text or number):
                js.append(f"tl.to('#{lid}',{{opacity:0,filter:'blur(8px)',duration:0.16,ease:'power1.in'}},{max(0.0, cut_out - FLIP_H):.3f});")
        elif ly.type == "svg" and ly.svg_d:
            stroke = {"accent": "st-accent", "ink": "st-ink"}.get(ly.stroke or "line", "st-line")
            parts.append(f'<svg id="{lid}" class="ly ly-svg" width="{W}" height="{H}" style="z-index:35"><path id="{lid}-p" class="{stroke}" d="{html.escape(ly.svg_d)}"/></svg>')
            js.append(f"(function(){{const p=document.querySelector('#{lid}-p'); if(!p) return; const L=p.getTotalLength();"
                      f" tl.fromTo(p,{{strokeDasharray:L,strokeDashoffset:L}},{{strokeDashoffset:0,duration:0.6,ease:'power2.inOut'}},{at:.3f});}})();")  # fmt: skip
            if cut_out is not None:
                js.append(f"tl.to('#{lid}',{{opacity:0,duration:0.15}},{max(0.0, cut_out - FLIP_H):.3f});")
    # the camera: one slow push over the whole short, linear in time, so the scenes' pushes join without a jump
    he = host_start + dur
    js.append(f"tl.fromTo('#{sid}-cam',{{scale:{scale_at(host_start, total):.4f}}},{{scale:{scale_at(he, total):.4f},duration:{dur:.3f},"
              f"ease:'none',transformOrigin:'{ORIGIN}'}},0);")  # fmt: skip
    return "\n".join("        " + p for p in parts), "\n      ".join(js)


# ------------------------------------------------------------------------------------------------ top captions

TOP_MAX_WORDS, TOP_MAX_CHARS, TOP_WIDTH, TOP_CHAR_EM = 4, 24, 920, 0.6
DIM_GAP = 0.8  # the previous line stays (dimmed) above the new one when the voice pauses less than this between them


_SMALL_WORDS = {"a", "an", "the", "to", "of", "in", "on", "at", "for", "and", "or", "but", "by", "with", "from", "as",
                "that", "its", "their", "your", "our", "into", "than", "is", "are", "was", "were"}


def _balanced_lines(words, idx: list[int]) -> list[list[int]]:
    """Split one phrase into the fewest lines that fit (<= TOP_MAX_WORDS words, <= TOP_MAX_CHARS characters), with
    even lengths, never ending a line on a small word and never leaving one word alone when the phrase has more."""
    n = len(idx)
    if n == 0:
        return []
    lens = [len(words[i].word) for i in idx]
    plain = [re.sub(r"[^\w'-]", "", words[i].word).lower() for i in idx]

    def width(a, b):  # characters of words a..b-1 with their spaces
        return sum(lens[a:b]) + (b - a - 1)

    best, best_cost = None, None
    for k in range(1, n + 1):
        for cuts in itertools.combinations(range(1, n), k - 1):
            bounds = (0, *cuts, n)
            parts = [(bounds[j], bounds[j + 1]) for j in range(k)]
            if any(b - a > TOP_MAX_WORDS or (width(a, b) > TOP_MAX_CHARS and b - a > 1) for a, b in parts):
                continue
            ws = [width(a, b) for a, b in parts]
            cost = max(ws) - min(ws)
            cost += sum(40 for a, b in parts[:-1] if plain[b - 1] in _SMALL_WORDS)  # a line ending on "an", "the", "to" ...
            cost += sum(25 for a, b in parts if b - a == 1 and n > 1 and not words[idx[a]].word.rstrip().endswith((".", "?", "!")))
            if best_cost is None or cost < best_cost:
                best, best_cost = parts, cost
        if best is not None:
            break  # the fewest lines that fit wins; more lines are only tried when none fits
    return [idx[a:b] for a, b in best]


def top_groups(words, duration: float) -> list[dict]:
    """Caption lines of 1-4 words: break at a sentence end, a pause of 300 ms, 4 words or 24 characters. Each line is
    current from `start` until the next line starts, then (if the voice ran straight on) dims above it until the line
    after that starts; `duration` covers the whole time it is on screen."""
    # phrases first (a sentence end or a pause of 300 ms always breaks), then each phrase is split into balanced lines
    # that never end on a small word ("talks to an / AI coding" reads badly: "Everyone talks / to an AI coding agent")
    phrases, cur = [], []
    for i, w in enumerate(words):
        if cur and (w.sentence != words[cur[-1]].sentence or w.start - words[cur[-1]].end > 0.3):
            phrases.append(cur)
            cur = []
        cur.append(i)
    if cur:
        phrases.append(cur)
    lines = [ln for ph in phrases for ln in _balanced_lines(words, ph)]
    starts = [max(0.1, words[g[0]].start - 0.08) for g in lines]
    out = []
    for gi, g in enumerate(lines):
        start = starts[gi]
        last_end = min(duration - 0.05, words[g[-1]].end + 0.3)  # leaves with the voice (captionsync: <= 0.6 s over silence)
        nxt = starts[gi + 1] if gi + 1 < len(lines) else None
        dims = nxt is not None and words[lines[gi + 1][0]].start - words[g[-1]].end < DIM_GAP
        if nxt is None:
            leave = last_end
        elif dims:
            leave = starts[gi + 2] if gi + 2 < len(lines) else min(duration - 0.05, words[lines[gi + 1][-1]].end + 0.3)
        else:
            leave = nxt
        out.append({"words": g, "start": round(start, 3), "duration": round(max(0.3, leave + 0.22 - start), 3),
                    "next": round(nxt, 3) if nxt is not None else None, "dims": bool(dims), "leave": round(leave, 3)})
    for gi, g in enumerate(out):  # never past the video's end
        g["duration"] = round(min(g["duration"], duration - g["start"]), 3)
    return out


def key_index(words, idx: list[int]) -> int | None:
    """The ONE word of a line that gets the selection box: a number, else a name, else the longest word of 6+ letters."""
    core = [(i, re.sub(r"[^\w'-]", "", words[i].word)) for i in idx]
    for i, c in core:
        if re.search(r"\d", c):
            return i
    for n, (i, c) in enumerate(core):
        first = i == 0 or words[i - 1].sentence != words[i].sentence
        if c[:1].isupper() and not first and len(c) > 1:
            return i
    best = max(core, key=lambda x: len(x[1]), default=(None, ""))
    return best[0] if len(best[1]) >= 6 else None


def top_captions_html(groups: list[dict], words) -> str:
    out = []
    for gi, grp in enumerate(groups):
        g = grp["words"]
        key = key_index(words, g)
        chars = sum(len(words[i].word) + 1 for i in g)
        size = max(52, min(70, int(TOP_WIDTH / (TOP_CHAR_EM * max(chars, 1)))))
        spans = []
        for i in g:
            w = html.escape(words[i].word)
            box = '<span class="hl"><i class="hd a"></i><i class="hd b"></i><i class="hd c"></i><i class="hd d"></i></span>' if i == key else ""
            spans.append(f'<span class="tw{" key" if i == key else ""}" data-t0="{words[i].start:.3f}" data-t1="{words[i].end:.3f}">{box}{w}</span>')
        nxt = "" if grp["next"] is None else f' data-next="{grp["next"]}"'
        out.append(f'    <div id="cap-g{gi}" class="clip tcap" data-start="{grp["start"]}" data-duration="{grp["duration"]}" data-track-index="0"'
                   f'{nxt} data-dims="{1 if grp["dims"] else 0}" data-leave="{grp["leave"]}">'
                   f'<div class="tcap-in" style="font-size:{size}px">{" ".join(spans)}</div></div>')  # fmt: skip
    return "\n".join(out)
