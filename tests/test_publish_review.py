"""Stage 09 (manifest, README, SRT) and the review report, on a fake finished run."""

import json

from pipeline.runner import run_stages, write_json
from pipeline.schemas import (Manifest, Moment, Render, RenderedShort, Script, Scripts, SelectedShort, Selection, SourceInfo,
                              TimedSentence, TimedWord, WordTimings)  # fmt: skip
from pipeline.stages import BY_ID, publish
from pipeline.review import write_review

VID = "a1mI-ozLyYM"
SRC = SourceInfo(video_id=VID, url=f"https://www.youtube.com/watch?v={VID}", title="Episode", channel="Chan", duration_s=600)


def words():
    out, t = [], 0.15
    for i, w in enumerate("Three days. That was the promise and it lasted forty three days in the end.".split()):
        out.append(TimedWord(word=w, start=round(t, 2), end=round(t + 0.3, 2), sentence=0 if i < 2 else 1, matched=True))
        t += 0.35
    return out


def setup(cfg):
    d = cfg.runs_path / VID
    (d / "out").mkdir(parents=True)
    (d / "audio").mkdir()
    m = Moment(id="m08", start=1640, end=1833, speaker="GUEST", topic="t", claim="claim", why_it_matters="w", quote_verbatim="it went on for 43 days",
               hook_potential=9, emotional_intensity=7, standalone=True, angle="history")  # fmt: skip
    write_json(d / "selection.json", Selection(source=SRC, shorts=[SelectedShort(short_id="s01", moment=m, angle="history", reason="best", context_text="it went on for 43 days")]))
    sc = Script(short_id="s01", title="Three Days", hook="Three days.", body=["One beat here.", "Two beats here.", "Three beats here."], payoff="Done.",
                visual_beats=[{"starts_at": "Three days.", "template": "kinetic"}], caption="Cap.", hashtags=["#war"])  # fmt: skip
    write_json(d / "scripts.json", Scripts(source=SRC, scripts=[sc], backend="claude"))
    ws = words()
    write_json(d / "audio" / "s01.words.json", WordTimings(short_id="s01", duration_s=6, match_ratio=1, words=ws,
               sentences=[TimedSentence(text="x", part="hook", beat=0, start=0, end=1)]))  # fmt: skip
    write_json(d / "render.json", Render(shorts=[RenderedShort(short_id="s01", mp4="out/s01.mp4", contact_sheet="out/s01.contact.jpg", duration_s=6.0,
               width=1080, height=1920, fps=30, video_codec="h264", audio_codec="aac", has_audio=True, size_mb=1, render_s=10)]))  # fmt: skip
    return d


def test_srt_cues_respect_limits_and_order():
    cues = publish.srt_cues(words())
    assert cues[0][2] == "Three days."  # sentence boundary
    for a, b, text in cues:
        assert len(text) <= publish.SRT_MAX_CHARS and len(text.split()) <= publish.SRT_MAX_WORDS and b > a
    assert all(cues[i][1] <= cues[i + 1][0] + 1e-9 for i in range(len(cues) - 1))
    srt = publish.to_srt(words())
    assert srt.startswith("1\n00:00:00,150 --> ")


def test_publish_writes_manifest_readme_and_srt(cfg):
    d = setup(cfg)
    res = run_stages(VID, cfg, [BY_ID["09"]])
    assert res.status == "done", res.error_message
    man = Manifest.model_validate_json((d / "out" / "manifest.json").read_text())
    e = man.shorts[0]
    assert e.source_url.endswith("&t=1640s") and e.source_timestamp == "00:27:20-00:30:33"
    assert e.script_text.startswith("Three days. One beat here.")
    assert (d / "out" / "s01.srt").exists()
    assert "Inspired by: 00:27:20-00:30:33" in (d / "out" / "README.md").read_text(encoding="utf-8")


def test_review_report_has_every_section_and_prefills_feedback(cfg):
    d = setup(cfg)
    (d / "feedback.json").write_text(json.dumps({"shorts": {"s01": {"rating": 4, "notes": "pacing is good"}}}))
    page = write_review(d, cfg).read_text(encoding="utf-8")
    for needle in ("Three Days", 'src="out/s01.mp4"', "&t=1640s", "it went on for 43 days", "words/min", "originality",
                   "Audio", "Video", "Download feedback.json", "pacing is good", 'value="4" checked', "Run config"):  # fmt: skip
        assert needle in page, needle


def test_review_shows_before_after_when_a_previous_render_exists(cfg):
    d = setup(cfg)
    (d / "out" / "history").mkdir()
    (d / "out" / "history" / "s01.20261112-010000.mp4").write_bytes(b"old")
    page = write_review(d, cfg).read_text(encoding="utf-8")
    assert "before" in page and "out/history/s01.20261112-010000.mp4" in page
