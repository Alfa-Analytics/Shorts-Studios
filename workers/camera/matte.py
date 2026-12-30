"""Cuts the speaker out of a camera recording with Robust Video Matting (GPL-3.0, own use): a video with an alpha
channel (VP9 WebM, which Chrome / HyperFrames plays with transparency), frame by frame with the model's memory of the
last frames, so edges don't flicker. Runs on the GPU the caller picks (CUDA_VISIBLE_DEVICES), else the CPU.

    python matte.py <in video> <out.webm> [--seconds N] [--firm]

--firm (OWNER 2026-12-30, the head stands free on a light page, where a half-transparent rest of the room shows as a pale
ghost around the hair): the model also looks at a larger picture (best for hair; the normal size is best for clothes), what
both are unsure about goes, everything not joined to the person goes, and the edge takes the model's own foreground colour
instead of the room's. Then `Hair` (same day, "its still cutting the hair"): `firm` alone also dropped the loose hair the model
was only 60-90% sure of. Around the head the soft outline is used again, minus what is the room: pixels in another colour than
this person's hair, and texture that stays still over the whole clip (the room's middle picture, camera shake taken out).

Prints one JSON line at the end: {"ok": true, "frames": n, "fps": f, "seconds": s, "device": "cuda"}."""

from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
import torch

MODEL = Path(__file__).parent / "models" / "rvm_mobilenetv3_fp32.torchscript"


def probe(src: str) -> tuple[int, int, float]:
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height,r_frame_rate",
                          "-of", "json", src], capture_output=True, text=True, check=True).stdout  # fmt: skip
    s = json.loads(out)["streams"][0]
    num, den = (int(x) for x in s["r_frame_rate"].split("/"))
    return int(s["width"]), int(s["height"]), num / den if den else 30.0


def ratio(w: int, h: int) -> float:
    """The model's own advice: look at the picture at about 512 px on its long side for the person's outline."""
    return min(1.0, 512 / max(w, h))


