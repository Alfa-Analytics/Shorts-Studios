"""Stage 05: selection.json -> scripts.json (+ themes/<short_id>.json).

Script v2 (collage style): one visual METAPHOR per short, one SCENE per spoken sentence (template + tiny label +
the cut-out subjects it needs), and a THEME (schemas/theme.py) when theme.mode is auto.
`visual_beats` is the v1 (kinetic template) format, kept so old runs still compose.
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field
from pydantic.json_schema import SkipJsonSchema

from pipeline.schemas.common import Strict
from pipeline.schemas.theme import Theme, Transition
from pipeline.schemas.transcript import SourceInfo

SceneTemplate = Literal["hero", "compare", "multiply", "diagram", "grid", "hand", "number", "quote"]


class VerbatimQuote(Strict):
    text: str
    attribution: str


class VisualBeat(Strict):
    """v1 (kinetic) scene switch. `starts_at` is the first words of the sentence where it begins."""

    starts_at: str
    template: Literal["kinetic", "quote", "stat", "broll"]
    keywords: list[str] = []
    stat_value: str | None = None
    broll_query: str | None = None


class Metaphor(Strict):
    name: str = Field(description="The one visual world of this short, e.g. 'a roulette table'")
    mapping: str = Field(description="What stands for what, e.g. 'leaders = gamblers, gas prices = chips, the election = the bookie'")


class Subject(Strict):
    key: str = Field(description="Reusable library key, lowercase-hyphenated, generic: 'casino-chip-stack', 'hand-open-palm'")
    prompt: str = Field(description="Neutral description of ONE photographic cut-out object on a plain background. No faces, logos, brands, text")
    label: str | None = Field(None, description="Optional tiny label under this subject (<= 3 words)")


class Scene(Strict):
    starts_at: str = Field(description="First 3-6 words of the sentence where this scene starts, copied exactly from the script")
    template: SceneTemplate
    label: str = Field(description="Tiny label above the subject, <= 4 words (mono caps on screen)")
    subjects: list[Subject] = Field(default=[], max_length=6)
    number: str | None = Field(None, description="number template only: the number as spoken in the script, e.g. '43 days'")
    nodes: list[str] = Field(default=[], max_length=5, description="diagram template only: 2-5 short node labels")
    transition: Transition = Field(description="How this scene enters; must be one of the theme's transitions")


class Script(Strict):
    short_id: str
    title: str
    hook: str = Field(description="<= 2 sentences, spoken in the first 3 seconds")
    hook_options: list[str] = Field(default=[], max_length=3, description="2 other hooks for this short that open differently (the owner may pick one)")
    body: list[str] = Field(min_length=3, max_length=6)
    payoff: str
    cta: str | None = None
    verbatim_quote: VerbatimQuote | None = None
    metaphor: Metaphor | None = None
    scenes: list[Scene] = []
    theme: Theme | None = Field(None, description="Only when asked to design themes (theme mode auto); otherwise null")
    visual_beats: list[VisualBeat] = []
    caption: str
    hashtags: list[str]
    # OWNER 2026-12-09 (a word said wrong, e.g. "He" for "You"): a re-take of the same words = another voice seed for
    # this short (`video_edit.prepare_remake(retake=True)` adds 1). Not in the schema the LLM sees.
    voice_seed: SkipJsonSchema[int] = 0


class HookIdea(Strict):
    text: str = Field(description="The hook, spoken: 1-2 sentences, 9-24 words")
    formula: str = Field(description="The id of the formula it uses, e.g. 'contrarian-flip'")


class ScriptDraft(Script):
    """What the LLM writes: a Script + its five hooks (kept beside scripts.json, see pipeline/hooks.py)."""

    hooks: list[HookIdea] = Field(default=[], max_length=6, description="Five hooks, best first, each with a different formula; the first is `hook`")


class ScriptsLLMOutput(Strict):
    scripts: list[ScriptDraft]


class ScriptLint(Strict):
    word_count: int
    seconds_est: float
    longest_sentence: int
    overlap: float  # share of 5-word runs also in the source transcript
    errors: list[str] = []  # hard-rule violations left after the repair round(s)
    warnings: list[str] = []


class Scripts(Strict):
    source: SourceInfo
    scripts: list[Script]
    lint: dict[str, ScriptLint] = {}
    themes: dict[str, Theme] = {}  # short_id -> the theme compose uses (also written to themes/<short_id>.json)
    theme_source: dict[str, str] = {}  # short_id -> "generated" | "repaired" | "preset:<name>" | "fallback:<name>"
    backend: str
