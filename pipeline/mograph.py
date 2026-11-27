"""Motion graphics layer (studio): animated information graphics over the scenes, under the captions.

A short's motion graphics are a list of items (studio/<sid>/edits.json "mograph"), each a generic component placed on
the edited timeline: {"kind": "counter-dots", "start": 0.2, "end": 2.1, "y": 740, ...params}. This module turns the
list into one HyperFrames sub-composition (compositions/mograph.html) that the root mounts between the scene hosts and
the caption host. Nothing here is about a topic: every component takes its numbers and words from the item, and every
colour and font is a theme CSS variable.

HyperFrames contract (skills/hyperframes): each item is a `.clip` host with data-start/data-duration; GSAP only ever
animates children (never visibility on a clip, never a CSS-transformed element); everything is a function of the one
paused timeline; numbers count with tabular figures; arrivals ease out long (expo/power4), exits are ~40% shorter.
"""

from __future__ import annotations

import hashlib
import html as H
import re

KINDS = ["counter-dots", "waffle", "timeline", "badge", "ledger", "min-bar", "tiles", "strike", "flow", "gauge", "deal", "days", "compare"]
W, HGT = 1080, 1920

CSS = """
    #root { position: absolute; inset: 0; }
    .mg-host { position: absolute; inset: 0; pointer-events: none; }
    .mg { position: absolute; left: 50%; transform: translate(-50%, -50%); }
    .mg-in { will-change: transform, opacity, filter; }
    .mg-panel { background: color-mix(in srgb, var(--ground) 80%, transparent); border: 1.5px solid color-mix(in srgb, var(--line) 60%, transparent);
                border-radius: 26px; padding: 26px 34px; backdrop-filter: blur(16px); box-shadow: 0 18px 50px rgba(0,0,0,.35); color: var(--text); }
    .mg-num { font-family: var(--font-number); font-variant-numeric: tabular-nums; color: var(--accent); line-height: 1; letter-spacing: .01em; }
    .mg-label { font-family: var(--font-caption); font-weight: 800; text-transform: uppercase; letter-spacing: .04em; font-size: 36px; line-height: 1.12; }
    .mg-foot { font-family: var(--font-label); font-size: 28px; color: color-mix(in srgb, var(--text) 72%, transparent); letter-spacing: .01em; margin-top: 14px; }
    .mg-row { display: flex; align-items: center; gap: 22px; }
    .mg-col { display: flex; flex-direction: column; gap: 8px; }
    .mg-dots { display: grid; gap: 9px; margin-top: 18px; }
    .mg-dots i { display: block; width: 20px; height: 20px; border-radius: 50%; background: var(--accent); }
    .mg-waffle { display: grid; gap: 6px; }
    .mg-waffle i { display: block; width: 28px; height: 28px; border-radius: 5px; background: color-mix(in srgb, var(--line) 45%, transparent); }
    .mg-waffle i.lit { background: var(--accent); box-shadow: 0 0 18px color-mix(in srgb, var(--accent) 70%, transparent); }
    .mg-axis { position: relative; width: 820px; height: 150px; margin-top: 10px; }
    .mg-axis .ln { position: absolute; left: 50px; right: 50px; top: 70px; height: 5px; border-radius: 3px; background: color-mix(in srgb, var(--text) 75%, transparent); transform-origin: 0 50%; }
    .mg-axis .tk { position: absolute; top: 58px; width: 4px; height: 29px; margin-left: -2px; background: color-mix(in srgb, var(--text) 75%, transparent); }
    .mg-axis .yr { position: absolute; top: 98px; width: 120px; margin-left: -60px; text-align: center; font-family: var(--font-label); font-size: 28px; color: color-mix(in srgb, var(--text) 80%, transparent); }
    .mg-axis .ph { position: absolute; left: 50px; top: 0; width: 0; height: 0; }
    .mg-axis .ph b { position: absolute; left: -15px; top: 57px; width: 30px; height: 30px; border-radius: 50%; background: var(--accent); box-shadow: 0 0 22px var(--accent); }
    .mg-axis .ph s { position: absolute; left: -1.5px; top: 14px; width: 3px; height: 44px; background: var(--accent); }
    .mg-axis .ph em { position: absolute; left: -90px; top: -40px; width: 180px; text-align: center; font-style: normal; font-family: var(--font-number); font-size: 50px; color: var(--accent); font-variant-numeric: tabular-nums; }
    .mg-ledger .rw { display: flex; align-items: center; gap: 16px; height: 46px; }
    .mg-ledger .bar { height: 16px; border-radius: 8px; background: color-mix(in srgb, var(--text) 55%, transparent); transform-origin: 0 50%; }
    .mg-ledger .ck { width: 34px; height: 34px; }
    .mg-bar { position: relative; width: 800px; height: 46px; margin-top: 18px; }
    .mg-bar .full { position: absolute; left: 0; top: 0; height: 46px; width: 520px; border-radius: 10px; background: var(--accent); transform-origin: 0 50%; }
    .mg-bar .ext { position: absolute; left: 524px; top: 0; height: 46px; width: 276px; border-radius: 10px; border: 3px dashed color-mix(in srgb, var(--accent) 80%, transparent); transform-origin: 0 50%; }
    .mg-bar .tag { position: absolute; top: 58px; font-family: var(--font-label); font-size: 28px; color: color-mix(in srgb, var(--text) 80%, transparent); }
    .mg-tiles { display: grid; grid-template-columns: repeat(2, 400px); gap: 16px; }
    .mg-tile { height: 112px; border-radius: 16px; border: 3px solid var(--accent); background: color-mix(in srgb, var(--ground) 88%, transparent);
               display: flex; align-items: center; gap: 18px; padding: 0 22px; }
    .mg-tile .ix { font-family: var(--font-number); font-size: 64px; color: var(--accent); line-height: 1; }
    .mg-tile .nm { font-family: var(--font-caption); font-weight: 800; font-size: 30px; text-transform: uppercase; color: var(--text); }
    .mg-note { margin-top: 18px; text-align: center; }
    .mg-strike { position: relative; display: inline-block; font-family: var(--font-number); font-size: 132px; line-height: 1; color: var(--text); }
    .mg-strike .x { position: absolute; left: -12px; right: -12px; top: 50%; height: 12px; margin-top: -6px; background: var(--accent); border-radius: 6px; transform-origin: 0 50%; }
    .mg-stamp { display: inline-block; font-family: var(--font-number); font-size: 112px; line-height: 1; color: var(--mg-on-accent, var(--ink)); background: var(--accent); padding: 10px 26px 4px; border-radius: 14px; margin-top: 22px; }
    .mg-flow { position: relative; width: 940px; height: 320px; }
    .mg-node { position: absolute; top: 56px; width: 220px; height: 96px; margin-left: -110px; border-radius: 48px; border: 3px solid var(--text);
               background: color-mix(in srgb, var(--ground) 90%, transparent); display: flex; align-items: center; justify-content: center;
               font-family: var(--font-caption); font-weight: 800; font-size: 34px; letter-spacing: .03em; color: var(--text); }
    .mg-node.hot { border-color: var(--accent); color: var(--accent); }
    .mg-edge { position: absolute; top: 102px; height: 5px; background: var(--accent); transform-origin: 0 50%; border-radius: 3px; }
    .mg-edge::after { content: ""; position: absolute; right: -4px; top: -9px; border-left: 20px solid var(--accent); border-top: 11px solid transparent; border-bottom: 11px solid transparent; }
    .mg-elab { position: absolute; top: 6px; width: 180px; margin-left: -90px; text-align: center; font-family: var(--font-label); font-size: 28px; color: var(--accent); }
    .mg-break { position: absolute; top: 72px; width: 64px; height: 64px; margin-left: -32px; }
    .mg-ret { position: absolute; left: 115px; top: 156px; width: 710px; height: 150px; }
    .mg-gauge { position: relative; width: 520px; height: 300px; }
    .mg-gauge .nd { position: absolute; left: 254px; top: 60px; width: 12px; height: 200px; border-radius: 6px; background: var(--text); transform-origin: 50% 100%; }
    .mg-gauge .hub { position: absolute; left: 238px; top: 238px; width: 44px; height: 44px; border-radius: 50%; background: var(--text); }
    .mg-gauge .lo, .mg-gauge .hi { position: absolute; top: 258px; font-family: var(--font-label); font-size: 28px; color: color-mix(in srgb, var(--text) 80%, transparent); }
    .mg-deal { width: 520px; padding: 28px 34px; border-radius: 18px; background: var(--bg-light); color: var(--ink); }
    .mg-deal .t { font-family: var(--font-number); font-size: 60px; line-height: 1; }
    .mg-deal .l { height: 12px; border-radius: 6px; background: color-mix(in srgb, var(--ink) 30%, transparent); margin-top: 18px; transform-origin: 0 50%; }
    .mg-deal .sg { display: flex; align-items: flex-end; gap: 16px; margin-top: 26px; }
    .mg-deal .sl { flex: 1; height: 3px; background: var(--ink); }
    .mg-prog { height: 4px; width: 42%; margin: 14px auto 0; border-radius: 2px; background: var(--accent); opacity: .75; transform-origin: 0 50%; }
    .mg-days { display: grid; gap: 8px; margin-top: 16px; }
    .mg-days i { display: block; width: 46px; height: 46px; border-radius: 9px; background: color-mix(in srgb, var(--text) 62%, transparent); }
    .mg-days i.p { background: var(--accent); box-shadow: 0 0 16px color-mix(in srgb, var(--accent) 60%, transparent); }
    .mg-days i.dash { background: transparent; border: 3px dashed var(--accent); }
    .mg-swap { position: relative; display: grid; }
    .mg-swap > * { grid-area: 1 / 1; }
    .mg-cmp { display: flex; align-items: center; gap: 22px; }
    .mg-pill { position: relative; padding: 18px 28px; border-radius: 22px; border: 3px solid var(--text); background: color-mix(in srgb, var(--ground) 90%, transparent);
               font-family: var(--font-caption); font-weight: 800; font-size: 40px; text-transform: uppercase; letter-spacing: .02em; color: var(--text); white-space: nowrap; }
    .mg-pill.hot { border-color: var(--accent); color: var(--accent); }
    .mg-pill .x { position: absolute; left: 14px; right: 14px; top: 50%; height: 8px; margin-top: -4px; border-radius: 4px; background: var(--accent); transform-origin: 0 50%; }
    .mg-sym { font-family: var(--font-number); font-size: 96px; line-height: 1; color: var(--accent); }
    .mg-subs { display: flex; justify-content: space-between; margin-top: 14px; }
"""


