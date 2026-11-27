"""Stage runner: one JSON in, one JSON out, cached by input hash, timed and logged.

run_pipeline(url, config) -> RunResult is the entry point a job server will wrap later.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import time
import traceback
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from pydantic import BaseModel, ValidationError

from pipeline import PROMPTS_DIR, ROOT, llm
from pipeline.config import Config
from pipeline.errors import ErrorCode, PipelineError
from pipeline.schemas import IngestRequest, RunResult, StageRecord


# ---------------------------------------------------------------------------
# Stage definition
# ---------------------------------------------------------------------------


@dataclass
class StageContext:
    stage: "Stage"
    run_dir: Path
    config: Config
    log: logging.Logger
    only: str | None = None  # limit per-short stages (05-08) to these short ids ("s02" or "s01,s03")
    force: bool = False

    def wants(self, short_id: str) -> bool:
        """Is this short part of the run (every short without --only)?"""
        return not self.only or short_id in {x.strip() for x in self.only.split(",")}

    @property
    def input_path(self) -> Path:
        return self.run_dir / self.stage.input

    @property
    def output_path(self) -> Path:
        return self.run_dir / self.stage.output

    def read_input(self, model: type[BaseModel]):
        return read_model(self.input_path, model, stage=self.stage.label)


StageFn = Callable[[StageContext], BaseModel]


@dataclass
class Stage:
    id: str
    name: str
    input: str  # relative to the run dir
    output: str
    output_model: type[BaseModel]
    config_keys: tuple[str, ...] = ()  # dotted config paths that affect this stage
    prompts: tuple[str, ...] = ()  # prompt files whose text affects this stage
    files: tuple[str, ...] = ()  # dotted config keys holding file paths whose CONTENT affects this stage
    extra_inputs: tuple[str, ...] = ()  # more run-dir files (globs) this stage reads, hashed with its input
    repo_inputs: tuple[str, ...] = ()  # repo files (globs from the repo root) whose content shapes the output, e.g. templates
    fn: StageFn | None = None  # None = not built yet
    version: str = "1"  # bump to invalidate caches after a code change
    per_short: bool = False  # honours --only
    rehash_after: bool = False  # the stage improves its own inputs (studio S5 edits the projects it renders): cache on the result

    @property
    def label(self) -> str:
        return f"{self.id} {self.name}"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_YT_ID = re.compile(r"(?:v=|youtu\.be/|/shorts/|/embed/|/live/|/v/)([A-Za-z0-9_-]{11})(?![A-Za-z0-9_-])")
_BARE_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")


def video_id_from_url(url: str) -> str:
    m = _YT_ID.search(url)
    if not m:
        raise PipelineError(ErrorCode.BAD_URL, f"could not find a YouTube video id in {url!r}")
    return m.group(1)


def check_video_id(video_id: str) -> str:
    if not _BARE_ID.match(video_id):
        raise PipelineError(ErrorCode.BAD_URL, f"{video_id!r} is not an 11-character YouTube video id")
    return video_id


def read_model(path: Path, model: type[BaseModel], *, stage: str | None = None):
    if not path.exists():
        raise PipelineError(ErrorCode.MISSING_INPUT, f"{path} does not exist (run the earlier stage first)", stage=stage)
    try:
        return model.model_validate_json(path.read_text(encoding="utf-8"))
    except ValidationError as e:
        raise PipelineError(ErrorCode.INVALID_RECORD, f"{path.name} does not match {model.__name__}:\n{e}", stage=stage) from e


def write_json(path: Path, data: BaseModel | dict) -> None:
    """Atomic write so a crash never leaves a half-written stage output that looks cached."""
    path.parent.mkdir(parents=True, exist_ok=True)
    text = data.model_dump_json(indent=2) if isinstance(data, BaseModel) else json.dumps(data, indent=2)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def _config_value(config: Config, dotted: str):
    obj = config.model_dump()
    for part in dotted.split("."):
        obj = obj[part]
    return obj


def input_hash(stage: Stage, ctx_run_dir: Path, config: Config) -> str:
    h = hashlib.sha256()
    h.update(f"{stage.id}:{stage.version}\n".encode())
    h.update((ctx_run_dir / stage.input).read_bytes())
    cfg = {k: _config_value(config, k) for k in stage.config_keys}
    h.update(json.dumps(cfg, sort_keys=True).encode())
    for p in stage.prompts:
        h.update((PROMPTS_DIR / p).read_bytes())
    for pattern in stage.repo_inputs:
        for f in sorted(ROOT.glob(pattern)):
            h.update(f"{f.relative_to(ROOT).as_posix()}:".encode() + hashlib.sha256(f.read_bytes()).digest())
    for pattern in stage.extra_inputs:
        for f in sorted(ctx_run_dir.glob(pattern)):
            h.update(f"{f.relative_to(ctx_run_dir).as_posix()}:".encode() + hashlib.sha256(f.read_bytes()).digest())
    for key in stage.files:
        f = config.path(str(_config_value(config, key)))
        h.update(f"{key}:".encode() + (hashlib.sha256(f.read_bytes()).digest() if f.is_file() else b"missing"))
    return h.hexdigest()[:16]


def get_logger(run_dir: Path) -> logging.Logger:
    log = logging.getLogger(f"pipeline.run.{run_dir.name}")
    log_file = str((run_dir / "pipeline.log").resolve())
    if log.handlers and getattr(log, "_pipeline_log_file", None) != log_file:
        for h in list(log.handlers):  # same video id, different runs dir (tests, --config)
            h.close()
            log.removeHandler(h)
    if not log.handlers:
        run_dir.mkdir(parents=True, exist_ok=True)
        log._pipeline_log_file = log_file  # type: ignore[attr-defined]
        fh = logging.FileHandler(log_file, encoding="utf-8")
        fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(message)s"))
        log.addHandler(fh)
        from rich.logging import RichHandler

        ch = RichHandler(show_path=False, markup=False, rich_tracebacks=False)
        ch.setFormatter(logging.Formatter("%(message)s"))
        log.addHandler(ch)
        log.setLevel(logging.INFO)
        log.propagate = False
    return log


# ---------------------------------------------------------------------------
# State (per-run cache bookkeeping)
# ---------------------------------------------------------------------------


@dataclass
class RunState:
    path: Path
    stages: dict[str, StageRecord] = field(default_factory=dict)

    @classmethod
    def load(cls, run_dir: Path) -> "RunState":
        p = run_dir / "state.json"
        st = cls(p)
        if p.exists():
            raw = json.loads(p.read_text(encoding="utf-8"))
            st.stages = {k: StageRecord.model_validate(v) for k, v in raw.get("stages", {}).items()}
        return st

    def save(self) -> None:
        write_json(self.path, {"stages": {k: v.model_dump() for k, v in sorted(self.stages.items())}})


# ---------------------------------------------------------------------------
# Running
# ---------------------------------------------------------------------------


def select_stages(stages: list[Stage], *, stage: str | None = None, from_stage: str | None = None) -> list[Stage]:
    ids = [s.id for s in stages]
    for wanted in (stage, from_stage):
        if wanted is not None and wanted not in ids:
            raise PipelineError(ErrorCode.CONFIG_ERROR, f"unknown stage {wanted!r}; stages are {ids}")
    if stage:
        return [s for s in stages if s.id == stage]
    if from_stage:
        return [s for s in stages if s.id >= from_stage]
    return list(stages)


def run_stages(
    video_id: str,
    config: Config,
    stages: list[Stage],
    *,
    force: bool = False,
    only: str | None = None,
) -> RunResult:
    run_dir = config.runs_path / video_id
    log = get_logger(run_dir)
    state = RunState.load(run_dir)
    result = RunResult(status="done", video_id=video_id, output_dir=str(run_dir))
    t_run = time.monotonic()
    log.info("run %s: stages %s%s%s", video_id, [s.id for s in stages], " --force" if force else "", f" --only {only}" if only else "")

    for stage in stages:
        if stage.fn is None:
            rec = StageRecord(stage=stage.id, name=stage.name, status="not_implemented")
            result.stages.append(rec)
            result.status = "partial"
            result.error_code = ErrorCode.STAGE_NOT_IMPLEMENTED
            result.error_message = f"stage {stage.label} is not built yet"
            log.warning("stage %s: not built yet; stopping here", stage.label)
            break

        ctx = StageContext(stage=stage, run_dir=run_dir, config=config, log=log, only=only, force=force)
        try:
            if not ctx.input_path.exists():
                raise PipelineError(ErrorCode.MISSING_INPUT, f"input {stage.input} not found in {run_dir}", stage=stage.label)
            h = input_hash(stage, run_dir, config)
            prev = state.stages.get(stage.id)
            use_only = only and stage.per_short
            if not force and not use_only and prev and prev.input_hash == h and prev.status in ("ran", "cached") and ctx.output_path.exists():
                rec = prev.model_copy(update={"status": "cached", "duration_s": 0.0})
                log.info("stage %s: cached (input hash %s unchanged)", stage.label, h)
                result.stages.append(rec)
                continue

            log.info("stage %s: running (input %s, hash %s)", stage.label, stage.input, h)
            calls: list[llm.CallRecord] = []
            tok_calls = llm.call_log.set(calls)
            tok_dir = llm.debug_dir.set(run_dir / "llm" / stage.id)
            t0 = time.monotonic()
            try:
                out = stage.fn(ctx)
            finally:
                llm.call_log.reset(tok_calls)
                llm.debug_dir.reset(tok_dir)
            dt = round(time.monotonic() - t0, 2)

            if not isinstance(out, stage.output_model):
                raise PipelineError(ErrorCode.INVALID_RECORD, f"stage returned {type(out).__name__}, expected {stage.output_model.__name__}", stage=stage.label)
            write_json(ctx.output_path, out)
            if stage.rehash_after:
                h = input_hash(stage, run_dir, config)

            backends = sorted({c.backend for c in calls if c.ok})
            costs = [c.cost_usd for c in calls if c.cost_usd is not None]
            for c in calls:
                log.info(
                    "stage %s: llm %s backend=%s attempt=%d ok=%s %.1fs cost=%s usage=%s%s",
                    stage.label, c.prompt_file, c.backend, c.attempt, c.ok, c.duration_s,
                    f"${c.cost_usd:.4f}" if c.cost_usd is not None else "n/a", c.usage,
                    f" error={c.error[:300]}" if c.error else "",
                )  # fmt: skip
            rec = StageRecord(
                stage=stage.id,
                name=stage.name,
                status="ran",
                duration_s=dt,
                input_hash=h,
                backend=",".join(backends) or None,
                llm_cost_usd=round(sum(costs), 4) if costs else None,
                finished_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
            )
            # --only runs produce a partial view; don't let them satisfy the full-run cache.
            state.stages[stage.id] = rec if not use_only else rec.model_copy(update={"input_hash": None})
            state.save()
            result.stages.append(rec)
            log.info("stage %s: done in %.1fs -> %s", stage.label, dt, stage.output)

        except PipelineError as e:
            e.stage = e.stage or stage.label
            _fail(result, state, stage, e.code, e.detail, log)
            break
        except Exception as e:  # noqa: BLE001 - fail loudly with the stage name
            log.error("stage %s crashed:\n%s", stage.label, traceback.format_exc())
            _fail(result, state, stage, ErrorCode.STAGE_FAILED, f"[stage {stage.label}] {type(e).__name__}: {e}", log)
            break

    result.duration_s = round(time.monotonic() - t_run, 2)
    _fill_summary(result, run_dir)
    log.info("run %s: %s in %.1fs", video_id, result.status, result.duration_s)
    return result


def _fail(result: RunResult, state: RunState, stage: Stage, code: str, msg: str, log: logging.Logger) -> None:
    log.error("stage %s FAILED: %s", stage.label, msg)
    rec = StageRecord(stage=stage.id, name=stage.name, status="failed")
    state.stages[stage.id] = rec
    state.save()
    result.stages.append(rec)
    result.status = "failed"
    result.error_code = str(code)
    result.error_message = msg


def _fill_summary(result: RunResult, run_dir: Path) -> None:
    meta = run_dir / "meta.json"
    if meta.exists():
        try:
            result.title = json.loads(meta.read_text(encoding="utf-8")).get("title")
        except json.JSONDecodeError:
            pass
    manifest = run_dir / "out" / "manifest.json"
    if manifest.exists():
        try:
            result.shorts_made = len(json.loads(manifest.read_text(encoding="utf-8")).get("shorts", []))
        except json.JSONDecodeError:
            pass


def run_pipeline(url: str, config: Config, *, force: bool = False, until: str | None = None) -> RunResult:
    """Full run for one URL (or up to and including stage `until`). Never raises for pipeline failures; inspect
    RunResult.status."""
    from pipeline.stages import STAGES

    try:
        video_id = video_id_from_url(url)
    except PipelineError as e:
        return RunResult(status="failed", error_code=e.code, error_message=e.detail)
    run_dir = config.runs_path / video_id
    req = IngestRequest(
        url=url,
        video_id=video_id,
        mode=config.mode,
        keep_video=config.ingest.keep_video or config.mode == "clip",
    )
    write_json(run_dir / "request.json", req)
    stages = [s for s in STAGES if until is None or s.id <= until]
    return _with_review(run_stages(video_id, config, stages, force=force), run_dir, config)


def run_video(
    video_id: str,
    config: Config,
    *,
    stage: str | None = None,
    from_stage: str | None = None,
    only: str | None = None,
    force: bool = False,
    until: str | None = None,
) -> RunResult:
    from pipeline.stages import STAGES

    check_video_id(video_id)
    if not (config.runs_path / video_id).exists():
        raise PipelineError(ErrorCode.MISSING_INPUT, f"no run directory for {video_id}; start with --url")
    selected = [s for s in select_stages(STAGES, stage=stage, from_stage=from_stage) if until is None or s.id <= until]
    res = run_stages(video_id, config, selected, force=force, only=only)
    return _with_review(res, config.runs_path / video_id, config) if any(s.id >= "08" for s in selected) else res


def _with_review(res: RunResult, run_dir: Path, config: Config) -> RunResult:
    """Refresh review.html after any run that touched the render (spec: report after every run)."""
    from pipeline.review import write_review

    if (run_dir / "render.json").exists():
        log = get_logger(run_dir)
        try:
            path = write_review(run_dir, config)
            if path:
                log.info("review report: %s", path)
        except Exception as e:  # the report must never fail a run
            log.warning("review report failed: %s: %s", type(e).__name__, e)
    return res
