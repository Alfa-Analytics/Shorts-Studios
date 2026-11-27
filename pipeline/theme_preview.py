"""Style boards: one rendered frame per theme, to judge palettes/type/texture/motif before any short uses them.

uv run python -m pipeline themes --preview   ->  runs/_themes/<name>.png and runs/_themes/boards.png
Every colour and font comes from theme_css(): the board markup itself names none.
"""

from __future__ import annotations

import html
import shutil
import subprocess
from pathlib import Path

from pipeline import ROOT
from pipeline.doctor import hyperframes_bin
from pipeline.motifs import motif_path
from pipeline.schemas.theme import Theme
from pipeline.theme import theme_css
from pipeline.tools import find_exe

GSAP = ROOT / "node_modules" / "hyperframes" / "dist" / "vendor" / "npm" / "gsap@3.15.0" / "dist" / "gsap.min.js"
W, H = 1080, 1920
FW, FH = 760, 760  # motif frame


def board_html(t: Theme) -> str:
    d = motif_path(t.motif, FW, FH, seed=t.name)
    swatches = "".join(
        f'<div class="sw" style="background: var(--{v})"></div>' for v in ("bg-dark", "bg-light", "feature", "ink", "line", "accent")
    )
    words = ["Every", "short", "gets", "its", "own", "theme."]
    caption = " ".join(f'<span class="{"hl" if i == 3 else ""}">{w}</span>' for i, w in enumerate(words))
    return f"""<!doctype html>
<html lang="en"><head><meta charset="UTF-8"><meta name="viewport" content="width={W}, height={H}">
<script src="assets/vendor/gsap.min.js"></script>
<style>
{theme_css(t)}
* {{ margin: 0; padding: 0; box-sizing: border-box; }}
html, body {{ width: {W}px; height: {H}px; overflow: hidden; background: var(--ground); }}
#root {{ position: relative; width: 100%; height: 100%; background: var(--ground); }}
#grain {{ position: absolute; inset: 0; background-image: var(--texture); opacity: var(--texture-opacity); mix-blend-mode: var(--texture-blend); z-index: 9; }}
#label {{ position: absolute; top: 300px; width: 100%; text-align: center; font-family: var(--font-label); font-size: 30px; letter-spacing: .22em; text-transform: uppercase; color: var(--text); }}
#frame {{ position: absolute; left: {(W - FW) // 2}px; top: 400px; width: {FW}px; height: {FH}px; }}
#frame svg {{ overflow: visible; }}
#ground-line {{ position: absolute; left: 90px; top: 1190px; width: 900px; height: 4px; }}
#title {{ position: absolute; top: 1230px; width: 100%; text-align: center; font-family: var(--font-display); font-size: 96px; line-height: 1.02; color: var(--text); }}
#title em {{ color: var(--accent); font-style: italic; }}
#caption {{ position: absolute; top: 1385px; width: 100%; padding: 0 120px; text-align: center; font-family: var(--font-body); font-weight: 500; font-size: 46px; line-height: 1.25; color: var(--text); }}
#caption .hl {{ color: var(--accent); }}
#swatches {{ position: absolute; top: 1500px; width: 100%; display: flex; justify-content: center; gap: 14px; }}
.sw {{ width: 58px; height: 58px; border-radius: 50%; border: 2px solid var(--line); }}
#meta {{ position: absolute; top: 205px; width: 100%; text-align: center; font-family: var(--font-label); font-size: 24px; color: var(--line); }}
</style></head><body>
<div id="root" data-composition-id="main" data-start="0" data-duration="2" data-width="{W}" data-height="{H}">
  <div id="meta">{html.escape(t.name)} · {html.escape(", ".join(t.mood))}</div>
  <div id="label">{html.escape(t.motif)} · {html.escape(t.texture.kind)} · {html.escape(t.photo_treatment)}</div>
  <div id="frame"><svg width="{FW}" height="{FH}" viewBox="0 0 {FW} {FH}">
    <path d="{d}" style="fill: var(--feature)"/>
    <circle cx="{FW / 2}" cy="{FH * 0.58}" r="{FW * 0.17}" style="fill: var(--bg-dark); opacity: .9"/>
    <rect x="{FW * 0.3}" y="{FH * 0.74}" width="{FW * 0.4}" height="10" rx="5" style="fill: var(--accent)"/>
    <path id="outline" d="{d}" style="fill: none; stroke: var(--line); stroke-width: 3"/>
  </svg></div>
  <svg id="ground-line" width="900" height="4"><line id="gl" x1="0" y1="2" x2="900" y2="2" style="stroke: var(--line); stroke-width: 2"/></svg>
  <div id="title">One <em>idea</em>.</div>
  <div id="caption">{caption}</div>
  <div id="swatches">{swatches}</div>
  <div id="grain"></div>
</div>
<script>
  const tl = gsap.timeline({{ paused: true }});
  const o = document.getElementById("outline"); const L = o.getTotalLength();
  tl.fromTo(o, {{ strokeDasharray: L, strokeDashoffset: L }}, {{ strokeDashoffset: 0, duration: 1.2, ease: "power2.inOut" }}, 0);
  tl.fromTo("#gl", {{ strokeDasharray: 900, strokeDashoffset: 900 }}, {{ strokeDashoffset: 0, duration: 1.0, ease: "power2.inOut" }}, 0.2);
  window.__timelines["main"] = tl;
</script></body></html>"""


def render_boards(themes: dict[str, Theme], out_dir: Path) -> Path:
    hf, ffmpeg = hyperframes_bin(), find_exe("ffmpeg")
    out_dir.mkdir(parents=True, exist_ok=True)
    pngs = []
    for name, t in themes.items():
        proj = out_dir / "projects" / name
        (proj / "assets" / "vendor").mkdir(parents=True, exist_ok=True)
        shutil.copy2(GSAP, proj / "assets" / "vendor" / "gsap.min.js")
        if (proj / "assets" / "fonts").exists():
            shutil.rmtree(proj / "assets" / "fonts")
        shutil.copytree(ROOT / "assets" / "fonts", proj / "assets" / "fonts")
        (proj / "index.html").write_text(board_html(t), encoding="utf-8")
        mp4 = proj / "board.mp4"
        subprocess.run([hf, "render", "--quality", "looks", "--output", str(mp4)], cwd=str(proj), capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=600, env={**__import__("os").environ, "CI": "1"})  # fmt: skip
        png = out_dir / f"{name}.png"
        subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-ss", "1.8", "-i", str(mp4), "-frames:v", "1", str(png)], check=True)
        pngs.append(png)
    sheet = out_dir / "boards.png"
    inputs = sum((["-i", str(p)] for p in pngs), [])
    graph = "".join(f"[{i}:v]scale=432:-2[s{i}];" for i in range(len(pngs))) + "".join(f"[s{i}]" for i in range(len(pngs))) + f"hstack=inputs={len(pngs)}"
    subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-y", *inputs, "-filter_complex", graph, str(sheet)], check=True)
    return sheet