def _esc(x) -> str:
    return H.escape(str(x))


def _fmt(n: float) -> str:
    return f"{int(round(n)):,}"


def _seeded(key: str, k: int) -> float:
    return int(hashlib.sha1(f"{key}:{k}".encode()).hexdigest()[:8], 16) / 0xFFFFFFFF


def _count_js(sel: str, a: float, b: float, t: float, dur: float, prefix: str = "", suffix: str = "", ease: str = "power2.out") -> str:
    """A count-up that is a pure function of timeline time (fromTo, explicit start value)."""
    return (f"(function(){{const el=document.querySelector('{sel}');const o={{v:{a}}};"
            f"tl.fromTo(o,{{v:{a}}},{{v:{b},duration:{dur:.2f},ease:'{ease}',onUpdate:function(){{el.textContent='{prefix}'+Math.round(o.v).toLocaleString('en-US')+'{suffix}';}}}},{t:.3f});}})();")


def _enter(sel: str, t: float, kind: str = "rise") -> str:
    if kind == "blur":
        return f"tl.fromTo('{sel}',{{opacity:0,filter:'blur(10px)'}},{{opacity:1,filter:'blur(0px)',duration:0.35,ease:'power2.out'}},{t:.3f});"
    if kind == "pop":
        return f"tl.fromTo('{sel}',{{opacity:0,scale:0.86}},{{opacity:1,scale:1,duration:0.55,ease:'back.out(1.4)'}},{t:.3f});"
    return f"tl.fromTo('{sel}',{{opacity:0,y:36,filter:'blur(8px)'}},{{opacity:1,y:0,filter:'blur(0px)',duration:0.55,ease:'expo.out'}},{t:.3f});"


