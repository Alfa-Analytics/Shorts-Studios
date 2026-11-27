"""Stages 07-08: timing logic, generated HTML, and render verification (hyperframes/ffmpeg mocked)."""

import json
import subprocess

import pytest

from pipeline.config import Config

from pipeline.runner import run_stages, write_json
from pipeline.schemas import (Assets, Compose, Composition, Render, Script, Scripts, ShortAssets, SourceInfo, TimedSentence,
                              TimedWord, WordTimings)  # fmt: skip
from pipeline.stages import BY_ID, compose, render


KINETIC = Config(video={"template": "kinetic"})


@pytest.fixture(autouse=True)
def _kinetic(cfg):
    """These tests cover the v1 kinetic template; collage has its own tests."""
    cfg.video.template = "kinetic"

VID = "a1mI-ozLyYM"
TEXT = "Three days. That was the plan. It ran for 43 days. Nobody planned for that."


def timings() -> WordTimings:
    words, t, sent = [], 0.15, 0
    for w in TEXT.split():
        words.append(TimedWord(word=w, start=round(t, 3), end=round(t + 0.3, 3), sentence=sent, matched=True))
        t += 0.4 if not w.endswith(".") else 0.8
        sent += w.endswith(".")
    sents = [TimedSentence(text=s, part="body", beat=0, start=0, end=1) for s in ("a", "b", "c", "d")]
    return WordTimings(short_id="s01", duration_s=round(t + 0.5, 3), match_ratio=1, sentences=sents, words=words)


def script() -> Script:
    return Script(short_id="s01", title="The Three-Day Plan", hook="Three days. That was the plan.", body=["a", "b", "c"], payoff="p",
                  visual_beats=[{"starts_at": "Three days.", "template": "stat", "stat_value": "43 days"},
                                {"starts_at": "It ran for", "template": "kinetic", "keywords": ["43 days"]},
                                {"starts_at": "Nobody planned", "template": "kinetic", "keywords": ["Nobody"]},
                                {"starts_at": "this text is not spoken", "template": "kinetic", "keywords": []}],
                  caption="c", hashtags=["#a"])  # fmt: skip


def test_beats_found_in_order_and_unknown_beats_estimated():
    wt = timings()
    idx = compose.beat_word_indices(script(), wt.words)
    assert idx[:3] == [0, 6, 11] and idx[3] is None
    times = compose.resolve_beat_times(idx, wt, wt.duration_s)
    assert times[0] == 0.0 and times == sorted(times) and times[3] < wt.duration_s


def test_pops_title_first_then_spoken_number_and_no_overlap():
    wt = timings()
    s = script()
    idx = compose.beat_word_indices(s, wt.words)
    pops = compose.plan_pops(s, wt.words, idx, compose.resolve_beat_times(idx, wt, wt.duration_s), wt.duration_s)
    assert pops[0]["kind"] == "title" and pops[0]["start"] == 0.0
    stat = next(p for p in pops if p["kind"] == "stat")
    assert abs(stat["start"] - (wt.words[9].start - 0.05)) < 0.01  # when "43" is spoken
    for a, b in zip(pops, pops[1:]):
        assert a["start"] + a["duration"] <= b["start"] + 1e-6
    assert pops[0]["duration"] >= compose.TITLE_MIN_S - 0.06


def test_caption_groups_break_at_sentences_and_cover_every_word_once():
    wt = timings()
    groups = compose.caption_groups(wt.words)
    flat = [i for g in groups for i in g["words"]]
    assert flat == list(range(len(wt.words)))
    assert all(len(g["words"]) <= compose.MERGE_MAX_WORDS for g in groups)
    for g in groups:
        assert len({wt.words[i].sentence for i in g["words"]}) == 1
    for a, b in zip(groups, groups[1:]):
        assert a["start"] + a["duration"] <= b["start"] + 1e-6
    assert groups[0]["start"] >= 0.1


