"""The studio inside the pipeline (video.template: studio).

Stage 07 calls `plan()` then `build()` per short:
  S1 art direction + S2 storyboard -> runs/<id>/studio/<sid>/ (art_direction.json, theme.json, scene_graph.json,
  storyboard.md, llm/). Cached by their inputs (inputs.json): re-running stage 07 never re-pays Claude unless the
  script, the word timings, the prompts or the layouts changed.
  S3 assets (library first, then FLUX.1 schnell + BiRefNet) + S4 compositor -> runs/<id>/compose/<sid>/ (the
  HyperFrames project stage 08 renders).
Stage 08 calls `review_loop()` after the first render:
  S5 art-director review: Claude looks at one frame per scene, scores it 1-5, rejects broken pictures and rewrites
  the scenes under studio.min_score; the short is rebuilt and re-rendered, at most studio.review_rounds times, then
  scored once more. Everything goes to runs/<id>/studio/<sid>/review.json (+ review/round<N>/ frames).
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import time
from pathlib import Path

from pipeline import PROMPTS_DIR, library, llm
from pipeline.config import Config
from pipeline.schemas import Script, SelectedShort, Theme, WordTimings
from pipeline.schemas.studio import ArtDirection, ArtReview, SceneGraph
from pipeline.tools import find_exe

PLAN_VERSION = "1"  # bump when graph_problems or the scene-graph contract changes in a way that needs a new storyboard


def _sha(*parts: str | bytes) -> str:
    h = hashlib.sha256()
    for p in parts:
        h.update(p if isinstance(p, bytes) else p.encode("utf-8"))
        h.update(b"\0")
    return h.hexdigest()[:16]


def _prompt(name: str) -> str:
    return (PROMPTS_DIR / name).read_text(encoding="utf-8")


def studio_dir(run_dir: Path, sid: str) -> Path:
    return run_dir / "studio" / sid


def family_themes(run_dir: Path, sid: str) -> dict[str, Theme]:
    fam = {}
    for f in sorted((run_dir / "studio").glob("s*/theme.json")):
        if f.parent.name != sid:
            fam[f.parent.name] = Theme.model_validate_json(f.read_text(encoding="utf-8"))
    return fam


# ---------------------------------------------------------------- S1 + S2


def plan(cfg: Config, run_dir: Path, script: Script, sh: SelectedShort, episode_title: str, wt: WordTimings, log) -> dict:
    """S1 + S2 for one short (cached). Returns {art, graph, problems, cost, seconds, reused}."""
    from pipeline.studio import _llm_dir, art_direction, remember_metaphor, storyboard, storyboard_markdown
    from pipeline.studio_render import layout_brief
    from pipeline.theme import write_theme

    sid = script.short_id
    sdir = studio_dir(run_dir, sid)
    sdir.mkdir(parents=True, exist_ok=True)
    keys_file = sdir / "inputs.json"
    keys = json.loads(keys_file.read_text(encoding="utf-8")) if keys_file.exists() else {}
    from pipeline.studio import images_prompt

    from pipeline.studio import mode_text

    # S1 depends only on the "art" part of the mode text, S2 on the "storyboard" part: a storyboard rule change (e.g. the
    # explainer headlines, 2026-11-14) redoes S2 but keeps the short's theme, palette and renders
    art_key = _sha(script.model_dump_json(), _prompt("art_direction.md"), _prompt("theme_design.md"), mode_text(cfg, "art"), cfg.theme.mode + "|" + cfg.theme.colors_for(sid),
                   cfg.llm.claude.model)  # fmt: skip
    graph_key = _sha(art_key, wt.model_dump_json(), _prompt("storyboard.md"), layout_brief(), PLAN_VERSION, mode_text(cfg, "storyboard"))
    art_f, graph_f = sdir / "art_direction.json", sdir / "scene_graph.json"
    t0 = time.monotonic()
    out = {"reused": []}
    with _llm_dir(sdir / "llm") as calls:
        if art_f.exists() and keys.get("art", art_key) == art_key:  # no inputs.json yet = made by the studio command: adopt it
            ad = ArtDirection.model_validate_json(art_f.read_text(encoding="utf-8"))
            out["reused"].append("S1")
        else:
            ad = art_direction(cfg, script, sh, episode_title, family_themes(run_dir, sid), sdir, log)
            art_f.write_text(ad.model_dump_json(indent=2), encoding="utf-8")
            write_theme(ad.theme, sdir / "theme.json")
            remember_metaphor(ad.candidates[ad.chosen].name, run_dir.name, sid)
            keys.pop("graph", None)
        keys["art"] = art_key
        if graph_f.exists() and keys.get("graph") == graph_key:
            from pipeline.studio import fix_timing, graph_problems

            graph = fix_timing(SceneGraph.model_validate_json(graph_f.read_text(encoding="utf-8")), wt.duration_s)

            errs = graph_problems(graph, ad, wt, script, stage=cfg.studio.motion == "stage")
            out["reused"].append("S2")
        else:
            graph, errs = storyboard(cfg, ad, wt, script, log)
            graph_f.write_text(graph.model_dump_json(indent=2), encoding="utf-8")
            (sdir / "storyboard.md").write_text(storyboard_markdown(ad, graph, errs), encoding="utf-8")
            (sdir / "review.json").unlink(missing_ok=True)  # a new storyboard has not been reviewed
        keys["graph"] = graph_key
    keys_file.write_text(json.dumps(keys, indent=1), encoding="utf-8")
    if errs:
        log.warning("%s: storyboard still has %d problem(s): %s", sid, len(errs), "; ".join(errs[:4]))
    out |= {"art": ad, "graph": graph, "problems": errs, "cost": sum(c.cost_usd or 0 for c in calls), "seconds": time.monotonic() - t0}
    return out


# ---------------------------------------------------------------- S3 + S4


def build(cfg: Config, run_dir: Path, sid: str, ad: ArtDirection, graph: SceneGraph, wt: WordTimings, audio: Path,
          quote_text: str | None, proj: Path, log) -> dict:  # fmt: skip
    from pipeline import editor
    from pipeline.studio_render import build_project, make_assets, needed_assets, render_look, treat_assets

    edits = editor.load_edits(studio_dir(run_dir, sid))  # the owner's manual edits (Shorts Studio), applied on every rebuild
    if edits:
        log.info("%s: applying manual edits (%s)", sid, ", ".join(sorted(edits)))
        wt = editor.apply_words(wt, edits)  # caption words first: their indices are the original voiceover's
        graph, wt, audio = editor.apply_structure(cfg, run_dir, sid, graph, wt, audio, edits, log)  # layout + inserted scenes
        graph = editor.apply_graph(graph, edits)
    doodle = edits.get("pictures") == "doodle"
    if doodle:  # owner 2026-11-17: no AI pictures in this short; every picture is a hand-drawn doodle that draws itself
        cfg = cfg.model_copy(update={"studio": cfg.studio.model_copy(update={"images": "claude", "picture_style": "doodle"})})
        log.info("%s: doodle mode: every picture drawn by Claude as line art, no image model", sid)
    t0 = time.monotonic()
    clips: dict = {}
    if cfg.studio.images == "hybrid":
        graph = route_marked(graph, log, every_cutout=cfg.studio.photo_model == "qwen")  # keyed Qwen cut-outs fail (tested again on the stage, 2026-12-28)
    needed = [n for n in needed_assets(graph.scenes) if not editor.is_upload(n)]  # uploaded images are never generated
    if cfg.studio.motion == "stage":  # the hero changes state from beat to beat: each state is its own drawing
        stage_states(needed)
    t = ad.theme
    brief = f"{t.name}: {', '.join(t.mood)}; {t.ground} ground; the visual world: {graph.metaphor}"
    if cfg.studio.images == "claude":
        from pipeline.svgart import draw_assets

        found = files = draw_assets(cfg, needed, log, brief)
        t1 = time.monotonic()
    elif cfg.studio.images == "hybrid":  # Claude draws while FLUX renders: both run at once
        import contextvars
        from concurrent.futures import ThreadPoolExecutor

        from pipeline.svgart import draw_assets

        drawn_n = [n for n in needed if n["kind"] == "illustration"]
        photo_n = [n for n in needed if n["kind"] != "illustration"]
        with ThreadPoolExecutor(max_workers=1) as ex:
            fut = ex.submit(contextvars.copy_context().run, draw_assets, cfg, drawn_n, log, brief)  # drawing starts first
            if cfg.studio.photo_model == "qwen":  # S2b (while Claude draws): Claude writes each scene picture's prompt
                prm = picture_prompts(cfg, run_dir, sid, graph, photo_n, log)
                for n in photo_n:
                    n["claude_prompt"] = prm.get(f"{n['key']}/{library.vkey(n['variant'], n['query'])}")
            flux_failed = False
            try:
                photos = make_assets(photo_n, studio_dir(run_dir, sid) / "work", log, gpu=cfg.studio.image_gpu, timeout_s=cfg.studio.image_timeout_s,
                                     search=cfg.studio.library_search, min_free_gb=cfg.studio.image_min_free_vram_gb,
                                     engine=cfg.studio.photo_model, look=render_look(ad.theme),
                                     lightning=cfg.studio.lightning, multi_gpu=cfg.studio.image_multi_gpu, guardrails=cfg.studio.lightning_guardrails,
                                     pstyle=cfg.studio.picture_style, reuse_text=cfg.studio.library_reuse_text,
                                     any_style=cfg.studio.library_any_style) if photo_n else {}  # fmt: skip
            except Exception as e:  # GPU busy, or Windows blocked a DLL of the image worker: draw those pictures instead
                log.warning("%s: the image model could not run (%s); drawing its %d picture(s) with Claude instead", sid, str(e).splitlines()[0][:200],
                            len(photo_n))  # fmt: skip
                photos, flux_failed = {}, True
            drawings = fut.result()
        missing = [n for n in photo_n if (n["key"], library.vkey(n["variant"], n["query"])) not in photos]
        if missing:  # only the pictures the image model could not make are drawn; library renders are kept
            log.warning("%s: drawing %d picture(s) the image model could not make", sid, len(missing))
            drawings = {**drawings, **draw_assets(cfg, missing, log, brief)}
        files = {**treat_assets(photos, ad.theme, proj / "assets" / "el", log), **drawings}
        found = {**photos, **drawings}
        clips = motion_clips(cfg, graph, photos, proj, studio_dir(run_dir, sid) / "work", log) if photos and not flux_failed else {}
        t1 = time.monotonic()
    else:
        found = make_assets(needed, studio_dir(run_dir, sid) / "work", log, gpu=cfg.studio.image_gpu, timeout_s=cfg.studio.image_timeout_s,
                            search=cfg.studio.library_search, min_free_gb=cfg.studio.image_min_free_vram_gb,
                            engine=cfg.studio.photo_model)  # fmt: skip
        t1 = time.monotonic()
        files = treat_assets(found, ad.theme, proj / "assets" / "el", log)
    if edits:
        files, up_clips = editor.apply_uploads(studio_dir(run_dir, sid), graph, files, proj)
        clips = {**clips, **up_clips}
    info = build_project(proj, graph, ad.theme, wt, audio, files, quote_text=quote_text, fps=cfg.video.fps,
                         depth3d=cfg.studio.depth == "3d", captions=cfg.studio.captions, clips=clips,
                         fonts={"caption": cfg.studio.caption_font, "number": cfg.studio.number_font}, transitions=cfg.studio.transitions,
                         motion=cfg.studio.motion)
    if edits:
        editor.apply_caption_style(proj, edits)
        editor.apply_transitions(proj, graph, edits)
        editor.apply_motion(proj, graph, edits)
        editor.apply_filters(proj, graph, edits)
        editor.apply_overlays(proj, edits)
        editor.apply_mograph(proj, edits, info["duration"])
        if doodle:
            editor.apply_doodle_motion(proj, graph)
    missing = [f"{n['key']}/{n['variant']}" for n in needed if (n["key"], library.vkey(n["variant"], n["query"])) not in found]
    if missing:
        log.warning("%s: %d asset(s) failed and render as placeholders: %s", sid, len(missing), ", ".join(missing))
    return info | {"assets": len(needed), "placeholders": missing, "assets_s": round(t1 - t0, 1), "build_s": round(time.monotonic() - t1, 1)}


def motion_clips(cfg: Config, graph: SceneGraph, photos: dict, proj: Path, work: Path, log) -> dict:
    """studio.video_ai: wan -> every scene render (photo layer) becomes a moving clip, copied into the project.
    Returns {(key, vkey): {"file": name in assets/el, "seconds": clip length}}; {} (stills) if Wan can't run."""
    from pipeline.studio_render import animate_photos, photo_uses

    if cfg.studio.video_ai != "wan" or cfg.studio.photo_model != "qwen":
        return {}
    uses = {k: v for k, v in photo_uses(graph.scenes).items() if k in photos}
    queries = {(ly.consistency_key, library.vkey(ly.variant, ly.asset_query)): ly.asset_query for s in graph.scenes for ly in s.layers
               if ly.type == "photo" and ly.consistency_key and ly.asset_query}  # fmt: skip
    try:
        made = animate_photos(uses, photos, queries, work, log, steps=cfg.studio.motion_steps, min_rate=cfg.studio.motion_min_rate,
                              min_free_gb=cfg.studio.motion_min_free_vram_gb)  # fmt: skip
    except Exception as e:  # GPU busy or Wan failed: the scenes stay still, the short still renders
        log.warning("motion: Wan 2.2 could not run (%s); scenes stay still", str(e).splitlines()[0][:200])
        return {}
    dest = proj / "assets" / "el"
    out = {}
    for k, c in made.items():
        name = f"{k[0]}__{library.slug(k[1])}.mp4"
        shutil.copy2(c["path"], dest / name)
        out[k] = {"file": name, "seconds": c["seconds"]}
    log.info("motion: %d of %d scene render(s) move", len(out), len(uses))
    return out