def _exit(sel: str, end: float) -> str:
    return f"tl.to('{sel}',{{opacity:0,y:-22,scale:0.97,filter:'blur(8px)',duration:0.24,ease:'power3.in'}},{max(0.0, end - 0.26):.3f});"


def _svg_check(cls: str, size: int = 34) -> str:
    return (f'<svg class="{cls}" viewBox="0 0 34 34" width="{size}" height="{size}"><circle cx="17" cy="17" r="15" fill="none" stroke="var(--accent)" stroke-width="3"/>'
            f'<path d="M10 17.5 L15 22.5 L24.5 12" fill="none" stroke="var(--accent)" stroke-width="3.5" stroke-linecap="round" stroke-linejoin="round" pathLength="1" '
            f'stroke-dasharray="1" stroke-dashoffset="1" opacity="0"/></svg>')  # fmt: skip


# --- components: each returns (inner html, js) for item id `i` (times are absolute) -------------------------------


def counter_dots(i: str, it: dict, s: float, e: float) -> tuple[str, str]:
    n, cols = int(it.get("dots", 250)), int(it.get("cols", 25))
    dots = "".join("<i></i>" for _ in range(n))
    head = (f'<span class="mg-num" id="{i}-n" style="font-size:118px">0</span><span class="mg-label" style="max-width:330px">{_esc(it.get("label", ""))}</span>'
            if it.get("number", True) else f'<span class="mg-label" style="font-size:44px">{_esc(it.get("label", ""))}</span>')  # fmt: skip
    html = (f'<div class="mg-panel"><div class="mg-row">{head}</div>'
            f'<div class="mg-dots" style="grid-template-columns:repeat({cols},20px)">{dots}</div>'
            f'<div class="mg-foot">{_esc(it.get("unit", ""))}{(" · " + _esc(it["source"])) if it.get("source") else ""}</div></div>')  # fmt: skip
    fill = min(1.3, max(0.6, (e - s) - 0.8))
    js = _enter(f"#{i}-in", s) + (_count_js(f"#{i}-n", 0, float(it.get("value", 0)), s + 0.15, fill) if it.get("number", True) else "")
    js += f"tl.fromTo('#{i} .mg-dots i',{{scale:0,opacity:0}},{{scale:1,opacity:1,duration:0.16,ease:'back.out(2)',stagger:{fill / max(1, n):.4f}}},{s + 0.2:.3f});"
    return html, js


def waffle(i: str, it: dict, s: float, e: float) -> tuple[str, str]:
    cells, cols = int(it.get("cells", 100)), int(it.get("cols", 10))
    lit = set(int(x) for x in it.get("lit", [cells - 1]))
    grid = "".join(f'<i class="{"lit" if k in lit else ""}" data-k="{k}"></i>' for k in range(cells))
    html = (f'<div class="mg-panel mg-row" style="gap:36px"><div class="mg-waffle" style="grid-template-columns:repeat({cols},28px)">{grid}</div>'
            f'<div class="mg-col"><span class="mg-num" id="{i}-big" style="font-size:150px">{_esc(it.get("big", ""))}</span>'
            f'<span class="mg-label" style="max-width:300px">{_esc(it.get("label", ""))}</span>'
            f'<span class="mg-foot">{_esc(it.get("source", ""))}</span></div></div>')  # fmt: skip
    js = _enter(f"#{i}-in", s)
    each = float(it.get("build", 0.5)) / max(1, cells)  # seconds to build the whole grid
    js += f"tl.fromTo('#{i} .mg-waffle i:not(.lit)',{{opacity:0,scale:0.4}},{{opacity:1,scale:1,duration:0.2,ease:'power2.out',stagger:{each:.4f}}},{s + 0.15:.3f});"
    t = s + 0.15 + each * cells + 0.15
    js += f"tl.fromTo('#{i} .mg-waffle i.lit',{{opacity:0,scale:2.4}},{{opacity:1,scale:1,duration:0.5,ease:'expo.out'}},{t:.3f});"
    js += f"tl.fromTo('#{i}-big',{{opacity:0,filter:'blur(12px)'}},{{opacity:1,filter:'blur(0px)',duration:0.3,ease:'power2.out'}},{t + 0.15:.3f});"
    return html, js


