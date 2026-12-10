"""Stage 08: compose.json -> render.json (+ out/<short_id>.mp4 and out/<short_id>.contact.jpg)."""

from __future__ import annotations

from pipeline.schemas.common import Strict


class RenderedShort(Strict):
    short_id: str
    mp4: str  # relative to the run dir
    contact_sheet: str
    duration_s: float
    width: int
    height: int
    fps: float
    video_codec: str
    audio_codec: str | None
    has_audio: bool
    size_mb: float
    render_s: float
    problems: list[str] = []  # failed ffprobe checks (empty = good)
    review: dict | None = None  # studio S5: mean score per round, weak scenes left, cost
    mp4_4x5: str | None = None  # LinkedIn project shorts: the 1080x1350 version (relative to the run dir)


class Render(Strict):
    shorts: list[RenderedShort]
