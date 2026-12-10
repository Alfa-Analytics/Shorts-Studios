"""The Qwen gate (OWNER 2026-12-02): Postiz's Agent runs on the local Qwen 3.8 in LM Studio instead of OpenAI, and only
when there is room for it.

Postiz (C:\\postiz) has OPENAI_BASE_URL=http://host.docker.internal:8765/qwen-gate/v1, so every OpenAI call it makes
(the Agent: Responses API; the editor's AI helper: Chat Completions) comes here. For each request:

1. `check()`: is the model loaded in LM Studio? -> "ready". Not loaded, but both GPUs together have
   `social.agent_vram_gb` free VRAM, the PC has `social.agent_ram_gb` free system RAM and Shorts Studio is not making a
   short? -> "can-load" (LM Studio loads it on this request, just in time). Otherwise -> "busy" with the numbers.
2. ready / can-load: the request goes to LM Studio with the model swapped to the local one, thinking off, and one
   extra instruction: every post is saved as a DRAFT (the calendar lanes are placeholders that can't publish anyway).
3. busy: the Agent gets a normal reply saying what is busy and how much is free, so the owner sees it in the chat.

The gate never unloads a model (LM Studio unloads a just-in-time model itself after it sits idle).

OWNER 2026-12-02 (2): the Agent's model can be picked: `social.agent_engine` = qwen (above) | claude[:<model>] |
codex[:<model>] (pipeline/agent_llm.py: the owner's Claude / Codex sign-in, no GPU, no room check), set from the
Calendar tab or by starting an Agent message with @claude / @sonnet / @codex / @qwen.
"""

from __future__ import annotations

import ctypes
import http.client
import json
from typing import Callable, Iterator
from urllib.parse import urlparse

DRAFT_RULE = (
    "House rules for this Postiz (they override anything above): this calendar only plans posts, it never publishes. "
    "Every post you create with integrationSchedulePostTool MUST use type \"draft\", never \"schedule\" or \"now\", with the "
    "date the owner wants (ask if they did not say; the audience is in the United States, so suggest a weekday morning US "
    "Eastern time). The channels are named after their platform (\"LinkedIn (calendar)\" ...). When the owner gives you a "
    "video or pictures, find them with mediaListTool. Write captions in plain American English, no links, no invented facts: "
    "use only what the owner told you about the project. You can't watch videos or look inside pictures: if the owner has "
    "not said what the video or pictures show (what was built, for whom, how it works, the result), ask in one short "
    "question before you write the caption. Keep replies short."
)
# OWNER 2026-12-07: whatever model answers the Agent follows the owner's Reddit rules for anything it writes for Reddit.
from pipeline.reddit import rules_text as _reddit_rules  # noqa: E402

DRAFT_RULE += (
    " REDDIT RULES: for anything you write for Reddit (a title, post text or a comment), follow these rules STRICTLY; "
    "for a title or post text rules 1, 2 and 6 always apply, rules 3-5 when you write a video script: " + " ".join(_reddit_rules().split())
)
DROP_KEYS = ("store", "include", "service_tier", "prompt_cache_key", "safety_identifier", "previous_response_id", "reasoning")


def ram_free_gb() -> float:
    class MS(ctypes.Structure):
        _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong), ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong), ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong), ("sullAvailExtendedVirtual", ctypes.c_ulonglong)]  # fmt: skip

    m = MS()
    m.dwLength = ctypes.sizeof(MS)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)):  # type: ignore[attr-defined]
        return 0.0
    return m.ullAvailPhys / 1024**3


def model_state(cfg, opener: Callable | None = None) -> str | None:
    """'loaded' / 'not-loaded' from LM Studio, or None when LM Studio is not running."""
    import urllib.request

    sc = cfg.social
    try:
        with (opener or urllib.request.urlopen)(f"{sc.agent_lmstudio.rstrip('/')}/api/v0/models/{sc.agent_model}", timeout=4) as r:
            return json.loads(r.read()).get("state")
    except (OSError, ValueError):
        return None


