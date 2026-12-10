"""Turns on the GPUs between a local LM Studio model and the GPU workers (OWNER 2026-12-07).

The owner: picking an LM Studio model in the Models tab (e.g. qwen/qwen4-35b-a3b) "should turn it on", and "when qwen is
using don't use qwen image; after the work of qwen4 is done you can use qwen image, don't run them at the same time".
Qwen4 35B-A3B needs ~37 GB at 64K context, i.e. BOTH 24 GB cards, so it also can't share with the voice (Qwen3-TTS),
the transcription / word-timing (faster-whisper) or the picture workers (Qwen-Image, FLUX). So:

* a local-model call (`llm_turn`) waits while any GPU worker runs, then loads the model if it is not loaded
  (`lms load`, with an idle TTL as a safety net) and remembers that WE loaded it;
* a GPU worker (`gpu_turn`, and `make_room` before its free-VRAM check) waits until no local-model call is running and
  the last one ended `idle_grace_s` ago (so a run of calls, e.g. the drawings, finishes first), then unloads the
  models WE loaded; a model the owner loaded by hand is never unloaded;
* when the process ends, the models it loaded are unloaded (atexit; the TTL covers a killed process).

The state is shared by every process of this app (the job subprocess, the app server) through
runs_app/lmstudio_turn.json, guarded by a lock file; entries of dead processes are dropped.
"""

from __future__ import annotations

import atexit
import contextlib
import ctypes
import json
import logging
import os
import shutil
import subprocess
import threading
import time
from pathlib import Path

from pipeline import ROOT

STATE = ROOT / "runs_app" / "lmstudio_turn.json"
POLL_S = 2.0
_LOAD_LOCK = threading.Lock()  # two threads of one job never load the same model twice
_N = iter(range(1, 1 << 62))
_log = logging.getLogger("pipeline")


class LoadError(RuntimeError):
    """The model could not be loaded (a plain message for the owner)."""


def lms_exe() -> str | None:
    """LM Studio's own CLI (installed with LM Studio in ~/.lmstudio/bin)."""
    p = Path.home() / ".lmstudio" / "bin" / ("lms.exe" if os.name == "nt" else "lms")
    return str(p) if p.exists() else shutil.which("lms")


def _alive(pid: int) -> bool:
    if pid == os.getpid():
        return True
    if os.name != "nt":
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False
    k = ctypes.windll.kernel32
    h = k.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return False
    try:
        code = ctypes.c_ulong()
        return bool(k.GetExitCodeProcess(h, ctypes.byref(code))) and code.value == 259  # STILL_ACTIVE
    finally:
        k.CloseHandle(h)


@contextlib.contextmanager
def _state():
    """The shared state, read-modify-written under a cross-process file lock."""
    STATE.parent.mkdir(parents=True, exist_ok=True)
    lock = STATE.with_suffix(".lock")
    with open(lock, "a+b") as fh:
        if os.name == "nt":
            import msvcrt

            while True:
                try:
                    fh.seek(0)
                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    time.sleep(0.05)
        else:
            import fcntl

            fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            try:
                st = json.loads(STATE.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                st = {}
            for k in ("llm", "gpu", "loaded_by_us"):
                st.setdefault(k, {})
            for k in ("llm", "gpu"):  # a crashed or killed process leaves no turn behind
                st[k] = {t: v for t, v in st[k].items() if _alive(int(v.get("pid", 0)))}
            yield st
            STATE.write_text(json.dumps(st, indent=1), encoding="utf-8")
        finally:
            if os.name == "nt":
                import msvcrt

                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)


def _token() -> str:
    return f"{os.getpid()}-{threading.get_ident()}-{next(_N)}"


def _lms(args: list[str], timeout: int) -> subprocess.CompletedProcess:
    exe = lms_exe()
    if not exe:
        raise LoadError("LM Studio's `lms` command is not installed (LM Studio > Developer > install lms)")
    return subprocess.run([exe, *args], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))  # fmt: skip


def ensure_loaded(cfg, model: str, log: logging.Logger = _log) -> None:
    """Load `model` in LM Studio if it is not loaded (cfg = llm.local). Raises LoadError with a plain message."""
    from pipeline import llm

    with _LOAD_LOCK:
        state = llm.lmstudio_state(cfg.base_url, model)
        if state == "loaded":
            return
        if state is None:
            raise LoadError(f"LM Studio is not answering at {cfg.base_url} (or has no model {model!r}): start it first")
        if not cfg.auto_load:
            raise LoadError(f"LM Studio model {model!r} is not loaded: load it in LM Studio first (auto_load is off)")
        log.info("LM Studio: loading %s (context %d), the GPU workers wait until its work is done", model, cfg.context_length)
        t0 = time.monotonic()
        r = _lms(["load", model, "-c", str(cfg.context_length), "--ttl", str(cfg.load_ttl_s), "-y"], timeout=cfg.load_timeout_s)
        if r.returncode != 0 or llm.lmstudio_state(cfg.base_url, model) != "loaded":
            out = " ".join((r.stdout + r.stderr).split())[-400:]
            raise LoadError(f"LM Studio could not load {model}: {out or 'no reason given'}. Free some GPU memory, or pick another model in the Models tab.")
        with _state() as st:
            st["loaded_by_us"][model] = {"pid": os.getpid(), "at": time.time(), "base_url": cfg.base_url}
        log.info("LM Studio: %s loaded in %.0f s", model, time.monotonic() - t0)


