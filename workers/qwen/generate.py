"""Image worker (studio S3) with Qwen-Image (Apache-2.0): prompt -> 3D render on a flat key colour -> chroma-key cut-out.

Runs in workers/qwen (no torchvision: Windows Smart App Control blocks torchvision's _C.pyd on this PC since
2026-11-13, so BiRefNet can't run). Same job format and output lines as workers/image/generate.py, so the pipeline
switches engines with studio.photo_model.

usage: python workers/qwen/generate.py <job.json>
job.json: {"items": [{"id", "prompt", "out", "seed", "key"?: "green"|"magenta", "width"?, "height"?, "erode"?: true, "min_alpha"?}],
           "min_alpha", "max_alpha", "min_px", "retries",
           "lightning"?: true, "steps"?: 8 (28 when lightning is false), "size"?: 1024}
Writes <out> (RGBA PNG, background keyed out, trimmed) and <out>.raw.png; prints {"id", "ok", "seed", "alpha", "px", "seconds"}.

Weights (pinned, see download.py): transformer city96/Qwen-Image-gguf qwen-image-Q6_K.gguf (GGUF, dequantised to
bf16 per layer on the GPU); text encoder, VAE, tokenizer, scheduler from Qwen/Qwen-Image. Default (job "low_ram": true):
prompts are encoded first and the text encoder is freed, then the transformer runs fully on the GPU (low system RAM).
"""

from __future__ import annotations

import json
import os
import sys
import time

REV = {"Qwen/Qwen-Image": "75e0b4be04f60ec59a75f475837eced720f823b6", "city96/Qwen-Image-gguf": "e77babc55af111419e1714a7a0a848b9cac25db7"}
GGUF = "qwen-image-Q6_K.gguf"
LOW_RAM_MIN_GB = 20.0  # the transformer (16.8 GB) + activations (+ Lightning LoRA ~0.9 GB) must fit: measured peak 17.8 GB with tiled decode

# Lightning (owner, 2026-11-14): a distilled LoRA that makes Qwen-Image sample in 8 steps with classifier-free guidance
# OFF (true_cfg_scale 1.0): ~7x fewer transformer passes than 28 steps x 2 (CFG). Apache-2.0, pinned revision, 0.85 GB.
# With CFG off the NEGATIVE prompt has no effect, so exclusions (text, logos, flags, people) are not enforced by the
# model in this mode; the storyboard rules and the S5 review still catch them. Job "lightning": false restores 28 steps + CFG.
LIGHTNING_REPO, LIGHTNING_REV = "lightx2v/Qwen-Image-Lightning", "d468c534b360e0754c6bf9e38ed49e1e09cd2e2a"
LIGHTNING_FILE = "Qwen-Image-Lightning-8steps-V2.0-bf16.safetensors"
LIGHTNING_STEPS, FULL_STEPS = 8, 28
FULL_CFG = 4.0
# scheduler the LoRA was distilled with (from the model card / ModelTC generate_with_diffusers.py): shift 3, exponential
LIGHTNING_SCHEDULER = {
    "base_image_seq_len": 256, "base_shift": 1.0986122886681098, "invert_sigmas": False, "max_image_seq_len": 8192,
    "max_shift": 1.0986122886681098, "num_train_timesteps": 1000, "shift": 1.0, "shift_terminal": None, "stochastic_sampling": False,
    "time_shift_type": "exponential", "use_beta_sigmas": False, "use_dynamic_shifting": True, "use_exponential_sigmas": False,
    "use_karras_sigmas": False,
}  # fmt: skip  (1.0986... = math.log(3))


def _lightning_scheduler():
    from diffusers import FlowMatchEulerDiscreteScheduler

    return FlowMatchEulerDiscreteScheduler.from_config(LIGHTNING_SCHEDULER)


def _apply_lightning(pipe) -> None:
    """Load the Lightning LoRA into the (GGUF-quantised) transformer: peft wraps the GGUF layers, the base stays quantised."""
    t0 = time.time()
    pipe.load_lora_weights(LIGHTNING_REPO, weight_name=LIGHTNING_FILE, revision=LIGHTNING_REV, adapter_name="lightning")
    print(f"lightning LoRA loaded in {time.time() - t0:.0f}s ({LIGHTNING_FILE})", flush=True)
KEYS = {"green": (0, 177, 64), "magenta": (255, 0, 255)}
NEGATIVE_PLATE = ("text, letters, numbers, watermark, logo, sign, flag, emblem, insignia, face, close-up face, blurry, low quality, "
                  "deformed, extra limbs, cartoon, illustration, oversaturated")  # fmt: skip
