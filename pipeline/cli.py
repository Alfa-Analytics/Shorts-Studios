"""CLI: python -m pipeline <command>."""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.table import Table

from pipeline.config import load_config, load_dotenv
from pipeline.errors import PipelineError
from pipeline.schemas import RunResult

for _stream in (sys.stdout, sys.stderr):  # Windows consoles default to cp1252; tool output has ✓/✗ etc.
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")

app = typer.Typer(add_completion=False, no_args_is_help=True, help="Podcast -> original shorts pipeline")
console = Console()


def _setup(config_path: Optional[Path]):
    load_dotenv()
    return load_config(config_path)


def _print_result(res: RunResult) -> None:
    table = Table(title=f"run {res.video_id or '?'}: {res.status}")
    for col in ("stage", "status", "seconds", "backend", "llm cost"):
        table.add_column(col)
    for s in res.stages:
        color = {"ran": "green", "cached": "cyan", "failed": "red", "not_implemented": "yellow"}[s.status]
        cost = f"${s.llm_cost_usd:.4f}" if s.llm_cost_usd is not None else ""
        table.add_row(f"{s.stage} {s.name}", f"[{color}]{s.status}[/]", f"{s.duration_s:.1f}", s.backend or "", cost)
    console.print(table)
    if res.error_code:
        style = "yellow" if res.status == "partial" else "red"
        console.print(f"[{style}]{res.error_code}[/]: {res.error_message}")
    if res.output_dir:
        console.print(f"output: {res.output_dir}")


@app.command()
def run(
    url: Optional[str] = typer.Option(None, help="YouTube URL (starts or resumes the run for that video)"),
    video: Optional[str] = typer.Option(None, help="Existing run's video id"),
    stage: Optional[str] = typer.Option(None, help="Run only this stage, e.g. 05"),
    from_stage: Optional[str] = typer.Option(None, "--from-stage", help="Run this stage and everything after it"),
    until: Optional[str] = typer.Option(None, "--until", help="Stop after this stage, e.g. 04 (the app analyses before it asks)"),
    only: Optional[str] = typer.Option(None, help="Limit stages 05-08 to these short ids, e.g. s02 or s01,s03"),
    force: bool = typer.Option(False, help="Ignore the cache"),
    config: Optional[Path] = typer.Option(None, help="Alternative config.yaml"),
) -> None:
    """Run the pipeline for a URL, or (re)run stages of an existing video."""
    from pipeline.runner import run_pipeline, run_video

    cfg = _setup(config)
    if bool(url) == bool(video):
        raise typer.BadParameter("give exactly one of --url or --video")
    try:
        if url:
            if stage or from_stage or only:
                raise typer.BadParameter("--stage/--from-stage/--only need --video (the run must exist)")
            res = run_pipeline(url, cfg, force=force, until=until)
        else:
            res = run_video(video, cfg, stage=stage, from_stage=from_stage, only=only, force=force, until=until)
    except PipelineError as e:
        console.print(f"[red]{e}[/]")
        raise typer.Exit(2) from e
    _print_result(res)
    raise typer.Exit(0 if res.status != "failed" else 1)


@app.command()
def doctor(
    skip_claude: bool = typer.Option(False, help="Don't make the trivial Claude call"),
    config: Optional[Path] = typer.Option(None),
) -> None:
    """Check GPUs, tools, tokens, disk and the Claude CLI."""
    from pipeline.doctor import run_doctor

    raise typer.Exit(run_doctor(_setup(config), call_claude=not skip_claude))


@app.command()
def stages() -> None:
    """List stages and whether they are built."""
    from pipeline.stages import STAGES

    table = Table()
    for col in ("id", "name", "input", "output", "built"):
        table.add_column(col)
    for s in STAGES:
        table.add_row(s.id, s.name, s.input, s.output, "yes" if s.fn else "[yellow]not yet[/]")
    console.print(table)


