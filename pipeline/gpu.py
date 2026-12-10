"""GPU helpers: free-VRAM checks and running a GPU worker as a subprocess.

The GPUs on this PC are shared with LM Studio / llama-server, so every GPU stage checks
free memory first and refuses to start (GPU_UNAVAILABLE) instead of crashing mid-run.
Workers run in their own venvs (workers/asr, workers/tts) pinned to one GPU via
CUDA_VISIBLE_DEVICES.
"""

from __future__ import annotations

import logging
import os
import subprocess
import threading
from collections import deque

from pipeline import ROOT
from pipeline.errors import ErrorCode, PipelineError
from pipeline.tools import find_exe, worker_python

# Lines from torch/pyannote/etc. that are noise in the run log (kept at DEBUG).
_NOISE = (
    "warning", "warn(", "tf32", "allow_tf32", ">>> ", "it can be re-enabled", "see https://", "xet storage", "std = ",
    # pyannote probes torchcodec at import; we hand it decoded audio, so its missing-FFmpeg traceback is harmless
    "torchcodec", "ffmpeg version", "traceback", "lightning automatically upgraded", "hf_xet",
    "it/s]", "s/it]",  # tqdm progress bars (Chatterbox sampling)
    "pad_token_id",  # Qwen3-TTS: "Setting `pad_token_id` to `eos_token_id`" once per sentence
)  # fmt: skip


def free_vram_gb(index: int) -> float | None:
    """Free memory on GPU `index` in GB, or None if nvidia-smi is unavailable."""
    smi = find_exe("nvidia-smi")
    if not smi:
        return None
    out = subprocess.run(
        [smi, f"--id={index}", "--query-gpu=memory.free", "--format=csv,noheader,nounits"],
        capture_output=True, text=True, timeout=30,
    )  # fmt: skip
    if out.returncode != 0:
        return None
    return int(out.stdout.strip().splitlines()[0]) / 1024


PICTURE_WORKERS = {"qwen": "Qwen-Image", "image": "FLUX"}


def _local_cfg():
    try:
        from pipeline.config import LocalCfg

        return LocalCfg()
    except Exception:  # noqa: BLE001
        return None


def require_vram(index: int, need_gb: float, *, stage: str, log: logging.Logger) -> None:
    from pipeline import lmturn

    lmturn.make_room(_local_cfg(), stage, log)  # OWNER 2026-12-07: a local model the app loaded makes room first
    free = free_vram_gb(index)
    if free is None:
        raise PipelineError(ErrorCode.GPU_UNAVAILABLE, "nvidia-smi failed or is missing", stage=stage)
    log.info("GPU %d: %.1f GB free (need %.1f GB)", index, free, need_gb)
    if free < need_gb:
        raise PipelineError(
            ErrorCode.GPU_UNAVAILABLE,
            f"GPU {index} has {free:.1f} GB free, need {need_gb:.1f} GB. Something else is using it "
            "(LM Studio / llama-server?). Free it up, or change gpus.* in config.yaml.",
            stage=stage,
        )


def run_worker(worker: str, script: str, args: list[str], *, gpu: int, stage: str, log: logging.Logger, timeout_s: int,
               extra_env: dict[str, str] | None = None) -> list[str]:  # fmt: skip
    """OWNER 2026-12-07: never at the same time as a local LM Studio model (pipeline/lmturn.py): the worker waits until
    the model's work is done, the model the app loaded is unloaded, and no model call runs or loads while it works."""
    from pipeline import lmturn

    # the picture workers (Qwen-Image, FLUX) never start while ANY LM Studio model is loaded: an error instead
    with lmturn.gpu_turn(_local_cfg(), f"{PICTURE_WORKERS.get(worker, worker)} ({stage})", log, strict=worker in PICTURE_WORKERS):
        return _run_worker(worker, script, args, gpu=gpu, stage=stage, log=log, timeout_s=timeout_s, extra_env=extra_env)


def _run_worker(
    worker: str,
    script: str,
    args: list[str],
    *,
    gpu: int,
    stage: str,
    log: logging.Logger,
    timeout_s: int,
    extra_env: dict[str, str] | None = None,
) -> list[str]:
    """Run workers/<worker>/<script> in that worker's venv; stream its output into the log.

    Returns the output lines. Raises STAGE_FAILED (with the last lines) or TIMEOUT.
    """
    py = worker_python(worker)
    if not py.exists():
        raise PipelineError(ErrorCode.CONFIG_ERROR, f"worker env missing: uv sync --project workers/{worker}", stage=stage)
    env = {
        **os.environ,
        "CUDA_VISIBLE_DEVICES": str(gpu),
        "PYTHONUNBUFFERED": "1",
        "PYTHONIOENCODING": "utf-8",
        "HF_HUB_DISABLE_TELEMETRY": "1",
        **(extra_env or {}),
    }
    cmd = [str(py), str(ROOT / "workers" / worker / script), *args]
    log.info("worker %s on GPU %d: %s %s", worker, gpu, script, " ".join(args))
    proc = subprocess.Popen(
        cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8",
        errors="replace", env=env, cwd=str(ROOT),
    )  # fmt: skip
    timed_out = threading.Event()

    def _kill() -> None:
        timed_out.set()
        proc.kill()

    timer = threading.Timer(timeout_s, _kill)
    timer.start()
    lines: list[str] = []
    tail: deque[str] = deque(maxlen=20)
    try:
        assert proc.stdout is not None
        for raw in proc.stdout:
            line = raw.rstrip()
            if not line:
                continue
            lines.append(line)
            tail.append(line)
            noisy = any(n in line.lower() for n in _NOISE)
            log.log(logging.DEBUG if noisy else logging.INFO, "%s: %s", worker, line)
        proc.wait()
    finally:
        timer.cancel()
    if timed_out.is_set():
        raise PipelineError(ErrorCode.TIMEOUT, f"worker {worker}/{script} took longer than {timeout_s}s", stage=stage)
    if proc.returncode != 0:
        raise PipelineError(
            ErrorCode.STAGE_FAILED,
            f"worker {worker}/{script} exited with {proc.returncode}:\n" + "\n".join(tail),
            stage=stage,
        )
    return lines