def timeline(i: str, it: dict, s: float, e: float) -> tuple[str, str]:
    y0, y1 = int(it.get("from_year", 2022)), int(it.get("to_year", 2026))
    years = list(range(y0, y1 + 1))
    span = max(1, len(years) - 1)
    pos = lambda k: 50 + 720 * k / span  # noqa: E731
    ticks = "".join(f'<div class="tk" style="left:{pos(k):.0f}px"></div><div class="yr" style="left:{pos(k):.0f}px">{y}</div>' for k, y in enumerate(years))
    html = (f'<div class="mg-panel"><div class="mg-row" style="justify-content:space-between;width:820px">'
            f'<span class="mg-label">{_esc(it.get("from_label", ""))}</span><span class="mg-num" id="{i}-yr" style="font-size:72px">{y0}</span>'
            f'<span class="mg-label" style="color:var(--accent)">{_esc(it.get("to_label", ""))}</span></div>'
            f'<div class="mg-axis"><div class="ln" id="{i}-ln"></div>{ticks}<div class="ph" id="{i}-ph"><s></s><b></b></div></div>'
            f'<div class="mg-label mg-note" id="{i}-note" style="color:var(--accent)">{_esc(it.get("note", ""))}</div></div>')  # fmt: skip
    mv = s + float(it.get("move_at", 1.4))
    md = float(it.get("move_dur", 2.6))
    js = _enter(f"#{i}-in", s)
    js += f"tl.fromTo('#{i}-ln',{{scaleX:0}},{{scaleX:1,duration:0.7,ease:'power3.inOut'}},{s + 0.2:.3f});"
    js += f"tl.fromTo('#{i} .tk, #{i} .yr',{{opacity:0,y:8}},{{opacity:1,y:0,duration:0.3,ease:'power2.out',stagger:0.08}},{s + 0.5:.3f});"
    js += f"tl.fromTo('#{i}-ph',{{opacity:0}},{{opacity:1,duration:0.25}},{s + 0.8:.3f});"
    js += f"tl.fromTo('#{i}-ph',{{x:0}},{{x:720,duration:{md:.2f},ease:'power2.inOut'}},{mv:.3f});"
    js += (f"(function(){{const el=document.querySelector('#{i}-yr');const o={{v:{y0}}};tl.fromTo(o,{{v:{y0}}},{{v:{y1},duration:{md:.2f},ease:'power2.inOut',"
           f"onUpdate:function(){{el.textContent=Math.floor(o.v+0.0001);}}}},{mv:.3f});}})();")  # fmt: skip
    js += f"tl.fromTo('#{i}-note',{{opacity:0,filter:'blur(8px)'}},{{opacity:1,filter:'blur(0px)',duration:0.3,ease:'power2.out'}},{mv + md + 0.1:.3f});"
    return html, js


def badge(i: str, it: dict, s: float, e: float) -> tuple[str, str]:
    words = it.get("lines", ["COUNTED,", "NOT GUESSED"])
    html = (f'<div class="mg-panel mg-row" style="gap:30px"><svg width="150" height="150" viewBox="0 0 150 150">'
            f'<circle id="{i}-c" cx="75" cy="75" r="64" fill="none" stroke="var(--accent)" stroke-width="8" pathLength="1" stroke-dasharray="1" stroke-dashoffset="1" opacity="0" transform="rotate(-90 75 75)"/>'
            f'<path id="{i}-k" d="{"M50 50 L100 100 M100 50 L50 100" if it.get("mark") == "x" else "M44 78 L66 100 L108 54"}" fill="none" stroke="var(--accent)" stroke-width="11" stroke-linecap="round" stroke-linejoin="round" pathLength="1" stroke-dasharray="1" stroke-dashoffset="1" opacity="0"/></svg>'
            f'<div class="mg-col">{"".join(f"<span class=\"mg-label w\" style=\"font-size:46px\">{_esc(w)}</span>" for w in words)}</div></div>')  # fmt: skip
    js = _enter(f"#{i}-in", s, "pop")
    js += f"tl.set('#{i}-c, #{i}-k',{{opacity:1}},{s + 0.2:.3f});tl.to('#{i}-c',{{attr:{{'stroke-dashoffset':0}},duration:0.55,ease:'power2.inOut'}},{s + 0.2:.3f});"
    js += f"tl.to('#{i}-k',{{attr:{{'stroke-dashoffset':0}},duration:0.35,ease:'power3.out'}},{s + 0.7:.3f});"
    js += f"tl.fromTo('#{i} .w',{{opacity:0,filter:'blur(6px)'}},{{opacity:1,filter:'blur(0px)',duration:0.15,stagger:0.12}},{s + 0.45:.3f});"
    return html, js


def ledger(i: str, it: dict, s: float, e: float) -> tuple[str, str]:
    rows = int(it.get("rows", 6))
    rws = "".join(f'<div class="rw"><div class="bar" style="width:{260 + 300 * _seeded(i, k):.0f}px"></div>'
                  f'<div class="bar" style="width:{90 + 110 * _seeded(i, k + 50):.0f}px;opacity:.55"></div>{_svg_check("ck")}</div>' for k in range(rows))  # fmt: skip
    a, b = float(it.get("from", 0)), float(it.get("to", 0))
    html = (f'<div class="mg-panel mg-ledger" style="width:820px"><div class="mg-row" style="justify-content:space-between">'
            f'<span class="mg-label">{_esc(it.get("label", ""))}</span><span class="mg-num" id="{i}-n" style="font-size:64px">{_fmt(a)}</span></div>'
            f'<div style="margin-top:12px">{rws}</div><div class="mg-foot">{_esc(it.get("note", ""))}</div></div>')  # fmt: skip
    step = min(0.38, max(0.18, ((e - s) - 1.2) / max(1, rows)))
    js = _enter(f"#{i}-in", s)
    for k in range(rows):
        t = s + 0.35 + k * step
        js += f"tl.fromTo('#{i} .rw:nth-child({k + 1}) .bar',{{scaleX:0}},{{scaleX:1,duration:0.3,ease:'power3.out',stagger:0.05}},{t:.3f});"
        js += f"tl.set('#{i} .rw:nth-child({k + 1}) .ck path',{{opacity:1}},{t + 0.22:.3f});tl.to('#{i} .rw:nth-child({k + 1}) .ck path',{{attr:{{'stroke-dashoffset':0}},duration:0.2,ease:'power2.out'}},{t + 0.22:.3f});"
    js += _count_js(f"#{i}-n", a, b, s + 0.35, rows * step + 0.2, ease="power2.inOut")
    return html, js


