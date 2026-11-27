"""Caption sync check: do the captions follow the VOICE? (owner, 2026-11-13: "captions only come when the speaker speaks").

The kinetic captions show each word at its aligned start time (WhisperX on our own voiceover, words.json). This
module measures that against the audio itself, independently of the aligner: ffmpeg `silencedetect` finds where the
voice is silent; then
  - onset error: for every stretch of speech that starts after a pause, how far the first caption word's start is
    from the real start of the sound (negative = the word shows early);
  - words in silence: words whose whole timing falls in a pause (a misaligned word);
  - captions over silence: caption groups still on screen more than `max_hold` seconds into a pause.
It also gives `snap_words`, which moves each pause-following word start onto the real sound onset when the aligner
is off by more than `tol` (small, safe correction; the end of the word is kept).
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

from pipeline.tools import find_exe

NOISE_DB = -38
MIN_PAUSE = 0.12  # a gap shorter than this is not a pause between words


def silences(wav: Path, noise_db: float = NOISE_DB, min_pause: float = MIN_PAUSE) -> tuple[list[tuple[float, float]], float]:
    """[(start, end)] of every pause in the voice, and the audio duration."""
    out = subprocess.run([find_exe("ffmpeg"), "-hide_banner", "-nostats", "-i", str(wav), "-af", f"silencedetect=noise={noise_db}dB:d={min_pause}",
                          "-f", "null", "-"], capture_output=True, text=True, encoding="utf-8", errors="replace").stderr  # fmt: skip
    starts = [float(x) for x in re.findall(r"silence_start: (-?[\d.]+)", out)]
    ends = [float(x) for x in re.findall(r"silence_end: ([\d.]+)", out)]
    m = re.search(r"Duration: (\d+):(\d+):([\d.]+)", out)
    dur = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3)) if m else 0.0
    if len(ends) < len(starts):
        ends.append(dur)
    return [(max(0.0, s), e) for s, e in zip(starts, ends)], dur


def speech_onsets(sil: list[tuple[float, float]], min_gap: float = 0.15) -> list[float]:
    """Where sound starts again after a pause of at least `min_gap` seconds."""
    return [e for s, e in sil if e - s >= min_gap]


def _overlap(a0: float, a1: float, b0: float, b1: float) -> float:
    return max(0.0, min(a1, b1) - max(a0, b0))


def check(wav: Path, words, groups: list[dict] | None = None, max_hold: float = 0.6) -> dict:
    """Measure caption sync against the voice. `words`: WordTimings.words; `groups`: kinetic_groups() output."""
    sil, dur = silences(wav)
    errs = []
    for ps, t in [(s, e) for s, e in sil if e - s >= 0.15]:
        if any(w.start < ps - 0.03 and w.end > ps + 0.03 for w in words):
            continue  # a gap inside one word (the closure before a final "t", "k", "p"): not a new onset
        # the word that should begin when the sound resumes: the first one still being spoken after the pause
        w = next((w for w in words if w.start >= ps - 0.05 and w.end > t + 0.03), None)
        if w is not None and abs(w.start - t) <= 1.0:
            errs.append({"word": w.word, "sound_at": round(t, 3), "word_at": round(w.start, 3), "error": round(w.start - t, 3)})
    in_silence = [w.word for w in words if any(_overlap(w.start, w.end, s, e) >= 0.92 * max(0.01, w.end - w.start) for s, e in sil)]
    over = []
    for g in groups or []:
        g0, g1 = g["start"], g["start"] + g["duration"]
        for s, e in sil:
            if e - s >= max_hold and g0 <= s + 0.05 and _overlap(g0, g1, s + max_hold, e) > 0.05:  # still up from before the pause
                over.append({"group_start": g0, "pause": [round(s, 2), round(e, 2)], "held_s": round(min(g1, e) - s, 2)})
    abs_err = [abs(x["error"]) for x in errs]
    return {"pauses": len(sil), "onsets_checked": len(errs), "mean_abs_error_s": round(sum(abs_err) / len(abs_err), 3) if abs_err else 0.0,
            "max_abs_error_s": round(max(abs_err), 3) if abs_err else 0.0, "late": [x for x in errs if x["error"] > 0.12],
            "early": [x for x in errs if x["error"] < -0.12], "words_in_silence": in_silence, "captions_over_silence": over,
            "ok": (not abs_err or max(abs_err) <= 0.15) and not in_silence and not over, "audio_s": round(dur, 3)}  # fmt: skip


def snap_words(wav: Path, words, tol: float = 0.06, reach: float = 0.35):
    """Put caption word starts on the real sound. Two fixes, both only ever move a word's START:
      - a word that starts inside a pause (the aligner could not match it and stretched it over the gap) starts
        where the sound resumes, if that is before the word's end;
      - the first word after a pause that starts late (by more than `tol`, less than `reach`) moves back to the onset.
    Returns (new words, number moved). If the audio can't be read, the words come back unchanged."""
    try:
        sil, _ = silences(wav)
    except Exception:  # noqa: BLE001 - a sync fix must never break a build
        return list(words), 0
    onsets = speech_onsets(sil)
    out, moved = [], 0
    for i, w in enumerate(words):
        start = w.start
        pause = next(((s, e) for s, e in sil if s - 0.02 <= start < e - 0.03), None)
        if pause and pause[1] < w.end - 0.04:
            start = pause[1]
        else:
            t = min(onsets, key=lambda o: abs(o - start), default=None)
            prev_end = out[-1].end if out else 0.0
            if t is not None and t < start and tol < start - t <= reach and prev_end <= t + 0.05 and t < w.end - 0.04:
                start = t
        if abs(start - w.start) > 1e-3:
            w = w.model_copy(update={"start": round(start, 3)})
            moved += 1
        out.append(w)
    return out, moved