def test_frame_ceil():
    assert compose.frame_ceil(42.9, 30) == 42.9
    assert compose.frame_ceil(42.91, 30) == pytest.approx(42.933, abs=1e-3)


def _setup_compose(cfg, monkeypatch):
    d = cfg.runs_path / VID
    (d / "audio").mkdir(parents=True)
    (d / "audio" / "s01.wav").write_bytes(b"RIFF")
    wt = timings()
    write_json(d / "audio" / "s01.words.json", wt)
    write_json(d / "scripts.json", Scripts(source=SourceInfo(video_id=VID, url="u", title="t", channel="c", duration_s=1), scripts=[script()], backend="claude"))
    write_json(d / "assets.json", Assets(shorts=[ShortAssets(short_id="s01", audio="audio/s01.wav", words="audio/s01.words.json",
                                                             duration_s=wt.duration_s, voice="v", match_ratio=1)]))  # fmt: skip
    monkeypatch.setattr(compose, "check_project", lambda proj, ctx: (True, [], ["a warning"]))
    return d


def test_compose_writes_a_complete_project(cfg, monkeypatch):
    d = _setup_compose(cfg, monkeypatch)
    res = run_stages(VID, cfg, [BY_ID["07"]])
    assert res.status == "done", res.error_message
    c = Compose.model_validate_json((d / "compose.json").read_text()).compositions[0]
    proj = d / c.path
    for f in ("index.html", "compositions/bg.html", "compositions/pops.html", "compositions/captions.html", "assets/voice.wav", "assets/vendor/gsap.min.js"):
        assert (proj / f).exists(), f
    html = "".join((proj / f).read_text(encoding="utf-8") for f in ("index.html", "compositions/bg.html", "compositions/pops.html", "compositions/captions.html"))
    assert "{{" not in html
    assert f'data-duration="{c.duration_s:.3f}"' in (proj / "index.html").read_text(encoding="utf-8")
    assert 'class="clip cap-group"' in html and 'class="clip pop pop-title"' in html and 'id="voice"' in html
    assert c.templates == ["kinetic", "stat"] and c.templates_requested == ["kinetic", "stat"] and c.lint_ok and c.cards == 1
    card = next((proj / "compositions").glob("card1-stat.html")).read_text(encoding="utf-8")
    assert "const VALUE = 43.0;" in card and 'id="card1-stat"' in (proj / "index.html").read_text(encoding="utf-8")


def test_compose_rerun_when_words_change(cfg, monkeypatch):
    d = _setup_compose(cfg, monkeypatch)
    run_stages(VID, cfg, [BY_ID["07"]])
    assert run_stages(VID, cfg, [BY_ID["07"]]).stages[0].status == "cached"
    wt = timings()
    wt.words[0].start = 0.2
    write_json(d / "audio" / "s01.words.json", wt)
    assert run_stages(VID, cfg, [BY_ID["07"]]).stages[0].status == "ran"


def test_render_verifies_with_ffprobe(cfg, monkeypatch):
    d = cfg.runs_path / VID
    (d / "compose" / "s01").mkdir(parents=True)
    write_json(d / "compose.json", Compose(compositions=[Composition(short_id="s01", path="compose/s01", duration_s=42.9, fps=30, templates=["kinetic"], lint_ok=True)]))
    seen = {}

    def fake_run(cmd, **kw):
        if "render" in cmd:
            seen["render"] = cmd
            open(cmd[cmd.index("--output") + 1], "wb").write(b"mp4")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    probe = {"format": {"duration": "42.9"}, "streams": [
        {"codec_type": "video", "codec_name": "h264", "width": 1080, "height": 1920, "avg_frame_rate": "30/1"}]}  # no audio  # fmt: skip
    monkeypatch.setattr(render.subprocess, "run", fake_run)
    monkeypatch.setattr(render, "probe", lambda ffprobe, path: probe)
    monkeypatch.setattr(render, "hyperframes_bin", lambda: "hyperframes")
    monkeypatch.setattr(render, "find_exe", lambda name: name)
    res = run_stages(VID, cfg, [BY_ID["08"]])
    assert res.status == "done", res.error_message
    r = Render.model_validate_json((d / "render.json").read_text()).shorts[0]
    assert r.problems == ["no audio stream"] and r.mp4 == "out/s01.mp4"
    assert seen["render"][seen["render"].index("--quality") + 1] == "looks"