@app.command()
def themes(preview: bool = typer.Option(False, help="Render a style board per preset to runs/_themes/")) -> None:
    """List the preset themes and their checks; --preview renders style boards."""
    from pipeline.theme import load_presets, validate_theme

    cfg = _setup(None)
    presets = load_presets()
    table = Table()
    for col in ("preset", "mood", "ground", "texture", "motif", "fonts", "checks"):
        table.add_column(col)
    for n, t in presets.items():
        errs = validate_theme(t)
        table.add_row(n, ", ".join(t.mood), t.ground, f"{t.texture.kind} {t.texture.strength}", t.motif,
                      f"{t.typography.display} / {t.typography.body} / {t.typography.label}", "[green]OK[/]" if not errs else f"[red]{len(errs)}[/]")
    console.print(table)
    if preview:
        from pipeline.theme_preview import render_boards

        console.print(f"style boards: {render_boards(presets, cfg.runs_path / '_themes')}")


@app.command()
def studio(
    video: str = typer.Option(..., help="Existing run's video id"),
    short: str = typer.Option("s01", help="Short id"),
    keep_art: bool = typer.Option(False, "--keep-art", help="Reuse the existing art direction; redo only the storyboard"),
    config: Optional[Path] = typer.Option(None),
) -> None:
    """Studio S1 (art direction) + S2 (storyboard) for one short -> runs/<id>/studio/<short>/."""
    from pipeline.runner import check_video_id, get_logger, read_model
    from pipeline.schemas import Scripts, Selection, WordTimings
    from pipeline.studio import _llm_dir, art_direction, remember_metaphor, storyboard, storyboard_markdown
    from pipeline.theme import write_theme

    cfg = _setup(config)
    check_video_id(video)
    run_dir = cfg.runs_path / video
    log = get_logger(run_dir)
    scripts = read_model(run_dir / "scripts.json", Scripts)
    sel = read_model(run_dir / "selection.json", Selection)
    script = next(s for s in scripts.scripts if s.short_id == short)
    sh = next(s for s in sel.shorts if s.short_id == short)
    wt = read_model(run_dir / "audio" / f"{short}.words.json", WordTimings)
    out = run_dir / "studio" / short
    out.mkdir(parents=True, exist_ok=True)
    family: dict = {}
    for other in (run_dir / "studio").glob("s*/theme.json"):
        if other.parent.name != short:
            from pipeline.schemas import Theme

            family[other.parent.name] = Theme.model_validate_json(other.read_text(encoding="utf-8"))
    t0 = time.monotonic()
    with _llm_dir(out / "llm") as calls:
        if keep_art and (out / "art_direction.json").exists():
            from pipeline.schemas.studio import ArtDirection

            ad = ArtDirection.model_validate_json((out / "art_direction.json").read_text(encoding="utf-8"))
        else:
            ad = art_direction(cfg, script, sh, sel.source.title, family, out, log)
            (out / "art_direction.json").write_text(ad.model_dump_json(indent=2), encoding="utf-8")
            write_theme(ad.theme, out / "theme.json")
            remember_metaphor(ad.candidates[ad.chosen].name, video, short)
        t1 = time.monotonic()
        graph, errs = storyboard(cfg, ad, wt, script, log)
        t2 = time.monotonic()
    (out / "scene_graph.json").write_text(graph.model_dump_json(indent=2), encoding="utf-8")
    (out / "storyboard.md").write_text(storyboard_markdown(ad, graph, errs), encoding="utf-8")
    cost = sum(c.cost_usd or 0 for c in calls)
    console.print(f"S1 art direction {t1 - t0:.0f}s, S2 storyboard {t2 - t1:.0f}s, {len(calls)} Claude call(s), ${cost:.2f}")
    console.print(f"chosen: {ad.candidates[ad.chosen].name}; theme {ad.theme.name}; {len(graph.scenes)} scenes; unresolved checks: {len(errs)}")
    console.print(f"outputs: {out}")


