"""Stage 05 + script lint, with recorded LLM replies (never calls real Claude)."""

import json

import pytest

from pipeline import llm
from pipeline.config import Config
from pipeline.errors import ErrorCode
from pipeline.runner import run_stages, write_json
from pipeline.schemas import Moment, Script, Scripts, SelectedShort, Selection, SourceInfo
from pipeline.scriptlint import lint_script, ngram_overlap, sentences
from pipeline.stages import BY_ID


KINETIC = Config(video={"template": "kinetic"})


@pytest.fixture(autouse=True)
def _kinetic(cfg):
    """These tests cover the v1 kinetic template; collage has its own tests."""
    cfg.video.template = "kinetic"

VID = "a1mI-ozLyYM"
CONTEXT = ("[00:27:20] GUEST: It was planned as three days with an extra three days of backup strikes, but it went on for 43 days "
           "and it still did not paralyse the Iraqi military.")  # fmt: skip


def short(sid):
    m = Moment(id="m08", start=1640, end=1833, speaker="GUEST", topic="Three-day plan", claim="c", why_it_matters="w",
               quote_verbatim="it went on for 43 days", hook_potential=9, emotional_intensity=7, standalone=True, angle="history")  # fmt: skip
    return SelectedShort(short_id=sid, moment=m, angle="history repeating", reason="r", context_text=CONTEXT)


def selection(*ids):
    return Selection(source=SourceInfo(video_id=VID, url="u", title="Ep", channel="Chan", duration_s=5361), shorts=[short(i) for i in ids])


GOOD_BODY = [
    "In 1991, America planned a short air war against Iraq. Three days of strikes. Then three more as backup.",
    "It didn't stay short. It ran for forty-three days. And Iraq's army still wasn't broken.",
    "Now a new three-day plan for Iran sits on the desk, according to Pape.",
    "Pape argues the name is new but the pitch is old. Quick, clean, contained. Last time, that pitch cost six extra weeks of bombing.",
]


def script(sid, body=None, **kw):
    base = dict(short_id=sid, title="Three days that became 43", hook="Three days. That was the promise, and it lasted forty-three.",
                body=body or GOOD_BODY, payoff="Someone sells you a three-day war? Check how the last one went.",
                visual_beats=[{"starts_at": "Three days.", "template": "kinetic", "keywords": ["three days"]},
                              {"starts_at": "It didn't stay short.", "template": "stat", "stat_value": "43 days"}],
                caption="A three-day war plan has a history.", hashtags=["#iran", "#history", "#war"])  # fmt: skip
    return base | kw


class FakeClaude:
    def __init__(self, replies):
        self.replies, self.calls = list(replies), []

    def raw(self, system_prompt, user_input):
        self.calls.append((system_prompt, user_input))
        return llm.RawReply(text=json.dumps(self.replies.pop(0)), cost_usd=0.2)


@pytest.fixture
def fake(monkeypatch):
    def install(*replies):
        be = FakeClaude(replies)
        monkeypatch.setitem(llm.BACKENDS, "claude", lambda cfg: be)
        return be

    return install


def setup(cfg, *ids):
    write_json(cfg.runs_path / VID / "selection.json", selection(*ids))
    return cfg.runs_path / VID


# ---------------------------------------------------------------- lint


def test_good_script_has_no_errors():
    lint = lint_script(Script(**script("s01")), KINETIC, CONTEXT)
    assert lint.errors == [], lint.errors
    assert 75 <= lint.word_count <= 150


def test_lint_catches_rule_breaks():
    body = ["In this video we look at a very long sentence that keeps on going far beyond the fourteen word limit we set.",
            "it was planned as three days with an extra three days of backup strikes, but it went on",
            "- first point", "Short."]  # fmt: skip
    lint = lint_script(Script(**script("s01", body=body)), KINETIC, CONTEXT)
    text = " | ".join(lint.errors)
    assert "banned phrase 'in this video'" in text
    assert "sentence has" in text
    assert "copied from the transcript" in text
    assert "bullet-point" in text


def test_quote_must_be_real_and_single():
    body = GOOD_BODY[:3] + ['As Pape puts it, "it went on for 43 days." He also said "this is the end of the world as we know it."']
    s = Script(**script("s01", body=body, verbatim_quote={"text": "this is the end of the world as we know it", "attribution": "Pape"}))
    errs = " | ".join(lint_script(s, KINETIC, CONTEXT).errors)
    assert "2 quoted lines" in errs and "not really in the transcript" in errs


def test_sentence_split_and_overlap():
    assert sentences('He said "Stop." Then left! Why?') == ['He said "Stop."', "Then left!", "Why?"]
    assert ngram_overlap("one two three four five", "x one two three four five y") == 1.0
    assert ngram_overlap("a b c d e f", "z y x w v") == 0.0


# ---------------------------------------------------------------- stage


def test_stage_writes_scripts_in_one_call(cfg, fake):
    be = fake({"scripts": [script("s01"), script("s02", hook="Forty-three days. Not three.")]})
    d = setup(cfg, "s01", "s02")
    res = run_stages(VID, cfg, [BY_ID["05"]])
    assert res.status == "done", res.error_message
    out = Scripts.model_validate_json((d / "scripts.json").read_text())
    assert [s.short_id for s in out.scripts] == ["s01", "s02"] and out.lint["s01"].errors == []
    assert len(be.calls) == 1
    system, user = be.calls[0]
    assert "=== s01 ===" in user and "=== s02 ===" in user and "BEST LINE" in user
    assert "at most 14 words" in system and "75-150 words" in system


def test_broken_script_is_repaired_once(cfg, fake):
    bad = script("s01", body=["In this video we talk.", *GOOD_BODY[1:]])
    be = fake({"scripts": [bad]}, {"scripts": [script("s01")]})
    d = setup(cfg, "s01")
    assert run_stages(VID, cfg, [BY_ID["05"]]).status == "done"
    assert len(be.calls) == 2 and "PROBLEMS TO FIX" in be.calls[1][1] and "banned phrase" in be.calls[1][1]
    out = Scripts.model_validate_json((d / "scripts.json").read_text())
    assert out.lint["s01"].errors == [] and "In this video" not in out.scripts[0].body[0]


def test_still_broken_after_repair_is_kept_and_flagged(cfg, fake):
    bad = script("s01", body=["In this video we talk.", *GOOD_BODY[1:]])
    fake({"scripts": [bad]}, {"scripts": [bad]})
    d = setup(cfg, "s01")
    assert run_stages(VID, cfg, [BY_ID["05"]]).status == "done"
    assert "banned phrase" in Scripts.model_validate_json((d / "scripts.json").read_text()).lint["s01"].errors[0]


def test_only_rewrites_one_short_and_keeps_others(cfg, fake):
    fake({"scripts": [script("s01"), script("s02", title="Old two")]})
    d = setup(cfg, "s01", "s02")
    run_stages(VID, cfg, [BY_ID["05"]])
    be = fake({"scripts": [script("s02", title="New two")]})
    assert run_stages(VID, cfg, [BY_ID["05"]], only="s02").status == "done"
    out = Scripts.model_validate_json((d / "scripts.json").read_text())
    assert [s.title for s in out.scripts] == ["Three days that became 43", "New two"]
    assert "=== s01 ===" not in be.calls[0][1] and "already use these hooks" in be.calls[0][0]


def test_missing_script_is_an_error(cfg, fake):
    fake({"scripts": [script("s01")]})
    setup(cfg, "s01", "s02")
    res = run_stages(VID, cfg, [BY_ID["05"]])
    assert res.error_code == ErrorCode.LLM_INVALID_OUTPUT and "s02" in res.error_message
