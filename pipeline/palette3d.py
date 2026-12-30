"""Colours a viewer finds comfortable, for the 3D stage (OWNER 2026-12-29: "the colors ... are not readable and sometimes
not pleasant towards our eyes ... select the colors according to the users").

Claude picks the HUES of each short's world (so every short still has its own colours); this module sets their
LIGHTNESS and SATURATION in OKLCH (a perceptual colour space: equal numbers look equally bright to people) inside bands
that read well on a phone and never look neon:

- the ground is a deep jewel tone (ink blue, teal, plum, wine) or a very light tint, and its hue stands APART from the
  accent (>= 75 deg on dark grounds), so objects separate from the room (OWNER 2026-12-29, "better colors": green on
  green and brown on brown looked muddy; a dark ground in the brown-olive-green range always reads as mud);
- the ROOM (lights, haze, backdrops) keeps the ground's own family in every section ('moods', small hue steps), only the
  objects carry the accents; panels and the hero's body are tinted, never plain grey ('panel', 'body');
- text is near-white on dark grounds / near-black on light ones (contrast >= 7, WCAG AAA);
- the accent is rich but soft (chroma 0.08-0.15; neon is ~0.25+), at a lightness that reads on the ground;
- accent2 is a harmonious partner of the accent: a neighbour (25-70 deg), a triad (100-130 deg) or an opposite
  (140-180 deg); a hue too close to the accent (muddy) or in the 70-100 deg gap (a clash) is moved;
- the sickly yellow-green hues (100-135 deg) are moved to gold or green;
- every section's colour is a small step from the accent / accent2 (same lightness and chroma), so a section change
  shifts the mood without flooding the screen with a new neon;
- danger / safe colours (warnings, ticks) are a soft coral and a soft green in the same band.

Pure functions, idempotent: harmonize(harmonize(p)) == harmonize(p).
"""

from __future__ import annotations

import math

# OKLCH bands (L 0-1, C 0-~0.37); dark = the ground is dark
# background "simple" (OWNER's reference videos 2026-12-29): soft paper (never pure white) or near-black, with a breath of the hue
SIMPLE_L = {"dark": (0.15, 0.18), "light": (0.92, 0.94)}
SIMPLE_C = {"dark": (0.012, 0.022), "light": (0.006, 0.013)}
GROUND_L = {"dark": (0.20, 0.25), "light": (0.93, 0.97)}
GROUND_C = {"dark": (0.045, 0.065), "light": (0.0, 0.03)}
JEWEL = (190.0, 365.0)   # hues a dark ground may have (teal ... ink blue ... plum ... wine)
JEWELS = (200.0, 235.0, 265.0, 295.0, 325.0, 355.0)
APART = 75.0             # the least hue distance between a dark ground and the accent
ACCENT_L = {"dark": (0.72, 0.82), "light": (0.50, 0.60)}
ACCENT_C = (0.08, 0.15)
HOT_C = 0.145         # reds / magentas tire the eye sooner: a lower ceiling
BILE = (100.0, 135.0)  # yellow-green: moved to gold (85) or green (150)
TEXT_L = {"dark": 0.95, "light": 0.25}


def _lin(c: float) -> float:
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def _gam(c: float) -> float:
    return 12.92 * c if c <= 0.0031308 else 1.055 * c ** (1 / 2.4) - 0.055


def to_oklch(hex_: str) -> tuple[float, float, float]:
    h = hex_.lstrip("#")
    r, g, b = (_lin(int(h[i:i + 2], 16) / 255) for i in (0, 2, 4))
    l_ = (0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b) ** (1 / 3)
    m_ = (0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b) ** (1 / 3)
    s_ = (0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b) ** (1 / 3)
    L = 0.2104542553 * l_ + 0.7936177850 * m_ - 0.0040720468 * s_
    a = 1.9779984951 * l_ - 2.4285922050 * m_ + 0.4505937099 * s_
    bb = 0.0259040371 * l_ + 0.7827717662 * m_ - 0.8086757660 * s_
    return L, math.hypot(a, bb), math.degrees(math.atan2(bb, a)) % 360


