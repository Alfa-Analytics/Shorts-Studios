"""Stage 07 compose: assets.json (+ scripts.json, audio/*.words.json) -> compose.json.

Builds one HyperFrames project per short in runs/<id>/compose/<short_id>/ from the templates in
compositions/templates/<video.template>/. Everything timed is written into the HTML (caption groups,
keyword pops) so the project stays editable in the HyperFrames app; the templates' scripts only animate.

Timeline: driven by the voiceover's word timings. Each visual beat (scripts.json) starts at the word
where its `starts_at` text is spoken: the ground colour floods and its keyword (or stat number) pops.
Captions: 2-4 word groups, the spoken word highlighted. 1080x1920 @ video.fps.
Safe areas: nothing readable above y=250 or below y=1520 (pops 300-1000, captions 1090-~1300).

Only the kinetic template exists so far; stat/quote/broll beats are drawn with kinetic pops
(a stat beat pops its number) and compose.json records that.
"""

from __future__ import annotations

import hashlib
import html
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

from pipeline import ROOT
from pipeline.doctor import hyperframes_bin
from pipeline.errors import ErrorCode, PipelineError
from pipeline.runner import StageContext, read_model
from pipeline.schemas import Assets, Compose, Composition, Script, Scripts, ShortAssets, TimedWord, WordTimings

TEMPLATES = ROOT / "compositions" / "templates"
GSAP = ROOT / "node_modules" / "hyperframes" / "dist" / "vendor" / "npm" / "gsap@3.15.0" / "dist" / "gsap.min.js"
BUILT = {"kinetic"}  # base templates; quote/ and stat/ are card scenes mounted on top of one

# (grounds per beat, accent, key colour in captions, text on the accent pill, pool colours)
PALETTES = [
    (["#0b1026", "#1a0f2e", "#08202a"], "#ffd23f", "#ffd23f", "#111111", ("#3b5bff", "#ff3d7f")),
    (["#16090b", "#22100a", "#0f0f1d"], "#ff5a36", "#ffb199", "#ffffff", ("#ff3d3d", "#ffb13d")),
    (["#061a17", "#0b1424", "#14102a"], "#3dffb5", "#3dffb5", "#06231b", ("#13c79a", "#4b6bff")),
    (["#0f0f12", "#1c1022", "#0a1a24"], "#ff3d7f", "#ff9ec0", "#ffffff", ("#7a3dff", "#ff3d7f")),
    (["#0a1424", "#101d33", "#1d1426"], "#5ac8ff", "#5ac8ff", "#06121f", ("#2a6bff", "#00d1ff")),
]

GROUP_MAX_WORDS = 4
GROUP_MAX_CHARS = 22
GROUP_PAUSE_S = 0.15
CAPTION_WIDTH = 900  # px available for a caption line
POP_WIDTH = 900
TITLE_MIN_S = 1.6
TITLE_MAX_S = 3.0
MERGE_MAX_WORDS = 5
MERGE_MAX_CHARS = 32


def title_hold(title: str) -> float:
    """A line the viewer must read holds ~0.5 s + 0.3 s a word (HyperFrames motion guide)."""
    return min(TITLE_MAX_S, max(TITLE_MIN_S, 0.5 + 0.3 * len(title.split())))


def run(ctx: StageContext) -> Compose:
    assets = ctx.read_input(Assets)
    scripts = read_model(ctx.run_dir / "scripts.json", Scripts, stage=ctx.stage.label)
    by_id = {s.short_id: s for s in scripts.scripts}
    vc = ctx.config.video
    if vc.template not in BUILT | {"collage", "studio", "house"}:
        raise PipelineError(ErrorCode.CONFIG_ERROR, f"video.template {vc.template!r} is not built yet", stage=ctx.stage.label)
    if not GSAP.exists():
        raise PipelineError(ErrorCode.CONFIG_ERROR, f"{GSAP} missing: run npm install", stage=ctx.stage.label)
    targets = [a for a in assets.shorts if ctx.wants(a.short_id)]
    if not targets:
        raise PipelineError(ErrorCode.INVALID_RECORD, f"--only {ctx.only}: no such short in assets.json", stage=ctx.stage.label)

    results: dict[str, Composition] = {}
    if vc.template == "house" and len(targets) > 1:
        # several shorts at once: Claude designs and draws short 2 while short 1's pictures are on the GPU (house.GPU_LOCK
        # keeps the GPU to one short at a time; llm.CLAUDE_SLOTS caps the claude processes)
        import contextvars
        from concurrent.futures import ThreadPoolExecutor

        for a in targets:
            if a.short_id not in by_id:
                raise PipelineError(ErrorCode.INVALID_RECORD, "short is in assets.json but not in scripts.json", stage=ctx.stage.label, record=a.short_id)
        ctx.log.info("making %d shorts side by side (one at a time on the GPU)", len(targets))
        with ThreadPoolExecutor(max_workers=len(targets)) as ex:
            futs = {a.short_id: ex.submit(contextvars.copy_context().run, build_house, ctx, a) for a in targets}
            for sid, f in futs.items():
                results[sid] = f.result()
        targets = []
    for i, a in enumerate(targets):
        if a.short_id not in by_id:
            raise PipelineError(ErrorCode.INVALID_RECORD, "short is in assets.json but not in scripts.json", stage=ctx.stage.label, record=a.short_id)
        idx = [s.short_id for s in scripts.scripts].index(a.short_id)
        if vc.template == "studio":
            results[a.short_id] = build_studio(ctx, by_id[a.short_id], a)
        elif vc.template == "house":
            results[a.short_id] = build_house(ctx, a)
        elif vc.template == "collage":
            results[a.short_id] = build_collage(ctx, by_id[a.short_id], a, scripts)
        else:
            results[a.short_id] = build_project(ctx, by_id[a.short_id], a, PALETTES[idx % len(PALETTES)])

    previous = {}
    if ctx.only and ctx.output_path.exists():
        previous = {c.short_id: c for c in read_model(ctx.output_path, Compose, stage=ctx.stage.label).compositions}
    merged = {**previous, **results}
    return Compose(compositions=[merged[a.short_id] for a in assets.shorts if a.short_id in merged])