@app.command("studio-render")
def studio_render_cmd(
    video: str = typer.Option(..., help="Existing run's video id"),
    short: str = typer.Option("s01", help="Short id"),
    scenes: Optional[int] = typer.Option(None, help="Only the first N scenes (proofs)"),
    placeholders: bool = typer.Option(False, help="Grey labelled boxes instead of generating assets"),
    quality: str = typer.Option("looks", help="draft | looks | delivery"),
    config: Optional[Path] = typer.Option(None),
) -> None:
    """Studio S3 (assets) + S4 (composite/animate) + render for one short's scene graph."""
    import os
    import subprocess

    from pipeline.doctor import hyperframes_bin
    from pipeline.runner import check_video_id, get_logger, read_model
    from pipeline.schemas import Scripts, Theme, WordTimings
    from pipeline.schemas.studio import SceneGraph
    from pipeline.studio_render import build_project, make_assets, needed_assets, treat_assets
    from pipeline.tools import find_exe

    cfg = _setup(config)
    check_video_id(video)
    run_dir = cfg.runs_path / video
    log = get_logger(run_dir)
    sdir = run_dir / "studio" / short
    graph = read_model(sdir / "scene_graph.json", SceneGraph)
    theme = Theme.model_validate_json((sdir / "theme.json").read_text(encoding="utf-8"))
    wt = read_model(run_dir / "audio" / f"{short}.words.json", WordTimings)
    script = next(s for s in read_model(run_dir / "scripts.json", Scripts).scripts if s.short_id == short)
    sc = graph.scenes[:scenes] if scenes else graph.scenes
    proj = sdir / (f"first{scenes}" if scenes else "full") / ("placeholder" if placeholders else "project")
    times = {}
    t = time.monotonic()
    files = {}
    if not placeholders:
        found = make_assets(needed_assets(sc), sdir / "work", log)
        times["assets (library + generate)"] = time.monotonic() - t
        t = time.monotonic()
        files = treat_assets(found, theme, proj / "assets" / "el", log)
        times["photo treatment"] = time.monotonic() - t
    t = time.monotonic()
    info = build_project(proj, graph, theme, wt, run_dir / "audio" / f"{short}.wav", files, upto=scenes,
                         quote_text=script.verbatim_quote.text if script.verbatim_quote else None, fps=cfg.video.fps,
                         captions=cfg.studio.captions, motion=cfg.studio.motion)
    env = {**os.environ, "CI": "1"}
    chk = subprocess.run([hyperframes_bin(), "check", str(proj), "--json"], capture_output=True, text=True, encoding="utf-8", errors="replace", env=env)
    (proj / "check.json").write_text(chk.stdout, encoding="utf-8")
    times["composite + check"] = time.monotonic() - t
    t = time.monotonic()
    mp4 = proj.parent / f"{short}-{proj.name}.mp4"
    r = subprocess.run([hyperframes_bin(), "render", "--quality", quality, "--output", str(mp4)], cwd=str(proj), capture_output=True,
                       text=True, encoding="utf-8", errors="replace", env=env)
    if r.returncode != 0:
        console.print(f"[red]render failed[/]: {(r.stdout + r.stderr)[-800:]}")
        raise typer.Exit(1)
    times["render"] = time.monotonic() - t
    ffmpeg = find_exe("ffmpeg")
    frames = []
    for s in sc:  # one frame per scene, 70% into its beat (after the entrance has landed)
        at = s.start + (s.end - s.start) * 0.7
        f = proj.parent / f"_f{s.scene:02d}.png"
        subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{at:.2f}", "-i", str(mp4), "-frames:v", "1", "-vf", "scale=360:-2", str(f)])
        frames.append(f)
    sheet = proj.parent / f"{short}-{proj.name}-contact.jpg"
    args = sum((["-i", str(f)] for f in frames), [])
    subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-y", *args, "-filter_complex", f"hstack=inputs={len(frames)}", "-q:v", "3", str(sheet)])
    for f in frames:
        f.unlink(missing_ok=True)
    for k, v in times.items():
        console.print(f"{k}: {v:.0f}s")
    console.print(f"mp4: {mp4}")
    console.print(f"contact sheet: {sheet}")
    console.print(f"scenes: {info['scenes']}, {info['duration']}s")


