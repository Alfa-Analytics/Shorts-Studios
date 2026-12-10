"""runs/<id>/review.html: the Phase 1 quality report (python -m pipeline review --video <id>).

Written automatically at the end of every run that got as far as stage 08. Self-contained except the
MP4s, which it plays from out/ next to it (open the file from the run folder). Ratings and notes are
saved with a download button as feedback.json (a static page can't write files); put that file in
the run folder and the next report shows it pre-filled.
"""

from __future__ import annotations

import base64
import html
import json
import re
import subprocess
from pathlib import Path

import yaml

from pipeline.config import Config
from pipeline.runner import RunState
from pipeline.schemas import Analysis, Compose, Render, Scripts, Selection, Transcript
from pipeline.scriptlint import lint_script, ngram_overlap, sentences, spoken_text, words
from pipeline.stages.publish import youtube_at
from pipeline.stages.transcribe import fmt_ts
from pipeline.tools import find_exe

SAFE_TOP, SAFE_BOTTOM = 250, 400  # px kept clear for platform UI (1080x1920)
BANDS = {  # template -> (caption band, main subject band), y in px
    "kinetic": ((1090, 1310), (300, 1000)),
    "collage": ((1290, 1480), (318, 1200)),
    "studio": ((1290, 1480), (318, 1270)),
}


def _load(path: Path, model):
    return model.model_validate_json(path.read_text(encoding="utf-8")) if path.exists() else None


