"""Claude or Codex as the brain of Postiz's Agent (OWNER 2026-12-02: "there should be a model to select, such as Claude
from this laptop, or Codex").

Postiz's Agent speaks the OpenAI API with tool calling (Responses API; the editor's helper uses Chat Completions). The
gate (pipeline/qwen_gate.py) sends it here when `social.agent_engine` is `claude[:<model>]` or `codex[:<model>]`:

1. `parse()` turns the request into plain text: Postiz's instructions, the tools (name + JSON Schema) and the
   conversation so far (owner, agent, tool calls and their results).
2. ONE `llm.complete()` call (prompt `agent_turn.md`, schema `AgentTurn`) on the owner's Claude / Codex sign-in writes
   the agent's next turn: `say` (text) and `calls` (tools to run). Neither CLI gets any tool of its own.
3. `render()` sends that back as a normal OpenAI answer (streamed or not): text + function calls, which Postiz runs.

The draft-only house rule (qwen_gate.DRAFT_RULE) is part of every prompt. Nothing here needs the GPU.
"""

from __future__ import annotations

import json
import queue
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Iterator

from pydantic import BaseModel, ConfigDict, Field

from pipeline import ROOT

MAX_RESULT = 6000  # characters of one tool result shown to the model
MAX_CONVERSATION = 60000  # the newest part of the conversation is kept
KEEPALIVE_S = 10.0  # an SSE comment while the model thinks, so Postiz's HTTP client never times out
CLAUDE_NAMES = {"opus": "Claude Opus", "sonnet": "Claude Sonnet", "haiku": "Claude Haiku"}
SWITCH_RE = re.compile(r"^\s*@(qwen|claude|opus|sonnet|codex)\b[\s,:]*", re.IGNORECASE)


class AgentCall(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    arguments: dict[str, Any] = Field(default_factory=dict)


class AgentTurn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    say: str = ""
    calls: list[AgentCall] = Field(default_factory=list)


def label(engine: str) -> str:
    """'claude' -> 'Claude Opus', 'codex:gpt-5.5' -> 'Codex (gpt-5.5)', 'qwen' -> 'Qwen 3.8 (local)'."""
    eng, _, model = (engine or "qwen").partition(":")
    if eng == "claude":
        return CLAUDE_NAMES.get(model or "opus", f"Claude ({model})")
    if eng == "codex":
        return f"Codex ({model})" if model else "Codex"
    return "Qwen 3.8 (local)"


def switch_in_chat(path: str, body: dict) -> str | None:
    """The owner can pick the model from the Agent chat: a message that starts with @claude / @sonnet / @codex / @qwen."""
    last = None
    if path.endswith("/responses"):
        items = body.get("input")
        items = [{"role": "user", "content": items}] if isinstance(items, str) else items or []
        last = next((i for i in reversed(items) if isinstance(i, dict) and i.get("role") == "user"), None)
    elif path.endswith("/chat/completions"):
        last = next((m for m in reversed(body.get("messages") or []) if m.get("role") == "user"), None)
    m = SWITCH_RE.match(_text(last.get("content")) if last else "")
    if not m:
        return None
    word = m.group(1).lower()
    return {"opus": "claude", "sonnet": "claude:sonnet"}.get(word, word)


def check(cfg, *, claude_exe: Callable | None = None, codex: Callable | None = None) -> dict:
    """The status line for Claude / Codex: is the CLI there and signed in? (Nothing is sent to either.)"""
    from pipeline import llm

    eng = cfg.social.agent_engine
    name = label(eng)
    base = {"engine": eng, "label": name}
    if eng.startswith("claude"):
        if not (claude_exe or llm.find_claude_exe)():
            return {"status": "off", "message": "Claude Code (the claude command) is not installed on this PC.", **base}
        return {"status": "ready", "message": f"{name} answers the Agent, on your Claude sign-in (no GPU needed).", **base}
    if codex is None:
        from pipeline.app import codex_view

        def codex():
            return codex_view(cfg)
    v = codex()
    if not v.get("installed"):
        return {"status": "off", "message": "Codex is not installed (the VS Code ChatGPT extension or the codex CLI).", **base}
    if not v.get("signed_in"):
        return {"status": "off", "message": "Codex is not signed in: sign in from the ChatGPT panel in VS Code (or run `codex login`).", **base}
    return {"status": "ready", "message": f"{name} answers the Agent, on your ChatGPT sign-in (no GPU needed).", **base}


# ---------------------------------------------------------------------------
# OpenAI request -> plain text
# ---------------------------------------------------------------------------


def _text(content) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, dict):
        content = [content]
    out = []
    for p in content if isinstance(content, list) else []:
        if not isinstance(p, dict):
            continue
        t = p.get("type", "")
        if t in ("text", "input_text", "output_text", "refusal") or "text" in p:
            out.append(str(p.get("text") or p.get("refusal") or ""))
        elif t in ("input_image", "image_url", "image"):
            out.append("[a picture was attached here; you can't see it]")
        elif t in ("input_file", "file"):
            out.append(f"[a file was attached here: {p.get('filename') or (p.get('file') or {}).get('filename') or 'file'}]")
    return "\n".join(x for x in out if x)