@app.command("stage3d")
def stage3d_cmd(
    video: str = typer.Option(..., help="Existing run's video id (stage 06 done)"),
    short: str = typer.Option("s01", help="Short id"),
    fps: int = typer.Option(60, help="Render frame rate"),
    no_render: bool = typer.Option(False, "--no-render", help="Plan + build only"),
    config: Optional[Path] = typer.Option(None),
) -> None:
    """3D stage short (opt-in test): Claude's per-word motion plan -> one three.js scene + top captions -> out/<short>.3d.mp4."""
    from pipeline import stage3d
    from pipeline.runner import check_video_id, get_logger, read_model
    from pipeline.schemas import Scripts, WordTimings

    cfg = _setup(config)
    check_video_id(video)
    run_dir = cfg.runs_path / video
    log = get_logger(run_dir)
    script = next(s for s in read_model(run_dir / "scripts.json", Scripts).scripts if s.short_id == short)
    wt = read_model(run_dir / "audio" / f"{short}.words.json", WordTimings)
    wav = run_dir / "audio" / f"{short}.wav"
    info = stage3d.make_short(cfg, run_dir, script, wt, wav, run_dir / "studio3d" / short / "project", log, fps=fps, do_render=not no_render)
    w = info["world"]
    console.print(f"world: {w.name} | set {w.set} | hero {w.hero} | camera {w.camera} | {w.material} | accent {w.palette.accent} | font {w.caption_font} | sound {w.sound}")
    console.print(f"backdrops: {info['backdrops']} (texture: {info['texture']}) | plan problems: {len(info['problems'])} | dropped: {len(info['dropped'])}")
    console.print(f"captions: {json.dumps(info['caption_sync'])[:200]}")
    if info.get("mp4"):
        console.print(f"mp4: {info['mp4']} (review rounds used: {info.get('review_round', 0)})")


@app.command("studio-library")
def studio_library() -> None:
    """Render preview clips of every motion preset and transition -> runs/_library/."""
    import os

    from pipeline.doctor import hyperframes_bin
    from pipeline.library_preview import render_previews

    cfg = _setup(None)
    t0 = time.monotonic()
    out = render_previews(cfg.runs_path / "_library", hyperframes_bin(), {**os.environ, "CI": "1"})
    for k, v in out.items():
        console.print(f"{k}: {v}")
    console.print(f"done in {time.monotonic() - t0:.0f}s")


@app.command("studio-review")
def studio_review_cmd(video: str = typer.Option(...), short: str = typer.Option("s01"), config: Optional[Path] = typer.Option(None)) -> None:
    """Write the storyboard review page (scene graph next to the render)."""
    from pipeline.studio_review import write_review

    cfg = _setup(config)
    console.print(f"review: {write_review(cfg.runs_path / video / 'studio' / short, short)}")


@app.command("studio-demo")
def studio_demo_cmd(video: str = typer.Option(...), short: str = typer.Option("s01"), config: Optional[Path] = typer.Option(None)) -> None:
    """Phase C proof: the short's most recurring object in all its variants, and in three themes."""
    from pipeline.runner import get_logger
    from pipeline.studio_pages import asset_demo

    cfg = _setup(config)
    console.print(f"asset demo: {asset_demo(cfg.runs_path / video, short, get_logger(cfg.runs_path / video))}")


@app.command("studio-variety")
def studio_variety_cmd(videos: str = typer.Option(..., help="Comma-separated video ids"), config: Optional[Path] = typer.Option(None)) -> None:
    """Phase D proof: every studio short of these videos side by side, with a pairwise difference check."""
    from pipeline.studio_pages import review_page, variety

    cfg = _setup(config)
    ids = [v.strip() for v in videos.split(",") if v.strip()]
    for vid in ids:
        for sdir in sorted((cfg.runs_path / vid / "studio").glob("s*")):
            review_page(cfg.runs_path / vid, sdir.name)
    console.print(f"variety page: {variety(cfg.runs_path, ids)}")


