"""Render-time photo treatment (studio S3/S4): neutral cut-out -> theme-treated cut-out with a paper edge.

usage: python workers/image/treat.py <job.json>
job.json: {"theme": {palette...}, "treatment": "mono_accent|duotone|tint", "items": [{"src", "out", "max_px"?}]}
CPU only (PIL + numpy). The library keeps the neutral PNG; every theme gets its own treated copy.

  mono_accent  black-and-white mapped from the theme's ink to its paper; only a small detail (at most ACCENT_MAX of the
               object: the most saturated pixels near the accent hue) is recoloured in the theme's accent. A whole warm
               object (a manila folder, a wooden table) therefore goes black-and-white instead of staying orange
  duotone      luminance mapped to a two-colour ramp: ink -> a light tint of the accent
  tint         colours kept but softened (60% desaturated) and washed toward the feature colour
Before any mode, the object's own tones are stretched (2nd-98th percentile inside its alpha), so a pale object (white
paper, a light wall) keeps its shading and does not vanish into the page; the lightest tone stops at LIGHT_STOP.
Then a 3 px paper edge (the theme's bg_light) is added around the alpha, like scissors on paper.
"""

from __future__ import annotations

import colorsys
import json
import sys

import numpy as np
from PIL import Image, ImageFilter


def hex_rgb(h: str) -> np.ndarray:
    h = h.lstrip("#")
    return np.array([int(h[i : i + 2], 16) for i in (0, 2, 4)], dtype=np.float32)


def ramp(lum: np.ndarray, dark: np.ndarray, light: np.ndarray) -> np.ndarray:
    return dark[None, None, :] * (1 - lum[..., None]) + light[None, None, :] * lum[..., None]


ACCENT_MAX = 0.08  # share of the object that may stay in colour (mono_accent)
LIGHT_STOP = 0.9  # the lightest tone of an object, as a share of the way from ink to paper


def stretch(lum: np.ndarray, alpha: np.ndarray) -> np.ndarray:
    inside = lum[alpha[..., 0] > 128]
    if inside.size < 100:
        return lum
    lo, hi = np.percentile(inside, 2), np.percentile(inside, 98)
    if hi - lo < 0.05:
        return lum
    return np.clip((lum - lo) / (hi - lo), 0, 1) * LIGHT_STOP


def accent_mask(rgb: np.ndarray, alpha: np.ndarray, accent: np.ndarray) -> np.ndarray:
    """Pixels that may carry the one colour detail: near the accent hue, saturated, and only the top ACCENT_MAX."""
    flat = rgb.reshape(-1, 3) / 255.0
    mx, mn = flat.max(1), flat.min(1)
    sat = np.where(mx > 0, (mx - mn) / np.maximum(mx, 1e-6), 0)
    hsv_h = _hue(flat)
    ah = colorsys.rgb_to_hsv(*(accent / 255.0))[0]
    dh = np.minimum(np.abs(hsv_h - ah), 1 - np.abs(hsv_h - ah))
    score = np.clip((0.06 - dh) / 0.03, 0, 1) * np.clip((sat - 0.35) / 0.25, 0, 1)
    inside = alpha.reshape(-1) > 128
    if inside.any() and np.median(sat[inside]) > 0.25:  # a coloured object: its own body colour is not "the detail"
        body = np.median(hsv_h[inside])
        db = np.minimum(np.abs(hsv_h - body), 1 - np.abs(hsv_h - body))
        score = score * np.clip((db - 0.03) / 0.03, 0, 1)
    score = np.where(inside, score, 0)
    cand = score[score > 0]
    budget = max(1, int(inside.sum() * ACCENT_MAX))
    if cand.size > budget:  # too much of the object is "accent-ish": keep only its most saturated part
        score = np.where(score >= np.sort(cand)[-budget], score, 0)
    m = Image.fromarray((score.reshape(rgb.shape[:2]) * 255).astype(np.uint8)).filter(ImageFilter.MinFilter(3)).filter(ImageFilter.GaussianBlur(1.2))
    return np.asarray(m, dtype=np.float32) / 255.0


def _hue(flat: np.ndarray) -> np.ndarray:
    r, g, b = flat[:, 0], flat[:, 1], flat[:, 2]
    mx, mn = flat.max(1), flat.min(1)
    d = np.where(mx - mn == 0, 1e-6, mx - mn)
    h = np.where(mx == r, ((g - b) / d) % 6, np.where(mx == g, (b - r) / d + 2, (r - g) / d + 4)) / 6.0
    return np.where(mx - mn == 0, 0, h)


def treat(img: Image.Image, mode: str, pal: dict) -> Image.Image:
    rgba = np.asarray(img.convert("RGBA"), dtype=np.float32)
    rgb, a = rgba[..., :3], rgba[..., 3:]
    lum = (0.2126 * rgb[..., 0] + 0.7152 * rgb[..., 1] + 0.0722 * rgb[..., 2]) / 255.0
    lum = stretch(lum, a) ** 0.95  # the object's full tonal range, like a good print
    ink, paper, accent, feature = (hex_rgb(pal[k]) for k in ("ink", "bg_light", "accent", "feature"))
    if mode == "mono_accent":
        out = ramp(lum, ink, paper)
        keep = accent_mask(rgb, a, accent)
        col = accent[None, None, :] * (0.55 + 0.6 * lum[..., None])  # the detail in the theme's own accent, shaded
        out = out * (1 - keep[..., None]) + np.clip(col, 0, 255) * keep[..., None]
    elif mode == "duotone":
        light = accent * 0.35 + paper * 0.65
        out = ramp(lum, ink, light)
    elif mode == "tint":
        grey = lum[..., None] * 255.0
        soft = rgb * 0.4 + grey * 0.6
        out = soft * 0.75 + feature[None, None, :] * 0.25
    else:
        raise ValueError(mode)
    res = Image.fromarray(np.concatenate([np.clip(out, 0, 255), a], axis=-1).astype(np.uint8), "RGBA")
    return paper_edge(res, paper)


def paper_edge(img: Image.Image, paper: np.ndarray, px: int = 3) -> Image.Image:
    alpha = img.getchannel("A").point(lambda v: 255 if v > 60 else 0)
    grown = alpha.filter(ImageFilter.MaxFilter(px * 2 + 1)).filter(ImageFilter.GaussianBlur(0.6))
    base = Image.new("RGBA", img.size, tuple(int(c) for c in paper) + (0,))
    base.putalpha(grown)
    base.alpha_composite(img)
    return base


def main() -> int:
    job = json.loads(open(sys.argv[1], encoding="utf-8").read())
    for item in job["items"]:
        img = Image.open(item["src"])
        m = item.get("max_px", 1100)  # keep HD detail; layouts show objects up to ~760 px
        if max(img.size) > m:
            img.thumbnail((m, m), Image.LANCZOS)
        img = _pad(img, 8)  # room for the paper edge
        treat(img, job["treatment"], job["theme"]).save(item["out"])
        print(json.dumps({"out": item["out"], "size": img.size}), flush=True)
    return 0


def _pad(img: Image.Image, p: int) -> Image.Image:
    out = Image.new("RGBA", (img.width + 2 * p, img.height + 2 * p), (0, 0, 0, 0))
    out.paste(img, (p, p))
    return out


if __name__ == "__main__":
    sys.exit(main())
