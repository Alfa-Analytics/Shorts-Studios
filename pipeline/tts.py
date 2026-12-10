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
import re
from pathlib import Path


def voice_name(cfg) -> str:
    vc = cfg.voice
    if vc.engine == "qwen":
        return f"qwen3-tts {vc.qwen_speaker}"
    sample = cfg.path(vc.sample)
    return sample.name if sample.exists() else "chatterbox-default"


_MONEY = re.compile(r"\$(\d+(?:[.,]\d+)?)\s?([KkMmBb])(?![A-Za-z])")
_SCALE = {"k": "thousand", "m": "million", "b": "billion"}


_WORDMONEY = re.compile(r"\$(\d[\d,]*(?:\.\d+)?)\s+(thousand|million|billion|trillion)\b", re.I)
_DOLLARS = re.compile(r"\$(\d[\d,]*)(?:\.(\d\d))?(?!\d|\.\d|,\d)")
_TIMES = re.compile(r"(?<![\w.])(\d+(?:\.\d+)?)x(?!\w)")
_SCALED = re.compile(r"(?<![\w$.,])(\d+(?:\.\d+)?)([KkMmBb])(?![A-Za-z])")
_PLUS = re.compile(r"(\d)\+(?=\s|$|[.,;:!?)])")


def _dollars(m: re.Match) -> str:
    whole, cents = m[1].replace(",", ""), m[2]
    d = "" if int(whole) == 0 and cents else f"{m[1]} dollar{'' if whole == '1' else 's'}"
    if not cents or cents == "00":
        return d
    c = f"{int(cents)} cent{'' if cents == '01' else 's'}"
    return f"{d} and {c}" if d else c


def spoken_form(cfg, text: str) -> str:
    """The text as the voice should SAY it (OWNER 2026-12-08): $50K -> "50 thousand dollars" (the voice said "kilo"),
    $200 -> "200 dollars" and $1.50 -> "1 dollar and 50 cents" (supervisor: "$200 is read as 200 cents"), 50K customers ->
    "50 thousand customers", 12+ hours -> "12 plus hours", $5.81 million -> "5.81 million dollars", 3.5x -> "3.5 times", and voice.say_as respellings ("n8n" -> "N eight N").
    Captions keep the script's own words."""
    out = _MONEY.sub(lambda m: f"{m[1].replace(',', '')} {_SCALE[m[2].lower()]} dollars", text)
    out = _WORDMONEY.sub(lambda m: f"{m[1]} {m[2]} dollars", out)  # "$5.81 million", not "5 dollars and 81 cents million"
    out = _DOLLARS.sub(_dollars, out)
    out = _SCALED.sub(lambda m: f"{m[1]} {_SCALE[m[2].lower()]}", out)
    out = _PLUS.sub(r"\1 plus", out)
    out = _TIMES.sub(r"\1 times", out)  # "went up 3.5x" -> "3.5 times" (the transcriber heard "3.5 docs")
    for word, say in (getattr(cfg.voice, "say_as", None) or {}).items():
        out = re.sub(rf"(?<![\w-]){re.escape(word)}(?!\w)", say, out, flags=re.I)
    return out


def voice_signature(cfg) -> list:
    """Everything that changes how the voice sounds: part of every cache key for spoken audio."""
    vc = cfg.voice
    say = [sorted((vc.say_as or {}).items()), "money-v3"] if getattr(vc, "say_as", None) is not None else []
    if vc.engine == "qwen":
        return ["qwen", vc.qwen_speaker, vc.qwen_instruct, vc.seed, *qwen_sampling(cfg).values(), *say]
    sample = cfg.path(vc.sample)
    sample_id = hashlib.sha1(sample.read_bytes()).hexdigest() if sample.exists() else "builtin"
    return ["chatterbox", sample_id, vc.exaggeration, vc.cfg_weight, vc.temperature, vc.seed, *say]


def qwen_sampling(cfg) -> dict:
    vc = cfg.voice
    return {"temperature": vc.qwen_temperature, "top_k": vc.qwen_top_k, "subtalker_temperature": vc.qwen_subtalker_temperature,
            "subtalker_top_k": vc.qwen_top_k}  # fmt: skip


def synth(cfg, items: list[dict], job_path: Path, *, runner, stage: str, log, timeout_s: int) -> None:
    """items: [{"id", "text", "out"}] -> one wav per item at item["out"] (engine's own sample rate)."""
    vc = cfg.voice
    items = [{**it, "text": spoken_form(cfg, it["text"])} for it in items]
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