def _cut(s: str, n: int) -> str:
    return s if len(s) <= n else s[:n] + f" ... [{len(s) - n} more characters cut]"


def parse(path: str, body: dict) -> tuple[list[str], list[str], list[dict]]:
    """(Postiz's instructions, conversation lines, tools) of one Responses / Chat Completions request."""
    system, lines, tools, names = [], [], [], {}
    if path.endswith("/responses"):
        if body.get("instructions"):
            system.append(str(body["instructions"]))
        items = body.get("input")
        items = [{"role": "user", "content": items}] if isinstance(items, str) else items or []
        for it in items:
            if not isinstance(it, dict):
                continue
            kind, role = it.get("type"), it.get("role")
            if kind == "function_call":
                names[it.get("call_id")] = it.get("name")
                lines.append(f"AGENT CALLED {it.get('name')} with {it.get('arguments') or '{}'}")
            elif kind == "function_call_output":
                out = it.get("output")
                lines.append(f"RESULT of {names.get(it.get('call_id'), 'the tool')}: {_cut(out if isinstance(out, str) else json.dumps(out), MAX_RESULT)}")
            elif role in ("system", "developer"):
                system.append(_text(it.get("content")))
            elif role == "user":
                lines.append("OWNER: " + _text(it.get("content")))
            elif role == "assistant":
                t = _text(it.get("content"))
                if t:
                    lines.append("AGENT: " + t)
        for t in body.get("tools") or []:
            if t.get("type") == "function" and t.get("name"):
                tools.append({"name": t["name"], "description": t.get("description") or "", "parameters": t.get("parameters") or {}})
    else:
        for m in body.get("messages") or []:
            role = m.get("role")
            if role in ("system", "developer"):
                system.append(_text(m.get("content")))
            elif role == "user":
                lines.append("OWNER: " + _text(m.get("content")))
            elif role == "assistant":
                if _text(m.get("content")):
                    lines.append("AGENT: " + _text(m.get("content")))
                for tc in m.get("tool_calls") or []:
                    fn = tc.get("function") or {}
                    names[tc.get("id")] = fn.get("name")
                    lines.append(f"AGENT CALLED {fn.get('name')} with {fn.get('arguments') or '{}'}")
            elif role == "tool":
                lines.append(f"RESULT of {names.get(m.get('tool_call_id'), 'the tool')}: {_cut(_text(m.get('content')), MAX_RESULT)}")
        for t in body.get("tools") or []:
            fn = t.get("function") or {}
            if t.get("type") == "function" and fn.get("name"):
                tools.append({"name": fn["name"], "description": fn.get("description") or "", "parameters": fn.get("parameters") or {}})
    return [s for s in system if s.strip()], lines, tools


