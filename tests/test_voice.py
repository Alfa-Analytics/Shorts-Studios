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
                assert item["seed"] - cfg.voice.seed - 5 in (0, *voice.RETRY_SEEDS)  # the short's voice_seed: a re-take (OWNER 2026-12-09)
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
    write_json(d / "scripts.json", Scripts(source=SourceInfo(video_id=VID, url="u", title="t", channel="c", duration_s=1),
                                           scripts=[script().model_copy(update={"voice_seed": 5})], backend="claude"))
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


def test_the_voice_says_brand_names_and_money_the_way_people_say_them(tmp_path):
    """OWNER 2026-12-08 (the supervisor: "n8n pronunciation incorrect", "Fivetran pronunciation incorrect", "what is 50
    kilo dollars"): only what the voice SAYS changes; the script (and so the captions) keep their own spelling."""
    import json

    from pipeline import tts
    from pipeline.config import Config

    cfg = Config()
    assert tts.spoken_form(cfg, "n8n, an automation tool, runs it. N8N too.") == "N eight N, an automation tool, runs it. N eight N too."
    assert tts.spoken_form(cfg, "Fivetran pulls it in.") == "Five-tran pulls it in."
    assert tts.spoken_form(cfg, "The result: $50K in churn risk. Plus $185K, $4.2M and $1.5B.") ==         "The result: 50 thousand dollars in churn risk. Plus 185 thousand dollars, 4.2 million dollars and 1.5 billion dollars."
    assert tts.spoken_form(cfg, "A 5 Mbps line and a 50K-row table.") == "A 5 Mbps line and a 50 thousand-row table."  # Mbps is no million
    # OWNER 2026-12-08 (supervisor: "the interpreter reads $200 as 200 cents"; "make it 50k customers"; "12+ hours per week")
    assert tts.spoken_form(cfg, "From $200 to $1.50, then $0.25 and $1,200.") == "From 200 dollars to 1 dollar and 50 cents, then 25 cents and 1,200 dollars."
    assert tts.spoken_form(cfg, "A $5.81 million goal, a $2 billion deal.") == "A 5.81 million dollars goal, a 2 billion dollars deal."
    assert tts.spoken_form(cfg, "Calls went up 3.5x. Not 0x1F or 4x4.") == "Calls went up 3.5 times. Not 0x1F or 4x4."
    assert tts.spoken_form(cfg, "50K customers, $1.8M at risk, 12+ hours a week, 20-plus posts.") ==         "50 thousand customers, 1.8 million dollars at risk, 12 plus hours a week, 20-plus posts."
    seen = {}

    def runner(worker, script, args, **kw):
        seen["job"] = json.loads(open(args[0], encoding="utf-8").read())

    tts.synth(cfg.model_copy(update={"voice": cfg.voice.model_copy(update={"engine": "qwen"})}),
              [{"id": "a", "text": "n8n saved $50K.", "out": str(tmp_path / "a.wav")}], tmp_path / "job.json", runner=runner, stage="06", log=None, timeout_s=5)
    assert seen["job"]["items"][0]["text"] == "N eight N saved 50 thousand dollars."
    assert tts.voice_signature(cfg) != tts.voice_signature(cfg.model_copy(update={"voice": cfg.voice.model_copy(update={"say_as": {}})}))


def test_a_piece_with_a_laugh_after_its_words_is_spoken_again():
    """OWNER 2026-12-08 (supervisor: "mockery laugh on page 3", still there after new words)."""
    from types import SimpleNamespace as NS

    from pipeline.stages.voice import noisy_units

    words = [NS(word=w, start=s, end=e, sentence=i) for w, s, e, i in [("Raw", 0.2, 0.5, 0), ("logs.", 0.6, 1.0, 0), ("Out", 2.0, 2.3, 1), ("comes.", 2.4, 2.8, 1)]]
    t = NS(words=words)
    sents = [{"unit": 0}, {"unit": 1}]
    quiet = [0.2 if any(w.start <= i * 0.05 <= w.end for w in words) else 0.001 for i in range(80)]
    assert noisy_units(t, sents, 2, quiet) == []
    laugh = list(quiet)
    for i in range(62, 70):  # 3.1-3.5 s: sound after "comes." with no word
        laugh[i] = 0.15
    assert noisy_units(t, sents, 2, laugh) == [1]
    blip = list(quiet)
    blip[40] = 0.3  # one short click between the pieces is no laugh
    assert noisy_units(t, sents, 2, blip) == []


