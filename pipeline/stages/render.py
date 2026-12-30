"""Stage 08 render: compose.json -> render.json (+ out/<short_id>.mp4, out/<short_id>.contact.jpg).

`hyperframes render` turns each project into an H.264/AAC MP4, then ffprobe verifies it:
duration matches the composition (+-0.2 s) and is <= select.max_seconds, resolution matches
video.width x video.height, and an audio stream is present. A 3-frame contact sheet (at 15%, 50%
and 85% of the short) is made with ffmpeg for quick review.
"""

from __future__ import annotations

import json
import subprocess
import time

from pipeline.doctor import hyperframes_bin
from pipeline.errors import ErrorCode, PipelineError
from pipeline.runner import StageContext, read_model
from pipeline.schemas import Compose, Composition, Render, RenderedShort
from pipeline.tools import find_exe


def run(ctx: StageContext) -> Render:
    comp = ctx.read_input(Compose)
    targets = [c for c in comp.compositions if ctx.wants(c.short_id)]
    if not targets:
        raise PipelineError(ErrorCode.INVALID_RECORD, f"--only {ctx.only}: no such short in compose.json", stage=ctx.stage.label)
    hf, ffmpeg, ffprobe = hyperframes_bin(), find_exe("ffmpeg"), find_exe("ffprobe")
    if not (hf and ffmpeg and ffprobe):
        raise PipelineError(ErrorCode.CONFIG_ERROR, "need the hyperframes CLI (npm install), ffmpeg and ffprobe", stage=ctx.stage.label)
    out_dir = ctx.run_dir / "out"
    out_dir.mkdir(exist_ok=True)
    results: dict[str, RenderedShort] = {}
    for c in targets:
        if not c.lint_ok:
            ctx.log.warning("%s: hyperframes check reported errors (%s); rendering anyway", c.short_id, "; ".join(c.lint_errors[:3]))
        if c.path_4x5:  # a LinkedIn project short: ONE video, the 4:5 feed version (OWNER 2026-11-30), as out/<sid>.mp4
            (ctx.run_dir / "out" / f"{c.short_id}.4x5.mp4").unlink(missing_ok=True)  # the old second file of a two-shape run
            results[c.short_id] = render_one(ctx, c, hf, ffmpeg, ffprobe, path=c.path_4x5, size=(1080, 1350))
        else:
            results[c.short_id] = render_one(ctx, c, hf, ffmpeg, ffprobe)
        if "stage3d" in c.templates and ctx.config.studio.review_rounds > 0:
            results[c.short_id] = stage3d_review(ctx, c, results[c.short_id], hf, ffmpeg, ffprobe)
        elif ctx.config.video.template == "studio" and "studio" in c.templates and ctx.config.studio.review_rounds > 0:
            results[c.short_id] = studio_review(ctx, c, results[c.short_id], hf, ffmpeg, ffprobe)
    previous = {}
    if ctx.only and ctx.output_path.exists():
        previous = {r.short_id: r for r in read_model(ctx.output_path, Render, stage=ctx.stage.label).shorts}
    merged = {**previous, **results}
    return Render(shorts=[merged[c.short_id] for c in comp.compositions if c.short_id in merged])


