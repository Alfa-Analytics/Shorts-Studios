# Podcast → original shorts pipeline

One YouTube interview in, 9:16 MP4 shorts out. Native Windows (no WSL), Python 3.12 (python.org, signed) via uv,
Node 22 for HyperFrames. Claude (headless `claude -p`) is the default LLM. Owner 2026-11-24: the app's Models tab can give
each part (analyze, script, design, drawing, picture, photo: `llm.<part>_engine`) an LM Studio model (`local:<id>`, via
`runs_app/app_settings.json`). OWNER 2026-12-07 ("add qwen4 ... that should turn it on"; "when qwen is using don't use qwen
image ... don't run them at the same time"): a picked LM Studio model is LOADED when a call needs it (`pipeline/lmturn.py`,
`lms load -c llm.local.context_length --ttl`), and it never shares the GPUs with a GPU worker: `gpu.run_worker` /
`require_vram` wait until no local call runs and the last ended `idle_grace_s` ago, then unload the models THE APP loaded
(never one the owner loaded by hand); a call waits while a worker runs. State shared across processes in
`runs_app/lmstudio_turn.json`; the process unloads its models at exit. qwen/qwen4-35b-a3b: loads in ~30 s, ~12 GB on each
card at 64K (tested 2026-12-07). `llm.local.auto_load: false` = the old rule (owner loads it by hand). Tests: `tests/test_models.py`.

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
| 06 | voice | scripts.json → assets.json | Qwen3-TTS "Aiden" in `workers/qwen_tts` via `pipeline/tts.py` (GPU 1), ffmpeg master, faster-whisper + wav2vec2 word timings; `voice.say_as` (OWNER 2026-12-08) = how the voice SAYS a word (n8n → "N eight N", Fivetran → "Five-tran"), and $50K is said "50 thousand dollars" (`tts.spoken_form`); captions keep the script's spelling; OWNER 2026-12-09 "check the voice if it's pronouncing things right": `pipeline/pronounce.py` compares every script word with the raw letters wav2vec2 hears (asr.json `ctc`, no dictionary): a piece with a word said wrong is spoken again (RETRY_SEEDS), one still wrong -> assets `said_wrong` + "Voice check, please listen to" on the video in Videos; OWNER 2026-12-24 ("live video" said wrong; "add a check in the pipeline for such errors"): the letter check is blind to heteronyms (same spelling, two sounds), so `pronounce.watch` flags any `voice.watch_words` (live, read, lead, tear, bass, wound, bow) present in a script into `said_wrong` as "please listen", unless that word is pinned in `say_as` (then trusted) — not re-spoken (a new take sounds the same). "live" is NOT pinned: the plain word reads as natural /laɪv/ (a "lyve" respelling made a clipped "LYV", rejected); it stays in watch_words so every short with "live" is flagged to listen |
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
uv run python -m pytest                                # must pass before calling a stage done (SAC blocks the pytest.exe launcher since 2026-12-28)
```

No GNU make on this PC: `.\make.ps1 <target>` mirrors the Makefile.

## Where things live

- **All tunables:** `config.yaml` (validated by `pipeline/config.py`; unknown keys are errors).
- **Prompts:** `pipeline/prompts/*.md` (`analyze.md`, `script.md`); `{{var}}` placeholders are filled by the stage,
  and `pipeline/llm.py` appends the JSON schema. All LLM calls go through `llm.complete()`; prompts, inputs and
  replies are saved in `runs/<id>/llm/<stage>/`.
- **Script rules:** `pipeline/scriptlint.py` (sentence length, word budget, banned phrases, quote rules, originality).
- **Hooks (OWNER 2026-12-30, "use this Jakeschincariol/youtube-agent-skill"):** `pipeline/hooks.py` + `prompts/hook_guide.md`
  (`{{hook_guide}}` in script / lesson / news / project prompts): the repo's 21 formulas (MIT, `assets/hooks/`, licence kept) guide
  stage 05, which writes FIVE hooks per short on five different formulas; saved in the run's `hooks.json` (scripts.json keeps
  `hook_options` <= 3, so an app server with older code still reads it). The script check shows them as cards (formula, score,
  what to improve); a click puts one in the opening. The score is the repo's word counter: a hint only, never picks by itself
  (its author: hardly tells a hit from a miss). Tests: `tests/test_hooks.py`.
- **Humanizer (OWNER 2026-12-30, "for the videos linkedin posts and everything ... hooks and shorts you can use this"):** `pipeline/humanize.py`
  + `prompts/humanize_guide.md` = blader/humanizer v5.0.2 (MIT, `assets/humanizer/`; also the `/humanizer` skill) shortened + the owner's
  workflow (draft, humanize, check every fact, final text only). The guide stands inside all 8 prompts that write for viewers
  (`humanize.PROMPTS`) between markers: edit the guide, then `python -m pipeline.humanize`. `humanize.tells` = the few phrases checked in
  code (script lint + post check -> the normal one repair call). Copy I write for the owner by hand follows it too. Tests: `tests/test_humanize.py`.
- **Look (collage style, the default):** every short gets a `theme.json` (palette, texture, motif, photo treatment,
  fonts, transitions), designed by Claude at stage 05 when `theme.mode: auto` and checked by `pipeline/theme.py`
  (WCAG AA contrast, muted harmony, clichés, episode family), else a preset from `themes/presets/`. Scene templates in
  `compositions/templates/collage/` (hero, compare, multiply, diagram, grid, hand, number, quote) and the transitions in
  `pipeline/collage.py` read ONLY CSS variables: never write a colour, font or texture file into a template
  (`tests/test_collage.py` enforces it). Fonts: only the 8 OFL families in `assets/fonts/`. One metaphor per short,
  one scene per sentence, never the same template three scenes in a row. `video.template: kinetic` is the older v1 look.
  Load the `/hyperframes` skill before writing HyperFrames code; do not guess its API.
- **GPU workers:** `workers/asr` (faster-whisper + torchaudio wav2vec2 aligner, torch 2.6: SAC blocks torch 2.8 since
  2026-11-23), `workers/qwen_tts` (Qwen3-TTS CustomVoice, the narrator since 2026-11-23, torch 2.6), `workers/tts` (chatterbox, torch 2.6, fallback voice),
  **all from the cu124 index since 2026-12-28** (asr, qwen_tts, qwen, tts, camera): on 2026-12-27 SAC started blocking the cu126
  build's torch_cuda.dll (WinError 4551, Code Integrity event 3077); the cu124 build loads. Never switch them back to cu126.
  `workers/asr` pins ctranslate2 4.6.2 (+ setuptools 80.9.0 for its pkg_resources): it bundles cuDNN 9.1 = torch cu124's;
  4.6.3+ bundle cuDNN 9.10, which kills the align step ("Could not load symbol cudnnGetLibConfig", exit 127),
  `workers/image` (diffusers FLUX + BiRefNet + CLIP, torch 2.8 cu126) and `workers/qwen` (Qwen-Image Q6_K GGUF +
  chroma-key cut-outs + CLIP, NO torchvision: Smart App Control blocks torchvision's _C.pyd since 2026-11-13) are separate uv projects run as subprocesses with `CUDA_VISIBLE_DEVICES` (`pipeline/gpu.py`). They pin
  incompatible torch/numpy, so never merge them into the main env.
  `workers/camera` (OWNER 2026-12-11, "install these just in case", for a future "explain it myself" mode with the
  owner's own recordings): Robust Video Matting (GPL-3.0, own use; TorchScript model in `workers/camera/models/`, sha256
  pinned in `download.py`, no torchvision), `matte.py <in> <out.webm>` = the speaker cut out with an alpha channel (VP9),
  ~25 frames/s on one 3090. DeepFilterNet is NOT installed: no Python 3.12 Windows wheel, building it is blocked by
  Smart App Control, and its ready-made Windows .exe was not run (unsigned download).
- **Secrets:** `.env` (HF_TOKEN, optional CLAUDE_CODE_OAUTH_TOKEN / PEXELS_API_KEY). Never print or commit it.
- **No page numbers, title strip or progress bar in ANY video (OWNER 2026-12-07, "I don't want the pagination titles"):**
  house `look.chrome` header (title + "03 / 09" counter) and progress are retired: `house.RETIRED_CHROME` makes
  `structure()` render them as none (old plans too, on any re-render or edit); the design prompts only offer none or
  frame. Already-finished videos keep theirs until they are re-rendered.
- **No captions at the bottom of a 9:16 video (OWNER 2026-12-17, "when i post them and on mobile it cuts the words"):**
  Instagram / YouTube Shorts cut a Reel's feed preview to 4:5 and lay their own caption + buttons over the bottom, so
  `house.root_css` renders a 9:16 short's `caption_position: bottom` (y 1640) at `low` (y 1300); the 4:5 LinkedIn frame
  keeps its bottom captions. Old videos keep theirs until rebuilt (`house.make(..., keep=True)`).
- **Keep or Discard before a video is final (OWNER 2026-12-07, "after the video is made it should ask us before saving it
  as a finalized product"):** an app job (make, re-make, edit, re-colour) copies the video to Downloads\Shorts only and
  records it in `runs_app/pending_final.json` (`app.deliver(ask=True)` / `hold`); the player shows "Not saved yet" with
  Keep -> its Desktop folder (`keep_video`; from there the gallery review + calendar pick it up; a LinkedIn short's
  auto-calendar, if switched on, runs only now) or Discard (`discard_video`: the Downloads copy is deleted, the run's
  files stay). `POST /api/final/keep|discard` (behind `publish.allowed`). The supervisor's own edits (`vedit`) still
  replace the Desktop file directly.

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
  Never FLUX.1-dev or Kontext-dev. Never real people's likenesses, logos or brand marks (EXCEPT the 3D style's `logo` / `window` objects, OWNER 2026-12-29, see below). Tell the owner before any
  download > 20 GB (Qwen-Image-Edit ~58 GB BF16 / ~30 GB FP8, Wan 2.2 TI2V-5B ~34 GB: both await the owner's OK).
- **S4 compositor** (`pipeline/studio_render.py`, `pipeline/motion.py`, `compositions/templates/studio/`): layouts per
  template, named motion presets, transitions from `pipeline/collage.py`; only CSS variables from the theme.
- **S5 art director** (`studio_run.review_loop`, `prompts/art_review.md`): after the first render Claude sees one frame
  per scene (images via `llm.complete(images=...)`, stream-json, no tools), scores 1-5, rejects broken pictures and
  rewrites scenes under `studio.min_score`; fixes that break storyboard rules are dropped. Max `studio.review_rounds`
  rebuild+render rounds, then a final score. `runs/<id>/studio/<sid>/review.json` + `review/round<N>/`. Stage 08 has
  `rehash_after=True` because S5 edits the project it renders.
- **Stage style (OWNER 2026-12-28, "align the graphics and motions similar to the video i have shown u"; opt-in,
  defaults unchanged):** `studio.motion: stage` + `studio.captions: top2` (`pipeline/stage.py`,
  `compositions/templates/studio/captions_top.html`, prompt add-on `prompts/studio_stage.md`). ONE stage that never
  cuts (ground + vignette + floor spot drawn once at the root, scenes transparent and overlapping by 0.36 s); a HERO
  cut-out (`stage.hero_key`: the recurring key) stays put at the bottom (same state = stays, new state = cross-fade,
  other hero = sink/rise), the panel above it flips on Y at each beat, cue-word layers (`at`) pop, one slow linear
  push over the whole short; captions: two lines at the top, words sharpen from blur, the previous line dims, one key
  word per line boxed with corner handles. No headline bar or object labels; `text` = an optional 1-3 word label.
  `graph_problems(stage=True)` (hero in >= 70% of scenes, no photo/motif). With stage the hybrid images use cut-outs,
  not `studio_images_scenes.md`. Tests: `tests/test_stage.py`.
- **3D stage (OWNER 2026-12-28, "we need every video to be dynamic not same ... use 100 percent of our capacity"; opt-in,
  defaults unchanged):** `studio.motion: stage3d` (`pipeline/stage3d.py`, `compositions/templates/stage3d/engine3d.js`,
  three.js 0.186.1 pinned in package.json, vendored into each project). Stage 07 `compose.build_stage3d`: (1) Claude designs
  the short's OWN world (`prompts/stage3d_world.md`, `World3D`: one of 8 sets, hero laptop|phone|monitor|server_rack|none,
  material, camera orbit|crane|flythrough|topdown|handheld, palette, fog, bloom, caption font, highlight box|pill|underline,
  sound pack, music key/tempo, 1-3 backdrop prompts + a texture); `world_problems` checks contrast, a saturated accent and the
  VARIETY GUARD against `assets/library/stage3d_history.json` (not the same set+hero as the last 3, not the last set or camera,
  accent hue >= 30 deg from the last 2); one repair, then `force_variety`. (2) Qwen-Image paints the backdrops (1664x928 plates,
  one per act, cross-faded) + texture on GPU 1 (`make_backdrops`, cached by prompt; any failure = the procedural set only).
  (3) Claude's per-word motion plan (`prompts/stage3d_plan.md`, `Plan3D`), checked by `plan_problems` (objects exist and are
  alive, no slot clash, <= 4 on screen, something moves every 1.5 s), one repair, `sanitize` drops what is still broken.
  (4) `build`: the scene moves by itself: the camera travels to a new spot at each section, the set reacts to the voice's
  loudness (`sfx.envelope`), film finish (bloom, grain, vignette, soft shadows); captions = `captions_top.html` + the world's
  highlight class. SOUND (OWNER 2026-12-30, "whooshing sound makes it
  too annoying", then "you yourself have to analyze where the sounds are required"; replaces the whooshes, risers, hits and
  thuds of 2026-12-28/29, never bring them back unasked): nothing sounds by itself; the motion plan picks the few moments that
  need a sound (`Plan3D.sounds`: click, type, success, fail, lock + why; <= 10, >= 1.2 s apart, each on something seen:
  `sound_problems`, trimmed by `sanitize`), synthesised in `pipeline/sfx.py`, plus a quiet music pad in the world's key with
  chord changes at sections, ducked under the voice (ffmpeg sidechain);
  `assets/mix.wav` is the audio, `voice.wav` stays for the caption check. Stage 08 `render.stage3d_review`: Claude scores one
  frame per section (`prompts/stage3d_review.md`, `Review3D`); a weak render is re-planned with the notes and rendered
  again (`stage3d.improve`, <= min(2, review_rounds) rounds). Debug one short: `python -m pipeline stage3d --video <id>`.
  Tests: `tests/test_stage3d.py`. COLOURS + READABILITY (OWNER 2026-12-29, "the colors ... fonts are not readable and
  sometimes not pleasant towards our eyes ... select the colors according to the users"): Claude picks the world's HUES,
  `pipeline/palette3d.py` sets lightness + saturation in OKLCH bands for phone viewers (`harmonize`, applied in
  `make_world` and again in `build`): a calm near-neutral ground, text contrast >= 7, a rich-not-neon accent (chroma <=
  0.15), accent2 moved into harmony (neighbour / triad / opposite), yellow-green moved to gold or green, warm hues lifted so
  orange never turns brown, section colours = small steps from the accent (`palette.sections`), soft `danger` / `safe`;
  text on a coloured thing is black or white by contrast (`inkOn` / `ink_on`); letters never bloom (text faces x0.86,
  threshold 0.9); Qwen backdrops dimmed toward the ground (`BD_TONE`); captions `legible`: full-strength text, weight
  800, a ground-colour halo, the previous line at 0.68, a ground scrim behind the caption band (`#scrim`, to y 600); caption
  fonts only Montserrat, Space Grotesk, DM Sans, Inter, Fraunces (mono / condensed / thin retired, old picks mapped).
  OBJECTS MADE FOR EACH SHORT + LAYOUTS (OWNER 2026-12-29, "all the design boxes ... look the same ... we have to be dynamic
  ... if i am talking about github u can use github images"; chose "Logos + real screens" and all three object kinds):
  `pipeline/objects3d.py`, four plan kinds besides the stock props: `shape` (Claude draws the object's OUTLINE as 1-6
  layered SVG paths, `prompts/stage3d_shapes.md`, schema `Shapes3D`, checked by `path_problem`, one repair; the engine
  extrudes it in the world's material with SVGLoader + ExtrudeGeometry; kept in `assets/library/shapes3d/` by description,
  so a later short reuses it free), `picture` (Qwen-Image paints it in the world's look, a plate, shown as a framed print),
  `logo` (the REAL mark of a product the script names, from npm `simple-icons` 16.36.0, CC0 data, the marks stay their
  owners'; brand colour on a light/dark badge it reads on, `logo_colours`; a brand not in the set = a plan problem, then a
  tile), `window` (a REAL screenshot of the product's public page in a browser window) and screen `show: "shot"` (the same
  on the hero's screen, scrolling; a phone hero gets a mobile shot). Screenshots: `pipeline/shot3d.cjs` (puppeteer-core +
  the HyperFrames Chrome), only https on a public host (`safe_url`: no IPs, no local / tailnet names, every DNS address
  public; the page itself blocks private-address requests), cookie banners hidden. Rule on real marks: only products and
  sites the script NAMES, never real people. Every section has a `layout` (stage, ring, conveyor, stack, wall, path, split:
  engine `layoutPos` + a set piece per layout, `placeDress`), never the same twice in a row; >= 3 made objects when the
  plan has >= 6; text panels <= a third (`plan_problems`). Order in `make_short`: world -> (Qwen backdrops || Claude plan)
  -> (outlines || Qwen pictures || screenshots, `make_all`) -> build. Anything missing becomes a labelled tile (a window: a
  card with its address), so the short always renders (`stage3d.attach`). History remembers each short's layouts + kinds
  and the plan prompt avoids them. npm stays on the `.npmrc` cooldown (`before=`). REALISM (OWNER 2026-12-29, option 2 of "add realism"): each world is lit by a real photographed place (8 Poly Haven HDRIs, CC0, `assets/env3d/`, `World3D.env` or `stage3d.env_for` from the set; brightness normalised and lamps capped at 5x the mean, turns slowly with the camera), objects get surfaces (`dress`: smudges on gloss / glass, plaster on clay, brushed metal made in code, concrete on set surfaces), GTAO contact shadows and a Bokeh lens focus on what the camera looks at (letters and glows left out of both: `syncLensCams`). Measured on GHactions01: render time unchanged (~95 s, renders were already on GPU 0 via HyperFrames' auto mode), GPU 0 peak 6.5 -> 7.7 GB, GPU 1 untouched, RAM unchanged. Motion blur not added (would make renders ~4-6 min). WHOLE, WELL-DRAWN OBJECTS (OWNER 2026-12-29, "some of the video objects are not well drawn and cut of u need to see them"): `objects3d.review_shapes` puts every new outline on one sheet, Claude looks (`prompts/stage3d_shape_review.md`) and the bad ones are redrawn once (library `seen`: looked at once); `extrude` stacks each layer on top of what it overlaps (thin details used to be buried) and draws a dark mark on a dark panel light; every object is kept whole inside the frame and under the captions (measured on screen in `renderAt`); stack / path show the newest object + the one before it, the conveyor three. `lottie-colorify` was looked at: it only recolours Lottie files, it does not make colour schemes; not added.
- **3D stage: simple background + colour roles (OWNER 2026-12-29, "better colors"; then, with a reference video on plain
  black: "we have to keep it simple so that it doesnst strains the eyes"; this replaces the moving sets / Qwen backdrops
  above as the default; then 3 more reference videos, mostly soft paper-light):** `studio.background3d: simple` (default) =
  one plain colour with a breath of the world's hue: soft PAPER (OKLCH L 0.92-0.94, never pure white; dark ink text, white
  cards, one close soft shadow per object, nearly frontal key light) is the first choice, near-black the change of pace
  (never two dark shorts in a row: history `tone`, `world_problems`); ONE accent for all sections; nothing in it: no set, backdrop, dust, floor grid or pulsing light, less bloom and grain (engine `SIMPLE`);
  movement and colour live on the objects, camera closer; no Qwen call for backdrops. `set` = the old built sets.
  Colours (`palette3d`): the room keeps ONE family (`moods`), only objects / screens / captions carry the accents; a dark
  ground is a jewel hue (teal to wine, never brown / olive / green) >= 75 deg from the accent; panels and the hero body are
  tinted, not grey; Neutral tone mapping (ACES dulled the colours). Section tiles are kept whole on screen too.
- **3D stage: proper opening + ending (OWNER 2026-12-30, "the script should have proper starting and ending -- including follow
  alfa analytics for more"):** stage 05 (`script.spoken_outro`: studio + stage3d) adds `stage3d.OPENING_RULE` to the prompt (hook =
  something familiar, then the topic by name with a promise; payoff = a "So ..." conclusion) and sets `cta` = `OUTRO_LINE` "Follow
  Alfa Analytics for more.", spoken last over an end card (`outro.html`: logo + line on the short's own ground, 1.5 s hold).
  `stage3d.timing` splits the words: the plan covers the story only, the card the rest; an older voice without the line
  gets a silent card.
- **3D stage: nothing overlaps (OWNER 2026-12-29, "the 3d objects they overlap ... so that they dont overlap"):** `arrange()` in
  `engine3d.js` runs once at the start: time is cut where something enters, leaves or moves, and for each piece every object +
  its name, the section tile and the hero are boxes on the screen, pushed apart from where the layout wants them (`relax` /
  `solve`, the older ones shrink first); `place()` glides between these places (`arrAt`). A place is cleared 0.4 s before a
  newcomer enters; objects grow and leave in their own space, never flying through others; more than three at once, or two on a
  conveyor / stack / path = the oldest one that is done leaves; none stays into the next tile or the recap. Names always sit
  under their object; with four things on stage the older names (already read) go, and the newest object + text panels keep
  their size. Contacts that tell the story stay (fly_into, launch_from, bounce). Measured (share of frames with any
  overlap): MCPserver01 53% -> 2%, GHactions01 35% -> 0%, DBindexes01 26% -> 2%, the rest is a brief touch in motion. Nothing goes below NDC -0.62 (the platforms' own buttons) except what stands on the belt. OWNER 2026-12-30 (still "they overlap
  sometimes"): on the simple background no set piece runs behind the objects any more (wall panel, ring, trail, divider gone; only
  the conveyor belt stays), a link to the hero stops at its edge (`enterBox`) and passes behind whatever stands between, a tick /
  cross badge sits on the corner with its own room, GAP 0.08 -> 0.14.
- **3D stage: 2D cut-outs (OWNER 2026-12-30, "can u make 2d objects?" -> "yes make the flat cut-out 2d version"):** `studio.objects3d: flat` (default `3d`, unchanged) -> `World3D.objects`, engine `FLAT`: the same plan, voice, captions, sounds, layouts and no-overlap `arrange()`, but every object is a paper sticker (`sticker` / `buildFlat`: Claude's outline layers as flat colours, white cut edge, one soft shadow, parts drop on one by one), the hero is a flat cut-out (`flatHero`), the camera looks straight on (small slides only), no light, tilt, bloom, contact shadows or lens; needs `background3d: simple`.
- **Real pages lead (OWNER 2026-12-30, "for topics that contain real world platforms you can use there own images"):** the plan prompt asks for 3-5 real public pages of the named product (`shot` screens with the hero close, windows); desktop shots are 720 px wide at 2x so they can be read, a page answering >= 400 is skipped; a 2D cut-out video never has hero none; people on those pages (avatars, user names, e-mails) are hidden (`shot3d.cjs`). The review round edits the reviewed plan (no fresh one) and is scored again: a lower score puts the version before it back (`stage3d.improve`, `before_fix/`).
- **3D stage: the hero moves (OWNER 2026-12-30, "the phone is static ... make it look like dynamic stuff"):** 2D cut-outs only for now:
  `Plan3D.hero_moves` (left / right / top / stand / close / away on words; `stage3d.hero_poses` works them out for a plan without them) ->
  engine `POSES` / `heroAt`: the phone or laptop slides aside, comes close when its screen is the story, leaves when it has nothing new,
  shakes on an alert; `arrange()` gives the objects the room each pose leaves (a close-up with objects on stage becomes left / right).
  A phone draws its own tall page (`drawPhone`: one thing, big letters, light on paper worlds), never the laptop's page squeezed in.
- **In the app (OWNER 2026-12-30, "i liked the videos u have to attach them with the shorts studio"):** Make a short + Explain a topic (and news) have two more Formats, "2D cut-outs" (`cutout`) and "3D objects" (`objects3d`) = `app.STAGE_FORMATS`; Explainer cards stay the default. A pick runs that job with its own `runs_app/app_config.<format>.yaml` (`app_config(fmt)`: template studio, motion stage3d, 60 fps, 1 review round), so config.yaml is untouched; `spoken_ending` adds the follow line to a script written for another look; `set_old_design_aside` moves an old explainer design to `house_before/` (else the phone copy + editor would use it). ~22 min per short. Not for LinkedIn projects (4:5). Not in these looks yet: editing in Videos, Colours. PHONE FIT (OWNER 2026-12-31, "make the 2d videos phone fit as well"): `stage3d.phone_fit` (called by `build` for every 2D cut-out short, also usable on an older project) shows the finished frame from further back (`vertical.SAFE_SCALE` 0.74, left of centre) on the same full-size ground, captions + end card at 0.84; so a 2D video IS its phone-fit version, no copy is made. 3D objects: not yet. Tests: `tests/test_app_brief.py`.
- **Terminal screens** (`termLine` in `engine3d.js`): a line that brings its own `$` / `>>>` never gets a second one.
- **New config keys and the running app (2026-12-30: the public pages failed for about 15-20 min):** the app server (8765 / 8766 / 8767) reads config.yaml fresh but keeps its old code, so a key it does not know makes Videos, Today, Content and the customer site fail. A new optional key gets a default in `pipeline/config.py` and is written into config.yaml only together with an app server restart (`objects3d` is not in config.yaml for that reason).
- Pages: `studio-review` (storyboard vs render), `studio-demo` (Phase C: one object's variants + 3 themes),
  `studio-variety --videos a,b` (Phase D: all shorts side by side + `studio/<sid>/review.html` S5 before/after).
- Standalone commands (debugging one short): `python -m pipeline studio --video <id> --short s01` (S1+S2),
  `python -m pipeline studio-render --video <id> --short s01 [--scenes 3] [--placeholders]` (S3+S4+render).
- Phase E (style LoRA) needs 20-40 images the owner has rights to; Phase G (Wan 2.2 / Blender) needs the owner's OK.

## LinkedIn project shorts (owner 2026-11-30)

The app's "LinkedIn projects" tab makes a short from the owner's documents about ONE project (PDF via pypdf, Word,
Markdown/text/code, HTML, links: a GitHub repo reads its README; PNG/JPG/WEBP pictures the owner uploads separately
are shown as they are). OWNER 2026-11-30: pictures INSIDE PDFs are never used; every tool, flow step and build step is
illustrated by its own simple drawing instead (PROJECT_NOTE "ILLUSTRATE EVERYTHING", soft check in plan_problems).
`pipeline/project.py`: a project is a run in `runs_app/pj<9 hex>` (11 chars, so every app route that takes a video id
works) with `project.json` (name, perspective we|neutral, audience, links), `sources/` and request.json mode `project`.
Stages branch on it: 01 reads the sources into document.json, 02 makes a "document" transcript (one segment per
paragraph, start = its number, so stage 03's quote check catches invented lines), 03 uses `prompts/project_brief.md`,
05 `prompts/project_script.md` (hook, what it is, how it works, 3-5 steps, result; `caption` = the LinkedIn post) with
`lint_script(project=True)`: no originality limit, but every spoken number must be in the documents. 07 skips the
guest photo and offers the owner's pictures as art `shot1..6`, and builds a 4:5 copy (`house/<sid>/project_4x5`,
`house._FRAME` "4x5": the 9:16 layout scaled by a `.fit` box onto the 4:5 content box). OWNER 2026-11-30: ONE video per
project, 4:5 only: 08 renders the 4:5 project as `out/<sid>.mp4` (1080x1350; the 9:16 project is built but not rendered).
OWNER 2026-11-30: a LinkedIn short is a BUILD WALKTHROUGH, structured and designed differently from the podcast shorts:
script = what we built, the stack (tool + its job), how one item runs through it, "Step one/two..." build steps, result;
design = `house.PROJECT_NOTE` + project-only devices `stack` (tool cards), `build` (numbered step card "Step 2": OWNER
2026-12-07 no "/ 5" and no progress bars; tool chip, optional screenshot) and `flow` (an item travelling through the tools); podcast chart devices
(`house.PODCAST_DEVICES`: gauge, big-number, bars, compare, quote ...) are refused for projects and the project devices
for podcasts (`plan_problems(project=)`). OWNER 2026-12-16 ("for instagram videos when i download them or when we post them - i want nine ratio sixteen"): Instagram gets 9:16: `pipeline/vertical.py` renders the short's own 9:16 project (`house/<sid>/project`, built with project_4x5 by 07 and every edit; skipped when > 15 min older than the 4:5 one) + the edit's cut, once per file version in `runs_app/gallery/ig/` (one low-priority worker, waits while a Studio job runs, no GPU, ~1 min); Videos has "Download 9:16 (Instagram)" (`?ig=1`), Today's Instagram rows download it, Instagram calendar drafts upload it (`approvals.add_to_calendar`, `social.send`); 9:16 videos are used as they are. OWNER 2026-12-21 (first "not zooming", then "i dont want to remove the zoom in or out ... the text go towards the border"): the zooms stay; the Instagram copy is rendered from a temp copy of the design with every scene host AND the captions host shrunk into a safe box (`vertical.safe_frame`: SAFE_SCALE 0.76 since OWNER 2026-12-24 "on mobile it still cuts ... zoom out a little so that it fits on all type of phones" (a 20:9 phone filling its screen cuts ~10% off each side; the pages now keep ~15% clear; was 0.86), then OWNER 2026-12-27 ("the boxes and text they dont allign on iphones of smaller sizes"): SAFE_SCALE 0.74 with origin 36% (left of centre), so the pages sit from ~13.5% to ~79% of the width: a 19.5-20:9 phone cuts ~9% off each side and Instagram / YouTube Shorts lay their like / comment / share column over the right ~12% of the lower half; captions keep their height; `COPY_TAG` "phone2" so older copies are never served); OWNER 2026-12-27 ("rerender all of the videos in such a way that we make it for mobile phones so that it fits"; chose "phone-fit version everywhere" + the podcast shorts): EVERY download (Today `/api/review/video`, Videos Download: `vertical.phone`, `?orig=1` = the original file), every Post button (`publish._phone_file`) and every new calendar draft (`approvals.add_to_calendar`, `social.send`) uses this copy when the video has a design, else the file itself; podcast shorts get one too (`gallery.warm` finalized; files named without ids are linked by title, `vertical._title_links`, only when ONE Desktop file links to that short); 6 podcast shorts were re-rendered through the edit route (the Portfolio "explainer cards" version was not: its run now holds the full-screen design); OWNER 2026-12-27 ("even the educational shorts i wanted that to be for phone fit"; chose: replace the Desktop files, white everywhere): `vertical.PHONE_FIT_FOLDERS` (Educational Shorts) videos ARE the phone-fit version: new / re-made lessons are delivered as it (`app._phone_fit`), an edit saves it (`video_edit.deliver` -> `vertical.phone_version`), and no copy is made of them (`is_phone_fit`); the 9 Desktop lessons were replaced (originals in `house/<sid>/phone_backup/`; the "(Claude doodles only)" and "(before fix)" variants kept as they were); the background and full-screen picture pages stay full size. OWNER 2026-12-22 ("the background is same ... not the yellow one the white background"; chose ALL, dark ones too, the white of 'Blog posts for 1.50 each'): every Instagram copy is re-coloured to `vertical.INSTAGRAM_PALETTE` (#EEF0EC) with its own accent darkened to >= 3.2:1 (`instagram_accent`), through the Colours-tab path (`house.make(keep=True)` + overrides palette) on a TEMP copy of the run (`white_project`; the short is never changed; a failure keeps the own colours). So a 9:16 lesson with a house design gets its own copy too (`<key>.white.mp4`); only a 9:16 video with no design is used as it is; the gallery pre-makes copies for Educational + LinkedIn only. Tests: `tests/test_vertical.py`. **Any aspect ratio (OWNER 2026-12-23, "an option to download the videos in different aspect ratios - our system should be designed in such a way"):** `pipeline/aspect.py` `RATIOS` 9:16 / 4:5 / 1:1 / 16:9. The video's own ratio downloads as it is; 9:16 = the Instagram copy above; any other = a copy made on request, once per file version (`runs_app/gallery/ratio/<key>.<ratio>.<TAG>.mp4`, one background worker, shares `vertical._LOCK` + `BUSY`): a short with a house design is rebuilt in that frame from its saved design (`house.make(keep=True, frames=(ratio,))` on a temp copy of the run: own colours + edits, no Claude/GPU; `house.FIT` / `FRAME_W` / `frame_w()`: 1:1 and 16:9 frames built like 4:5, the 9:16 layout scaled into the content box, 16:9 captions kept 1300 px wide), then the editor's cut (`vertical.apply_short_cut`); anything else (self videos, studio shorts, full-screen designs) = ffmpeg, the video whole on a blurred copy of itself. Videos: a "Download in another size" row (`/download/...?ar=`, `/api/ratio`); Today: a size menu on every card (`/api/review/ratios`, `/api/review/video?ar=`, both in the public allowlist). Tests: `tests/test_aspect.py`. **Layout fixes (OWNER 2026-12-23, "the text are not alligned"; then "look at every video"):** house text never spills or breaks badly: `house.wrap` keeps a number or a one/two-letter word with the next word (`_units`) and balances lines; `fit_lines` keeps an end card's own lines whole down to 42% of its size; a hyphenated word never breaks (`.nb`); a ring's counted number is sized by its final text (`fitTo`); callout chips that would clash go to the OTHER side of their dot first (`unclash`); the flow's travelling label is as wide as its text (`.pkt` max-content). The 25 affected Educational + LinkedIn videos were re-rendered through the edit route (backups kept). 09 writes `out/<sid>.linkedin.txt` (shown in the app, never copied out); the app copies ONLY the one video to `Desktop\LinkedIn Project Shorts` (`app.PROJECTS_DIR`, not Finalized Shorts). Explainer cards only. Facts only from the owner's files (no web search).

## Educational doodle shorts (owner 2026-12-04)

The app's "Explain a topic" tab makes a short that TEACHES one tech / AI / data topic with hand-drawn doodles that draw
themselves while the voice explains. It is a project run (`pipeline/project.py`) with `project.json` `kind: "lesson"`,
`level` beginner|intermediate|advanced, `pictures: "mixed"` (OWNER 2026-12-04: Qwen-Image draws the big pictures in doodle
style on GPU 1 from Claude's briefs; Claude draws the icons/diagrams as self-drawing SVG). Stage 01
first asks Claude for teaching notes (`prompts/lesson_notes.md`: definition, analogy, how it works in steps, a worked
example, misconception, limits, takeaway; no statistics or dates from memory; cached in `lesson_notes.json` by its
inputs) and reads them as the documents ("Lesson notes"), plus any file/link/text the owner adds (which wins). 03/05
use `lesson_brief.md` / `lesson_script.md` (hook, what it is, analogy, "First/Then/Finally" steps, example, mistake,
takeaway; `lint_script(project=True)`: every spoken number must be in the notes). The owner approves the script first.
07: `house.LESSON_NOTE`, `art_style` forced to doodle, explainer format only, no 4:5; `plan_problems(lesson=True)` bans
photo/quote/build/map/gauge/timeline/blocks, allows stack/flow, wants a doodle on every hero/annotate/zoom/flow/stack
item. OWNER 2026-12-04 ("the doodling was not consistent"): a lesson's look has `lesson: true`, so outlines draw first
and fills fade in under them, finished within 1.3 s (`reveal`, `Ctx.span`); items pop in whole (no grey placeholder
boxes); a picture an earlier scene drew is shown again, never redrawn (`Ctx.art_in`); the zoom pushes 1.6x. Qwen draws
in `LESSON_DRAW_STYLE` with `LESSON_BRIEF_RULE` (no hatching or grey shading, the accent on ONE small part), its
pictures appear with a soft marker sweep, and `snap.drop_specks` removes loose specks and edge lines. "Rewrite with my notes" re-runs from 01 (the notes are rewritten). The video goes to `Desktop\Educational Shorts`
(`app.LESSONS_DIR`); the Calendar kind is "lesson" (`social.kind_of`, defaults `social.defaults.lesson`: OWNER
2026-12-04 LinkedIn, YouTube, X). Tests: `tests/test_lesson.py`.

## Self-explanatory videos (owner 2026-12-11)

The app's "Self-explanatory videos" tab (after Explain a topic): the owner uploads their OWN recording (talking to camera,
~1 min) and gets an explainer short. `pipeline/selfvid.py`, run `runs_app/sv<9 hex>/` (`selfvid.json`: name, pictures
qwen|claude (OWNER: "pick per video"), rotate auto|none|left|right|flip, gaze fix|off (OWNER 2026-12-15, default fix)), `python -m pipeline selfvid --run <id>` = app job
kind `self` (`Studio.start_self`, routes `/api/self/create|upload|start`, GET `/api/self/list`; the upload is streamed to
disk, <= 2 GB). Steps: 01 upright (ffmpeg applies the phone's tag; a sideways WhatsApp file is turned by the owner's pick
or, on auto, Claude looks at one frame, `prompts/self_upright.md`), 02 words (workers/asr), 03 pauses > 0.6 s -> 0.3 s,
start/end silence cut, -14 LUFS, 04 Robust Video Matting + `workers/camera/track_crop.py` (head centred in a square), 05
ONE Claude plan (`prompts/self_plan.md`, `schemas/selfvid.py`: fixed layouts intro/picture/list/flow/number/compare/chips/
closing, each element on a cue word; `plan_problems` + one repair: no number the speaker didn't say unless noted as an
example), 06 pictures: qwen = Qwen-Image "sticker" doodles cut off their backdrop (`workers/qwen/cutout.py`, one redraw
round for a failed cut; only with >= 24 GB free RAM, else Claude draws) | claude = SVG in the plan (`clean_svg`), 07
HyperFrames project (speaker cut out in a WIDE box at the bottom, no disc behind them, chest cut fading out: OWNER 2026-12-12; `track_crop.py <in> <out> 960 640`; captions, scenes above; OWNER 2026-12-15 every video ends on a 3 s Alfa Analytics outro: brand mark pops in on the brand purple, "Follow Alfa Analytics for more" rises under it, then "@alfaanalytics"; `selfvid._outro`, `selfvid.OUTRO_SEC`, mark svg copied from `assets/brand/alfaanalytics-mark.svg`; no voice on top), 08 render + `out/manifest.json` (title,
caption, hashtags). OWNER 2026-12-11 (superseded in part 2026-12-15, see "gaze" below): no lip-sync, no head turning;
LatentSync + LivePortrait head-turning stay in `C:\lipsync` for tests only. Keep -> `Desktop\Self-Explained Shorts` (`app.SELF_DIR`), reviewed in Videos (gallery tab
"Self-Explained", approvals folder `selfexplained`, kind `self`), calendar defaults LinkedIn, YouTube, X. RAM: the Qwen
worker now loads its GGUF straight onto the GPU (`generate._gguf_to_gpu`; the stock reader copied 17 GB into RAM and hit 90%,
OWNER rule: RAM under 80%). OWNER 2026-12-15 ("make the eyes face towards the camera ... for every video"; owner's follow-up: "make it look
better"): step 04 (between trim and cut-out) runs LivePortrait on GPU 1 to centre the speaker's eyes on the camera.
`pipeline/selfvid.step_gaze` calls `C:/lipsync/run_eye_center.sh` (Docker image `liveportrait:1`, built from the
LatentSync base, in `C:/lipsync/Dockerfile.liveportrait`); the tool itself is `C:/lipsync/tools/eye_center.py`:
pass 1 runs the LivePortrait motion extractor on every frame; the anchor is the MEDIAN of the TOP_K=7 frames with the
smallest horizontal eye-keypoint expression magnitude, filtered to open-eye frames only (`blink_floor` 0.55 × clip
median of the z-axis magnitude), so the target gaze is stable and never a blink. Pass 2 decodes each frame with its
OWN head pose, mouth and expression kept, except the x and y of the five eye keypoints LivePortrait treats as "the
eyes" (11, 13, 15, 16, 18) are pulled toward the anchor with `strength` 0.75 by default; the z of those keypoints is
left alone, so blinks and lid micro-motion pass through untouched. An EMA (`smooth` 0.6) over the final eye expression
kills frame-to-frame jitter. OWNER 2026-12-15 ("dont make the video blur, the face looks blur"): LivePortrait redraws
the face from a 256 px crop, so `--region eyes` (default) takes ONLY the two eye areas from the redraw (203-point
landmarks 0-23 / 24-47 grown to cover the lids, feathered) and keeps every other pixel of the face from the original
frame (`--region face` = the old soft whole-face paste). The cut-out is saved at VP9 crf 18 (`matte.py`, `track_crop.py`;
was 30 / 28, which softened the face too). The speaker box has the violet-blue gradient panel behind them
(`selfvid.SPEAKER_BG`, OWNER 2026-12-15 "the same violet background the one we decided"), no bottom fade; OWNER 2026-12-15 ("fit my
face inside the box, it looks big"): then "too zoomed out ... still blurry part above the head"):
the speaker is shown at `selfvid.SPEAKER_SCALE` (0.84) of the box size, and the box is as tall as the speaker (same bottom
line), so hair cut off by the recording meets the box's top edge (no faded top); the cut-out's left/right edges fade into the gradient. `selfvid.json` `gaze` (`fix` default, `off` turns it off); skipped silently when the Docker image or
weights are missing. Backup at `work/cut_pre_gaze.mp4`; GPU 1 share held by `lmturn.gpu_turn(..., strict=True)` (same
rule as the picture workers). This is the ONE allowed face change here — no lip-sync, no head turning (LatentSync +
LivePortrait head-turning stay in `C:/lipsync` for tests only). TEMPLATES (OWNER 2026-12-17, "i want that as a template as well ... it asks for the template"): the tab asks Template first, `selfvid.json` `template` box|split (`selfvid.TEMPLATES`): `box` = the speaker box above; `split` = the owner's reference "Comment LINKS" layout: scenes on a light grid panel in the top 860 px (`SPLIT_Y`, scenes scaled by `SPLIT_FIT`), the speaker's OWN video below with its background kept (`work/cut.mp4` -> `assets/speaker.mp4`, no cut-out step), 1-3 word captions in a dark box on the dividing line, same outro; `out` (OWNER 2026-12-30, "the head is actually out of the background") = the speaker box with a lower violet panel, so the head rises above its top edge (`OUT_H`, `OUT_RISE`; `track_crop.py ... out` never crops the head, `matte.py --firm` drops the pale rest of the room around the hair, and its `Hair` class (OWNER 2026-12-30, "its still cutting the hair") gives the loose hair back by hair colour + what stays still over the clip; hair the CAMERA cut off -> the head stays inside the box; the violet panel keeps the box's full width and ONE accent border runs around the whole video, never around the speaker (OWNER); the spoken caption words are orange (`CAPTION_HI`, OWNER; split keeps yellow); upright recordings: cropped 960x1160). Tests: `tests/test_selfvid.py`.

## Content calendar (owner 2026-12-02)

**NAME (OWNER 2026-12-09, "love alfa studio, so the content calendar should be named that"): the content calendar is called ALFA STUDIO** in everything the owner sees: Desktop shortcut "Alfa Studio" (`.\make.ps1 calendar-shortcut`, was "Content Calendar"), the start page, the browser tab / window title (`postiz_nav.js` `brand()` turns "Postiz X" into "Alfa Studio · X", Postiz code untouched), messages ("Alfa Studio > Videos") and the inbound API's name. Public URL too (OWNER 2026-12-09, "even on the public url it should be called the same"): nginx `sub_filter` (`C:\postiz\make_nginx_autologin.py`, then `docker compose exec postiz nginx -s reload`) puts it in Postiz's own <title>, the gallery page is "Videos · Alfa Studio", the public /studio/ page "Make videos · Alfa Studio" (`gallery.studio_page`). Shorts Studio's own window keeps its name. Code names (calendar_app, social, Postiz) stay.


**OWNER 2026-12-07: Shorts Studio's tab bar is Make a short, LinkedIn projects, Explain a topic, Edit a short, Colours,
Models, Reddit** (Reddit is also in Postiz's left menu). Calendar, Content, Timeline and Today are not tabs any more:
Content / Timeline / Today live in Postiz's left menu (the same sections, `/?embed=<name>`); the Calendar tab was dropped (approval adds drafts; Content >
+ Add content adds posts; the Agent model picker is on Postiz's Agent page; the LinkedIn auto-add switch stays OFF).
Where this file says "the app's X tab" for those four, read "Postiz > X" (`?tab=calendar` still opens the old screen).
**OWNER 2026-12-07 ("combine it with the content calendar ... make it one simple thing"): the content calendar is the ONE
place.** Postiz's left menu (after its own Calendar, Agent, Analytics, Media) = **Make videos** (ALL of Shorts Studio:
`/?embed=studio`, its tabs + job + player with Keep / Discard) -> **Videos** (approve; approved -> calendar drafts) ->
**Timeline** -> **Today** -> **Content** -> **Reddit** (`postiz_nav.js` ALL order). Timeline, Today, Content and Reddit are THIS PC only; Make videos and Videos are on every device (see the
/studio/ pass-through below)
(127.0.0.1:8765). Opening an item again posts "ss-refresh" to its frame (gallery.html / app_ui.html reload their list),
so a video kept in Make videos shows in Videos at once. Shorts Studio's own window still works the same.

The app's "Calendar" tab puts finished shorts into the owner's self-hosted **Postiz** (Docker, `C:\postiz`, pinned
v2.26.0, UI http://localhost:4007) as **drafts only, never published**: one lane per platform (Instagram, Facebook,
LinkedIn, X, Reddit) = a placeholder channel in its own Postiz "customer" (`C:\postiz\calendar_lanes.sql`).
`pipeline/social.py`: one Claude call (`prompts/social_posts.md`, `text_problems` + one repair, cached in
`runs_app/<id>/social/<sid>.texts.json`) writes each platform's text; a project keeps its own LinkedIn post. Times =
next free best slot for a US audience (`config social.slots`, US Eastern via the fixed DST rule: no tzdata on this
Python), shown in ET and the owner's time. `send()` uploads the mp4 once and creates `type: "draft"` posts through
the Postiz public API (`POSTIZ_API_KEY` in `.env`); `social/<sid>.json` stops a platform being added twice. Defaults:
podcast shorts -> Instagram, Facebook, X, Reddit; project shorts -> LinkedIn, Reddit (OWNER 2026-12-08); lessons -> LinkedIn, YouTube, X (YouTube
lane: settings title/type public/tags from the description's hashtags; texts `youtube_title` + `youtube`). Never copy
Postiz code here (AGPL). OWNER 2026-12-04: **supervisor approval + posting timeline** (`pipeline/approvals.py`): the
videos in `Desktop\Finalized Shorts` (podcast) and `Desktop\Educational Shorts` (lesson) are the items (one per file,
linked to their short by "(<run id>)" in the name or else by title; verdicts + posted marks in `runs_app/approvals.json`).
The supervisor uses `/review` (`pipeline/review_board.html`, this PC only; Desktop "Review Shorts" =
`.\make.ps1 review-shortcut` -> `python -m pipeline review-app`): under review / approve / needs changes / reject (a
comment is needed for needs changes and reject). OWNER 2026-12-08 ("an option for under review, so the videos are under
review first"): every new video starts **Under review** (`approvals.UNDER_REVIEW` = status key "waiting"); the supervisor
can also move one back there; an edit/remake job that finishes (`app._finish_vedit`) puts a "Needs changes" / "Rejected"
video into its own category **Fixed, check again** (OWNER 2026-12-08, status key `approvals.FIXED` = "fixed") with
"Fixed: <what>" (`approvals.reopen`; fixed again before the supervisor looked = another note; an approved one stays approved). ONLY an approved video goes into the calendar (`approvals.add_to_calendar`: Claude texts, this file
uploaded once, a draft per default platform at its next slot; a platform the short is already on is skipped); taking
the approval back deletes its drafts except ones marked posted. The app's "Timeline" tab (also Postiz's left menu >
Timeline, `/?embed=timeline`) shows every video by day with its verdict, planned ET + own time per platform and a
Posted / Not posted dropdown + date (`/api/timeline/posted`). Podcast and lesson shorts are NOT added when their job
finishes; LinkedIn project shorts neither unless the Calendar tab switch (app_settings "auto_calendar", default OFF since
2026-12-04) is turned on (`app.to_calendar`): they are approved in the gallery like the rest.
Edits and re-colours are not re-sent. OWNER 2026-12-02: the app's
"Content" tab (`social.content`, GET `/api/content?platform=`) lists every post of one platform from Postiz (60 days back,
240 ahead): full caption, video/pictures, ET + own time, state, where it came from, Reddit title/subreddits, LinkedIn
carousel title, copy buttons. OWNER 2026-12-02: a "what" dropdown filters by kind of content (`social.CONTENT_TYPES`, `content_type`; LinkedIn = carousels, project portfolio shorts, picture posts) and "+ Add content" (`social.add_content`, POST `/api/content/add`, checked by `type_problems`) adds ONE draft from a Shorts Studio short (`send`), an upload from the PC, or Postiz's Media library (`media_library`, GET `/api/content/media`, pages start at 1). Media + settings come from Postiz's INTERNAL `GET /api/posts/<id>` (`Postiz.detail`: the
public API leaves them out; works because nginx.autologin signs local requests in). OWNER 2026-12-02: the same screen
is in Postiz's own LEFT MENU as "Content": `C:\postiz\make_nginx_autologin.py` also makes nginx (sub_filter, gzip off
for the frontend only) add `<script src="http://127.0.0.1:8765/postiz-nav.js">` to Postiz pages; `pipeline/postiz_nav.js`
clones the Media menu item and lays `/?embed=content` (app_ui embed mode) over Postiz's main panel. Postiz code untouched.
On Postiz's Agent page the same script puts `/agent-picker` (`pipeline/agent_picker.html`, a framed "Model" dropdown +
status, same `/api/calendar/agent` setting as the Calendar tab) next to the "Agent" title.
Python calls Postiz at 127.0.0.1 (`social.client`): "localhost" costs ~2 s per call on this PC (IPv6 first). "New post" in the same tab (`social.upload_media` / `compose` / `compose_problems`, `/api/calendar/media` + `/compose`):
the owner's own MP4 or pictures (no PDFs: Postiz refuses them; a LinkedIn document carousel = 2+ pictures +
`carousel_name` title), one caption with per-platform edits, everything checked before any draft is added, logged in
`runs_app/calendar_posts.jsonl`. Postiz's **Agent** runs on the local Qwen 3.8 (OWNER 2026-12-02): Postiz has
`OPENAI_BASE_URL=http://host.docker.internal:8765/qwen-gate/v1`, and `pipeline/qwen_gate.py` (routes `/qwen-gate/v1/*`
in the app server) forwards to LM Studio only when `social.agent_model` is loaded or both GPUs have
`social.agent_vram_gb` free VRAM + `agent_ram_gb` free RAM and no Shorts Studio job runs (then LM Studio loads it just in
time: the ONE exception to "never load LM Studio models", asked for by the owner); otherwise the Agent replies what is
busy. It adds a draft-only rule, swaps the model id, turns thinking off. OWNER 2026-12-02: the Agent's model is
selectable: `social.agent_engine` qwen | claude[:sonnet] | codex[:<model>] (Calendar tab dropdown, or an Agent message
starting with @claude / @sonnet / @codex / @qwen; saved in app_settings.json). Claude/Codex go through
`pipeline/agent_llm.py`: the OpenAI request (instructions, tools, conversation) becomes ONE `llm.complete()` call
(`prompts/agent_turn.md`, schema AgentTurn = say + calls), answered back as OpenAI text + function calls (SSE with
keep-alives); no GPU check for them. Last request: `runs_app/agent_gate/last_request.json`. The draft rule also says it
can't watch videos, so it asks what the media shows before writing a caption. OWNER 2026-12-03: the Content Calendar has its OWN inbound API so other apps can send content in (drafts only): `pipeline/calendar_api.py`, routes `/calendar/v1/*` in the app server (from Docker: host.docker.internal:8765), key `CALENDAR_API_KEY` in .env (Bearer or X-Api-Key; GET /calendar/v1 = the endpoint list, open). Endpoints: platforms, posts, shorts, media, linkedin/post, linkedin/carousel (ONE PDF -> a picture per page via `pipeline/pdf_pages.ps1`, Windows' own PDF engine, or 2+ pictures), linkedin/project-short, and the general POST /posts. `ref` = the sender's id (same ref -> 409, `runs_app/calendar_inbox.json`); `source` shows as "Sent by <source>". The owner dropped the Notion pull (2026-12-03): a sender pushes to these endpoints instead. No background scheduler: that is Phase 2, not started. Desktop app "Content Calendar" (`.\make.ps1 calendar-shortcut`,
`python -m pipeline calendar-app`, `pipeline/calendar_app.py`): Postiz in its own Edge --app window (profile
`C:\postiz\edge-profile`); starts Docker Desktop + `docker compose up -d` first when Postiz is down, never stops them.

## Shorts gallery on the tailnet (owner 2026-12-04)

`pipeline/gallery.py` + `gallery.html`: a READ-ONLY web page of the videos in `Desktop\Educational Shorts`,
`Desktop\LinkedIn Project Shorts` and `Desktop\Finalized Shorts` (one tab each, newest first, search, player, download,
copy link, copy post text = linkedin.txt or the script's caption + hashtags). Its own server on 127.0.0.1:8766, started
by `app.serve` (so it runs whenever the app server runs), published tailnet-only with
`tailscale serve --bg --https=5443 http://127.0.0.1:8766` -> https://alfa.tail3294ae.ts.net:5443/ (like Plane on :9443).
Never expose the app server (8765) itself: it has job controls, the calendar API and the Qwen gate. OWNER 2026-12-04:
the supervisor APPROVES on this site (Approve / Needs changes / Reject + comment, name typed or the Tailscale login):
`POST /api/review` and `/api/review/calendar` (JSON only, the only writes) -> `approvals.review` + `after_review`, so an
approved video goes into the content calendar as drafts and a verdict taken back removes them. LinkedIn project shorts
are reviewed too (`approvals.FOLDERS` linkedin) and the "add every new LinkedIn short" switch is now OFF by default:
only approved videos reach the calendar. OWNER 2026-12-04: the supervisor can EDIT each platform's caption (and the
YouTube / Reddit title) there: `GET /api/captions`, `POST /api/caption` -> `approvals.set_caption`: saved into the
short's texts (`social.save_texts`, used by a later approval) and, when that platform already has a draft, the draft
is replaced at the same time (new draft first, then the old one deleted: Postiz's public API has no edit); a platform
marked as posted is never changed; edits are logged in the record's `caption_edits`. Otherwise GET/HEAD only;
files are found by exact name in their folder; videos stream with HTTP ranges; thumbnails + durations are cached in
`runs_app/gallery/` (made at start by `warm`). OWNER 2026-12-07 ("the videos load very slowly"): Tailscale Funnel
carries only ~0.2-0.5 MB/s (this PC uploads ~15 MB/s) and a 1080x1920 short needs ~0.5 MB/s, so the player streams a
LIGHT COPY (`gallery.make_preview`: 540 px wide, x264 crf 26 maxrate 1.2 Mbit/s, faststart, ~2 MB/min, made once per
file version in `runs_app/gallery/web/` by one low-priority background worker, `preview_later`); `/api/videos` says
`web: true` and the page then asks `/video/...?w=1` (so a stream never switches files halfway); Download is always the
original. Thumbnails are lazy `<img>` with a year-long cache (the URL carries the version), `/api/videos` is gzipped. Putting a video in a folder posts it; removing it takes it down.
OWNER 2026-12-11: the video window shows the post text and every caption in full (boxes grow to their text, a Copy
button per caption) and a "Posted on" block: Mark posted / Undo per platform (`POST /api/posted` -> `approvals.set_posted`,
how "by hand", the same mark as Today / Timeline); each tile's bottom-left corner shows the platforms it is posted on (✓ in, YT, X, FB, IG, Reddit). OWNER 2026-12-17 ("when i click the videos there should be an option for posting in the platforms"): an APPROVED video's "Posted on" block also has Post on YouTube / Facebook / Reddit / X (the same `publish.post_*` as Today; Reddit asks for the subreddit, suggestions from `GET /api/post/subs`) -> gallery `POST /api/post`, ONLY when the browser is this PC (`_this_pc`, `/api/videos` `can_post`): the public link and other tailnet devices get 403 and no buttons.
Tests: `tests/test_gallery.py`.

**PUBLIC, FULLY OPEN (OWNER 2026-12-05, "accessible for everyone, even people who don't have tailscale"; told the
risks: anyone who finds the address has owner access to the calendar, the review/editing and the Agent; declined a
private link and any login):** `tailscale funnel --bg --https=443 http://127.0.0.1:4007` -> https://alfa.tail3294ae.ts.net
(Postiz; compose URLs point here, backup `docker-compose.yaml.bak-2026-12-05`; OWNER 2026-12-07: old :4443 links are
forwarded, tailnet only: `tailscale serve --bg --https=4443 http://127.0.0.1:8766/old-calendar` -> `gallery.OLD_CALENDAR`
302s to the same path on `social.postiz_web_url`, the browser keeps the #part) and
`tailscale funnel --bg --https=10000 http://127.0.0.1:8766` -> https://alfa.tail3294ae.ts.net:10000 (the gallery = Videos;
nginx NAV points here). Funnel ports are only 443, 8443, 10000. A funnel request carries `Tailscale-Funnel-Request`: the
gallery never treats it as this PC. **CLOSED to the public 2026-12-09 (customers now have their own site, see "Customer site" below): the gallery answers 403 to a Funnel request for `/studio/*` and the Make videos menu item is this PC only again; inside the tailnet the pass-through still works.** **Make videos for everyone (OWNER 2026-12-07, "Everyone with the link"; told: anyone who
finds the link can make videos on this PC, spending Claude usage + GPU time and filling the disk; no login):** the gallery
passes `/studio/*` through to the app server (`gallery._studio`, `STUDIO_GET` / `STUDIO_POST` / `STUDIO_BOTH` allowlist =
only the Make videos tabs: make, projects, lessons, edit, colours, models, Reddit + news, Keep / Discard), rewrites the
page's root links to /studio/ (`studio_page`), refuses POSTs whose Origin is another site, and forwards as the app's own
page so `publish.allowed` passes. **OWNER 2026-12-16 ("make sure this is accessed by everyone ... the approved videos, Today ... and everything"; chose: Today without its one-click Post buttons + Timeline, Content, Reddit, Make videos for everyone; told the risks):** the Funnel 403 on `/studio/*` is gone, the allowlist has Today (`/api/today`, `/api/timeline/posted`, `/api/review/items`, `/api/review/video`), Content (`/api/content*`, `/api/content/add`, `/api/calendar/media`) and the self-video routes; `studio_page` adds `window.__ssPublic = true`, so the page hides Post on YouTube/Facebook/Reddit/X, Connect YouTube and the /review link; every `postiz_nav.js` item is `everywhere` (`<gallery>/studio/?embed=<key>` off this PC). NEVER pass `STUDIO_NEVER` (`/api/today/*` one-click posting with the owner's sign-ins, `/calendar/v1`, `/qwen-gate`, `/api/customers`), the review verdict or the calendar switches. `postiz_nav.js` studio item: `everywhere`, 127.0.0.1:8765 on this PC, else
`<gallery>/studio/?embed=studio`. Tests: `tests/test_gallery.py`. Still NEVER publish the app server (8765) itself, :5443 stays tailnet only, the calendar
inbound API keeps its key. Postiz stores each upload's FULL address at upload time: OWNER 2026-12-07 ("it isn't loading
the pictures") the 17 media / 38 posts saved as http://localhost:4007/uploads/... before the move were rewritten in Postiz's
DB to the public address (old values in `C:\postiz\backups\*_before_2026-12-07.csv`); if postiz_web_url ever changes,
rewrite `"Media".path` and `"Post".image` the same way. To close it again: `tailscale funnel --https=443 off` and `--https=10000 off`. **After a restart (OWNER 2026-12-10, "accessible to all even when the system reboots"):** scheduled task "Alfa Studio startup" (`scripts/install_startup_task.ps1`, at sign-in + 30 s, no admin) runs `scripts/start_at_logon.ps1`: starts Docker Desktop if needed (3 tries; on 2026-12-10 Windows skipped it after a restart and the link answered 502), waits for Postiz on 4007 (`docker compose up -d` if not), starts the app server if 8765 is down, puts back a missing Funnel link, logs to `runs_app/startup.log`. The customer site waits for Postgres by itself (`customer_app._start_when_ready`). Nothing runs until someone signs in: auto sign-in = the owner's Sysinternals Autologon (Downloads\Autologon). OWNER 2026-12-30 (the link "doesnt loads fully when the pc is rebooted"): a panel opened before our servers answer says "Starting up" and loads itself (`postiz_nav.js` `heal`: polls the gallery's icon). The PC loses power most weekdays ~16:00-17:00 and ~18:20-20:00 (System log 41 / 6008): the link is down then, no code can change that.
**Postiz on the tailnet (owner 2026-12-04, "no login, like now"; superseded by the public setup above):**
MAIN_URL / FRONTEND_URL / NEXT_PUBLIC_BACKEND_URL in `C:\postiz\docker-compose.yaml`; `config social.postiz_web_url` is what the app shows and the Calendar window
opens (`social.web_url`); Python still calls Postiz at 127.0.0.1 (`postiz_url`). OWNER 2026-12-04: Postiz's left menu has
**Videos** (first of the Shorts Studio items) = this gallery embedded (`?embed=1`, dark, no site title), so the supervisor
approves / edits captions inside the content calendar. nginx injects the menu script from the GALLERY's tailnet address
(`make_nginx_autologin.py` NAV = https://alfa.tail3294ae.ts.net:10000/postiz-nav.js, served by `gallery.py`), so it loads on
every tailnet device; the gallery prefixes `window.__ssLocal = true` only when the browser is this PC (X-Forwarded-For from
tailscale serve is one of this PC's own IPs), and only then are Content, Timeline and the Agent picker (127.0.0.1:8765)
added. OWNER 2026-12-04 ("remove the ui we made for separate video approval, now that it is in the content calendar"):
the gallery is no longer a site of its own: `/` without `?embed=1` forwards to Postiz `/launches#videos` (an old
`#v=<section>/<file>` link becomes `#videos=<section>/<file>` and opens that video); "Copy link" gives that Postiz link.
The gallery server and tailscale :5443 stay (they serve Videos).
**Supervisor video editing (OWNER 2026-12-04, "edit the videos himself, inside the content calendar"):** Videos > a video
> the three-dot button on the player (OWNER 2026-12-05) or "Edit video" (`pipeline/video_edit.py`, gallery `/api/edit*`, prompt `prompts/video_edit.md`, schema `EditSuggestion`).
House (motion-explainer) shorts only. Tabs: Describe changes (Claude turns the words into edits and fills the editor;
nothing is saved until Save), Text (every scene's on-screen fields + caption display fixes), Cut (trim start/end,
remove scenes; ffmpeg after the render), Colours (palette), Pictures (new description -> Claude redraws it in the
short's art style; full-screen `tall` paintings can't), Voice (new spoken words, or `again: true` = the same words spoken again after a `voice.say_as` fix, `retake: true` = a NEW take of the voice (OWNER 2026-12-09, a word said wrong at random: the script's hidden `voice_seed` +1, stage 06 adds it to every seed) -> `prepare_remake`: script saved, the
look pinned in design_choice.json, scene edits dropped, stages 06-09 for that short). Edits live in
`house/<sid>/overrides.json` (`texts`, `captions`, `cut`, `art_desc`, `look.palette`; `house.apply_text_edits`, the keep
path redraws `art_desc`); the first edit backs up the video + design + pictures + voice + script in
`house/<sid>/edit_backup/` ("Back to original" restores all). Render = `python -m pipeline video-edit` (keep design, no
GPU, ~1 min) as app job kind `vedit` (remake: `vremake`), one job at a time with the owner's jobs (`Studio.busy`); the
result REPLACES the file in its Desktop folder (same name: review + calendar records stay) and `approvals.swap_video`
puts it into every not-posted calendar draft (owner chose "swap the video"). History: approvals.json `video_edits`.
Tests: `tests/test_video_edit.py`. Change the menu: edit `pipeline/postiz_nav.js` (no Postiz restart needed; nginx only on a NAV change).

## Today tab: posting by hand (owner 2026-12-07, by hand since 2026-12-09)

"Today" (app tab + Postiz left menu, THIS PC ONLY like Content/Timeline) = `pipeline/publish.py`: approved videos ONLY
whose calendar time is today, plus late ones and tomorrow's, one row per platform, with the caption, "Copy caption &
open <platform>", "Download video", "Mark posted on <platform>" (+ "Undo, not posted" under Posted today), and on every
row the video's posting status per platform ("LinkedIn ✓ posted", "YouTube not yet"). The posted mark is the Timeline's
(`/api/timeline/posted` -> `approvals.set_posted`): a platform marked posted leaves the list, so nothing is posted twice.
**OWNER 2026-12-09 ("remove the automated posting, I will post them myself"): NOTHING in the app posts by itself.** The
Playwright / Chrome poster and the YouTube Data API upload were removed from the app (no Publish / Test / Sign in /
Connect YouTube buttons, no `/api/today/*` POST routes, no `social.publish_auto` / `youtube_privacy` / `facebook_page` /
`youtube_category`); the old connector (publish.py, youtube.py, its tests, app_ui.html before) is archived, unused, in
`C:/posting-automation/removed-from-app-2026-12-09/`. `C:/posting-automation` itself (with `data/chrome-profile` = the
owner's saved sign-ins) stays as it is: never copy, share or delete it. Why (told to the owner): driving YouTube /
Reddit with Playwright breaks their terms and risks the account, Playwright's Chrome ran with --no-sandbox, and
r/dataengineering takes text posts only and bans AI-made content. Do not bring auto-posting back unless the owner asks.
**The ONE exception, YouTube through its official API (OWNER 2026-12-09, set up a Google Cloud OAuth client of type
"Web application": its Authorized redirect URI must be exactly `http://127.0.0.1:8790/` = `youtube.REDIRECT`):** `pipeline/youtube.py` (YOUTUBE_CLIENT_ID / YOUTUBE_CLIENT_SECRET in .env,
refresh token in `runs_app/youtube/token.json`, never printed). YouTube rows in Today get "Post on YouTube" (confirm
first) -> `POST /api/today/youtube` -> `publish.post_youtube`: approved + not posted only, title/description from the
short's YouTube texts, tags from its hashtags, one upload at a time, then marked posted with its link (`how: api`).
"Connect YouTube" = `POST /api/today/youtube/connect`. Both behind `publish.allowed`. The project is unverified, so
YouTube keeps uploads PRIVATE until Google's audit: the owner switches them to Public in YouTube Studio. OWNER 2026-12-10 ("add post on youtube for every approved video"): Today also has a "Not on YouTube yet" section (`publish.today` `not_on_youtube`) = EVERY approved video not posted on YouTube, whatever its kind's platforms; a video without YouTube texts uploads with its title + its LinkedIn (else Facebook, Instagram, X, Reddit) text (`publish.youtube_texts`, 100 / 5000 characters, no angle brackets), and a platform posted outside the kind's defaults is listed in its status (`approvals._view`).
**Facebook, one click (OWNER 2026-12-10, "just a button which I click and the posting happens ... for yt and facebook (using the playwright)) i will add the linkedin videos myself"; no bulk, no schedule):** "Post on Facebook" (Facebook rows + the "Not on YouTube or Facebook yet" section, every approved video not posted there) -> `POST /api/today/facebook` -> `publish.post_facebook`: ONE video per click (`_FB_LOCK`), `node pipeline/fb_post.cjs` = Chrome with the owner's saved sign-in (`C:/posting-automation/data/chrome-profile`, used in place, sandbox ON) posts it to the owner's PROFILE as a Reel with the AI label (owner's choice) and the Facebook caption (else another platform's text, `facebook_text`), then marks it posted (`how: browser`). Once Post was clicked it counts as posted even if the link step fails (never twice). Against Meta's terms: the owner chose it knowing the risk. **Reddit, the same way (OWNER 2026-12-10, "add a button for reddit as well same as facebook"):** "Post on Reddit" -> the owner types ONE subreddit (suggestions = the short's `subreddits`; `profile` = their own u/ profile) and confirms -> `POST /api/today/reddit` -> `publish.post_reddit` -> `node pipeline/reddit_post.cjs` (same Chrome profile, so one Facebook/Reddit post at a time): video post with the short's Reddit title (`captions()["reddit"]` when Reddit isn't the kind's platform); it STOPS with nothing posted when the community's rules mention AI-made content (r/dataengineering says "No AI"), it needs a flair or takes no videos; `check: true` = everything but the Post click. **X, the same way (OWNER 2026-12-10, "can we have a button for twitter/ as well"):** "Post on X" -> `POST /api/today/x` -> `publish.post_x` -> `node pipeline/x_post.cjs` (same Chrome profile, one browser post at a time): the short's X text (`captions()["x"]` when X isn't the kind's platform, else its title; <= 280 characters); refuses videos over 2:20 (`X_MAX_S`); not marked when X says right after Post that it failed. LinkedIn and the rest stay by hand. **Instagram tab inside Today (OWNER 2026-12-16, "a new tab in Todays which would show me Instagram videos so that I can post them", educational + project videos only):** Today has "All platforms | Instagram" (`tdTab`); Instagram = `publish.today()["instagram"]`: every approved `INSTAGRAM_KINDS` (lesson, project) video with its Instagram caption (`approvals.captions()["instagram"]`, else Facebook / LinkedIn text), 9:16 video (`vertical`), Copy caption & open Instagram, Download 9:16 video, Mark posted on Instagram / Undo; posted ones below. Tests: `tests/test_publish.py`. **YouTube Shorts tab inside Today (OWNER 2026-12-23, "the same nine ratio sixteen option for youtube shorts ... a new tab for youtube"):** Today has "All platforms | Instagram | YouTube Shorts"; YouTube Shorts = `publish.today()["youtube_shorts"]`: the same approved `INSTAGRAM_KINDS` videos as 9:16 copies, with the short's YouTube title + description (`approvals.captions()["youtube"]`, else `youtube_texts`), Copy title, Copy description & open YouTube Studio, Download 9:16, Mark posted / Undo and (this PC only) Post on YouTube; `post_youtube` uploads the 9:16 copy of a lesson or project. 

**Analytics (OWNER 2026-12-10, "fetches the analytics and show it in the analytics tab"):** Postiz's own Analytics is empty (placeholder channels), so `postiz_nav.js` lays gallery `/analytics` (`pipeline/analytics.html`, read-only, every device) over Postiz > Analytics. `pipeline/analytics.py` reads YouTube with the owner's sign-in: Data API (channel totals; every upload's views / likes / comments / length / privacy) and, only with `analytics.DETAILED = True` (OWNER 2026-12-10: "i just want the views thats okay for now", so off; it also needs the YouTube Analytics API switched on in project 106665755468 + scope `yt-analytics.readonly` in `youtube.SCOPES` + Connect YouTube again), watch time, average view, % watched, subscribers per video and views per day (28 days). Each video is linked to its short by Today's posted YouTube link, with its Facebook / Reddit links (no numbers from those). Saved in `runs_app/analytics/youtube.json`, fetched in the background when older than 1 h (Refresh: at most every 5 min). Tests: `tests/test_analytics.py`.

## Customer site: logins, Free + Premium (owner 2026-12-09)

OWNER 2026-12-09 ("set up the different logins ... for the 1000 users ... a free plan and a premium plan"; chose: run on
THIS PC with a queue, email + password only, no payment yet = show the two plans, Premium "coming soon"). A SEPARATE
site that never touches the owner's app, lists, approvals, calendar, Desktop/Downloads folders or settings:
`pipeline/customer_app.py` (ThreadingHTTPServer 127.0.0.1:8767, started by `app.serve` next to the gallery) +
`customer_ui.html` (relative links: it is served at the root locally and under `/app/` publicly), `pipeline/accounts.py`
(users, sessions, jobs, kv), `pipeline/plans.py`, config `customers:` (plans live there, not in code). DATABASE (OWNER
2026-12-10, "use the postgres ... make a new schema for this"): the owner's PostgreSQL 16 (Docker `postgres-db`, this PC,
:5432), database `postgres`, schema `alfa_studio` next to the other projects' schemas, own login `alfa_studio` (no rights
outside it), URL in .env `CUSTOMER_DATABASE_URL` (never print it), driver pg8000==1.31.6 (pure Python: Smart App Control
blocks psycopg-binary's DLLs). Without the URL, a SQLite file `runs_app/customers/accounts.db` (old one:
`accounts.db.bak-2026-12-10`). Tests use SQLite, plus Postgres only with `CUSTOMER_TEST_DATABASE_URL` = a THROWAWAY schema. Public: `tailscale funnel --bg --https=10000 --set-path=/app http://127.0.0.1:8767` ->
https://alfa.tail3294ae.ts.net:10000/app/ (:8443 is taken by a tailnet-only voice bot, 127.0.0.1:7861: leave it).
- Plans: Free = 3 videos/month, topic + news only, 720p + "Made with Alfa Studio" mark (ffmpeg drawtext), Claude-drawn
  pictures (no GPU), kept 30 days. Premium = 40/month, + podcast (YouTube link) + LinkedIn project (files), 1080p no
  mark, GPU pictures, kept 365 days (OWNER 2026-12-10: no queue priority; Plans page wording: cloud AI pictures vs our own GPUs, "saved in our database"). Premium can't be bought: the owner grants it
  (`python -m pipeline customers set-plan <email> premium`). A failed / cancelled / timed-out video gives the credit back;
  a deleted finished one does not.
- Security: scrypt passwords (min 10 chars); HttpOnly + Secure + SameSite=Lax cookie, the DB keeps only its sha256;
  POSTs JSON only + Origin host == Host host; log-in 10 / 15 min per IP+email, sign-up 5 / day per IP; `max_users` 1000;
  `signups_open`; every job / video is checked against its owner (another user's id = 404); CSP + frame DENY. No email
  service: no email check, no self-service reset (`customers reset-password <email>` prints a new one once).
- Queue worker (thread): starts the next job (oldest first: both plans have priority 1) only when the owner's Studio is idle, no
  other `pipeline run` runs and it isn't paused (`customers pause|resume`). A running customer job blocks the owner's
  Make until it ends. One job = its own run under `runs_customers/u<id>/` with its own config
  (`runs_customers/u<id>/_cfg/job<n>.yaml`: 1 short, Claude engines from config.yaml, never the owner's Models-tab
  picks) and ONE `python -m pipeline run` to stage 09; the finished mp4 -> `runs_customers/u<id>/videos/job<n>.mp4`;
  60-min timeout; run folders deleted after `keep_runs_days`, videos after the plan's `keep_days`.
- Claude for customers: a Claude subscription is for personal use, so customer jobs get `ANTHROPIC_API_KEY` =
  `.env CUSTOMER_ANTHROPIC_API_KEY` in THEIR environment only; with `require_api_key: true` and no key, jobs wait with
  "Waiting: video making opens soon". The owner's own jobs are unchanged.
- Owner tools: `python -m pipeline customers list | set-plan | reset-password | disable | enable | pause | resume`,
  `GET /api/customers` on 8765 (this PC). Terms / Privacy pages are DRAFTS for the owner to replace before a launch.
Tests: `tests/test_customers.py`.

## Reddit section + the owner's Reddit rules (owner 2026-12-07)

OWNER: "make another section for platform reddit: the guardrail for Claude or whatever LLM we use there should follow
this strictly." The six rules (zero marketing fluff, no sales pitch / CTA / links, mute-first 16:9, no intro hooks,
mandatory failure + trade-offs, anonymization) are word for word in `pipeline/prompts/reddit_rules.md`, the ONE source
for every model that writes for Reddit: the "Reddit" tab (app tab + Postiz left menu, THIS PC ONLY like Today),
a finished short's `reddit_title` (`social_posts.md` `{{reddit_rules}}`, `social.text_problems`) and Postiz's Agent
(`qwen_gate.DRAFT_RULE`; `agent_llm.reddit_problems` sends a rule-breaking Reddit post back once, then refuses it).
`pipeline/reddit.py` + `prompts/reddit_studio.md` (the owner's producer prompt). OWNER 2026-12-07 ("the questions are
too much"): the form is ONE "What happened" box (`notes`) + optional subreddit + optional names to hide; the model works
out the domain and picks the subreddit when empty (the backend still accepts the old separate fields). Notes ->
`RedditPack` = 3 titles (metric, postmortem, tradeoff), a 45-75 s shot list in the 5-beat arc
(cold_open, naive_failure, fix, proof, tradeoffs; callout <= 10 words), a prep checklist (command, data, display with
125-150% zoom, mask) and the first comment (stack, before/after table, limits, one question); a vague idea without
numbers -> `status: need_info` + 3 questions (answers go back in, same record). Rules are enforced IN CODE: `Scrubber`
replaces keys/tokens/passwords/emails/links/IPs/domains and the owner's "names to hide" (Client A, B ...) on this PC
BEFORE the model sees anything (only scrubbed text is sent or saved); `problems()` checks buzzwords, CTA, leaks, beats,
timings, intro, callouts, table/limits/question and that every number is in the owner's input; one repair call, then a
record that still breaks a rule can't reach the calendar. Model = Models tab "Reddit posts" (`llm.reddit_engine`,
also a dropdown on the tab). Records `runs_app/reddit/<id>.json`; `/api/reddit*` (POSTs pass `publish.allowed`).
After recording, "Add to calendar" = ONE Reddit draft (recorded video + picked title + target subreddit, `to_calendar`
-> `social.compose`); the first comment is pasted by hand. Tests: `tests/test_reddit.py`. A hand-edited short's texts
(`save_texts` marks `edited`) now survive a prompt change, not a change of the short (`inp_key`).

**Latest news -> news shorts (OWNER 2026-12-07, inside the Reddit tab, not a tab of its own):** `pipeline/news.py` reads
the FREE public feeds in `config news.feeds` (Hacker News search API, arXiv, Hugging Face, Simon Willison, OpenAI,
Google AI, Databricks, dbt Labs, DuckDB, AWS Big Data / Cloud Financial Management, Azure, GitHub, InfoQ, The New Stack;
owner chose free feeds over Claude web search; Reddit's own feeds answer 429), only the last `news.days` (7) days,
merges the same story from two feeds, then ONE call to the Reddit tab's model (`prompts/news_ideas.md`, schema
`NewsPick`) picks `news.topics` topics, each with source story numbers, why now, an idea and a VIDEO PROMPT (Hook /
What happened / Why it matters / How it works / Numbers to show / The catch / End on). `topic_problems` in code: real
story numbers, no number that is not in its own sources, no links / domains, Reddit word rules; one repair call, a
still-broken topic is dropped. Source links come from the feeds, never the model. Saved in `runs_app/news/latest.json`;
opening the Reddit tab refreshes it when older than `news.refresh_hours` (12), or Refresh (`GET /api/news`,
`POST /api/news/refresh`, one at a time). OWNER 2026-12-07 ("when I tell it to write it starts asking questions...
there should be a video prompt and the short should be made accordingly"; "voice and captions ok, but a different
style than doodling"): a card's "Make the video" shows the editable video prompt + Look (auto | flat | line | blueprint |
cutout, never doodle), then `POST /api/news/make` -> `news.make_project` = a LESSON project with `news: true`
(`project.is_news`): links = the topic's articles, `sources/pasted.txt` = `news_summary` (label "News summary"),
`owner_notes.txt` = the video prompt, `pictures: claude` (no GPU: GPU 1 is often busy here). Then the normal topic-short
flow in Explain a topic (`/api/project/analyse`, brief, script check, video; Desktop\Educational Shorts, approval,
calendar kind "lesson"). Differences from a lesson: stage 01 writes NO teaching notes (facts only from the articles),
03/05 use `news_brief.md` / `news_script.md` (hook, what happened, why it matters, how it works, the numbers, the catch,
payoff; company claims said as claims), 07 uses `house.NEWS_NOTE` (data devices allowed: big-number, bars, compare,
timeline ...; never photo / quote / build: `plan_problems(news=True)`), the owner's art style (never doodle), normal
animation (no self-drawing `look.lesson`); app step names `NEWS_STEPS`. The Reddit form ("Write it") is separate: the
owner's own engineering notes for a screen recording. Tests: `tests/test_news.py`.

**Weekly news scripts (OWNER 2026-12-17, "a ~1 minute script for the top 5 from each category, stored in a folder";
then "one script every day ... total 5 a week"):** `pipeline/newsscripts.py` + `prompts/news_scripts.md`, command
`python -m pipeline news-scripts` (`--daily`, `--domains`, `--per-domain`, `--engine`). Makes NO videos: it reads this
week's feeds once (`news.fetch_all`, so "last week max" is enforced there), then ONE model call (`llm.reddit_engine`)
per category writes up to `news.per_domain` (5) ready-to-record ~1-min voiceover scripts; categories = `reddit.DOMAINS`
(the 5 domains). Each script is checked in code (`script_problems`: numbers only from its sources, no links, no
buzzwords / CTA = the Reddit word rules, ~130-170 word band) with one repair call; a still-broken script is dropped.
Written to `runs_app/news_scripts/<date>/` as one Markdown file per script + `all.md` + `index.json`; a same-day re-run
clears the folder's old scripts first. **OWNER 2026-12-17: one category per weekday, rotating** (`daily_domain`: Mon
Data Engineering, Tue AI Agents, Wed RAG, Thu Cloud Cost, Fri IT Automation; weekend nothing), so `--daily` writes one
script = 5 a week. **News scripts tab (OWNER 2026-12-18, "we show the scripts ... upload the video in front of the script ... automatically go over the self explanatory pipeline"):** Shorts Studio tab "News scripts" (after Self-explanatory videos; also in the public Make videos) = `pipeline/newsvideos.py`: every script of every `runs_app/news_scripts/<date>/index.json`, newest first, with Copy script, Mark as done / Undo, sources, and per script an "Upload my recording" box (phone or computer; always head-out-of-the-box (`newsvideos.TEMPLATE` "out", OWNER 2026-12-30; was the speaker box) + Qwen pictures: OWNER 2026-12-18 "delete the look and the qwen doodles" removed the choices; `?embed=news` = a clean page of its own, its own left-menu item, inline Keep / Discard) -> `/api/news-scripts/attach` (a new selfvid run named after the script) -> `/api/self/upload` -> `/api/news-scripts/queue`. A worker thread in `app.serve` (`newsvideos.tick`, every 15 s) starts the oldest waiting one with `Studio.start_self` only when `studio.busy()` is None (one at a time, the owner's jobs first), then marks it made (+ done) or failed; the video waits for Keep / Discard in the player like every app job. State in `runs_app/news_scripts/videos.json` (keyed "<date>/<file>.md", never cleared by the script writer). Tests: `tests/test_newsvideos.py`. **The n8n trigger** (approach C; the one Phase-2 piece greenlit 2026-12-17 — it only runs this
command, the rest of Phase 2 still waits for "start Phase 2"): the owner's n8n is in Docker (`custom-n8n`, localhost:5678,
Public API JWT in `C:\n8n\ali neightn.txt`), so it can't run host commands — it POSTs instead to
`host.docker.internal:8765/api/news-scripts/run` (app.py `_news_scripts_run`, protected by `CALENDAR_API_KEY`, body
`{"daily": true}`, runs `newsscripts.run`; makes/posts nothing else). Workflow "Daily news script (weekday rotation)"
(id `9h2RlYcrBEYGyC5h`, Schedule Trigger `40 7 * * 1-5` America/New_York → HTTP Request with an httpHeaderAuth credential)
was created via the Public API and is active. The route only loads after the app server restarts. OWNER 2026-12-22 ("move the n8n trigger to 7:40"): the cron is **07:40 ET, not 07:00** — this PC boots at ~07:00 ET each weekday and the n8n container isn't ready until ~07:32, so a 07:00 cron was always missed (n8n never back-fills); by 07:40 the container is reliably up and n8n, not the catch-up net, drives it. The export + README in `C:\n8n\Daily News Script\` match. **Catch-up (OWNER 2026-12-18, after the PC was off at 7:00 and n8n skipped the day):** `newsscripts.catch_up`, a thread in `app.serve` (3 min after start, then every 30 min): on a weekday after 07:00 New York time (`DAILY_AT_ET`, on the folder's UTC date), if that day's `index.json` is missing (`missed_today`), it writes the daily script itself (app_config engines), at most 3 tries a day. Tests:
`tests/test_newsscripts.py`.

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
