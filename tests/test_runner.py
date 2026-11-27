"""Runner: caching by input hash, --force, --stage/--from-stage, loud failures, URL parsing."""

import json

import pytest

import pipeline.stages
from pipeline.errors import ErrorCode, PipelineError
from pipeline.runner import Stage, run_pipeline, run_stages, select_stages, video_id_from_url, write_json
from pipeline.schemas import IngestRequest
from pipeline.schemas.common import Strict

VID = "dQw4w9WgXcQ"


class A(Strict):
    n: int


class B(Strict):
    doubled: int


def make_stages(counter, *, fail_b=False):
    def stage_a(ctx):
        counter["a"] += 1
        req = ctx.read_input(IngestRequest)
        return A(n=len(req.url))

    def stage_b(ctx):
        counter["b"] += 1
        if fail_b:
            raise ValueError("bad record")
        return B(doubled=ctx.read_input(A).n * 2)

    return [
        Stage("01", "a", "request.json", "a.json", A, config_keys=("transcribe.model",), fn=stage_a),
        Stage("02", "b", "a.json", "b.json", B, fn=stage_b),
        Stage("03", "c", "b.json", "c.json", B, fn=None),
    ]


def seed(cfg, url=f"https://www.youtube.com/watch?v={VID}"):
    write_json(cfg.runs_path / VID / "request.json", IngestRequest(url=url, video_id=VID))


def statuses(res):
    return [(s.stage, s.status) for s in res.stages]


def test_runs_then_caches(cfg):
    counter = {"a": 0, "b": 0}
    seed(cfg)
    res = run_stages(VID, cfg, make_stages(counter))
    assert statuses(res) == [("01", "ran"), ("02", "ran"), ("03", "not_implemented")]
    assert res.status == "partial" and res.error_code == ErrorCode.STAGE_NOT_IMPLEMENTED
    assert json.loads((cfg.runs_path / VID / "b.json").read_text())["doubled"] == 2 * len(f"https://www.youtube.com/watch?v={VID}")

    res = run_stages(VID, cfg, make_stages(counter))
    assert statuses(res)[:2] == [("01", "cached"), ("02", "cached")]
    assert counter == {"a": 1, "b": 1}
    assert (cfg.runs_path / VID / "pipeline.log").read_text(encoding="utf-8").count("cached") >= 2


def test_input_change_invalidates_downstream(cfg):
    counter = {"a": 0, "b": 0}
    seed(cfg)
    run_stages(VID, cfg, make_stages(counter))
    seed(cfg, url=f"https://youtu.be/{VID}")  # different input bytes
    res = run_stages(VID, cfg, make_stages(counter))
    assert statuses(res)[:2] == [("01", "ran"), ("02", "ran")]


def test_config_change_invalidates_only_that_stage(cfg):
    counter = {"a": 0, "b": 0}
    seed(cfg)
    run_stages(VID, cfg, make_stages(counter))
    cfg.transcribe.model = "medium"
    res = run_stages(VID, cfg, make_stages(counter))
    # stage 01 re-ran but produced identical output, so stage 02 stays cached
    assert statuses(res)[:2] == [("01", "ran"), ("02", "cached")]


def test_force(cfg):
    counter = {"a": 0, "b": 0}
    seed(cfg)
    run_stages(VID, cfg, make_stages(counter))
    run_stages(VID, cfg, make_stages(counter), force=True)
    assert counter == {"a": 2, "b": 2}


def test_failure_names_stage_and_stops(cfg):
    counter = {"a": 0, "b": 0}
    seed(cfg)
    res = run_stages(VID, cfg, make_stages(counter, fail_b=True))
    assert res.status == "failed"
    assert res.error_code == ErrorCode.STAGE_FAILED
    assert "02 b" in res.error_message and "bad record" in res.error_message
    assert statuses(res) == [("01", "ran"), ("02", "failed")]
    assert "crashed" in (cfg.runs_path / VID / "pipeline.log").read_text(encoding="utf-8")


def test_missing_input_is_structured(cfg):
    res = run_stages(VID, cfg, make_stages({"a": 0, "b": 0})[1:2])
    assert res.status == "failed" and res.error_code == ErrorCode.MISSING_INPUT


def test_select_stages():
    st = make_stages({"a": 0, "b": 0})
    assert [s.id for s in select_stages(st, stage="02")] == ["02"]
    assert [s.id for s in select_stages(st, from_stage="02")] == ["02", "03"]
    with pytest.raises(PipelineError):
        select_stages(st, stage="99")


@pytest.mark.parametrize(
    "url",
    [
        f"https://www.youtube.com/watch?v={VID}",
        f"https://www.youtube.com/watch?list=PL123&v={VID}&t=42s",
        f"https://youtu.be/{VID}?si=abc",
        f"https://www.youtube.com/shorts/{VID}",
        f"https://www.youtube.com/live/{VID}",
    ],
)
def test_video_id_from_url(url):
    assert video_id_from_url(url) == VID


def test_bad_url():
    with pytest.raises(PipelineError) as e:
        video_id_from_url("https://example.com/video")
    assert e.value.code == ErrorCode.BAD_URL


def test_run_pipeline_writes_request(cfg, monkeypatch):
    counter = {"a": 0, "b": 0}
    monkeypatch.setattr(pipeline.stages, "STAGES", make_stages(counter))
    res = run_pipeline(f"https://youtu.be/{VID}", cfg)
    req = IngestRequest.model_validate_json((cfg.runs_path / VID / "request.json").read_text())
    assert req.video_id == VID and req.mode == "original" and req.keep_video is False
    assert res.video_id == VID and res.status == "partial"


def test_run_pipeline_bad_url_returns_result(cfg):
    res = run_pipeline("not a url", cfg)
    assert res.status == "failed" and res.error_code == ErrorCode.BAD_URL
