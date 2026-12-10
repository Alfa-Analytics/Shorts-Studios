"""Speech-recognition worker: faster-whisper text + wav2vec2 forced alignment for word times.

Runs in the workers/asr venv, on the GPU set by CUDA_VISIBLE_DEVICES. Called by stage 02 (the podcast, --no-align:
text and segment times only) and stage 06 (our own narration: word times for the captions); never imported by the
main pipeline.

Since 2026-11-23 this no longer goes through WhisperX: Smart App Control blocks torch 2.8 / torchaudio 2.8 DLLs,
so the env is faster-whisper (CTranslate2) + torch/torchaudio 2.6.0. Word times come from the same aligner WhisperX
used (torchaudio WAV2VEC2_ASR_BASE_960H, CTC forced alignment): faster-whisper's own DTW word times start ~0.25 s
early on our narration. Audio is decoded by ffmpeg. Words the aligner cannot place (digits like "55", which have no
letters) get no start/end; the caller fills them in.

usage:
  python workers/asr/transcribe.py <audio> <out.json> [--model large-v3] [--language en]
         [--batch-size 16] [--compute-type float16] [--no-align]
  python workers/asr/transcribe.py --jobs jobs.json [...]   # [[audio, out.json], ...], models loaded once

Output JSON:
  {"language", "model", "diarized": false, "timings": {...},
   "segments": [{"start", "end", "text", "words": [{"word", "start"?, "end"?}]}],
   "ctc": [[time, letter], ...]}   # raw letters wav2vec2 hears (short files only; "|" = a word gap)
"""

from __future__ import annotations

import argparse
import gc
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

SR = 16000
BATCH_MIN_SECONDS = 600  # long audio (a podcast) -> batched pipeline with VAD; short narration -> plain decode
WHOLE_ALIGN_SECONDS = 180  # align a file this short in one pass; longer files segment by segment


def add_torch_dll_dir() -> None:
    """ctranslate2 on Windows needs cuDNN/cuBLAS DLLs; torch's CUDA wheel ships them in torch/lib."""
    if os.name == "nt":
        import importlib.util

        spec = importlib.util.find_spec("torch")
        if not spec or not spec.submodule_search_locations:
            return
        lib = Path(list(spec.submodule_search_locations)[0]) / "lib"
        os.add_dll_directory(str(lib))
        os.environ["PATH"] = str(lib) + os.pathsep + os.environ.get("PATH", "")


def load_audio(path: str):
    import numpy as np

    raw = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", path, "-f", "f32le", "-ac", "1", "-ar", str(SR), "-"],
                         capture_output=True, check=True).stdout  # fmt: skip
    return np.frombuffer(raw, dtype=np.float32).copy()


ONES = "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split()
TENS = "_ _ twenty thirty forty fifty sixty seventy eighty ninety".split()


