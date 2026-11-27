"""theme.json: everything visual about one short. Templates read it only through CSS variables."""

from __future__ import annotations

from typing import Literal

from pydantic import Field, field_validator

from pipeline.fonts import FontName
from pipeline.schemas.common import Strict

Hex = str  # "#rrggbb", validated below

TextureKind = Literal["paper", "newsprint", "concrete", "fabric", "riso", "film"]
Motif = Literal["circle", "arch", "window", "blob", "hexagon", "torn"]
PhotoTreatment = Literal["mono_accent", "duotone", "tint"]
Transition = Literal[
    "brush-reveal", "torn-paper", "crack-split", "focus-pull", "motif-iris", "ink-bleed", "fold",
    "brush", "torn", "crack", "ink", "focus", "grow",  # v1 names, kept so older runs still load
]
# meaning of each transition (used in prompts): crack = a problem, brush = building/fixing, focus = a realisation ...
TRANSITION_ALIASES = {"brush-reveal": "brush", "torn-paper": "torn", "crack-split": "crack", "focus-pull": "focus",
                      "motif-iris": "grow", "ink-bleed": "ink"}  # fmt: skip


class Palette(Strict):
    bg_dark: Hex = Field(description="Darkest background tone")
    bg_light: Hex = Field(description="Lightest background tone (paper)")
    feature: Hex = Field(description="Fill for the framed motif shape and panels")
    ink: Hex = Field(description="Darkest colour: text and outlines on light grounds")
    line: Hex = Field(description="Thin line work: ground lines, dividers, diagrams")
    accent: Hex = Field(description="The ONE accent colour (highlighted caption word, key detail)")
    accent2: Hex | None = Field(None, description="Optional second accent, for one key moment only")

    @field_validator("*")
    @classmethod
    def _hex(cls, v):
        if v is None:
            return v
        v = v.strip().lower()
        if len(v) != 7 or v[0] != "#" or any(c not in "0123456789abcdef" for c in v[1:]):
            raise ValueError(f"{v!r} is not a #rrggbb colour")
        return v


class TextureSpec(Strict):
    kind: TextureKind
    strength: float = Field(ge=0.1, le=1.0, description="0.1 barely there - 1.0 strong")


class Typography(Strict):
    display: FontName = Field(description="Hero words, big numbers, quote cards")
    body: FontName = Field(description="Captions")
    label: FontName = Field(description="Tiny labels and annotations")


class Theme(Strict):
    name: str = Field(description="Preset name, or a short slug for a generated theme")
    mood: list[str] = Field(min_length=2, max_length=3, description="2-3 words, e.g. ['warm', 'hopeful', 'earthy']")
    ground: Literal["light", "dark"] = Field(description="Which background the scenes mostly sit on")
    palette: Palette
    texture: TextureSpec
    motif: Motif
    photo_treatment: PhotoTreatment
    typography: Typography
    transitions: list[Transition] = Field(min_length=2, max_length=4)
    cliche_justification: str | None = Field(None, description="Only if the palette uses the topic's cliché colour on purpose: why it fits")
