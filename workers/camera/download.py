"""Downloads the Robust Video Matting model (TorchScript, MobileNetV3, fp32) once into models/ and checks its sha256.
GPL-3.0 (PeterL1n/RobustVideoMatting v1.0.0, 2021-09-17), used on this PC only. TorchScript, so no torchvision."""

import hashlib
import sys
import urllib.request
from pathlib import Path

URL = "https://github.com/PeterL1n/RobustVideoMatting/releases/download/v1.0.0/rvm_mobilenetv3_fp32.torchscript"
OUT = Path(__file__).parent / "models" / "rvm_mobilenetv3_fp32.torchscript"
SHA256 = "f01e0c9338b9a6a31b881ea6d4360d70c1e549701b3792e14c9ed88d6196c5a1"

if not OUT.exists():
    OUT.parent.mkdir(exist_ok=True)
    tmp = OUT.with_suffix(".part")
    urllib.request.urlretrieve(URL, tmp)
    tmp.replace(OUT)
got = hashlib.sha256(OUT.read_bytes()).hexdigest()
if SHA256 and got != SHA256:
    OUT.unlink()
    sys.exit(f"sha256 mismatch: {got}")
print("rvm ok", OUT.stat().st_size // 1024, "KB", got)
