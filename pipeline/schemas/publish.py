"""Stage 09: render.json -> out/manifest.json.  (DRAFT: finalised when stage 09 is built.)"""

from __future__ import annotations

from pipeline.schemas.common import Strict


class ManifestEntry(Strict):
    short_id: str
    file: str
    srt: str
    title: str
    caption: str
    hashtags: list[str]
    duration_s: float
    source_timestamp: str
    source_url: str
    script_text: str
    file_4x5: str | None = None  # LinkedIn project shorts: the 1080x1350 feed version next to the 9:16 file


class Manifest(Strict):
    video_id: str
    title: str
    shorts: list[ManifestEntry]
