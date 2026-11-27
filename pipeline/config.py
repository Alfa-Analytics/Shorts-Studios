"""config.yaml + .env loading. All tunables are validated here; unknown keys fail loudly."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from pipeline import ROOT
from pipeline.errors import ErrorCode, PipelineError


class _Section(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ClaudeCfg(_Section):
    model: str = "opus"
    timeout_s: int = 600


class CodexCfg(_Section):
    """OpenAI Codex (owner request 2026-11-24): the `codex` CLI that ships with the VS Code ChatGPT extension, signed in
    with the owner's ChatGPT account. Called like Claude: a read-only sandbox in an empty folder, the answer as JSON."""
    exe: str = ""  # "" = find it (PATH, then the newest ~/.vscode/extensions/openai.chatgpt-*/bin/.../codex.exe)
    model: str = ""  # "" = Codex's own default model
    timeout_s: int = 900


class LocalCfg(_Section):
    """A local model behind an OpenAI-compatible API (LM Studio). The pipeline never loads or unloads it."""
    base_url: str = "http://127.0.0.1:1234/v1"
    model: str = "qwen/qwen3.8-27b"
    timeout_s: int = 3600
    max_tokens: int = 32768  # reasoning models spend most of this thinking before the answer
    temperature: float = 0.6
    json_schema: bool = True  # constrain the answer to the stage's JSON schema (falls back to free text if refused)
    thinking: bool = True  # false: reasoning_effort "none" (the only switch LM Studio honours for qwen3.8; tested 2026-11-16)
    thinking_off_for: list[str] = []  # prompt files that run with thinking off even when thinking is on (e.g. image_prompts.md)


ENGINE_PARTS = ("analyze", "script", "design", "drawing", "picture", "photo")


class LLMCfg(_Section):
    """Which model does each part. "claude", "codex" / "codex:<model>", "local" (llm.local.model) or "local:<LM Studio model id>"; the four later
    parts may be "" = the same as script_engine. OWNER 2026-11-23: chosen per part in the app's Models tab."""

    analyze_engine: str = "claude"  # stage 03 + the app's topics/pitches
    script_engine: str = "claude"  # stage 05
    design_engine: str = ""  # the motion explainer's scene plan (house plan / studio art direction + storyboard)
    drawing_engine: str = ""  # SVG drawings
    picture_engine: str = ""  # the descriptions Qwen-Image paints from
    photo_engine: str = ""  # picking the guest's frame (needs a model that sees images)
    fallback: bool = False
    claude: ClaudeCfg = ClaudeCfg()
    local: LocalCfg = LocalCfg()
    codex: CodexCfg = CodexCfg()

    @field_validator("analyze_engine", "script_engine", "design_engine", "drawing_engine", "picture_engine", "photo_engine")
    @classmethod
    def _engine(cls, v: str) -> str:
        v = (v or "").strip()
        if v not in ("", "claude", "local", "codex") and not (v.startswith(("local:", "codex:")) and len(v.split(":", 1)[1]) > 0):
            raise ValueError(f"unknown model {v!r}: use claude, codex[:<model>], local or local:<LM Studio model id>")
        return v

    def engine_for(self, part: str) -> str:
        """The model for one part (ENGINE_PARTS); an empty later part follows script_engine."""
        return getattr(self, f"{part}_engine") or self.script_engine or "claude"


class IngestCfg(_Section):
    cookies_file: str = "secrets/youtube_cookies.txt"
    keep_video: bool = False


class TranscribeCfg(_Section):
    source: Literal["whisper", "youtube"] = "whisper"
    model: str = "large-v3"
    # OWNER 2026-11-19: the podcast transcript is only read (summary + moments): no speaker labels, no word timings
    # (-95 s on a 90-min episode). Our narration's captions are aligned separately at stage 06.
    diarize: bool = False
    align: bool = False
    language: str = "en"
    batch_size: int = Field(16, ge=1, le=64)
    compute_type: Literal["float16", "int8_float16", "int8"] = "float16"
    min_free_vram_gb: float = 8.0  # refuse to start if the GPU has less free (shared with LM Studio/llama-server)
    timeout_s: int = 5400


class SelectCfg(_Section):
    shorts_per_video: int = Field(5, ge=1, le=20)
    # OWNER 2026-11-23 (the app): Claude decides how many shorts an episode deserves, 1..shorts_per_video, one per topic
    # with an idea strong enough for its own short; stage 04 then never pads the list by score
    auto_count: bool = False
    min_seconds: int = 30  # length of the finished short (our narration), not of the source moment
    max_seconds: int = 60
    candidates: str = "15-25"  # how many candidate moments stage 03 asks for
    exclude_chapters: list[str] = ["ads?", "sponsors?", "intro", "cold open", "trailer"]  # regexes, full title match, any case
    min_quote_match: float = Field(0.85, ge=0, le=1)  # quote_verbatim must fuzzy-match the transcript this well
    context_seconds: int = 60  # transcript kept either side of a moment for stage 05
    # stage 04 fallback scoring (used to fill the list when an LLM pick was dropped)
    weights: dict[str, float] = {"hook_potential": 0.45, "emotional_intensity": 0.25, "standalone": 0.30}
    same_topic_penalty: float = 3.0
    extra_moments: list[str] = []  # moment ids (analysis.json) the producer wants as the next shorts, before any fill by score