# ---------------------------------------------------------------- house


def build_house(ctx: StageContext, a: ShortAssets) -> Composition:
    """The motion explainer (pipeline/house.py, OWNER 2026-11-20 for the app): Claude designs the short's own look and
    timed scenes on a plain ground; Claude draws icons/maps, Qwen paints the scene and object pictures in that look
    (house.pictures). Builds house/<sid>/project; stage 08 renders it."""
    from pipeline import house

    try:
        from pipeline import project

        pictures = ctx.config.house.pictures
        if project.is_project_dir(ctx.run_dir) and project.load_info(ctx.run_dir).pictures:  # one project's own choice (e.g. Claude only)
            pictures = project.load_info(ctx.run_dir).pictures
        info = house.make(ctx.config, ctx.run_dir, a.short_id, ctx.log, render=False, pictures=pictures, check=False)
    except RuntimeError as e:
        raise PipelineError(ErrorCode.STAGE_FAILED, str(e), stage=ctx.stage.label, record=a.short_id) from e
    proj = Path(info["project"])
    ok, errors, warnings = check_project(proj, ctx)
    ctx.log.log(30 if errors else 20, "%s: motion explainer %s; %s; %s; check %s%s", a.short_id, info["look"], info["pictures"], info["timing"],
                "OK" if ok else "FAILED", (": " + "; ".join(errors[:5])) if errors else "")  # fmt: skip
    plan = json.loads((house.house_dir(ctx.run_dir, a.short_id) / "plan.json").read_text(encoding="utf-8"))
    p45 = Path(info["project_4x5"]) if info.get("project_4x5") else None
    return Composition(
        short_id=a.short_id, path=proj.relative_to(ctx.run_dir).as_posix(), duration_s=info["duration"], fps=house.FPS,
        path_4x5=p45.relative_to(ctx.run_dir).as_posix() if p45 else None,
        templates=["house"] + sorted({s["device"] for s in plan["scenes"]}), beats=len(plan["scenes"]), theme=plan["look"]["name"],
        scenes=[{"scene": s["scene"], "template": s["device"], "transition": plan["look"]["transition"], "start": s["start"],
                 "duration": round(s["end"] - s["start"], 3)} for s in plan["scenes"]],
        lint_ok=ok and not errors, lint_errors=errors, lint_warnings=warnings,
    )  # fmt: skip


# ---------------------------------------------------------------- studio


