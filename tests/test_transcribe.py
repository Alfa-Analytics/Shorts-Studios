"""Stage 02: caption parsing, WhisperX post-processing, host/guest roles (no GPU, worker mocked)."""

import json

import pytest

from pipeline.config import Config
from pipeline.errors import ErrorCode
from pipeline.runner import run_stages, write_json
from pipeline.schemas import Meta, Segment, Transcript, Word
from pipeline.stages import BY_ID, transcribe

VID = "a1mI-ozLyYM"


def meta(**kw) -> Meta:
    base = dict(video_id=VID, url=f"https://youtu.be/{VID}", title="Ep", channel="Chan", duration_s=600, upload_date="20261105",
                chapters=[{"title": "Intro", "start": 0, "end": 60}], has_youtube_captions=True, captions_file="source.en.json3")  # fmt: skip
    return Meta(**(base | kw))


def setup_run(cfg: Config, m: Meta, captions: dict | None = None):
    d = cfg.runs_path / VID
    write_json(d / "meta.json", m)
    (d / "source.m4a").write_bytes(b"audio")
    if captions is not None:
        (d / "source.en.json3").write_text(json.dumps(captions), encoding="utf-8")
    return d


CAPTIONS = {
    "events": [
        {"tStartMs": 0, "dDurationMs": 999999},  # window event, no segs
        {"tStartMs": 0, "dDurationMs": 3000, "segs": [{"utf8": "We"}, {"utf8": " are", "tOffsetMs": 200}, {"utf8": " [music]", "tOffsetMs": 400}]},
        {"tStartMs": 2590, "dDurationMs": 100, "aAppend": 1, "segs": [{"utf8": "\n"}]},
        {"tStartMs": 5000, "dDurationMs": 2000, "segs": [{"utf8": "here"}, {"utf8": " now", "tOffsetMs": 300}]},
        {"tStartMs": 7000, "dDurationMs": 2000, "segs": [{"utf8": ">> so"}, {"utf8": " what", "tOffsetMs": 300}]},
    ]
}


# ---------------------------------------------------------------- youtube


def test_json3_words_drops_noise_and_marks_speaker_change():
    words = transcribe.json3_words(CAPTIONS)
    assert [w.word for w, _ in words] == ["We", "are", "here", "now", "so", "what"]
    assert [c for _, c in words] == [False, False, False, False, True, False]
    assert words[1][0].start == 0.2
    assert all(w.end > w.start for w, _ in words)


def test_segment_words_cuts_at_pause_and_speaker_change():
    segs = transcribe.segment_words(transcribe.json3_words(CAPTIONS))
    assert [s.text for s in segs] == ["We are", "here now", "so what"]  # 3 s gap after "are"
    assert {s.speaker for s in segs} == {"UNKNOWN"}


def test_segment_words_forces_cut_at_max_length():
    words = [(Word(word=f"w{i}", start=i * 0.5, end=i * 0.5 + 0.4), False) for i in range(80)]  # 40 s, no pauses
    segs = transcribe.segment_words(words)
    assert len(segs) >= 3
    assert all(s.end - s.start <= transcribe.YT_MAX_SEG_S for s in segs)


def test_youtube_source_end_to_end(cfg):
    cfg.transcribe.source = "youtube"
    d = setup_run(cfg, meta(), CAPTIONS)
    res = run_stages(VID, cfg, [BY_ID["02"]])
    assert res.status == "done", res.error_message
    t = Transcript.model_validate_json((d / "transcript.json").read_text())
    assert t.engine == "youtube" and t.source.title == "Ep" and t.source.chapters[0].title == "Intro"
    assert (d / "transcript.txt").read_text().splitlines()[0] == "[00:00:00] UNKNOWN: We are"


def test_youtube_source_without_captions(cfg):
    cfg.transcribe.source = "youtube"
    setup_run(cfg, meta(captions_file=None, has_youtube_captions=False))
    res = run_stages(VID, cfg, [BY_ID["02"]])
    assert res.error_code == ErrorCode.MISSING_INPUT
    assert "source: whisper" in res.error_message


# ---------------------------------------------------------------- whisperx post-processing


def test_whisperx_segments_split_at_speaker_change_and_fill_times():
    raw = [{"start": 0.0, "end": 4.0, "text": "Why? Because 1984 matters.", "speaker": "SPEAKER_00", "words": [
        {"word": "Why?", "start": 0.0, "end": 0.4, "speaker": "SPEAKER_00"},
        {"word": "Because", "start": 1.0, "end": 1.4, "speaker": "SPEAKER_01"},
        {"word": "1984"},  # alignment could not place it
        {"word": "matters.", "start": 2.5, "end": 3.0, "speaker": "SPEAKER_01"},
    ]}]  # fmt: skip
    segs = transcribe.whisperx_segments(raw)
    assert [(s.speaker, s.text) for s in segs] == [("SPEAKER_00", "Why?"), ("SPEAKER_01", "Because 1984 matters.")]
    w1984 = segs[1].words[1]
    assert 1.4 <= w1984.start <= w1984.end <= 2.5


def test_whisperx_segment_without_words_is_kept():
    segs = transcribe.whisperx_segments([{"start": 1, "end": 2, "text": " hm ", "words": []}])
    assert segs[0].text == "hm" and segs[0].speaker == "UNKNOWN"


def seg(spk, start, end, text):
    return Segment(start=start, end=end, speaker=spk, text=text)


def test_roles_questioner_is_host_even_if_talking_less():
    segs = [seg("SPEAKER_00", 0, 600, "long answer."), seg("SPEAKER_01", 600, 660, "Why? And then what? Really?"),
            seg("SPEAKER_02", 660, 670, "ad read")]  # fmt: skip
    assert transcribe.assign_roles(segs) == {"SPEAKER_01": "HOST", "SPEAKER_00": "GUEST"}


