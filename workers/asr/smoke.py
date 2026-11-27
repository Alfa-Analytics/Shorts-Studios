"""Download the WhisperX models and prove the GPU path works.

usage (from repo root):
  workers/asr/.venv/Scripts/python workers/asr/smoke.py <audio file> [--seconds 30]
Run with CUDA_VISIBLE_DEVICES set to the transcribe GPU.
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path


def add_torch_dll_dir() -> None:
    """ctranslate2 on Windows needs cuDNN/cuBLAS DLLs; torch's CUDA wheel ships them in torch/lib."""
    if os.name == "nt":
        import torch

        lib = Path(torch.__file__).parent / "lib"
        os.add_dll_directory(str(lib))
        os.environ["PATH"] = str(lib) + os.pathsep + os.environ.get("PATH", "")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("audio")
    ap.add_argument("--seconds", type=float, default=30)
    ap.add_argument("--model", default="large-v3")
    args = ap.parse_args()

    add_torch_dll_dir()
    import nltk
    import torch
    import whisperx

    print(f"torch {torch.__version__} cuda {torch.version.cuda} available={torch.cuda.is_available()} "
          f"visible={os.environ.get('CUDA_VISIBLE_DEVICES')} device={torch.cuda.get_device_name(0)}")  # fmt: skip
    for pkg in ("punkt_tab",):
        try:
            nltk.data.find(f"tokenizers/{pkg}")
        except LookupError:
            nltk.download(pkg, quiet=True)

    t0 = time.time()
    audio = whisperx.load_audio(args.audio)[: int(args.seconds * 16000)]
    model = whisperx.load_model(args.model, "cuda", compute_type="float16", language="en")
    print(f"whisper {args.model} loaded in {time.time() - t0:.1f}s")
    t1 = time.time()
    result = model.transcribe(audio, batch_size=16, language="en")
    print(f"transcribed {args.seconds:.0f}s of audio in {time.time() - t1:.1f}s")

    t2 = time.time()
    align_model, align_meta = whisperx.load_align_model(language_code="en", device="cuda")
    aligned = whisperx.align(result["segments"], align_model, align_meta, audio, "cuda")
    print(f"aligned in {time.time() - t2:.1f}s")
    for seg in aligned["segments"][:3]:
        words = " ".join(f"{w['word']}@{w.get('start', '?')}" for w in seg.get("words", [])[:6])
        print(f"  [{seg['start']:.1f}-{seg['end']:.1f}] {seg['text'].strip()[:90]}\n      words: {words}")
    print(f"peak VRAM {torch.cuda.max_memory_allocated() / 1e9:.1f} GB (ctranslate2 not counted)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
