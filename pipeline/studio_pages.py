"""Studio proof pages (self-contained HTML, images embedded):

asset_demo(run_dir, sid)   runs/<id>/studio/<sid>/asset_demo.html
    The short's most recurring object in every variant (made from its anchor picture), next to the pictures the same
    key had before (older text-only generations still in the library), and its anchor treated in three themes.
variety(runs, video_ids)   runs/_variety/index.html
    Every studio short of the given videos side by side: video, metaphor, theme, fonts, texture, motif, templates,
    S5 scores; plus a pairwise check of what differs between shorts (metaphor, palette, fonts, motif, texture).
"""

from __future__ import annotations

import base64
import colorsys
import html
import json
from collections import Counter
from pathlib import Path

from pipeline import library
from pipeline.schemas import Theme
from pipeline.schemas.studio import ArtDirection, SceneGraph

CSS = """
:root { --bg:#f5f4f0; --card:#fff; --ink:#1d1d20; --muted:#666; --line:#e2e0da; --accent:#3a57d6; }
@media (prefers-color-scheme: dark) { :root { --bg:#131315; --card:#1c1c20; --ink:#ececf0; --muted:#a0a0a8; --line:#2c2c33; --accent:#8aa0ff; } }
body { margin:0; background:var(--bg); color:var(--ink); font:15px/1.45 system-ui, "Segoe UI", sans-serif; }
main { max-width:1280px; margin:0 auto; padding:24px 16px; }
h1 { font-size:22px; margin:0 0 6px; } h2 { font-size:17px; margin:28px 0 8px; } .muted { color:var(--muted); }
.row { display:flex; flex-wrap:wrap; gap:12px; }
.tile { background:var(--card); border:1px solid var(--line); border-radius:10px; padding:10px; width:220px; }
.tile img { width:100%; height:200px; object-fit:contain; display:block; }
.tile .cap { font-size:12px; margin-top:6px; } .tile.old { opacity:.8; }
.sw { display:inline-block; width:16px; height:16px; border-radius:50%; margin-right:3px; border:1px solid var(--line); vertical-align:middle; }
.grid { display:grid; grid-template-columns:repeat(auto-fill, minmax(230px, 1fr)); gap:14px; }
.card { background:var(--card); border:1px solid var(--line); border-radius:12px; padding:10px; font-size:13px; }
.card video { width:100%; aspect-ratio:9/16; background:#000; border-radius:8px; }
.card h3 { font-size:14px; margin:8px 0 4px; }
table { border-collapse:collapse; background:var(--card); font-size:13px; } td, th { border:1px solid var(--line); padding:6px 8px; text-align:left; }
.bad { color:#c0392b; font-weight:600; } .ok { color:#2e8b57; }
"""


def _img(path: Path) -> str:
    return "data:image/png;base64," + base64.b64encode(path.read_bytes()).decode() if path.exists() else ""


def _page(title: str, body: str) -> str:
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
            f"<title>{html.escape(title)}</title><style>{CSS}</style></head><body><main>{body}</main></body></html>")  # fmt: skip


def _swatches(t: Theme) -> str:
    return "".join(f'<span class="sw" title="{k}" style="background:{v}"></span>' for k, v in t.palette.model_dump().items() if v)


# ---------------------------------------------------------------- Phase C: one object, its variants, three themes


