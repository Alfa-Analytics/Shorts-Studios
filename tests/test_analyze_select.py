"""Stages 03-04 with a recorded LLM reply (never calls real Claude)."""

import json

import pytest

from pipeline import llm
from pipeline.config import Config
from pipeline.errors import ErrorCode
from pipeline.runner import run_stages, write_json
from pipeline.schemas import Analysis, Chapter, Segment, Selection, SourceInfo, Transcript, Word
from pipeline.stages import BY_ID, analyze, select

VID = "a1mI-ozLyYM"


def _seg(start, speaker, text):
    words, t = [], start
    for w in text.split():
        words.append(Word(word=w, start=t, end=t + 0.4))
        t += 0.4
    return Segment(start=start, end=t, speaker=speaker, text=text, words=words)


SEGMENTS = [
    _seg(0, "GUEST", "Teaser line that repeats later in the episode for sure."),
    _seg(130, "HOST", "So what happens in the next eight weeks?"),
    _seg(135, "GUEST", "We are about to enter the eight most dangerous weeks in our lives because of the transfer of power."),
    _seg(300, "GUEST", "Buy our sponsor's mattress today and sleep like a baby every night."),
    _seg(400, "GUEST", "Putin will realise he cannot get Ukrainian territory from Trump so he moves to his next plan."),
    _seg(500, "GUEST", "Emergency powers expand quietly and nobody notices until it is far too late."),
]
CHAPTERS = [Chapter(title="Intro", start=0, end=120), Chapter(title="Danger", start=120, end=290),
            Chapter(title="Ads", start=290, end=390), Chapter(title="Putin", start=390, end=600)]  # fmt: skip


def transcript() -> Transcript:
    src = SourceInfo(video_id=VID, url="u", title="Ep", channel="Chan", duration_s=600, chapters=CHAPTERS)
    return Transcript(source=src, engine="whisperx", language="en", segments=SEGMENTS)


def moment(id, start, end, topic, quote, hook=8, emo=7, standalone=True, angle="warning", connects=()):
    return {"id": id, "start": start, "end": end, "speaker": "GUEST", "topic": topic, "claim": "c", "why_it_matters": "w",
            "quote_verbatim": quote, "hook_potential": hook, "emotional_intensity": emo, "standalone": standalone,
            "angle": angle, "connects_to": list(connects)}  # fmt: skip


SUMMARY = {"about": "A guest warns about the weeks ahead.", "people": ["Host: interviewer", "Guest: analyst"],
           "main_points": ["The guest argues the next weeks are dangerous."], "tone": "tense", "caution": None}
REPLY = {
    "summary": SUMMARY,
    "moments": [
        moment("m01", 130, 180, "Eight most dangerous weeks", "we are about to enter the eight most dangerous weeks in our lives", connects=["m04", "m99"]),
        moment("m02", 300, 330, "Sponsor mattress", "Buy our sponsor's mattress today"),  # inside Ads chapter
        moment("m03", 400, 450, "Putin's next plan", "Putin will tell everyone he has already won the war"),  # invented quote
        moment("m04", 400, 450, "Putin and Ukraine", "he cannot get Ukrainian territory from Trump so he moves to his next plan", hook=7),
        moment("m05", 500, 560, "Quiet emergency powers", "Emergency powers expand quietly and nobody notices", hook=6, emo=5),
        moment("m06", 700, 760, "Out of range", "Emergency powers expand quietly"),  # after the end
    ],
    "selection": [
        {"moment_id": "m03", "angle": "prediction", "reason": "dropped later"},
        {"moment_id": "m01", "angle": "warning", "reason": "strongest"},
        {"moment_id": "m01", "angle": "warning", "reason": "dup"},
    ],
}


class FakeClaude:
    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []

    def raw(self, system_prompt, user_input):
        self.calls.append((system_prompt, user_input))
        return llm.RawReply(text=self.replies.pop(0), cost_usd=0.5, usage={"input_tokens": 10})


@pytest.fixture
def fake(monkeypatch):
    holder = {}

    def install(*replies):
        holder["be"] = FakeClaude([r if isinstance(r, str) else json.dumps(r) for r in replies])
        monkeypatch.setitem(llm.BACKENDS, "claude", lambda cfg: holder["be"])
        return holder["be"]

    return install


def run(cfg: Config, *ids, **kw):
    return run_stages(VID, cfg, [BY_ID[i] for i in ids], **kw)


def setup(cfg):
    write_json(cfg.runs_path / VID / "transcript.json", transcript())
    return cfg.runs_path / VID


