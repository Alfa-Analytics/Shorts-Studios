"""Stage 06 voice: scripts.json -> assets.json (+ audio/<short_id>.wav, audio/<short_id>.words.json).

1. The channel voice (pipeline/tts.py, GPU gpus.voice) speaks the script: voice.engine qwen = Qwen3-TTS preset speaker
   voice.qwen_speaker (workers/qwen_tts), one piece per script part (the hook, each body beat, the payoff) so the
   intonation flows across sentences like a real read; chatterbox = clone of voice.sample (workers/tts), sentence by
   sentence (or its built-in voice while there is no sample and voice.allow_default_voice is on).
2. Each piece: trim silence at both ends (keeping a breath of room), 48 kHz mono (soxr); Chatterbox pieces also get
   a small tempo jitter (+-voice.speed_jitter).
3. Join with pauses: voice.pause_ms_after_hook after the hook, random voice.pause_ms elsewhere.
4. Mastering: gentle compression, -2 dB high shelf above 8 kHz, music bed at voice.music_db ducked under the voice
   (if assets/music has files), then a two-pass LINEAR loudness normalisation to voice.loudness_lufs (one gain for the
   whole voice: no pumping, the read keeps its natural rise and fall). An over-long voiceover is sped up (at most
   voice.max_speedup) to fit select.max_seconds.
5. faster-whisper + wav2vec2 forced alignment (workers/asr, GPU gpus.voice_transcribe) transcribes our own
   voiceover; its word times are mapped onto the script's words -> words.json, the caption source for stage 07.
   A piece the transcriber could barely understand (garbled speech), or with a sound that is no word (a laugh: OWNER
   2026-12-08), is spoken again with another seed (up to 3 times); a stray sound left after that is silenced.
"""

from __future__ import annotations

import hashlib
import json
import random
import re
import subprocess
import wave
from difflib import SequenceMatcher
from pathlib import Path

from pipeline import pronounce, tts
from pipeline.errors import ErrorCode, PipelineError
from pipeline.gpu import require_vram, run_worker
from pipeline.runner import StageContext, read_model, write_json
from pipeline.schemas import Assets, Script, Scripts, ShortAssets, TimedSentence, TimedWord, WordTimings
from pipeline.scriptlint import sentences
from pipeline.tools import find_exe

SR = 48000
MUSIC_EXT = {".mp3", ".wav", ".m4a", ".ogg", ".flac"}
ASR_VRAM_GB = 6.0


