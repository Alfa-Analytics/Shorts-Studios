# Podcast → original shorts pipeline

One YouTube interview in, 9:16 MP4 shorts out. Native Windows (no WSL), Python 3.12 (python.org, signed) via uv,
Node 22 for HyperFrames. Claude (headless `claude -p`) is the default LLM. Owner 2026-11-24: the app's Models tab can give
each part (analyze, script, design, drawing, picture, photo: `llm.<part>_engine`) an LM Studio model (`local:<id>`, via
`runs_app/app_settings.json`); the pipeline never loads or unloads LM Studio models, a job refuses to start if one is not loaded.

## Stage contract

Nine stages in `pipeline/stages/`, registered in `pipeline/stages/__init__.py`. Each stage:

- reads ONE JSON input and writes ONE JSON output under `runs/<video_id>/`, both with a pydantic schema in
  `pipeline/schemas/` (`extra="forbid"`). A few stages also read side files; they are declared in
  `extra_inputs` so they are part of the cache key.
- is cached by an input hash (input bytes + `extra_inputs` + the `config_keys` it declares + its prompt files
  + `files` such as the voice sample). Unchanged hash → skipped. `--force` ignores the cache. After changing a
  stage's code in a way that changes its output, bump its `version`.
- fails with a `PipelineError(ErrorCode, message, stage=..., record=...)`, never a bare exception.

| id | stage | in → out | notes |
|---|---|---|---|
| 01 | ingest | request.json → meta.json | yt-dlp in-process; deno for YouTube JS; cookies optional |
| 02 | transcribe | meta.json → transcript.json (+ .txt) | faster-whisper in `workers/asr` (GPU 1, no speakers/word times), or YouTube captions |
| 03 | analyze | transcript.json → analysis.json | ONE Claude call: moments + picks; quotes verified against the transcript |
| 04 | select | analysis.json → selection.json | validates picks, fills gaps by score |
| 05 | script | selection.json → scripts.json (+ themes/) | ONE Claude call: scripts, metaphor, scenes, themes; lint + repair |
| 06 | voice | scripts.json → assets.json | Qwen3-TTS "Aiden" in `workers/qwen_tts` via `pipeline/tts.py` (GPU 1), ffmpeg master, faster-whisper + wav2vec2 word timings |
| 07 | compose | assets.json → compose.json | one HyperFrames project per short in `runs/<id>/compose/<sid>/`; studio: S1-S4 |
| 08 | render | compose.json → render.json | `hyperframes render`, ffprobe checks, contact sheet; studio: S5 review loop |
| 09 | publish | render.json → out/manifest.json | README.md + .srt per short; nothing is uploaded |

`runs/<id>/review.html` is rewritten after every run that reaches stage 08 (`pipeline/review.py`).

## Run / resume

```powershell
uv run python -m pipeline doctor                      # check everything first
uv run python -m pipeline run --url <youtube_url>     # full run (resumes; cached stages skip)
uv run python -m pipeline run --video <id> --stage 05 # one stage
uv run python -m pipeline run --video <id> --from-stage 05
uv run python -m pipeline run --video <id> --from-stage 05 --only s02   # one short through 05-08
uv run python -m pipeline review --video <id>
uv run pytest                                          # must pass before calling a stage done
```

No GNU make on this PC: `.\make.ps1 <target>` mirrors the Makefile.

## Where things live

- **All tunables:** `config.yaml` (validated by `pipeline/config.py`; unknown keys are errors).
- **Prompts:** `pipeline/prompts/*.md` (`analyze.md`, `script.md`); `{{var}}` placeholders are filled by the stage,
  and `pipeline/llm.py` appends the JSON schema. All LLM calls go through `llm.complete()`; prompts, inputs and
  replies are saved in `runs/<id>/llm/<stage>/`.