def test_roles_single_speaker():
    assert transcribe.assign_roles([seg("SPEAKER_00", 0, 10, "monologue?")]) == {}


def test_txt_timestamp_format():
    assert transcribe.fmt_ts(5025.9) == "01:23:45"


# ---------------------------------------------------------------- whisperx stage (worker mocked)

RAW = {"language": "en", "model": "large-v3", "diarized": True, "timings": {}, "peak_vram_gb": 1, "segments": [
    {"start": 0, "end": 2, "text": "What happens next?", "speaker": "SPEAKER_01", "words": [
        {"word": "What", "start": 0, "end": 0.3, "speaker": "SPEAKER_01"}, {"word": "happens", "start": 0.3, "end": 0.8, "speaker": "SPEAKER_01"},
        {"word": "next?", "start": 0.8, "end": 1.2, "speaker": "SPEAKER_01"}]},
    {"start": 2, "end": 30, "text": "A long answer.", "speaker": "SPEAKER_00", "words": [
        {"word": "A", "start": 2, "end": 2.2, "speaker": "SPEAKER_00"}, {"word": "long", "start": 2.2, "end": 20, "speaker": "SPEAKER_00"},
        {"word": "answer.", "start": 20, "end": 30, "speaker": "SPEAKER_00"}]},
]}  # fmt: skip


@pytest.fixture
def worker(monkeypatch):
    calls = []

    def fake_run_worker(worker, script, args, **kw):
        calls.append(args)
        open(args[1], "w", encoding="utf-8").write(json.dumps(RAW))
        return []

    monkeypatch.setattr(transcribe, "run_worker", fake_run_worker)
    monkeypatch.setattr(transcribe, "require_vram", lambda *a, **k: None)
    monkeypatch.setenv("HF_TOKEN", "hf_test")
    return calls


def test_whisperx_stage_assigns_roles_and_reuses_raw(cfg, worker):
    cfg.transcribe.diarize = cfg.transcribe.align = True  # speaker labels are optional (off by default since 2026-11-19)
    d = setup_run(cfg, meta())
    res = run_stages(VID, cfg, [BY_ID["02"]])
    assert res.status == "done", res.error_message
    t = Transcript.model_validate_json((d / "transcript.json").read_text())
    assert t.engine == "whisperx"
    assert t.speaker_roles == {"SPEAKER_01": "HOST", "SPEAKER_00": "GUEST"}
    assert (d / "transcript.txt").read_text().splitlines() == ["[00:00:00] HOST: What happens next?", "[00:00:02] GUEST: A long answer."]
    assert "--diarize" in worker[0] and "--no-align" not in worker[0]
    # a config change that doesn't touch the worker params re-runs the stage but reuses the GPU output
    cfg.transcribe.timeout_s = 99
    assert run_stages(VID, cfg, [BY_ID["02"]]).stages[0].status == "ran"
    assert len(worker) == 1
    # --force redoes the GPU work
    run_stages(VID, cfg, [BY_ID["02"]], force=True)
    assert len(worker) == 2


def test_whisperx_needs_hf_token_when_diarizing(cfg, worker, monkeypatch):
    cfg.transcribe.diarize = True
    monkeypatch.delenv("HF_TOKEN")
    setup_run(cfg, meta())
    res = run_stages(VID, cfg, [BY_ID["02"]])
    assert res.error_code == ErrorCode.CONFIG_ERROR and "HF_TOKEN" in res.error_message
    assert worker == []


def test_gpu_busy_is_reported(cfg, monkeypatch):
    from pipeline import gpu

    monkeypatch.setenv("HF_TOKEN", "hf_test")
    monkeypatch.setattr(gpu, "free_vram_gb", lambda i: 2.0)
    monkeypatch.setattr(transcribe, "require_vram", gpu.require_vram)
    setup_run(cfg, meta())
    res = run_stages(VID, cfg, [BY_ID["02"]])
    assert res.error_code == ErrorCode.GPU_UNAVAILABLE and "2.0 GB free" in res.error_message


def test_gated_model_error_is_explained(cfg, worker, monkeypatch):
    from pipeline.errors import PipelineError

    def boom(*a, **k):
        raise PipelineError(ErrorCode.STAGE_FAILED, "worker exited with 1:\nCannot access gated repo ... 401 Client Error")

    monkeypatch.setattr(transcribe, "run_worker", boom)
    setup_run(cfg, meta())
    res = run_stages(VID, cfg, [BY_ID["02"]])
    assert res.error_code == ErrorCode.CONFIG_ERROR and "accepted the terms" in res.error_message


def test_merge_fragments_joins_unfinished_sentence_same_speaker_only():
    segs = [seg("GUEST", 0, 2, "I'll show you what that"), seg("GUEST", 2.2, 3, "might look like."),
            seg("GUEST", 3.1, 4, "Next sentence"), seg("HOST", 4.1, 5, "interrupts.")]  # fmt: skip
    out = transcribe.merge_fragments(segs)
    assert [(s.speaker, s.text) for s in out] == [
        ("GUEST", "I'll show you what that might look like."), ("GUEST", "Next sentence"), ("HOST", "interrupts.")]


def test_default_transcript_skips_speakers_and_word_timings(cfg, worker, monkeypatch):
    """OWNER 2026-11-19: the podcast is only read (summary + moments): no diarization, no alignment, no HF_TOKEN."""
    monkeypatch.delenv("HF_TOKEN")
    assert cfg.transcribe.diarize is False and cfg.transcribe.align is False
    setup_run(cfg, meta())
    assert run_stages(VID, cfg, [BY_ID["02"]]).status == "done"
    assert "--no-align" in worker[0] and "--diarize" not in worker[0]
