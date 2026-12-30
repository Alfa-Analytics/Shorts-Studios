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
    assert selfvid.scene_times(p, selfvid.sentences(WORDS), 4.8) == [(0.0, 2.45), (2.45, 3.85), (3.85, 5.2)]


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
    assert 'data-duration="8.2"' in idx and "assets/presenter.webm" in idx and 'compositions/s2.html' in idx
    assert 'data-composition-id="outro"' in idx and 'Follow Alfa Analytics for more' in (d / "project" / "compositions" / "outro.html").read_text(encoding="utf-8")
    assert (d / "project" / "compositions" / "captions.html").exists() and (d / "project" / "assets" / "fonts" / "inter-700.woff2").exists()
    assert (d / "project" / "assets" / "brand-mark.svg").exists()
    s0 = (d / "project" / "compositions" / "s0.html").read_text(encoding="utf-8")
    assert "How does it answer?" in s0 and "<b>pic</b>" in s0


def test_the_closing_scene_does_not_fade_before_the_outro_covers_it(tmp_path):
    # OWNER 2026-12-15: the blur-at-the-end bug was a 0.25s fade on the closing scene while the outro was still
    # popping in. The closing scene (last one before the outro) must stay opaque; the z-index-5 outro covers it.
    # Intermediate scenes still crossfade.
    d = tmp_path / "runs_app" / "sv0123456ab"
    (d / "project" / "assets").mkdir(parents=True)
    selfvid.build(d, plan(), {"bulb": "<b>pic</b>"}, WORDS, 4.8, __import__("logging").getLogger("t"))
    s2 = (d / "project" / "compositions" / "s2.html").read_text(encoding="utf-8")  # closing scene (from_sentence=2)
    assert 'tl.to("#s2-st", {opacity: 0' not in s2, "the closing scene must not fade out before the outro"
    s0 = (d / "project" / "compositions" / "s0.html").read_text(encoding="utf-8")  # intermediate scene
    assert 'tl.to("#s0-st", {opacity: 0' in s0, "intermediate scenes should still crossfade"


def test_the_strike_card_id_does_not_collide_with_the_stage_id(tmp_path):
    # OWNER 2026-12-15: the strike card used to share the stage wrapper's id `s{k}-st`, so its rise / fade
    # animations hit the whole stage. The strike now has its own id `s{k}-sk`.
    p = plan(scenes=[SvScene(layout="intro", from_sentence=0, headline="How?", picture="bulb"),
                     SvScene(layout="list", from_sentence=1, rows=[SvRow(text="A"), SvRow(text="B")]),
                     SvScene(layout="closing", from_sentence=2, headline="X", strike="Y")])
    d = tmp_path / "runs_app" / "sv0123456ab"
    (d / "project" / "assets").mkdir(parents=True)
    selfvid.build(d, p, {"bulb": "<b>pic</b>"}, WORDS, 4.8, __import__("logging").getLogger("t"))
    s2 = (d / "project" / "compositions" / "s2.html").read_text(encoding="utf-8")
    assert 'id="s2-sk"' in s2 and s2.count('id="s2-st"') == 1, "the strike card must have its own id"


def test_create_upload_and_listing(tmp_path):
    vid = selfvid.create("My talk", "claude", "right", root=tmp_path)
    m = selfvid.meta(tmp_path / "runs_app" / vid)
    assert selfvid.ID_RE.match(vid) and m["rotate"] == "right" and m["gaze"] == "fix"  # OWNER 2026-12-15: default on
    f = selfvid.save_upload(vid, "clip.MOV", io.BytesIO(b"x" * 3000), 3000, root=tmp_path, chunk=1000)
    assert f.name == "original.mov" and f.stat().st_size == 3000
    with pytest.raises(ValueError):
        selfvid.save_upload(vid, "clip.exe", io.BytesIO(b"x"), 1, root=tmp_path)
    with pytest.raises(ValueError):  # the browser stopped sending halfway
        selfvid.save_upload(vid, "clip.mp4", io.BytesIO(b"x" * 10), 100, root=tmp_path)
    with pytest.raises(ValueError):
        selfvid.create(pictures="flux", root=tmp_path)
    with pytest.raises(ValueError):
        selfvid.create(gaze="warp", root=tmp_path)
    assert [v["id"] for v in selfvid.listing(tmp_path)] == [vid]


