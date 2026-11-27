"""Download the Chatterbox weights and prove GPU synthesis works.

usage (from repo root):
  workers/tts/.venv/Scripts/python workers/tts/smoke.py <out.wav> [--voice sample.wav]
Run with CUDA_VISIBLE_DEVICES set to the voice GPU.
"""

from __future__ import annotations

import argparse
import os
import sys
import time


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("out")
    ap.add_argument("--voice", default=None, help="reference clip for cloning (default: built-in voice)")
    ap.add_argument("--text", default="Here's the thing nobody tells you about risk. It's not the danger you see. It's the one you've stopped noticing.")
    args = ap.parse_args()

    import torch
    import torchaudio as ta
    from chatterbox.tts import ChatterboxTTS

    print(f"torch {torch.__version__} cuda {torch.version.cuda} available={torch.cuda.is_available()} "
          f"visible={os.environ.get('CUDA_VISIBLE_DEVICES')} device={torch.cuda.get_device_name(0)}")  # fmt: skip
    t0 = time.time()
    model = ChatterboxTTS.from_pretrained(device="cuda")
    print(f"chatterbox loaded in {time.time() - t0:.1f}s, sample rate {model.sr}")
    t1 = time.time()
    wav = model.generate(args.text, audio_prompt_path=args.voice) if args.voice else model.generate(args.text)
    secs = wav.shape[-1] / model.sr
    print(f"synthesised {secs:.1f}s of speech in {time.time() - t1:.1f}s")
    ta.save(args.out, wav.cpu(), model.sr)
    print(f"wrote {args.out}; peak VRAM {torch.cuda.max_memory_allocated() / 1e9:.1f} GB")
    return 0


if __name__ == "__main__":
    sys.exit(main())
