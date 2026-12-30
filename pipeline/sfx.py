"""Sound for 3D stage shorts: the voice, a FEW chosen sounds and a quiet music bed. OWNER 2026-12-30 ("whooshing sound
makes it too annoying", then "you yourself have to analyze where the sounds are required"): no whooshes, risers, hits,
thuds or buzzes, and nothing sounds by itself. The motion plan lists the moments that need a sound (`Plan3D.sounds`: click,
type, success, fail, lock; at most 10, spaced, each on something seen, checked by stage3d.sound_problems).
Everything is synthesized here (no samples, no licence), in the world's sound character.
The music is a pad in the world's key and tempo, chords change at the sections; ffmpeg ducks it under the voice.
Pure Python (the main env has no numpy); deterministic per short."""

from __future__ import annotations

import array
import math
import random
import subprocess
import wave
from pathlib import Path

SR = 48000
PAD_SR = 16000


def _write(path: Path, samples, sr: int) -> None:
    """A 16-bit mono wav."""
    peak = max(1e-9, max((abs(x) for x in samples), default=0.0))
    k = 0.89 / peak if peak > 0.89 else 1.0
    data = array.array("h", (int(max(-1.0, min(1.0, x * k)) * 32767) for x in samples))
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(data.tobytes())


def wav_seconds(path: Path) -> float:
    with wave.open(str(path), "rb") as w:
        return w.getnframes() / w.getframerate()


