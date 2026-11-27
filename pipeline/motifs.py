"""Motif shapes: the recurring frame of a short (circle, arch, window, blob, hexagon, torn-paper patch).

Each returns an SVG path for a w x h box, used both as the clip of the framed subject and as the outline
that draws itself on. Irregular shapes are seeded, so a short always gets the same shape.
"""

from __future__ import annotations

import math
import random


def _fmt(pts: list[tuple[float, float]]) -> str:
    return "M" + " L".join(f"{x:.1f},{y:.1f}" for x, y in pts) + " Z"


def motif_path(motif: str, w: float, h: float, seed: str = "x") -> str:
    rnd = random.Random(seed)
    if motif == "circle":
        r = min(w, h) / 2
        cx, cy = w / 2, h / 2
        return f"M{cx - r:.1f},{cy:.1f} A{r:.1f},{r:.1f} 0 1 1 {cx + r:.1f},{cy:.1f} A{r:.1f},{r:.1f} 0 1 1 {cx - r:.1f},{cy:.1f} Z"
    if motif == "arch":
        r = w / 2
        return f"M0,{h:.1f} L0,{r:.1f} A{r:.1f},{r:.1f} 0 0 1 {w:.1f},{r:.1f} L{w:.1f},{h:.1f} Z"
    if motif == "window":
        r = min(w, h) * 0.035
        return (f"M{r:.1f},0 L{w - r:.1f},0 Q{w:.1f},0 {w:.1f},{r:.1f} L{w:.1f},{h - r:.1f} Q{w:.1f},{h:.1f} {w - r:.1f},{h:.1f} "
                f"L{r:.1f},{h:.1f} Q0,{h:.1f} 0,{h - r:.1f} L0,{r:.1f} Q0,0 {r:.1f},0 Z")  # fmt: skip
    if motif == "hexagon":
        cx, cy, r = w / 2, h / 2, min(w, h) / 2
        return _fmt([(cx + r * math.cos(math.radians(60 * i - 90)), cy + r * math.sin(math.radians(60 * i - 90))) for i in range(6)])
    if motif == "blob":
        cx, cy = w / 2, h / 2
        n = 7
        radii = [0.86 + 0.14 * rnd.random() for _ in range(n)]
        pts = [(cx + w / 2 * radii[i] * math.cos(2 * math.pi * i / n), cy + h / 2 * radii[i] * math.sin(2 * math.pi * i / n)) for i in range(n)]
        d = f"M{(pts[0][0] + pts[-1][0]) / 2:.1f},{(pts[0][1] + pts[-1][1]) / 2:.1f}"
        for i in range(n):
            x, y = pts[i]
            nx, ny = pts[(i + 1) % n]
            d += f" Q{x:.1f},{y:.1f} {(x + nx) / 2:.1f},{(y + ny) / 2:.1f}"
        return d + " Z"
    if motif == "torn":
        pts: list[tuple[float, float]] = []
        step = 26
        for x in range(0, int(w), step):  # top edge
            pts.append((x, rnd.uniform(0, 14)))
        for y in range(0, int(h), step):  # right
            pts.append((w - rnd.uniform(0, 14), y))
        for x in range(int(w), 0, -step):  # bottom
            pts.append((x, h - rnd.uniform(0, 14)))
        for y in range(int(h), 0, -step):  # left
            pts.append((rnd.uniform(0, 14), y))
        return _fmt(pts)
    raise ValueError(f"unknown motif {motif!r}")
