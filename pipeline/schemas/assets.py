"""Stage 06: scripts.json -> assets.json (+ audio/<short_id>.wav and audio/<short_id>.words.json)."""

from __future__ import annotations

from typing import Literal

from pipeline.schemas.common import Strict


class TimedWord(Strict):
    word: str  # as written in the script (punctuation kept), so captions show the script's spelling
    start: float
    end: float
    sentence: int  # index into WordTimings.sentences
    matched: bool  # False = time interpolated (the transcriber heard something else here)


class TimedSentence(Strict):
    text: str
    part: Literal["hook", "body", "payoff", "cta"]
    beat: int  # body beat index (0 for hook/payoff/cta)
    start: float
    end: float


class WordTimings(Strict):
    """audio/<short_id>.words.json: the caption source for stage 07."""

    short_id: str
    duration_s: float
    match_ratio: float  # share of script words the transcriber heard; low = TTS mumbled or skipped words
    sentences: list[TimedSentence]
    words: list[TimedWord]


class ShortAssets(Strict):
    short_id: str
    audio: str  # audio/<short_id>.wav (relative to the run dir)
    words: str  # audio/<short_id>.words.json
    duration_s: float
    voice: str  # sample file name, or "chatterbox-default"
    speed_factor: float = 1.0  # global speed-up applied to fit select.max_seconds
    match_ratio: float
    misheard: list[str] = []  # script words the transcriber did not hear
    said_wrong: list[str] = []  # words the voice still did not say right after the retries (pipeline/pronounce.py): listen to them
    music: str | None = None
    broll: list[str] = []


class Assets(Strict):
    shorts: list[ShortAssets]
