"""Keep a cut-out speaker centred: follow the head across the frame and crop a square around it, smoothed over time,
so the speaker sits steady inside the video's circle. Two passes over the video, one frame in memory at a time (a
1080p minute held whole would be ~13 GB of RAM).

    python track_crop.py <in.webm with alpha> <out.webm> [size=640] [height]
With a height, the crop is a WIDE box of size x height (OWNER 2026-12-12: the speaker in a wide box, not a circle):
as wide as the frame allows, the head a little below its top edge.

Square side = the short side of the frame. Landscape: full height. Portrait: the square starts a little above the
head (the median head top over the clip). Prints one JSON line: frames, head range, sizes."""

from __future__ import annotations

import json
import subprocess
import sys

import numpy as np


def frames(src: str, w: int, h: int):
    dec = subprocess.Popen(["ffmpeg", "-v", "error", "-c:v", "libvpx-vp9", "-i", src, "-f", "rawvideo", "-pix_fmt", "rgba", "-"],
                           stdout=subprocess.PIPE)  # fmt: skip
    while True:
        buf = dec.stdout.read(w * h * 4)
        if len(buf) < w * h * 4:
            break
        yield np.frombuffer(buf, np.uint8).reshape(h, w, 4)
    dec.wait()


def main(argv: list[str]) -> int:
    src, dst = argv[0], argv[1]
    size = int(argv[2]) if len(argv) > 2 else 640
    out_h = int(argv[3]) if len(argv) > 3 else size
    info = json.loads(subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height,r_frame_rate",
                                      "-of", "json", src], capture_output=True, text=True, check=True).stdout)["streams"][0]  # fmt: skip
    w, h = info["width"], info["height"]
    num, den = map(int, info["r_frame_rate"].split("/"))
    fps = num / den
    side = min(w, h)
    if out_h != size:  # a box: the widest crop with the output's shape
        cw = min(w, int(h * size / out_h))
        ch = int(round(cw * out_h / size))
    else:
        cw = ch = side
    xs, tops = [], []  # pass 1: head centre (x) and head top (y) only
    for f in frames(src, w, h):
        a = f[:, :, 3].astype(np.float32)
        rows = np.nonzero(a.sum(1) > 255 * 6)[0]
        top_y = int(rows[0]) if rows.size else (tops[-1] if tops else 0)
        tops.append(top_y)
        head = a[top_y: top_y + max(1, int(side * 0.45))]
        col = head.sum(0)
        xs.append(float((col * np.arange(w)).sum() / col.sum()) if col.sum() > 0 else (xs[-1] if xs else w / 2))
    if not xs:
        print(json.dumps({"ok": False, "error": "no frames"}))
        return 2
    k = max(3, int(fps * 0.6)) | 1
    xs = np.convolve(np.pad(np.array(xs), k // 2, mode="edge"), np.ones(k) / k, mode="valid")
    half = cw // 2
    xs = np.clip(xs, half, w - half)
    top = 0 if h <= w and ch == h else int(np.clip(np.median(tops) - ch * 0.1, 0, h - ch))
    enc = subprocess.Popen(["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgba", "-s", f"{cw}x{ch}", "-r", f"{fps:g}",
                            "-i", "-", "-vf", f"scale={size}:{out_h}:flags=lanczos", "-c:v", "libvpx-vp9", "-pix_fmt", "yuva420p",
                            "-crf", "18", "-b:v", "0", "-g", "30", "-row-mt", "1", "-an", dst], stdin=subprocess.PIPE)  # fmt: skip
    for x, f in zip(xs, frames(src, w, h)):  # pass 2: crop, one frame at a time
        x0 = int(round(x)) - half
        enc.stdin.write(np.ascontiguousarray(f[top:top + ch, x0:x0 + cw]).tobytes())
    enc.stdin.close()
    enc.wait()
    print(json.dumps({"ok": enc.returncode == 0, "frames": len(xs), "head_x_min": round(float(xs.min())), "head_x_max": round(float(xs.max())),
                      "top": top, "src": f"{w}x{h}", "out": f"{size}x{out_h}"}))  # fmt: skip
    return 0 if enc.returncode == 0 else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