class ScriptCfg(_Section):
    words_per_second: float = 2.5  # narration pace used for the word budget (select.min/max_seconds)
    max_sentence_words: int = 14
    max_quote_words: int = 15
    max_overlap: float = Field(0.15, ge=0, le=1)  # share of 5-word runs also found in the source transcript
    banned_phrases: list[str] = [
        "in this video", "let's dive in", "dive into", "buckle up", "game changer", "game-changer",
        "without further ado", "smash that", "in today's world", "it's important to note",
    ]  # fmt: skip
    repair_rounds: int = Field(1, ge=0, le=3)  # extra LLM calls to fix scripts that break the hard rules


class ThemeCfg(_Section):
    # auto: the script stage designs a theme per short (validated, regenerated if it fails, then nearest preset)
    # <preset name>: that preset for every short (themes/presets/<name>.json); random-preset: one per episode
    mode: str = "auto"
    regenerate_attempts: int = Field(1, ge=0, le=3)
    # the producer's colour request (owner, 2026-11-16: "brown and cream"): the art director must build the palette from
    # these colours, and the "differ from the episode's other shorts" rule is off for them. Applies to the shorts in
    # colors_shorts, or to every short when that list is empty.
    colors: str = ""
    colors_shorts: list[str] = []

    def colors_for(self, short_id: str) -> str:
        return self.colors.strip() if self.colors.strip() and (not self.colors_shorts or short_id in self.colors_shorts) else ""


class VoiceCfg(_Section):
    # OWNER 2026-11-23: the narrator is Qwen3-TTS preset speaker "Aiden" (workers/qwen_tts); chatterbox = cloned sample
    engine: Literal["chatterbox", "qwen"] = "chatterbox"
    qwen_speaker: str = "Aiden"
    qwen_instruct: str = ""  # optional delivery note for the Qwen preset voice ("" = its natural read)
    # Qwen sampling (model defaults 0.9 / 0.9 / top_k 50): lower = steadier, cleaner voice, fewer warbles (2026-11-23)
    qwen_temperature: float = Field(0.7, ge=0.1, le=1.5)
    qwen_subtalker_temperature: float = Field(0.45, ge=0.1, le=1.5)
    qwen_top_k: int = Field(25, ge=1, le=200)
    sample: str = "assets/voice/me.wav"
    allow_default_voice: bool = True  # no sample yet -> Chatterbox's built-in voice (logged as a warning)
    speed_jitter: float = Field(0.03, ge=0, le=0.15)
    pause_ms_after_hook: int = 500
    pause_ms: tuple[int, int] = (250, 400)  # random pause between other sentences
    lead_in_ms: int = 150
    tail_ms: int = 700
    exaggeration: float = Field(0.5, ge=0, le=2)  # Chatterbox emotion; higher = more animated
    cfg_weight: float = Field(0.5, ge=0, le=1)  # lower = slower, more deliberate delivery
    temperature: float = 0.8
    seed: int = 1234
    loudness_lufs: float = -16.0
    music_db: float = -22.0
    max_speedup: float = 1.08  # if a voiceover runs past select.max_seconds, speed it up at most this much
    min_free_vram_gb: float = 6.0
    timeout_s: int = 1800


class VideoCfg(_Section):
    width: int = 1080
    height: int = 1920
    fps: int = 30
    caption_style: str = "word-highlight"
    template: Literal["house", "studio", "collage", "kinetic"] = "studio"
    render_quality: Literal["draft", "looks", "delivery"] = "looks"
    render_timeout_s: int = 1800


