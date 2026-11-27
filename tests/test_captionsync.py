"""Captions follow the voice: measured against the audio itself (ffmpeg silencedetect), never against the aligner."""

import math
import struct
import wave

from pipeline import captionsync, studio_render
from pipeline.schemas.assets import TimedWord as Word


def _wav(path, spans, dur=4.0, sr=16000):
    """A tone where the 'voice' speaks (spans), silence elsewhere."""
    frames = bytearray()
    for i in range(int(dur * sr)):
        t = i / sr
        v = int(9000 * math.sin(2 * math.pi * 220 * t)) if any(a <= t < b for a, b in spans) else 0
        frames += struct.pack("<h", v)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(bytes(frames))
    return path


def W(word, s, e, matched=True):
    return Word(word=word, start=s, end=e, sentence=0, matched=matched)


def test_unmatched_word_stretched_over_a_pause_starts_when_the_sound_does(tmp_path):
    wav = _wav(tmp_path / "v.wav", [(0.2, 1.0), (1.6, 2.4)])
    words = [W("first", 0.2, 1.0), W("second", 1.0, 2.4, matched=False)]  # aligner filled the gap: starts in the pause
    before = captionsync.check(wav, words)
    assert not before["ok"] and before["early"]
    fixed, n = captionsync.snap_words(wav, words)
    assert n == 1 and abs(fixed[1].start - 1.6) < 0.03 and fixed[1].end == 2.4
    assert captionsync.check(wav, fixed)["ok"]


def test_late_word_after_a_pause_moves_back_to_the_onset(tmp_path):
    wav = _wav(tmp_path / "v.wav", [(0.2, 1.0), (1.6, 2.4)])
    words = [W("first", 0.2, 1.0), W("second", 1.85, 2.4)]
    fixed, n = captionsync.snap_words(wav, words)
    assert n == 1 and abs(fixed[1].start - 1.6) < 0.03


def test_last_caption_leaves_with_the_voice():
    words = [W("only", 0.5, 1.0)]
    g = studio_render.kinetic_groups(words, 6.0)
    assert g[-1]["start"] + g[-1]["duration"] < 1.5


def test_caption_held_over_a_long_pause_is_flagged(tmp_path):
    wav = _wav(tmp_path / "v.wav", [(0.2, 1.0), (2.6, 3.4)])
    words = [W("first", 0.2, 1.0), W("second", 2.6, 3.4)]
    held = [{"start": 0.1, "duration": 2.4, "words": [0]}, {"start": 2.5, "duration": 1.0, "words": [1]}]
    assert captionsync.check(wav, words, held)["captions_over_silence"]
    assert not captionsync.check(wav, words, studio_render.kinetic_groups(words, 3.5))["captions_over_silence"]


def test_unreadable_audio_leaves_words_unchanged(tmp_path):
    bad = tmp_path / "x.wav"
    bad.write_bytes(b"RIFF")
    words = [W("a", 0.1, 0.4)]
    assert captionsync.snap_words(bad, words)[0] == words
