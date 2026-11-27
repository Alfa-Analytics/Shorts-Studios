"""The studio (replaces the visual stages): S1 art direction -> theme.json, S2 storyboard -> scene_graph.json.

Everything here is designed per short by Claude from the short's content; nothing is topic-specific in code.
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from pipeline.schemas.common import Strict
from pipeline.schemas.theme import Theme

LayoutTemplate = Literal[
    "hero", "split-compare", "multiply-grid", "diagram", "labelled-grid", "object-presented", "big-number", "quote", "sequence", "zoom-detail"
]
LayerType = Literal["texture", "motif", "photo", "cutout", "illustration", "svg", "text", "clip"]
Motion = Literal[
    "slow-push", "drift", "breathe", "scale-in", "slide-in-left", "slide-in-right", "slide-in-up", "slide-in-down", "fade-up",
    "draw-on", "multiply-grid", "stagger-in", "orbit", "pop-soft", "settle", "rise", "sink", "none",
]  # fmt: skip


# ---------------------------------------------------------------- S1 art direction


class MetaphorScores(Strict):
    clarity: int = Field(ge=1, le=10, description="Would a muted viewer get the idea from the pictures alone?")
    visual_potential: int = Field(ge=1, le=10, description="Can it carry 6-12 different, photographable scenes?")
    freshness: int = Field(ge=1, le=10, description="10 = surprising and specific; 1 = the obvious stock image for this topic")


class MetaphorCandidate(Strict):
    name: str = Field(description="The visual world, e.g. '<one concrete world>'")
    mapping: str = Field(description="What stands for what: '<idea A> = <object>, <idea B> = <object>, ...'")
    scene_ideas: list[str] = Field(min_length=6, max_length=12, description="6-12 one-line scenes this world can show")
    scores: MetaphorScores
    weakness: str = Field(description="Its biggest risk, honestly")


class ArtDirection(Strict):
    """S1 output: 3 metaphor candidates, the pick, and the theme designed around it."""

    candidates: list[MetaphorCandidate] = Field(min_length=3, max_length=3)
    chosen: int = Field(ge=0, le=2, description="Index of the chosen candidate")
    why_chosen: str
    theme: Theme


# ---------------------------------------------------------------- S2 storyboard


class Layer(Strict):
    id: str = Field(description="Unique in the scene: bg, frame, obj1, line1, label ...")
    type: LayerType
    motion: Motion = "none"
    at: float | None = Field(None, description="Seconds from the SHORT's start when this layer's motion starts (default: scene start)")
    # photo / cutout / illustration / clip
    asset_query: str | None = Field(None, description="photo: the whole scene as a cinematographer's shot; cutout/illustration: ONE object "
                                     "described plainly, generic, no faces/logos/text")
    consistency_key: str | None = Field(None, description="Same object across scenes -> same key (lowercase-hyphenated)")
    variant: str | None = Field(None, description="State of the recurring object in this scene: 'base', 'cracked', 'opened', 'at night' ...")
    placement: Literal["center", "left", "right", "top", "bottom", "inside-frame", "foreground", "background"] | None = None
    label: str | None = Field(None, description="cutout/illustration: who or what it is, 1-3 words, shown under it")
    # svg line art written by Claude (1080x1920 canvas)
    svg_d: str | None = Field(None, description="svg: SVG path data in 1080x1920 canvas coordinates (M/L/C/Q/A/Z only)")
    stroke: Literal["line", "ink", "accent"] | None = Field(None, description="svg: which theme colour draws it")
    # text
    text: str | None = Field(None, description="text: the scene's headline, 2-6 words stating its point (big-number: the number + unit)")


class StoryScene(Strict):
    scene: int
    start: float
    end: float
    voice: str = Field(description="The exact words spoken during this beat")
    template: LayoutTemplate
    transition_in: str = Field(description="One of the theme's transitions")
    muted_reading: str = Field(description="What a viewer with the sound OFF understands from the picture alone")
    layers: list[Layer] = Field(min_length=2, max_length=5)


class SceneGraph(Strict):
    short_id: str
    metaphor: str
    scenes: list[StoryScene]


# ---------------------------------------------------------------- S5 art-director review


class SceneScore(Strict):
    scene: int
    score: int = Field(ge=1, le=5, description="1 broken, 2 weak, 3 acceptable, 4 good, 5 excellent")
    problems: list[str] = Field(default_factory=list, description="What is wrong in the FRAME, concretely (empty if none)")
    reject_assets: list[str] = Field(default_factory=list, description="Layer ids whose generated picture itself is bad "
                                     "(garbled text or letters, deformed object, wrong object, a face): it is regenerated")


class ArtReview(Strict):
    scores: list[SceneScore] = Field(description="One entry per scene shown, in order")
    fixes: list[StoryScene] = Field(default_factory=list, description="A full replacement for EVERY scene scoring below the "
                                    "bar: same scene number, start, end and voice; better template/layers/assets")
    summary: str = Field(description="One or two sentences: the short's biggest visual weakness overall")



# ---------------------------------------------------------------- S3 drawings (studio.images: claude)


class SvgAsset(Strict):
    id: str = Field(description="The element id given in the request, e.g. e0")
    svg: str = Field(description="One complete <svg ...viewBox=\"0 0 1000 1000\">...</svg> drawing")


class SvgBatch(Strict):
    assets: list[SvgAsset]


# ---------------------------------------------------------------- S2b picture prompts (Claude writes the image prompts)


class PicturePrompt(Strict):
    id: str = Field(description="The picture id given in the request")
    prompt: str = Field(description="The exact text-to-image prompt: 1-3 sentences, what is visible, no style or colours")


class PicturePromptSet(Strict):
    prompts: list[PicturePrompt]
