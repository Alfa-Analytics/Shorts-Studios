"""Self-explanatory videos (OWNER 2026-12-11): the owner's own recording -> an explainer short. No GPU, no Claude."""

import io
import json

import pytest

from pipeline import app, selfvid, social
from pipeline.config import Config
from pipeline.schemas.selfvid import SelfPlan, SvPicture, SvRow, SvScene


def W(text, a, b):
    return {"text": text, "start": a, "end": b}


WORDS = [W("Have", 0.5, 0.7), W("you", 0.7, 0.8), W("wondered?", 0.8, 1.3), W("It", 2.6, 2.7), W("predicts", 2.7, 3.1),
         W("the", 3.1, 3.2), W("next", 3.2, 3.5), W("word.", 3.5, 3.9), W("Over", 4.0, 4.2), W("and", 4.2, 4.3), W("over.", 4.3, 4.8)]


def test_words_of_fills_words_the_aligner_could_not_place():
    asr = {"segments": [{"words": [{"word": " Hi", "start": 0.2, "end": 0.4}, {"word": "55"}, {"word": "cats", "start": 1.0, "end": 1.3}]}]}
    ws = selfvid.words_of(asr)
    assert [w["text"] for w in ws] == ["Hi", "55", "cats"]
    assert ws[1]["start"] == 0.4 and ws[1]["end"] == 1.0


def test_long_pauses_are_shortened_and_times_follow():
    segs = selfvid.keep_segments(WORDS, 6.0)
    assert segs == [(0.25, 1.45), (2.45, 5.15)]  # the 1.3 s pause after "wondered?" becomes 0.3 s; start/end silence cut
    assert selfvid.remap(0.5, segs) == 0.25 and selfvid.remap(2.6, segs) == pytest.approx(1.35)
    assert selfvid.remap(9.0, segs) == pytest.approx(3.9)


def test_sentences_and_cue_times():
    s = selfvid.sentences(WORDS)
    assert [x["text"] for x in s] == ["Have you wondered?", "It predicts the next word.", "Over and over."]
    assert selfvid.cue_time("next word", WORDS, 2.5, 4.0) == 3.2
    assert selfvid.cue_time("predicts", WORDS, 0, 9) == 2.7
    assert selfvid.cue_time("banana", WORDS, 0, 9) is None


def plan(**over):
    base = dict(title="How it answers", caption="Short and plain.", hashtags=["#AI"], pictures=[SvPicture(id="bulb", brief="a light bulb")],
                scenes=[SvScene(layout="intro", from_sentence=0, headline="How does it answer?", picture="bulb", bubble="Why?"),
                        SvScene(layout="list", from_sentence=1, rows=[SvRow(text="Search", mark="x"), SvRow(text="Predict", mark="check")]),
                        SvScene(layout="closing", from_sentence=2, headline="A pattern predictor", strike="A brain")])
    return SelfPlan(**{**base, **over})


def test_a_good_plan_has_no_problems_and_scene_times_follow_the_sentences():
    p = plan()
    assert selfvid.plan_problems(p, 3, "Have you wondered? It predicts the next word. Over and over.") == []
    assert selfvid.scene_times(p, selfvid.sentences(WORDS), 4.8) == [(0.0, 2.45), (2.45, 3.85), (3.85, 6.8)]


def test_plan_problems_catch_order_rows_pictures_and_made_up_numbers():
    bad = plan(scenes=[SvScene(layout="number", from_sentence=1, value="73%", label="sure", picture="ghost"),
                       SvScene(layout="list", from_sentence=1, rows=[SvRow(text="one")])])
    probs = " | ".join(selfvid.plan_problems(bad, 3, "no numbers here"))
    assert "first scene must start at sentence 0" in probs and "must go up" in probs
    assert "picture 'ghost' is not in pictures" in probs and "1 rows" in probs and "73" in probs
    ok = plan(scenes=[SvScene(layout="number", from_sentence=0, value="73%", label="sure", note="Example numbers")])
    assert not any("73" in x for x in selfvid.plan_problems(ok, 3, "no numbers"))


