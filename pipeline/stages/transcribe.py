"""Stage 02 transcribe: meta.json -> transcript.json (+ transcript.txt for humans).

Two sources (config transcribe.source):
  youtube  YouTube's captions (source.en.json3 from stage 01). Seconds, not minutes, and no GPU,
           but no punctuation, rough words, and no speakers (all UNKNOWN).
  whisper  WhisperX large-v3 + word alignment + pyannote diarization, run by the workers/asr
           GPU worker. The worker's raw output is kept in transcript.whisperx.json, so changing
           only the post-processing below does not redo the GPU work.

Speaker roles: the two speakers with the most talk time become HOST and GUEST; the one who
asks more questions is the HOST. Anyone else keeps their raw label (SPEAKER_02, ...).
"""

from __future__ import annotations

import json
import os
import re
from collections import defaultdict
from pathlib import Path

from pipeline.errors import ErrorCode, PipelineError
from pipeline.gpu import require_vram, run_worker
from pipeline.runner import StageContext, write_json
from pipeline.schemas import Meta, Segment, SourceInfo, Transcript, Word

RAW_WHISPERX = "transcript.whisperx.json"
TXT = "transcript.txt"

# YouTube caption segmentation: cut at a pause once a segment is long enough, or force a cut.
YT_MIN_SEG_S = 4.0
YT_MAX_SEG_S = 15.0
YT_PAUSE_S = 0.6
_YT_NOISE = re.compile(r"^\[[^\]]*\]$")  # [music], [applause], [laughter]


def run(ctx: StageContext) -> Transcript:
    meta = ctx.read_input(Meta)
    cfg = ctx.config.transcribe
    source = SourceInfo(
        video_id=meta.video_id, url=meta.url, title=meta.title, channel=meta.channel,
        duration_s=meta.duration_s, chapters=meta.chapters,
    )  # fmt: skip
    from pipeline import project

    if project.is_project_url(meta.url):  # the project's documents, one segment per paragraph (no audio, no GPU)
        transcript = project.transcript(ctx, meta, source)
    elif cfg.source == "youtube":
        transcript = from_youtube(ctx, meta, source)
    else:
        transcript = from_whisperx(ctx, meta, source)
    (ctx.run_dir / TXT).write_text(to_text(transcript), encoding="utf-8")
    talk = speaker_talk_time(transcript.segments)
    ctx.log.info(
        "%d segments, %d words; speakers: %s",
        len(transcript.segments),
        sum(len(s.words) for s in transcript.segments),
        ", ".join(f"{k} {v / 60:.0f} min" for k, v in sorted(talk.items(), key=lambda kv: -kv[1])),
    )
    return transcript


# ---------------------------------------------------------------- youtube captions


def from_youtube(ctx: StageContext, meta: Meta, source: SourceInfo) -> Transcript:
    if not meta.captions_file or not (ctx.run_dir / meta.captions_file).exists():
        raise PipelineError(
            ErrorCode.MISSING_INPUT,
            "this video has no YouTube captions; set transcribe.source: whisper in config.yaml",
            stage=ctx.stage.label,
        )
    data = json.loads((ctx.run_dir / meta.captions_file).read_text(encoding="utf-8"))
    words = json3_words(data)
    if not words:
        raise PipelineError(ErrorCode.MISSING_INPUT, f"{meta.captions_file} has no words", stage=ctx.stage.label)
    return Transcript(source=source, engine="youtube", language=ctx.config.transcribe.language, segments=segment_words(words))


def json3_words(data: dict) -> list[tuple[Word, bool]]:
    """Flatten YouTube json3 caption events into timed words.

    Returns (word, speaker_change_before) pairs; auto-captions mark speaker changes with ">>".
    """
    raw: list[tuple[str, float, float]] = []  # text, start, event end
    for ev in data.get("events", []):
        segs = ev.get("segs")
        if not segs:
            continue
        t0 = ev.get("tStartMs", 0) / 1000
        t_end = t0 + ev.get("dDurationMs", 0) / 1000
        for s in segs:
            text = s.get("utf8", "").strip()
            if text:
                raw.append((text, t0 + s.get("tOffsetMs", 0) / 1000, t_end))
    out: list[tuple[Word, bool]] = []
    change = False
    for i, (text, start, ev_end) in enumerate(raw):
        for tok in text.split():
            if tok == ">>":
                change = True
                continue
            if _YT_NOISE.match(tok):
                continue
            nxt = raw[i + 1][1] if i + 1 < len(raw) else ev_end
            end = min(max(nxt, start + 0.05), start + 1.5)
            out.append((Word(word=tok, start=round(start, 3), end=round(end, 3)), change))
            change = False
    return out


