"""Stage 04: analysis.json -> selection.json.

Each short carries its ~3 minutes of surrounding transcript so stage 05 reads one input.
"""

from __future__ import annotations

from pipeline.schemas.analysis import Moment
from pipeline.schemas.common import Strict
from pipeline.schemas.transcript import SourceInfo


class SelectedShort(Strict):
    short_id: str  # e.g. s01
    moment: Moment
    angle: str
    reason: str
    score: float | None = None
    context_text: str  # transcript.txt-style lines around the moment


class Selection(Strict):
    source: SourceInfo
    shorts: list[SelectedShort]
