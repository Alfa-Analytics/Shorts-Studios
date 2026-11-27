"""Storyboard review page: the scene graph next to the render, one row per scene.

python -m pipeline studio-review --video <id> --short s01  ->  runs/<id>/studio/<short>/full/storyboard_review.html
Self-contained except the MP4s (played from the same folder).
"""

from __future__ import annotations

import base64
import html
import subprocess
from pathlib import Path

from pipeline.schemas import Theme
from pipeline.schemas.studio import ArtDirection, SceneGraph
from pipeline.tools import find_exe


def _frame(mp4: Path, at: float, out: Path) -> str:
    if not mp4.exists():
        return ""
    subprocess.run([find_exe("ffmpeg"), "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{at:.2f}", "-i", str(mp4), "-frames:v", "1",
                    "-vf", "scale=300:-2", "-q:v", "4", str(out)])  # fmt: skip
    if not out.exists():
        return ""
    data = base64.b64encode(out.read_bytes()).decode()
    out.unlink()
    return f"data:image/jpeg;base64,{data}"


def write_review(sdir: Path, short: str) -> Path:
    full = sdir / "full"
    graph = SceneGraph.model_validate_json((sdir / "scene_graph.json").read_text(encoding="utf-8"))
    ad = ArtDirection.model_validate_json((sdir / "art_direction.json").read_text(encoding="utf-8"))
    theme = Theme.model_validate_json((sdir / "theme.json").read_text(encoding="utf-8"))
    real, ph = full / f"{short}-project.mp4", full / f"{short}-placeholder.mp4"
    rows = []
    for s in graph.scenes:
        at = s.start + (s.end - s.start) * 0.7
        fr, fp = _frame(real, at, full / "_r.jpg"), _frame(ph, at, full / "_p.jpg")
        layers = "".join(
            f"<li><b>{html.escape(ly.id)}</b> {ly.type}"
            + (f" · <code>{html.escape(ly.consistency_key)}</code> / {html.escape(ly.variant or '')}" if ly.consistency_key else "")
            + (f" · “{html.escape(ly.text)}”" if ly.text else "") + (f" · label “{html.escape(ly.label)}”" if ly.label else "")
            + (f" · <i>{ly.motion}</i>" if ly.motion != "none" else "")
            + (f"<br><span class='q'>{html.escape(ly.asset_query)}</span>" if ly.asset_query else "") + "</li>"
            for ly in s.layers
        )  # fmt: skip
        rows.append(f"""<tr><td class="n">{s.scene}<br><small>{s.start:.1f}–{s.end:.1f}s</small></td>
<td>{f'<img src="{fr}">' if fr else ''}</td><td>{f'<img src="{fp}">' if fp else ''}</td>
<td><p class="voice">“{html.escape(s.voice)}”</p><p><b>{s.template}</b> · in: {s.transition_in}</p>
<p class="muted">Muted: {html.escape(s.muted_reading)}</p><ul>{layers}</ul></td></tr>""")
    c = ad.candidates[ad.chosen]
    cands = "".join(
        f"<li{' class=chosen' if i == ad.chosen else ''}><b>{html.escape(x.name)}</b> (clarity {x.scores.clarity}, visual {x.scores.visual_potential}, "
        f"fresh {x.scores.freshness})<br><span class='muted'>{html.escape(x.weakness)}</span></li>"
        for i, x in enumerate(ad.candidates)
    )
    sw = "".join(f'<span class="sw" title="{k}" style="background:{v}"></span>' for k, v in theme.palette.model_dump().items() if v)
    page = f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Storyboard review: {html.escape(short)}</title><style>
:root {{ --bg:#f5f4f0; --card:#fff; --ink:#1d1d20; --muted:#666; --line:#e2e0da; --accent:#3a57d6; }}
@media (prefers-color-scheme: dark) {{ :root {{ --bg:#131315; --card:#1c1c20; --ink:#ececf0; --muted:#a0a0a8; --line:#2c2c33; --accent:#8aa0ff; }} }}
body {{ margin:0; background:var(--bg); color:var(--ink); font:15px/1.45 system-ui, "Segoe UI", sans-serif; }}
main {{ max-width:1200px; margin:0 auto; padding:24px 16px; }}
h1 {{ font-size:22px; margin:0 0 6px; }} .muted {{ color:var(--muted); }}
.vids {{ display:grid; grid-template-columns:repeat(auto-fit, minmax(260px, 1fr)); gap:16px; margin:16px 0; }}
.vids video {{ width:100%; aspect-ratio:9/16; background:#000; border-radius:10px; }}
table {{ width:100%; border-collapse:collapse; background:var(--card); border:1px solid var(--line); border-radius:12px; }}
td {{ border-top:1px solid var(--line); padding:10px; vertical-align:top; }} td img {{ width:150px; border-radius:6px; }}
.n {{ font-weight:700; width:60px; }} .voice {{ font-size:16px; margin:0 0 6px; }} ul {{ margin:6px 0 0; padding-left:18px; font-size:13px; }}
.q {{ color:var(--muted); font-size:12px; }} li.chosen {{ border-left:3px solid var(--accent); padding-left:8px; }}
.sw {{ display:inline-block; width:20px; height:20px; border-radius:50%; margin-right:4px; border:1px solid var(--line); }}
th {{ text-align:left; padding:10px; font-size:13px; color:var(--muted); }}
@media (max-width:760px) {{ td img {{ width:100px; }} }}
</style></head><body><main>
<h1>{html.escape(short)}: {html.escape(c.name)}</h1>
<p class="muted">{html.escape(c.mapping)}</p>
<p>Theme <b>{html.escape(theme.name)}</b>: {html.escape(', '.join(theme.mood))} · {theme.texture.kind} · {theme.motif} · {theme.photo_treatment} ·
{theme.typography.display} / {theme.typography.body} / {theme.typography.label} · {', '.join(theme.transitions)}<br>{sw}</p>
<details><summary>Metaphor candidates</summary><ol>{cands}</ol><p>{html.escape(ad.why_chosen)}</p></details>
<div class="vids"><figure><figcaption>With generated assets</figcaption><video controls src="{real.name}"></video></figure>
<figure><figcaption>Placeholders (timing and motion)</figcaption><video controls src="{ph.name}"></video></figure></div>
<table><tr><th>#</th><th>render</th><th>placeholder</th><th>storyboard</th></tr>{''.join(rows)}</table>
</main></body></html>"""
    out = full / "storyboard_review.html"
    out.write_text(page, encoding="utf-8")
    return out