class StudioCfg(_Section):
    """The animation studio (video.template: studio): S1 art direction, S2 storyboard, S3 assets, S4 compositor,
    S5 art-director review. S1-S4 run in stage 07, S5 in stage 08 after the first render."""

    # hybrid: real physical things are FLUX 3D renders (cutout layers), maps/diagrams/labelled things are Claude drawings
    # (illustration layers); claude: Claude draws everything (SVG); flux: everything is a FLUX picture
    images: Literal["hybrid", "claude", "flux"] = "hybrid"
    # OWNER 2026-11-20: ONE Claude try each for S1 art direction and S2 storyboard (retries cost ~3.5 min and the
    # Sanders short's 2 storyboard retries fixed nothing); problems left over are logged and shown in the storyboard
    art_attempts: int = Field(1, ge=1, le=3)
    storyboard_attempts: int = Field(1, ge=1, le=3)
    photo_model: Literal["qwen", "flux"] = "qwen"  # engine for real-thing renders: Qwen-Image (better, slower) | FLUX.1 schnell
    # Lightning LoRA (owner, 2026-11-16: permanent): 8 steps, true_cfg_scale locked to 1.0, NO negative prompt. The
    # exclusions then live at the end of the positive prompt as lightning_guardrails (positive wording only: naming a
    # thing after "no" makes Qwen paint it, s01 test 2026-11-13).
    lightning: bool = True
    lightning_guardrails: str = ("Sharp focus, crisp clean detail, clean minimalist surfaces, plain unbranded blank objects, smooth "
                                 "unmarked walls, hulls, signs and screens, uncluttered composition.")
    # one switch (owner, 2026-11-15: "better quality"): high = 3 art-review rounds fixing every scene under 4/5 and the
    # "delivery" video encode; fast = the settings as written. Pictures follow `lightning` in both (Lightning is permanent).
    quality: Literal["high", "fast"] = "fast"
    # look of the scene pictures AND the drawings: 3d (detailed 3D renders + 3D-shaded drawings) | 2d (flat 2D
    # editorial illustrations + flat drawings). Owner switched 2d -> 3d on 2026-11-15.
    picture_style: Literal["3d", "2d"] = "3d"
    # the same bold shorts-style type in every short (owner, 2026-11-15): captions + headline bar, and big numbers;
    # colours still come from each short's theme. Any family in pipeline/fonts.py.
    # how one scene gives way to the next: cut (clean cut on the beat, owner 2026-11-15) | camera (3D camera moves)
    transitions: Literal["cut", "camera"] = "cut"
    caption_font: str = "Montserrat"
    number_font: str = "Anton"
    image_multi_gpu: bool = True  # split a picture batch over both GPUs when the second one has the free memory
    image_gpu: int | None = None  # pin picture work (Qwen + CLIP search) to this GPU; None = the card with the most free memory
    visuals: Literal["literal", "metaphor"] = "literal"  # literal: every scene shows what its words are about
    depth: Literal["3d", "flat"] = "3d"  # 3d: layers stand at depths in a perspective stage the camera moves through
    captions: Literal["kinetic3d", "quiet"] = "kinetic3d"  # kinetic3d: words flip in, the spoken word pops, key words big
    review_rounds: int = Field(2, ge=0, le=3)  # S5: Claude scores every scene's frame; weak scenes are redone, re-rendered
    min_score: int = Field(3, ge=1, le=5)  # scenes scoring below this (1-5) are redone
    review_min_gain: float = 0.1  # stop the fix rounds when a round raises the best mean by less than this (or lowers it)
    review_focus: int = 3  # rounds after the first redo only this many of the lowest-scoring weak scenes (0 = all weak scenes)
    library_search: bool = True  # reuse library assets by meaning (CLIP) before generating
    library_reuse_text: float = 0.95  # text match needed to reuse a library picture (lower = reuse looser matches)
    library_any_style: bool = False  # true: reuse pictures made for other shorts' themes (they are regraded to this one)
    image_min_free_vram_gb: float = 14  # FLUX.1 schnell FP8 + BiRefNet peak ~16 GB with CPU offload
    image_timeout_s: int = 3600
    # wan: every scene render (photo layer) becomes a short moving clip with Wan 2.2 TI2V-5B (first frame = the render).
    # OFF: the owner stopped it and had the Wan weights deleted on 2026-11-14 ("simple HyperFrames + Qwen-Image"); turning
    # it on again needs workers/qwen/download_wan.py (19 GB) and the owner's OK.
    video_ai: Literal["off", "wan"] = "off"
    motion_steps: int = Field(30, ge=10, le=50)
    motion_min_rate: float = Field(0.75, ge=0.4, le=1.0)  # a clip may be slowed to this to fill its scene; else it is made longer
    motion_min_free_vram_gb: float = 15  # Wan 2.2 Q8 + offload peaked at 13.4 GB


HouseFont = Literal["anton", "montserrat", "space-grotesk", "fraunces", "instrument-serif", "dm-sans", "inter", "eb-garamond",
                    "ibm-plex-mono", "jetbrains-mono"]  # fmt: skip


