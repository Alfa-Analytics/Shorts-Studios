"""Qwen3-TTS worker (Apache-2.0, QwenLM/Qwen3-TTS): speak texts with a preset voice, a described voice, or a cloned one.

usage: python workers/qwen_tts/synth.py <job.json>
job.json: {"items": [{"mode": "custom"|"design"|"clone", "text": "...", "out": "path.wav",
                      "speaker"?: "Ryan", "instruct"?: "...", "ref_audio"?: "path.wav", "ref_text"?: "...", "seed"?: 1234,
                      "sampling"?: {"temperature", "top_k", "top_p", "subtalker_temperature", ...}}]}
Sampling: the model's defaults are temperature 0.9 / top_k 50 for both the words and the codec's fine detail
("subtalker"); lower values give a steadier, cleaner voice (fewer warbles and buzz).
Models (downloaded on first use): 1.7B CustomVoice / VoiceDesign / Base. One model is loaded at a time.
"""

from __future__ import annotations

import json
import sys
import time

MODELS = {"custom": "Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice", "design": "Qwen/Qwen3-TTS-12Hz-1.7B-VoiceDesign",
          "clone": "Qwen/Qwen3-TTS-12Hz-1.7B-Base"}  # fmt: skip


def main() -> int:
    import soundfile as sf
    import torch
    from qwen_tts import Qwen3TTSModel

    job = json.loads(open(sys.argv[1], encoding="utf-8").read())
    by_mode: dict[str, list[dict]] = {}
    for it in job["items"]:
        by_mode.setdefault(it["mode"], []).append(it)
    for mode, items in by_mode.items():
        t0 = time.time()
        model = Qwen3TTSModel.from_pretrained(MODELS[mode], device_map="cuda:0", dtype=torch.bfloat16, attn_implementation="sdpa")
        print(f"{mode}: model loaded in {time.time() - t0:.0f}s", flush=True)
        for it in items:
            t1 = time.time()
            torch.manual_seed(int(it.get("seed", 1234)))
            kw = {k: v for k, v in (it.get("sampling") or {}).items() if v is not None}
            if mode == "custom":
                wavs, sr = model.generate_custom_voice(text=it["text"], language="English", speaker=it["speaker"], instruct=it.get("instruct", ""), **kw)
            elif mode == "design":
                wavs, sr = model.generate_voice_design(text=it["text"], language="English", instruct=it["instruct"], **kw)
            else:
                wavs, sr = model.generate_voice_clone(text=it["text"], language="English", ref_audio=it["ref_audio"], ref_text=it["ref_text"], **kw)
            sf.write(it["out"], wavs[0], sr)
            print(json.dumps({"out": it["out"], "seconds": round(time.time() - t1, 1)}), flush=True)
        del model
        torch.cuda.empty_cache()
    return 0


if __name__ == "__main__":
    sys.exit(main())