@app.command()
def review(video: str = typer.Option(..., help="Video id"), config: Optional[Path] = typer.Option(None)) -> None:
    """Write runs/<id>/review.html (also done automatically after every run that reaches stage 08)."""
    from pipeline.review import write_review
    from pipeline.runner import check_video_id

    cfg = _setup(config)
    check_video_id(video)
    path = write_review(cfg.runs_path / video, cfg)
    if not path:
        console.print(f"[red]nothing to review yet for {video}: stages 04, 05 and 08 must have run[/]")
        raise typer.Exit(1)
    console.print(f"review report: {path}")


@app.command()
def cleanup(
    dry_run: bool = typer.Option(False, help="Only list what would be deleted"),
    config: Optional[Path] = typer.Option(None),
) -> None:
    """Delete downloaded source audio/video older than storage.keep_source_audio_days."""
    cfg = _setup(config)
    cutoff = time.time() - cfg.storage.keep_source_audio_days * 86400
    removed = 0
    if cfg.runs_path.exists():
        for run_dir in sorted(p for p in cfg.runs_path.iterdir() if p.is_dir()):
            for name in ("source.m4a", "source.mp4"):
                f = run_dir / name
                if f.exists() and f.stat().st_mtime < cutoff:
                    console.print(f"{'would delete' if dry_run else 'deleted'} {f} ({f.stat().st_size / 1e6:.0f} MB)")
                    if not dry_run:
                        f.unlink()
                    removed += 1
    console.print(f"{removed} file(s) {'to delete' if dry_run else 'deleted'}")


@app.command("app")
def app_cmd(
    port: int = typer.Option(8765, help="Local port (127.0.0.1 only)"),
    no_window: bool = typer.Option(False, "--no-window", help="Run the server itself (what the background process runs)"),
) -> None:
    """Shorts Studio: a desktop window where you paste a YouTube URL, get one short, and watch it (1080x1920 player).
    Starts the app server in the background if it is not running yet, then opens the window."""
    from pipeline.app import launch, serve

    load_dotenv()
    if no_window:
        serve(port)
    elif not launch(port):
        console.print("[red]The app server did not start; see runs_app/app_server.log[/]")
        raise typer.Exit(2)


@app.command("review-app")
def review_app_cmd() -> None:
    """Review Shorts: the supervisor's screen (approve / needs changes / reject the finished shorts) in its own window."""
    from pipeline.calendar_app import review_app

    load_dotenv()
    if not review_app():
        console.print("[red]Microsoft Edge was not found; open http://127.0.0.1:8765/review in a browser instead.[/]")
        raise typer.Exit(2)


@app.command("calendar-app")
def calendar_app_cmd() -> None:
    """Content Calendar: the owner's Postiz calendar in its own window (starts Docker Desktop + Postiz if needed).
    Shorts go in as drafts from Shorts Studio's Calendar tab; nothing is ever published."""
    from pipeline.calendar_app import launch
    from pipeline.config import load_config

    cfg = load_config()
    did = launch(cfg)
    if did == "no-docker":
        console.print("[red]Docker Desktop is not installed where expected; Postiz can't start.[/]")
        raise typer.Exit(2)


@app.command("video-edit")
def video_edit_cmd(
    video: str = typer.Option(..., help="Existing run's video id"),
    short: str = typer.Option("s01", help="Short id"),
    config: Optional[Path] = typer.Option(None),
) -> None:
    """The supervisor's edits (Postiz > Videos, pipeline/video_edit.py): saved design + edits -> render -> cut ->
    house/<short>/edited.mp4. No GPU; Claude only for a picture asked to be drawn again."""
    from pipeline import video_edit
    from pipeline.runner import check_video_id, get_logger

    cfg = _setup(config)
    check_video_id(video)
    run_dir = cfg.runs_path / video
    console.print(f"edited: {video_edit.render(cfg, run_dir, short, get_logger(run_dir))}")


