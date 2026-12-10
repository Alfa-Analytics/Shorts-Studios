"""Palette snap for rendered cut-paper pictures (pipeline/house.py, house.qwen_style: cutout): every pixel becomes the
nearest of the short's palette colours (the colours Claude chose), so a rendered picture is coloured exactly like a
Claude drawing. Works because the pictures are flat paper shapes (on lit 3D renders it turns light into blotches).
Keyed pictures (RGBA) also lose faint leftovers of the key backdrop (alpha below 40% -> transparent).

usage: python workers/qwen/snap.py <job.json>
job.json: {"items": [{"id", "src", "out", "palette": ["#RRGGBB", ...], "backdrop"?: "#RRGGBB"}]}
prints one {"id", "border_plain"} line per item (share of the border that is the backdrop colour, plates only).
Needs only Pillow + numpy.
"""

from __future__ import annotations

import json
import sys


def snap(src: str, out: str, palette: list[str], backdrop: str | None, mode: int = 5, smooth: int = 0) -> float | None:
    """smooth > 0 (house drawings): a median of that size first removes paper grain, and on keyed pictures specks of
    the cut-out smaller than it (grainy leftovers around the subject) are opened away."""
    import numpy as np
    from PIL import Image, ImageFilter

    im = Image.open(src)
    keyed = im.mode == "RGBA"
    if smooth:
        rgba = im.convert("RGBA")
        r, g, b, al = rgba.split()
        r, g, b = (ch.filter(ImageFilter.MedianFilter(smooth)) for ch in (r, g, b))
        if keyed:
            al = al.point(lambda v: 255 if v >= 102 else 0).filter(ImageFilter.MedianFilter(smooth))
            if smooth >= 5:  # an opening: specks smaller than the filter go, big shapes keep their outline
                al = al.filter(ImageFilter.MinFilter(smooth)).filter(ImageFilter.MaxFilter(smooth))
            al = al.filter(ImageFilter.GaussianBlur(0.6))
        im = Image.merge("RGBA" if keyed else "RGB", (r, g, b, al) if keyed else (r, g, b))
    a = np.asarray(im.convert("RGBA"), dtype=np.float32)
    rgb, alpha = a[..., :3], a[..., 3]
    cols = np.array([[int(h[i : i + 2], 16) for i in (1, 3, 5)] for h in palette], dtype=np.float32)
    idx = np.empty(rgb.shape[:2], dtype=np.int64)
    for y in range(0, rgb.shape[0], 256):  # in bands: a 1328x1328 image x 6 colours stays small in memory
        band = rgb[y : y + 256]
        idx[y : y + 256] = ((band[..., None, :] - cols[None, None]) ** 2).sum(-1).argmin(-1)
    if keyed and (alpha >= 102).any():  # under the cut-out, use the main colour: the cleanup never thins a line into the key
        idx[alpha < 102] = np.bincount(idx[alpha >= 102], minlength=len(cols)).argmax()
    flat =Image.fromarray(cols[idx].astype(np.uint8), "RGB").filter(ImageFilter.ModeFilter(mode))  # clean, even edges (3 for line art)
    if keyed:
        al = np.where(alpha < 102, 0, alpha).astype(np.uint8)
        Image.merge("RGBA", (*flat.split(), Image.fromarray(al, "L"))).save(out)
        return None
    flat.save(out)
    if not backdrop:
        return None
    b = np.asarray(flat, dtype=np.int16)
    bg = np.array([int(backdrop[i : i + 2], 16) for i in (1, 3, 5)], dtype=np.int16)
    edge = np.concatenate([b[:8].reshape(-1, 3), b[-8:].reshape(-1, 3), b[:, :8].reshape(-1, 3), b[:, -8:].reshape(-1, 3)])
    return float((np.abs(edge - bg).sum(-1) == 0).mean())


def backdrop_check(src: str, wanted: str) -> dict:
    """Did the model paint the plain backdrop it was asked for? Border colour vs the wanted one, and how noisy it is."""
    import numpy as np
    from PIL import Image

    a = np.asarray(Image.open(src).convert("RGB"), dtype=np.float32)
    edge = np.concatenate([a[:6].reshape(-1, 3), a[-6:].reshape(-1, 3), a[:, :6].reshape(-1, 3), a[:, -6:].reshape(-1, 3)])
    ref = np.median(edge, axis=0)
    want = np.array([int(wanted[i : i + 2], 16) for i in (1, 3, 5)], dtype=np.float32)
    off = float(np.sqrt(((ref - want) ** 2).sum()))
    # how much of the edge IS that plain backdrop (a table or ground line running off the edge is fine; a painted scene,
    # a texture or a panel behind the subject is not)
    plain = float((np.sqrt(((edge - want) ** 2).sum(-1)) < 45).mean())
    return {"backdrop_off": round(off, 1), "backdrop_plain": round(plain, 3), "bad": off > 70 or plain < 0.6}


