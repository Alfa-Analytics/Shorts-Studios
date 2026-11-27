"""Run-level result: what run_pipeline() returns and a job server will report."""

from __future__ import annotations

from typing import Literal

from pipeline.schemas.common import Strict


class StageRecord(Strict):
    stage: str
    name: str
    status: Literal["ran", "cached", "failed", "not_implemented"]
    duration_s: float = 0.0
    input_hash: str | None = None
    backend: str | None = None  # which LLM backend produced the output, if any
    llm_cost_usd: float | None = None
    finished_at: str | None = None


class RunResult(Strict):
    status: Literal["done", "partial", "failed"]
    video_id: str | None = None
    title: str | None = None
    output_dir: str | None = None
    shorts_made: int = 0
    stages: list[StageRecord] = []
    error_code: str | None = None
    error_message: str | None = None
    duration_s: float = 0.0
