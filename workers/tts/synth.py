"""Chatterbox worker: synthesise many sentences with one model load.

Runs in the workers/tts venv on the GPU set by CUDA_VISIBLE_DEVICES. Called by stage 06.

usage: python workers/tts/synth.py <job.json>
job.json: {"voice": "path/to/sample.wav" | null, "exaggeration": 0.5, "cfg_weight": 0.5,
           "temperature": 0.8, "seed": 1234, "items": [{"id": "s01_00", "text": "...", "out": "path.wav"}]}
Each item is generated with seed + its index, so re-running gives the same audio.
Chatterbox adds an imperceptible Perth watermark to everything it generates (left on).
"""

from __future__ import annotations

import json
import os
import sys
import time


def main() -> int:
    job = json.loads(open(sys.argv[1], encoding="utf-8").read())
    import torch
    import torchaudio as ta
    from chatterbox.tts import ChatterboxTTS

    if not torch.cuda.is_available():
        print("CUDA is not available in the tts worker env", file=sys.stderr)
        return 3
    print(f"device: {torch.cuda.get_device_name(0)} (CUDA_VISIBLE_DEVICES={os.environ.get('CUDA_VISIBLE_DEVICES')})")
    t0 = time.time()
    model = ChatterboxTTS.from_pretrained(device="cuda")
    ex = float(job.get("exaggeration", 0.5))
    if job.get("voice"):
        model.prepare_conditionals(job["voice"], exaggeration=ex)
        print(f"cloning voice from {job['voice']}")
    else:
        print("using Chatterbox's built-in voice")
    print(f"model ready in {time.time() - t0:.1f}s")

    total_audio = 0.0
    t1 = time.time()
    for i, item in enumerate(job["items"]):
        torch.manual_seed(int(job.get("seed", 1234)) + i)
        wav = model.generate(
            item["text"],
            exaggeration=ex,
            cfg_weight=float(job.get("cfg_weight", 0.5)),
            temperature=float(job.get("temperature", 0.8)),
        )
        ta.save(item["out"], wav.cpu(), model.sr)
        secs = wav.shape[-1] / model.sr
        total_audio += secs
        print(f"{item['id']}: {secs:.1f}s  {item['text'][:60]!r}")
    print(f"synthesised {total_audio:.0f}s of speech in {time.time() - t1:.0f}s; peak VRAM {torch.cuda.max_memory_allocated() / 1e9:.1f} GB")
    return 0


if __name__ == "__main__":
    sys.exit(main())