class HouseCfg(_Section):
    """Motion explainer (pipeline/house.py, `python -m pipeline house`)."""

    # OWNER 2026-11-24: the visual structure. explainer = cards, headlines and drawings on a plain ground; fullscreen =
    # every scene one full-screen 9:16 Qwen painting with a slow camera move, a bold headline and captions on top.
    # The app can choose it per short (design_choice.json "format").
    format: Literal["explainer", "fullscreen"] = "explainer"

    # mixed (OWNER 2026-11-18): Claude draws icons/maps/panorama/annotated pieces, Qwen paints wide/square pictures in the
    # look's style from Claude's briefs; claude: every picture is a Claude SVG drawing; qwen: see qwen_style
    pictures: Literal["mixed", "claude", "qwen"] = "mixed"
    # qwen pictures: "cutout" = Claude's cut-paper drawing style (s03) with a strict prompt; "free" = Claude picks a style per short
    # "drawing" (OWNER 2026-11-18) = Qwen draws in the look's own art style from a detailed brief Claude writes per picture
    qwen_style: Literal["drawing", "cutout", "free"] = "drawing"
    # Claude checks every Qwen drawing and rejected ones are redrawn once. OWNER 2026-11-18: no reviews -> off
    review_drawings: bool = False
    # OWNER 2026-11-20: the guest's REAL photo (a frame of the episode's own video, picked by Claude, never generated) in
    # quote scenes and, in new designs, where the guest is introduced (pipeline/speaker.py)
    speaker_photo: bool = True
    # OWNER 2026-11-21: a proper ending: ~2.6 s after the last word the captions and the title strip clear, the last card
    # stays, a soft closing hit, the music fades out, and the follow line with the channel logo (no source credit)
    outro: bool = True
    outro_seconds: float = Field(2.6, ge=1.0, le=6.0)
    outro_text: str = "Follow Alfa Analytics for more"  # on the closing scene, under the logo
    # OWNER 2026-11-21: the closing scene has its own voice line (the channel voice, made once per wording and reused)
    outro_line: str = "If you want to hear more about this, follow Alfa Analytics for more."
    outro_logo: str = "assets/brand/alfa_analytics_logo.svg"  # on light grounds
    outro_logo_dark: str = "assets/brand/alfa_analytics_logo_light.svg"  # on dark grounds (white lettering)
    fixed_text: bool = True  # OWNER 2026-11-18: one text style for every short (below); Claude designs everything else
    headline_font: HouseFont = "fraunces"
    body_font: HouseFont = "dm-sans"
    quote_font: HouseFont = "eb-garamond"
    captions: Literal["pop", "highlight", "karaoke", "block"] = "highlight"
    caption_case: Literal["upper", "sentence"] = "sentence"


class AssetsCfg(_Section):
    music_dir: str = "assets/music"
    broll: Literal["none", "pexels"] = "none"


class GpusCfg(_Section):
    transcribe: int = 0
    voice: int = 1
    voice_transcribe: int = 1


class StorageCfg(_Section):
    keep_source_audio_days: int = 7


class Config(_Section):
    mode: Literal["original", "clip"] = "original"
    llm: LLMCfg = LLMCfg()
    ingest: IngestCfg = IngestCfg()
    transcribe: TranscribeCfg = TranscribeCfg()
    select: SelectCfg = SelectCfg()
    script: ScriptCfg = ScriptCfg()
    theme: ThemeCfg = ThemeCfg()
    voice: VoiceCfg = VoiceCfg()
    video: VideoCfg = VideoCfg()
    studio: StudioCfg = StudioCfg()
    house: HouseCfg = HouseCfg()
    assets: AssetsCfg = AssetsCfg()
    gpus: GpusCfg = GpusCfg()
    storage: StorageCfg = StorageCfg()
    runs_dir: str = "runs"

    @model_validator(mode="after")
    def _quality_preset(self):
        if self.studio.quality == "high":
            self.studio.min_score = max(self.studio.min_score, 4)
            self.video.render_quality = "delivery"
        return self

    def path(self, rel: str) -> Path:
        """Resolve a config path relative to the repo root."""
        p = Path(rel)
        return p if p.is_absolute() else ROOT / p

    @property
    def runs_path(self) -> Path:
        return self.path(self.runs_dir)


def load_config(path: str | Path | None = None) -> Config:
    path = Path(path) if path else ROOT / "config.yaml"
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        return Config.model_validate(data)
    except FileNotFoundError as e:
        raise PipelineError(ErrorCode.CONFIG_ERROR, f"config file not found: {path}") from e
    except ValidationError as e:
        raise PipelineError(ErrorCode.CONFIG_ERROR, f"invalid {path.name}:\n{e}") from e


def load_dotenv(path: str | Path | None = None) -> dict[str, str]:
    """Minimal .env loader (KEY=VALUE lines). Real environment variables win."""
    path = Path(path) if path else ROOT / ".env"
    loaded: dict[str, str] = {}
    if not path.exists():
        return loaded
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        key, val = key.strip(), val.strip().strip('"').strip("'")
        if val and key not in os.environ:
            os.environ[key] = val
            loaded[key] = val
    return loaded