def unload_ours(log: logging.Logger = _log, only_pid: int | None = None) -> list[str]:
    """Unload the models this app loaded (never one the owner loaded by hand). Returns what was unloaded."""
    with _state() as st:
        ours = {m: v for m, v in st["loaded_by_us"].items() if only_pid is None or v.get("pid") == only_pid}
        for m in ours:
            st["loaded_by_us"].pop(m, None)
    done = []
    for m in ours:
        try:
            r = _lms(["unload", m], timeout=120)
            if r.returncode == 0:
                done.append(m)
                log.info("LM Studio: unloaded %s (its work is done; the GPUs are free for the workers)", m)
            else:
                log.warning("LM Studio: could not unload %s: %s", m, " ".join((r.stdout + r.stderr).split())[-200:])
        except (OSError, LoadError, subprocess.TimeoutExpired) as e:
            log.warning("LM Studio: could not unload %s: %s", m, e)
    return done


@contextlib.contextmanager
def llm_turn(cfg, model: str, log: logging.Logger = _log):
    """Around one local-model call: wait for the GPU workers, load the model if needed."""
    tok, said = _token(), False
    while True:
        with _state() as st:
            if not st["gpu"]:
                st["llm"][tok] = {"pid": os.getpid(), "t": time.time(), "model": model}
                break
            busy = ", ".join(sorted({v.get("what", "a GPU worker") for v in st["gpu"].values()}))
        if not said:
            log.info("LM Studio: %s waits until %s is done on the GPU", model, busy)
            said = True
        time.sleep(POLL_S)
    try:
        ensure_loaded(cfg, model, log)
        yield
    finally:
        with _state() as st:
            st["llm"].pop(tok, None)
            st["last_llm"] = time.time()


def _wait_for_llm(cfg, what: str, log: logging.Logger, take: str | None) -> None:
    said = False
    while True:
        with _state() as st:
            idle = time.time() - float(st.get("last_llm") or 0)
            if not st["llm"] and (idle >= cfg.idle_grace_s or not st["loaded_by_us"]):
                if take:
                    st["gpu"][take] = {"pid": os.getpid(), "t": time.time(), "what": what}
                break
        if not said:
            log.info("%s waits until the local model's work is done", what)
            said = True
        time.sleep(POLL_S)
    unload_ours(log)


def make_room(cfg, what: str, log: logging.Logger = _log) -> None:
    """Before a GPU worker's free-memory check: let the local model finish, then unload the models we loaded."""
    _wait_for_llm(cfg, what, log, None)


def still_loaded(cfg) -> list[str]:
    """The LM Studio language models loaded right now (any, also one the owner loaded by hand)."""
    from pipeline import llm

    url = getattr(cfg, "base_url", None) or "http://127.0.0.1:1234/v1"
    return sorted(m["id"] for m in llm.lmstudio_models(url) if m.get("type") in ("llm", "vlm") and m.get("state") == "loaded")


@contextlib.contextmanager
def gpu_turn(cfg, what: str, log: logging.Logger = _log, strict: bool = False):
    """Around one GPU worker run: no local-model call runs (or loads) while it works. strict (the picture workers,
    OWNER 2026-12-07: "don't load qwen image until qwen 4 is unloaded, otherwise the system should give an error"): if
    an LM Studio model is still loaded after the app unloaded its own, the worker does not start: an error instead."""
    from pipeline.errors import ErrorCode, PipelineError

    tok = _token()
    _wait_for_llm(cfg, what, log, tok)
    left = still_loaded(cfg) if strict else []
    if left:
        with _state() as st:
            st["gpu"].pop(tok, None)
        log.error("%s NOT started: %s is still loaded in LM Studio", what, ", ".join(left))
        raise PipelineError(ErrorCode.GPU_UNAVAILABLE, f"{what} was not started because {', '.join(left)} is still loaded in LM Studio "
                            "(the pictures never run next to a language model). Unload it in LM Studio, or wait for its work to "
                            "finish, then make the video again.", stage=what)  # fmt: skip
    try:
        yield
    finally:
        with _state() as st:
            st["gpu"].pop(tok, None)


def _bye() -> None:  # the job is over: what we loaded goes (a killed process: LM Studio's TTL unloads it)
    try:
        with _state() as st:
            mine = any(v.get("pid") == os.getpid() for v in st["loaded_by_us"].values())
        if mine:
            unload_ours(only_pid=os.getpid())
    except Exception:  # noqa: BLE001  (never fail a finished process on the way out)
        pass


atexit.register(_bye)