def build_input(system: list[str], lines: list[str], tools: list[dict]) -> str:
    convo = "\n\n".join(lines)
    if len(convo) > MAX_CONVERSATION:
        convo = "[older messages cut]\n\n" + convo[-MAX_CONVERSATION:]
    tool_text = "\n".join(f"- {t['name']}: {t['description'].strip()}\n  arguments: {json.dumps(t['parameters'], separators=(',', ':'))}"
                          for t in tools) or "(none: answer with text only, calls = [])"  # fmt: skip
    return (f"POSTIZ INSTRUCTIONS\n{chr(10).join(system) or '(none)'}\n\nTOOLS\n{tool_text}\n\nCONVERSATION\n{convo or '(empty)'}\n\n"
            "Write the AGENT's next turn.")  # fmt: skip


def _strings(x) -> list[str]:
    if isinstance(x, str):
        return [x]
    if isinstance(x, dict):
        return [s for v in x.values() for s in _strings(v)]
    if isinstance(x, list):
        return [s for v in x for s in _strings(v)]
    return []


def reddit_problems(turn: AgentTurn) -> list[str]:
    """The owner's Reddit rules (pipeline.reddit) on every tool call that adds or changes a Reddit post."""
    from pipeline import reddit

    out = []
    for c in turn.calls:
        raw = json.dumps(c.arguments).lower()
        if "reddit" not in raw and "subreddit" not in raw:
            continue
        for s in _strings(c.arguments):
            if len(s) >= 12 and " " in s:  # the human text (titles, post bodies, comments), not ids or dates
                out += reddit.text_problems(re.sub(r"<[^>]+>", " ", s), "Reddit post")
    return list(dict.fromkeys(out))


def decide(cfg, path: str, body: dict, *, complete: Callable | None = None) -> AgentTurn:
    """ONE model call (Claude or Codex, as chosen) -> the agent's next turn. Calls to unknown tools are dropped."""
    from pipeline import llm
    from pipeline.qwen_gate import DRAFT_RULE

    system, lines, tools = parse(path, body)
    token = llm.debug_dir.set(ROOT / "runs_app" / "agent_gate")  # prompts + replies kept for debugging
    try:
        turn = (complete or llm.complete)("agent_turn.md", build_input(system, lines, tools), AgentTurn, engine=cfg.social.agent_engine,
                                          config=cfg, variables={"draft_rule": DRAFT_RULE})  # fmt: skip
    finally:
        llm.debug_dir.reset(token)
    probs = reddit_problems(turn)
    if probs:  # OWNER 2026-12-07: a Reddit post that breaks the owner's Reddit rules goes back once to be fixed
        token = llm.debug_dir.set(ROOT / "runs_app" / "agent_gate")
        try:
            fix = (build_input(system, lines, tools) + "\n\nYour last turn added a Reddit post that breaks the REDDIT RULES. "
                   "Fix every problem and write the turn again in full:\n- " + "\n- ".join(probs)
                   + "\n\nYour last turn:\n" + turn.model_dump_json(indent=1))  # fmt: skip
            again = (complete or llm.complete)("agent_turn.md", fix, AgentTurn, engine=cfg.social.agent_engine, config=cfg,
                                               variables={"draft_rule": DRAFT_RULE})  # fmt: skip
        finally:
            llm.debug_dir.reset(token)
        left = reddit_problems(again)
        if not left:
            turn = again
        else:  # still broken: nothing is added, the owner is told why
            turn = AgentTurn(say="I didn't add that Reddit post: it breaks your Reddit rules (" + "; ".join(left[:4]) + ").")
    known = {t["name"] for t in tools}
    bad = [c.name for c in turn.calls if c.name not in known]
    if bad:
        turn = AgentTurn(say=(turn.say + f"\n(I tried to use {', '.join(bad)}, which this Agent doesn't have.)").strip(),
                         calls=[c for c in turn.calls if c.name in known])  # fmt: skip
    if not turn.say.strip() and not turn.calls:
        turn = AgentTurn(say="(no answer)")
    return turn