NEGATIVE = ("text, letters, numbers, watermark, logo, label, signature, face, blurry, low quality, deformed, extra limbs, "
            "background scenery, shadow on background, gradient background, floor, horizon")  # fmt: skip


def _paths():
    from huggingface_hub import hf_hub_download, snapshot_download

    base = snapshot_download("Qwen/Qwen-Image", revision=REV["Qwen/Qwen-Image"], allow_patterns=[
        "model_index.json", "scheduler/*", "text_encoder/*", "tokenizer/*", "vae/*", "transformer/config.json"])  # fmt: skip
    return base, hf_hub_download("city96/Qwen-Image-gguf", GGUF, revision=REV["city96/Qwen-Image-gguf"])


def _gguf_to_gpu(path, return_tensors=False):
    """diffusers' GGUF reader with one change: each tensor goes to the GPU as soon as it is read. The stock reader
    copies the whole 16.8 GB file into system RAM (on top of the file mapping) first: OWNER 2026-12-11, that touched
    90% RAM for a few seconds; with this the load peaked at ~64%."""
    import gguf as gg
    import torch
    from diffusers.quantizers.gguf.utils import SUPPORTED_GGUF_QUANT_TYPES, GGUFParameter

    reader = gg.GGUFReader(path)
    out = {}
    for t in reader.tensors:
        q = t.tensor_type
        quant = q not in (gg.GGMLQuantizationType.F32, gg.GGMLQuantizationType.F16)
        if quant and q not in SUPPORTED_GGUF_QUANT_TYPES:
            raise ValueError(f"{t.name} has an unsupported quantization type {q}")
        w = torch.from_numpy(t.data.copy()).to("cuda")
        out[t.name] = GGUFParameter(w, quant_type=q) if quant else w
    del reader
    return out


def _transformer(base: str, gguf: str, device: str | None = None):
    """device "cuda": the transformer is built straight on the GPU from tensors sent there one by one (low RAM)."""
    import torch
    from diffusers import GGUFQuantizationConfig, QwenImageTransformer2DModel
    from diffusers.models import model_loading_utils

    stock = model_loading_utils.load_gguf_checkpoint
    if device == "cuda":
        model_loading_utils.load_gguf_checkpoint = _gguf_to_gpu
    try:
        return QwenImageTransformer2DModel.from_single_file(
            gguf, quantization_config=GGUFQuantizationConfig(compute_dtype=torch.bfloat16), config=base, subfolder="transformer",
            torch_dtype=torch.bfloat16, **({"device": device} if device else {}),
        )  # fmt: skip
    finally:
        model_loading_utils.load_gguf_checkpoint = stock


def load(lightning: bool = True):
    """Model CPU offload: every part waits in system RAM (~73 GB reserved on Windows). Kept for low-VRAM GPUs."""
    import torch
    from diffusers import QwenImagePipeline

    t0 = time.time()
    base, gguf = _paths()
    extra = {"scheduler": _lightning_scheduler()} if lightning else {}
    pipe = QwenImagePipeline.from_pretrained(base, transformer=_transformer(base, gguf), torch_dtype=torch.bfloat16, **extra)
    if lightning:
        _apply_lightning(pipe)  # before offload hooks are installed
    pipe.enable_model_cpu_offload()
    print(f"qwen-image loaded in {time.time() - t0:.0f}s (cpu offload)", flush=True)
    return pipe, None


def load_low_ram(prompt_pairs: list[tuple[str, str | None]], lightning: bool = True):
    """Low system RAM (default): the text encoder encodes every prompt of the job on the GPU and is then deleted; the
    quantised transformer and the VAE then live entirely on the GPU (~17 GB + activations). Nothing waits in RAM, so
    the worker no longer takes ~73 GB of system memory (2026-11-14: RAM at 93%, commit 117/120 GB).
    Returns (pipe, {(prompt, negative): (embeds, mask, neg_embeds, neg_mask)})."""
    import gc

    import torch
    from diffusers import QwenImagePipeline

    t0 = time.time()
    base, gguf = _paths()
    extra = {"scheduler": _lightning_scheduler()} if lightning else {}
    pipe = QwenImagePipeline.from_pretrained(base, transformer=None, torch_dtype=torch.bfloat16, **extra)
    pipe.text_encoder.to("cuda")
    embeds = {}
    with torch.no_grad():
        for pos, neg in dict.fromkeys(prompt_pairs):
            pe, pm = pipe.encode_prompt(prompt=pos, device="cuda")
            if neg is None:  # Lightning: CFG is off, the negative prompt is never used, so it is not encoded
                embeds[(pos, neg)] = (pe, pm, None, None)
                continue
            ne, nm = pipe.encode_prompt(prompt=neg, device="cuda")
            embeds[(pos, neg)] = (pe, pm, ne, nm)
    te = pipe.text_encoder
    pipe.text_encoder = None
    del te
    gc.collect()
    torch.cuda.empty_cache()
    t1 = time.time()
    pipe.transformer = _transformer(base, gguf, device="cuda")
    if lightning:
        _apply_lightning(pipe)
    pipe.vae.to("cuda")
    pipe.vae.enable_tiling()  # the final decode was the 23.7 GB peak; tiles keep it well under 24 GB
    gc.collect()
    print(f"qwen-image loaded in {time.time() - t0:.0f}s (low RAM: {len(embeds)} prompt(s) encoded, text encoder freed, "
          f"transformer on the GPU in {time.time() - t1:.0f}s)", flush=True)  # fmt: skip
    return pipe, embeds