def segment_words(words: list[tuple[Word, bool]]) -> list[Segment]:
    segments: list[Segment] = []
    cur: list[Word] = []

    def flush() -> None:
        if cur:
            segments.append(
                Segment(start=cur[0].start, end=cur[-1].end, speaker="UNKNOWN", text=" ".join(w.word for w in cur), words=list(cur))
            )
            cur.clear()

    for w, change in words:
        if cur:
            dur = w.start - cur[0].start
            pause = w.start - cur[-1].end
            if change or dur >= YT_MAX_SEG_S or (dur >= YT_MIN_SEG_S and pause >= YT_PAUSE_S):
                flush()
        cur.append(w)
    flush()
    return segments


# ---------------------------------------------------------------- whisperx


def from_whisperx(ctx: StageContext, meta: Meta, source: SourceInfo) -> Transcript:
    cfg = ctx.config.transcribe
    audio = ctx.run_dir / meta.audio_file
    if not audio.exists():
        raise PipelineError(ErrorCode.MISSING_INPUT, f"{audio} is missing (re-run stage 01)", stage=ctx.stage.label)
    if cfg.diarize and not os.environ.get("HF_TOKEN"):
        raise PipelineError(
            ErrorCode.CONFIG_ERROR,
            "transcribe.diarize is on but HF_TOKEN is not set in .env (or set diarize: false)",
            stage=ctx.stage.label,
        )
    params = {
        "model": cfg.model, "language": cfg.language, "diarize": cfg.diarize, "align": cfg.align, "batch_size": cfg.batch_size,
        "compute_type": cfg.compute_type, "audio_bytes": audio.stat().st_size,
    }  # fmt: skip
    raw_path = ctx.run_dir / RAW_WHISPERX
    raw = _load_raw(raw_path, params) if not ctx.force else None
    if raw is not None:
        ctx.log.info("reusing %s (same audio and settings)", RAW_WHISPERX)
    else:
        gpu = ctx.config.gpus.transcribe
        require_vram(gpu, cfg.min_free_vram_gb, stage=ctx.stage.label, log=ctx.log)
        args = [str(audio), str(raw_path), "--model", cfg.model, "--language", cfg.language,
                "--batch-size", str(cfg.batch_size), "--compute-type", cfg.compute_type]  # fmt: skip
        if cfg.diarize:
            args.append("--diarize")
        if not cfg.align:
            args.append("--no-align")
        try:
            run_worker("asr", "transcribe.py", args, gpu=gpu, stage=ctx.stage.label, log=ctx.log, timeout_s=cfg.timeout_s)
        except PipelineError as e:
            if re.search(r"gated|401|403|restricted|accept the user conditions", e.message, re.I):
                raise PipelineError(
                    ErrorCode.CONFIG_ERROR,
                    "Hugging Face refused the diarization model. Check HF_TOKEN in .env and that you accepted the terms at "
                    "https://huggingface.co/pyannote/speaker-diarization-community-1\n" + e.message,
                    stage=ctx.stage.label,
                ) from e
            raise
        raw = json.loads(raw_path.read_text(encoding="utf-8"))
        raw["params"] = params
        write_json(raw_path, raw)
        ctx.log.info("whisperx timings: %s, peak VRAM %s GB", raw.get("timings"), raw.get("peak_vram_gb"))
    segments = whisperx_segments(raw["segments"])
    roles = assign_roles(segments) if cfg.diarize else {}
    segments = [s.model_copy(update={"speaker": roles.get(s.speaker, s.speaker)}) for s in segments]
    segments = merge_fragments(segments)
    return Transcript(source=source, engine="whisperx", language=cfg.language, speaker_roles=roles, segments=segments)


def _load_raw(path: Path, params: dict) -> dict | None:
    if not path.exists():
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return raw if raw.get("params") == params else None