def _rgb(L: float, C: float, H: float) -> tuple[float, float, float]:
    a, b = C * math.cos(math.radians(H)), C * math.sin(math.radians(H))
    l_ = (L + 0.3963377774 * a + 0.2158037573 * b) ** 3
    m_ = (L - 0.1055613458 * a - 0.0638541728 * b) ** 3
    s_ = (L - 0.0894841775 * a - 1.2914855480 * b) ** 3
    return (4.0767416621 * l_ - 3.3077115913 * m_ + 0.2309699292 * s_,
            -1.2684380046 * l_ + 2.6097574011 * m_ - 0.3413193965 * s_,
            -0.0041960863 * l_ - 0.7034186147 * m_ + 1.7076147010 * s_)


def from_oklch(L: float, C: float, H: float) -> str:
    """#rrggbb; the chroma is lowered until the colour fits in sRGB (the hue and lightness stay)."""
    lo, hi = 0.0, C
    if not all(-1e-4 <= v <= 1 + 1e-4 for v in _rgb(L, C, H)):
        for _ in range(24):
            mid = (lo + hi) / 2
            if all(-1e-4 <= v <= 1 + 1e-4 for v in _rgb(L, mid, H)):
                lo = mid
            else:
                hi = mid
        C = lo
    return "#" + "".join(f"{round(min(1, max(0, _gam(min(1, max(0, v))))) * 255):02x}" for v in _rgb(L, C, H))


def _clamp(x: float, lo: float, hi: float) -> float:
    return min(hi, max(lo, x))


def _gap(a: float, b: float) -> float:
    d = abs(a - b) % 360
    return min(d, 360 - d)


def _nudge(h: float) -> float:
    """Move a hue out of the yellow-green band."""
    h %= 360
    if BILE[0] <= h <= BILE[1]:
        return 85.0 if h < (BILE[0] + BILE[1]) / 2 else 150.0
    return h


def _accentish(h: float, c: float, mode: str, cmax: float | None = None) -> str:
    h = _nudge(h)
    hot = h < 40 or h > 320
    lo, hi = ACCENT_L[mode]
    top = min(ACCENT_C[1], HOT_C if hot else 1, cmax if cmax is not None else 1)
    # warm hues (orange, gold) turn brown / olive at mid lightness: they sit higher, on any ground
    L = hi if mode == "dark" and 60 <= h <= 100 else (0.68 if mode == "light" and 35 <= h <= 100 else (lo + hi) / 2)
    return from_oklch(L, _clamp(c, ACCENT_C[0], top), h)


def mode_of(ground: str) -> str:
    return "light" if to_oklch(ground)[0] >= 0.6 else "dark"


def partner_hue(h1: float, h2: float) -> float:
    """accent2's hue, kept or moved so it sits in harmony with the accent (neighbour 25-70, triad 100-130, opposite)."""
    g = _gap(h1, h2)
    side = 1 if ((h2 - h1) % 360) <= 180 else -1
    if 25 <= g <= 70 or 100 <= g <= 180:
        return h2 % 360
    if g < 25:
        return (h1 + side * 40) % 360
    return (h1 + side * (65 if g < 85 else 110)) % 360


def ground_hue(gh: float, ah: float) -> float:
    """A dark ground's hue: Claude's own when it is a jewel tone standing apart from the accent, else the nearest that does."""
    if (JEWEL[0] <= gh <= 360 or gh <= JEWEL[1] - 360) and _gap(gh, ah) >= APART - 1.5:  # 1.5: hex rounding
        return gh
    return min((j for j in JEWELS if _gap(j, ah) >= APART), key=lambda j: _gap(j, gh)) % 360