def render_one(ctx: StageContext, c: Composition, hf: str, ffmpeg: str, ffprobe: str, *, path: str | None = None,
               name: str | None = None, size: tuple[int, int] | None = None) -> RenderedShort:
    """path/name/size: another project of the same short (the 4:5 version), its output file and its expected frame."""
    vc = ctx.config.video
    proj = ctx.run_dir / (path or c.path)
    mp4 = ctx.run_dir / "out" / (name or f"{c.short_id}.mp4")
    want_w, want_h = size or (vc.width, vc.height)
    tmp = mp4.with_suffix(".part.mp4")
    tmp.unlink(missing_ok=True)
    cmd = [hf, "render", "--quality", vc.render_quality, "--fps", str(vc.fps), "--output", str(tmp)]
    ctx.log.info("%s: rendering (%s, %.1fs of video)", c.short_id, vc.render_quality, c.duration_s)
    t0 = time.monotonic()
    try:
        out = subprocess.run(cmd, cwd=str(proj), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=vc.render_timeout_s)
    except subprocess.TimeoutExpired as e:
        raise PipelineError(ErrorCode.TIMEOUT, f"render took longer than {vc.render_timeout_s}s", stage=ctx.stage.label, record=c.short_id) from e
    render_s = time.monotonic() - t0
    (proj / "render.log").write_text(out.stdout + "\n" + out.stderr, encoding="utf-8")
    if out.returncode != 0 or not tmp.exists() or tmp.stat().st_size == 0:
        tail = "\n".join((out.stdout + out.stderr).strip().splitlines()[-15:])
        raise PipelineError(ErrorCode.STAGE_FAILED, f"hyperframes render failed (see {proj / 'render.log'}):\n{tail}", stage=ctx.stage.label, record=c.short_id)
    from pipeline import editor

    editor.post_render(ctx.run_dir, c.short_id, tmp, ffmpeg, ffprobe)  # the owner's trim (Shorts Studio edits), if any
    archive_previous(mp4)
    tmp.replace(mp4)

    info = probe(ffprobe, mp4)
    v = next((s for s in info["streams"] if s.get("codec_type") == "video"), {})
    a = next((s for s in info["streams"] if s.get("codec_type") == "audio"), None)
    duration = float(info["format"].get("duration", 0))
    num, den = (v.get("avg_frame_rate") or "0/1").split("/")
    fps = round(float(num) / float(den), 3) if float(den) else 0.0
    problems = []
    if abs(duration - c.duration_s) > 0.2:
        problems.append(f"duration {duration:.2f}s, composition is {c.duration_s:.2f}s")
    if duration > ctx.config.select.max_seconds + 0.05:
        problems.append(f"duration {duration:.2f}s is over {ctx.config.select.max_seconds}s")
    if (v.get("width"), v.get("height")) != (want_w, want_h):
        problems.append(f"resolution {v.get('width')}x{v.get('height')}, expected {want_w}x{want_h}")
    if v.get("codec_name") != "h264":
        problems.append(f"video codec {v.get('codec_name')}, expected h264")
    if a is None:
        problems.append("no audio stream")
    elif a.get("codec_name") != "aac":
        problems.append(f"audio codec {a.get('codec_name')}, expected aac")
    sheet = mp4.with_name(mp4.name.removesuffix(".mp4") + ".contact.jpg")
    contact_sheet(ffmpeg, mp4, sheet, duration, ctx)
    size_mb = mp4.stat().st_size / 1e6
    (ctx.log.warning if problems else ctx.log.info)(
        "%s: %s %.2fs %sx%s %.0f fps, %.1f MB, rendered in %.0fs%s", c.short_id, mp4.name, duration, v.get("width"), v.get("height"),
        fps, size_mb, render_s, ("; PROBLEMS: " + "; ".join(problems)) if problems else "",
    )  # fmt: skip
    return RenderedShort(
        short_id=c.short_id, mp4=f"out/{mp4.name}", contact_sheet=f"out/{sheet.name}", duration_s=round(duration, 3),
        width=int(v.get("width", 0)), height=int(v.get("height", 0)), fps=fps, video_codec=v.get("codec_name", "?"),
        audio_codec=a.get("codec_name") if a else None, has_audio=a is not None, size_mb=round(size_mb, 2),
        render_s=round(render_s, 1), problems=problems,
    )  # fmt: skip


