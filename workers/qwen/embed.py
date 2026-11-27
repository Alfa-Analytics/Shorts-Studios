"""CLIP embeddings for the asset library search (studio S3).

usage: python workers/image/embed.py <job.json>
job.json: {"texts": ["..."], "images": ["path.png", ...], "out": "result.json"}
Writes {"texts": [[...768 floats...]], "images": [[...]]}, L2-normalised, so a dot product is the cosine similarity.

Model: openai/clip-vit-large-patch14 (MIT, ~1.7 GB, pinned revision). Runs on the GPU in CUDA_VISIBLE_DEVICES if one is
visible (about 1 GB), else on the CPU. Transparent PNGs are flattened onto mid grey first, so the cut-out's shape and
material decide the match, not its empty background.
"""

from __future__ import annotations

import json
import sys

CLIP = "openai/clip-vit-large-patch14"
REV = "32bd64288804d66eefd0ccbe215aa642df71cc41"


def main() -> int:
    import torch
    from PIL import Image
    from transformers import CLIPModel, CLIPProcessor

    job = json.loads(open(sys.argv[1], encoding="utf-8").read())
    dev = "cuda" if torch.cuda.is_available() else "cpu"
    model = CLIPModel.from_pretrained(CLIP, revision=REV, use_safetensors=True, torch_dtype=torch.float16 if dev == "cuda" else torch.float32)
    model = model.to(dev).eval()
    proc = CLIPProcessor.from_pretrained(CLIP, revision=REV)
    out: dict[str, list] = {"texts": [], "images": []}
    with torch.no_grad():
        texts = job.get("texts", [])
        for i in range(0, len(texts), 32):
            t = proc(text=texts[i : i + 32], return_tensors="pt", padding=True, truncation=True, max_length=77).to(dev)
            e = model.get_text_features(**t)
            e = getattr(e, "pooler_output", e)
            out["texts"] += torch.nn.functional.normalize(e.float(), dim=-1).cpu().tolist()
        paths = job.get("images", [])
        for i in range(0, len(paths), 16):
            ims = []
            for p in paths[i : i + 16]:
                im = Image.open(p).convert("RGBA")
                flat = Image.new("RGBA", im.size, (128, 128, 128, 255))
                flat.alpha_composite(im)
                ims.append(flat.convert("RGB"))
            x = proc(images=ims, return_tensors="pt").to(dev)
            x["pixel_values"] = x["pixel_values"].to(model.dtype)
            e = model.get_image_features(**x)
            e = getattr(e, "pooler_output", e)
            out["images"] += torch.nn.functional.normalize(e.float(), dim=-1).cpu().tolist()
    with open(job["out"], "w", encoding="utf-8") as f:
        json.dump(out, f)
    print(json.dumps({"ok": True, "texts": len(out["texts"]), "images": len(out["images"]), "device": dev}), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