- **Script rules:** `pipeline/scriptlint.py` (sentence length, word budget, banned phrases, quote rules, originality).
- **Look (collage style, the default):** every short gets a `theme.json` (palette, texture, motif, photo treatment,
  fonts, transitions), designed by Claude at stage 05 when `theme.mode: auto` and checked by `pipeline/theme.py`
  (WCAG AA contrast, muted harmony, clichés, episode family), else a preset from `themes/presets/`. Scene templates in
  `compositions/templates/collage/` (hero, compare, multiply, diagram, grid, hand, number, quote) and the transitions in
  `pipeline/collage.py` read ONLY CSS variables: never write a colour, font or texture file into a template
  (`tests/test_collage.py` enforces it). Fonts: only the 8 OFL families in `assets/fonts/`. One metaphor per short,
  one scene per sentence, never the same template three scenes in a row. `video.template: kinetic` is the older v1 look.
  Load the `/hyperframes` skill before writing HyperFrames code; do not guess its API.
- **GPU workers:** `workers/asr` (faster-whisper + torchaudio wav2vec2 aligner, torch 2.6 cu126: SAC blocks torch 2.8 since
  2026-11-23), `workers/qwen_tts` (Qwen3-TTS CustomVoice, the narrator since 2026-11-23, torch 2.6), `workers/tts` (chatterbox, torch 2.6 cu126, fallback voice),
  `workers/image` (diffusers FLUX + BiRefNet + CLIP, torch 2.8 cu126) and `workers/qwen` (Qwen-Image Q6_K GGUF +
  chroma-key cut-outs + CLIP, NO torchvision: Smart App Control blocks torchvision's _C.pyd since 2026-11-13) are separate uv projects run as subprocesses with `CUDA_VISIBLE_DEVICES` (`pipeline/gpu.py`). They pin
  incompatible torch/numpy, so never merge them into the main env.
- **Secrets:** `.env` (HF_TOKEN, optional CLAUDE_CODE_OAUTH_TOKEN / PEXELS_API_KEY). Never print or commit it.

## The studio (`video.template: studio`, the default)

Owner spec (2026-11-12): the only input is a YouTube URL; every short is designed and animated from scratch from
its own content. Nothing visual may be hard-coded or pre-made for a topic, and examples in specs are never copied
into code, presets or tests. With `video.template: studio`, stage 05 writes the script only (kinetic visual beats,
no theme); stage 07 runs S1-S4 per short (`pipeline/studio_run.py`), stage 08 renders and runs S5.

- **Owner feedback 2026-11-13:** pictures must match the words → `studio.visuals: literal` (default; mode text in
  `prompts/studio_literal.md`, the old look in `studio_metaphor.md`), `studio.depth: 3d` (CSS 3D stage: layers at z
  depths in `.zw`, camera dolly+turn, objects fly in from depth), `studio.captions: kinetic3d`
  (`compositions/templates/studio/captions.html`). Test ONE short at a time until the owner approves the look.
  Pictures are keyed by state AND description (`library.vkey`). No recognisable real landmarks (domed official
  buildings are flagged).
- **Images (`studio.images: hybrid`, default):** real physical things = 3D renders by `studio.photo_model` (`qwen`:
  Qwen-Image, Apache-2.0, owner approved the ~33.7 GB download 2026-11-13; `flux`: FLUX.1 schnell); maps, numbers,
  timelines, labels, anything with markings, and hands = Claude SVG drawings (`pipeline/svgart.py`, cropped to content).
  If the photo worker can't run, those pictures are drawn by Claude instead. Themes are dynamic per short
  (`theme.validate_dynamic`, `rotate_accent`); every cut is a 3D camera move (`studio_render.camera_in/out`).
- **S1 art direction** (`pipeline/studio.py`, `prompts/art_direction.md`): 3 scored candidate worlds, the pick,
  and theme.json. Checked by `pipeline/theme.py`; recent metaphors in `assets/library/metaphor_history.json`.
  `theme.mode: auto-with-bias:<words>` leans the mood.
- **S2 storyboard** (`prompts/storyboard.md`): scene_graph.json, 2-5 s beats on the real word timings, each scene
  <= 5 layers (texture, motif, cutout, illustration, svg, text, clip). Checked by `studio.graph_problems` (incl. "a
  hand is never its own cut-out"). S1+S2 are cached in `runs/<id>/studio/<sid>/inputs.json` by their inputs: a
  stage-07 re-run never re-pays Claude unless the script, word timings, prompts or layouts changed.
- **S3 assets** (`pipeline/library.py`, `pipeline/studio_render.make_assets`, `workers/image/`): per consistency key
  the first variant is the ANCHOR: reused if the library has the same description (exact) or the same meaning (CLIP
  ViT-L/14, `workers/image/embed.py`: text cos >= 0.95 and image cos >= 0.22), else generated with FLUX.1 schnell FP8
  (Apache-2.0) + BiRefNet (MIT). The key's other variants reuse the anchor (same description) or are made FROM it
  with img2img at strength 0.92 (`generate.from_image`), so a recurring object stays the same object. Library files are
  neutral; treatment (`workers/image/treat.py`: tone stretch, mono_accent keeps <= 8% of the object in the theme's
  accent) + paper edge are per theme at render time. S5-rejected pictures are flagged in library.json and never reused.
  Never FLUX.1-dev or Kontext-dev. Never real people's likenesses, logos or brand marks. Tell the owner before any
  download > 20 GB (Qwen-Image-Edit ~58 GB BF16 / ~30 GB FP8, Wan 2.2 TI2V-5B ~34 GB: both await the owner's OK).
- **S4 compositor** (`pipeline/studio_render.py`, `pipeline/motion.py`, `compositions/templates/studio/`): layouts per
  template, named motion presets, transitions from `pipeline/collage.py`; only CSS variables from the theme.
- **S5 art director** (`studio_run.review_loop`, `prompts/art_review.md`): after the first render Claude sees one frame
  per scene (images via `llm.complete(images=...)`, stream-json, no tools), scores 1-5, rejects broken pictures and
  rewrites scenes under `studio.min_score`; fixes that break storyboard rules are dropped. Max `studio.review_rounds`
  rebuild+render rounds, then a final score. `runs/<id>/studio/<sid>/review.json` + `review/round<N>/`. Stage 08 has
  `rehash_after=True` because S5 edits the project it renders.
- Pages: `studio-review` (storyboard vs render), `studio-demo` (Phase C: one object's variants + 3 themes),
  `studio-variety --videos a,b` (Phase D: all shorts side by side + `studio/<sid>/review.html` S5 before/after).
- Standalone commands (debugging one short): `python -m pipeline studio --video <id> --short s01` (S1+S2),
  `python -m pipeline studio-render --video <id> --short s01 [--scenes 3] [--placeholders]` (S3+S4+render).
- Phase E (style LoRA) needs 20-40 images the owner has rights to; Phase G (Wan 2.2 / Blender) needs the owner's OK.

## Originality rule (mode: original, the default)

We never re-upload the podcast's footage or audio. Each short is our own script, in our own words and voice,
inspired by one idea from the episode. A script may quote at most ONE short verbatim line (≤ 15 words), attributed
in the sentence. Contested claims are attributed to the guest, never stated as fact. Stage 05 enforces this
(5-word overlap with the transcript ≤ 15%), and the review report flags violations. Clip mode (`mode: clip`,
footage we own) is not built.

**Exception, owner decision 2026-11-20 (risk explained and accepted):** one still frame of the guest from the
episode's own video may appear as a real portrait (`house.speaker_photo`, `pipeline/speaker.py`): ~8 one-second HD
video pieces inside the short's moment, Claude picks the frame that shows the guest best and marks the face, ffmpeg
crops it. Shown round in quote scenes by that person (and, in new designs, where the guest is introduced). Never an
AI-generated likeness of a real person; never moving footage or the podcast's audio.

## Rules for working here

- **Test a stage before moving on:** build it, add tests (mocked LLM and GPU; tests never call real Claude),
  run it for real on one video, look at the output, then go to the next stage.
- When the owner gives feedback on a short, change the prompt, template or config (not one-off output files),
  re-run just that short with `--only`, and show before/after in the review report.
- Phase 2 (n8n + Google Sheet + job server) is NOT to be built until the owner says "start Phase 2".
- Ask before adding a paid service or any new tool.
- This PC is shared: check free VRAM before GPU work (stages do this), never stop LM Studio / llama-server /
  Docker, and don't change Smart App Control (it blocks some unsigned DLLs; see README "Windows notes").