def build_studio(ctx: StageContext, script: Script, a: ShortAssets) -> Composition:
    """S1 art direction + S2 storyboard (cached) + S3 assets + S4 compositor -> compose/<sid>/ (pipeline/studio_run.py)."""
    from pipeline import studio_run
    from pipeline.schemas import Selection

    sel = read_model(ctx.run_dir / "selection.json", Selection, stage=ctx.stage.label)
    sh = next((s for s in sel.shorts if s.short_id == a.short_id), None)
    if sh is None:
        raise PipelineError(ErrorCode.INVALID_RECORD, "short is not in selection.json", stage=ctx.stage.label, record=a.short_id)
    wt = read_model(ctx.run_dir / a.words, WordTimings, stage=ctx.stage.label)
    proj = ctx.run_dir / "compose" / a.short_id
    if ctx.config.studio.motion == "stage3d":
        return build_stage3d(ctx, script, a, wt, proj)
    try:
        p = studio_run.plan(ctx.config, ctx.run_dir, script, sh, sel.source.title, wt, ctx.log)
        quote = script.verbatim_quote.text if script.verbatim_quote else None
        info = studio_run.build(ctx.config, ctx.run_dir, a.short_id, p["art"], p["graph"], wt, ctx.run_dir / a.audio, quote, proj, ctx.log)
    except RuntimeError as e:  # e.g. not enough free VRAM for image generation
        raise PipelineError(ErrorCode.STAGE_FAILED, str(e), stage=ctx.stage.label, record=a.short_id) from e
    ok, errors, warnings = check_project(proj, ctx)
    sync = info.get("caption_sync") or {}
    if sync.get("ok") is not None:  # captions follow the voice (measured against the audio itself, see captionsync.py)
        ctx.log.info("%s: captions vs voice: %d word start(s) snapped to the sound; mean %.3fs, worst %.3fs off; %s", a.short_id,
                     sync.get("snapped_words", 0), sync["mean_abs_error_s"], sync["max_abs_error_s"], "IN SYNC" if sync["ok"] else "CHECK")  # fmt: skip
        if not sync["ok"]:
            warnings = [*warnings, f"captions out of sync with the voice: worst {sync['max_abs_error_s']}s, "
                        f"{len(sync['captions_over_silence'])} caption(s) held over a pause, words in silence {sync['words_in_silence'][:5]}"]  # fmt: skip
    g, ad = p["graph"], p["art"]
    ctx.log.log(
        30 if errors else 20,
        "%s: studio %.2fs, metaphor %r, theme %s, %d scenes (%s), %d assets (%d placeholders), S1+S2 %s %.0fs $%.2f, assets %.0fs; check %s%s",
        a.short_id, info["duration"], g.metaphor, ad.theme.name, len(g.scenes), " ".join(s.template for s in g.scenes), info["assets"],
        len(info["placeholders"]), "cached" if len(p["reused"]) == 2 else "ran", p["seconds"], p["cost"], info["assets_s"],
        "OK" if ok else "FAILED", (": " + "; ".join(errors[:5])) if errors else "",
    )  # fmt: skip
    return Composition(
        short_id=a.short_id, path=str(proj.relative_to(ctx.run_dir).as_posix()), duration_s=info["duration"], fps=ctx.config.video.fps,
        templates=["studio"] + sorted({s.template for s in g.scenes}), templates_requested=sorted({s.template for s in g.scenes}),
        beats=len(g.scenes), theme=ad.theme.name,
        scenes=[{"scene": s.scene, "template": s.template, "transition": s.transition_in, "start": s.start, "duration": round(s.end - s.start, 3)}
                for s in g.scenes],
        lint_ok=ok, lint_errors=errors, lint_warnings=warnings,
    )  # fmt: skip


# ---------------------------------------------------------------- collage


def build_collage(ctx: StageContext, script: Script, a: ShortAssets, scripts: Scripts) -> Composition:
    from pipeline import collage
    from pipeline.theme import preset_themes

    if not script.scenes:
        raise PipelineError(ErrorCode.INVALID_RECORD, "script has no scenes (written for the kinetic template): re-run stage 05",
                            stage=ctx.stage.label, record=a.short_id)  # fmt: skip
    theme = scripts.themes.get(a.short_id)
    if theme is None:
        mode = ctx.config.theme.mode if ctx.config.theme.mode != "auto" else "random-preset"
        theme = preset_themes(mode, [s.short_id for s in scripts.scripts], seed=scripts.source.video_id)[a.short_id]
        ctx.log.warning("%s: no theme in scripts.json; using preset %s", a.short_id, theme.name)
    vc = ctx.config.video
    wt = read_model(ctx.run_dir / a.words, WordTimings, stage=ctx.stage.label)
    proj = ctx.run_dir / "compose" / a.short_id
    clear_dir(proj)
    duration = frame_ceil(a.duration_s, vc.fps)
    info = collage.build(proj, script, theme, wt, ctx.run_dir / a.audio, duration, vc.fps)
    templates = sorted({s["template"] for s in info["scenes"]})
    ok, errors, warnings = check_project(proj, ctx)
    ctx.log.log(30 if errors else 20, "%s: %.2fs, theme %s, %d scenes (%s), %d caption groups; check %s%s", a.short_id, duration, theme.name,
                len(info["scenes"]), " ".join(s["template"] for s in info["scenes"]), info["caption_groups"], "OK" if ok else "FAILED",
                (": " + "; ".join(errors[:5])) if errors else "")  # fmt: skip
    for w in warnings[:12]:
        ctx.log.info("%s: check warning: %s", a.short_id, w)
    return Composition(
        short_id=a.short_id, path=str(proj.relative_to(ctx.run_dir).as_posix()), duration_s=duration, fps=vc.fps,
        templates=["collage"] + templates, templates_requested=templates, beats=len(info["scenes"]), caption_groups=info["caption_groups"],
        theme=theme.name, scenes=info["scenes"], lint_ok=ok, lint_errors=errors, lint_warnings=warnings,
    )  # fmt: skip


# ---------------------------------------------------------------- project