def test_quote_match_scores():
    assert analyze.quote_match("We are about to enter the eight most dangerous weeks", SEGMENTS, 130, 180) == 1.0
    assert analyze.quote_match("we're about to enter the 8 most dangerous weeks", SEGMENTS, 130, 180) < 0.85
    assert analyze.quote_match("Putin will tell everyone he already won", SEGMENTS, 400, 450) < 0.6
    # a real quote but far outside [start, end] does not count
    assert analyze.quote_match("Emergency powers expand quietly", SEGMENTS, 130, 180) < 0.85


def test_excluded_chapters_regex():
    ex = analyze.excluded_chapters(CHAPTERS + [Chapter(title="Introduction to sanctions", start=0, end=1)], Config().select.exclude_chapters)
    assert [c.title for c in ex] == ["Intro", "Ads"]


def test_analyze_then_select(cfg, fake):
    be = fake(REPLY)
    d = setup(cfg)
    res = run(cfg, "03", "04")
    assert res.status == "done", res.error_message
    a = Analysis.model_validate_json((d / "analysis.json").read_text())
    assert [m.id for m in a.moments] == ["m01", "m04", "m05"]
    reasons = {x.moment.id: x.reason for x in a.dropped}
    assert "excluded chapter" in reasons["m02"] and "quote not found" in reasons["m03"] and "not inside" in reasons["m06"]
    assert a.moments[0].connects_to == ["m04"]  # unknown id m99 removed
    assert a.excluded_chapters == ["Intro", "Ads"] and a.backend == "claude"
    assert a.summary and a.summary.about.startswith("A guest")  # the app shows it before a short is made
    assert "Putin will realise" in a.contexts["m04"]
    system, user = be.calls[0]
    assert '"Intro" (00:00:00-00:02:00)' in system and "Output format" in system
    assert "[00:02:15 | 135] GUEST: We are about" in user and "Ads  (EXCLUDED)" in user
    assert res.stages[0].llm_cost_usd == 0.5

    sel = Selection.model_validate_json((d / "selection.json").read_text())
    assert [s.moment.id for s in sel.shorts] == ["m01", "m04", "m05"]  # m03 dropped, dup m01 skipped, rest filled by score
    assert sel.shorts[0].short_id == "s01" and sel.shorts[0].reason == "strongest"
    assert "filled by score" in sel.shorts[1].reason
    assert sel.shorts[0].context_text and sel.source.title == "Ep"


def test_select_rerun_does_not_call_llm_again(cfg, fake):
    be = fake(REPLY)
    setup(cfg)
    run(cfg, "03", "04")
    cfg.select.weights = {"hook_potential": 1.0}  # stage-04-only setting
    res = run(cfg, "03", "04")
    assert [s.status for s in res.stages] == ["cached", "ran"]
    assert len(be.calls) == 1


def test_invalid_reply_is_retried_with_the_error(cfg, fake):
    be = fake("not json at all", REPLY)
    setup(cfg)
    assert run(cfg, "03").status == "done"
    assert "FAILED VALIDATION" in be.calls[1][1]


def test_no_usable_moments_fails_select(cfg, fake):
    fake({"summary": SUMMARY, "moments": [REPLY["moments"][2]], "selection": []})
    setup(cfg)
    res = run(cfg, "03", "04")
    assert res.error_code == ErrorCode.INVALID_RECORD and "no usable moments" in res.error_message


def test_same_topic_detection():
    assert select.same_topic("Putin's next plan", "Putin's next plan in Europe")
    assert not select.same_topic("Putin's next plan", "Quiet emergency powers")


def test_auto_count_keeps_claudes_number_of_picks_and_topics_are_tidied(cfg, fake):
    reply = json.loads(json.dumps(REPLY))
    reply["summary"]["topics"] = [{"name": "Later part", "about": "b", "start": 400, "end": 300},
                                  {"name": "First part", "about": "a", "start": 50, "end": 400}]  # fmt: skip
    be = fake(reply)
    cfg.select.auto_count = True
    d = setup(cfg)
    res = run(cfg, "03", "04")
    assert res.status == "done", res.error_message
    system, _ = be.calls[0]
    assert "Decide how many shorts this episode deserves" in system
    sel = Selection.model_validate_json((d / "selection.json").read_text())
    assert [s.moment.id for s in sel.shorts] == ["m01"]  # Claude's one usable pick, not padded to shorts_per_video
    t = Analysis.model_validate_json((d / "analysis.json").read_text()).summary.topics
    assert [(x.name, x.start) for x in t] == [("First part", 0.0), ("Later part", 400.0)] and t[0].end == 400