def run(ctx: StageContext) -> Assets:
    scripts = ctx.read_input(Scripts)
    cfg = ctx.config
    vc = cfg.voice
    if vc.engine not in ("chatterbox", "qwen"):
        raise PipelineError(ErrorCode.CONFIG_ERROR, f"voice.engine {vc.engine!r} is not installed; use qwen or chatterbox", stage=ctx.stage.label)
    targets = [s for s in scripts.scripts if ctx.wants(s.short_id)]
    if not targets:
        raise PipelineError(ErrorCode.INVALID_RECORD, f"--only {ctx.only}: no such short in scripts.json", stage=ctx.stage.label)
    sample = cfg.path(vc.sample)
    voice_name = tts.voice_name(cfg)
    if vc.engine == "qwen" or sample.exists():
        pass
    elif vc.allow_default_voice:
        ctx.log.warning("no voice sample at %s: using Chatterbox's BUILT-IN voice. Add a 10-30 s clip there and re-run stage 06.", sample)
    else:
        raise PipelineError(ErrorCode.CONFIG_ERROR, f"voice sample {sample} is missing", stage=ctx.stage.label)
    ffmpeg = find_exe("ffmpeg")
    if not ffmpeg:
        raise PipelineError(ErrorCode.CONFIG_ERROR, "ffmpeg not found", stage=ctx.stage.label)

    audio_dir = ctx.run_dir / "audio"
    plans = {s.short_id: plan_sentences(s) for s in targets}
    units = {sid: speech_units(plan, vc.engine) for sid, plan in plans.items()}
    take = {s.short_id: s.voice_seed for s in targets}  # a re-take (OWNER 2026-12-09) = another seed for that short

    # 1. synthesise every piece of every target short in one worker run
    def speak(todo: list[tuple[str, int]], seed_add: int = 0) -> None:
        items = []
        for sid, k in todo:
            (audio_dir / "work" / sid).mkdir(parents=True, exist_ok=True)
            items.append({"id": f"{sid}_{k:02d}", "text": units[sid][k]["text"], "out": str(audio_dir / "work" / sid / f"tts_{k:02d}.wav"),
                          "seed": vc.seed + seed_add + take[sid]})  # fmt: skip
        tts.synth(cfg, items, audio_dir / "work" / "tts_job.json", runner=run_worker, stage=ctx.stage.label, log=ctx.log, timeout_s=vc.timeout_s)

    require_vram(cfg.gpus.voice, vc.min_free_vram_gb, stage=ctx.stage.label, log=ctx.log)
    n_sent = sum(len(p) for p in plans.values())
    n_units = sum(len(u) for u in units.values())
    ctx.log.info("speaking %d sentence(s) in %d piece(s) with %s", n_sent, n_units, voice_name)
    speak([(sid, k) for sid in plans for k in range(len(units[sid]))])

    # 2-4. assemble + master each short; 5. word timings from our own voiceover
    built = {sid: assemble(ctx, ffmpeg, sid, plans[sid], audio_dir, units[sid]) for sid in plans}
    timed = transcribe_and_align(ctx, audio_dir, built, list(plans))

    # a piece the transcriber could barely follow is garbled speech, a piece with a laugh or another sound that is
    # no word (OWNER 2026-12-08: the supervisor heard the same laugh twice), and a piece with a word the voice did not
    # say right (OWNER 2026-12-09: "He" for "You", "Sana" for "Sonnet", pipeline/pronounce.py): speak it again with
    # another seed, up to RETRY_SEEDS times; a stray sound that survives every retry is silenced (it is no word, so
    # nothing is lost), a word still said wrong is reported (assets said_wrong, the log, the review page)
    say = lambda text: tts.spoken_form(cfg, text)  # noqa: E731

    def said_wrong(sid: str) -> list[dict]:
        return pronounce.check(timed[sid].words, _ctc(audio_dir, sid), say)

    def problems() -> list[tuple[str, int]]:
        out = []
        for sid in plans:
            sents = built[sid]["sentences"]
            bad = set(garbled_units(timed[sid], sents, len(units[sid])))
            noisy = set(noisy_units(timed[sid], sents, len(units[sid]), _window_rms(audio_dir / f"{sid}.wav"),
                                    heard=_heard(audio_dir, sid))) - bad  # fmt: skip
            if noisy:
                ctx.log.warning("%s: a sound that is no word (laugh/noise) in piece %s", sid, ", ".join(str(k + 1) for k in sorted(noisy)))
            wrong = said_wrong(sid)
            for w in wrong:
                ctx.log.warning("%s: %r at %.1f s does not sound right (heard %r)", sid, w["word"], w["start"], w["heard"])
            misread = {sents[timed[sid].words[w["i"]].sentence].get("unit", timed[sid].words[w["i"]].sentence) for w in wrong}
            out += [(sid, k) for k in sorted(bad | noisy | misread) if k < len(units[sid])]
        return out

    redo = problems()
    for seed_add in RETRY_SEEDS:
        if not redo:
            break
        ctx.log.warning("garbled speech, stray sounds or a word said wrong in %s: speaking %s again with another seed", ", ".join(sorted({s for s, _ in redo})),
                        ", ".join(f"{s} piece {k + 1}" for s, k in redo))  # fmt: skip
        speak(redo, seed_add=seed_add)
        again = sorted({sid for sid, _ in redo})
        for sid in again:
            built[sid] = assemble(ctx, ffmpeg, sid, plans[sid], audio_dir, units[sid])
        timed.update(transcribe_and_align(ctx, audio_dir, built, again))
        redo = problems()
    for sid in sorted({s for s, _ in redo}):
        cut = mute_stray(audio_dir / f"{sid}.wav", timed[sid], _heard(audio_dir, sid))
        if cut:
            ctx.log.warning("%s: silenced %.2f s of sound that is no word after %d retries", sid, cut, len(RETRY_SEEDS))

    results: dict[str, ShortAssets] = {}
    for sid, b in built.items():
        timings = timed[sid]
        wrong = [f"{w['word']} ({w['start']:.1f}s, heard {w['heard']})" for w in said_wrong(sid)]
        if wrong:
            ctx.log.warning("%s: still not said right after %d retries, please listen: %s", sid, len(RETRY_SEEDS), "; ".join(wrong))
        # OWNER 2026-12-24: heteronyms the letter check can't catch ("live" the adjective vs the verb). Not re-spoken
        # (another take sounds the same): just flagged to listen to, unless the word is pinned in voice.say_as.
        checks = pronounce.watch([w.word for w in timings.words], cfg.voice.say_as, getattr(cfg.voice, "watch_words", []))
        if checks:
            ctx.log.info("%s: confirm by ear (two pronunciations): %s", sid, ", ".join(checks))
        wrong += [f"{w} \u2014 two pronunciations, please listen" for w in checks]
        write_json(audio_dir / f"{sid}.words.json", timings)
        misheard = [w.word for w in timings.words if not w.matched]
        level = ctx.log.warning if timings.match_ratio < 0.85 else ctx.log.info
        level("%s: %.1fs, voice %s, speed x%.3f, transcriber heard %.0f%% of the script%s", sid, b["duration"], voice_name,
              b["speed"], timings.match_ratio * 100, f"; missed: {' '.join(misheard[:15])}" if misheard else "")  # fmt: skip
        if b["duration"] > cfg.select.max_seconds:
            ctx.log.warning("%s is %.1fs, longer than select.max_seconds=%d even after speeding up", sid, b["duration"], cfg.select.max_seconds)
        results[sid] = ShortAssets(
            short_id=sid, audio=f"audio/{sid}.wav", words=f"audio/{sid}.words.json", duration_s=round(b["duration"], 2),
            voice=voice_name, speed_factor=round(b["speed"], 4), match_ratio=timings.match_ratio, misheard=misheard,
            said_wrong=wrong, music=b["music"],
        )  # fmt: skip

    previous = {}
    if ctx.only and ctx.output_path.exists():
        previous = {a.short_id: a for a in read_model(ctx.output_path, Assets, stage=ctx.stage.label).shorts}
    merged = {**previous, **results}
    return Assets(shorts=[merged[s.short_id] for s in scripts.scripts if s.short_id in merged])


