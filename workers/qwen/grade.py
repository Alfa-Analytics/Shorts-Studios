"""Palette grade for full-screen scene renders: every render of a short is mapped onto that short's theme palette, so
all scenes share exactly the same colours, and the captions (theme colours too) match the video.

Owner feedback 2026-11-14: "there is no consistency of the theme or design", "captions should have colour depending on
the theme which matches the video". Qwen-Image only loosely follows a palette written in the prompt, so the colour is
fixed here, after rendering: luminance -> a gradient through the theme's own colours (bg_dark -> feature -> line,
tinted by the accent -> bg_light), blended with part of the original so materials still read as real.

usage: python workers/qwen/grade.py <job.json>
job.json: {"palette": {bg_dark, feature, line, accent, bg_light, ...}, "strength"?: 0.68, "items": [{"src", "out"}]}
Needs only Pillow + numpy (no torch).
"""

from __future__ import annotations

import json
import sys


def _rgb(h: str):
    return [int(h[i : i + 2], 16) / 255 for i in (1, 3, 5)]


def gradient(palette: dict):
    """(positions, colours) of the luminance -> colour map."""
    import numpy as np

    acc, line = np.array(_rgb(palette["accent"])), np.array(_rgb(palette["line"]))
    stops = [
        (0.0, _rgb(palette["bg_dark"])),
        (0.38, _rgb(palette["feature"])),
        (0.72, list(line * 0.8 + acc * 0.2)),  # mid-tones carry a little of the accent: the short's colour, everywhere
        (1.0, _rgb(palette["bg_light"])),
    ]
    return np.array([p for p, _ in stops]), np.array([c for _, c in stops])


def grade(img, palette: dict, strength: float = 0.68):
    import numpy as np
    from PIL import Image

    a = np.asarray(img.convert("RGB"), dtype=np.float32) / 255
    lum = a @ np.array([0.2126, 0.7152, 0.0722], dtype=np.float32)
    lo, hi = np.percentile(lum, 1.5), np.percentile(lum, 98.5)
    t = np.clip((lum - lo) / max(1e-3, hi - lo), 0, 1)
    pos, cols = gradient(palette)
    mapped = np.stack([np.interp(t, pos, cols[:, c]) for c in range(3)], axis=-1)
    out = a * (1 - strength) + mapped * strength
    return Image.fromarray((np.clip(out, 0, 1) * 255).astype(np.uint8), "RGB")


def main() -> int:
    from PIL import Image

    job = json.loads(open(sys.argv[1], encoding="utf-8").read())
    s = float(job.get("strength", 0.68))
    for it in job["items"]:
        grade(Image.open(it["src"]), job["palette"], s).save(it["out"], quality=94) if it["out"].lower().endswith(".jpg") else \
            grade(Image.open(it["src"]), job["palette"], s).save(it["out"])
        print(json.dumps({"out": it["out"], "ok": True}), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
