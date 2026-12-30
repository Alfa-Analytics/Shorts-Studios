"""Cut a drawn picture off its backdrop (CPU only, numpy + PIL): whatever touches the image edge and is backdrop-
coloured becomes transparent, then the picture is trimmed. For Qwen-Image "sticker" doodles (a white outline around
the drawing on a plain dark or light backdrop), as the self-explanatory videos use them.

    python cutout.py <job.json>     job: {"items": [{"id", "src", "out", "max_side"?: 900}]}

Prints one JSON line per item: {"id", "ok", "mode", "kept", "cut_off"}. cut_off (OWNER 2026-12-30, "dont cut any of the
image corners") = the drawing runs into the picture's own edge, so a part of it is missing. Modes are tried in turn and the first sensible one wins:
  dark  - the backdrop is anything not near-white (board, grey, black); the sticker's white outline stops it
  paper - dark first, then the near-white sheet the drawing sits on
  white - the backdrop is near-white paper
  frame - a white margin, then a dark panel, then the sticker outline
ok = the picture keeps 3-85% of the image (a cut that kept almost all or almost nothing failed)."""

from __future__ import annotations

import json
import sys
from collections import deque

import numpy as np
from PIL import Image, ImageFilter

KEEP_MIN, KEEP_MAX = 0.03, 0.85


def flood(cand: np.ndarray, seed: np.ndarray) -> np.ndarray:
    """Cells of cand reachable from the seed cells (4-connected)."""
    h, w = cand.shape
    out = np.zeros_like(cand)
    q = deque((int(y), int(x)) for y, x in zip(*np.nonzero(seed & cand)))
    for y, x in q:
        out[y, x] = True
    while q:
        y, x = q.popleft()
        for yy, xx in ((y - 1, x), (y + 1, x), (y, x - 1), (y, x + 1)):
            if 0 <= yy < h and 0 <= xx < w and cand[yy, xx] and not out[yy, xx]:
                out[yy, xx] = True
                q.append((yy, xx))
    return out


def grow(m: np.ndarray) -> np.ndarray:
    g = np.zeros_like(m)
    g[1:-1, 1:-1] = m[:-2, 1:-1] | m[2:, 1:-1] | m[1:-1, :-2] | m[1:-1, 2:]
    return g


def backdrop(a: np.ndarray, mode: str) -> np.ndarray:
    lo = a.min(2)
    edge = np.zeros(lo.shape, bool)
    edge[0, :] = edge[-1, :] = edge[:, 0] = edge[:, -1] = True
    if mode == "white":
        return flood(lo > 228, edge)
    if mode == "frame":
        bg = flood(lo > 228, edge)
        return bg | flood(~(lo > 200), grow(bg) | edge)
    stop = 238 if np.median(np.concatenate([lo[0], lo[-1], lo[:, 0], lo[:, -1]])) > 150 else 200  # a light grey backdrop
    bg = flood(~(lo > stop), edge)
    if mode == "paper":
        bg |= flood(lo > 205, grow(bg) | edge)
    return bg


def cut(src: str, out: str, max_side: int = 900) -> dict:
    im = Image.open(src).convert("RGB")
    im.thumbnail((max_side, max_side), Image.LANCZOS)
    a = np.asarray(im).astype(int)
    border = np.concatenate([a[0], a[-1], a[:, 0], a[:, -1]]).min(1)
    order = ["white", "frame", "dark", "paper"] if np.median(border) > 228 else ["dark", "paper", "white", "frame"]
    best = None
    for mode in order:
        bg = backdrop(a, mode)
        kept = float((~bg).mean())
        if KEEP_MIN <= kept <= KEEP_MAX:
            best = (mode, bg, kept)
            break
    if best is None:
        return {"ok": False, "mode": None, "kept": None}
    mode, bg, kept = best
    edges = [~bg[0], ~bg[-1], ~bg[:, 0], ~bg[:, -1]]
    cut_off = any(e.mean() > 0.015 for e in edges)
    alpha = Image.fromarray(np.where(bg, 0, 255).astype(np.uint8)).filter(ImageFilter.MinFilter(3)).filter(ImageFilter.GaussianBlur(0.8))
    rgba = im.convert("RGBA")
    rgba.putalpha(alpha)
    rgba.crop(rgba.getbbox()).save(out)
    return {"ok": True, "mode": mode, "kept": round(kept, 3), "cut_off": bool(cut_off)}


def main(argv: list[str]) -> int:
    job = json.loads(open(argv[0], encoding="utf-8").read())
    for it in job["items"]:
        try:
            res = cut(it["src"], it["out"], int(it.get("max_side", 900)))
        except (OSError, ValueError) as e:
            res = {"ok": False, "mode": None, "kept": None, "error": str(e)[:200]}
        print(json.dumps({"id": it["id"], **res}), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
