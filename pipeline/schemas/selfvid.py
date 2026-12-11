"""Self-explanatory video (the owner's own recording, the "Self-explanatory videos" tab): Claude's scene plan."""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from pipeline.schemas.common import Strict

LAYOUTS = ("intro", "picture", "list", "flow", "number", "compare", "chips", "closing")


class SvRow(Strict):
    text: str = Field(description="Short label, at most 32 characters")
    picture: str | None = Field(default=None, description="Id of a picture in `pictures`, or null")
    mark: Literal["x", "check", "none"] = Field(default="none", description="list: a red cross, a green tick or nothing; compare: x = crossed out")
    cue: str = Field(default="", description="A word or short phrase the speaker says when this row should appear (copied from the transcript)")


class SvScene(Strict):
    layout: Literal["intro", "picture", "list", "flow", "number", "compare", "chips", "closing"]
    from_sentence: int = Field(description="Number of the transcript sentence where this scene starts; scenes go in order, the first starts at 0")
    kicker: str = Field(default="", description="Small label at the top, at most 28 characters, or empty")
    headline: str = Field(default="", description="The scene's main line, at most 44 characters")
    highlight: str = Field(default="", description="One word of the headline to colour, or empty")
    cue: str = Field(default="", description="Word or phrase from the transcript when the headline appears")
    picture: str | None = Field(default=None, description="Id of the scene's main picture (intro, picture, number, closing), or null")
    bubble: str = Field(default="", description="intro only: the question in a chat bubble, at most 40 characters")
    rows: list[SvRow] = Field(default_factory=list, description="list: 2-4 rows; flow: 2-3 steps; compare: exactly 2 sides")
    value: str = Field(default="", description="number only: the big number as spoken, e.g. 73% or 3x")
    label: str = Field(default="", description="number only: what the number is, at most 28 characters")
    box: str = Field(default="", description="chips only: the text that is split, at most 36 characters")
    chips: list[str] = Field(default_factory=list, description="chips only: 3-7 short pieces")
    strike: str = Field(default="", description="closing only: the wrong idea shown crossed out, at most 32 characters, or empty")
    note: str = Field(default="", description="Small grey note, e.g. 'Example numbers' when a number is only an illustration; or empty")


class SvPicture(Strict):
    id: str = Field(description="Short id, lowercase letters, digits and _ only")
    brief: str = Field(description="What the picture shows, one or two plain sentences: ONE simple subject, no words, letters or numbers in it, no logos, no real people")
    svg: str | None = Field(default=None, description="Only when asked to draw: a complete <svg> with viewBox 0 0 200 200, else null")


class SelfPlan(Strict):
    title: str = Field(description="The video's title, at most 70 characters, plain words")
    caption: str = Field(description="A post caption in the speaker's voice: 2-4 short lines, no hashtags")
    hashtags: list[str] = Field(description="3-5 hashtags, each starting with #")
    scenes: list[SvScene]
    pictures: list[SvPicture]