# ---------------------------------------------------------------- planning


def plan_sentences(s: Script) -> list[dict]:
    parts: list[tuple[str, int, str]] = [("hook", 0, s.hook)] + [("body", i, b) for i, b in enumerate(s.body)] + [("payoff", 0, s.payoff)]
    if s.cta:
        parts.append(("cta", 0, s.cta))
    plan = []
    for part, beat, text in parts:
        for sent in sentences(text):
            plan.append({"text": sent, "part": part, "beat": beat})
    return plan


def speech_units(plan: list[dict], engine: str) -> list[dict]:
    """What the voice model speaks in one go. Qwen: one piece per script part (hook, each body beat, payoff, cta), so a
    paragraph is read with natural intonation instead of every sentence starting from scratch. Chatterbox: each sentence."""
    out: list[dict] = []
    for i, p in enumerate(plan):
        if engine == "qwen" and out and (out[-1]["part"], out[-1]["beat"]) == (p["part"], p["beat"]):
            out[-1]["text"] += " " + p["text"]
            out[-1]["sentences"].append(i)
        else:
            out.append({"part": p["part"], "beat": p["beat"], "text": p["text"], "sentences": [i]})
    return out


GARBLED_BELOW = 0.6  # share of a piece's words the transcriber heard


def garbled_units(timings: WordTimings, sents: list[dict], n_units: int) -> list[int]:
    """Pieces (of 4+ words) whose words the transcriber mostly did not hear: garbled or mumbled speech."""
    by_unit: dict[int, list[bool]] = {}
    for w in timings.words:
        u = sents[w.sentence].get("unit", w.sentence)
        by_unit.setdefault(u, []).append(w.matched)
    return [u for u in range(n_units) if len(by_unit.get(u, [])) >= 4 and sum(by_unit[u]) / len(by_unit[u]) < GARBLED_BELOW]