def studio_review(ctx: StageContext, c: Composition, rs: RenderedShort, hf: str, ffmpeg: str, ffprobe: str) -> RenderedShort:
    """Studio S5: Claude reviews one frame per scene; weak scenes are rebuilt and the short re-rendered (studio_run.py)."""
    from pipeline import studio_run
    from pipeline.schemas import Scripts, WordTimings
    from pipeline.schemas.studio import ArtDirection
    from pipeline.stages.compose import check_project

    sid, run_dir = c.short_id, ctx.run_dir
    sdir = studio_run.studio_dir(run_dir, sid)
    holder = {"rs": rs}

    def rebuild_and_render(graph):
        ad = ArtDirection.model_validate_json((sdir / "art_direction.json").read_text(encoding="utf-8"))
        wt = read_model(run_dir / "audio" / f"{sid}.words.json", WordTimings, stage=ctx.stage.label)
        script = next(s for s in read_model(run_dir / "scripts.json", Scripts, stage=ctx.stage.label).scripts if s.short_id == sid)
        quote = script.verbatim_quote.text if script.verbatim_quote else None
        studio_run.build(ctx.config, run_dir, sid, ad, graph, wt, run_dir / "audio" / f"{sid}.wav", quote, run_dir / c.path, ctx.log)
        check_project(run_dir / c.path, ctx)
        holder["rs"] = render_one(ctx, c, hf, ffmpeg, ffprobe)
        return run_dir / holder["rs"].mp4

    try:
        rec = studio_run.review_loop(ctx.config, run_dir, sid, run_dir / rs.mp4, rebuild_and_render, ctx.log)
    except PipelineError as e:  # the review is an improvement pass: a failed Claude call keeps the render we have
        ctx.log.warning("%s: S5 review failed, keeping the current render: %s", sid, e)
        return holder["rs"]
    rounds = rec["rounds"]
    review = {"means": [r["mean"] for r in rounds], "weak_left": rounds[-1]["weak"], "rounds": len(rounds), "kept_round": rec.get("kept_round"), "cost_usd": rec["cost_usd"],
              "seconds": rec["seconds"]}  # fmt: skip
    return holder["rs"].model_copy(update={"review": review})


def archive_previous(mp4) -> None:
    """Keep the last render of a short in out/history/ so the review report can show before/after."""
    if not mp4.exists():
        return
    hist = mp4.parent / "history"
    hist.mkdir(exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(mp4.stat().st_mtime))
    mp4.replace(hist / f"{mp4.stem}.{stamp}.mp4")


def probe(ffprobe: str, path) -> dict:
    out = subprocess.run([ffprobe, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)],
                         capture_output=True, text=True, encoding="utf-8", errors="replace")  # fmt: skip
    if out.returncode != 0:
        raise PipelineError(ErrorCode.STAGE_FAILED, f"ffprobe failed on {path}: {out.stderr.strip()[-300:]}")
    return json.loads(out.stdout)


def contact_sheet(ffmpeg: str, mp4, sheet, duration: float, ctx: StageContext) -> None:
    """Three frames side by side (15%, 50%, 85%), each scaled to 360 px wide."""
    times = [duration * f for f in (0.15, 0.5, 0.85)]
    args = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y"]
    for t in times:
        args += ["-ss", f"{t:.2f}", "-i", str(mp4)]
    graph = "".join(f"[{i}:v]trim=end_frame=1,scale=360:-2,setsar=1[f{i}];" for i in range(3)) + "[f0][f1][f2]hstack=inputs=3[out]"
    args += ["-filter_complex", graph, "-map", "[out]", "-frames:v", "1", "-q:v", "3", str(sheet)]
    out = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if out.returncode != 0:
        ctx.log.warning("contact sheet failed for %s: %s", mp4.name, out.stderr.strip()[-300:])


def stage3d_review(ctx: StageContext, c: Composition, first: RenderedShort, hf: str, ffmpeg: str, ffprobe: str) -> RenderedShort:
    """A 3D-stage short: Claude scores its frames; a weak render is re-planned with the notes and rendered again."""
    from pipeline import stage3d
    from pipeline.schemas import Scripts, WordTimings
    from pipeline.schemas.assets import Assets

    script = next(s for s in read_model(ctx.run_dir / "scripts.json", Scripts, stage=ctx.stage.label).scripts if s.short_id == c.short_id)
    sa = next(s for s in read_model(ctx.run_dir / "assets.json", Assets, stage=ctx.stage.label).shorts if s.short_id == c.short_id)
    wt = read_model(ctx.run_dir / sa.words, WordTimings, stage=ctx.stage.label)
    box = {"r": first}

    def again():
        box["before"] = box["r"]
        box["r"] = render_one(ctx, c, hf, ffmpeg, ffprobe)

    def undo():
        box["r"] = box["before"]

    try:
        n = stage3d.improve(ctx.config, ctx.run_dir, script, wt, ctx.run_dir / sa.audio, ctx.run_dir / c.path,
                            ctx.run_dir / "out" / f"{c.short_id}.mp4", ctx.log, again, undo)
        ctx.log.info("%s: 3d review: %d fix round(s)", c.short_id, n)
    except PipelineError:
        raise
    except Exception as e:  # noqa: BLE001 - the first render is still a finished short
        ctx.log.warning("%s: 3d review skipped (%s)", c.short_id, str(e)[:200])
    return box["r"]
