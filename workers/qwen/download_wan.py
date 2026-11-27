"""Download the compact Wan 2.2 TI2V-5B (Apache-2.0) at pinned revisions (owner asked 2026-11-13, ~19.6 GB).

Runs in the workers/qwen env (diffusers 0.42.1 has WanPipeline / WanImageToVideoPipeline; no torchvision needed).

  Wan-AI/Wan2.2-TI2V-5B-Diffusers (Apache-2.0)  text encoder (umT5-XXL, BF16, 11.4 GB), VAE (2.8 GB), tokenizer,
                                                scheduler, configs. NOT its 20 GB FP32 transformer:
  QuantStack/Wan2.2-TI2V-5B-GGUF (Apache-2.0)   Wan2.2-TI2V-5B-Q8_0.gguf: the 5B transformer at 8 bits (5.4 GB,
                                                near-lossless), loaded with diffusers' GGUF support.

usage: python workers/qwen/download_wan.py
"""

from __future__ import annotations

import sys
import time

from huggingface_hub import hf_hub_download, snapshot_download

REV = {
    "Wan-AI/Wan2.2-TI2V-5B-Diffusers": "b8fff7315c768468a5333511427288870b2e9635",
    "QuantStack/Wan2.2-TI2V-5B-GGUF": "57437632ddd08bdcbd1508c866aa22e126ed51d2",
}
GGUF = "Wan2.2-TI2V-5B-Q8_0.gguf"
PATTERNS = ["model_index.json", "scheduler/*", "text_encoder/*", "tokenizer/*", "vae/*", "transformer/config.json"]


def main() -> int:
    t0 = time.time()
    g = hf_hub_download("QuantStack/Wan2.2-TI2V-5B-GGUF", GGUF, revision=REV["QuantStack/Wan2.2-TI2V-5B-GGUF"])
    print(f"transformer: {g} ({time.time() - t0:.0f}s)", flush=True)
    p = snapshot_download("Wan-AI/Wan2.2-TI2V-5B-Diffusers", revision=REV["Wan-AI/Wan2.2-TI2V-5B-Diffusers"], allow_patterns=PATTERNS)
    print(f"Wan 2.2 base files: {p} ({time.time() - t0:.0f}s)", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