def min_bar(i: str, it: dict, s: float, e: float) -> tuple[str, str]:
    html = (f'<div class="mg-panel"><div class="mg-row"><span class="mg-label" style="font-size:36px">{_esc(it.get("pre", "AT LEAST"))}</span>'
            f'<span class="mg-num" id="{i}-n" style="font-size:110px">0</span></div>'
            f'<div class="mg-bar"><div class="full" id="{i}-f"></div><div class="ext" id="{i}-x"></div>'
            f'<div class="tag" style="left:0">{_esc(it.get("counted", ""))}</div><div class="tag" id="{i}-xt" style="left:530px;color:var(--accent)">{_esc(it.get("more", ""))}</div></div>'
            f'<div style="height:60px"></div></div>')  # fmt: skip
    js = _enter(f"#{i}-in", s)
    js += f"tl.fromTo('#{i}-f',{{scaleX:0}},{{scaleX:1,duration:0.8,ease:'power3.out'}},{s + 0.2:.3f});"
    js += _count_js(f"#{i}-n", 0, float(it.get("value", 0)), s + 0.2, 0.8)
    js += f"tl.fromTo('#{i}-x',{{scaleX:0,opacity:0}},{{scaleX:1,opacity:1,duration:0.6,ease:'power2.out'}},{s + 1.1:.3f});"
    js += f"tl.fromTo('#{i}-xt',{{opacity:0}},{{opacity:1,duration:0.25}},{s + 1.5:.3f});"
    return html, js


def tiles(i: str, it: dict, s: float, e: float) -> tuple[str, str]:
    names = it.get("names", [])
    tl_html = "".join(f'<div class="mg-tile"><span class="ix">{k + 1}</span><span class="nm">{_esc(n)}</span></div>' for k, n in enumerate(names))
    title = f'<div class="mg-label" style="margin-bottom:14px">{_esc(it["title"])}</div>' if it.get("title") else ""
    html = (f'<div class="mg-panel">{title}<div class="mg-tiles">{tl_html}</div>'
            f'<div class="mg-label mg-note" id="{i}-note" style="color:var(--accent)">{_esc(it.get("note", ""))}</div></div>')  # fmt: skip
    js = _enter(f"#{i}-in", s, "blur")
    if it.get("times"):  # each tile lands on its own spoken word
        for k, at in enumerate(it["times"][: len(names)]):
            js += f"tl.fromTo('#{i} .mg-tile:nth-child({k + 1})',{{opacity:0,scale:1.35,rotation:-4}},{{opacity:1,scale:1,rotation:0,duration:0.45,ease:'back.out(1.7)'}},{s + float(at):.3f});"
    else:
        js += f"tl.fromTo('#{i} .mg-tile',{{opacity:0,scale:1.35,rotation:-4}},{{opacity:1,scale:1,rotation:0,duration:0.45,ease:'back.out(1.7)',stagger:{float(it.get('stagger', 0.42)):.2f}}},{s + 0.25:.3f});"
    if it.get("note"):
        js += f"tl.fromTo('#{i}-note',{{opacity:0,y:14}},{{opacity:1,y:0,duration:0.4,ease:'expo.out'}},{s + float(it.get('note_at', 2.0)):.3f});"
        if it.get("dim_at") is not None:  # the tiles step back once the note lands
            js += f"tl.to('#{i} .mg-tile',{{opacity:0.45,duration:0.4,ease:'power2.inOut'}},{s + float(it['dim_at']):.3f});"
    return html, js


def strike(i: str, it: dict, s: float, e: float) -> tuple[str, str]:
    html = (f'<div style="text-align:center"><div class="mg-strike" id="{i}-a">{_esc(it.get("a", ""))}<div class="x" id="{i}-x"></div></div><br>'
            f'<div class="mg-stamp" id="{i}-b">{_esc(it.get("b", ""))}</div></div>')
    js = _enter(f"#{i}-a", s, "blur")
    js += f"tl.fromTo('#{i}-x',{{scaleX:0}},{{scaleX:1,duration:0.3,ease:'power3.in'}},{s + float(it.get('strike_at', 0.8)):.3f});"
    js += f"tl.to('#{i}-a',{{opacity:0.5,duration:0.25}},{s + float(it.get('strike_at', 0.8)) + 0.3:.3f});"
    js += f"tl.fromTo('#{i}-b',{{opacity:0,scale:1.6,rotation:-6}},{{opacity:1,scale:1,rotation:-2,duration:0.4,ease:'power4.out'}},{s + float(it.get('strike_at', 0.8)) + 0.45:.3f});"
    return html, js