def test_gaze_step_is_before_the_cutout_and_the_default_is_on():
    # OWNER 2026-12-15: a new step centres the speaker's eyes on the camera, between the trim and the cut-out
    assert list(selfvid.STEPS) == ["01", "02", "03", "04", "05", "06", "07", "08", "09"]
    assert "eyes on the camera" in selfvid.STEPS["04"].lower()
    assert "cut you out" in selfvid.STEPS["05"].lower()
    assert selfvid.GAZE_MODES == ("fix", "off")


def test_gaze_step_is_skipped_when_meta_says_off(tmp_path, monkeypatch):
    """OWNER 2026-12-15: a video the owner marked `gaze: off` must not touch Docker, the GPU or the clip."""
    import logging
    vid = selfvid.create("", gaze="off", root=tmp_path)
    d = tmp_path / "runs_app" / vid
    (d / "work").mkdir(parents=True)
    (d / "work" / "cut.mp4").write_bytes(b"\0\0\0\x18ftypmp42")
    def _no_run(*a, **k):
        raise AssertionError("step_gaze must not spawn a subprocess when gaze is 'off'")
    monkeypatch.setattr(selfvid.subprocess, "run", _no_run)
    class _Cfg:
        class gpus:
            transcribe = 1
    selfvid.step_gaze(_Cfg(), d, logging.getLogger("t"))
    assert (d / "work" / "cut.mp4").read_bytes().startswith(b"\0\0\0\x18")


def test_gaze_step_skips_when_lipsync_is_missing(tmp_path, monkeypatch):
    """A VM without C:/lipsync weights must not fail the pipeline; the clip is left alone, nothing is backed up."""
    import logging
    vid = selfvid.create("", gaze="fix", root=tmp_path)
    d = tmp_path / "runs_app" / vid
    (d / "work").mkdir(parents=True)
    (d / "work" / "cut.mp4").write_bytes(b"\0\0\0\x18ftypmp42")
    monkeypatch.setattr(selfvid, "LIPSYNC_ROOT", tmp_path / "nope")
    class _Cfg:
        class gpus:
            transcribe = 1
    selfvid.step_gaze(_Cfg(), d, logging.getLogger("t"))
    assert (d / "work" / "cut.mp4").read_bytes().startswith(b"\0\0\0\x18")
    assert not (d / "work" / "cut_pre_gaze.mp4").exists()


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


def test_the_split_screen_template_puts_the_visuals_on_top_and_the_speakers_own_video_below(tmp_path):
    """OWNER 2026-12-17: a second template, picked before the video is made: visuals on a grid panel on top, the
    speaker's own recording (background kept, no cut-out) below, captions in a dark box on the line between."""
    vid = selfvid.create("Split", "claude", "none", root=tmp_path, template="split")
    d = tmp_path / "runs_app" / vid
    assert selfvid.meta(d)["template"] == "split" and selfvid.listing(tmp_path)[0]["template"] == "split"
    with pytest.raises(ValueError):
        selfvid.create(template="wavy", root=tmp_path)
    (d / "work").mkdir()
    (d / "work" / "cut.mp4").write_bytes(b"video")
    (d / "project" / "assets").mkdir(parents=True)
    selfvid.build(d, plan(), {"bulb": "<b>pic</b>"}, WORDS, 4.8, __import__("logging").getLogger("t"))
    idx = (d / "project" / "index.html").read_text(encoding="utf-8")
    assert "assets/speaker.mp4" in idx and "presenter.webm" not in idx and f"height: {selfvid.SPLIT_Y}px" in idx
    assert (d / "project" / "assets" / "speaker.mp4").read_bytes() == b"video"
    s0 = (d / "project" / "compositions" / "s0.html").read_text(encoding="utf-8")
    assert '<div class="fit">' in s0 and selfvid.SPLIT_FIT in s0  # the scenes are scaled into the top panel
    cap = (d / "project" / "compositions" / "captions.html").read_text(encoding="utf-8")
    assert f"top: {selfvid.SPLIT_Y - 44}px" in cap and 'class="bx"' in cap
    # the default stays the speaker box
    assert selfvid.meta(tmp_path / "runs_app" / selfvid.create(root=tmp_path))["template"] == "box"

