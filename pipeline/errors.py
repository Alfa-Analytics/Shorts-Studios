"""Structured errors. Every failure carries a stable code a job server can report."""

from __future__ import annotations

from enum import StrEnum


class ErrorCode(StrEnum):
    CONFIG_ERROR = "CONFIG_ERROR"
    BAD_URL = "BAD_URL"
    YOUTUBE_BOT_CHECK = "YOUTUBE_BOT_CHECK"
    EXTRACTOR_ERROR = "EXTRACTOR_ERROR"
    NETWORK_ERROR = "NETWORK_ERROR"
    MISSING_INPUT = "MISSING_INPUT"
    INVALID_RECORD = "INVALID_RECORD"
    LLM_ERROR = "LLM_ERROR"
    LLM_TIMEOUT = "LLM_TIMEOUT"
    LLM_INVALID_OUTPUT = "LLM_INVALID_OUTPUT"
    GPU_UNAVAILABLE = "GPU_UNAVAILABLE"
    STAGE_NOT_IMPLEMENTED = "STAGE_NOT_IMPLEMENTED"
    STAGE_FAILED = "STAGE_FAILED"
    TIMEOUT = "TIMEOUT"


class PipelineError(Exception):
    """A loud, structured failure: stage name + offending record + error code."""

    def __init__(
        self,
        code: ErrorCode,
        message: str,
        *,
        stage: str | None = None,
        record: object | None = None,
    ) -> None:
        self.code = code
        self.message = message
        self.stage = stage
        self.record = record
        super().__init__(str(self))

    @property
    def detail(self) -> str:
        """Message without the code (for RunResult.error_message, which carries the code separately)."""
        where = f"[stage {self.stage}] " if self.stage else ""
        rec = f"\n  offending record: {self.record!r}" if self.record is not None else ""
        return f"{where}{self.message}{rec}"

    def __str__(self) -> str:
        return f"{self.code}: {self.detail}"
