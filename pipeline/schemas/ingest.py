"""Stage 01: request.json (input) -> meta.json (output)."""

from __future__ import annotations

from typing import Literal

from pipeline.schemas.common import Strict


class IngestRequest(Strict):
    url: str
    video_id: str
    mode: Literal["original", "clip", "project"] = "original"  # project: documents in <run>/sources, not a YouTube video
    keep_video: bool = False


class ProjectInfo(Strict):
    """<run>/project.json for a LinkedIn project short (pipeline/project.py): what the owner gave the app."""

    name: str
    perspective: Literal["we", "neutral"] = "we"  # we: Alfa Analytics tells its own project; neutral: a third-person explainer
    audience: str = ""
    links: list[str] = []
    created: str = ""
    pictures: Literal["claude", "mixed", "qwen"] | None = None  # this project's pictures (None = house.pictures); claude = no GPU
    # OWNER 2026-12-04: "lesson" = an educational short that explains a tech / AI / data topic (the "Explain a topic"
    # tab): Claude writes teaching notes first (lesson_notes.md), doodle look (Qwen big pictures + Claude icons), 9:16 only
    kind: Literal["project", "lesson"] = "project"
    level: Literal["beginner", "intermediate", "advanced"] = "beginner"  # a lesson's depth
    # OWNER 2026-12-07: a NEWS short (Reddit tab > Latest news > Make the video): a lesson made from this week's news
    # articles (the links) and the video prompt; no teaching notes from Claude's memory; voice + captions, NOT doodles
    news: bool = False
    art_style: Literal["auto", "flat", "line", "blueprint", "cutout"] = "auto"  # a news short's drawing style (auto: the designer picks, never doodle)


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