def test_the_head_out_of_the_box_template_lets_the_head_rise_above_the_violet_panel(tmp_path, monkeypatch):
    """OWNER 2026-12-30: "the head is actually out of the background ... not inside of it"."""
    vid = selfvid.create("Out", "claude", "none", root=tmp_path, template="out")
    d = tmp_path / "runs_app" / vid
    (d / "project" / "assets").mkdir(parents=True)
    selfvid.build(d, plan(), {"bulb": "<b>pic</b>"}, WORDS, 4.8, __import__("logging").getLogger("t"))
    idx = (d / "project" / "index.html").read_text(encoding="utf-8")
    assert idx.index('id="panel"') < idx.index('id="pclip"') < idx.index('id="presenter"')  # the speaker is in front of the panel
    assert f"top: {round(selfvid.OUT_H * selfvid.OUT_RISE)}px; bottom: 0" in idx  # the panel starts below the top of the head
    assert selfvid.BY + selfvid.BH - max(selfvid.OUT_H, selfvid.OUT_H_TALL) > selfvid.OUT_CAPTION_Y + 90  # and the head stays under the captions
    # the speaker is cut out, with the head kept whole; an upright recording gets a taller crop
    calls = []
    monkeypatch.setattr("pipeline.gpu.run_worker", lambda *a, **k: None)
    monkeypatch.setattr(selfvid, "_size", lambda f: (1080, 1920))
    monkeypatch.setattr(selfvid.subprocess, "run", lambda c, **k: calls.append(c) or __import__("types").SimpleNamespace(returncode=0, stdout="", stderr=""))
    cfg = __import__("types").SimpleNamespace(gpus=__import__("types").SimpleNamespace(transcribe=1))
    selfvid.step_cutout(cfg, d, __import__("logging").getLogger("t"))
    assert calls[0][-3:] == ["960", str(selfvid.OUT_TALL), "out"]
    monkeypatch.setattr(selfvid, "_size", lambda f: (960, selfvid.OUT_TALL))
    css, _ = selfvid._speaker_html(d / "project", 4.8, True)
    assert f"width: {round(selfvid.OUT_H_TALL * 960 / selfvid.OUT_TALL)}px" in css and f"width: {selfvid.BW}px" in css  # the violet panel keeps its full width
    # one border around the whole video, none around the speaker
    assert 'id="frame"' in idx and f"#frame {{ position: absolute; inset: {selfvid.OUT_INSET}px;" in css and "edge" not in css
    # hair the camera cut off is never shown standing free: the panel then covers the whole head
    (d / "work").mkdir(exist_ok=True)
    (d / "work" / "hair_cut.json").write_text("true")
    assert selfvid._hair_cut(d) and "top: 0px; bottom: 0" in selfvid._speaker_html(d / "project", 4.8, True, True)[0]
    box = tmp_path / "runs_app" / selfvid.create(root=tmp_path)
    selfvid.step_cutout(cfg, box, __import__("logging").getLogger("t"))
    assert calls[1][-2:] == ["960", "640"]  # the speaker box is as before


def test_a_drawing_that_runs_off_its_picture_is_noticed(tmp_path):
    """OWNER 2026-12-30: "make sure you dont cut any of the image corners"."""
    import subprocess

    py = selfvid.ROOT / "workers" / "qwen" / ".venv" / "Scripts" / "python.exe"  # numpy + PIL live in the worker, not here
    if not py.exists():
        pytest.skip("the picture worker is not installed")
    code = f"""
import sys; sys.path.insert(0, r"{selfvid.ROOT / 'workers' / 'qwen'}")
import cutout
from PIL import Image, ImageDraw
for name, box in (("whole", (60, 60, 240, 240)), ("cut", (150, 60, 330, 240))):
    im = Image.new("RGB", (300, 300), (40, 40, 40))
    ImageDraw.Draw(im).rounded_rectangle(box, 20, fill="white")
    im.save(name + ".png")
    r = cutout.cut(name + ".png", name + "-o.png")
    print(name, r["ok"], r["cut_off"])
"""
    r = subprocess.run([str(py), "-c", code], capture_output=True, text=True, cwd=tmp_path)
    assert r.stdout.split() == ["whole", "True", "False", "cut", "True", "True"], r.stderr