def picture_prompts(cfg: Config, run_dir: Path, sid: str, graph: SceneGraph, needed: list[dict], log) -> dict[str, str]:
    """S2b (owner 2026-11-14: "let Claude decide the prompt for the images by analysing the script"): Claude reads the
    whole script and, for every full-screen scene picture, its scenes (spoken line, headline, labels) and writes the exact
    image prompt. Cached in studio/<sid>/image_prompts.json by picture id + brief: only new pictures cost a call.
    Returns {"key/vkey": prompt}; pictures without one fall back to the storyboard brief."""
    from pipeline.runner import read_model
    from pipeline.schemas import Scripts
    from pipeline.schemas.studio import PicturePromptSet
    from pipeline.studio import _ANALOGY, _llm_dir

    photos = [n for n in needed if n["kind"] == "photo"]
    if not photos:
        return {}
    f = studio_dir(run_dir, sid) / "image_prompts.json"
    cache = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
    pid = lambda n: f"{n['key']}/{library.vkey(n['variant'], n['query'])}"  # noqa: E731
    todo = [n for n in photos if cache.get(pid(n), {}).get("brief") != n["query"]]
    if todo:
        script = next(s for s in read_model(run_dir / "scripts.json", Scripts).scripts if s.short_id == sid)
        full = " ".join([script.hook, *script.body, script.payoff])
        lines = [f"SCRIPT (the whole voiceover):{chr(10)}{full}{chr(10)}", "PICTURES:"]
        for n in todo:
            scenes = [s for s in graph.scenes if any(ly.type == "photo" and ly.consistency_key == n["key"] and ly.asset_query == n["query"]
                                                     for ly in s.layers)]  # fmt: skip
            lines.append(f"- id {pid(n)!r}; storyboard brief: {n['query']}")
            for s in scenes:
                head = next((ly.text for ly in s.layers if ly.type == "text" and ly.text), "")
                labels = [ly.label for ly in s.layers if ly.label]
                lines.append(f"    scene {s.scene}: spoken: {s.voice!r}; headline: {head!r}; labels: {labels}")
        user = chr(10).join(lines)
        with _llm_dir(studio_dir(run_dir, sid) / "llm" / "image_prompts"):
            for attempt in range(2):
                res = llm.complete("image_prompts.md", user, PicturePromptSet, engine=llm.engine_for(cfg, "picture"), config=cfg)
                got = {x.id: x.prompt.strip() for x in res.prompts if x.prompt.strip()}
                problems = [f"{i}: missing" for i in (pid(n) for n in todo) if i not in got]
                problems += [f"{i}: pictures the analogy ({m.group(0)!r}); show the real subject" for i, t in got.items() if (m := _ANALOGY.search(t))]
                problems += [f"{i}: names an exclusion ('no ...'); name only what is visible" for i, t in got.items() if re.search(r"\b(no|without)\s", t, re.I)]
                if not problems:
                    break
                user += chr(10) * 2 + "YOUR PREVIOUS ANSWER HAD PROBLEMS, fix every one:" + chr(10) + chr(10).join(f"- {x}" for x in problems)
        for n in todo:
            if pid(n) in got:
                cache[pid(n)] = {"brief": n["query"], "prompt": got[pid(n)]}
        f.write_text(json.dumps(cache, indent=1), encoding="utf-8")
        log.info("%s: Claude wrote %d picture prompt(s) from the script (%d problem(s) left)", sid, len(got), len(problems))
    return {pid(n): cache[pid(n)]["prompt"] for n in photos if pid(n) in cache}