# ---------------------------------------------------------------------------
# The agent's turn -> OpenAI answer
# ---------------------------------------------------------------------------


def _ids() -> tuple[str, str]:
    return "resp_gate" + uuid.uuid4().hex[:16], "msg_gate" + uuid.uuid4().hex[:16]


def _responses_events(say: str, calls: list[AgentCall], model: str, rid: str, mid: str) -> tuple[dict, list[dict]]:
    """(the finished response, the stream events after response.created)."""
    out, ev = [], []
    if say:
        item = {"type": "message", "id": mid, "role": "assistant", "status": "completed",
                "content": [{"type": "output_text", "text": say, "annotations": []}]}  # fmt: skip
        i, part = len(out), {"type": "output_text", "text": "", "annotations": []}
        ev += [{"type": "response.output_item.added", "output_index": i, "item": {**item, "status": "in_progress", "content": []}},
               {"type": "response.content_part.added", "item_id": mid, "output_index": i, "content_index": 0, "part": part},
               {"type": "response.output_text.delta", "item_id": mid, "output_index": i, "content_index": 0, "delta": say},
               {"type": "response.output_text.done", "item_id": mid, "output_index": i, "content_index": 0, "text": say},
               {"type": "response.content_part.done", "item_id": mid, "output_index": i, "content_index": 0, "part": {**part, "text": say}},
               {"type": "response.output_item.done", "output_index": i, "item": item}]  # fmt: skip
        out.append(item)
    for c in calls:
        fid, args = "fc_gate" + uuid.uuid4().hex[:16], json.dumps(c.arguments)
        item = {"type": "function_call", "id": fid, "call_id": "call_" + uuid.uuid4().hex[:20], "name": c.name, "arguments": args, "status": "completed"}
        i = len(out)
        ev += [{"type": "response.output_item.added", "output_index": i, "item": {**item, "arguments": "", "status": "in_progress"}},
               {"type": "response.function_call_arguments.delta", "item_id": fid, "output_index": i, "delta": args},
               {"type": "response.function_call_arguments.done", "item_id": fid, "output_index": i, "arguments": args},
               {"type": "response.output_item.done", "output_index": i, "item": item}]  # fmt: skip
        out.append(item)
    usage = {"input_tokens": 0, "input_tokens_details": {"cached_tokens": 0}, "output_tokens": 0,
             "output_tokens_details": {"reasoning_tokens": 0}, "total_tokens": 0}  # fmt: skip
    resp = {"id": rid, "object": "response", "created_at": int(time.time()), "model": model, "status": "completed",
            "incomplete_details": None, "output": out, "usage": usage}  # fmt: skip
    return resp, ev + [{"type": "response.completed", "response": resp}]


def _sse(events: list[dict], start: int = 0) -> list[bytes]:
    return [f"event: {e['type']}\ndata: {json.dumps({**e, 'sequence_number': start + n})}\n\n".encode() for n, e in enumerate(events)]


def _chat_chunks(say: str, calls: list[AgentCall], model: str, rid: str) -> list[dict]:
    now = int(time.time())
    base = {"id": rid, "object": "chat.completion.chunk", "created": now, "model": model}
    chunks = []
    if say:
        chunks.append({**base, "choices": [{"index": 0, "delta": {"content": say}, "finish_reason": None}]})
    for n, c in enumerate(calls):
        tc = {"index": n, "id": "call_" + uuid.uuid4().hex[:20], "type": "function", "function": {"name": c.name, "arguments": json.dumps(c.arguments)}}
        chunks.append({**base, "choices": [{"index": 0, "delta": {"tool_calls": [tc]}, "finish_reason": None}]})
    chunks.append({**base, "choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls" if calls else "stop"}],
                   "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}})  # fmt: skip
    return chunks


