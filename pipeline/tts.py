"""One place that speaks text in the channel voice (config `voice`), whatever the engine.

- `chatterbox`: workers/tts, clones voice.sample (or its built-in voice), exaggeration/cfg_weight/temperature.
- `qwen`: workers/qwen_tts, Qwen3-TTS 1.7B CustomVoice (Apache-2.0) preset speaker voice.qwen_speaker
  (owner pick 2026-11-23: "Aiden", sunny American male), optional voice.qwen_instruct for delivery.

Used by stage 06 (the narration), the editor (inserted lines) and the house outro line, so they always match.
Callers pass their own `runner` (pipeline.gpu.run_worker) so tests can replace the GPU worker.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path


def voice_name(cfg) -> str:
    vc = cfg.voice
    if vc.engine == "qwen":
        return f"qwen3-tts {vc.qwen_speaker}"
    sample = cfg.path(vc.sample)
    return sample.name if sample.exists() else "chatterbox-default"


def voice_signature(cfg) -> list:
    """Everything that changes how the voice sounds: part of every cache key for spoken audio."""
    vc = cfg.voice
    if vc.engine == "qwen":
        return ["qwen", vc.qwen_speaker, vc.qwen_instruct, vc.seed, *qwen_sampling(cfg).values()]
    sample = cfg.path(vc.sample)
    sample_id = hashlib.sha1(sample.read_bytes()).hexdigest() if sample.exists() else "builtin"
    return ["chatterbox", sample_id, vc.exaggeration, vc.cfg_weight, vc.temperature, vc.seed]


def qwen_sampling(cfg) -> dict:
    vc = cfg.voice
    return {"temperature": vc.qwen_temperature, "top_k": vc.qwen_top_k, "subtalker_temperature": vc.qwen_subtalker_temperature,
            "subtalker_top_k": vc.qwen_top_k}  # fmt: skip


def synth(cfg, items: list[dict], job_path: Path, *, runner, stage: str, log, timeout_s: int) -> None:
    """items: [{"id", "text", "out"}] -> one wav per item at item["out"] (engine's own sample rate)."""
    vc = cfg.voice
    if vc.engine == "qwen":
        job = {"items": [{"mode": "custom", "speaker": vc.qwen_speaker, "instruct": vc.qwen_instruct, "seed": it.get("seed", vc.seed),
                          "sampling": qwen_sampling(cfg), "text": it["text"], "out": it["out"]} for it in items]}  # fmt: skip
        worker = "qwen_tts"
    elif vc.engine == "chatterbox":
        sample = cfg.path(vc.sample)
        job = {"voice": str(sample) if sample.exists() else None, "exaggeration": vc.exaggeration, "cfg_weight": vc.cfg_weight,
               "temperature": vc.temperature, "seed": vc.seed, "items": items}  # fmt: skip
        worker = "tts"
    else:
        raise ValueError(f"voice.engine {vc.engine!r} is not installed")
    job_path.parent.mkdir(parents=True, exist_ok=True)
    job_path.write_text(json.dumps(job, indent=1), encoding="utf-8")
    runner(worker, "synth.py", [str(job_path)], gpu=cfg.gpus.voice, stage=stage, log=log, timeout_s=timeout_s)