def drop_specks(keep, min_side: int, f: int = 4):
    """Remove the small loose bits of a cut-out (paper specks / stars the model sprinkled round the subject): the
    opaque mask is labelled on a 1/f grid (8-connected) and every piece whose box is under min_side pixels both ways
    goes, and so does a thin piece lying along the image edge (a stray frame line). Big shapes and separate strokes
    (motion lines, a second object) stay."""
    from collections import deque

    import numpy as np

    h, w = keep.shape
    H, W = -(-h // f), -(-w // f)
    pad = np.zeros((H * f, W * f), bool)
    pad[:h, :w] = keep
    small = pad.reshape(H, f, W, f).any(axis=(1, 3))
    lab = np.zeros((H, W), np.int32)
    drop = []
    n = 0
    for y0, x0 in zip(*np.nonzero(small)):
        if lab[y0, x0]:
            continue
        n += 1
        lab[y0, x0] = n
        q = deque([(y0, x0)])
        ys, ye, xs, xe = y0, y0, x0, x0
        while q:
            y, x = q.popleft()
            ys, ye, xs, xe = min(ys, y), max(ye, y), min(xs, x), max(xe, x)
            for dy in (-1, 0, 1):
                for dx in (-1, 0, 1):
                    yy, xx = y + dy, x + dx
                    if 0 <= yy < H and 0 <= xx < W and small[yy, xx] and not lab[yy, xx]:
                        lab[yy, xx] = n
                        q.append((yy, xx))
        edge = ys == 0 or xs == 0 or ye == H - 1 or xe == W - 1
        if max(ye - ys + 1, xe - xs + 1) * f < min_side or (edge and min(ye - ys + 1, xe - xs + 1) * f < min_side):  # or a thin line on the frame edge
            drop.append(n)
    if not drop:
        return keep
    gone = np.isin(lab, drop).repeat(f, 0).repeat(f, 1)[:h, :w]
    return keep & ~gone


def snap_ground(src: str, out: str, palette: list[str], ground: str, mode: int = 5, smooth: int = 5, regions: bool = True,
                specks: int = 0) -> float:
    """A drawing made on a plain ground colour (house drawings): median-smooth (paper grain), snap every pixel to the
    palette + the ground, clean the edges (mode filter on the colour indices), then flood-fill the ground from the image
    edges -> transparent, drop specks smaller than the filter, trim. Returns the share of the image that stayed."""
    import numpy as np
    from PIL import Image, ImageDraw, ImageFilter

    im = Image.open(src).convert("RGB")
    if smooth:
        im = im.filter(ImageFilter.MedianFilter(smooth))
    rgb = np.asarray(im, dtype=np.float32)
    h, w = rgb.shape[:2]
    pal = np.array([[int(c[i : i + 2], 16) for i in (1, 3, 5)] for c in palette], dtype=np.float32)
    # the backdrop the model really painted (measured on the border), and how far from it still counts as backdrop:
    # never more than half way to the nearest palette colour, so no part of the drawing is ever taken for it
    edge = np.concatenate([rgb[:4].reshape(-1, 3), rgb[-4:].reshape(-1, 3), rgb[:, :4].reshape(-1, 3), rgb[:, -4:].reshape(-1, 3)])
    ref = np.median(edge, axis=0)
    near = float(np.sqrt(((pal - ref) ** 2).sum(-1)).min())
    spread = float(np.percentile(np.sqrt(((edge - ref) ** 2).sum(-1)), 90))
    tol = min(0.5 * near, max(14.0, 2.5 * spread), 60.0)
    cand = (np.sqrt(((rgb - ref) ** 2).sum(-1)) < tol).astype(np.uint8) * 200
    fill = Image.fromarray(cand, "L").copy()  # its own pixels: Pillow 13 ignores drawing on an image sharing numpy memory
    border = [(x, 0) for x in range(w)] + [(x, h - 1) for x in range(w)] + [(0, y) for y in range(h)] + [(w - 1, y) for y in range(h)]
    for xy in border:
        if fill.getpixel(xy) == 200:
            ImageDraw.floodfill(fill, xy, 255, thresh=0)
    back = np.asarray(fill) == 255  # backdrop connected to the edges -> transparent
    hole = np.asarray(fill) == 200  # backdrop enclosed by the drawing -> the colour it sits on (invisible there)
    cols = np.concatenate([pal, np.array([[int(ground[i : i + 2], 16) for i in (1, 3, 5)]], dtype=np.float32)])
    if regions:  # group the picture into a few flat colour areas first, then give each AREA its nearest palette colour:
        # a colour Qwen painted halfway between two palette colours no longer flips pixel by pixel into blotches
        k = min(12, len(pal) + 5)
        q = im.quantize(colors=k, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE)
        qcols = np.array(q.getpalette()[: 3 * k], dtype=np.float32).reshape(-1, 3)
        lut = ((qcols[:, None, :] - pal[None]) ** 2).sum(-1).argmin(-1).astype(np.uint8)
        idx = lut[np.asarray(q)].copy()
    else:
        idx = np.empty((h, w), dtype=np.uint8)
        for y in range(0, h, 256):
            band = rgb[y : y + 256]
            idx[y : y + 256] = ((band[..., None, :] - pal[None, None]) ** 2).sum(-1).argmin(-1)
    idx[hole] = len(cols) - 1
    idx[back] = np.bincount(idx[~back], minlength=len(cols)).argmax() if (~back).any() else 0
    idx = np.asarray(Image.fromarray(idx, "L").filter(ImageFilter.ModeFilter(mode))).copy()
    keep = ~back
    if specks:  # lesson doodles: no loose specks round the subject
        keep = drop_specks(keep, specks)
    al = Image.fromarray(np.where(keep, 255, 0).astype(np.uint8), "L")
    if smooth >= 5:  # an opening: leftover specks go, big shapes keep their outline
        al = al.filter(ImageFilter.MinFilter(5)).filter(ImageFilter.MaxFilter(5))
    al = al.filter(ImageFilter.GaussianBlur(0.6))
    pic = Image.merge("RGBA", (*Image.fromarray(cols[idx].astype(np.uint8), "RGB").split(), al))
    box = al.point(lambda v: 255 if v > 20 else 0).getbbox()
    if box:
        l, t, r, b = box
        pic = pic.crop((max(0, l - 12), max(0, t - 12), min(w, r + 12), min(h, b + 12)))
    pic.save(out)
    return float((np.asarray(al) > 127).mean())


def recolour(src: str, out: str, swap: dict[str, str]) -> None:
    """Exact colour swaps on a palette-snapped picture (the app's colour edits): every pixel of colour A becomes B."""
    import numpy as np
    from PIL import Image

    a = np.asarray(Image.open(src).convert("RGBA")).copy()
    rgb = a[..., :3]
    hexrgb = lambda h: np.array([int(h[i : i + 2], 16) for i in (1, 3, 5)], dtype=np.uint8)  # noqa: E731
    masks = [((rgb == hexrgb(f)).all(-1), hexrgb(t)) for f, t in swap.items()]  # all masks first: A->B and B->A both work
    for m, t in masks:
        rgb[m] = t
    Image.fromarray(a, "RGBA").save(out)


def main() -> int:
    job = json.loads(open(sys.argv[1], encoding="utf-8").read())
    from PIL import Image

    for it in job.get("recolour", []):
        recolour(it["src"], it["out"], it["swap"])
        print(json.dumps({"id": it["id"], "recoloured": len(it["swap"])}), flush=True)

    for it in job.get("items", []):
        if it.get("ground"):
            kept = snap_ground(it["src"], it["out"], it["palette"], it["ground"], int(it.get("mode", 5)), int(it.get("smooth", 5)),
                               specks=int(it.get("specks", 0)))
            check = backdrop_check(it["src"], it["wanted"]) if it.get("wanted") else {}
            print(json.dumps({"id": it["id"], "kept": round(kept, 3), **check}), flush=True)
            share = None
        else:
            share = snap(it["src"], it["out"], it["palette"], it.get("backdrop"), int(it.get("mode", 5)), int(it.get("smooth", 0)))
        if it.get("preview"):  # the drawing on the card colour it will sit on, small (for Claude's review)
            pic = Image.open(it["out"]).convert("RGBA")
            pic.thumbnail((640, 640))
            pad = 24
            card = Image.new("RGBA", (pic.width + 2 * pad, pic.height + 2 * pad), it.get("card") or "#FFFFFF")
            card.alpha_composite(pic, (pad, pad))
            card.convert("RGB").save(it["preview"])
        print(json.dumps({"id": it["id"], "border_plain": None if share is None else round(share, 3)}), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