MARKED = re.compile(r"\b(roulette|clocks?|watch face|dice|playing cards?|cards?|dials?|gauges?|speedometer|scoreboards?|calendars?|"
                    r"chips?|tokens?|banknotes?|coins?|hands?)\b", re.I)


def stage_states(needed: list[dict]) -> None:
    """Stage style: an object whose states share one description (the hero: same `asset_query`, a new `variant` per
    beat) gets each state into its drawing brief (`draw`), so every state is drawn; drawings are briefed and cached by
    description, so before 2026-12-28 every state came out as the same picture."""
    from collections import defaultdict

    states = defaultdict(set)
    for n in needed:
        states[(n["key"], n["query"])].add(n["variant"] or "base")
    for n in needed:
        if len(states[(n["key"], n["query"])]) > 1 and (n["variant"] or "base") != "base":
            n["draw"] = f"{n['query']}. Its state in this picture: {n['variant']}"


def route_marked(graph: SceneGraph, log, every_cutout: bool = False) -> SceneGraph:
    """Hybrid images: things that naturally carry numbers or markings, and hands, are drawn (Claude) instead of
    rendered (FLUX), which garbles the markings and deforms hands (S5 on s02: '134' on every roulette wheel).
    `every_cutout` (Qwen-Image): real things are full-screen `photo` layers and keyed cut-outs don't work (the key
    colour floods the scene), so any cut-out is drawn."""
    moved = []
    scenes = []
    for s in graph.scenes:
        layers = []
        for ly in s.layers:
            if ly.type == "cutout" and ly.asset_query and (every_cutout or MARKED.search(ly.asset_query)):
                ly = ly.model_copy(update={"type": "illustration"})
                moved.append(f"{s.scene}:{ly.id}")
            layers.append(ly)
        scenes.append(s.model_copy(update={"layers": layers}))
    if moved:
        log.info("hybrid: %d layer(s) with markings or hands are drawn instead of rendered: %s", len(moved), ", ".join(moved))
    return graph.model_copy(update={"scenes": scenes})


