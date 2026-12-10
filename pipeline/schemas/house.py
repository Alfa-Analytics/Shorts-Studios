"""Motion-explainer plan (pipeline/house.py): one Claude call designs a short's look, its drawings and its scenes."""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from pipeline.schemas.common import Strict

HEX = r"^#[0-9A-Fa-f]{6}$"
Font = Literal["anton", "montserrat", "space-grotesk", "fraunces", "instrument-serif", "dm-sans", "inter", "eb-garamond", "ibm-plex-mono", "jetbrains-mono"]
Device = Literal["photo", "headline", "big-number", "blocks", "hero", "gauge", "list", "compare", "bars", "timeline", "steps", "map", "quote", "question", "endcard",
                 "annotate", "zoom", "scale", "units", "stack", "build", "flow"]  # stack/build/flow: LinkedIn project shorts only
Region = Literal["top-left", "top", "top-right", "left", "center", "right", "bottom-left", "bottom", "bottom-right"]
ArtStyle = Literal["line", "doodle", "flat", "blueprint", "cutout"]


class Palette(Strict):
    bg: str = Field(pattern=HEX, description="Background of the whole video")
    ink: str = Field(pattern=HEX, description="Main text and lines; contrast >= 4.5 on bg and on card")
    accent: str = Field(pattern=HEX, description="The ONE highlight colour; contrast >= 3 on bg and on card")
    muted: str = Field(pattern=HEX, description="Secondary lines, empty states, background pattern; contrast >= 1.6 on bg")
    card: str = Field(pattern=HEX, description="Fill of cards and panels (may equal bg when cards are 'none')")


class Look(Strict):
    name: str = Field(description="2-4 words naming the look")
    why: str = Field(description="One sentence: why this look suits THIS short's subject and tone")
    palette: Palette
    headline_font: Font
    body_font: Font
    quote_font: Font
    art_style: ArtStyle
    texture: Literal["paper", "newsprint", "concrete", "fabric", "riso", "film", "halftone", "scanlines", "none"]
    background: Literal["panorama", "dots", "shapes", "plain"]  # no "grid": owner 2026-11-18
    cards: Literal["soft", "outline", "flat", "none"]
    motion: Literal["snappy", "smooth", "bouncy", "mechanical", "drift"]
    transition: Literal["pop", "slide", "wipe", "zoom", "flip", "blur"]
    captions: Literal["pop", "highlight", "karaoke", "block"]
    caption_case: Literal["upper", "sentence"]
    score: Literal["pulse", "pad", "tick", "drone", "none"]
    align: Literal["center", "left", "right"] = Field(description="Structure: horizontal alignment of every scene's content and the captions")
    anchor: Literal["top", "middle", "bottom"] = Field(description="Structure: where the content sits vertically in its area")
    caption_position: Literal["top", "low", "bottom"] = Field(description="Structure: captions near the top, at ~68% height, or near the bottom")
    chrome: Literal["none", "progress", "header", "frame"] = Field(
        description="Structure: a persistent element over the whole short: none or an inset page frame with corner marks "
        "(progress and header are retired, OWNER 2026-12-07: they render as none)")
    picture_style: Literal["flat", "papercut", "painted", "line"] | None = Field(  # OWNER 2026-11-28: no 3d / clay
        default=None, description="Only when pictures are rendered by the image model: the rendering style of every picture")


Role = Literal["bg", "ink", "accent", "muted", "card"]


class PartColor(Strict):
    part: str = Field(description="A part of the picture, e.g. 'the hull', 'the water', 'the roof'")
    color: Role = Field(description="The palette colour that paints it")


class ArtPiece(Strict):
    id: str = Field(description="Short snake_case id the scenes refer to")
    kind: Literal["panorama", "wide", "square", "icon", "map", "tall"]
    description: str = Field(description="What to draw: concrete things only, no text, no real people, logos or landmarks")
    colors: list[PartColor] | None = Field(default=None, description="Only for rendered pictures: which palette colour paints each main part")
    backdrop: Role | None = Field(default=None, description="Only for rendered pictures: the plain backdrop colour behind the subject")


class Sfx(Strict):
    t: float = Field(description="Absolute time in seconds")
    kind: Literal["whoosh", "impact", "pop", "tick"]


class Item(Strict):
    label: str | None = None
    note: str | None = Field(default=None, description="stack/flow only: <= 28 characters, what this tool does in the build")
    art: str | None = Field(default=None, description="An art id (icon or square)")
    value: float | None = None
    at: float = Field(description="Absolute time the item appears (a spoken word's start)")


class Side(Strict):
    label: str
    art: str | None = Field(default=None, description="An art id (square, icon or map)")
    value: str | None = Field(default=None, description="Short big text instead of art, e.g. a number with its unit")


class Callout(Strict):
    label: str = Field(description="<= 18 characters: the part's name")
    region: Region = Field(description="Where that part is in the picture")
    at: float = Field(description="Absolute time the callout appears (its word)")