def test_words_the_transcriber_heard_count_as_speech_and_a_stubborn_laugh_is_silenced(tmp_path):
    """OWNER 2026-12-08: "$1.8M" is spoken as four words (no false alarm); a laugh that survives every retry is muted."""
    import array
    import wave
    from types import SimpleNamespace as NS

    from pipeline.stages.voice import _window_rms, mute_stray, noisy_units

    sr = 8000
    loud = lambda s: [9000 if (i // 20) % 2 else -9000 for i in range(int(s * sr))]  # noqa: E731
    pcm = loud(1.0) + [0] * int(0.5 * sr) + loud(0.5) + [0] * int(0.5 * sr)  # word 0-1 s, laugh 1.5-2.0 s
    wav = tmp_path / "v.wav"
    with wave.open(str(wav), "wb") as f:
        f.setnchannels(1), f.setsampwidth(2), f.setframerate(sr)
        f.writeframes(array.array("h", pcm).tobytes())
    t = NS(words=[NS(word="$1.8M", start=0.0, end=0.3, sentence=0)])
    heard = [{"start": 0.0, "end": 1.0}]  # "1.8 million dollars"
    assert noisy_units(t, [{"unit": 0}], 1, _window_rms(wav), heard=heard) == [0]  # the laugh, not the money
    assert mute_stray(wav, t, heard) >= 0.4
    rms = _window_rms(wav)
    assert max(rms[31:40]) < 0.01 and max(rms[2:18]) > 0.2  # laugh gone, the spoken words kept
    assert noisy_units(t, [{"unit": 0}], 1, rms, heard=heard) == []


@pytest.mark.skipif(not find_exe("ffmpeg"), reason="needs ffmpeg")
@pytest.mark.parametrize("fixed_after", [1, None])
def test_a_word_said_wrong_is_spoken_again_then_reported(cfg, monkeypatch, fixed_after):
    """OWNER 2026-12-09 ("check the voice if it's pronouncing things right"): a piece with a word that does not sound
    like itself (pipeline/pronounce.py) is spoken again with another seed; still wrong after every retry -> said_wrong."""
    seeds, checks = [], []

    def fake_worker(worker, script_name, args, **kw):
        if worker == "qwen_tts":
            job = json.loads(open(args[0], encoding="utf-8").read())
            for item in job["items"]:
                seeds.append(item["seed"])
                with wave.open(item["out"], "wb") as w:
                    w.setnchannels(1), w.setsampwidth(2), w.setframerate(24000)
                    w.writeframes(b"\0\0" * 1200 + b"\x10\x20" * 12000 + b"\0\0" * 2400)
        else:
            for _, out in json.loads(open(args[args.index("--jobs") + 1], encoding="utf-8").read()):
                open(out, "w").write(json.dumps({"segments": [], "ctc": [[0.5, "H"], [0.6, "E"]]}))
        return []

    def fake_check(words, ctc, say):
        checks.append(ctc)
        wrong = fixed_after is None or len(checks) <= fixed_after
        return [{"i": 0, "word": words[0].word, "start": words[0].start, "heard": "HE", "score": 0.0}] if wrong else []

    monkeypatch.setattr(voice, "run_worker", fake_worker)
    monkeypatch.setattr(voice, "require_vram", lambda *a, **k: None)
    monkeypatch.setattr(voice, "garbled_units", lambda *a, **k: [])
    monkeypatch.setattr(voice, "noisy_units", lambda *a, **k: [])
    monkeypatch.setattr(voice.pronounce, "check", fake_check)
    cfg.voice.engine = "qwen"
    cfg.assets.music_dir = "does/not/exist"
    d = cfg.runs_path / VID
    write_json(d / "scripts.json", Scripts(source=SourceInfo(video_id=VID, url="u", title="t", channel="c", duration_s=1), scripts=[script()], backend="claude"))
    res = run_stages(VID, cfg, [BY_ID["06"]], force=True)
    assert res.status == "done", res.error_message
    assert checks[0] == [[0.5, "H"], [0.6, "E"]]  # the raw letters from asr.json reach the check
    retried = [s - cfg.voice.seed for s in seeds if s != cfg.voice.seed]
    sa = Assets.model_validate_json((d / "assets.json").read_text()).shorts[0]
    if fixed_after:
        assert retried == [voice.RETRY_SEEDS[0]] and sa.said_wrong == []  # only the first piece, once
    else:
        assert retried == list(voice.RETRY_SEEDS) and len(sa.said_wrong) == 1 and "heard HE" in sa.said_wrong[0]