# ---------------------------------------------------------------- S5 review


def scene_frames(mp4: Path, graph: SceneGraph, out_dir: Path, width: int = 540) -> list[Path]:
    """One JPEG per scene, 70% into its beat (the entrance has landed, the next transition hasn't started)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob("sc*.jpg"):  # frames of an earlier, longer storyboard must not linger
        old.unlink()
    ffmpeg = find_exe("ffmpeg")
    frames = []
    for s in graph.scenes:
        f = out_dir / f"sc{s.scene:02d}.jpg"
        at = s.start + (s.end - s.start) * 0.7
        subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{at:.2f}", "-i", str(mp4), "-frames:v", "1",
                        "-vf", f"scale={width}:-2", "-q:v", "3", str(f)], check=False)  # fmt: skip
        if f.exists():
            frames.append(f)
    return frames


def review_input(graph: SceneGraph, frames: list[Path]) -> str:
    scenes = [s.model_dump(exclude_none=True) for s in graph.scenes]
    return (f"Metaphor: {graph.metaphor}\n\nThe {len(frames)} images that follow are the frames of scenes "
            f"{', '.join(f.stem[2:].lstrip('0') for f in frames)}, in that order.\n\nScene graph:\n{json.dumps(scenes, indent=1)}")  # fmt: skip


def focus_scenes(rv: ArtReview, min_score: int, focus: int = 0) -> set[int]:
    """The weak scenes to redo: all of them, or only the `focus` lowest-scoring ones (ties: earlier scene first)."""
    weak = sorted((sc.score, sc.scene) for sc in rv.scores if sc.score < min_score)
    return {n for _, n in (weak[:focus] if focus > 0 else weak)}


def apply_review(graph: SceneGraph, rv: ArtReview, min_score: int, ad: ArtDirection, wt: WordTimings, script: Script, log,
                 only: set[int] | None = None, stage: bool = False) -> tuple[SceneGraph, dict]:  # fmt: skip
    """Reject broken pictures and swap in the fixed scenes. A fix that breaks the storyboard rules more than the
    current graph does is dropped. `only`: redo just these scenes (the review loop's focus). Returns (new graph, what was done)."""
    from pipeline.studio import graph_problems

    done = {"rejected": [], "replaced": [], "dropped": []}
    by_n = {s.scene: s for s in graph.scenes}
    for sc in rv.scores:
        s = by_n.get(sc.scene)
        if not s or (only is not None and sc.scene not in only):
            continue
        for lid in sc.reject_assets:
            ly = next((x for x in s.layers if x.id == lid and x.asset_query and x.consistency_key), None)
            if ly:
                from pipeline.svgart import cache_path

                for kind, ps in ((k, p) for k in ("cutout", "illustration") for p in ("2d", "3d")):
                    drawn = cache_path(ly.asset_query, kind, ps)
                    if drawn.exists():
                        drawn.unlink()
                        done["rejected"].append(f"scene {sc.scene} {lid}: drawing {drawn.name}")
            e = library.find(ly.consistency_key, ly.variant, ly.asset_query) if ly else None
            if e:
                library.reject(e["file"], "; ".join(sc.problems) or "S5 review")
                done["rejected"].append(f"scene {sc.scene} {lid}: {e['file']}")
    weak = {sc.scene for sc in rv.scores if sc.score < min_score}
    if only is not None:
        weak &= only
    new = graph
    for fx in rv.fixes:
        old = by_n.get(fx.scene)
        if fx.scene not in weak or not old:
            continue
        fx = fx.model_copy(update={"start": old.start, "end": old.end, "voice": old.voice})
        trial = new.model_copy(update={"scenes": [fx if s.scene == fx.scene else s for s in new.scenes]})
        before, after = graph_problems(new, ad, wt, script, stage=stage), graph_problems(trial, ad, wt, script, stage=stage)
        if len(after) > len(before):
            done["dropped"].append(f"scene {fx.scene}: the fix breaks rules ({'; '.join(e for e in after if e not in before)[:200]})")
            continue
        new = trial
        done["replaced"].append(fx.scene)
    log.info("S5: rejected %d picture(s), replaced scenes %s, dropped %d fix(es)", len(done["rejected"]), done["replaced"], len(done["dropped"]))
    return new, done


def review_loop(cfg: Config, run_dir: Path, sid: str, mp4: Path, rebuild_and_render, log) -> dict:
    """S5. `rebuild_and_render(graph)` rebuilds the project from a graph and renders it, returning the new mp4 path."""
    from pipeline.runner import read_model
    from pipeline.schemas import Scripts
    from pipeline.studio import _llm_dir
    from pipeline.studio_render import layout_brief

    sdir = studio_dir(run_dir, sid)
    from pipeline.studio import fix_timing

    ad = ArtDirection.model_validate_json((sdir / "art_direction.json").read_text(encoding="utf-8"))
    wt = read_model(run_dir / "audio" / f"{sid}.words.json", WordTimings)
    graph = fix_timing(SceneGraph.model_validate_json((sdir / "scene_graph.json").read_text(encoding="utf-8")), wt.duration_s)
    script = next(s for s in read_model(run_dir / "scripts.json", Scripts).scripts if s.short_id == sid)
    from pipeline.studio import mode_text

    variables = {"metaphor": graph.metaphor, "min_score": cfg.studio.min_score, "transitions": ", ".join(ad.theme.transitions),
                 "relevance": mode_text(cfg, "review"),
                 "layouts": layout_brief(), "templates": ", ".join(_templates())}  # fmt: skip
    record = {"short_id": sid, "min_score": cfg.studio.min_score, "rounds": [], "cost_usd": 0.0}
    t_start = time.monotonic()
    for r in range(cfg.studio.review_rounds + 1):
        frames = scene_frames(mp4, graph, sdir / "review" / f"round{r}")
        t0 = time.monotonic()
        with _llm_dir(sdir / "llm" / f"review{r}") as calls:
            try:
                rv = llm.complete("art_review.md", review_input(graph, frames), ArtReview, engine=llm.engine_for(cfg, "photo"), config=cfg,
                                  variables=variables, images=frames)  # fmt: skip
            except llm.LLMError as e:
                if not record["rounds"]:
                    raise
                # a later round failed (e.g. the Claude login expired): keep what earlier rounds scored
                log.warning("S5 %s round %d failed (%s); keeping the best scored round", sid, r, str(e)[:200])
                shutil.copy2(mp4, sdir / "review" / f"round{r}.mp4")
                record["failed_round"] = r
                break
        cost = sum(c.cost_usd or 0 for c in calls)
        record["cost_usd"] += cost
        scores = {sc.scene: sc.score for sc in rv.scores}
        weak = sorted(n for n, v in scores.items() if v < cfg.studio.min_score)
        entry = {"round": r, "mp4": mp4.name, "scores": [sc.model_dump() for sc in rv.scores], "summary": rv.summary, "weak": weak,
                 "mean": round(sum(scores.values()) / max(1, len(scores)), 2), "review_s": round(time.monotonic() - t0, 1), "cost_usd": round(cost, 4),
                 "frames": [f.relative_to(sdir).as_posix() for f in frames]}  # fmt: skip
        log.info("S5 %s round %d: mean %.2f, weak scenes %s: %s", sid, r, entry["mean"], weak or "none", rv.summary)
        record["rounds"].append(entry)
        (sdir / f"scene_graph.round{r}.json").write_text(graph.model_dump_json(indent=2), encoding="utf-8")
        shutil.copy2(mp4, sdir / "review" / f"round{r}.mp4")  # every reviewed version is kept: the best one wins at the end
        if not weak or r == cfg.studio.review_rounds:
            break
        if r > 0:  # stop when the last fix round did not really help: more rounds cost ~8 min each
            prev_best = max(e["mean"] for e in record["rounds"][:-1])
            if entry["mean"] < prev_best + cfg.studio.review_min_gain:
                log.info("S5 %s: round %d mean %.2f vs best %.2f (gain < %.2f); stopping the fix rounds", sid, r, entry["mean"], prev_best,
                         cfg.studio.review_min_gain)  # fmt: skip
                record["stopped"] = f"round {r}: gain below {cfg.studio.review_min_gain}"
                break
        only = focus_scenes(rv, cfg.studio.min_score, cfg.studio.review_focus) if r > 0 else None
        if only is not None:
            log.info("S5 %s: round %d redoes only the %d lowest scene(s) %s", sid, r + 1, len(only), sorted(only))
        graph, done = apply_review(graph, rv, cfg.studio.min_score, ad, wt, script, log, only=only, stage=cfg.studio.motion == "stage")
        entry["applied"] = done
        if not done["replaced"] and not done["rejected"]:
            break  # nothing actionable: re-rendering would give the same frames
        (sdir / "scene_graph.json").write_text(graph.model_dump_json(indent=2), encoding="utf-8")
        t1 = time.monotonic()
        mp4 = rebuild_and_render(graph)
        entry["rebuild_render_s"] = round(time.monotonic() - t1, 1)
    best = max(record["rounds"], key=lambda e: (e["mean"], e["round"]))
    record["kept_round"] = best["round"]
    if best is not record["rounds"][-1]:  # a later round scored worse: put the best version back
        shutil.copy2(sdir / "review" / f"round{best['round']}.mp4", mp4)
        shutil.copy2(sdir / f"scene_graph.round{best['round']}.json", sdir / "scene_graph.json")
        log.info("S5 %s: round %d scored best (%.2f); keeping that version", sid, best["round"], best["mean"])
    record["seconds"] = round(time.monotonic() - t_start, 1)
    record["cost_usd"] = round(record["cost_usd"], 4)
    (sdir / "review.json").write_text(json.dumps(record, indent=1), encoding="utf-8")
    return record


def _templates() -> list[str]:
    from pipeline.studio_render import LAYOUTS

    return list(LAYOUTS)