def asset_demo(run_dir: Path, sid: str, log) -> Path:
    from pipeline.studio_render import treat_assets

    sdir = run_dir / "studio" / sid
    graph = SceneGraph.model_validate_json((sdir / "scene_graph.json").read_text(encoding="utf-8"))
    ad = ArtDirection.model_validate_json((sdir / "art_direction.json").read_text(encoding="utf-8"))
    uses: dict[str, list] = {}
    for s in graph.scenes:
        for ly in s.layers:
            if ly.type in ("cutout", "illustration") and ly.consistency_key and ly.asset_query:
                uses.setdefault(ly.consistency_key, [])
                if all(library.vkey(v.variant, v.asset_query) != library.vkey(ly.variant, ly.asset_query) for _, v in uses[ly.consistency_key]):
                    uses[ly.consistency_key].append((s.scene, ly))
    key = max(uses, key=lambda k: (len({library._norm_query(ly.asset_query) for _, ly in uses[k]}), len(uses[k])))
    work = sdir / "demo"
    found = {}
    for _, ly in uses[key]:
        e = library.find(key, ly.variant, ly.asset_query)
        if e:
            found[(key, library.vkey(ly.variant, ly.asset_query))] = e
    files = treat_assets(found, ad.theme, work / "treated", log)
    tiles = []
    for scene, ly in uses[key]:
        k = (key, library.vkey(ly.variant, ly.asset_query))
        e = found.get(k)
        how = "anchor (text to image)" if e and not e.get("made_from") else (f"made from {e['made_from']}" if e else "missing")
        tiles.append(f'<div class="tile"><img src="{_img(work / "treated" / files[k]) if k in files else ""}" alt="">'
                     f'<div class="cap"><b>{html.escape(ly.variant or "base")}</b> · scene {scene}<br>{html.escape(how)}<br>'
                     f'<span class="muted">{html.escape(ly.asset_query)}</span></div></div>')  # fmt: skip
    current = {e["file"] for e in found.values()}
    old = [e for e in library.load_index() if e["key"] == key and e["file"] not in current and not e.get("made_from")]
    old_tiles = "".join(f'<div class="tile old"><img src="{_img(library.LIB / e["file"])}" alt=""><div class="cap">{html.escape(e["variant"])}'
                        f'{" (rejected)" if e.get("rejected") else ""}<br><span class="muted">earlier text-only generation</span></div></div>'
                        for e in old[:6])  # fmt: skip
    # the anchor in three themes: this short's, then the episode's other shorts' (or presets)
    anchor = found.get((key, library.vkey(uses[key][0][1].variant, uses[key][0][1].asset_query)))
    themes = [ad.theme]
    for f in sorted((run_dir / "studio").glob("s*/theme.json")):
        t = Theme.model_validate_json(f.read_text(encoding="utf-8"))
        if f.parent.name != sid and t.photo_treatment and all(t.name != x.name for x in themes):
            themes.append(t)
    if len(themes) < 3:
        from pipeline.theme import load_presets

        themes += [t for n, t in load_presets().items() if all(t.name != x.name for x in themes)][: 3 - len(themes)]
    theme_tiles = []
    for t in themes[:3]:
        if not anchor:
            break
        f = treat_assets({(key, "t-" + library.slug(t.name)): anchor}, t, work / "themes", log)
        img = work / "themes" / next(iter(f.values()))
        theme_tiles.append(f'<div class="tile" style="background:{t.palette.bg_light}"><img src="{_img(img)}" alt="">'
                           f'<div class="cap" style="color:{t.palette.ink}"><b>{html.escape(t.name)}</b> · {t.photo_treatment}<br>{_swatches(t)}</div></div>')  # fmt: skip
    body = (f"<h1>Asset factory: {html.escape(key)}</h1><p class='muted'>Short {sid} · {html.escape(graph.metaphor)}. Library pictures are "
            f"stored neutral; every tile below is treated at render time with the theme named.</p>"
            f"<h2>One object, every state it has in this short</h2><div class='row'>{''.join(tiles)}</div>"
            + (f"<h2>Before: the same key from earlier, independent text-only generations</h2><div class='row'>{old_tiles}</div>" if old_tiles else "")
            + f"<h2>The anchor picture in three themes</h2><div class='row'>{''.join(theme_tiles)}</div>")  # fmt: skip
    out = sdir / "asset_demo.html"
    out.write_text(_page(f"Asset demo {sid}", body), encoding="utf-8")
    return out


# ---------------------------------------------------------------- Phase D: variety across shorts and episodes


def _hue(hex_: str) -> float:
    r, g, b = (int(hex_.lstrip("#")[i : i + 2], 16) / 255 for i in (0, 2, 4))
    return colorsys.rgb_to_hls(r, g, b)[0] * 360


def _hue_gap(a: str, b: str) -> float:
    d = abs(_hue(a) - _hue(b)) % 360
    return min(d, 360 - d)


def differences(a: dict, b: dict) -> list[str]:
    """What visibly differs between two shorts (the variety test)."""
    ta, tb = a["theme"], b["theme"]
    out = []
    if a["metaphor"] != b["metaphor"]:
        out.append("metaphor")
    if _hue_gap(ta.palette.accent, tb.palette.accent) >= 25:
        out.append("accent")
    if ta.ground != tb.ground or _hue_gap(ta.palette.bg_light, tb.palette.bg_light) >= 20:
        out.append("ground")
    if ta.typography.display != tb.typography.display:
        out.append("display font")
    if ta.motif != tb.motif:
        out.append("motif")
    if ta.texture.kind != tb.texture.kind:
        out.append("texture")
    if ta.photo_treatment != tb.photo_treatment:
        out.append("treatment")
    return out


