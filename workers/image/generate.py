"""Image worker (studio S3): FLUX.1 schnell -> BiRefNet cut-out -> transparent PNG, one element at a time.

Runs in workers/image on the GPU set by CUDA_VISIBLE_DEVICES. Models load once per job file.

usage: python workers/image/generate.py <job.json>
job.json: {"items": [{"id", "prompt", "prompt_clip"?, "out", "seed", "width"?, "height"?, "init"?, "strength"?}],
           "min_alpha": 0.05, "max_alpha": 0.95, "min_px": 640, "retries": 2}
An item with "init" (the base variant's raw image) is a VARIANT of a recurring object: it is made with FLUX img2img
from that image (strength 0.5-0.8), so the same object keeps its shape, material and colour across scenes.
Writes <out> (RGBA PNG, background removed) and <out>.raw.png (the generated image), and prints one JSON line
per item: {"id", "ok", "seed", "alpha", "seconds"}.

Weights (FP8 for 24 GB cards, all Apache-2.0 / MIT, pinned revisions):
  transformer  Kijai/flux-fp8  flux1-schnell-fp8-e4m3fn.safetensors   (FLUX.1 schnell, FP8)
  text enc 2   comfyanonymous/flux_text_encoders  t5xxl_fp8_e4m3fn.safetensors  (T5-XXL, FP8)
  configs, CLIP-L, VAE, tokenizers   black-forest-labs/FLUX.1-schnell
  cut-out      ZhengPeng7/BiRefNet (MIT)
The transformer stays FP8 in VRAM (layerwise casting, computes in bf16); components are moved to the GPU only
while they run (model CPU offload), so it fits next to other users of a 24 GB card.
"""

from __future__ import annotations

import json
import os
import sys
import time

REV = {
    "black-forest-labs/FLUX.1-schnell": "741f7c3ce8b383c54771c7003378a50191e9efe9",
    "Kijai/flux-fp8": "2ef6f85f9f4b94634f995ba0bfa84fd3ab865c1d",
    "comfyanonymous/flux_text_encoders": "6af2a98e3f615bdfa612fbd85da93d1ed5f69ef5",
    "ZhengPeng7/BiRefNet": "e2bf8e4460fc8fa32bba5ea4d94b3233d367b0e4",
}
FLUX = "black-forest-labs/FLUX.1-schnell"


def load_flux():
    import torch
    from diffusers import FluxPipeline, FluxTransformer2DModel
    from huggingface_hub import hf_hub_download
    from safetensors.torch import load_file
    from transformers import T5EncoderModel, T5Config

    t0 = time.time()
    tpath = hf_hub_download("Kijai/flux-fp8", "flux1-schnell-fp8-e4m3fn.safetensors", revision=REV["Kijai/flux-fp8"])
    transformer = FluxTransformer2DModel.from_single_file(
        tpath, config=FLUX, subfolder="transformer", revision=REV[FLUX], torch_dtype=torch.bfloat16
    )
    transformer.enable_layerwise_casting(storage_dtype=torch.float8_e4m3fn, compute_dtype=torch.bfloat16)

    epath = hf_hub_download("comfyanonymous/flux_text_encoders", "t5xxl_fp8_e4m3fn.safetensors", revision=REV["comfyanonymous/flux_text_encoders"])
    cfg_path = hf_hub_download(FLUX, "text_encoder_2/config.json", revision=REV[FLUX])
    t5 = T5EncoderModel(T5Config.from_json_file(cfg_path))
    sd = {k: v.to(torch.bfloat16) for k, v in load_file(epath).items()}
    if "encoder.embed_tokens.weight" not in sd and "shared.weight" in sd:
        sd["encoder.embed_tokens.weight"] = sd["shared.weight"]
    missing, unexpected = t5.load_state_dict(sd, strict=False)
    missing = [m for m in missing if "embed_tokens" not in m]
    if missing:
        raise RuntimeError(f"T5 weights missing keys: {missing[:5]}")
    t5 = t5.to(torch.bfloat16).eval()

    pipe = FluxPipeline.from_pretrained(FLUX, revision=REV[FLUX], transformer=transformer, text_encoder_2=t5, torch_dtype=torch.bfloat16)
    pipe.enable_model_cpu_offload()
    print(f"flux loaded in {time.time() - t0:.0f}s (unexpected T5 keys ignored: {len(unexpected)})", flush=True)
    return pipe


def from_image(pipe, path: str, strength: float, generator):
    """Flow-matching img2img inside the text-to-image pipeline: the base image's latents mixed with noise at sigma =
    strength, so the 4-step schedule starts part-way and keeps the object's shape, material and colour."""
    import torch
    from PIL import Image

    img = pipe.image_processor.preprocess(Image.open(path).convert("RGB").resize((1024, 1024)), height=1024, width=1024)
    pipe.vae.to("cuda")
    with torch.no_grad():
        lat = pipe.vae.encode(img.to("cuda", torch.bfloat16)).latent_dist.sample(generator=None)
    pipe.vae.to("cpu")
    lat = (lat - pipe.vae.config.shift_factor) * pipe.vae.config.scaling_factor
    noise = torch.randn(lat.shape, generator=generator, dtype=torch.float32).to("cuda", torch.bfloat16)
    mixed = (1 - strength) * lat + strength * noise
    b, c, h, w = mixed.shape
    return pipe._pack_latents(mixed, b, c, h, w)


