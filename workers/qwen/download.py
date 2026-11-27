"""Download only the Qwen-Image files the worker needs, at pinned revisions (owner approved 2026-11-13, ~33.7 GB).

  Qwen/Qwen-Image (Apache-2.0)        text encoder (Qwen2.5-VL-7B, BF16, 16.6 GB), VAE, tokenizer, scheduler, configs
  city96/Qwen-Image-gguf (Apache-2.0) qwen-image-Q6_K.gguf: the 20B transformer quantised to ~6.5 bits (16.8 GB)

usage: python workers/qwen/download.py
"""

from __future__ import annotations

import sys
import time

from huggingface_hub import hf_hub_download, snapshot_download

REV = {
    "Qwen/Qwen-Image": "75e0b4be04f60ec59a75f475837eced720f823b6",
    "city96/Qwen-Image-gguf": "e77babc55af111419e1714a7a0a848b9cac25db7",
}
GGUF = "qwen-image-Q6_K.gguf"
PATTERNS = ["model_index.json", "scheduler/*", "text_encoder/*", "tokenizer/*", "vae/*", "transformer/config.json"]


def main() -> int:
    t0 = time.time()
    p = snapshot_download("Qwen/Qwen-Image", revision=REV["Qwen/Qwen-Image"], allow_patterns=PATTERNS)
    print(f"Qwen-Image base files: {p} ({time.time() - t0:.0f}s)", flush=True)
    g = hf_hub_download("city96/Qwen-Image-gguf", GGUF, revision=REV["city96/Qwen-Image-gguf"])
    print(f"transformer: {g} ({time.time() - t0:.0f}s)", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