def build_project(ctx: StageContext, script: Script, a: ShortAssets, palette) -> Composition:
    vc = ctx.config.video
    wt = read_model(ctx.run_dir / a.words, WordTimings, stage=ctx.stage.label)
    proj = ctx.run_dir / "compose" / a.short_id
    clear_dir(proj)  # empty it but keep the folder: a preview/check process may have it as its working dir
    (proj / "compositions").mkdir(parents=True, exist_ok=True)
    (proj / "assets" / "vendor").mkdir(parents=True, exist_ok=True)
    shutil.copy2(ctx.run_dir / a.audio, proj / "assets" / "voice.wav")
    shutil.copy2(GSAP, proj / "assets" / "vendor" / "gsap.min.js")
    (proj / "hyperframes.json").write_text(json.dumps({"paths": {"blocks": "compositions", "assets": "assets"}}, indent=2), encoding="utf-8")

    fps = vc.fps
    duration = frame_ceil(a.duration_s, fps)
    grounds, accent, key_color, active_text, pools = palette
    beat_idx = beat_word_indices(script, wt.words)
    for b, wi in zip(script.visual_beats, beat_idx):
        if wi is None:
            ctx.log.warning("%s: beat %r: could not find its words in the voiceover; placed by estimate", a.short_id, b.starts_at)
    beat_times = resolve_beat_times(beat_idx, wt, duration)
    cards = plan_cards(script, wt.words, beat_idx, beat_times, duration)
    pops = fit_pops_around(plan_pops(script, wt.words, beat_idx, beat_times, duration, skip_beats={c["beat"] for c in cards}), cards)
    keywords = keyword_word_indices(script, wt.words)
    quoted = {i for c in cards if c["kind"] == "quote" for i in c["word_idx"]}
    groups = [g for g in caption_groups(wt.words, quoted) if not set(g["words"]) <= quoted]  # the quote card is the caption there

    beats_js = [
        {"t": round(t, 3), "ground": grounds[i % len(grounds)], **_pool_positions(a.short_id, i)}
        for i, t in enumerate(beat_times)
    ]
    common = {"W": str(vc.width), "H": str(vc.height), "DURATION": f"{duration:.3f}", "FPS": str(fps), "GROUND": grounds[0],
              "ACCENT": accent, "KEY_COLOR": key_color, "ACTIVE_TEXT": active_text, "POOL_A": pools[0], "POOL_B": pools[1],
              "TITLE": html.escape(script.title)}  # fmt: skip
    tdir = TEMPLATES / vc.template
    hosts = []
    for c in cards:
        cid = c["id"]
        _fill(TEMPLATES / c["kind"] / "card.html", proj / "compositions" / f"{cid}.html", common | card_values(c, wt.words, script))
        hosts.append(
            f'      <div id="{cid}" data-composition-id="{cid}" data-composition-src="compositions/{cid}.html" data-start="{c["start"]}" '
            f'data-duration="{c["duration"]}" data-track-index="4" data-track-kind="graphics" data-width="{vc.width}" data-height="{vc.height}" '
            f'style="z-index: 2"></div>'
        )
    _fill(tdir / "index.html", proj / "index.html", common | {"CARD_HOSTS": "\n".join(hosts)})
    _fill(tdir / "bg.html", proj / "compositions" / "bg.html", common | {"BEATS_JSON": json.dumps(beats_js)})
    _fill(tdir / "pops.html", proj / "compositions" / "pops.html", common | {"POPS_HTML": pops_html(pops)})
    _fill(tdir / "captions.html", proj / "compositions" / "captions.html", common | {"GROUPS_HTML": groups_html(groups, wt.words, keywords)})

    requested = sorted({b.template for b in script.visual_beats})
    used = sorted({vc.template} | {c["kind"] for c in cards})
    stand_in = [t for t in requested if t not in used]
    if stand_in:
        ctx.log.info("%s: %s beats drawn as kinetic pops (template not built, or nothing to show)", a.short_id, stand_in)
    ok, errors, warnings = check_project(proj, ctx)
    ctx.log.log(30 if errors else 20, "%s: %.2fs, %d beats, %d cards (%s), %d pops, %d caption groups; check %s%s", a.short_id, duration,
                len(beat_times), len(cards), ", ".join(c["kind"] for c in cards) or "-", len(pops), len(groups), "OK" if ok else "FAILED",
                (": " + "; ".join(errors[:5])) if errors else "")  # fmt: skip
    for w in warnings[:10]:
        ctx.log.info("%s: check warning: %s", a.short_id, w)
    return Composition(
        short_id=a.short_id,
        path=str(proj.relative_to(ctx.run_dir).as_posix()),
        duration_s=duration,
        fps=fps,
        templates=used,
        templates_requested=requested,
        beats=len(beat_times),
        cards=len(cards),
        pops=len(pops),
        caption_groups=len(groups),
        lint_ok=ok,
        lint_errors=errors,
        lint_warnings=warnings,
    )


def clear_dir(d: Path) -> None:
    d.mkdir(parents=True, exist_ok=True)
    for child in d.iterdir():
        if child.is_dir():
            shutil.rmtree(child)
        else:
            child.unlink()


