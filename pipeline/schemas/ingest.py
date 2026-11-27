"""Stage 01: request.json (input) -> meta.json (output)."""

from __future__ import annotations

from typing import Literal

from pipeline.schemas.common import Strict


class IngestRequest(Strict):
    url: str
    video_id: str
    mode: Literal["original", "clip"] = "original"
    keep_video: bool = False


class Chapter(Strict):
    title: str
    start: float
    end: float


class Meta(Strict):
    video_id: str
    url: str
    title: str
    channel: str
    duration_s: float
    upload_date: str | None = None  # YYYYMMDD as YouTube gives it
    chapters: list[Chapter] = []
    has_youtube_captions: bool = False
    # files written next to meta.json (relative to the run dir)
    audio_file: str = "source.m4a"
    video_file: str | None = None
    info_json_file: str = "source.info.json"
    captions_file: str | None = None