def say_int(n: int) -> str:
    if n < 20:
        return ONES[n]
    if n < 100:
        return TENS[n // 10] + ("" if n % 10 == 0 else " " + ONES[n % 10])
    if n < 1000:
        return ONES[n // 100] + " hundred" + ("" if n % 100 == 0 else " " + say_int(n % 100))
    for size, name in ((10**9, "billion"), (10**6, "million"), (1000, "thousand")):
        if n >= size:
            return say_int(n // size) + " " + name + ("" if n % size == 0 else " " + say_int(n % size))
    return str(n)


def spoken(word: str) -> str:
    """How a written number is said ("20%" -> "twenty percent", "$5" -> "five dollars", "1987" -> "nineteen eighty
    seven", "2.5" -> "two point five", "3rd" -> "three"): digits have no letters, so the aligner could not place them
    and squeezed their sound onto the neighbouring words."""
    w = word.replace("’", "'")
    m = re.fullmatch(r"([^\d$]*)(\$?)([\d,]*\d(?:\.\d+)?)(st|nd|rd|th|s|k|m|bn|%)?(.*)", w)
    if not m:
        return w
    pre, dollar, num, suf, post = m.groups()
    whole, _, frac = num.replace(",", "").partition(".")
    n = int(whole)
    if not frac and "," not in num and len(whole) == 4 and 1100 <= n <= 2099 and not dollar and suf in (None, "s"):
        text = say_int(n) if n % 1000 == 0 or 2000 < n < 2010 else f"{say_int(n // 100)} {say_int(n % 100) if n % 100 >= 10 else 'oh ' + ONES[n % 100]}"
        text = text.replace(" oh zero", " hundred")
    else:
        text = say_int(n) + (" point " + " ".join(ONES[int(d)] for d in frac) if frac else "")
    text += {"%": " percent", "k": " thousand", "m": " million", "bn": " billion"}.get(suf or "", "")
    if dollar:
        text += " dollars"
    return f"{pre} {text} {post}"


def letters(word: str) -> str:
    """The characters of a word the English wav2vec2 model knows: A-Z and the apostrophe (numbers spelled out)."""
    return re.sub(r"[^A-Z']", "", spoken(word).upper())


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("audio", nargs="?")
    ap.add_argument("out", nargs="?")
    ap.add_argument("--jobs", help="JSON file with [[audio, out.json], ...]")
    ap.add_argument("--model", default="large-v3")
    ap.add_argument("--language", default="en")
    ap.add_argument("--batch-size", type=int, default=16)
    ap.add_argument("--compute-type", default="float16")
    ap.add_argument("--diarize", action="store_true")
    ap.add_argument("--no-align", action="store_true", help="Segment times only, no word timings (the podcast transcript for the analysis)")
    ap.add_argument("--min-speakers", type=int, default=1)
    ap.add_argument("--max-speakers", type=int, default=6)
    args = ap.parse_args()
    if args.diarize:
        print("diarization is not available: pyannote is not installed in this env (Smart App Control blocked its "
              "torch 2.8 stack). Set transcribe.diarize: false.", file=sys.stderr)  # fmt: skip
        return 4
    if not args.no_align and args.language != "en":
        print(f"word alignment only has an English model; language {args.language!r} needs --no-align", file=sys.stderr)
        return 5

    add_torch_dll_dir()
    import ctranslate2
    from faster_whisper import BatchedInferencePipeline, WhisperModel

    if ctranslate2.get_cuda_device_count() < 1:
        print("CUDA is not available in the asr worker env", file=sys.stderr)
        return 3
    print(f"faster-whisper on CUDA (CUDA_VISIBLE_DEVICES={os.environ.get('CUDA_VISIBLE_DEVICES')})", flush=True)

    jobs = json.loads(Path(args.jobs).read_text(encoding="utf-8")) if args.jobs else [[args.audio, args.out]]
    if not jobs or any(not a or not o for a, o in jobs):
        ap.error("give <audio> <out.json> or --jobs")

    timings: dict[str, float] = {}
    t = time.time()
    audios = [load_audio(a) for a, _ in jobs]
    timings["load_audio"] = time.time() - t
    print(f"audio: {sum(len(x) for x in audios) / SR:.0f}s in {len(jobs)} file(s)", flush=True)

    t = time.time()
    model = WhisperModel(args.model, device="cuda", compute_type=args.compute_type)
    batched = BatchedInferencePipeline(model=model)
    results = []
    for audio in audios:
        if len(audio) / SR >= BATCH_MIN_SECONDS:
            segs, _ = batched.transcribe(audio, language=args.language, batch_size=args.batch_size)
        else:
            segs, _ = model.transcribe(audio, language=args.language, beam_size=5, condition_on_previous_text=False)
        results.append([{"start": round(float(s.start), 3), "end": round(float(s.end), 3), "text": s.text.strip(),
                         "words": [{"word": w} for w in s.text.split()]} for s in segs])  # fmt: skip
    timings["transcribe"] = time.time() - t
    print(f"transcribed in {timings['transcribe']:.1f}s ({sum(len(r) for r in results)} segments)", flush=True)
    del batched, model
    gc.collect()

    if not args.no_align:
        t = time.time()
        aligner = Aligner()
        ctcs = [aligner.align(audio, segments) for audio, segments in zip(audios, results)]
        timings["align"] = time.time() - t
        placed = sum(1 for r in results for s in r for w in s["words"] if "start" in w)
        total = sum(len(s["words"]) for r in results for s in r)
        print(f"aligned {placed}/{total} words in {timings['align']:.1f}s", flush=True)
        del aligner
        gc.collect()

    ctcs = ctcs if not args.no_align else [[] for _ in jobs]
    for (_, out_path), segments, ctc in zip(jobs, results, ctcs):
        payload = {
            "language": args.language,
            "model": args.model,
            "diarized": False,
            "timings": {k: round(v, 1) for k, v in timings.items()},
            "segments": segments,
            "ctc": ctc,
        }
        tmp = Path(out_path).with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        tmp.replace(out_path)
        print(f"wrote {out_path}", flush=True)
    return 0


class Aligner:
    """CTC forced alignment of known words to audio with torchaudio's WAV2VEC2_ASR_BASE_960H (cached in the torch hub)."""

    def __init__(self) -> None:
        import torch
        import torchaudio

        self.torch, self.F = torch, torchaudio.functional
        bundle = torchaudio.pipelines.WAV2VEC2_ASR_BASE_960H
        self.model = bundle.get_model().to("cuda").eval()
        self.labels = bundle.get_labels()
        self.index = {c: i for i, c in enumerate(self.labels)}  # 0 is the CTC blank "-"
        self.ctc: list = []  # the raw letters heard (greedy CTC, no dictionary): [[time, letter], ...] of the last file


    def align(self, audio, segments: list[dict]) -> list:
        """Word times into `segments`; returns the raw letter stream of a short file (our narration), else []."""
        self.ctc = []
        if len(audio) / SR <= WHOLE_ALIGN_SECONDS:
            self._span(audio, 0.0, len(audio) / SR, [w for s in segments for w in s["words"]], keep_ctc=True)
            return self.ctc
        for i, seg in enumerate(segments):  # a long file: each segment, widened into the gaps around it
            lo = max(seg["start"] - 0.3, segments[i - 1]["end"] if i else 0.0)
            hi = min(seg["end"] + 0.3, segments[i + 1]["start"] if i + 1 < len(segments) else len(audio) / SR)
            self._span(audio, lo, max(hi, lo + 0.1), seg["words"])
        return []

    def _span(self, audio, t0: float, t1: float, words: list[dict], keep_ctc: bool = False) -> None:
        torch = self.torch
        toks = [[self.index[c] for c in letters(w["word"]) if c in self.index] for w in words]
        flat = [i for t in toks for i in t]
        wave = torch.from_numpy(audio[int(t0 * SR) : int(t1 * SR)]).unsqueeze(0).to("cuda")
        if wave.shape[1] < SR // 10 or not (flat or keep_ctc):
            return
        with torch.inference_mode():
            emission, _ = self.model(wave)
            emission = torch.log_softmax(emission, dim=-1)
        frames = emission.shape[1]
        if keep_ctc:  # OWNER 2026-12-09: what the audio really sounds like, for the pronunciation check (pipeline/pronounce.py)
            step, prev = (wave.shape[1] / SR) / frames, None
            for f, i in enumerate(emission[0].argmax(-1).tolist()):
                if i != prev and i != 0:
                    self.ctc.append([round(t0 + f * step, 3), self.labels[i]])
                prev = i
        if not flat:
            return
        if len(flat) > frames:
            return  # more letters than audio frames: nothing sensible to align
        labels, _scores = self.F.forced_align(emission, torch.tensor([flat], dtype=torch.int32, device="cuda"), blank=0)
        spans = self.F.merge_tokens(labels[0].cpu(), _scores[0].exp().cpu())
        sec = (wave.shape[1] / SR) / frames
        k = 0
        for w, t in zip(words, toks):
            if not t:
                w.pop("start", None)
                w.pop("end", None)
                continue
            first, last = spans[k], spans[k + len(t) - 1]
            w["start"], w["end"] = round(t0 + first.start * sec, 3), round(t0 + last.end * sec, 3)
            k += len(t)


if __name__ == "__main__":
    sys.exit(main())
