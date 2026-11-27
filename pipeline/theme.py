"""Themes: validation (contrast, harmony, clichés, episode family), presets, selection and CSS output.

A theme (schemas/theme.py) is generated per short at the script stage, or taken from a preset
(themes/presets/*.json) depending on config `theme.mode`: auto | <preset name> | random-preset.
Compose turns it into CSS variables + @font-face + a procedural texture; templates only use var(--...).
"""

from __future__ import annotations

import colorsys
import hashlib
import json
import re
from pathlib import Path
from urllib.parse import quote

from pipeline import ROOT
from pipeline.fonts import FONTS, font_face_css
from pipeline.schemas.theme import Theme

PRESETS_DIR = ROOT / "themes" / "presets"

AA_TEXT = 4.5  # WCAG AA, normal text (labels)
AA_LARGE = 3.0  # WCAG AA, large text (captions >= 24 px bold, big numbers, hero words)
MIN_LINE = 1.6  # thin lines must still be visible against the ground (not a WCAG rule)
MIN_FEATURE = 1.12  # the framed shape must separate from the ground
BOLD_MOODS = {"bold", "energetic", "loud", "vibrant", "punchy", "playful", "sunny", "electric"}

# topic words -> (cliché hue range in degrees, colour name). Using it needs a justification.
CLICHES = [
    (r"\b(health|medical|medicine|doctor|hospital|disease|patient|clinic|cancer|heart|dna|gene)\w*", (185, 235), "blue"),
    (r"\b(money|finance|financial|wealth|invest|stock|crypto|bank|dollar|economy|profit|rich)\w*", (85, 165), "green"),
    (r"\b(eco|climate|environment|nature|green energy|sustainab)\w*", (80, 160), "green"),
    (r"\b(love|romance|valentine|dating)\w*", (330, 360), "pink/red"),
    (r"\b(tech|ai|artificial intelligence|cyber|hacker|software|computer)\w*", (180, 260), "blue/cyan"),
]


# ---------------------------------------------------------------- colour maths


def rgb(hex_: str) -> tuple[float, float, float]:
    h = hex_.lstrip("#")
    return tuple(int(h[i : i + 2], 16) / 255 for i in (0, 2, 4))  # type: ignore[return-value]