def _gen(pipe, embeds, prompt: str, negative: str | None, cfg: float = FULL_CFG, **kw):
    """One picture. negative None (Lightning): true_cfg_scale is locked to 1.0 and no negative is passed, so the
    pipeline runs ONE transformer pass per step instead of two."""
    if negative is None:  # Lightning: guidance locked to 1.0, no negative at all
        if embeds is None:
            return pipe(prompt=prompt, true_cfg_scale=1.0, **kw).images[0]
        pe, pm, _, _ = embeds[(prompt, None)]
        return pipe(prompt_embeds=pe, prompt_embeds_mask=pm, true_cfg_scale=1.0, **kw).images[0]
    if embeds is None:  # full model: 28 steps, true CFG with the negative prompt
        return pipe(prompt=prompt, negative_prompt=negative, true_cfg_scale=cfg, **kw).images[0]
    pe, pm, ne, nm = embeds[(prompt, negative)]
    return pipe(prompt_embeds=pe, prompt_embeds_mask=pm, negative_prompt_embeds=ne, negative_prompt_embeds_mask=nm,
                true_cfg_scale=cfg, **kw).images[0]  # fmt: skip


def key_out(img, key_name: str, erode: bool = True, protect: list[str] | None = None):
    """Chroma key: alpha from the distance to the background colour (measured on the border), soft edge, colour spill
    removed. Returns (rgba, alpha coverage). erode=False keeps thin lines (line-art drawings) whole. `protect` = the
    drawing's palette: a pixel clearly nearer one of those colours than the key stays opaque (a dark teal next to a
    green key is not background)."""
    import numpy as np
    from PIL import Image, ImageFilter

    a = np.asarray(img.convert("RGB"), dtype=np.float32)
    h, w, _ = a.shape
    border = np.concatenate([a[:6].reshape(-1, 3), a[-6:].reshape(-1, 3), a[:, :6].reshape(-1, 3), a[:, -6:].reshape(-1, 3)])
    bg = np.median(border, axis=0)
    ref = np.array(KEYS[key_name], dtype=np.float32)
    if np.linalg.norm(bg - ref) > 120:  # the model ignored the key colour: key out whatever the border is
        ref = bg
    d = np.linalg.norm(a - ref[None, None, :], axis=-1)
    alpha = np.clip((d - 60) / 70, 0, 1)
    if protect:
        pal = np.array([[int(h[i : i + 2], 16) for i in (1, 3, 5)] for h in protect], dtype=np.float32)
        dp = np.full(d.shape, np.inf, dtype=np.float32)
        for c in pal:
            dp = np.minimum(dp, np.linalg.norm(a - c[None, None, :], axis=-1))
        alpha = np.maximum(alpha, np.clip((d - dp - 20) / 50, 0, 1))
    m = Image.fromarray((alpha * 255).astype(np.uint8))
    m = (m.filter(ImageFilter.MinFilter(3)) if erode else m).filter(ImageFilter.GaussianBlur(0.8 if erode else 0.5))
    alpha = np.asarray(m, dtype=np.float32) / 255
    # spill: where the key colour bleeds into the edge, pull that channel back to the others
    if key_name == "green":
        a[..., 1] = np.where(a[..., 1] > np.maximum(a[..., 0], a[..., 2]), np.maximum(a[..., 0], a[..., 2]) * 0.6 + a[..., 1] * 0.4, a[..., 1])
    else:
        lim = a[..., 1] * 1.05 + 10
        a[..., 0] = np.minimum(a[..., 0], np.maximum(lim, a[..., 0] * (1 - (1 - alpha) * 0.8)))
        a[..., 2] = np.minimum(a[..., 2], np.maximum(lim, a[..., 2] * (1 - (1 - alpha) * 0.8)))
    rgba = np.concatenate([np.clip(a, 0, 255), alpha[..., None] * 255], axis=-1).astype(np.uint8)
    return Image.fromarray(rgba, "RGBA"), float((alpha > 0.5).mean())