def flow(i: str, it: dict, s: float, e: float) -> tuple[str, str]:
    nodes = it.get("nodes", [])[:3]
    xs = [115, 470, 825][: len(nodes)]
    hot = set(it.get("hot", []))
    nd = "".join(f'<div class="mg-node{" hot" if k in hot else ""}" id="{i}-n{k}" style="left:{x}px">{_esc(n)}</div>' for k, (n, x) in enumerate(zip(nodes, xs)))
    labels = it.get("edge_labels", [])
    ed = ""
    for k in range(len(nodes) - 1):
        x0, x1 = xs[k] + 116, xs[k + 1] - 126
        ed += f'<div class="mg-edge" id="{i}-e{k}" style="left:{x0}px;width:{x1 - x0}px"></div>'
        if k < len(labels) and labels[k]:
            ed += f'<div class="mg-elab" id="{i}-l{k}" style="left:{(x0 + x1) / 2:.0f}px">{_esc(labels[k])}</div>'
    ret = ""
    if it.get("return_label"):
        ret = (f'<svg class="mg-ret" id="{i}-r" viewBox="0 0 710 150"><path d="M710 6 C 640 140, 70 140, 0 6" fill="none" stroke="var(--accent)" stroke-width="5" '
               f'stroke-dasharray="14 12"/><path d="M-4 22 L0 2 L18 14" fill="none" stroke="var(--accent)" stroke-width="5" stroke-linecap="round"/>'
               f'<text x="355" y="128" text-anchor="middle" font-size="30" font-family="var(--font-label)" fill="var(--accent)">{_esc(it["return_label"])}</text></svg>')  # fmt: skip
    brk = ""
    if it.get("break_edge") is not None:
        k = int(it["break_edge"])
        bx = (xs[k] + 116 + xs[k + 1] - 126) / 2
        brk = (f'<svg class="mg-break" id="{i}-x" style="left:{bx:.0f}px" viewBox="0 0 64 64"><circle cx="32" cy="32" r="29" fill="var(--ground)" stroke="var(--text)" stroke-width="4"/>'
               f'<path d="M20 20 L44 44 M44 20 L20 44" stroke="var(--text)" stroke-width="7" stroke-linecap="round"/></svg>')  # fmt: skip
    html = (f'<div class="mg-panel"><div class="mg-flow">{nd}{ed}{ret}{brk}</div>'
            f'<div class="mg-label mg-note" id="{i}-note">{_esc(it.get("note", ""))}</div></div>')
    js = _enter(f"#{i}-in", s, "blur")
    t = s + 0.2
    built = bool(it.get("prebuilt"))  # continues a diagram from the previous beat: already on screen
    for k in range(len(nodes)):
        js += f"tl.fromTo('#{i}-n{k}',{{opacity:0,scale:0.8}},{{opacity:1,scale:1,duration:{0.01 if built else 0.45},ease:'back.out(1.4)'}},{t:.3f});"
        if k < len(nodes) - 1:
            js += f"tl.fromTo('#{i}-e{k}',{{scaleX:0}},{{scaleX:1,duration:{0.01 if built else 0.4},ease:'power3.inOut'}},{t + (0 if built else 0.35):.3f});"
            if k < len(labels) and labels[k]:
                js += f"tl.fromTo('#{i}-l{k}',{{opacity:0}},{{opacity:1,duration:{0.01 if built else 0.25}}},{t + (0 if built else 0.6):.3f});"
        t += 0 if built else 0.45
    if ret:
        js += f"tl.fromTo('#{i}-r',{{clipPath:'inset(0% 0% 0% 100%)'}},{{clipPath:'inset(0% 0% 0% 0%)',duration:{0.01 if built else 0.8},ease:'power2.inOut'}},{t + (0 if built else 0.1):.3f});"
    if brk:
        bt = s + float(it.get("break_at", 0.8))
        k = int(it["break_edge"])
        js += f"tl.to('#{i}-e{k}',{{opacity:0.25,duration:0.2}},{bt:.3f});"
        js += f"tl.fromTo('#{i}-x',{{opacity:0,scale:2.2,rotation:-20}},{{opacity:1,scale:1,rotation:0,duration:0.35,ease:'power4.out'}},{bt:.3f});"
        if ret:
            js += f"tl.to('#{i}-r',{{opacity:0.25,duration:0.3}},{bt + 0.1:.3f});"
    if it.get("note"):
        js += f"tl.fromTo('#{i}-note',{{opacity:0,y:12}},{{opacity:1,y:0,duration:0.35,ease:'expo.out'}},{s + float(it.get('note_at', 1.4)):.3f});"
    return html, js


def gauge(i: str, it: dict, s: float, e: float) -> tuple[str, str]:
    arc = "M40 260 A220 220 0 0 1 480 260"
    html = (f'<div class="mg-panel" style="text-align:center"><div class="mg-gauge"><svg width="520" height="290" viewBox="0 0 520 290">'
            f'<path d="{arc}" fill="none" stroke="color-mix(in srgb, var(--line) 55%, transparent)" stroke-width="30" stroke-linecap="round"/>'
            f'<path id="{i}-a" d="{arc}" fill="none" stroke="var(--accent)" stroke-width="30" stroke-linecap="round" pathLength="1" stroke-dasharray="1" stroke-dashoffset="1" opacity="0"/></svg>'
            f'<div class="nd" id="{i}-nd"></div><div class="hub"></div><div class="lo" style="left:10px">{_esc(it.get("lo", "LOW"))}</div>'
            f'<div class="hi" style="right:10px;color:var(--accent)">{_esc(it.get("hi", "HIGH"))}</div></div>'
            f'<div class="mg-label" style="margin-top:6px">{_esc(it.get("label", ""))}</div></div>')  # fmt: skip
    to = float(it.get("to", 0.85))
    sw = s + float(it.get("swing_at", 0.35))  # the needle swings on its word
    js = _enter(f"#{i}-in", s)
    js += f"tl.fromTo('#{i}-nd',{{rotation:-86}},{{rotation:{-86 + 172 * to:.1f},duration:1.4,ease:'elastic.out(1,0.75)'}},{sw:.3f});"
    js += f"tl.set('#{i}-a',{{opacity:1}},{sw:.3f});tl.fromTo('#{i}-a',{{attr:{{'stroke-dashoffset':1}}}},{{attr:{{'stroke-dashoffset':{1 - to:.3f}}},duration:1.0,ease:'power2.out'}},{sw:.3f});"
    return html, js