def whisperx_segments(raw_segments: list[dict]) -> list[Segment]:
    """Turn WhisperX segments into ours: fill missing word times, split at speaker changes."""
    out: list[Segment] = []
    for seg in raw_segments:
        words = _fill_word_times(seg.get("words", []), seg["start"], seg["end"])
        if not words:
            if seg.get("text", "").strip():
                out.append(Segment(start=seg["start"], end=seg["end"], speaker=seg.get("speaker") or "UNKNOWN", text=seg["text"].strip()))
            continue
        # A WhisperX segment can span a quick back-and-forth; split it into same-speaker runs.
        run_speaker = words[0][1] or seg.get("speaker") or "UNKNOWN"
        run: list[Word] = []
        for w, spk in words:
            spk = spk or run_speaker
            if run and spk != run_speaker:
                out.append(_segment(run, run_speaker))
                run = []
            run_speaker = spk
            run.append(w)
        out.append(_segment(run, run_speaker))
    return out


MERGE_MAX_GAP_S = 1.0
MERGE_MAX_LEN_S = 30.0


def merge_fragments(segments: list[Segment]) -> list[Segment]:
    """WhisperX cuts at ~30 s windows and pauses, often mid-sentence ("what that" / "might look like.").
    Join a segment onto the previous one when the same speaker continues an unfinished sentence."""
    out: list[Segment] = []
    for s in segments:
        prev = out[-1] if out else None
        if (
            prev is not None
            and prev.speaker == s.speaker
            and not prev.text.rstrip().endswith((".", "?", "!"))
            and s.start - prev.end <= MERGE_MAX_GAP_S
            and s.end - prev.start <= MERGE_MAX_LEN_S
        ):
            out[-1] = Segment(start=prev.start, end=s.end, speaker=s.speaker, text=f"{prev.text} {s.text}", words=prev.words + s.words)
        else:
            out.append(s)
    return out


def _segment(words: list[Word], speaker: str) -> Segment:
    return Segment(start=words[0].start, end=words[-1].end, speaker=speaker, text=" ".join(w.word for w in words), words=words)


def _fill_word_times(raw_words: list[dict], seg_start: float, seg_end: float) -> list[tuple[Word, str | None]]:
    """Alignment can't place some tokens (numbers, symbols); give them times between their neighbours."""
    n = len(raw_words)
    starts = [w.get("start") for w in raw_words]
    ends = [w.get("end") for w in raw_words]
    out: list[tuple[Word, str | None]] = []
    prev_end = seg_start
    for i, w in enumerate(raw_words):
        text = w["word"].strip()
        if not text:
            continue
        s, e = starts[i], ends[i]
        if s is None or e is None:
            nxt = next((starts[j] for j in range(i + 1, n) if starts[j] is not None), seg_end)
            s = prev_end
            e = max(s, min(nxt, s + 0.4))
        s = max(s, prev_end) if s < prev_end - 0.5 else s
        out.append((Word(word=text, start=round(s, 3), end=round(max(e, s), 3)), w.get("speaker")))
        prev_end = max(e, s)
    return out


def speaker_talk_time(segments: list[Segment]) -> dict[str, float]:
    talk: dict[str, float] = defaultdict(float)
    for s in segments:
        talk[s.speaker] += s.end - s.start
    return dict(talk)


def assign_roles(segments: list[Segment]) -> dict[str, str]:
    """Map raw diarization labels to HOST/GUEST. Returns {} if there is only one speaker."""
    talk = speaker_talk_time(segments)
    talk.pop("UNKNOWN", None)
    top = sorted(talk, key=lambda k: -talk[k])[:2]
    if len(top) < 2:
        return {}
    questions = {k: 0 for k in top}
    for s in segments:
        if s.speaker in questions:
            questions[s.speaker] += s.text.count("?")
    a, b = top
    # Per minute of talk, so a guest who talks for an hour doesn't win on raw count.
    rate = {k: questions[k] / max(talk[k] / 60, 1.0) for k in top}
    host = a if rate[a] > rate[b] else b if rate[b] > rate[a] else min(top, key=lambda k: talk[k])
    guest = b if host == a else a
    return {host: "HOST", guest: "GUEST"}


# ---------------------------------------------------------------- transcript.txt


def fmt_ts(seconds: float) -> str:
    s = int(seconds)
    return f"{s // 3600:02d}:{s % 3600 // 60:02d}:{s % 60:02d}"


def to_text(t: Transcript) -> str:
    return "".join(f"[{fmt_ts(s.start)}] {s.speaker}: {s.text}\n" for s in t.segments)