@app.command("house")
def house_cmd(
    video: str = typer.Option(..., help="Existing run's video id"),
    short: str = typer.Option("s01", help="Short id (needs runs/<id>/audio/<short>.wav + .words.json)"),
    style: str = typer.Option("", "--style", help="Optional leaning for the look, e.g. 'dark and calm' (changes the design)"),
    redesign: bool = typer.Option(False, "--redesign", help="Design a new look and plan even if the cached one still fits"),
    text_like: Optional[str] = typer.Option(None, "--text-like", help="Use another short's text style (fonts + captions), e.g. s03; kept for re-renders"),
    pictures: Optional[str] = typer.Option(None, "--pictures", help="mixed (Claude drawings + Qwen pictures) | claude (all drawings) | qwen (see house.qwen_style); default: config house.pictures"),
    no_render: bool = typer.Option(False, "--no-render", help="Build and check the project only"),
    keep_design: bool = typer.Option(False, "--keep-design", help="Re-render with the saved design and picture files only (colour edits); never calls Claude or the GPU"),
    config: Optional[Path] = typer.Option(None),
) -> None:
    """Motion explainer: Claude designs the short's own look + scene plan -> drawings -> sound -> HyperFrames -> render."""
    from pipeline.house import make
    from pipeline.runner import check_video_id, get_logger

    cfg = _setup(config)
    check_video_id(video)
    run_dir = cfg.runs_path / video
    info = make(cfg, run_dir, short, get_logger(run_dir), render=not no_render, bias=style, redesign=redesign, pictures=pictures or cfg.house.pictures, text_like=text_like, keep=keep_design)
    for k, v in info.items():
        console.print(f"{k}: {v}")


# OWNER 2026-12-09: the customer site's accounts (pipeline/customer_app.py): list, give Premium, reset a password, pause
customers_app = typer.Typer(no_args_is_help=True, help="Customer accounts on the Alfa Studio customer site")
app.add_typer(customers_app, name="customers")


def _customer(email: str):
    from pipeline.accounts import Store

    store = Store()
    user = store.user_by_email(email)
    if not user:
        console.print(f"[red]no customer with the email {email}[/]")
        raise typer.Exit(1)
    return store, user


@customers_app.command("list")
def customers_list() -> None:
    """Every customer: plan, videos this month, Claude cost so far; then the queue."""
    import datetime as dt

    from pipeline.customer_app import overview

    ov = overview()
    from pipeline.accounts import Store

    table = Table(title=f"{ov['users']} customers {ov['by_plan']}")
    for col in ("id", "email", "plan", "this month", "cost", "since", "off"):
        table.add_column(col)
    for u in Store().users():
        table.add_row(str(u["id"]), u["email"], u["plan"], str(u["used"]), f"${u['cost_usd']:.2f}",
                      dt.datetime.fromtimestamp(u["created"]).strftime("%Y-%m-%d"), "yes" if u["disabled"] else "")
    console.print(table)
    console.print(f"queue: {len(ov['queue'])} waiting; paused: {ov['paused']}; total Claude cost ${ov['cost_usd']}")
    console.print(f"accounts in: {Store().describe()}")


@customers_app.command("set-plan")
def customers_set_plan(email: str, plan: str = typer.Argument(..., help="free or premium")) -> None:
    """Give a customer Premium (or put them back on Free)."""
    cfg = _setup(None)
    if plan not in cfg.customers.plans:
        console.print(f"[red]unknown plan {plan}; plans: {', '.join(cfg.customers.plans)}[/]")
        raise typer.Exit(1)
    store, user = _customer(email)
    store.set_plan(user["id"], plan)
    console.print(f"{user['email']}: {plan}")