NOISE_RMS = 0.06  # full-scale RMS of a 50 ms window that counts as loud (after loudness normalisation)
NOISE_MIN_S = 0.2  # this much loud sound outside every word = a laugh, hum or noise the voice added
NOISE_MARGIN_S = 0.12  # room around each word (breaths, consonant tails)


def _window_rms(wav: Path, win_s: float = 0.05) -> list[float]:
    """RMS (0-1 of full scale) of each win_s window of a 16-bit wav, mixed to mono (no numpy in this env)."""
    import array
    import math

    with wave.open(str(wav)) as f:
        sr, ch, sw = f.getframerate(), f.getnchannels(), f.getsampwidth()
        if sw != 2:
            return []
        a = array.array("h", f.readframes(f.getnframes()))
    step = max(1, int(sr * win_s)) * ch
    return [math.sqrt(sum(x * x for x in a[i:i + step]) / step) / 32768 for i in range(0, len(a) - step + 1, step)]


RETRY_SEEDS = (7919, 15838, 23757)


def _heard(audio_dir: Path, sid: str) -> list[dict]:
    """Every word the transcriber heard in our own voiceover (start/end), e.g. "1.8 million dollars" for "$1.8M"."""
    f = audio_dir / "work" / sid / "asr.json"
    if not f.is_file():
        return []
    raw = json.loads(f.read_text(encoding="utf-8"))
    return [w for seg in raw.get("segments", []) for w in seg.get("words", []) if "start" in w and "end" in w]


def _ctc(audio_dir: Path, sid: str) -> list:
    """The raw letters wav2vec2 heard in our voiceover ([[time, letter], ...], workers/asr), for pipeline/pronounce.py."""
    f = audio_dir / "work" / sid / "asr.json"
    if not f.is_file():
        return []
    return json.loads(f.read_text(encoding="utf-8")).get("ctc") or []


def _covered(n: int, timings: WordTimings, heard: list[dict] | None, win_s: float) -> list[bool]:
    covered = [False] * n
    spans = [(w.start, w.end) for w in timings.words] + [(float(h["start"]), float(h["end"])) for h in (heard or [])]
    for a, b in spans:
        for i in range(max(0, int((a - NOISE_MARGIN_S) / win_s)), min(n, int((b + NOISE_MARGIN_S) / win_s) + 1)):
            covered[i] = True
    return covered