def test_parse_stat_values():
    assert compose.parse_stat("43 days") | {} == {"prefix": "", "value": 43.0, "decimals": 0, "grouping": False, "suffix": " days", "text": "43 days"}
    assert compose.parse_stat("About 170")["prefix"] == "About " and compose.parse_stat("About 170")["value"] == 170
    s = compose.parse_stat("250,000")
    assert s["value"] == 250000 and s["grouping"]
    assert compose.parse_stat("1.5%")["decimals"] == 1 and compose.parse_stat("1.5%")["suffix"] == "%"
    assert compose.parse_stat("no number") is None


def test_stat_card_lands_on_spoken_number_and_pops_avoid_it():
    wt = timings()
    s = script()
    idx = compose.beat_word_indices(s, wt.words)
    times = compose.resolve_beat_times(idx, wt, wt.duration_s)
    cards = compose.plan_cards(s, wt.words, idx, times, wt.duration_s)
    assert [c["kind"] for c in cards] == ["stat"]
    c = cards[0]
    assert c["land"] == wt.words[9].start and c["start"] <= c["land"]
    assert c["start"] >= compose.TITLE_MIN_S
    pops = compose.fit_pops_around(compose.plan_pops(s, wt.words, idx, times, wt.duration_s, skip_beats={0}), cards)
    for p in pops:
        assert p["start"] + p["duration"] <= c["start"] or p["start"] >= c["start"] + c["duration"]


def test_quote_card_spans_the_quoted_words():
    words = [TimedWord(word=w, start=i * 0.4, end=i * 0.4 + 0.3, sentence=0, matched=True)
             for i, w in enumerate('As Pape puts it, "it never did succeed in paralyzing Iraq." Then more words follow here.'.split())]  # fmt: skip
    s = Script(short_id="s01", title="T", hook="h", body=["a", "b", "c"], payoff="p", caption="c", hashtags=["#a"],
               verbatim_quote={"text": "it never did succeed in paralyzing Iraq", "attribution": "Robert Pape"},
               visual_beats=[{"starts_at": "As Pape puts it", "template": "quote"}])  # fmt: skip
    idx = compose.beat_word_indices(s, words)
    cards = compose.plan_cards(s, words, idx, [0.0], 8.0)
    assert len(cards) == 1 and [words[i].word for i in cards[0]["word_idx"]][0] == '"it'
    assert words[cards[0]["word_idx"][-1]].word == 'Iraq."'
    vals = compose.card_values(cards[0], words, s)
    assert "Robert Pape" in vals["ATTRIBUTION"] and '"' not in vals["WORDS_HTML"].split(">")[1]


def test_stat_label_takes_the_words_after_the_number():
    words = [TimedWord(word=w, start=i, end=i + 0.5, sentence=0, matched=True) for i, w in enumerate("about 170 people aboard. Then".split())]
    assert compose.stat_label(words, 1, compose.parse_stat("About 170")) == "people aboard"


def test_caption_groups_split_at_quote_edges():
    words = [TimedWord(word=w, start=i * 0.3, end=i * 0.3 + 0.25, sentence=0, matched=True) for i, w in enumerate('it "never did succeed in paralyzing'.split())]
    groups = compose.caption_groups(words, quoted={1, 2, 3, 4, 5})
    assert groups[0]["words"] == [0] and all(set(g["words"]) <= {1, 2, 3, 4, 5} for g in groups[1:])