class Scene(Strict):
    scene: int
    start: float
    end: float
    device: Device
    variant: str | None = Field(default=None, description="The device's layout variant (see the device list); null = its first variant")
    text: str | None = None
    accent: str | None = Field(default=None, description="A word or two inside the text to colour with the accent")
    swap_text: str | None = None
    swap_at: float | None = None
    label: str | None = None
    value: float | None = None
    decimals: int | None = None
    prefix: str | None = None
    suffix: str | None = None
    at: float | None = None
    art: str | None = None
    items: list[Item] | None = None
    left: Side | None = None
    right: Side | None = None
    symbol: str | None = None
    right_at: float | None = None
    lo: str | None = None
    hi: str | None = None
    gauge_from: float | None = None
    gauge_to: float | None = None
    solid: int | None = None
    dashed: int | None = None
    total: int | None = None
    block_times: list[float] | None = None
    quote: str | None = None
    attribution: str | None = None
    attribution_at: float | None = None
    lines: list[str] | None = None
    callouts: list[Callout] | None = None
    focus: Region | None = None
    captions: list[str] = Field(default_factory=list, description="2-4 word chunks of the spoken words, in order; *one* keyword per chunk")
    sfx: list[Sfx] = Field(default_factory=list)


DrawRole = Literal["ink", "muted", "tint", "accent"]


class DrawColor(Strict):
    part: str = Field(description="A part of the picture, e.g. 'the hull', 'the roof'")
    color: DrawRole


class PictureBrief(Strict):
    id: str
    view: str = Field(description="The viewpoint in a few words")
    picture: str = Field(description="60-120 words: the drawing element by element, with shapes, counts and positions")
    colors: list[DrawColor] = Field(description="2-5 main parts and the palette role painting each; accent on one part at most")


class PictureBriefs(Strict):
    """house_picture.md: Claude's brief for every picture the image model draws (house.qwen_style: drawing)."""

    pictures: list[PictureBrief]


class PictureVerdict(Strict):
    id: str
    ok: bool
    problem: str | None = Field(default=None, description="What is wrong, in a few words (when not ok)")
    picture: str | None = Field(default=None, description="The rewritten 60-120 word brief (when not ok)")


class PictureReview(Strict):
    """house_picture_review.md: Claude's verdict on every Qwen drawing."""

    verdicts: list[PictureVerdict]


class PictureChoice(Strict):
    id: str
    better: Literal["first", "second"]
    why: str = Field(description="A few words: what decided it")


class PicturePick(Strict):
    """house_picture_pick.md: after a redraw, the better of the two drawings of each picture."""

    choices: list[PictureChoice]


class SpeakerPick(Strict):
    """speaker_pick.md: the frame of the episode's video that shows the guest best (pipeline/speaker.py)."""

    best: int | None = Field(description="1-based number of the best frame; null when no frame shows the guest")
    box: list[float] = Field(default_factory=list, description="x0, y0, x1, y1 of the guest's face (hairline to chin), fractions 0-1")
    name: str = Field(description="The guest's name as viewers know it")
    role: str = Field(description="1-3 words, e.g. 'investor'")
    reason: str = ""


class HousePlan(Strict):
    look: Look
    art: list[ArtPiece]
    scenes: list[Scene]


class TextChange(Strict):
    scene: int
    field: str = Field(description="The text's field exactly as listed for that scene, e.g. 'text', 'label', 'items.1.label'")
    text: str = Field(description="The new text; within the field's max characters")


class CaptionChange(Strict):
    scene: int
    chunk: int = Field(description="0-based index of the caption line in that scene's captions")
    text: str = Field(description="The caption line as it should read (the same spoken words, spelling / casing fixed)")


class ColorChange(Strict):
    role: Role
    color: str = Field(pattern=HEX)


class Redraw(Strict):
    art: str = Field(description="A picture id with can_redraw true")
    description: str = Field(description="10-400 characters: what the new picture shows; concrete things only, no text, no real people, logos or landmarks")


class SpokenScript(Strict):
    hook: str
    body: list[str] = Field(description="3-6 middle parts")
    payoff: str
    cta: str | None = None


class EditSuggestion(Strict):
    """video_edit.md: the supervisor's request turned into the Videos editor's edits (pipeline/video_edit.py)."""

    reply: str = Field(description="1-3 plain sentences to the supervisor: what you changed (scene numbers) and anything you could not do")
    texts: list[TextChange] = Field(default_factory=list)
    captions: list[CaptionChange] = Field(default_factory=list)
    colors: list[ColorChange] = Field(default_factory=list)
    remove_scenes: list[int] = Field(default_factory=list)
    trim_start: float | None = Field(default=None, description="Seconds to cut off the start (null = keep as now)")
    trim_end: float | None = Field(default=None, description="Seconds to cut off the end (null = keep as now)")
    redraw: list[Redraw] = Field(default_factory=list)
    script: SpokenScript | None = Field(default=None, description="ONLY when the spoken words must change: the whole new script")
    cannot: list[str] = Field(default_factory=list, description="Parts of the request this editor can't do, in a few words each")
