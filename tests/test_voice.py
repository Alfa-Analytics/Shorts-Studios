"""Stage 06 pieces that don't need a GPU: sentence planning, word-time alignment, assembly with fake TTS."""

import json
import wave

import pytest

from pipeline.runner import run_stages, write_json
from pipeline.schemas import Assets, Script, Scripts, SourceInfo, WordTimings
from pipeline.stages import BY_ID, voice
from pipeline.tools import find_exe

VID = "a1mI-ozLyYM"


def script(sid="s01"):
    return Script(short_id=sid, title="t", hook="Three days. It lasted 43.", body=["Beat one here.", "Beat two. Still two.", "Beat three."],
                  payoff="Pay it off.", visual_beats=[{"starts_at": "Three days.", "template": "kinetic"}], caption="c", hashtags=["#a"])  # fmt: skip


def test_plan_sentences_tags_parts_and_beats():
    plan = voice.plan_sentences(script())
    assert [(p["part"], p["beat"], p["text"]) for p in plan] == [
        ("hook", 0, "Three days."), ("hook", 0, "It lasted 43."), ("body", 0, "Beat one here."), ("body", 1, "Beat two."),
        ("body", 1, "Still two."), ("body", 2, "Beat three."), ("payoff", 0, "Pay it off.")]  # fmt: skip


SENTS = [{"text": "Three days. It lasted 43.", "part": "hook", "beat": 0, "start": 0.2, "end": 2.5},
         {"text": "Nobody planned for that.", "part": "body", "beat": 0, "start": 3.0, "end": 4.6}]  # fmt: skip


def test_align_uses_heard_times_and_interpolates_misheard_words():
    heard = [{"word": "Three", "start": 0.2, "end": 0.5}, {"word": "days.", "start": 0.5, "end": 0.9},
             {"word": "It", "start": 1.2, "end": 1.3}, {"word": "lasted", "start": 1.3, "end": 1.7},
             {"word": "forty-three.", "start": 1.7, "end": 2.4},
             {"word": "Nobody", "start": 3.0, "end": 3.4}, {"word": "planned", "start": 3.4, "end": 3.8},
             {"word": "for", "start": 3.8, "end": 3.9}, {"word": "that.", "start": 3.9, "end": 4.5}]  # fmt: skip
    t = voice.align_words("s01", SENTS, heard, 5.0)
    assert [w.word for w in t.words] == ["Three", "days.", "It", "lasted", "43.", "Nobody", "planned", "for", "that."]
    w43 = t.words[4]
    assert not w43.matched and 1.7 <= w43.start < w43.end <= 2.5  # "43" heard as "forty-three": interpolated in its sentence
    assert t.words[0].start == 0.2 and t.words[5].sentence == 1
    assert t.match_ratio == pytest.approx(8 / 9, abs=0.01)
    starts = [w.start for w in t.words]
    assert starts == sorted(starts)


def test_align_ignores_matches_in_the_wrong_sentence():
    heard = [{"word": "that", "start": 0.3, "end": 0.6}]  # "that" heard during sentence 0, but the script has it in sentence 1
    t = voice.align_words("s01", SENTS, heard, 5.0)
    assert not t.words[-1].matched and t.words[-1].start >= 3.0


def test_align_with_nothing_heard_spreads_words_over_sentences():
    t = voice.align_words("s01", SENTS, [], 5.0)
    assert t.match_ratio == 0 and t.words[0].start == 0.2 and t.words[-1].end <= 4.6


