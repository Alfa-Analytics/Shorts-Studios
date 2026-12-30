"""Stage registry. A stage with fn=None is declared but not built yet.

Stages are built (and tested with a real run) one at a time; each module sets its fn here.
"""

from __future__ import annotations

from pipeline.runner import Stage
from pipeline.schemas import Analysis, Assets, Compose, Manifest, Meta, Render, Scripts, Selection, Transcript
from pipeline.stages import analyze, compose, ingest, publish, render, script, select, transcribe, voice

STAGES: list[Stage] = [
    Stage("01", "ingest", "request.json", "meta.json", Meta, config_keys=("mode", "ingest"), fn=ingest.run,
          extra_inputs=("project.json", "sources/*", "owner_notes.txt"), prompts=("project_pictures.md", "lesson_notes.md")),  # a project short reads its documents; a lesson gets Claude's notes
    Stage("02", "transcribe", "meta.json", "transcript.json", Transcript, config_keys=("transcribe",), fn=transcribe.run, version="2"),
    Stage(
        "03", "analyze", "transcript.json", "analysis.json", Analysis,
        # only what the Claude call depends on: changing stage-04 scoring must not re-run (and re-pay) it
        config_keys=("llm.analyze_engine", "llm.fallback", "llm.claude.model", "select.shorts_per_video", "select.min_seconds",
                     "select.max_seconds", "select.candidates", "select.exclude_chapters", "select.min_quote_match",
                     "select.context_seconds"),
        prompts=("analyze.md", "project_brief.md", "lesson_brief.md", "news_brief.md"), fn=analyze.run, extra_inputs=("owner_notes.txt", "project.json"),
    ),  # fmt: skip
    Stage("04", "select", "analysis.json", "selection.json", Selection, config_keys=("select",), fn=select.run),
    Stage(
        "05", "script", "selection.json", "scripts.json", Scripts,
        config_keys=("mode", "llm.script_engine", "llm.fallback", "llm.claude.model", "script", "select.min_seconds", "select.max_seconds",
                     "video.template", "theme"),
        prompts=("script.md", "project_script.md", "lesson_script.md", "news_script.md", "hook_guide.md", "visuals_collage.md", "visuals_kinetic.md", "theme_design.md"), fn=script.run, version="3", per_short=True,  # 3: hook_options
        extra_inputs=("owner_notes.txt", "project.json"),
    ),  # fmt: skip
    Stage("06", "voice", "scripts.json", "assets.json", Assets, config_keys=("voice", "assets", "select.max_seconds", "transcribe.model"), files=("voice.sample",), fn=voice.run, per_short=True,
          version="5"),  # 2: a piece with a laugh / stray sound is spoken again; 3: up to 3 retries, then silenced;
                         # 5: heteronym watch_words flagged "please listen" (pronounce.watch);
                          # 4: a word said wrong is spoken again too (pipeline/pronounce.py), said_wrong in assets
    Stage("07", "compose", "assets.json", "compose.json", Compose, config_keys=("video", "studio", "theme", "house", "llm.claude.model"),
          extra_inputs=("scripts.json", "selection.json", "audio/*.words.json", "design_choice.json", "project.json"),  # project.json: its pictures choice
          prompts=("art_direction.md", "theme_design.md", "storyboard.md", "image_cutout.md", "image_illustration.md", "studio_literal.md",
                   "studio_metaphor.md", "studio_images_claude.md", "studio_images_hybrid.md",
                   "svg_asset.md", "image_cutout_qwen.md", "studio_images_scenes.md", "image_photo_qwen.md", "image_prompts.md", "image_photo_qwen_3d.md", "svg_asset_3d.md",
                   "house_plan.md", "house_art.md", "house_picture.md"),
          repo_inputs=("compositions/templates/**/*.html", "pipeline/collage.py", "pipeline/motifs.py", "pipeline/theme.py", "pipeline/motion.py",
                       "pipeline/studio.py", "pipeline/studio_render.py", "pipeline/studio_run.py", "pipeline/captionsync.py", "workers/image/*.py", "workers/qwen/*.py"),
          fn=compose.run, version="5", per_short=True),
    # studio: S5 (art-director review) runs here after the first render and may rebuild weak scenes -> cache on the result
    Stage("08", "render", "compose.json", "render.json", Render, config_keys=("video", "studio", "select.max_seconds"),
          extra_inputs=("compose/*/index.html", "compose/*/compositions/*.html", "compose/*/assets/voice.wav"), prompts=("art_review.md", "studio_literal.md", "studio_metaphor.md", "studio_images_scenes.md"),
          fn=render.run, per_short=True, rehash_after=True),
    Stage("09", "publish", "render.json", "out/manifest.json", Manifest, extra_inputs=("scripts.json", "selection.json", "audio/*.words.json"), fn=publish.run),
]

BY_ID = {s.id: s for s in STAGES}