def test_claude_svgs_are_kept_only_when_they_are_plain_drawings():
    good = '<svg viewBox="0 0 200 200" width="200" height="200"><circle cx="100" cy="100" r="50" stroke="#17181f"/></svg>'
    assert selfvid.clean_svg(good).startswith('<svg width="100%" height="100%"')
    for bad in ('<svg><script>alert(1)</script></svg>', '<svg onload="x()"></svg>', '<svg><image href="http://x/y.png"/></svg>',
                '<svg><use href="#a"/></svg>', "<div>no</div>", None):
        assert selfvid.clean_svg(bad) is None


def test_scenes_escape_text_and_place_pictures(tmp_path):
    s = SvScene(layout="list", from_sentence=0, kicker="It doesn't…", rows=[SvRow(text="<b>Search</b>", picture="g", mark="x", cue="search")])
    body, anim = selfvid.scene_html(s, 2, {"g": '<img class="png" src="assets/pictures/g.png">'})
    assert "&lt;b&gt;Search" in body and 'id="s2-r0"' in body and "assets/pictures/g.png" in body and "#d64545" in body
    assert ("#s2-r0", "rise", "search") in anim


def test_build_writes_a_hyperframes_project(tmp_path):
    d = tmp_path / "runs_app" / "sv0123456ab"
    (d / "project" / "assets").mkdir(parents=True)
    selfvid.build(d, plan(), {"bulb": "<b>pic</b>"}, WORDS, 4.8, __import__("logging").getLogger("t"))
    idx = (d / "project" / "index.html").read_text(encoding="utf-8")
    assert 'data-duration="6.8"' in idx and "assets/presenter.webm" in idx and 'compositions/s2.html' in idx
    assert (d / "project" / "compositions" / "captions.html").exists() and (d / "project" / "assets" / "fonts" / "inter-700.woff2").exists()
    s0 = (d / "project" / "compositions" / "s0.html").read_text(encoding="utf-8")
    assert "How does it answer?" in s0 and "<b>pic</b>" in s0


def test_create_upload_and_listing(tmp_path):
    vid = selfvid.create("My talk", "claude", "right", root=tmp_path)
    assert selfvid.ID_RE.match(vid) and selfvid.meta(tmp_path / "runs_app" / vid)["rotate"] == "right"
    f = selfvid.save_upload(vid, "clip.MOV", io.BytesIO(b"x" * 3000), 3000, root=tmp_path, chunk=1000)
    assert f.name == "original.mov" and f.stat().st_size == 3000
    with pytest.raises(ValueError):
        selfvid.save_upload(vid, "clip.exe", io.BytesIO(b"x"), 1, root=tmp_path)
    with pytest.raises(ValueError):  # the browser stopped sending halfway
        selfvid.save_upload(vid, "clip.mp4", io.BytesIO(b"x" * 10), 100, root=tmp_path)
    with pytest.raises(ValueError):
        selfvid.create(pictures="flux", root=tmp_path)
    assert [v["id"] for v in selfvid.listing(tmp_path)] == [vid]


def test_a_self_video_has_its_own_folder_kind_and_calendar_platforms(tmp_path, monkeypatch):
    monkeypatch.setattr(app, "ROOT", tmp_path)
    d = tmp_path / "runs_app" / "sv0123456ab"
    d.mkdir(parents=True)
    (d / "selfvid.json").write_text(json.dumps({"pictures": "qwen"}))
    assert app.final_dir("runs_app", "sv0123456ab") == app.SELF_DIR
    assert social.kind_of(d) == "self"
    assert Config().social.defaults["self"] == ["linkedin", "youtube", "x"]
    assert selfvid.final_name('How: "it" works?', "sv0123456ab") == "How it works - s01 (sv0123456ab).mp4"


def test_the_app_refuses_to_start_without_a_recording(tmp_path, monkeypatch):
    monkeypatch.setattr(selfvid, "ROOT", tmp_path)
    vid = selfvid.create(root=tmp_path)
    code, body = app.Studio().start_self(vid)
    assert code == 400 and "Upload" in body["error"]
    assert app.Studio().start_self("../etc")[0] == 400
