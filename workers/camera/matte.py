"""Cuts the speaker out of a camera recording with Robust Video Matting (GPL-3.0, own use): a video with an alpha
channel (VP9 WebM, which Chrome / HyperFrames plays with transparency), frame by frame with the model's memory of the
last frames, so edges don't flicker. Runs on the GPU the caller picks (CUDA_VISIBLE_DEVICES), else the CPU.

    python matte.py <in video> <out.webm> [--seconds N]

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


def main(argv: list[str]) -> int:
    src, dst = argv[0], argv[1]
    limit = float(argv[argv.index("--seconds") + 1]) if "--seconds" in argv else None
    w, h, fps = probe(src)
    dev = "cuda" if torch.cuda.is_available() else "cpu"
    model = torch.jit.load(str(MODEL), map_location=dev).eval()
    dec = ["ffmpeg", "-v", "error", "-i", src] + (["-t", str(limit)] if limit else []) + ["-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
    enc = ["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgba", "-s", f"{w}x{h}", "-r", f"{fps}", "-i", "-",
           "-c:v", "libvpx-vp9", "-pix_fmt", "yuva420p", "-b:v", "0", "-crf", "30", "-row-mt", "1", "-deadline", "good",
           "-cpu-used", "4", "-auto-alt-ref", "0", dst]  # fmt: skip
    rd = subprocess.Popen(dec, stdout=subprocess.PIPE)
    wr = subprocess.Popen(enc, stdin=subprocess.PIPE)
    rec, n, size, t0, r = [None] * 4, 0, w * h * 3, time.time(), ratio(w, h)
    with torch.no_grad():
        while True:
            buf = rd.stdout.read(size)
            if len(buf) < size:
                break
            rgb = torch.from_numpy(np.frombuffer(buf, np.uint8).reshape(h, w, 3).copy()).to(dev)
            x = rgb.permute(2, 0, 1).unsqueeze(0).float() / 255
            fgr, pha, *rec = model(x, *rec, r)
            a = (pha[0, 0] * 255).round().clamp(0, 255).to(torch.uint8)
            wr.stdin.write(torch.cat([rgb, a.unsqueeze(-1)], dim=-1).cpu().numpy().tobytes())
            n += 1
    wr.stdin.close()
    ok = wr.wait() == 0 and rd.wait() == 0 and n > 0
    print(json.dumps({"ok": ok, "frames": n, "fps": round(fps, 3), "seconds": round(time.time() - t0, 1), "device": dev}), flush=True)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