def render(path: str, body: dict, say: str, calls: list[AgentCall] | None = None, model: str = "gate") -> tuple[int, dict, Iterator[bytes]]:
    """A finished turn as the OpenAI answer Postiz expects (streamed when it asked for a stream)."""
    calls = calls or []
    rid, mid = _ids()
    if path.endswith("/responses"):
        resp, ev = _responses_events(say, calls, model, rid, mid)
        if body.get("stream"):
            created = {"type": "response.created", "response": {**resp, "status": "in_progress", "output": []}}
            return 200, {"Content-Type": "text/event-stream"}, iter(_sse([created] + ev))
        return 200, {"Content-Type": "application/json"}, iter([json.dumps(resp).encode()])
    if path.endswith("/chat/completions"):
        chunks = _chat_chunks(say, calls, model, rid)
        if body.get("stream"):
            return 200, {"Content-Type": "text/event-stream"}, iter([f"data: {json.dumps(c)}\n\n".encode() for c in chunks] + [b"data: [DONE]\n\n"])
        msg = {"role": "assistant", "content": say or None}
        if calls:
            msg["tool_calls"] = [c["choices"][0]["delta"]["tool_calls"][0] for c in chunks if c["choices"][0]["delta"].get("tool_calls")]
        out = {"id": rid, "object": "chat.completion", "created": int(time.time()), "model": model,
               "choices": [{"index": 0, "message": msg, "finish_reason": "tool_calls" if calls else "stop"}],
               "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}}  # fmt: skip
        return 200, {"Content-Type": "application/json"}, iter([json.dumps(out).encode()])
    return 400, {"Content-Type": "application/json"}, iter([json.dumps({"error": {"message": say, "type": "agent_gate"}}).encode()])


def answer(cfg, path: str, body: dict, *, decider: Callable = decide, keepalive_s: float = KEEPALIVE_S) -> tuple[int, dict, Iterator[bytes]]:
    """Claude / Codex answers one Agent request. Streams start at once (keep-alive comments while the model thinks)."""
    from pipeline.errors import PipelineError

    model = label(cfg.social.agent_engine)

    def run() -> AgentTurn:
        try:
            return decider(cfg, path, body)
        except PipelineError as e:
            return AgentTurn(say=f"{model} could not answer: {e.message[:400]}")

    if not body.get("stream") or not (path.endswith("/responses") or path.endswith("/chat/completions")):
        t = run()
        return render(path, body, t.say, t.calls, model)

    box: queue.Queue = queue.Queue()
    threading.Thread(target=lambda: box.put(run()), daemon=True).start()
    rid, mid = _ids()

    def chunks() -> Iterator[bytes]:
        if path.endswith("/responses"):
            yield from _sse([{"type": "response.created", "response": {"id": rid, "object": "response", "created_at": int(time.time()),
                                                                        "model": model, "status": "in_progress", "output": []}}])  # fmt: skip
        else:
            yield f"data: {json.dumps({'id': rid, 'object': 'chat.completion.chunk', 'created': int(time.time()), 'model': model, 'choices': [{'index': 0, 'delta': {'role': 'assistant'}, 'finish_reason': None}]})}\n\n".encode()
        while True:
            try:
                t = box.get(timeout=keepalive_s)
                break
            except queue.Empty:
                yield b": the model is still thinking\n\n"
        if path.endswith("/responses"):
            _, ev = _responses_events(t.say, t.calls, model, rid, mid)
            yield from _sse(ev, start=1)
        else:
            yield from [f"data: {json.dumps(c)}\n\n".encode() for c in _chat_chunks(t.say, t.calls, model, rid)]
            yield b"data: [DONE]\n\n"

    return 200, {"Content-Type": "text/event-stream"}, chunks()


def last_request_file() -> Path:
    return ROOT / "runs_app" / "agent_gate" / "last_request.json"
