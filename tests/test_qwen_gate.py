"""The Qwen gate between Postiz's Agent and LM Studio (no real LM Studio, GPU or Postiz)."""

from __future__ import annotations

import json

from pipeline import qwen_gate
from pipeline.config import Config


def cfg():
    return Config()


GPUS_FREE = [{"gpu": 0, "mem_gb": 2.0, "total_gb": 24.0}, {"gpu": 1, "mem_gb": 3.0, "total_gb": 24.0}]
GPUS_FULL = [{"gpu": 0, "mem_gb": 20.0, "total_gb": 24.0}, {"gpu": 1, "mem_gb": 19.3, "total_gb": 24.0}]


def test_check_says_ready_can_load_busy_or_off():
    c = cfg()
    assert qwen_gate.check(c, gpus=GPUS_FULL, ram=1, state="loaded")["status"] == "ready"
    assert qwen_gate.check(c, gpus=GPUS_FREE, ram=30, state="not-loaded")["status"] == "can-load"
    busy = qwen_gate.check(c, gpus=GPUS_FULL, ram=30, state="not-loaded")
    assert busy["status"] == "busy" and "GPU memory (VRAM)" in busy["message"] and "GPU 0 4.0 GB free" in busy["message"]
    ram = qwen_gate.check(c, gpus=GPUS_FREE, ram=3, state="not-loaded")
    assert ram["status"] == "busy" and "system RAM" in ram["message"]
    job = qwen_gate.check(c, gpus=GPUS_FREE, ram=30, state="not-loaded", job_running=True)
    assert job["status"] == "busy" and "making a short" in job["message"]
    assert qwen_gate.check(c, gpus=GPUS_FREE, ram=30, state=None)["status"] == "off"


def test_prepare_uses_our_model_no_thinking_and_the_draft_rule():
    c = cfg()
    body = {"model": "gpt-5.2", "store": True, "reasoning": {"effort": "medium"}, "stream": True, "tools": [{"type": "function", "name": "t"}],
            "input": [{"type": "item_reference", "id": "rs_1"}, {"role": "user", "content": "make a linkedin post"}]}  # fmt: skip
    out = qwen_gate.prepare("/responses", body, c)
    assert out["model"] == "qwen/qwen3.8-27b" and out["reasoning"] == {"effort": "none"} and "store" not in out
    assert out["input"][0] == {"role": "system", "content": qwen_gate.DRAFT_RULE}
    assert out["input"][1] == {"role": "user", "content": "make a linkedin post"} and len(out["input"]) == 2
    assert out["tools"] == body["tools"] and out["stream"] is True
    chat = qwen_gate.prepare("/chat/completions", {"model": "gpt-4.1", "messages": [{"role": "user", "content": "hi"}]}, c)
    assert chat["messages"][0]["content"] == qwen_gate.DRAFT_RULE and chat["reasoning_effort"] == "none"
    assert "draft" in qwen_gate.DRAFT_RULE and "never \"schedule\"" in qwen_gate.DRAFT_RULE


def _events(chunks):
    text = b"".join(chunks).decode()
    return [json.loads(line[6:]) for line in text.splitlines() if line.startswith("data: ") and line != "data: [DONE]"]


def test_busy_reply_is_a_normal_streamed_answer():
    code, headers, chunks = qwen_gate.busy_reply("/responses", {"stream": True}, "GPU busy")
    ev = _events(chunks)
    assert code == 200 and headers["Content-Type"] == "text/event-stream"
    types = [e["type"] for e in ev]
    assert types[0] == "response.created" and types[-1] == "response.completed" and "response.output_item.done" in types
    delta = next(e for e in ev if e["type"] == "response.output_text.delta")
    assert delta["delta"] == "GPU busy" and delta["item_id"] == ev[1]["item"]["id"]
    assert [e["sequence_number"] for e in ev] == list(range(len(ev)))
    _, _, chunks = qwen_gate.busy_reply("/chat/completions", {"stream": True}, "GPU busy")
    assert _events(chunks)[0]["choices"][0]["delta"]["content"] == "GPU busy"
    _, _, chunks = qwen_gate.busy_reply("/responses", {}, "GPU busy")
    assert json.loads(b"".join(chunks))["output"][0]["content"][0]["text"] == "GPU busy"


def test_handle_only_forwards_when_there_is_room():
    c, sent = cfg(), []

    def fwd(cfg, path, body):
        sent.append((path, body))
        return 200, {"Content-Type": "application/json"}, iter([b"{}"])

    raw = json.dumps({"model": "gpt-5.2", "input": "hi"}).encode()
    qwen_gate.handle(c, "/responses", raw, fwd=fwd, checker=lambda cfg, job_running: {"status": "can-load", "message": ""})
    assert sent and sent[0][0] == "/responses"
    code, _, chunks = qwen_gate.handle(c, "/responses", raw, fwd=fwd, checker=lambda cfg, job_running: {"status": "busy", "message": "full"})
    assert code == 200 and len(sent) == 1 and json.loads(b"".join(chunks))["output"][0]["content"][0]["text"] == "full"
    _, _, chunks = qwen_gate.handle(c, "/images/generations", b"{}", fwd=fwd)
    assert "Pictures can't be generated" in b"".join(chunks).decode() and len(sent) == 1


def test_claude_or_codex_never_touch_lm_studio():
    c, sent, brains = cfg(), [], []
    c.social.agent_engine = "claude"

    def brain(cfg, path, body):
        brains.append(body)
        return 200, {}, iter([b"ok"])

    raw = json.dumps({"input": "hi"}).encode()
    ready = lambda cfg, job_running: {"status": "ready", "message": ""}  # noqa: E731
    qwen_gate.handle(c, "/responses", raw, fwd=lambda *a: sent.append(a), checker=ready, brain=brain)
    assert brains and not sent
    off = lambda cfg, job_running: {"status": "off", "message": "Codex is not signed in"}  # noqa: E731
    _, _, chunks = qwen_gate.handle(c, "/responses", raw, checker=off, brain=brain)
    assert "not signed in" in b"".join(chunks).decode() and len(brains) == 1
    assert qwen_gate.models_list(c)["data"][0]["id"] == "claude"


def test_draft_rule_tells_the_agent_it_cannot_watch_videos():
    assert "can't watch videos" in qwen_gate.DRAFT_RULE and "ask" in qwen_gate.DRAFT_RULE