@pytest.mark.skipif(not find_exe("ffmpeg"), reason="needs ffmpeg")
def test_stage_with_fake_workers(cfg, monkeypatch):
    """Real ffmpeg assembly/mastering; the GPU workers are replaced by tone generators."""
    import math
    import struct

    def fake_worker(worker, script_name, args, **kw):
        if worker == "tts":
            job = json.loads(open(args[0], encoding="utf-8").read())
            for item in job["items"]:
                with wave.open(item["out"], "wb") as w:  # 0.1 s silence + 1 s tone + 0.2 s silence at 24 kHz
                    w.setnchannels(1), w.setsampwidth(2), w.setframerate(24000)
                    tone = b"".join(struct.pack("<h", int(8000 * math.sin(2 * math.pi * 220 * i / 24000))) for i in range(24000))
                    w.writeframes(b"\0\0" * 2400 + tone + b"\0\0" * 4800)
        else:
            jobs = json.loads(open(args[args.index("--jobs") + 1], encoding="utf-8").read())
            for _, out in jobs:
                open(out, "w").write(json.dumps({"segments": []}))
        return []

    monkeypatch.setattr(voice, "run_worker", fake_worker)
    monkeypatch.setattr(voice, "require_vram", lambda *a, **k: None)
    cfg.voice.sample = "does/not/exist.wav"
    cfg.assets.music_dir = "does/not/exist"
    d = cfg.runs_path / VID
    write_json(d / "scripts.json", Scripts(source=SourceInfo(video_id=VID, url="u", title="t", channel="c", duration_s=1), scripts=[script()], backend="claude"))
    res = run_stages(VID, cfg, [BY_ID["06"]])
    assert res.status == "done", res.error_message
    a = Assets.model_validate_json((d / "assets.json").read_text())
    sa = a.shorts[0]
    assert sa.voice == "chatterbox-default" and sa.music is None
    # 7 sentences x ~1 s of tone, pauses, lead-in and tail -> about 9-11 s
    assert 8.5 < sa.duration_s < 11.5
    with wave.open(str(d / "audio" / "s01.wav")) as w:
        assert w.getframerate() == 48000 and w.getnchannels() == 2
    wt = WordTimings.model_validate_json((d / sa.words).read_text())
    assert len(wt.sentences) == 7 and wt.sentences[2].part == "body"
    assert wt.sentences[2].start - wt.sentences[1].end > 0.45  # pause after the hook


@pytest.mark.skipif(not find_exe("ffmpeg"), reason="needs ffmpeg")
def test_stage_with_qwen_engine_uses_qwen_worker(cfg, monkeypatch):
    """voice.engine qwen: the Qwen3-TTS worker gets custom-voice items with the preset speaker."""
    calls = {}

    def fake_worker(worker, script_name, args, **kw):
        calls.setdefault(worker, []).append(args)
        if worker == "qwen_tts":
            job = json.loads(open(args[0], encoding="utf-8").read())
            for item in job["items"]:
                assert item["mode"] == "custom" and item["speaker"] == "Aiden" and item["text"]
                with wave.open(item["out"], "wb") as w:
                    w.setnchannels(1), w.setsampwidth(2), w.setframerate(24000)
                    w.writeframes(b"\0\0" * 1200 + b"\x10\x20" * 12000 + b"\0\0" * 2400)
        elif worker == "asr":
            jobs = json.loads(open(args[args.index("--jobs") + 1], encoding="utf-8").read())
            for _, out in jobs:
                open(out, "w").write(json.dumps({"segments": []}))
        return []

    monkeypatch.setattr(voice, "run_worker", fake_worker)
    monkeypatch.setattr(voice, "require_vram", lambda *a, **k: None)
    cfg.voice.engine = "qwen"
    cfg.assets.music_dir = "does/not/exist"
    d = cfg.runs_path / VID
    write_json(d / "scripts.json", Scripts(source=SourceInfo(video_id=VID, url="u", title="t", channel="c", duration_s=1), scripts=[script()], backend="claude"))
    res = run_stages(VID, cfg, [BY_ID["06"]], force=True)
    assert res.status == "done", res.error_message
    assert set(calls) == {"qwen_tts", "asr"}
    assert Assets.model_validate_json((d / "assets.json").read_text()).shorts[0].voice == "qwen3-tts Aiden"