def firm(close: torch.Tensor, normal: torch.Tensor) -> torch.Tensor:
    t = ((close - 0.7) / 0.28).clamp(0, 1)
    t = torch.maximum(t * t * (3 - 2 * t), ((normal - 0.85) / 0.13).clamp(0, 1))
    pool = torch.nn.functional.max_pool2d
    small = torch.nn.functional.avg_pool2d(t, 4, ceil_mode=True)
    solid = (-pool(-(small > 0.5).float(), 3, 1, 1)).float()  # thin links are cut
    body = solid.clone()
    body[..., : body.shape[-2] * 2 // 3, :] = 0  # start from the chest and grow through what is solid
    for i in range(400):
        grown = pool(body, 3, 1, 1) * solid
        if i % 20 == 19 and torch.equal(grown, body):
            break
        body = grown
    near = torch.nn.functional.interpolate(pool(body, 7, 1, 3), scale_factor=4, mode="nearest")  # + ~12 px: strands at the edge
    return t * near[..., : t.shape[-2], : t.shape[-1]]


def box(t: torch.Tensor, k: int) -> torch.Tensor:
    return torch.nn.functional.avg_pool2d(torch.nn.functional.pad(t, (k // 2,) * 4, mode="replicate"), k, 1)


def grow(t: torch.Tensor, k: int) -> torch.Tensor:
    return torch.nn.functional.max_pool2d(t, k, 1, k // 2)


def shrink(t: torch.Tensor, k: int) -> torch.Tensor:
    return -grow(-t, k)


def disc(t: torch.Tensor, rx: float, ry: float) -> torch.Tensor:
    """Grow a 0/1 picture by an ellipse."""
    nx, ny = max(1, round(rx)), max(1, round(ry))
    y, x = torch.meshgrid(torch.arange(-ny, ny + 1), torch.arange(-nx, nx + 1), indexing="ij")
    kern = ((x / nx) ** 2 + (y / ny) ** 2 <= 1.05).float()[None, None].to(t.device)
    return (torch.nn.functional.conv2d(torch.nn.functional.pad(t, (nx, nx, ny, ny), mode="replicate"), kern) > 0.5).float()


def frames(src: str, w: int, h: int, dev: str, extra: list[str]):
    rd = subprocess.Popen(["ffmpeg", "-v", "error", "-i", src, *extra, "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], stdout=subprocess.PIPE)
    while len(buf := rd.stdout.read(w * h * 3)) == w * h * 3:
        yield torch.from_numpy(np.frombuffer(buf, np.uint8).reshape(h, w, 3).copy()).to(dev).permute(2, 0, 1)[None].float() / 255
    rd.wait()


class Hair:
    """Gives the loose hair back to a firm cut-out without the room behind it. Sizes are for a 576 px wide picture (`k`)."""

    def __init__(self, src: str, w: int, h: int, dev: str, model):
        self.w, self.h, self.u = w, h, min(w, h) / 576
        self.look = None  # this person's hair colour, steadied over time
        self.last = None
        self.ref = self.free = None
        shots = []
        seconds = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", src],
                                       capture_output=True, text=True, check=True).stdout)  # fmt: skip
        for x in frames(src, w, h, dev, ["-vf", f"fps={min(2.0, 40 / max(seconds, 1)):.4f}"]):  # ~40 pictures over the clip
            pha = model(x, None, None, None, None, ratio(w, h))[1]
            g = self.detail(x.mean(1, keepdim=True))
            if self.ref is None:
                self.ref, self.free = g, (grow(pha, self.k(41)) < 0.1).float()
            shots.append(torch.roll(x, self.shake(g), (-2, -1)).half().cpu())
        self.room = torch.cat(shots).float().median(0)[0][None].mean(1, keepdim=True).to(dev)

    def k(self, n: int) -> int:
        return max(3, int(round(n * self.u))) | 1

    @staticmethod
    def detail(g: torch.Tensor) -> torch.Tensor:
        return g - box(g, 9)

    def shake(self, g: torch.Tensor) -> tuple[int, int]:
        """How far the camera moved since the first picture, read from the room only (phase correlation)."""
        a, b = torch.fft.rfft2(self.ref * self.free), torch.fft.rfft2(g * self.free)
        r = a * b.conj()
        c = torch.fft.irfft2(r / (r.abs() + 1e-6), s=(self.h, self.w))[0, 0]
        n = self.k(48)
        c[n:-n, :] = -1
        c[:, n:-n] = -1
        y, x = divmod(int(c.argmax()), self.w)
        return (y - self.h if y > self.h // 2 else y), (x - self.w if x > self.w // 2 else x)

    def still(self, x: torch.Tensor) -> torch.Tensor:
        """1 where the picture shows the same texture as the empty room does over the whole clip."""
        g = x.mean(1, keepdim=True)
        dy, dx = self.shake(self.detail(g))
        q, k = torch.roll(self.room, (-dy, -dx), (-2, -1)), self.k(11)
        ma, mb = box(g, k), box(q, k)
        va, vb = (box(g * g, k) - ma * ma).clamp(min=0), (box(q * q, k) - mb * mb).clamp(min=0)
        same = (box(g * q, k) - ma * mb) / ((va * vb).sqrt() + 1e-5)
        return ((same - 0.55) / 0.3).clamp(0, 1) * ((vb.sqrt() - 0.012) / 0.02).clamp(0, 1)

    def __call__(self, x: torch.Tensor, fgr: torch.Tensor, close: torch.Tensor, normal: torch.Tensor, hard: torch.Tensor):
        solid = (hard > 0.97).float()
        rows = torch.nonzero(solid[0, 0].sum(1) > 20 * self.u)[:, 0]
        if not rows.numel():
            return hard, None
        y0, k, z = int(rows[0]), self.k, box(x, 5)
        band = slice(y0, y0 + max(4, int(self.h * 0.09)))  # the top of the head = this person's hair
        hair = z[..., band, :].permute(0, 2, 3, 1)[solid[:, 0, band, :] > 0]
        tint = torch.stack([hair[:, 0] - hair[:, 1], hair[:, 1] - hair[:, 2]], -1)
        mid = tint.median(0).values
        look = torch.cat([mid, (tint - mid).abs().median(0).values * 1.48 + 0.008, torch.quantile(hair.mean(1)[:200000], 0.97)[None]])
        self.look = look if self.look is None else self.look * 0.95 + look * 0.05
        mu, sd, bright = self.look[:2], self.look[2:4], self.look[4]
        d = (((torch.stack([z[:, 0] - z[:, 1], z[:, 1] - z[:, 2]], -1)[0] - mu) / sd) ** 2).sum(-1).sqrt()[None, None]
        other = torch.maximum(((d - 2.2) / 1.6).clamp(0, 1), ((z.mean(1, keepdim=True) - bright) / 0.08).clamp(0, 1))
        room = torch.maximum(box(grow(other, k(5)), k(5)), box(grow(self.still(x), k(5)), k(5)) * ((0.62 - normal) / 0.12).clamp(0, 1))
        sure = torch.maximum(normal, close * 0.8)
        s = ((sure - 0.3) / 0.4).clamp(0, 1)
        # loose hair stands out sideways more than up; a tuft above the head is the room, so its reach upwards is short
        half = torch.nn.functional.avg_pool2d(solid, 2, ceil_mode=True)  # round shapes, so the top of the head stays round
        dome = disc(1 - disc(1 - (half > 0.5).float(), 11 * self.u, 11 * self.u), 11 * self.u, 11 * self.u)
        reach = torch.nn.functional.interpolate(disc(dome, 16 * self.u, 6 * self.u), scale_factor=2, mode="bilinear")
        reach = box(reach[..., : self.h, : self.w], k(9))
        inner = shrink(solid, k(9)) * reach  # well inside the person: never touched
        s = torch.maximum(s * s * (3 - 2 * s) * (1 - room), inner)
        head = torch.zeros_like(s)
        head[..., : y0 + int(self.h * 0.24), :] = 1  # below the hair the firm cut-out stays
        head = box(head, k(41))
        s = s * box(box(grow(solid, k(45)), k(25)), k(25)) * reach * head + hard * (1 - head)
        shut = shrink(grow(s, k(19)), k(19))  # small holes in the hair close
        s = torch.maximum(s, box(shut, 5) * (1 - other) * reach * head * ((sure - 0.25) / 0.2).clamp(0, 1))
        firm_part = torch.maximum(grow(shrink(s, k(15)), k(19)), 1 - head)  # thin spikes of the room go
        s = box(s * box(firm_part, 5), 3)
        if self.last is not None:  # the hair's edge doesn't flicker
            s = torch.maximum(inner, s * (1 - head * 0.4) + self.last * head * 0.4)
        self.last = s
        num, den = x * solid, solid
        for _ in range(3):
            num, den = box(num, k(21)), box(den, k(21))
        near = torch.where(den > 1e-3, num / (den + 1e-4), fgr)  # an edge is never brighter than the hair beside it
        mix = ((1 - s) * 2.5).clamp(0, 1)
        edge = torch.minimum(x, near * 1.3) * head + fgr.clamp(0, 1) * (1 - head)
        return s, x * (1 - mix) + edge * mix


def main(argv: list[str]) -> int:
    src, dst = argv[0], argv[1]
    limit = float(argv[argv.index("--seconds") + 1]) if "--seconds" in argv else None
    w, h, fps = probe(src)
    dev = "cuda" if torch.cuda.is_available() else "cpu"
    model = torch.jit.load(str(MODEL), map_location=dev).eval()
    dec = ["ffmpeg", "-v", "error", "-i", src] + (["-t", str(limit)] if limit else []) + ["-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
    enc = ["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgba", "-s", f"{w}x{h}", "-r", f"{fps}", "-i", "-",
           "-c:v", "libvpx-vp9", "-pix_fmt", "yuva420p", "-b:v", "0", "-crf", "18", "-row-mt", "1", "-deadline", "good",
           "-cpu-used", "4", "-auto-alt-ref", "0", dst]  # fmt: skip
    rd = subprocess.Popen(dec, stdout=subprocess.PIPE)
    wr = subprocess.Popen(enc, stdin=subprocess.PIPE)
    rec, n, size, t0, r = [None] * 4, 0, w * h * 3, time.time(), ratio(w, h)
    clean = "--firm" in argv
    rec2, r2 = [None] * 4, min(1.0, 820 / max(w, h))
    with torch.no_grad():
        hair = Hair(src, w, h, dev, model) if clean else None
        if clean:  # the model needs a few seconds to tell the person from the furniture: let it see the start once first
            for x in frames(src, w, h, dev, ["-t", "5"]):
                rec = model(x, *rec, r)[2:]
                rec2 = model(x, *rec2, r2)[2:]
        while True:
            buf = rd.stdout.read(size)
            if len(buf) < size:
                break
            rgb = torch.from_numpy(np.frombuffer(buf, np.uint8).reshape(h, w, 3).copy()).to(dev)
            x = rgb.permute(2, 0, 1).unsqueeze(0).float() / 255
            fgr, pha, *rec = model(x, *rec, r)
            if clean:
                fgr, close, *rec2 = model(x, *rec2, r2)
                pha, colour = hair(x, fgr, close, pha, firm(close, pha))
                rgb = ((x if colour is None else colour).clamp(0, 1)[0].permute(1, 2, 0) * 255).round().to(torch.uint8)
            a = (pha[0, 0] * 255).round().clamp(0, 255).to(torch.uint8)
            wr.stdin.write(torch.cat([rgb, a.unsqueeze(-1)], dim=-1).cpu().numpy().tobytes())
            n += 1
    wr.stdin.close()
    ok = wr.wait() == 0 and rd.wait() == 0 and n > 0
    print(json.dumps({"ok": ok, "frames": n, "fps": round(fps, 3), "seconds": round(time.time() - t0, 1), "device": dev}), flush=True)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