def load_birefnet():
    import torch
    from transformers import AutoModelForImageSegmentation

    m = AutoModelForImageSegmentation.from_pretrained("ZhengPeng7/BiRefNet", revision=REV["ZhengPeng7/BiRefNet"], trust_remote_code=True)
    return m.to("cuda").eval().half()


def cut_out(birefnet, img):
    """RGBA image with BiRefNet's foreground mask as alpha; returns (rgba, alpha coverage 0-1)."""
    import numpy as np
    import torch
    from PIL import Image
    from torchvision import transforms

    tf = transforms.Compose([transforms.Resize((1024, 1024)), transforms.ToTensor(),
                             transforms.Normalize([0.485, 0.456, 0.406], [0.229, 0.224, 0.225])])  # fmt: skip
    x = tf(img.convert("RGB")).unsqueeze(0).to("cuda").half()
    with torch.no_grad():
        pred = birefnet(x)[-1].sigmoid().cpu()[0].squeeze().float()
    mask = transforms.ToPILImage()(pred).resize(img.size, Image.BILINEAR)
    rgba = img.convert("RGBA")
    rgba.putalpha(mask)
    a = np.asarray(mask, dtype=np.float32) / 255.0
    return rgba, float((a > 0.5).mean())


def trim(rgba, pad: int = 24):
    """Crop to the object's alpha bounding box (plus padding) so layouts can size it."""
    box = rgba.getchannel("A").point(lambda v: 255 if v > 20 else 0).getbbox()
    if not box:
        return rgba
    l, t, r, b = box
    return rgba.crop((max(0, l - pad), max(0, t - pad), min(rgba.width, r + pad), min(rgba.height, b + pad)))


def main() -> int:
    import torch

    job = json.loads(open(sys.argv[1], encoding="utf-8").read())
    if not torch.cuda.is_available():
        print("CUDA is not available in the image worker env", file=sys.stderr)
        return 3
    print(f"device: {torch.cuda.get_device_name(0)} (CUDA_VISIBLE_DEVICES={os.environ.get('CUDA_VISIBLE_DEVICES')})", flush=True)
    pipe = load_flux()
    birefnet = load_birefnet()
    lo, hi, retries = job.get("min_alpha", 0.05), job.get("max_alpha", 0.95), job.get("retries", 2)
    for item in job["items"]:
        t0 = time.time()
        seed = int(item.get("seed", 0))
        ok, alpha = False, 0.0
        best = None  # (px, cut, alpha, seed): kept if no attempt passes every check (a small object beats a placeholder)
        for attempt in range(retries + 1):
            g = torch.Generator("cpu").manual_seed(seed)
            common = dict(prompt=item.get("prompt_clip", item["prompt"]), prompt_2=item["prompt"], guidance_scale=0.0,
                          max_sequence_length=256, generator=g)  # fmt: skip
            init = item.get("init")
            if init and os.path.exists(init):
                st = float(item.get("strength", 0.65))
                img = pipe(num_inference_steps=4, width=1024, height=1024, latents=from_image(pipe, init, st, g),
                           sigmas=[st * (1 - k / 4) for k in range(4)], **common).images[0]  # fmt: skip
            else:
                img = pipe(num_inference_steps=4, width=item.get("width", 1024), height=item.get("height", 1024), **common).images[0]
            img.save(item["out"] + ".raw.png")
            rgba, alpha = cut_out(birefnet, img)
            cut = trim(rgba, pad=12)
            big = max(cut.size) >= job.get("min_px", 640)  # HD: the object itself must be large, not a speck in the frame
            if lo <= alpha <= hi and big:
                cut.save(item["out"])
                ok = True
                break
            if 0.015 <= alpha <= hi and max(cut.size) >= 280 and (best is None or max(cut.size) > best[0]):
                best = (max(cut.size), cut, alpha, seed, img)
            why = f"alpha coverage {alpha:.1%}" if not lo <= alpha <= hi else f"object only {max(cut.size)} px"
            print(f"{item['id']}: {why}; retrying with a new seed", flush=True)
            seed += 1000
        fallback = False
        if not ok and best:
            _, cut, alpha, seed, raw = best
            cut.save(item["out"])
            raw.save(item["out"] + ".raw.png")
            ok = fallback = True
            print(f"{item['id']}: keeping the best attempt ({max(cut.size)} px, alpha {alpha:.1%})", flush=True)
        print(json.dumps({"id": item["id"], "ok": ok, "fallback": fallback, "seed": seed, "from_base": bool(item.get("init")), "alpha": round(alpha, 3), "px": max(cut.size) if ok else 0, "seconds": round(time.time() - t0, 1)}), flush=True)
    print(f"peak VRAM {torch.cuda.max_memory_allocated() / 1e9:.1f} GB", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