def test_voice_signature_changes_with_engine_and_speaker(cfg):
    from pipeline import tts

    a = tts.voice_signature(cfg)
    cfg.voice.engine = "qwen"
    b = tts.voice_signature(cfg)
    cfg.voice.qwen_speaker = "Ryan"
    assert len({json.dumps(a), json.dumps(b), json.dumps(tts.voice_signature(cfg))}) == 3


def test_qwen_speaks_each_script_part_as_one_piece():
    plan = voice.plan_sentences(script())
    units = voice.speech_units(plan, "qwen")
    assert [u["text"] for u in units] == ["Three days. It lasted 43.", "Beat one here.", "Beat two. Still two.", "Beat three.", "Pay it off."]
    assert units[2]["sentences"] == [3, 4]
    assert len(voice.speech_units(plan, "chatterbox")) == len(plan)  # Chatterbox stays sentence by sentence


def test_garbled_piece_is_found_from_the_word_timings():
    from pipeline.schemas import TimedWord, WordTimings

    sents = [{"unit": 0}, {"unit": 0}, {"unit": 1}]
    words = [TimedWord(word="w", start=i, end=i + 0.5, sentence=0 if i < 5 else 2, matched=i < 5 or i >= 8) for i in range(10)]
    t = WordTimings(short_id="s01", duration_s=10, match_ratio=0.7, sentences=[], words=words)
    assert voice.garbled_units(t, sents, 2) == [1]  # piece 2: 2 of 5 words heard


@pytest.mark.skipif(not find_exe("ffmpeg"), reason="needs ffmpeg")
def test_linear_loudnorm_measures_first(tmp_path):
    import math
    import struct

    f = tmp_path / "tone.wav"
    with wave.open(str(f), "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(48000)
        w.writeframes(b"".join(struct.pack("<h", int(3000 * math.sin(2 * math.pi * 220 * i / 48000))) for i in range(48000 * 4)))

    class Ctx:
        class log:  # noqa: N801
            @staticmethod
            def warning(*a): raise AssertionError(a)

    chain = voice.linear_loudnorm(find_exe("ffmpeg"), f, -16.0, Ctx)
    assert chain.startswith("volume=") and "alimiter=limit=0.841" in chain and "loudnorm" not in chain


def test_an_unheard_last_word_ends_before_the_next_sentence_of_its_piece():
    sents = [{"text": "Back in the nineties.", "part": "body", "beat": 0, "start": 1.0, "end": 9.0, "unit": 0, "shared": True},
             {"text": "He said no.", "part": "body", "beat": 0, "start": 1.0, "end": 9.0, "unit": 0, "shared": True}]  # fmt: skip
    heard = [{"word": w, "start": s, "end": s + 0.3} for w, s in [("back", 1.0), ("in", 1.4), ("the", 1.7), ("90s", 2.0), ("he", 3.0), ("said", 3.4), ("no", 3.8)]]
    t = voice.align_words("s01", sents, heard, 10.0)
    nineties = next(w for w in t.words if w.word == "nineties.")
    assert not nineties.matched and nineties.end <= 3.0  # not stretched to the piece's end (9 s)
    assert t.sentences[0].end <= 3.0 and t.sentences[1].start == 3.0


def test_long_pauses_inside_a_piece_are_cut_to_a_natural_length():
    import math
    import struct

    def tone(sec):
        return b"".join(struct.pack("<h", int(8000 * math.sin(2 * math.pi * 220 * i / voice.SR))) for i in range(int(sec * voice.SR)))

    def gap(sec):
        return b"\0\0" * int(sec * voice.SR)

    pcm = tone(1) + gap(0.9) + tone(1) + gap(0.3) + tone(1)
    out = voice.shorten_pauses(pcm, 400)
    assert abs(len(out) / 2 / voice.SR - (3 + 0.4 + 0.3)) < 0.03  # the 0.9 s pause -> 0.4 s; the short one is kept
