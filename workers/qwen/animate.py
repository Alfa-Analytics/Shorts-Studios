"""Animate worker: one scene picture (a Qwen-Image 3D render) -> a short moving clip, with Wan 2.2 TI2V-5B (Apache-2.0).

The picture is the clip's FIRST frame, so the scene, its palette and design stay exactly as rendered; Wan only adds
gentle motion (smoke, light, water, a slow camera move). Runs in workers/qwen (diffusers 0.42.1, no torchvision).

usage: python workers/qwen/animate.py <job.json>
job.json: {"items": [{"id", "image", "prompt", "out", "seed"?, "frames"?: 49, "fps"?: 24}],
           "width"?: 704, "height"?: 1280, "steps"?: 30, "guidance"?: 5.0}
Writes <out> (H.264 MP4); prints {"id", "ok", "frames", "seconds"} per item and the peak VRAM.

Weights (pinned, see download_wan.py): transformer QuantStack Wan2.2-TI2V-5B-Q8_0.gguf (GGUF, dequantised per layer
on the GPU); text encoder (umT5-XXL), VAE, tokenizer, scheduler from Wan-AI/Wan2.2-TI2V-5B-Diffusers. Default (job
"low_ram": true): prompts are encoded first and the text encoder freed; the transformer + VAE (tiled) run on the GPU.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import types

REV = {"Wan-AI/Wan2.2-TI2V-5B-Diffusers": "b8fff7315c768468a5333511427288870b2e9635",
       "QuantStack/Wan2.2-TI2V-5B-GGUF": "57437632ddd08bdcbd1508c866aa22e126ed51d2"}  # fmt: skip
GGUF = "Wan2.2-TI2V-5B-Q8_0.gguf"
NEGATIVE = ("style change, colour change, palette shift, flicker, morphing, warping, melting, distortion, jitter, fast motion, "
            "scene cut, new objects appearing, text, letters, watermark, logo, blurry, low quality, deformed")  # fmt: skip
MOTION = ("{subject}. The same 3D-rendered scene comes gently to life: slow, subtle, continuous motion of the atmosphere, "
          "light and any smoke, water or vehicles, and a slow, steady camera push-in. Everything keeps exactly the same "
          "design, colours and lighting as the first frame.")  # fmt: skip


def load(prompt_pairs: list[tuple[str, str]], low_ram: bool = True):
    """low_ram (default): the umT5 text encoder encodes every prompt of the job on the GPU and is deleted, then the Q8
    transformer and the VAE live on the GPU; nothing big waits in system RAM. Else: model CPU offload.
    Returns (pipe, {(prompt, negative): (embeds, neg_embeds)} or None)."""
    import gc

    import torch
    from diffusers import GGUFQuantizationConfig, WanImageToVideoPipeline, WanTransformer3DModel
    from diffusers.pipelines.wan import pipeline_wan_i2v
    from huggingface_hub import hf_hub_download, snapshot_download

    # the pipeline cleans prompts with ftfy (not installed); our prompts are already clean text written by the pipeline
    if not hasattr(pipeline_wan_i2v, "ftfy"):
        pipeline_wan_i2v.ftfy = types.SimpleNamespace(fix_text=lambda t: t)
    t0 = time.time()
    base = snapshot_download("Wan-AI/Wan2.2-TI2V-5B-Diffusers", revision=REV["Wan-AI/Wan2.2-TI2V-5B-Diffusers"], allow_patterns=[
        "model_index.json", "scheduler/*", "text_encoder/*", "tokenizer/*", "vae/*", "transformer/config.json"])  # fmt: skip
    gguf = hf_hub_download("QuantStack/Wan2.2-TI2V-5B-GGUF", GGUF, revision=REV["QuantStack/Wan2.2-TI2V-5B-GGUF"])

    def transformer():
        return WanTransformer3DModel.from_single_file(
            gguf, quantization_config=GGUFQuantizationConfig(compute_dtype=torch.bfloat16), config=base, subfolder="transformer",
            torch_dtype=torch.bfloat16,
        )  # fmt: skip

    if not low_ram:
        pipe = WanImageToVideoPipeline.from_pretrained(base, transformer=transformer(), image_encoder=None, image_processor=None,
                                                       torch_dtype=torch.bfloat16)  # fmt: skip
        pipe.vae.enable_tiling()
        pipe.enable_model_cpu_offload()
        print(f"wan 2.2 ti2v-5b loaded in {time.time() - t0:.0f}s (cpu offload)", flush=True)
        return pipe, None
    pipe = WanImageToVideoPipeline.from_pretrained(base, transformer=None, image_encoder=None, image_processor=None,
                                                   torch_dtype=torch.bfloat16)  # fmt: skip
    pipe.text_encoder.to("cuda")
    embeds = {}
    with torch.no_grad():
        for pos, neg in dict.fromkeys(prompt_pairs):
            pe, ne = pipe.encode_prompt(prompt=pos, negative_prompt=neg, do_classifier_free_guidance=True, device=torch.device("cuda"))
            embeds[(pos, neg)] = (pe, ne)
    te = pipe.text_encoder
    pipe.text_encoder = None
    del te
    gc.collect()
    torch.cuda.empty_cache()
    pipe.transformer = transformer().to("cuda")
    pipe.vae.to("cuda")
    pipe.vae.enable_tiling()
    gc.collect()
    print(f"wan 2.2 ti2v-5b loaded in {time.time() - t0:.0f}s (low RAM: {len(embeds)} prompt(s) encoded, text encoder freed; "
          f"expand_timesteps={pipe.config.expand_timesteps})", flush=True)  # fmt: skip
    return pipe, embeds


def write_mp4(frames, out: str, fps: int) -> None:
    """frames: list of PIL images -> H.264 MP4 via ffmpeg (on PATH)."""
    tmp = tempfile.mkdtemp(prefix="wan_")
    try:
        for i, f in enumerate(frames):
            f.save(os.path.join(tmp, f"f{i:04d}.png"))
        subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-framerate", str(fps), "-i", os.path.join(tmp, "f%04d.png"),
                        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "16", "-preset", "slow", out], check=True)  # fmt: skip
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main() -> int:
    import torch
    from PIL import Image, ImageOps

    job = json.loads(open(sys.argv[1], encoding="utf-8").read())
    if not torch.cuda.is_available():
        print("CUDA is not available in the qwen worker env", file=sys.stderr)
        return 3
    print(f"device: {torch.cuda.get_device_name(0)} (CUDA_VISIBLE_DEVICES={os.environ.get('CUDA_VISIBLE_DEVICES')})", flush=True)
    def prompt_of(item):
        return item["prompt"] if item.get("raw_prompt") else MOTION.format(subject=item["prompt"].strip().rstrip("."))

    pipe, embeds = load([(prompt_of(it), NEGATIVE) for it in job["items"]], low_ram=bool(job.get("low_ram", True)))
    w, h = int(job.get("width", 704)), int(job.get("height", 1280))
    steps, guidance = int(job.get("steps", 30)), float(job.get("guidance", 5.0))
    for item in job["items"]:
        t0 = time.time()
        ok = False
        try:
            img = ImageOps.fit(Image.open(item["image"]).convert("RGB"), (w, h), Image.LANCZOS)
            n = int(item.get("frames", 49))
            g = torch.Generator("cpu").manual_seed(int(item.get("seed", 0)))
            prompt = prompt_of(item)
            text = ({"prompt_embeds": embeds[(prompt, NEGATIVE)][0], "negative_prompt_embeds": embeds[(prompt, NEGATIVE)][1]} if embeds
                    else {"prompt": prompt, "negative_prompt": NEGATIVE})  # fmt: skip
            frames = pipe(image=img, height=h, width=w, num_frames=n, num_inference_steps=steps, guidance_scale=guidance, generator=g,
                          **text).frames[0]  # fmt: skip
            frames = [Image.fromarray((f * 255).clip(0, 255).astype("uint8")) if not isinstance(f, Image.Image) else f for f in frames]
            write_mp4(frames, item["out"], int(item.get("fps", 24)))
            ok = True
        except Exception as e:  # one bad clip must not stop the others
            print(f"{item['id']}: {type(e).__name__}: {e}", file=sys.stderr, flush=True)
        print(json.dumps({"id": item["id"], "ok": ok, "frames": int(item.get("frames", 49)), "seconds": round(time.time() - t0, 1)}), flush=True)
    print(f"peak VRAM {torch.cuda.max_memory_allocated() / 1e9:.1f} GB", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