def variety(runs: Path, video_ids: list[str]) -> Path:
    shorts = []
    for vid in video_ids:
        for sdir in sorted((runs / vid / "studio").glob("s*")):
            if not (sdir / "art_direction.json").exists() or not (sdir / "scene_graph.json").exists():
                continue
            ad = ArtDirection.model_validate_json((sdir / "art_direction.json").read_text(encoding="utf-8"))
            g = SceneGraph.model_validate_json((sdir / "scene_graph.json").read_text(encoding="utf-8"))
            rv = json.loads((sdir / "review.json").read_text(encoding="utf-8")) if (sdir / "review.json").exists() else None
            mp4 = runs / vid / "out" / f"{sdir.name}.mp4"
            shorts.append({"video": vid, "sid": sdir.name, "metaphor": g.metaphor, "theme": ad.theme, "graph": g, "review": rv,
                           "mp4": f"../{vid}/out/{sdir.name}.mp4" if mp4.exists() else None})  # fmt: skip
    cards = []
    for s in shorts:
        t, g = s["theme"], s["graph"]
        used = Counter(sc.template for sc in g.scenes)
        rv = s["review"]
        score = (" → ".join(f"{r['mean']:.1f}" for r in rv["rounds"]) + (f" (weak left: {rv['rounds'][-1]['weak']})" if rv["rounds"][-1]["weak"] else "")) if rv else "not reviewed"
        cards.append(f"""<div class="card">{f'<video controls preload="metadata" src="{s["mp4"]}"></video>' if s["mp4"] else '<p class="bad">not rendered</p>'}
<h3>{html.escape(s['video'])} · {s['sid']}</h3><p><b>{html.escape(s['metaphor'])}</b></p>
<p>{_swatches(t)}<br>{html.escape(t.name)} · {', '.join(t.mood)}<br>{t.ground} ground · {t.texture.kind} · {t.motif} · {t.photo_treatment}<br>
{t.typography.display} / {t.typography.body}<br>{', '.join(t.transitions)}</p>
<p class="muted">{len(g.scenes)} scenes: {', '.join(f'{k} ×{v}' for k, v in used.most_common())}</p><p>S5 score: {score}</p></div>""")  # fmt: skip
    rows = []
    for i, a in enumerate(shorts):
        for b in shorts[i + 1 :]:
            d = differences(a, b)
            cls = "ok" if len(d) >= 4 else "bad"
            rows.append(f"<tr><td>{a['video']} {a['sid']}</td><td>{b['video']} {b['sid']}</td><td class='{cls}'>{len(d)}/7</td><td>{', '.join(d)}</td></tr>")
    body = (f"<h1>Studio variety: {len(shorts)} shorts from {len(video_ids)} episode(s)</h1>"
            "<p class='muted'>Each short is designed from its own content. Same craft (paper, cut-outs, quiet captions), different worlds. "
            "The table counts what differs between every pair; fewer than 4 of 7 is flagged.</p>"
            f"<div class='grid'>{''.join(cards)}</div><h2>Pairwise differences</h2>"
            f"<table><tr><th>short</th><th>short</th><th>differs</th><th>what</th></tr>{''.join(rows)}</table>")  # fmt: skip
    out = runs / "_variety" / "index.html"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(_page("Studio variety", body), encoding="utf-8")
    return out


# ---------------------------------------------------------------- Phase F: the art director's rounds, before / after


def review_page(run_dir: Path, sid: str) -> Path | None:
    sdir = run_dir / "studio" / sid
    if not (sdir / "review.json").exists():
        return None
    rv = json.loads((sdir / "review.json").read_text(encoding="utf-8"))
    g = SceneGraph.model_validate_json((sdir / "scene_graph.json").read_text(encoding="utf-8"))
    rounds = rv["rounds"]
    head = " → ".join(f"round {r['round']}: mean {r['mean']:.2f}" for r in rounds)
    blocks = []
    for r in rounds:
        by = {s["scene"]: s for s in r["scores"]}
        applied = r.get("applied", {})
        nxt = next((x for x in rounds if x["round"] == r["round"] + 1), None)
        tiles = []
        for f in r["frames"]:
            n = int(Path(f).stem[2:])
            sc = by.get(n, {})
            fixed = n in applied.get("replaced", [])
            after = f"<img src='{_img(sdir / f.replace(f'round{r['round']}', f'round{r['round'] + 1}'))}' alt='after'>" if fixed and nxt else ""
            tiles.append(f"<div class='tile'><img src='{_img(sdir / f)}' alt=''>{after}<div class='cap'><b>scene {n}: {sc.get('score', '?')}/5</b>"
                         f"{' · <span class=bad>redone</span>' if fixed else ''}<br>{html.escape('; '.join(sc.get('problems', [])))}"
                         f"{'<br>rejected: ' + html.escape(', '.join(sc.get('reject_assets', []))) if sc.get('reject_assets') else ''}</div></div>")  # fmt: skip
        extra = ""
        if applied:
            extra = (f"<p>Applied: scenes redone {applied.get('replaced')}; pictures rejected: {len(applied.get('rejected', []))}"
                     f"{'; fixes dropped: ' + html.escape('; '.join(applied['dropped'])) if applied.get('dropped') else ''}</p>")  # fmt: skip
        blocks.append(f"<h2>Round {r['round']} · mean {r['mean']:.2f} · weak {r['weak'] or 'none'} · {r['review_s']:.0f}s ${r['cost_usd']:.2f}</h2>"
                      f"<p class='muted'>{html.escape(r['summary'])}</p>{extra}<div class='row'>{''.join(tiles)}</div>")  # fmt: skip
    body = (f"<h1>Art-director review: {sid}</h1><p><b>{html.escape(g.metaphor)}</b></p><p>{head} · {rv['seconds']:.0f}s in all, "
            f"${rv['cost_usd']:.2f}</p><p class='muted'>One frame per scene, 70% into its beat. A redone scene shows its frame before (top) and after "
            f"(bottom).</p>{''.join(blocks)}")  # fmt: skip
    out = sdir / "review.html"
    out.write_text(_page(f"Review {sid}", body), encoding="utf-8")
    return out