def deal(i: str, it: dict, s: float, e: float) -> tuple[str, str]:
    lines = "".join(f'<div class="l" style="width:{70 + 30 * _seeded(i, k):.0f}%"></div>' for k in range(4))
    html = (f'<div class="mg-deal"><div class="t">{_esc(it.get("title", ""))}</div>{lines}<div class="sg">'
            f'<svg width="240" height="80" viewBox="0 0 240 80"><path id="{i}-sig" d="M6 60 C 30 10, 46 10, 50 50 S 80 70, 96 30 S 128 10, 132 46 C 136 70, 160 58, 176 36 S 214 22, 234 40" '
            f'fill="none" stroke="var(--ink)" stroke-width="5" stroke-linecap="round" pathLength="1" stroke-dasharray="1" stroke-dashoffset="1" opacity="0"/></svg>'
            f'<div class="sl"></div></div><div class="mg-foot" style="color:var(--ink);opacity:.7">{_esc(it.get("note", ""))}</div>'
            + (f'<div class="mg-stamp" id="{i}-st" style="font-size:58px;margin-top:10px">{_esc(it["stamp"])}</div>' if it.get("stamp") else "") + '</div>')  # fmt: skip
    js = _enter(f"#{i}-in", s, "pop")
    js += f"tl.fromTo('#{i} .l',{{scaleX:0}},{{scaleX:1,duration:0.35,ease:'power3.out',stagger:0.08}},{s + 0.25:.3f});"
    if it.get("sign", True):
        js += f"tl.set('#{i}-sig',{{opacity:1}},{s + 0.8:.3f});tl.to('#{i}-sig',{{attr:{{'stroke-dashoffset':0}},duration:1.0,ease:'power1.inOut'}},{s + 0.8:.3f});"
    if it.get("stamp"):
        js += f"tl.fromTo('#{i}-st',{{opacity:0,scale:1.8,rotation:-14}},{{opacity:1,scale:1,rotation:-8,duration:0.4,ease:'back.out(1.8)'}},{s + float(it.get('stamp_at', 1.2)):.3f});"
    return html, js


def days(i: str, it: dict, s: float, e: float) -> tuple[str, str]:
    """Planned vs actual: `planned` lit cells land one by one, then the grid grows to `actual` while a counter follows."""
    planned, actual, cols = int(it.get("planned", 3)), int(it.get("actual", 43)), int(it.get("cols", 11))
    dashed = bool(it.get("dashed"))
    cells = "".join(f'<i class="{"p" if k < planned else ("dash" if dashed else "")}"></i>' for k in range(actual))
    html = (f'<div class="mg-panel"><div class="mg-row"><span class="mg-num" id="{i}-n" style="font-size:120px">0</span>'
            f'<div class="mg-swap"><span class="mg-label" id="{i}-la" style="font-size:44px">{_esc(it.get("label_a", ""))}</span>'
            f'<span class="mg-label" id="{i}-lb" style="font-size:44px;color:var(--accent);opacity:0">{_esc(it.get("label_b", ""))}</span></div></div>'
            f'<div class="mg-days" style="grid-template-columns:repeat({cols},46px)">{cells}</div></div>')  # fmt: skip
    at, step, grow = s + float(it.get("appear_at", 0.5)), float(it.get("appear_step", 0.35)), s + float(it.get("grow_at", 99))
    js = _enter(f"#{i}-in", s)
    js += f"tl.fromTo('#{i} .mg-days i:nth-child(-n+{planned})',{{opacity:0,scale:0.3}},{{opacity:1,scale:1,duration:0.45,ease:'back.out(2)',stagger:{step:.2f}}},{at:.3f});"
    js += _count_js(f"#{i}-n", 0, planned, at, step * planned + 0.1)
    if actual > planned:
        js += f"tl.set('#{i} .mg-days i:nth-child(n+{planned + 1})',{{opacity:0}},{s:.3f});"
        if grow < e:
            js += f"tl.fromTo('#{i} .mg-days i:nth-child(n+{planned + 1})',{{opacity:0,scale:0.3,y:-10}},{{opacity:1,scale:1,y:0,duration:0.35,ease:'back.out(1.6)',stagger:{min(0.05, 0.75 / (actual - planned)):.3f}}},{grow:.3f});"
            js += _count_js(f"#{i}-n", planned, actual, grow, 0.9)
            js += f"tl.to('#{i}-la',{{opacity:0,filter:'blur(6px)',duration:0.18}},{grow:.3f});"
            js += f"tl.fromTo('#{i}-lb',{{opacity:0,filter:'blur(6px)'}},{{opacity:1,filter:'blur(0px)',duration:0.25}},{grow + 0.12:.3f});"
    return html, js


def compare(i: str, it: dict, s: float, e: float) -> tuple[str, str]:
    """A vs B with a symbol between (≈, ≠, >, vs); a sub-line under either side; optionally B gets crossed out."""
    hot_l, hot_r = it.get("hot", "left") in ("left", "both"), it.get("hot") in ("right", "both")
    html = (f'<div class="mg-panel"><div class="mg-cmp"><div class="mg-pill{" hot" if hot_l else ""}" id="{i}-l">{_esc(it.get("left", ""))}</div>'
            f'<div class="mg-sym" id="{i}-y">{_esc(it.get("symbol", "≈"))}</div>'
            f'<div class="mg-pill{" hot" if hot_r else ""}" id="{i}-r">{_esc(it.get("right", ""))}<div class="x" id="{i}-x"></div></div></div>'
            f'<div class="mg-subs"><span class="mg-foot" id="{i}-sl">{_esc(it.get("sub_left", ""))}</span>'
            f'<span class="mg-foot" id="{i}-sr" style="color:var(--accent)">{_esc(it.get("sub_right", ""))}</span></div></div>')  # fmt: skip
    js = _enter(f"#{i}-in", s, "blur")
    js += f"tl.fromTo('#{i}-l',{{opacity:0,x:-90}},{{opacity:1,x:0,duration:0.55,ease:'back.out(1.6)'}},{s + 0.15:.3f});"
    js += f"tl.fromTo('#{i}-y',{{opacity:0,scale:0.2,rotation:-30}},{{opacity:1,scale:1,rotation:0,duration:0.5,ease:'back.out(2)'}},{s + float(it.get('symbol_at', 0.45)):.3f});"
    js += f"tl.fromTo('#{i}-r',{{opacity:0,x:90}},{{opacity:1,x:0,duration:0.55,ease:'back.out(1.6)'}},{s + float(it.get('right_at', 0.6)):.3f});"
    js += f"tl.set('#{i}-x',{{scaleX:0}},{s:.3f});"
    for side, key in (("sl", "sub_left"), ("sr", "sub_right")):
        if it.get(key):
            js += f"tl.fromTo('#{i}-{side}',{{opacity:0,y:10}},{{opacity:1,y:0,duration:0.3,ease:'power2.out'}},{s + float(it.get(key + '_at', 0.9)):.3f});"
        else:
            js += f"tl.set('#{i}-{side}',{{opacity:0}},{s:.3f});"
    if it.get("strike_right_at") is not None:
        t = s + float(it["strike_right_at"])
        js += f"tl.fromTo('#{i}-x',{{scaleX:0}},{{scaleX:1,duration:0.28,ease:'power3.in'}},{t:.3f});"
        js += f"tl.to('#{i}-r',{{opacity:0.45,duration:0.25}},{t + 0.28:.3f});"
        js += f"tl.fromTo('#{i}-l',{{scale:1}},{{scale:1.08,duration:0.45,ease:'back.out(2)'}},{t + 0.3:.3f});"
    return html, js