def check(cfg, *, gpus: list[dict] | None = None, ram: float | None = None, state: str | None | bool = False,
          job_running: bool = False) -> dict:  # fmt: skip
    """{"status": ready|can-load|busy|off, "message": ..., numbers}. Never loads anything."""
    from pipeline.app import gpu_stats

    sc = cfg.social
    if sc.agent_engine != "qwen":  # Claude / Codex: no GPU, only "is it installed and signed in"
        from pipeline import agent_llm

        return agent_llm.check(cfg)
    st = model_state(cfg) if state is False else state
    gpus = gpu_stats() if gpus is None else gpus
    ram = ram_free_gb() if ram is None else ram
    free = [round(g["total_gb"] - g["mem_gb"], 1) for g in gpus]
    nums = {"engine": "qwen", "label": "Qwen 3.8 (local)", "model": sc.agent_model, "vram_free": free, "vram_need": sc.agent_vram_gb, "ram_free": round(ram, 1), "ram_need": sc.agent_ram_gb}
    where = (", ".join(f"GPU {i} {f} GB free" for i, f in enumerate(free)) or "no GPU found") + f", system RAM {ram:.1f} GB free"
    if st is None:
        return {"status": "off", "message": "LM Studio is not running, so Qwen 3.8 can't answer. Start LM Studio and try again.", **nums}
    if st == "loaded":
        return {"status": "ready", "message": "Qwen 3.8 is loaded and ready.", **nums}
    reasons = []
    if sum(free) < sc.agent_vram_gb:
        reasons.append(f"it needs {sc.agent_vram_gb:g} GB of free GPU memory (VRAM) across both cards")
    if ram < sc.agent_ram_gb:
        reasons.append(f"it needs {sc.agent_ram_gb:g} GB of free system RAM")
    if job_running:
        reasons.append("Shorts Studio is making a short on the GPU right now")
    if reasons:
        return {"status": "busy", "message": "Qwen 3.8 can't start right now: " + "; ".join(reasons) + f". Now: {where}. "
                "Try again when the GPU is free (close other models in LM Studio, or wait for the short to finish).", **nums}  # fmt: skip
    return {"status": "can-load", "message": f"Qwen 3.8 is not loaded yet but there is room ({where}); it loads on the first message (about 30-60 s).", **nums}


def prepare(path: str, body: dict, cfg) -> dict:
    """The request as LM Studio gets it: our model, thinking off, the draft rule, no OpenAI-only fields."""
    body = {k: v for k, v in body.items() if k not in DROP_KEYS}
    body["model"] = cfg.social.agent_model
    if path.endswith("/responses"):
        inp = body.get("input")
        if isinstance(inp, list):
            inp = [x for x in inp if not (isinstance(x, dict) and x.get("type") in ("item_reference", "reasoning"))]
            body["input"] = [{"role": "system", "content": DRAFT_RULE}, *inp]
        elif isinstance(inp, str):
            body["input"] = [{"role": "system", "content": DRAFT_RULE}, {"role": "user", "content": inp}]
        body["reasoning"] = {"effort": "none"}  # qwen3.8 in LM Studio: only effort "none" switches thinking off
    elif path.endswith("/chat/completions"):
        body["messages"] = [{"role": "system", "content": DRAFT_RULE}, *(body.get("messages") or [])]
        body["reasoning_effort"] = "none"
        body.pop("max_completion_tokens", None)
    return body


def busy_reply(path: str, body: dict, message: str) -> tuple[int, dict, Iterator[bytes]]:
    """A normal-looking answer that carries the busy message (so it shows in the Agent chat instead of an error)."""
    from pipeline.agent_llm import render

    return render(path, body, message, [], "qwen-gate")


def forward(cfg, path: str, body: dict, timeout: float = 600) -> tuple[int, dict, Iterator[bytes]]:
    """Send the prepared request to LM Studio and stream its answer back unchanged."""
    u = urlparse(cfg.social.agent_lmstudio)
    conn = http.client.HTTPConnection(u.hostname, u.port or 80, timeout=timeout)
    data = json.dumps(prepare(path, body, cfg)).encode()
    conn.request("POST", "/v1" + path, body=data, headers={"Content-Type": "application/json"})
    r = conn.getresponse()
    headers = {"Content-Type": r.getheader("Content-Type", "application/json")}

    def chunks() -> Iterator[bytes]:
        try:
            while True:
                b = r.read1(65536) if hasattr(r, "read1") else r.read(65536)
                if not b:
                    break
                yield b
        finally:
            conn.close()

    return r.status, headers, chunks()


def handle(cfg, path: str, raw: bytes, *, job_running: bool = False, fwd: Callable = forward, checker: Callable = check,
           brain: Callable | None = None):
    """One OpenAI-style request from Postiz -> (status, headers, body chunks). `path` is what follows /v1."""
    try:
        body = json.loads(raw or b"{}")
    except ValueError:
        return 400, {"Content-Type": "application/json"}, iter([b'{"error":{"message":"bad JSON"}}'])
    if path.startswith("/images"):
        return busy_reply(path, body, "Pictures can't be generated here: the Agent's model writes text only. Upload your own pictures instead.")
    if not (path.endswith("/responses") or path.endswith("/chat/completions")):
        return busy_reply(path, body, f"{path} is not available here.")
    if cfg.social.agent_engine != "qwen":  # Claude or Codex, picked by the owner
        from pipeline import agent_llm

        v = checker(cfg, job_running=job_running)
        return busy_reply(path, body, v["message"]) if v["status"] == "off" else (brain or agent_llm.answer)(cfg, path, body)
    v = checker(cfg, job_running=job_running)
    if v["status"] in ("busy", "off"):
        return busy_reply(path, body, v["message"])
    try:
        return fwd(cfg, path, body)
    except OSError as e:
        return busy_reply(path, body, f"Qwen 3.8 did not answer ({e}). Is LM Studio running?")


def models_list(cfg) -> dict:
    """GET /v1/models: what Postiz sees."""
    mid = cfg.social.agent_model if cfg.social.agent_engine == "qwen" else cfg.social.agent_engine
    return {"object": "list", "data": [{"id": mid, "object": "model", "owned_by": "agent-gate"}]}