def audio_checks(mp4: Path) -> dict:
    ffmpeg = find_exe("ffmpeg")
    if not ffmpeg or not mp4.exists():
        return {}
    out = subprocess.run(
        [ffmpeg, "-hide_banner", "-nostats", "-i", str(mp4), "-vn", "-af", "ebur128=peak=true,silencedetect=noise=-40dB:d=0.3", "-f", "null", "-"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )  # fmt: skip
    err = out.stderr
    summary = err[err.rfind("Summary:") :] if "Summary:" in err else ""
    lufs = re.search(r"I:\s+(-?[\d.]+) LUFS", summary)
    peak = re.search(r"True peak:\s+Peak:\s+(-?[\d.]+|-inf) dBFS", summary, re.S)
    silences = [float(x) for x in re.findall(r"silence_duration: ([\d.]+)", err)]
    tp = float(peak.group(1)) if peak and peak.group(1) != "-inf" else None
    return {
        "lufs": float(lufs.group(1)) if lufs else None,
        "true_peak": tp,
        "longest_silence": max(silences, default=0.0),
        "clipping": tp is not None and tp >= -0.1,
    }


def layout_findings(proj: Path) -> list[str]:
    f = proj / "check.json"
    if not f.exists():
        return []
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return []
    out = []
    for sec in ("layout", "lint", "runtime", "craft"):
        for x in (data.get(sec) or {}).get("findings", []) or []:
            if x.get("severity") in ("error", "warning"):
                times = x.get("times") or ([x["time"]] if "time" in x else [])
                when = f" at {', '.join(f'{t:.1f}s' for t in times[:4])}" if times else ""
                out.append(f"{x.get('severity')}: {x.get('code')} {x.get('selector', '')}{when}: {x.get('message', '')}")
    return out


def _img_data(path: Path) -> str:
    return "data:image/jpeg;base64," + base64.b64encode(path.read_bytes()).decode() if path.exists() else ""


def _flag(ok: bool, text: str) -> str:
    return f'<span class="flag {"ok" if ok else "bad"}">{html.escape(text)}</span>'


def write_review(run_dir: Path, config: Config) -> Path | None:
    rend = _load(run_dir / "render.json", Render)
    scripts = _load(run_dir / "scripts.json", Scripts)
    sel = _load(run_dir / "selection.json", Selection)
    if not (rend and scripts and sel):
        return None
    comp = _load(run_dir / "compose.json", Compose)
    analysis = _load(run_dir / "analysis.json", Analysis)
    transcript = _load(run_dir / "transcript.json", Transcript)
    full_text = " ".join(s.text for s in transcript.segments) if transcript else ""
    state = RunState.load(run_dir)
    feedback = {}
    if (run_dir / "feedback.json").exists():
        try:
            feedback = json.loads((run_dir / "feedback.json").read_text(encoding="utf-8")).get("shorts", {})
        except (json.JSONDecodeError, AttributeError):
            feedback = {}
    sc_by = {s.short_id: s for s in scripts.scripts}
    sh_by = {s.short_id: s for s in sel.shorts}
    comp_by = {c.short_id: c for c in comp.compositions} if comp else {}

    stage_rows = "".join(
        f"<tr><td>{r.stage} {r.name}</td><td>{r.status}</td><td>{r.duration_s:.1f}s</td><td>{r.backend or ''}</td>"
        f"<td>{f'${r.llm_cost_usd:.2f}' if r.llm_cost_usd is not None else ''}</td><td>{(r.finished_at or '')[:19].replace('T', ' ')}</td></tr>"
        for r in state.stages.values()
    )
    total_llm = sum(r.llm_cost_usd or 0 for r in state.stages.values())

    cards = []
    for r in rend.shorts:
        sc, sh = sc_by.get(r.short_id), sh_by.get(r.short_id)
        if not sc or not sh:
            continue
        m = sh.moment
        lint = lint_script(sc, config, sh.context_text, sel.source.url.startswith("project:"))
        text = spoken_text(sc)
        wc = len(words(text))
        wpm = wc / (r.duration_s / 60) if r.duration_s else 0
        orig = ngram_overlap(re.sub(r"[\"“][^\"”]+[\"”]", " ", text), full_text) if full_text else lint.overlap
        aud = audio_checks(run_dir / r.mp4)
        hist = sorted((run_dir / "out" / "history").glob(f"{r.short_id}.*.mp4")) if (run_dir / "out" / "history").exists() else []
        before = hist[-1].relative_to(run_dir).as_posix() if hist else None
        c = comp_by.get(r.short_id)
        findings = layout_findings(run_dir / c.path) if c else []
        fb = feedback.get(r.short_id, {})

        script_html = f'<p class="hook"><b>Hook</b> {html.escape(sc.hook)}</p>' + "".join(
            f"<p><b>Beat {i}</b> {html.escape(b)}</p>" for i, b in enumerate(sc.body, 1)
        ) + f'<p class="payoff"><b>Payoff</b> {html.escape(sc.payoff)}</p>' + (f"<p><b>CTA</b> {html.escape(sc.cta)}</p>" if sc.cta else "")
        violations = "".join(f"<li class='bad'>{html.escape(e)}</li>" for e in lint.errors) + "".join(
            f"<li class='warn'>{html.escape(w)}</li>" for w in lint.warnings
        ) or "<li class='ok'>no rule violations</li>"
        lufs_ok = aud.get("lufs") is not None and abs(aud["lufs"] - config.voice.loudness_lufs) <= 1.0
        if aud:
            lufs, tp, sil = aud.get("lufs"), aud.get("true_peak"), aud.get("longest_silence", 0.0)
            audio_html = " ".join([
                _flag(lufs_ok, f"{lufs} LUFS (target {config.voice.loudness_lufs:g})"),
                _flag(tp is not None and tp < -1.0, f"true peak {tp} dBTP"),
                _flag(sil < 1.0, f"longest silence {sil:.2f}s"),
                _flag(not aud.get("clipping"), "clipping" if aud.get("clipping") else "no clipping"),
            ])  # fmt: skip
        else:
            audio_html = "<i>ffmpeg not available</i>"
        cap_band, main_band = BANDS.get(config.video.template, BANDS["kinetic"])
        safe_ok = cap_band[1] <= config.video.height - SAFE_BOTTOM and main_band[0] >= SAFE_TOP
        video_html = (
            f"{_flag(not r.problems, f'{r.duration_s:.2f}s, {r.width}x{r.height}, {r.fps:g} fps, {r.video_codec}/{r.audio_codec}, {r.size_mb} MB')} "
            f"{_flag(safe_ok, f'captions y {cap_band[0]}-{cap_band[1]}, subject y {main_band[0]}-{main_band[1]}: clear of top {SAFE_TOP}px / bottom {SAFE_BOTTOM}px')} "
            + "".join(f"<div class='bad'>{html.escape(p)}</div>" for p in r.problems)
        )
        find_html = "".join(f"<li>{html.escape(f)}</li>" for f in findings[:12]) or "<li class='ok'>no layout errors or warnings from hyperframes check</li>"
        look_html = ""
        th = scripts.themes.get(r.short_id)
        if sc.metaphor or th:
            sw = "".join(f'<span class="sw" title="{k} {v}" style="background:{v}"></span>' for k, v in (th.palette.model_dump().items() if th else []) if v)
            look_html = (
                "<h3>Look</h3><p>"
                + (f"<b>Metaphor:</b> {html.escape(sc.metaphor.name)} <span class='muted'>({html.escape(sc.metaphor.mapping)})</span><br>" if sc.metaphor else "")
                + (f"<b>Theme:</b> {html.escape(th.name)} ({html.escape(scripts.theme_source.get(r.short_id, ''))}) &middot; {html.escape(', '.join(th.mood))} &middot; "
                   f"{th.texture.kind} &middot; {th.motif} &middot; {th.photo_treatment} &middot; {th.typography.display} / {th.typography.body} / "
                   f"{th.typography.label} &middot; transitions {', '.join(th.transitions)}<br>{sw}" if th else "")
                + (f"<br><span class='muted'>Scenes: {' &rarr; '.join(s.template for s in sc.scenes)}</span>" if sc.scenes else "")
                + "</p>"
            )  # fmt: skip
        player = f'<video controls preload="metadata" src="{r.mp4}"></video>'
        if before:
            player = (f'<div class="ba"><figure><figcaption>before</figcaption><video controls preload="metadata" src="{before}"></video></figure>'
                      f'<figure><figcaption>now</figcaption><video controls preload="metadata" src="{r.mp4}"></video></figure></div>')  # fmt: skip
        cards.append(f"""
<section class="card" id="{r.short_id}">
  <div class="media">{player}<img class="sheet" alt="contact sheet" src="{_img_data(run_dir / r.contact_sheet)}"></div>
  <div class="body">
    <h2><span class="sid">{r.short_id}</span> {html.escape(sc.title)}</h2>
    <p class="caption">{html.escape(sc.caption)} <span class="tags">{html.escape(' '.join(sc.hashtags))}</span></p>
    <h3>Source moment</h3>
    <p><a href="{youtube_at(sel.source.url, m.start)}" target="_blank">{fmt_ts(m.start)}-{fmt_ts(m.end)} on YouTube</a>
       &middot; angle <b>{html.escape(sh.angle)}</b> &middot; hook {m.hook_potential}/10 &middot; emotion {m.emotional_intensity}/10
       &middot; {"standalone" if m.standalone else "needs context"}</p>
    <blockquote>"{html.escape(m.quote_verbatim)}"</blockquote>
    <p class="muted"><b>Claim:</b> {html.escape(m.claim)}<br><b>Why picked:</b> {html.escape(sh.reason)}</p>
    {look_html}
    <h3>Script</h3>
    <p class="stats">{wc} words &middot; {wpm:.0f} words/min &middot; longest sentence {lint.longest_sentence} words &middot;
       {_flag(orig <= config.script.max_overlap, f'originality: {orig:.0%} of 5-word runs also in the transcript')}</p>
    <div class="script">{script_html}</div>
    <ul class="checks">{violations}</ul>
    <h3>Audio</h3><p>{audio_html}</p>
    <h3>Video</h3><p>{video_html}</p>
    <ul class="checks">{find_html}</ul>
    <h3>Your verdict</h3>
    <div class="rating" data-sid="{r.short_id}">{''.join(f'<label><input type="radio" name="rate-{r.short_id}" value="{n}"{" checked" if fb.get("rating") == n else ""}>{n}</label>' for n in range(1, 6))}</div>
    <textarea data-sid="{r.short_id}" placeholder="my notes">{html.escape(fb.get("notes", ""))}</textarea>
  </div>
</section>""")

    cfg_yaml = yaml.safe_dump(config.model_dump(mode="json"), sort_keys=False)
    page = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Review: {html.escape(sel.source.title[:80])}</title>
<style>
:root {{ --bg:#f6f5f2; --card:#fff; --ink:#1b1b1f; --muted:#666; --line:#e3e1dc; --ok:#1d7a46; --bad:#b3261e; --warn:#9a6700; --accent:#3b5bff; }}
@media (prefers-color-scheme: dark) {{ :root {{ --bg:#121214; --card:#1c1c20; --ink:#ececf0; --muted:#a0a0a8; --line:#2c2c33; --ok:#5fd18f; --bad:#ff8a80; --warn:#f2c14e; --accent:#8aa0ff; }} }}
* {{ box-sizing:border-box; }}
body {{ margin:0; background:var(--bg); color:var(--ink); font:15px/1.5 system-ui, -apple-system, "Segoe UI", sans-serif; }}
header, main {{ max-width:1180px; margin:0 auto; padding:24px 16px; }}
h1 {{ font-size:22px; margin:0 0 4px; }} h2 {{ font-size:19px; margin:0 0 6px; }} h3 {{ font-size:13px; text-transform:uppercase; letter-spacing:.06em; color:var(--muted); margin:18px 0 6px; }}
a {{ color:var(--accent); }} .muted, .caption {{ color:var(--muted); }} .tags {{ color:var(--accent); }}
table {{ border-collapse:collapse; width:100%; font-size:13px; }} td, th {{ border-bottom:1px solid var(--line); padding:4px 8px; text-align:left; }}
details pre {{ font-size:12px; overflow:auto; background:var(--card); padding:12px; border:1px solid var(--line); border-radius:8px; }}
.card {{ display:grid; grid-template-columns:minmax(260px,340px) 1fr; gap:24px; background:var(--card); border:1px solid var(--line); border-radius:14px; padding:20px; margin:20px 0; }}
@media (max-width:760px) {{ .card {{ grid-template-columns:1fr; }} }}
video {{ width:100%; border-radius:10px; background:#000; aspect-ratio:9/16; }}
.ba {{ display:grid; grid-template-columns:1fr 1fr; gap:8px; }} .ba figure {{ margin:0; }} figcaption {{ font-size:12px; color:var(--muted); }}
.sheet {{ width:100%; margin-top:10px; border-radius:8px; }}
.sid {{ font-family:ui-monospace, monospace; font-size:14px; color:var(--muted); margin-right:6px; }}
blockquote {{ margin:6px 0; padding:6px 12px; border-left:3px solid var(--accent); font-style:italic; }}
.script p {{ margin:4px 0; }} .script b {{ display:inline-block; min-width:62px; color:var(--muted); font-weight:600; font-size:12px; }}
.sw {{ display:inline-block; width:22px; height:22px; border-radius:50%; margin:6px 4px 0 0; border:1px solid var(--line); }}
.flag {{ display:inline-block; padding:1px 8px; border-radius:999px; font-size:12.5px; margin:2px 4px 2px 0; border:1px solid currentColor; }}
.ok {{ color:var(--ok); }} .bad {{ color:var(--bad); }} .warn {{ color:var(--warn); }}
.checks {{ margin:4px 0; padding-left:18px; font-size:13px; }}
.rating label {{ margin-right:12px; }} textarea {{ width:100%; min-height:70px; margin-top:8px; background:var(--bg); color:var(--ink); border:1px solid var(--line); border-radius:8px; padding:8px; font:inherit; }}
.bar {{ position:sticky; top:0; background:var(--bg); border-bottom:1px solid var(--line); padding:10px 16px; display:flex; gap:12px; align-items:center; justify-content:space-between; z-index:2; }}
button {{ font:inherit; padding:6px 14px; border-radius:8px; border:1px solid var(--accent); background:var(--accent); color:#fff; cursor:pointer; }}
</style></head><body>
<div class="bar"><span>{len(cards)} shorts &middot; rate each one, then save</span><button id="save">Download feedback.json</button></div>
<header>
  <h1>{html.escape(sel.source.title)}</h1>
  <p class="muted">{html.escape(sel.source.channel)} &middot; <a href="{sel.source.url}" target="_blank">{sel.source.url}</a> &middot; mode {config.mode}
     &middot; LLM spend this run (reported by Claude): ${total_llm:.2f}</p>
  <table><tr><th>stage</th><th>status</th><th>time (last run)</th><th>LLM backend</th><th>LLM cost</th><th>finished (UTC)</th></tr>{stage_rows}</table>
  <details><summary>Run config</summary><pre>{html.escape(cfg_yaml)}</pre></details>
  {"<p class='warn'>Dropped moments: " + html.escape("; ".join(f"{d.moment.id} ({d.reason})" for d in analysis.dropped)) + "</p>" if analysis and analysis.dropped else ""}
</header>
<main>{"".join(cards)}</main>
<script>
document.getElementById("save").addEventListener("click", function () {{
  const shorts = {{}};
  document.querySelectorAll(".rating").forEach(function (r) {{
    const sid = r.dataset.sid;
    const checked = r.querySelector("input:checked");
    shorts[sid] = {{ rating: checked ? Number(checked.value) : null, notes: document.querySelector('textarea[data-sid="' + sid + '"]').value }};
  }});
  const blob = new Blob([JSON.stringify({{ video_id: {json.dumps(sel.source.video_id)}, shorts: shorts }}, null, 2)], {{ type: "application/json" }});
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = "feedback.json";
  a.click();
}});
</script>
</body></html>"""
    out = run_dir / "review.html"
    out.write_text(page, encoding="utf-8")
    return out
