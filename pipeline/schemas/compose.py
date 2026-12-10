"""Stage 07: assets.json (+ scripts.json, words.json) -> compose.json; one HyperFrames project per short."""

from __future__ import annotations

from pipeline.schemas.common import Strict


class Composition(Strict):
    short_id: str
    path: str  # project dir relative to the run dir (index.html inside)
    path_4x5: str | None = None  # LinkedIn project shorts: the same short built at 1080x1350 (rendered to out/<sid>.4x5.mp4)
    duration_s: float
    fps: int
    templates: list[str]  # templates actually used
    templates_requested: list[str] = []  # what the script's visual beats asked for
    beats: int = 0
    cards: int = 0  # quote / stat cards
    pops: int = 0
    caption_groups: int = 0
    theme: str | None = None  # collage: the theme it rendered with
    scenes: list[dict] = []  # collage: scene id, template, transition, start, duration
    lint_ok: bool = False  # `hyperframes check` passed with no errors
    lint_errors: list[str] = []
    lint_warnings: list[str] = []


class Compose(Strict):
    compositions: list[Composition]