def frame_ceil(seconds: float, fps: int) -> float:
    return round(-(-round(seconds * fps, 6) // 1) / fps, 3)


def _fill(src: Path, dst: Path, values: dict[str, str]) -> None:
    text = src.read_text(encoding="utf-8")
    for k, v in values.items():
        text = text.replace("{{" + k + "}}", v)
    left = re.findall(r"\{\{([A-Z_]+)\}\}", text)
    if left:
        raise PipelineError(ErrorCode.CONFIG_ERROR, f"{src}: unfilled placeholders {left}")
    dst.write_text(text, encoding="utf-8")


def _pool_positions(sid: str, i: int) -> dict:
    h = hashlib.sha256(f"{sid}:{i}".encode()).digest()
    r = lambda k, lo, hi: round(lo + (hi - lo) * h[k] / 255, 1)  # noqa: E731 - deterministic "random"
    return {"ax": r(0, -380, 120), "ay": r(1, -520, 80), "as": r(2, 0.85, 1.25), "bx": r(3, 0, 420), "by": r(4, 120, 760), "bs": r(5, 0.8, 1.2)}


# ---------------------------------------------------------------- timing


def _tok(text: str) -> list[str]:
    t = text.lower().replace("’", "'").replace(",", "")
    t = re.sub(r"[-–—/]", " ", t)
    return [x.strip("'") for x in re.sub(r"[^a-z0-9%' ]+", " ", t).split() if x.strip("'")]


def _find(words: list[TimedWord], phrase: str, lo: int, hi: int | None = None) -> int | None:
    """Index of the word where `phrase` starts, searching words[lo:hi]."""
    target = _tok(phrase)
    if not target:
        return None
    flat: list[tuple[str, int]] = [(t, i) for i, w in enumerate(words) for t in _tok(w.word)]
    hi = len(words) if hi is None else hi
    n = len(target)
    for k in range(len(flat) - n + 1):
        wi = flat[k][1]
        if wi < lo or wi >= hi:
            continue
        if [t for t, _ in flat[k : k + n]] == target:
            return wi
    return None


def beat_word_indices(script: Script, words: list[TimedWord]) -> list[int | None]:
    out: list[int | None] = []
    lo = 0
    for b in script.visual_beats:
        wi = _find(words, b.starts_at, lo)
        if wi is None:  # LLM paraphrased a little: try its first 3 words
            wi = _find(words, " ".join(b.starts_at.split()[:3]), lo)
        out.append(wi)
        if wi is not None:
            lo = wi + 1
    if out and out[0] is None:
        out[0] = 0
    return out


def resolve_beat_times(idx: list[int | None], wt: WordTimings, duration: float) -> list[float]:
    times: list[float | None] = [wt.words[i].start if i is not None else None for i in idx]
    times[0] = 0.0  # the first beat owns frame 0
    # fill unknown beats evenly between known neighbours
    for i, t in enumerate(times):
        if t is None:
            prev = next(times[j] for j in range(i - 1, -1, -1) if times[j] is not None)
            nxt_j = next((j for j in range(i + 1, len(times)) if times[j] is not None), None)
            nxt = times[nxt_j] if nxt_j is not None else duration
            span = (nxt_j if nxt_j is not None else len(times)) - (i - 1)
            times[i] = prev + (nxt - prev) / span
    out = []
    for t in times:
        out.append(max(t, out[-1] + 0.5) if out else t)
    return [min(t, duration - 0.5) for t in out]


def keyword_word_indices(script: Script, words: list[TimedWord]) -> set[int]:
    keys: set[int] = set()
    for b in script.visual_beats:
        for k in b.keywords:
            wi = _find(words, k, 0)
            if wi is not None:
                keys.update(range(wi, wi + max(1, len(k.split()))))
    return keys


def plan_pops(
    script: Script, words: list[TimedWord], idx: list[int | None], times: list[float], duration: float, skip_beats: set[int] = frozenset()
) -> list[dict]:
    """Title at frame 0, then per beat: its stat number, else its first keyword, when it is spoken.
    Beats in `skip_beats` have a card (quote/stat) instead."""
    pops = [{"kind": "title", "text": script.title, "start": 0.0}]
    for i, b in enumerate(script.visual_beats):
        if i in skip_beats:
            continue
        lo = idx[i] if idx[i] is not None else 0
        hi = next((x for x in idx[i + 1 :] if x is not None), None)
        if b.template == "stat" and b.stat_value:
            # pop the number when it is spoken ("43 days" -> the word "43"), else at the beat start
            first = next((t for t in _tok(b.stat_value) if any(c.isdigit() for c in t)), None)
            wi = (_find(words, first, lo, hi) or _find(words, first, lo)) if first else None
            pops.append({"kind": "stat", "text": b.stat_value, "start": words[wi].start if wi is not None else times[i] + 0.05})
            continue
        for k in b.keywords[:1]:
            wi = _find(words, k, lo, hi) or _find(words, k, lo)
            t = words[wi].start if wi is not None else times[i] + 0.3
            pops.append({"kind": "keyword", "text": k, "start": t})
    for p in pops[1:]:
        p["start"] = max(p["start"], title_hold(script.title))  # the title (thumbnail) must be readable first
    pops.sort(key=lambda p: p["start"])
    kept: list[dict] = []
    for p in pops:
        if kept and p["start"] - kept[-1]["start"] < 0.8:
            continue  # too close to the previous pop to read
        kept.append(p)
    first_spoken = next((p["start"] for p in kept[1:]), duration)
    for i, p in enumerate(kept):
        nxt = kept[i + 1]["start"] if i + 1 < len(kept) else duration
        words_n = len(p["text"].split())
        hold = (max(2.2, first_spoken - 0.05) if p["kind"] == "title" else 0.5 + 0.3 * words_n + 1.6)
        end = min(nxt - 0.05, p["start"] + hold, duration - 0.05)
        p["start"] = max(0.0, p["start"] - 0.05) if p["kind"] != "title" else 0.0
        p["duration"] = round(max(0.4, end - p["start"]), 3)
        p["start"] = round(p["start"], 3)
    return kept


CARD_GAP_S = 0.05
QUOTE_HOLD_S = 1.0  # quote card stays this long after the last quoted word
STAT_COUNT_S = 0.9  # the number counts up for this long before it is spoken
STAT_HOLD_S = (1.4, 3.2)  # min / max time the number stays after it is spoken
_NUM = re.compile(r"^(?P<pre>[^\d]*?)(?P<num>\d[\d,]*(?:\.\d+)?)(?P<suf>.*)$")


def parse_stat(value: str) -> dict | None:
    m = _NUM.match(value.strip())
    if not m:
        return None
    num = m["num"]
    return {"prefix": m["pre"], "value": float(num.replace(",", "")), "decimals": len(num.split(".")[1]) if "." in num else 0,
            "grouping": "," in num, "suffix": m["suf"], "text": value.strip()}  # fmt: skip


def _span(words: list[TimedWord], start: int, phrase: str) -> list[int]:
    """Word indices covering `phrase` starting at word `start`."""
    need = len(_tok(phrase))
    out, got, i = [], 0, start
    while i < len(words) and got < need:
        got += len(_tok(words[i].word)) or 1
        out.append(i)
        i += 1
    return out


def plan_cards(script: Script, words: list[TimedWord], idx: list[int | None], times: list[float], duration: float) -> list[dict]:
    """Quote and stat beats become cards, timed to when the quote / number is actually spoken."""
    cards: list[dict] = []
    for i, b in enumerate(script.visual_beats):
        lo = idx[i] if idx[i] is not None else 0
        hi = next((x for x in idx[i + 1 :] if x is not None), None)
        nxt = times[i + 1] if i + 1 < len(times) else duration
        if b.template == "quote" and script.verbatim_quote:
            q = script.verbatim_quote.text
            head = " ".join(_tok(q)[:4])
            qi = _find(words, head, lo, hi) if head else None
            if qi is None and head:
                qi = _find(words, head, 0)
            if qi is None:
                continue
            span = _span(words, qi, q)
            start = max(times[i], words[qi].start - 2.5)
            end = min(max(words[span[-1]].end + QUOTE_HOLD_S, nxt), words[span[-1]].end + 2.5, duration - 0.05)
            cards.append({"kind": "quote", "beat": i, "start": start, "end": end, "word_idx": span, "text": q,
                          "attribution": script.verbatim_quote.attribution})  # fmt: skip
        elif b.template == "stat" and b.stat_value and parse_stat(b.stat_value):
            st = parse_stat(b.stat_value)
            digits = next((t for t in _tok(b.stat_value) if any(c.isdigit() for c in t)), None)
            wi = None
            if digits:
                wi = _find(words, digits, lo, hi)
                if wi is None:
                    wi = _find(words, digits, 0)
            land = words[wi].start if wi is not None else times[i] + STAT_COUNT_S
            start = max(times[i], land - STAT_COUNT_S, 0.0)
            end = min(max(land + STAT_HOLD_S[0], nxt), land + STAT_HOLD_S[1], duration - 0.05)
            cards.append({"kind": "stat", "beat": i, "start": start, "end": end, "land": land, **st,
                          "label": stat_label(words, wi, st) if wi is not None else ""})  # fmt: skip
    cards.sort(key=lambda c: c["start"])
    kept: list[dict] = []
    for c in cards:
        if c["start"] < title_hold(script.title):  # the title owns the first moments (thumbnail)
            c["start"] = title_hold(script.title)
        if kept and c["start"] < kept[-1]["end"] + CARD_GAP_S:
            kept[-1]["end"] = c["start"] - CARD_GAP_S  # shorten the previous card
            if kept[-1]["end"] - kept[-1]["start"] < 0.8:
                kept.pop()
        if c["end"] - c["start"] >= 0.8 and (c["kind"] != "stat" or c["land"] >= c["start"]):
            kept.append(c)
    for n, c in enumerate(kept):
        c["id"] = f"card{n + 1}-{c['kind']}"
        c["start"], c["duration"] = round(c["start"], 3), round(c["end"] - c["start"], 3)
    return kept


def stat_label(words: list[TimedWord], wi: int, st: dict) -> str:
    """Up to 3 words spoken right after the number, if they aren't already part of the stat text."""
    out = []
    for w in words[wi + 1 : wi + 4]:
        if w.sentence != words[wi].sentence:
            break
        clean = re.sub(r"[^\w'%-]", "", w.word)
        if not clean:
            break
        if clean.lower() in st["text"].lower():
            if out:
                break
            continue
        out.append(clean)
        if re.search(r"[,.;:!?]$", w.word):
            break
    label = " ".join(out)
    return "" if label.lower() in {"and", "or", "but", "of", "to", "the", "up", "from"} else label


def fit_pops_around(pops: list[dict], cards: list[dict]) -> list[dict]:
    """Pops and cards share the upper band: a pop never shows while a card does."""
    out = []
    for p in pops:
        a, b = p["start"], p["start"] + p["duration"]
        for c in cards:
            ca, cb = c["start"], c["start"] + c["duration"]
            if a < cb and b > ca:  # overlap
                if a < ca:
                    b = ca - CARD_GAP_S
                else:
                    a = cb + CARD_GAP_S
        if b - a >= (0.4 if p["kind"] == "title" else 0.6):
            out.append({**p, "start": round(a, 3), "duration": round(b - a, 3)})
    return out


def card_values(c: dict, words: list[TimedWord], script: Script) -> dict[str, str]:
    base = {"CARD_ID": c["id"], "DURATION": f'{c["duration"]:.3f}'}
    if c["kind"] == "quote":
        spans = " ".join(
            f'<span class="{c["id"]}-w" data-t0="{max(0.0, words[i].start - c["start"]):.3f}">{html.escape(words[i].word.strip(QUOTE_CHARS))}</span>'
            for i in c["word_idx"]
        )
        n = len(c["text"])
        size = 84 if n <= 40 else 74 if n <= 70 else 64
        by_at = max(0.3, words[c["word_idx"][-1]].end - c["start"] + 0.1)
        return base | {"WORDS_HTML": spans, "FONT_SIZE": str(size), "ATTRIBUTION": html.escape(c["attribution"]), "BY_AT": f"{by_at:.3f}"}
    size = max(110, min(260, int(POP_WIDTH / (0.72 * max(len(c["text"]), 1)))))
    return base | {
        "FINAL_TEXT": html.escape(c["text"]), "FONT_SIZE": str(size), "LAND_AT": f'{max(0.3, c["land"] - c["start"]):.3f}',
        "VALUE": repr(c["value"]), "DECIMALS": str(c["decimals"]), "GROUPING": "true" if c["grouping"] else "false",
        "PREFIX_JSON": json.dumps(c["prefix"].upper()), "SUFFIX_JSON": json.dumps(c["suffix"].upper()), "LABEL": html.escape(c["label"]),
    }  # fmt: skip


QUOTE_CHARS = "\"“”'‘’"


def caption_groups(words: list[TimedWord], quoted: set[int] = frozenset()) -> list[dict]:
    """2-4 word caption groups. A group never straddles the edge of a quote (`quoted` word indices)."""
    groups: list[list[int]] = []
    cur: list[int] = []
    for i, w in enumerate(words):
        if cur:
            prev = words[cur[-1]]
            chars = sum(len(words[j].word) for j in cur) + len(w.word)
            if (
                len(cur) >= GROUP_MAX_WORDS
                or chars > GROUP_MAX_CHARS
                or w.sentence != prev.sentence
                or w.start - prev.end >= GROUP_PAUSE_S
                or prev.word.endswith((",", ";", ":", "?", "!", "."))
                or (i in quoted) != (cur[-1] in quoted)
            ):
                groups.append(cur)
                cur = []
        cur.append(i)
    if cur:
        groups.append(cur)
    # a lone word ("Aviv,") goes back to the group before it when they fit together
    merged: list[list[int]] = []
    for g in groups:
        if merged and len(g) == 1:
            prev = merged[-1]
            w, last = words[g[0]], words[prev[-1]]
            chars = sum(len(words[j].word) + 1 for j in prev) + len(w.word)
            same_side = (g[0] in quoted) == (prev[-1] in quoted)
            if (same_side and w.sentence == last.sentence and w.start - last.end < GROUP_PAUSE_S and len(prev) < MERGE_MAX_WORDS
                    and chars <= MERGE_MAX_CHARS):
                prev.append(g[0])
                continue
        merged.append(g)
    groups = merged
    out = []
    for gi, g in enumerate(groups):
        start = max(0.1, words[g[0]].start - 0.05)
        nxt = max(0.1, words[groups[gi + 1][0]].start - 0.05) if gi + 1 < len(groups) else None
        end = words[g[-1]].end + 0.35
        if nxt is not None:
            end = min(end, nxt)
        out.append({"words": g, "start": round(start, 3), "duration": round(max(0.2, end - start), 3)})
    return out


# ---------------------------------------------------------------- html


def _caption_font(text: str) -> int:
    size = 78
    while size > 50 and len(text) * size * 0.74 > CAPTION_WIDTH * 1.9:  # allow two lines
        size -= 2
    return size


def _pop_font(kind: str, text: str) -> int:
    if kind == "title":
        return 92 if len(text) <= 28 else 80 if len(text) <= 42 else 68
    base, ratio = (240, 0.72) if kind == "stat" else (170, 0.78)
    longest = max((len(x) for x in text.split()), default=1)
    whole = len(text)
    size = min(base, int(POP_WIDTH / (ratio * max(longest, 1))))
    if whole * size * ratio > POP_WIDTH * 2:  # more than two lines
        size = int(POP_WIDTH * 2 / (ratio * whole))
    return max(64, size)


def pops_html(pops: list[dict]) -> str:
    lines = []
    for i, p in enumerate(pops):
        size = _pop_font(p["kind"], p["text"])
        lines.append(
            f'    <div id="pop-{i}" class="clip pop pop-{p["kind"]}" data-start="{p["start"]}" data-duration="{p["duration"]}" '
            f'data-track-index="{i % 2}">\n'
            f'      <div class="pop-inner" style="font-size: {size}px">{html.escape(p["text"])}</div>\n'
            f"    </div>"
        )
    return "\n".join(lines)


def groups_html(groups: list[dict], words: list[TimedWord], keys: set[int]) -> str:
    out = []
    for gi, g in enumerate(groups):
        text = " ".join(words[i].word for i in g["words"])
        size = _caption_font(text)
        spans = []
        for i in g["words"]:
            w = words[i]
            cls = "cap-word cap-key" if i in keys else "cap-word"
            spans.append(
                f'<span id="cap-w{i}" class="{cls}" data-t0="{w.start:.3f}" data-t1="{w.end:.3f}" style="font-size: {size}px">'
                f'<span class="cap-bg"></span><span class="cap-text">{html.escape(w.word)}</span></span>'
            )
        out.append(
            f'    <div id="cap-g{gi}" class="clip cap-group" data-start="{g["start"]}" data-duration="{g["duration"]}" data-track-index="0">'
            f'<div class="cap-inner">{"".join(spans)}</div></div>'
        )
    return "\n".join(out)


# ---------------------------------------------------------------- check


def check_project(proj: Path, ctx: StageContext) -> tuple[bool, list[str], list[str]]:
    hf = hyperframes_bin()
    if not hf:
        raise PipelineError(ErrorCode.CONFIG_ERROR, "hyperframes CLI missing: npm install", stage=ctx.stage.label)
    # CI=1: no "warm check" daemon left running (it keeps the project dir locked for 5 minutes on Windows)
    env = {**os.environ, "CI": "1"}
    out = subprocess.run([hf, "check", str(proj), "--json"], cwd=str(ROOT), env=env, capture_output=True, text=True, encoding="utf-8",
                         errors="replace", timeout=600)  # fmt: skip
    (proj / "check.json").write_text(out.stdout or out.stderr, encoding="utf-8")
    try:
        data = json.loads(out.stdout[out.stdout.index("{") :])
    except (ValueError, json.JSONDecodeError):
        return out.returncode == 0, ([] if out.returncode == 0 else [(out.stderr or out.stdout).strip()[-500:]]), []
    errors, warnings = [], []
    for f in _findings(data):
        sev = str(f.get("severity", f.get("level", ""))).lower()
        msg = f"{f.get('rule') or f.get('code') or f.get('id') or '?'}: {f.get('message') or f.get('summary') or ''}".strip()
        (errors if sev == "error" else warnings).append(msg[:300])
    ok = bool(data.get("ok", not errors)) if isinstance(data, dict) else not errors
    return ok and not errors, errors, warnings


def _findings(data) -> list[dict]:
    found: list[dict] = []
    if isinstance(data, dict):
        for k, v in data.items():
            if isinstance(v, list) and v and all(isinstance(x, dict) for x in v) and any(("severity" in x or "level" in x) for x in v):
                found += v
            elif isinstance(v, (dict, list)):
                found += _findings(v)
    elif isinstance(data, list):
        for x in data:
            found += _findings(x)
    return found


def build_stage3d(ctx: StageContext, script: Script, a: ShortAssets, wt: WordTimings, proj) -> Composition:
    """studio.motion: stage3d: Claude designs this short's own world (set, hero, palette, light, camera, captions, sound),
    Qwen-Image paints its backdrops, Claude writes the per-word motion plan, and one three.js scene + sound mix is built."""
    from pipeline import stage3d

    info = stage3d.make_short(ctx.config, ctx.run_dir, script, wt, ctx.run_dir / a.audio, proj, ctx.log, do_render=False)
    ok, errors, warnings = check_project(proj, ctx)
    sync = info["caption_sync"] or {}
    if sync.get("ok") is False:
        warnings = [*warnings, f"captions out of sync with the voice: worst {sync.get('max_abs_error_s')}s"]
    w = info["world"]
    ctx.log.info("%s: 3d stage %.2fs, world %r (set %s, hero %s, camera %s), %d objects, %d beats, %d backdrops, %d plan problems, %.0fs",
                 a.short_id, info["duration"], w.name, w.set, w.hero, w.camera, len(info["plan"].objects), len(info["plan"].beats),
                 info["backdrops"], len(info["problems"]), info["seconds"])
    return Composition(
        short_id=a.short_id, path=str(proj.relative_to(ctx.run_dir).as_posix()), duration_s=info["duration"], fps=ctx.config.video.fps,
        templates=["studio", "stage3d"], beats=len(info["plan"].beats), theme=w.name,
        scenes=[{"scene": s.title, "template": "stage3d", "word": s.word} for s in info["plan"].sections],
        lint_ok=ok, lint_errors=errors, lint_warnings=warnings,
    )
