"""Download (or verify) exactly the files the image worker needs, at pinned revisions. ~17.6 GB."""
import time

from huggingface_hub import hf_hub_download, snapshot_download

from generate import FLUX, REV

t0 = time.time()
snapshot_download(FLUX, revision=REV[FLUX], allow_patterns=[
    "model_index.json", "scheduler/*", "tokenizer/*", "tokenizer_2/*", "text_encoder/*", "text_encoder_2/config.json",
    "transformer/config.json", "vae/*"])
print("flux small parts ok", flush=True)
hf_hub_download("ZhengPeng7/BiRefNet", "model.safetensors", revision=REV["ZhengPeng7/BiRefNet"])
snapshot_download("ZhengPeng7/BiRefNet", revision=REV["ZhengPeng7/BiRefNet"], allow_patterns=["*.py", "*.json"])
print("birefnet ok", flush=True)
hf_hub_download("comfyanonymous/flux_text_encoders", "t5xxl_fp8_e4m3fn.safetensors", revision=REV["comfyanonymous/flux_text_encoders"])
print("t5 fp8 ok", flush=True)
hf_hub_download("Kijai/flux-fp8", "flux1-schnell-fp8-e4m3fn.safetensors", revision=REV["Kijai/flux-fp8"])
print(f"transformer fp8 ok; all done in {time.time() - t0:.0f}s", flush=True)