def mute_stray(wav: Path, timings: WordTimings, heard: list[dict] | None, win_s: float = 0.05) -> float:
    """Silence (with 15 ms fades) each run of loud windows outside every word that lasts >= NOISE_MIN_S. Returns seconds cut."""
    import array

    rms = _window_rms(wav, win_s)
    covered = _covered(len(rms), timings, heard, win_s)
    runs, start = [], None
    for i in range(len(rms) + 1):
        out = i < len(rms) and not covered[i]
        if out and start is None:
            start = i
        elif not out and start is not None:
            if sum(1 for k in range(start, i) if rms[k] > NOISE_RMS) * win_s >= NOISE_MIN_S:
                runs.append((start, i))
            start = None
    if not runs:
        return 0.0
    with wave.open(str(wav)) as f:
        params, data = f.getparams(), array.array("h", f.readframes(f.getnframes()))
    sr, ch = params.framerate, params.nchannels
    fade = int(sr * 0.015)
    for a, b in runs:
        s0, s1 = int(a * win_s * sr), min(len(data) // ch, int(b * win_s * sr))
        for fr in range(s0, s1):
            g = min(1.0, max(0.0, (s0 + fade - fr) / fade), max(0.0, (fr - (s1 - fade)) / fade)) if fade else 0.0
            for c in range(ch):
                data[fr * ch + c] = int(data[fr * ch + c] * g)
    with wave.open(str(wav), "wb") as f:
        f.setparams(params)
        f.writeframes(data.tobytes())
    return round(sum(b - a for a, b in runs) * win_s, 2)


def noisy_units(timings: WordTimings, sents: list[dict], n_units: int, rms: list[float], win_s: float = 0.05,
                heard: list[dict] | None = None) -> list[int]:  # fmt: skip
    """OWNER 2026-12-08 (supervisor: "mockery laugh on page 3", still there after new words): pieces where the voice
    made a sound that is no word (a laugh, a hum): >= NOISE_MIN_S of loud windows outside every word (+- a margin),
    between the piece's first word and the next piece's first word."""
    words = timings.words
    if not words or not rms:
        return []
    unit_of = [sents[w.sentence].get("unit", w.sentence) for w in words]
    first: dict[int, float] = {}
    for w, u in zip(words, unit_of):
        first.setdefault(u, w.start)
    spans = sorted((t, u) for u, t in first.items())
    covered = _covered(len(rms), timings, heard, win_s)  # the script's words + everything the transcriber heard
    out = []
    for k, (t0, u) in enumerate(spans):
        t1 = spans[k + 1][0] if k + 1 < len(spans) else len(rms) * win_s
        loud = sum(1 for i in range(int(t0 / win_s), min(len(rms), int(t1 / win_s))) if rms[i] > NOISE_RMS and not covered[i])
        if loud * win_s >= NOISE_MIN_S and u < n_units:
            out.append(u)
    return out


def transcribe_and_align(ctx: StageContext, audio_dir: Path, built: dict[str, dict], sids: list[str]) -> dict[str, WordTimings]:
    tc, vc = ctx.config.transcribe, ctx.config.voice
    jobs = [[str(audio_dir / f"{sid}.wav"), str(audio_dir / "work" / sid / "asr.json")] for sid in sids]
    jobs_path = audio_dir / "work" / "asr_jobs.json"
    jobs_path.write_text(json.dumps(jobs), encoding="utf-8")
    require_vram(ctx.config.gpus.voice_transcribe, ASR_VRAM_GB, stage=ctx.stage.label, log=ctx.log)
    run_worker(
        "asr", "transcribe.py",
        ["--jobs", str(jobs_path), "--model", tc.model, "--language", tc.language, "--batch-size", str(tc.batch_size),
         "--compute-type", tc.compute_type],
        gpu=ctx.config.gpus.voice_transcribe, stage=ctx.stage.label, log=ctx.log, timeout_s=vc.timeout_s,
    )  # fmt: skip
    out = {}
    for sid in sids:
        raw = json.loads((audio_dir / "work" / sid / "asr.json").read_text(encoding="utf-8"))
        heard = [w for seg in raw["segments"] for w in seg.get("words", []) if "start" in w and "end" in w]
        out[sid] = align_words(sid, built[sid]["sentences"], heard, built[sid]["duration"])
    return out


def _seeded(sid: str, seed: int) -> random.Random:
    return random.Random(int(hashlib.sha256(f"{sid}:{seed}".encode()).hexdigest()[:8], 16))


# ---------------------------------------------------------------- audio


def _ff(ffmpeg: str, args: list[str], ctx: StageContext) -> None:
    out = subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-y", *args], capture_output=True, text=True, encoding="utf-8", errors="replace")
    if out.returncode != 0:
        raise PipelineError(ErrorCode.STAGE_FAILED, f"ffmpeg failed: {out.stderr.strip()[-800:]}", stage=ctx.stage.label)


def _read_pcm(path: Path) -> bytes:
    with wave.open(str(path), "rb") as w:
        assert w.getframerate() == SR and w.getnchannels() == 1 and w.getsampwidth() == 2, path
        return w.readframes(w.getnframes())


def _silence(ms: float) -> bytes:
    return b"\x00\x00" * int(SR * ms / 1000)


def shorten_pauses(pcm: bytes, keep_ms: float, longer_than_ms: float = 450, floor_db: float = -45) -> bytes:
    """Pauses inside one spoken piece (between its sentences) cut down to keep_ms: Qwen leaves 0.7-0.9 s there, about twice
    a natural read. Only silence (10 ms frames under floor_db) is removed, from the middle of each long pause."""
    import array

    a = array.array("h")
    a.frombytes(pcm)
    hop = SR // 100
    thr = (32768 * 10 ** (floor_db / 20)) ** 2 * hop
    quiet = [sum(x * x for x in a[i : i + hop]) < thr for i in range(0, len(a) - hop + 1, hop)]
    out, k, last = array.array("h"), 0, 0
    while k < len(quiet):
        if not quiet[k]:
            k += 1
            continue
        j = k
        while j < len(quiet) and quiet[j]:
            j += 1
        frames, keep = j - k, int(keep_ms / 10)
        if frames * 10 > longer_than_ms and k > 0 and j < len(quiet):  # inside the piece only (its ends are trimmed already)
            cut_from, cut_to = (k + keep // 2) * hop, (j - (keep - keep // 2)) * hop
            out.extend(a[last:cut_from])
            last = cut_to
        k = j
    out.extend(a[last:])
    return out.tobytes()


def pick_music(music_dir: Path, sid: str) -> Path | None:
    files = sorted(p for p in music_dir.glob("*") if p.suffix.lower() in MUSIC_EXT) if music_dir.exists() else []
    if not files:
        return None
    return files[int(hashlib.sha256(sid.encode()).hexdigest(), 16) % len(files)]


def assemble(ctx: StageContext, ffmpeg: str, sid: str, plan: list[dict], audio_dir: Path, units: list[dict] | None = None) -> dict:
    vc, cfg = ctx.config.voice, ctx.config
    units = units or speech_units(plan, "chatterbox")
    work = audio_dir / "work" / sid
    rng = _seeded(sid, vc.seed)
    jitter = vc.speed_jitter if vc.engine == "chatterbox" else 0.0  # time-stretching adds a phasey edge; Qwen needs no wobble
    pcm = bytearray(_silence(vc.lead_in_ms))
    sents: list[dict] = [dict(p) for p in plan]
    for k, u in enumerate(units):
        tempo = 1 + rng.uniform(-jitter, jitter)
        clean = work / f"clean_{k:02d}.wav"
        trim = "silenceremove=start_periods=1:start_threshold=-50dB:start_silence=0.06"
        chain = f"{trim},areverse,{trim},areverse,aresample={SR}:resampler=soxr:precision=28" + (f",atempo={tempo:.4f}" if abs(tempo - 1) > 1e-4 else "")
        _ff(ffmpeg, ["-i", str(work / f"tts_{k:02d}.wav"), "-af", chain, "-ar", str(SR), "-ac", "1", "-c:a", "pcm_s16le", str(clean)], ctx)
        start = len(pcm) / 2 / SR
        pcm += shorten_pauses(_read_pcm(clean), vc.pause_ms[1]) if len(u["sentences"]) > 1 else _read_pcm(clean)
        for i in u["sentences"]:  # a piece's sentences share its window until the word timings place them
            sents[i].update(start=start, end=len(pcm) / 2 / SR, unit=k, shared=len(u["sentences"]) > 1)
        if k < len(units) - 1:
            nxt = units[k + 1]
            pcm += _silence(vc.pause_ms_after_hook if u["part"] == "hook" and nxt["part"] != "hook" else rng.uniform(*vc.pause_ms))
    pcm += _silence(vc.tail_ms)
    raw = work / "voice_raw.wav"
    with wave.open(str(raw), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(bytes(pcm))
    raw_dur = len(pcm) / 2 / SR

    limit = cfg.select.max_seconds - 0.3
    speed = min(vc.max_speedup, raw_dur / limit) if raw_dur > limit else 1.0
    music = pick_music(cfg.path(cfg.assets.music_dir), sid)
    # no compressor: the TTS read is already even, and compression flattens its natural rise and fall (an "AI" tell);
    # the loudness step below gives the whole voice one gain and only limits the few highest peaks
    voice_chain = "highshelf=f=8000:g=-2"
    if speed > 1.0:
        voice_chain += f",atempo={speed:.4f}"
    out = audio_dir / f"{sid}.wav"
    mixed = work / "voice_mixed.wav"
    if music:
        graph = (f"[0:a]{voice_chain},asplit=2[v][sc];"
                 f"[1:a]aresample={SR},aformat=channel_layouts=mono,volume={vc.music_db}dB[m];"
                 "[m][sc]sidechaincompress=threshold=0.03:ratio=8:attack=20:release=400[md];"
                 "[v][md]amix=inputs=2:duration=first:normalize=0[out]")  # fmt: skip
        args = ["-i", str(raw), "-stream_loop", "-1", "-i", str(music), "-filter_complex", graph, "-map", "[out]"]
    else:
        args = ["-i", str(raw), "-filter_complex", f"[0:a]{voice_chain}[out]", "-map", "[out]"]
    _ff(ffmpeg, [*args, "-ar", str(SR), "-ac", "1", "-c:a", "pcm_f32le", str(mixed)], ctx)
    _ff(ffmpeg, ["-i", str(mixed), "-af", linear_loudnorm(ffmpeg, mixed, vc.loudness_lufs, ctx), "-ar", str(SR), "-ac", "2",
                 "-c:a", "pcm_s16le", str(out)], ctx)  # fmt: skip
    with wave.open(str(out), "rb") as w:
        duration = w.getnframes() / w.getframerate()
    for s in sents:
        s["start"], s["end"] = s["start"] / speed, s["end"] / speed
    return {"duration": duration, "speed": speed, "sentences": sents, "music": music.name if music else None}


def linear_loudnorm(ffmpeg: str, src: Path, target: float, ctx: StageContext) -> str:
    """Measure the loudness, then ONE gain for the whole file and a fast peak limiter at -1.5 dB for the few peaks the gain
    pushes over. Not ffmpeg's loudnorm: its one-pass mode keeps re-adjusting the gain (speech pumps and sounds processed),
    and its linear mode silently falls back to that whenever the gain would push a peak over the limit."""
    m = subprocess.run([ffmpeg, "-hide_banner", "-nostats", "-i", str(src), "-af", f"loudnorm=I={target}:TP=-1.5:LRA=11:print_format=json",
                        "-f", "null", "-"], capture_output=True, text=True, encoding="utf-8", errors="replace")  # fmt: skip
    j = re.search(r"\{[^{}]*\"input_i\"[^{}]*\}", m.stderr)
    if m.returncode != 0 or not j:
        ctx.log.warning("loudness measurement failed; falling back to one-pass loudnorm")
        return f"loudnorm=I={target}:TP=-1.5:LRA=11,aresample={SR}"
    gain = target - float(json.loads(j.group(0))["input_i"])
    return f"volume={gain:.2f}dB,alimiter=limit={10 ** (-1.5 / 20):.3f}:attack=3:release=80:level=false,aresample={SR}:resampler=soxr"


# ---------------------------------------------------------------- word timing


def _norm(word: str) -> list[str]:
    w = word.lower().replace("’", "'").replace(",", "")
    w = re.sub(r"[-–—/]", " ", w).replace("%", " percent")  # "20%" heard = "20 percent" written
    return [t.strip("'") for t in re.sub(r"[^a-z0-9' ]+", " ", w).split() if t.strip("'")]


def align_words(sid: str, sents: list[dict], heard: list[dict], duration: float) -> WordTimings:
    """Map the transcriber's word times onto the script's own words.

    Script words the transcriber did not hear the same way ("43" vs "forty-three") get times
    interpolated between their matched neighbours, inside their sentence's known window.
    """
    display: list[tuple[str, int]] = []  # (script word, sentence index)
    for i, s in enumerate(sents):
        display += [(w, i) for w in s["text"].split()]
    toks: list[str] = []
    owner: list[int] = []  # token -> display word index
    for di, (w, _) in enumerate(display):
        for t in _norm(w) or [w.lower()]:
            toks.append(t)
            owner.append(di)
    heard_toks: list[str] = []
    heard_time: list[tuple[float, float]] = []
    for h in heard:
        parts = _norm(h["word"])
        s0, e0 = float(h["start"]), float(h["end"])
        for k, t in enumerate(parts):  # one heard word that is several script words ("20%"): split its time evenly
            heard_toks.append(t)
            heard_time.append((s0 + (e0 - s0) * k / len(parts), s0 + (e0 - s0) * (k + 1) / len(parts)))

    times: list[tuple[float, float] | None] = [None] * len(display)
    sm = SequenceMatcher(None, toks, heard_toks, autojunk=False)
    for a, b, n in sm.get_matching_blocks():
        for k in range(n):
            di = owner[a + k]
            s, e = heard_time[b + k]
            sent = sents[display[di][1]]
            if not (sent["start"] - 0.6 <= s <= sent["end"] + 0.6):
                continue  # matched a word in the wrong sentence: ignore
            prev = times[di]
            times[di] = (s, e) if prev is None else (min(prev[0], s), max(prev[1], e))
    matched = [t is not None for t in times]

    # interpolate gaps inside each sentence window
    i = 0
    while i < len(display):
        if times[i] is not None:
            i += 1
            continue
        j = i
        while j < len(display) and times[j] is None and display[j][1] == display[i][1]:
            j += 1
        sent = sents[display[i][1]]

        def near(k: int) -> bool:  # a neighbour word that bounds this gap: same sentence, or same spoken piece
            a, b = sents[display[k][1]], sent
            return display[k][1] == display[i][1] or (a.get("shared") and b.get("shared") and a.get("unit") == b.get("unit"))

        lo = times[i - 1][1] if i > 0 and times[i - 1] is not None and near(i - 1) else sent["start"]
        hi = times[j][0] if j < len(display) and times[j] is not None and near(j) else sent["end"]
        hi = max(hi, lo + 0.05 * (j - i))
        step = (hi - lo) / (j - i)
        for k in range(i, j):
            times[k] = (lo + step * (k - i), lo + step * (k - i + 1))
        i = j

    words = []
    prev_end = 0.0
    for (w, si), (s, e), m in zip(display, times, matched):
        s = max(s, prev_end)
        e = max(e, s + 0.04)
        words.append(TimedWord(word=w, start=round(s, 3), end=round(min(e, duration), 3), sentence=si, matched=m))
        prev_end = s
    for i, sent in enumerate(sents):  # sentences spoken in one piece: their own window from their words
        own = [w for w in words if w.sentence == i]
        if sent.get("shared") and own:
            sent["start"], sent["end"] = own[0].start, own[-1].end
    return WordTimings(
        short_id=sid,
        duration_s=round(duration, 3),
        match_ratio=round(sum(matched) / max(1, len(matched)), 3),
        sentences=[TimedSentence(text=s["text"], part=s["part"], beat=s["beat"], start=round(s["start"], 3), end=round(s["end"], 3)) for s in sents],
        words=words,
    )
