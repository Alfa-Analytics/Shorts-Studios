# Style LoRA (studio Phase E): waiting for training images

Put 20-40 images you own or have the rights to here (`assets/lora_training/images/`): finished paper-collage
pieces in the look you want (cut-out photos on textured paper, thin line art, muted palettes). Never frames from
other people's videos. Any size >= 1024 px on the short side; JPG or PNG. Optional: a `.txt` next to each image
with a one-line description.

## Which base model (evaluation, 2026-11-13)

| | FLUX.1 schnell (installed) | Qwen-Image |
|---|---|---|
| Licence | Apache-2.0 | Apache-2.0 |
| Download | none (already here, FP8) | ~41 GB BF16 / ~20 GB FP8 transformer + ~9-16 GB text encoder: over the 20 GB line |
| Trains on one 3090 | yes, FP8/quantised, ~1-2 h for 1500 steps | yes with FP8 + offload, ~3-5 h |
| Catch | schnell is step-distilled: a LoRA trained directly on it degrades it. Training needs the Apache-2.0 "schnell training adapter" (ostris) | slower to generate (~20-30 s/image vs ~12 s), new 20+ GB download |
| Fit for us | the cut-outs are photographic; the collage look comes from the compositor, so a light style LoRA (paper edge, print grain) is enough | stronger at learning a whole illustrated style |

Recommendation: FLUX.1 schnell + the schnell training adapter, trained with ostris/ai-toolkit (MIT). That is a new
tool, so it needs your OK before it is installed. Then: train (`rank 16, 1500 steps, lr 1e-4`), and A/B the same
5 assets with and without the LoRA on one short.