@customers_app.command("reset-password")
def customers_reset_password(email: str) -> None:
    """A customer forgot their password: sets a new random one (shown once) and signs them out everywhere."""
    import secrets

    store, user = _customer(email)
    pw = secrets.token_urlsafe(12)
    store.set_password(user["id"], pw)
    console.print(f"new password for {user['email']}: {pw}  (give it to them privately; they can change it under Account)")


@customers_app.command("disable")
def customers_disable(email: str) -> None:
    """Block a customer (signed out; can't log in) without deleting anything."""
    store, user = _customer(email)
    store.set_disabled(user["id"], True)
    console.print(f"{user['email']}: disabled")


@customers_app.command("enable")
def customers_enable(email: str) -> None:
    store, user = _customer(email)
    store.set_disabled(user["id"], False)
    console.print(f"{user['email']}: enabled")


@customers_app.command("pause")
def customers_pause() -> None:
    """Stop starting new customer videos (the one being made finishes). Videos can still be queued."""
    from pipeline.accounts import Store

    Store().put("paused", "1")
    console.print("customer videos paused")


@customers_app.command("resume")
def customers_resume() -> None:
    from pipeline.accounts import Store

    Store().put("paused", "0")
    console.print("customer videos resumed")


@app.command("selfvid")
def selfvid_cmd(
    run: str = typer.Option(..., "--run", help="The self-explanatory video's id (sv + 9 hex, from the app's tab)"),
    config: Optional[Path] = typer.Option(None),
) -> None:
    """Self-explanatory video (pipeline/selfvid.py): the owner's own recording -> upright, words, trimmed, cut out,
    a visual per idea (Qwen doodles or Claude drawings), captions -> runs_app/<id>/out/s01.mp4."""
    from pipeline import selfvid
    from pipeline.runner import get_logger

    cfg = _setup(config)
    d = selfvid.run_dir(run)
    mp4 = selfvid.run(cfg, run, get_logger(d))
    console.print(f"self-explanatory video: {mp4}")


@app.command("news-scripts")
def news_scripts_cmd(
    daily: bool = typer.Option(False, "--daily", help="One category for today's weekday only (Mon=Data Eng, Tue=AI Agents, Wed=RAG, Thu=Cloud Cost, Fri=IT Automation), 1 script; weekends do nothing. The n8n trigger uses this."),
    domains: Optional[str] = typer.Option(None, help="Comma-separated areas; default all five (Data Engineering, AI Agents, RAG, Cloud Cost, IT Automation)"),
    per_domain: Optional[int] = typer.Option(None, help="Scripts per area (default config news.per_domain = 5)"),
    engine: Optional[str] = typer.Option(None, help="LLM engine; default the Reddit-tab model (llm.reddit_engine)"),
    config: Optional[Path] = typer.Option(None),
) -> None:
    """Weekly ~1-minute news scripts (pipeline/newsscripts.py): read this week's free feeds, write up to N scripts per
    area, save them to runs_app/news_scripts/<date>/ (one Markdown file each + all.md + index.json). Makes no videos.
    With --daily it writes only today's weekday category (5 scripts a week, one a day)."""
    from pipeline import newsscripts

    cfg = _setup(config)
    picked = [d.strip() for d in domains.split(",") if d.strip()] if domains else None
    rec = newsscripts.run(cfg, daily=daily, domains=picked, per_domain=per_domain, engine=engine)
    if rec.get("skipped"):
        console.print(f"news scripts: nothing to do ({rec['weekday']} is {rec['skipped']}; one category runs Mon-Fri)")
        return
    table = Table(title=f"news scripts — {rec['total']} written ({rec['engine']})")
    for col in ("area", "scripts", "dropped"):
        table.add_column(col)
    for d in rec["domains"]:
        table.add_row(d["domain"], str(len(d["scripts"])), str(len(d["dropped"])) or "")
    console.print(table)
    console.print(f"folder: {rec['folder']}")