def harmonize(pal: dict, sections: int = 6, simple: bool = False) -> dict:
    """The palette with comfortable lightness / chroma, a harmonious accent2, plus 'sections', 'danger', 'safe'."""
    mode = mode_of(pal["ground"])
    gL, gC, gH = to_oklch(pal["ground"])
    aL, aC, aH = to_oklch(pal["accent"])
    aH = _nudge(aH)
    if mode == "dark":
        gH = ground_hue(gH, aH)
    lo, hi = SIMPLE_L[mode] if simple else GROUND_L[mode]
    gL, gC = _clamp(gL, lo, hi), _clamp(gC, *(SIMPLE_C[mode] if simple else GROUND_C[mode]))
    ground = from_oklch(gL, gC, gH)
    floor = from_oklch(gL + 0.05 if mode == "dark" else gL - 0.05, gC + 0.01, gH)
    text = from_oklch(TEXT_L[mode], min(to_oklch(pal["text"])[1], 0.012 if mode == "dark" else 0.03), to_oklch(pal["text"])[2])
    accent = _accentish(aH, aC, mode)
    aC = to_oklch(accent)[1]
    bL, bC, bH = to_oklch(pal.get("accent2", pal["accent"]))
    bH = _nudge(partner_hue(aH, bH))
    accent2 = _accentish(bH, bC, mode, cmax=max(ACCENT_C[0], aC))
    kL, kC, kH = to_oklch(pal.get("key_light", "#ffffff"))
    rL, rC, rH = to_oklch(pal.get("rim_light", "#ffffff"))
    out = dict(pal) | {"ground": ground, "floor": floor, "text": text, "accent": accent, "accent2": accent2,
                       "key_light": from_oklch(0.95, min(kC, 0.04), kH), "rim_light": from_oklch(0.86, min(rC, 0.07), rH)}
    steps = [(aH, aC), (bH, aC), (aH + 18, aC), (bH - 18, aC), (aH - 18, aC), (bH + 18, aC)]
    if simple:
        steps = [(aH, aC), (aH + 8, aC), (aH, aC), (aH - 8, aC), (aH, aC), (aH + 8, aC)]
    sec = [accent, accent if simple else accent2] + [_accentish(h, c, mode) for h, c in steps[2:]]
    out["sections"] = (sec * (sections // len(sec) + 1))[:max(1, sections)]
    dark = mode == "dark"
    steps = (0, 22, -18, 12, -26, 30)
    out["moods"] = [from_oklch(0.52 if dark else 0.86, 0.12 if dark else 0.05, gH + steps[i % 6]) for i in range(max(1, sections))]
    out["panel"] = from_oklch(0.27 if simple else 0.34, 0.03 if simple else 0.06, gH) if dark else from_oklch(0.985, 0.008, gH)
    out["body"] = from_oklch(0.62, 0.035, gH) if dark else from_oklch(0.80, 0.03, gH)
    out["neutral"] = from_oklch(0.80, 0.035, gH)
    out["danger"] = from_oklch(sum(ACCENT_L[mode]) / 2, 0.13, 27)
    out["safe"] = from_oklch(sum(ACCENT_L[mode]) / 2, 0.11, 152)
    return out


PALETTE_KEYS = ("ground", "floor", "accent", "accent2", "key_light", "rim_light", "text")


def harmonize_world(w):
    """A World3D with its palette's own seven colours made comfortable (the extras are added at build time)."""
    from pipeline.schemas.stage3d import Palette3D

    h = harmonize(w.palette.model_dump(), simple=w.background == "simple")
    return w.model_copy(update={"palette": Palette3D(**{k: h[k] for k in PALETTE_KEYS})})


def ink_on(fill: str) -> str:
    """Near-black or near-white text, whichever reads better on this fill."""
    return "#141416" if contrast("#141416", fill) >= contrast("#ffffff", fill) else "#ffffff"


def contrast(a: str, b: str) -> float:
    def lum(h: str) -> float:
        h = h.lstrip("#")
        r, g, bb = (_lin(int(h[i:i + 2], 16) / 255) for i in (0, 2, 4))
        return 0.2126 * r + 0.7152 * g + 0.0722 * bb
    x, y = sorted((lum(a), lum(b)), reverse=True)
    return (x + 0.05) / (y + 0.05)