_SVG_TAG = re.compile(r"<(circle|path|text|rect|line)\b[^>]*>")
_VAR_ATTR = re.compile(r'\s(stroke|fill|font-family)="((?:var|color-mix)\([^"]*\))"')


def svg_vars(markup: str) -> str:
    """Theme variables in SVG presentation attributes (stroke="var(--accent)") are not reliably resolved by Chrome:
    move them into each element's style attribute."""

    def fix(m):
        tag = m.group(0)
        found = _VAR_ATTR.findall(tag)
        if not found:
            return tag
        tag = _VAR_ATTR.sub("", tag)
        style = ";".join(f"{k}:{v}" for k, v in found)
        return tag[:-1].rstrip("/").rstrip() + f' style="{style}"' + ("/>" if tag.endswith("/>") else ">")

    return _SVG_TAG.sub(fix, markup)


RENDER = {"counter-dots": counter_dots, "waffle": waffle, "timeline": timeline, "badge": badge, "ledger": ledger, "min-bar": min_bar,
          "tiles": tiles, "strike": strike, "flow": flow, "gauge": gauge, "deal": deal, "days": days, "compare": compare}  # fmt: skip


def on_accent(accent_hex: str | None) -> str:
    """The readable text colour on the accent: the theme's ink on a light accent, its light ground on a dark one."""
    try:
        h = accent_hex.lstrip("#")
        r, g, b = (int(h[k : k + 2], 16) / 255 for k in (0, 2, 4))
    except (AttributeError, ValueError):
        return "var(--ink)"
    lin = lambda c: c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4  # noqa: E731
    lum = 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b)
    return "var(--ink)" if lum > 0.3 else "var(--bg-light)"


def composition(items: list[dict], duration: float, accent: str | None = None) -> str:
    """The mograph sub-composition (HTML) for a list of cleaned items. `accent`: the theme's accent hex (text on it)."""
    hosts, js = [], []
    for n, it in enumerate(items):
        i = f"mg{n}"
        s, e = float(it["start"]), min(float(it["end"]), duration)
        if e - s < 0.4:
            continue
        inner, code = RENDER[it["kind"]](i, it, s, e)
        inner = svg_vars(inner)
        y = int(it.get("y", 760))
        zoom = float(it.get("scale", 1.0 if it["kind"] == "flow" else 1.12))
        timer = "" if it.get("timer") is False else f'<div class="mg-prog" id="{i}-pg"></div>'
        hosts.append(f'    <div id="{i}-clip" class="clip mg-host" data-start="{s:.3f}" data-duration="{e - s:.3f}" data-track-index="{40 + n}">'
                     f'<div class="mg" id="{i}" style="top:{y}px"><div style="zoom:{zoom:.2f}"><div class="mg-in" id="{i}-in">{inner}{timer}</div></div></div></div>')  # fmt: skip
        if it.get("timer") is not False:
            js.append(f"tl.fromTo('#{i}-pg',{{scaleX:0}},{{scaleX:1,duration:{max(0.3, e - s - 0.6):.2f},ease:'power1.inOut'}},{s + 0.3:.3f});")
        js.append(code + ("" if it.get("hold") else _exit(f"#{i}-in", e)))  # hold: stays to the last frame (the film's last line)
    return ("<template>\n  <!-- Motion graphics (pipeline/mograph.py): animated information graphics, timed on the edited timeline. -->\n"
            f"  <style>{CSS}    #root {{ --mg-on-accent: {on_accent(accent)}; }}\n  </style>\n"
            f'  <div id="root" data-composition-id="mograph" data-width="{W}" data-height="{HGT}" data-layout-allow-overlap>\n'
            + "\n".join(hosts)
            + "\n  </div>\n  <script>\n    (function () {\n      const tl = gsap.timeline({ paused: true });\n      "
            + "\n      ".join(js)
            + '\n      window.__timelines["mograph"] = tl;\n    })();\n  </script>\n</template>\n')  # fmt: skip


def clean(items) -> list[dict]:
    """Validated items: known kinds, numbers in range, short strings, lists of short strings."""
    out = []
    for it in (items or [])[:40]:
        if not isinstance(it, dict) or it.get("kind") not in KINDS:
            continue
        try:
            c = {"kind": it["kind"], "start": round(max(0.0, float(it["start"])), 3), "end": round(float(it["end"]), 3)}
        except (KeyError, TypeError, ValueError):
            continue
        if c["end"] - c["start"] < 0.4:
            continue
        for k, v in it.items():
            if k in c:
                continue
            if isinstance(v, bool) or v is None:
                c[k] = v
            elif isinstance(v, (int, float)):
                c[k] = max(-1e7, min(1e7, v))
            elif isinstance(v, str):
                c[k] = v[:120]
            elif isinstance(v, list):
                c[k] = [x if isinstance(x, (int, float)) and not isinstance(x, bool) else str(x)[:60] for x in v[:12]]
        if "y" in c:
            c["y"] = int(max(200, min(1700, c["y"])))
        out.append(c)
    return out