def envelope(path: Path, fps: int = 30) -> list[int]:
    """The voice's loudness 0-100, fps values per second (the background pulses with it)."""
    with wave.open(str(path), "rb") as w:
        sr, ch, sw, n = w.getframerate(), w.getnchannels(), w.getsampwidth(), w.getnframes()
        raw = w.readframes(n)
    if sw != 2:
        return []
    a = array.array("h", raw)
    step = max(1, sr // fps) * ch
    vals = []
    for i in range(0, len(a), step):
        blk = a[i:i + step:ch * 4] or a[i:i + 1]
        vals.append(math.sqrt(sum(x * x for x in blk) / len(blk)) / 32768)
    top = sorted(vals)[int(len(vals) * 0.97)] if vals else 1
    out, prev = [], 0.0
    for v in vals:
        v = min(1.0, v / max(top, 1e-6))
        prev = max(v, prev * 0.82)  # fast rise, slow fall
        out.append(int(prev * 100))
    return out


# ---------------------------------------------------------------- the chosen sounds

CLICK_HZ = {"soft": 1150, "punchy": 1500, "digital": 1900}  # the click's body per sound pack: low enough not to be sharp


def click(pack: str, rnd: random.Random, gain: float = 0.3, heavy: bool = False) -> list[float]:
    """One soft key click, 30-50 ms, each a touch different in pitch; heavy = Enter, a lock."""
    n = int((0.05 if heavy else 0.03) * SR)
    f = CLICK_HZ.get(pack, 1150) * (0.6 if heavy else 1.0) * rnd.uniform(0.94, 1.06)
    out, lp = [], 0.0
    for i in range(n):
        t = i / SR
        lp += 0.35 * (rnd.uniform(-1, 1) - lp)  # softened noise: the tap
        out.append((lp * 0.8 * math.exp(-t * 450) + math.sin(2 * math.pi * f * t) * math.exp(-t * 190) * 0.6) * min(1.0, t / 0.0008) * gain)
    return out


def note(freqs: list[float], step: float, gain: float, decay: float = 9.0) -> list[float]:
    """Soft notes one after the other (a check: up, a cross: down), rounded at the start so they never snap."""
    out = [0.0] * int((step * (len(freqs) - 1) + 0.4) * SR)
    for k, f in enumerate(freqs):
        i0 = int(k * step * SR)
        for i in range(min(len(out) - i0, int(0.4 * SR))):
            t = i / SR
            out[i0 + i] += (math.sin(2 * math.pi * f * t) + 0.18 * math.sin(4 * math.pi * f * t)) * min(1.0, t / 0.008) * math.exp(-t * decay) * gain
    return out


def cue(kind: str, pack: str, rnd: random.Random) -> list[tuple[float, list[float]]]:
    """The pieces of one sound: (seconds after the cue, samples)."""
    if kind == "type":
        return [(i * 0.085 + rnd.uniform(-0.012, 0.012) * (i > 0), click(pack, rnd, 0.17)) for i in range(6)]
    if kind == "lock":
        return [(0.0, click(pack, rnd, 0.24)), (0.09, click(pack, rnd, 0.36, heavy=True))]
    if kind == "success":
        return [(0.0, note([659.3, 987.8], 0.09, 0.16))]
    if kind == "fail":
        return [(0.0, note([311.1, 233.1], 0.13, 0.2, 11))]
    return [(0.0, click(pack, rnd, 0.36))]


def effects(plan: dict, duration: float, pack: str, seed: int) -> list[float]:
    """The plan's chosen sounds (`sounds`), mono; everything else is silent."""
    rnd, buf = random.Random(seed), [0.0] * int((duration + 1) * SR)
    for s in plan.get("sounds") or []:
        for dt, samples in cue(s["kind"], pack, rnd):
            i0 = int((s["t"] + dt) * SR)
            for i, v in enumerate(samples):
                if 0 <= i0 + i < len(buf):
                    buf[i0 + i] += v
    return buf


# ---------------------------------------------------------------- music bed (a pad + a soft pulse), at 16 kHz


def music(plan: dict, duration: float, key: int, minor: bool, tempo: int) -> list[float]:
    root = 110 * 2 ** (key / 12)  # A2 = 110 Hz at key 9 is fine; around 65-123 Hz
    if root > 98:
        root /= 2
    prog = [(0, 3, 7), (8, 0, 3), (3, 7, 10), (10, 2, 5)] if minor else [(0, 4, 7), (7, 11, 2), (9, 0, 4), (5, 9, 0)]
    bar = 4 * 60 / tempo
    changes = sorted({0.0, *[s["t"] for s in plan.get("sections", [])], *[i * bar * 2 for i in range(1, int(duration / (bar * 2)) + 1)]})
    table = [sum(math.sin(2 * math.pi * h * i / 512) / h for h in (1, 2, 3, 5)) for i in range(512)]
    n = int((duration + 1) * PAD_SR)
    out = [0.0] * n
    ci, phases = 0, [0.0] * 6
    for i in range(n):
        t = i / PAD_SR
        while ci + 1 < len(changes) and t >= changes[ci + 1]:
            ci += 1
        chord = prog[ci % len(prog)]
        since = t - changes[ci]
        fade = min(1.0, since / 0.6)
        v = 0.0
        for k, semi in enumerate(chord):
            f = root * 2 * 2 ** (semi / 12)
            for d, det in enumerate((0.997, 1.003)):
                p = phases[k * 2 + d] = (phases[k * 2 + d] + f * det * 512 / PAD_SR) % 512
                v += table[int(p)]
        beat = (t % (60 / tempo)) / (60 / tempo)
        kick = math.sin(2 * math.pi * 52 * (t % (60 / tempo))) * math.exp(-beat * 18) * 0.5
        swell = 0.8 + 0.2 * math.sin(2 * math.pi * t / (bar * 2))
        out[i] = (v / 6 * 0.5 * fade * swell + kick * 0.35) * min(1, t / 2.5) * min(1, (duration - t) / 2.0 if t < duration else 0)
    return out


def make(plan: dict, world: dict, voice: Path, out: Path, seed: int, ffmpeg: str, log=None) -> Path:
    """voice + effects + music -> out (48 kHz stereo wav). The music ducks under the voice."""
    duration = plan["duration"]
    d = out.parent
    fx, mu = d / "sfx.wav", d / "music.wav"
    _write(fx, effects(plan, duration, world.get("sound", "soft"), seed), SR)
    _write(mu, music(plan, duration, int(world.get("music_key", 9)), bool(world.get("music_minor", True)), int(world.get("tempo", 96))), PAD_SR)
    st = "aformat=sample_rates=48000:channel_layouts=stereo"
    flt = (f"[0:a]{st},apad=whole_dur={duration:.3f},asplit=2[v][vk];[2:a]aresample=48000,{st},volume=0.16,highpass=f=60[mu];"
           "[mu][vk]sidechaincompress=threshold=0.02:ratio=10:attack=15:release=450[md];"
           f"[1:a]{st},volume=0.55[fx];[v][fx][md]amix=inputs=3:normalize=0:duration=first,alimiter=limit=0.95[a]")
    cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-i", str(voice), "-i", str(fx), "-i", str(mu), "-filter_complex", flt,
           "-map", "[a]", "-ar", "48000", "-ac", "2", str(out)]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"sound mix failed: {r.stderr[-400:]}")
    if log:
        log.info("stage3d: sound mixed (%d chosen sounds; music key %s %s, %d bpm)", len(plan.get("sounds") or []), world.get("music_key"),
                 "minor" if world.get("music_minor", True) else "major", world.get("tempo"))
    return out