def trim(rgba, pad: int = 12):
    box = rgba.getchannel("A").point(lambda v: 255 if v > 20 else 0).getbbox()
    if not box:
        return rgba
    l, t, r, b = box
    return rgba.crop((max(0, l - pad), max(0, t - pad), min(rgba.width, r + pad), min(rgba.height, b + pad)))


def main() -> int:
    import torch

    job = json.loads(open(sys.argv[1], encoding="utf-8").read())
    if not torch.cuda.is_available():
        print("CUDA is not available in the qwen worker env", file=sys.stderr)
        return 3
    print(f"device: {torch.cuda.get_device_name(0)} (CUDA_VISIBLE_DEVICES={os.environ.get('CUDA_VISIBLE_DEVICES')})", flush=True)
    lightning = bool(job.get("lightning", True))

    def neg_of(item):
        if lightning:  # CFG off: the negative prompt is bypassed (never encoded, never passed)
            return None
        return (item.get("negative") or NEGATIVE_PLATE) if item.get("plate") else NEGATIVE

    if lightning:
        print(f"lightning: {LIGHTNING_STEPS} steps, true_cfg_scale 1.0, negative prompts ignored", flush=True)
    free_gb = torch.cuda.mem_get_info()[0] / 1e9
    if job.get("low_ram", True) and free_gb >= LOW_RAM_MIN_GB:
        pipe, embeds = load_low_ram([(it["prompt"], neg_of(it)) for it in job["items"]], lightning=lightning)
    else:  # a GPU shared with another program: keep the parts in system RAM instead
        print(f"GPU has {free_gb:.1f} GB free (< {LOW_RAM_MIN_GB} GB): using CPU offload", flush=True)
        pipe, embeds = load(lightning=lightning)
    lo, hi, retries = job.get("min_alpha", 0.03), job.get("max_alpha", 0.95), job.get("retries", 2)
    steps = int(job.get("steps", LIGHTNING_STEPS if lightning else FULL_STEPS))
    size = int(job.get("size", 1024))
    for item in job["items"]:
        t0 = time.time()
        seed, ok, alpha, best, cut = int(item.get("seed", 0)), False, 0.0, None, None
        key = item.get("key", "green")
        if item.get("plate"):  # a full-screen scene photo: no key, no cut-out
            g = torch.Generator("cpu").manual_seed(seed)
            img = _gen(pipe, embeds, item["prompt"], neg_of(item), num_inference_steps=steps, width=int(item.get("width", 928)),
                       height=int(item.get("height", 1664)), generator=g)  # fmt: skip
            img.save(item["out"] + ".raw.png")
            img.save(item["out"])
            print(json.dumps({"id": item["id"], "ok": True, "fallback": False, "seed": seed, "from_base": False, "alpha": 1.0,
                              "px": max(img.size), "seconds": round(time.time() - t0, 1)}), flush=True)  # fmt: skip
            continue
        lo_i = float(item.get("min_alpha", lo))  # line art covers little of the image
        for attempt in range(retries + 1):
            g = torch.Generator("cpu").manual_seed(seed)
            img = _gen(pipe, embeds, item["prompt"], neg_of(item), num_inference_steps=steps, width=int(item.get("width", size)),
                       height=int(item.get("height", size)), generator=g)  # fmt: skip
            rgba, alpha = key_out(img, key, erode=bool(item.get("erode", True)), protect=item.get("protect"))
            cut = trim(rgba)
            big = max(cut.size) >= job.get("min_px", 560)
            if lo_i <= alpha <= hi and big:
                img.save(item["out"] + ".raw.png")
                cut.save(item["out"])
                ok = True
                break
            if min(0.015, lo_i) <= alpha <= hi and max(cut.size) >= 280 and (best is None or max(cut.size) > best[0]):
                best = (max(cut.size), cut, alpha, seed, img)
            why = f"alpha coverage {alpha:.1%}" if not lo_i <= alpha <= hi else f"object only {max(cut.size)} px"
            print(f"{item['id']}: {why}; retrying with a new seed", flush=True)
            seed += 1000
        fallback = False
        if not ok and best:
            _, cut, alpha, seed, raw = best
            raw.save(item["out"] + ".raw.png")
            cut.save(item["out"])
            ok = fallback = True
        print(json.dumps({"id": item["id"], "ok": ok, "fallback": fallback, "seed": seed, "from_base": False, "alpha": round(alpha, 3),
                          "px": max(cut.size) if ok and cut else 0, "seconds": round(time.time() - t0, 1)}), flush=True)  # fmt: skip
    print(f"peak VRAM {torch.cuda.max_memory_allocated() / 1e9:.1f} GB", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