def luminance(hex_: str) -> float:
    def ch(c: float) -> float:
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

    r, g, b = (ch(c) for c in rgb(hex_))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a: str, b: str) -> float:
    la, lb = sorted((luminance(a), luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def hls(hex_: str) -> tuple[float, float, float]:
    """(hue degrees, lightness 0-1, saturation 0-1)."""
    h, l, s = colorsys.rgb_to_hls(*rgb(hex_))
    return h * 360, l, s


def chroma(hex_: str) -> float:
    """Perceived colourfulness 0-1 (max-min of RGB): saturation that ignores near-black/near-white."""
    c = rgb(hex_)
    return max(c) - min(c)


def hue_distance(a: float, b: float) -> float:
    d = abs(a - b) % 360
    return min(d, 360 - d)


def _in_range(h: float, rng: tuple[int, int]) -> bool:
    lo, hi = rng
    return lo <= h <= hi if lo <= hi else (h >= lo or h <= hi)


# ---------------------------------------------------------------- roles


def ground_colors(t: Theme) -> tuple[str, str]:
    """(background the scene sits on, main text colour on it)."""
    p = t.palette
    return (p.bg_light, p.ink) if t.ground == "light" else (p.bg_dark, p.bg_light)


def hue_families(hues: list[float], width: float = 75) -> int:
    """How many separate colour families the hues fall into (greedy clustering)."""
    groups: list[float] = []
    for h in sorted(hues):
        if not any(hue_distance(h, g) <= width for g in groups):
            groups.append(h)
    return len(groups)


# ---------------------------------------------------------------- validation


def validate_theme(t: Theme, topic: str = "") -> list[str]:
    """Problems with one theme (empty = OK). Used to send a theme back for regeneration."""
    errs: list[str] = []
    p = t.palette
    ground, text = ground_colors(t)

    # contrast (WCAG AA)
    def need(fg: str, bg: str, ratio: float, what: str) -> None:
        c = contrast(fg, bg)
        if c < ratio:
            errs.append(f"contrast {what}: {fg} on {bg} is {c:.2f}:1, needs {ratio}:1")

    need(text, ground, AA_TEXT, "text/captions on the ground")
    need(p.accent, ground, AA_LARGE, "accent (highlighted caption word) on the ground")
    if p.accent2:
        need(p.accent2, ground, AA_LARGE, "accent2 on the ground")
    need(text, p.feature, AA_TEXT, "labels on the feature shape")
    need(p.ink, p.bg_light, AA_TEXT, "ink on bg_light")
    need(p.bg_light, p.bg_dark, AA_TEXT, "bg_light text on bg_dark")
    if contrast(p.line, ground) < MIN_LINE:
        errs.append(f"line {p.line} is nearly invisible on the ground {ground} ({contrast(p.line, ground):.2f}:1, needs {MIN_LINE}:1)")
    if contrast(p.feature, ground) < MIN_FEATURE:
        errs.append(f"feature {p.feature} does not separate from the ground {ground} ({contrast(p.feature, ground):.2f}:1)")
    if luminance(p.bg_dark) >= luminance(p.bg_light):
        errs.append("bg_dark must be darker than bg_light")
    if luminance(p.ink) > 0.08:
        errs.append(f"ink {p.ink} is too light to be the darkest colour (luminance {luminance(p.ink):.2f} > 0.08)")

    # harmony: muted unless the mood is explicitly bold
    bold = any(m.lower() in BOLD_MOODS for m in t.mood)
    limits = {"bg_light": 0.18, "bg_dark": 0.30, "ink": 0.25, "line": 0.30, "feature": 0.40 if not bold else 0.75, "accent": 0.80 if not bold else 1.0}
    for role, lim in limits.items():
        c = chroma(getattr(p, role))
        if c > lim:
            errs.append(f"{role} {getattr(p, role)} is too saturated (chroma {c:.2f} > {lim:.2f}{'' if bold else '; only bold/energetic moods may go louder'})")
    # never a rainbow: the coloured non-accent roles stay in one hue family (two for a deliberate bold two-colour look)
    coloured = {r: hls(getattr(p, r))[0] for r in ("bg_light", "bg_dark", "feature", "line") if chroma(getattr(p, r)) > 0.08}  # near-neutrals are not a family
    allowed = 2 if bold else 1
    fam = hue_families(list(coloured.values()))
    if fam > allowed:
        desc = ", ".join(f"{r} {h:.0f}°" for r, h in coloured.items())
        errs.append(f"the base palette spans {fam} colour families ({desc}); keep it to {allowed}{'' if bold else ' (two only for bold moods)'}")
    if p.accent2 and hue_distance(hls(p.accent)[0], hls(p.accent2)[0]) < 25:
        errs.append("accent2 is too close to accent to be a separate highlight")

    # clichés
    low = topic.lower()
    for pattern, rng, name in CLICHES:
        if re.search(pattern, low):
            hits = [r for r in ("accent", "feature", "bg_dark") if chroma(getattr(p, r)) > 0.15 and _in_range(hls(getattr(p, r))[0], rng)]
            if hits and not (t.cliche_justification or "").strip():
                errs.append(f"{'/'.join(hits)} is the cliché {name} for this topic; pick another colour or give cliche_justification")

    # fonts: label should be quiet (mono or sans); display/body must exist
    if FONTS[t.typography.label]["kind"] == "serif":
        errs.append("label font should be a mono or sans, not a serif")
    if FONTS[t.typography.body]["kind"] == "mono":
        errs.append("caption (body) font must not be a mono")
    if len(set(t.transitions)) != len(t.transitions):
        errs.append("transitions repeat")
    return errs


def validate_family(themes: dict[str, Theme]) -> list[str]:
    """Across one episode: same texture kind and type pairing (a family), but distinct palettes and motifs."""
    errs: list[str] = []
    items = list(themes.items())
    if len(items) < 2:
        return errs
    tex = {t.texture.kind for _, t in items}
    if len(tex) > 1:
        errs.append(f"shorts of one episode should share a texture kind (got {sorted(tex)})")
    types = {(t.typography.display, t.typography.body) for _, t in items}
    if len(types) > 1:
        errs.append(f"shorts of one episode should share the display/caption fonts (got {sorted(types)})")
    for i, (a, ta) in enumerate(items):
        for b, tb in items[i + 1 :]:
            if ta.motif == tb.motif:
                errs.append(f"{a} and {b} use the same motif ({ta.motif}); give each short its own")
            same_ground = ta.ground == tb.ground
            close = hue_distance(hls(ta.palette.accent)[0], hls(tb.palette.accent)[0]) < 20 and contrast(ta.palette.bg_light, tb.palette.bg_light) < 1.08
            if same_ground and close:
                errs.append(f"{a} and {b} have nearly the same palette; vary the accent or background")
    return errs


def validate_dynamic(t: Theme, others: dict[str, Theme]) -> list[str]:
    """Studio (owner 2026-11-13: "dynamic themes every single time"): this short must look clearly different from every
    other short of the episode: its own accent hue family (>= 35 degrees apart unless the grounds differ), its own
    framing motif and its own display font."""
    errs: list[str] = []
    for sid, o in others.items():
        if t.ground == o.ground and hue_distance(hls(t.palette.accent)[0], hls(o.palette.accent)[0]) < 35:
            errs.append(f"its accent is the same colour family as {sid}'s ({o.palette.accent}) on the same ground: pick another hue or ground")
        if t.motif == o.motif:
            errs.append(f"its motif ({t.motif}) is already used by {sid}: pick another")
        if t.typography.display == o.typography.display:
            errs.append(f"its display font ({t.typography.display}) is already used by {sid}: pick another")
    return errs


def rotate_accent(t: Theme, others: dict[str, Theme], topic: str = "") -> Theme:
    """Last resort when Claude keeps an accent too close to another short's: turn the accent (and accent2) to the hue
    furthest from the others', same lightness and saturation; kept only if the theme still passes its own checks."""
    import colorsys

    used = [hls(o.palette.accent)[0] for o in others.values() if o.ground == t.ground]
    if not used:
        return t
    h, l, s = hls(t.palette.accent)
    best = max(range(0, 360, 10), key=lambda c: min(hue_distance(c, u) for u in used))

    def turn(hex_: str | None, by: float) -> str | None:
        if not hex_:
            return hex_
        hh, ll, ss = hls(hex_)
        r, g, b = colorsys.hls_to_rgb(((hh + by) % 360) / 360, ll, ss)
        return "#%02x%02x%02x" % (round(r * 255), round(g * 255), round(b * 255))

    by = best - h
    for light in (0.0, -0.06, 0.06, -0.12):
        pal = t.palette.model_copy(update={"accent": turn(t.palette.accent, by), "accent2": turn(t.palette.accent2, by)})
        if light:
            r, g, b = colorsys.hls_to_rgb(best / 360, min(0.9, max(0.1, l + light)), s)
            pal = pal.model_copy(update={"accent": "#%02x%02x%02x" % (round(r * 255), round(g * 255), round(b * 255))})
        cand = t.model_copy(update={"palette": pal})
        if not validate_theme(cand, topic):
            return cand
    return t


# ---------------------------------------------------------------- presets and selection


def load_presets() -> dict[str, Theme]:
    return {p.stem: Theme.model_validate_json(p.read_text(encoding="utf-8")) for p in sorted(PRESETS_DIR.glob("*.json"))}


MOTIFS = ["circle", "arch", "window", "blob", "hexagon", "torn"]


def preset_themes(mode: str, short_ids: list[str], seed: str) -> dict[str, Theme]:
    """Preset modes: one preset for the whole episode (the family), a different motif per short."""
    presets = load_presets()
    if mode == "random-preset":
        name = sorted(presets)[int(hashlib.sha256(seed.encode()).hexdigest(), 16) % len(presets)]
    elif mode in presets:
        name = mode
    else:
        raise KeyError(f"unknown theme preset {mode!r}; have {sorted(presets)}")
    base = presets[name]
    start = MOTIFS.index(base.motif)
    return {sid: base.model_copy(update={"motif": MOTIFS[(start + i) % len(MOTIFS)]}) for i, sid in enumerate(short_ids)}


def nearest_preset(t: Theme | None, mood: list[str] | None = None) -> Theme:
    """Fallback when a generated theme can't be made valid: the preset whose mood words overlap most."""
    presets = load_presets()
    words = {m.lower() for m in (mood or (t.mood if t else []))}
    return max(presets.values(), key=lambda p: (len(words & {m.lower() for m in p.mood}), p.name))


# ---------------------------------------------------------------- CSS output


def _svg_uri(svg: str) -> str:
    return "url(\"data:image/svg+xml;utf8," + quote(svg, safe=" =:/;,'<>()-.") + "\")"


TEXTURES = {
    # (baseFrequency, octaves, type, extra low-frequency mottling)
    "paper": ("0.85", 4, "fractalNoise", "0.012"),
    "newsprint": ("1.1", 2, "fractalNoise", "0.02"),
    "concrete": ("0.55", 5, "fractalNoise", "0.03"),
    "fabric": ("0.9 0.035", 2, "turbulence", None),
    "riso": ("1.35", 1, "fractalNoise", "0.008"),
    "film": ("1.6", 1, "fractalNoise", None),
}


def texture_css(kind: str, strength: float, tile: int = 540) -> tuple[str, str]:
    """(background-image for the grain layer, opacity). Procedural SVG noise: no texture files."""
    freq, octaves, typ, mottle = TEXTURES[kind]
    layers = (
        f"<filter id='n'><feTurbulence type='{typ}' baseFrequency='{freq}' numOctaves='{octaves}' seed='7' stitchTiles='stitch'/>"
        "<feColorMatrix type='saturate' values='0'/></filter>"
    )
    rects = "<rect width='100%' height='100%' filter='url(#n)'/>"
    if mottle:
        layers += (
            f"<filter id='m'><feTurbulence type='fractalNoise' baseFrequency='{mottle}' numOctaves='2' seed='3' stitchTiles='stitch'/>"
            "<feColorMatrix type='saturate' values='0'/></filter>"
        )
        rects += "<rect width='100%' height='100%' filter='url(#m)' opacity='0.6'/>"
    svg = f"<svg xmlns='http://www.w3.org/2000/svg' width='{tile}' height='{tile}'>{layers}{rects}</svg>"
    return _svg_uri(svg), f"{0.06 + 0.22 * strength:.3f}"


def theme_css(t: Theme, font_prefix: str = "assets/fonts/") -> str:
    """:root variables + @font-face for the theme. The only place a colour or font name is written."""
    p = t.palette
    ground, text = ground_colors(t)
    tex, tex_op = texture_css(t.texture.kind, t.texture.strength)
    fams = [t.typography.display, t.typography.body, t.typography.label]
    vars_ = {
        "--bg-dark": p.bg_dark, "--bg-light": p.bg_light, "--feature": p.feature, "--ink": p.ink, "--line": p.line,
        "--accent": p.accent, "--accent2": p.accent2 or p.accent, "--ground": ground, "--text": text,
        "--font-display": f'"{t.typography.display}", serif', "--font-body": f'"{t.typography.body}", sans-serif',
        "--font-label": f'"{t.typography.label}", monospace', "--texture": tex, "--texture-opacity": tex_op,
        "--texture-blend": "multiply" if t.ground == "light" else "screen",
    }  # fmt: skip
    body = ";\n  ".join(f"{k}: {v}" for k, v in vars_.items())
    return f"{font_face_css(fams, font_prefix)}\n:root {{\n  {body};\n}}\n"


def write_theme(t: Theme, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(t.model_dump(), indent=2), encoding="utf-8")
