"""Stage 02: meta.json -> transcript.json (+ transcript.txt for humans).

transcript.json also carries the episode's source info (title, chapters) so stage 03
reads exactly one JSON input.
"""

from __future__ import annotations

from typing import Literal

from pipeline.schemas.common import Strict
from pipeline.schemas.ingest import Chapter


class Word(Strict):
    word: str
    start: float
    end: float


class Segment(Strict):
    start: float
    end: float
    speaker: str  # HOST | GUEST | SPEAKER_n | UNKNOWN
    text: str
    words: list[Word] = []


class SourceInfo(Strict):
    video_id: str
    url: str
    title: str
    channel: str
    duration_s: float
    chapters: list[Chapter] = []


class Transcript(Strict):
    source: SourceInfo
    engine: Literal["whisperx", "youtube", "document"]  # document: a project's files, one segment per paragraph (start = its number)
    language: str
    speaker_roles: dict[str, str] = {}  # raw diarization label -> HOST/GUEST
    segments: list[Segment]
