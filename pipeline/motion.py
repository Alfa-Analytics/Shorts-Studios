"""Motion library: named, reusable GSAP presets for studio layers (compositions/motion/ documents them).

Every preset is calm by design: 0.6-1.2 s entrances on power2/power3/expo eases, then (for objects) a slow
continuous move for the rest of the scene. No shake, glitch or bounce. `at` and `end` are seconds local to the
scene's timeline. Each function returns GSAP code for one element selector.
"""

from __future__ import annotations

import re

ENTRANCE = {
    "scale-in": ("{opacity: 0, scale: 0.86}", "{opacity: 1, scale: 1, duration: 1.0, ease: 'expo.out'}"),
    "pop-soft": ("{opacity: 0, scale: 0.94}", "{opacity: 1, scale: 1, duration: 0.7, ease: 'power2.out'}"),
    "fade-up": ("{opacity: 0, y: 26}", "{opacity: 1, y: 0, duration: 0.8, ease: 'power2.out'}"),
    "rise": ("{opacity: 0, y: 80}", "{opacity: 1, y: 0, duration: 1.1, ease: 'power3.out'}"),
    "sink": ("{opacity: 0, y: -60}", "{opacity: 1, y: 0, duration: 1.1, ease: 'power3.out'}"),
    "settle": ("{opacity: 0, y: -24, rotation: -2.5}", "{opacity: 1, y: 0, rotation: 0, duration: 1.1, ease: 'power2.out'}"),
    "slide-in-left": ("{opacity: 0, x: -140}", "{opacity: 1, x: 0, duration: 1.0, ease: 'power3.out'}"),
    "slide-in-right": ("{opacity: 0, x: 140}", "{opacity: 1, x: 0, duration: 1.0, ease: 'power3.out'}"),
    "slide-in-up": ("{opacity: 0, y: 140}", "{opacity: 1, y: 0, duration: 1.0, ease: 'power3.out'}"),
    "slide-in-down": ("{opacity: 0, y: -140}", "{opacity: 1, y: 0, duration: 1.0, ease: 'power3.out'}"),
}
CONTINUOUS = {  # applied after the entrance for the rest of the scene
    "slow-push": "{scale: 1.07, ease: 'none'}",
    "drift": "{x: 18, y: -14, ease: 'none'}",
    "breathe": "{scale: 1.025, ease: 'sine.inOut'}",
    "orbit": "{rotation: 4, x: 10, ease: 'none'}",
}
PRESETS = sorted(set(ENTRANCE) | set(CONTINUOUS) | {"draw-on", "stagger-in", "multiply-grid", "none"})


def motion_js(sel: str, motion: str, at: float, end: float, *, path: bool = False, drift: bool = True) -> str:
    """GSAP for one layer. `path=True` for SVG paths (draw-on strokes)."""
    at = max(0.0, at)
    hold = max(0.6, end - at)
    if motion == "draw-on" and not path:
        motion = "fade-up"  # only SVG paths can draw on; a box (frame, object, text) fades up instead
    if motion == "draw-on" or (path and motion in ("none", "fade-up")):
        dur = min(1.6, max(0.8, hold * 0.5))
        return (f"(function(){{const p=document.querySelector('{sel}'); if(!p) return; const L=p.getTotalLength();"
                f" tl.fromTo(p,{{strokeDasharray:L,strokeDashoffset:L}},{{strokeDashoffset:0,duration:{dur:.2f},ease:'power2.inOut'}},{at:.2f});}})();")  # fmt: skip
    if motion in CONTINUOUS:
        js = f"tl.fromTo('{sel}',{{opacity:0}},{{opacity:1,duration:0.6,ease:'power2.out'}},{at:.2f});"
        return js + f"tl.fromTo('{sel}',{{scale:1,x:0,y:0,rotation:0}},{{...{CONTINUOUS[motion]},duration:{hold:.2f}}},{at:.2f});"
    if motion == "stagger-in":
        return (f"document.querySelectorAll('{sel} > *').forEach(function(c,i){{tl.fromTo(c,{{opacity:0,y:20}},"
                f"{{opacity:1,y:0,duration:0.7,ease:'power2.out'}},{at:.2f}+i*0.12);}});")  # fmt: skip
    if motion in ENTRANCE:
        frm, to = ENTRANCE[motion]
        dur = float(re.search(r"duration: ([\d.]+)", to).group(1))
        js = f"tl.fromTo('{sel}',{frm},{to},{at:.2f});"
        if drift and hold > dur + 0.6:  # objects keep moving slowly once they've landed (absolute values, after the entrance)
            js += f"tl.to('{sel}',{{y:-12,scale:1.03,duration:{hold - dur:.2f},ease:'none'}},{at + dur:.2f});"
        return js
    if motion in ("none", "multiply-grid"):
        return f"tl.set('{sel}',{{opacity:1}},{at:.2f});"
    raise ValueError(f"unknown motion {motion!r}")
