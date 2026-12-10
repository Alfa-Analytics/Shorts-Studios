"""Claude / Codex as the Postiz Agent's brain (no real Claude, Codex or Postiz)."""

from __future__ import annotations

import json

import pytest

from pipeline import agent_llm
from pipeline.agent_llm import AgentCall, AgentTurn
from pipeline.config import Config, SocialCfg

TOOL = {"type": "function", "name": "integrationSchedulePostTool", "description": "Create a post",
        "parameters": {"type": "object", "properties": {"type": {"enum": ["draft", "schedule", "now"]}}}}  # fmt: skip


def cfg(engine="claude"):
    c = Config()
    c.social.agent_engine = engine
    return c


def _events(chunks):
    text = b"".join(chunks).decode()
    return [json.loads(line[6:]) for line in text.splitlines() if line.startswith("data: ") and line != "data: [DONE]"]


def test_engine_setting_is_checked():
    for ok in ("qwen", "claude", "claude:sonnet", "codex", "codex:gpt-5.5"):
        assert SocialCfg(agent_engine=ok).agent_engine == ok
    for bad in ("gpt", "qwen:x", "claude:", "local:qwen"):
        with pytest.raises(ValueError):
            SocialCfg(agent_engine=bad)
    assert agent_llm.label("claude") == "Claude Opus" and agent_llm.label("claude:sonnet") == "Claude Sonnet"
    assert agent_llm.label("codex:gpt-5.5") == "Codex (gpt-5.5)"


def test_parse_responses_keeps_instructions_tools_calls_and_results():
    body = {"instructions": "You are Postiz's agent.", "tools": [TOOL, {"type": "web_search"}],
            "input": [{"role": "system", "content": "Be brief."},
                      {"role": "user", "content": [{"type": "input_text", "text": "LinkedIn post for my invoice bot"}, {"type": "input_image", "image_url": "x"}]},
                      {"type": "item_reference", "id": "rs_1"},
                      {"type": "function_call", "call_id": "c1", "name": "integrationSchedulePostTool", "arguments": '{"type":"draft"}'},
                      {"type": "function_call_output", "call_id": "c1", "output": "x" * 9000},
                      {"role": "assistant", "content": [{"type": "output_text", "text": "Saved."}]}]}  # fmt: skip
    system, lines, tools = agent_llm.parse("/responses", body)
    assert system == ["You are Postiz's agent.", "Be brief."]
    assert [t["name"] for t in tools] == ["integrationSchedulePostTool"]
    assert lines[0].startswith("OWNER: LinkedIn post for my invoice bot") and "can't see it" in lines[0]
    assert lines[1] == 'AGENT CALLED integrationSchedulePostTool with {"type":"draft"}'
    assert lines[2].startswith("RESULT of integrationSchedulePostTool: xxx") and "more characters cut" in lines[2]
    assert lines[3] == "AGENT: Saved."
    text = agent_llm.build_input(system, lines, tools)
    assert "POSTIZ INSTRUCTIONS" in text and '"enum":["draft","schedule","now"]' in text


def test_parse_chat_completions():
    body = {"messages": [{"role": "system", "content": "sys"}, {"role": "user", "content": "hi"},
                         {"role": "assistant", "content": None, "tool_calls": [{"id": "t1", "function": {"name": "f", "arguments": "{}"}}]},
                         {"role": "tool", "tool_call_id": "t1", "content": "done"}],
            "tools": [{"type": "function", "function": {"name": "f", "description": "d", "parameters": {}}}]}  # fmt: skip
    system, lines, tools = agent_llm.parse("/chat/completions", body)
    assert system == ["sys"] and lines == ["OWNER: hi", "AGENT CALLED f with {}", "RESULT of f: done"] and tools[0]["name"] == "f"


def test_decide_uses_the_chosen_engine_and_drops_unknown_tools():
    seen = {}

    def fake(prompt, text, schema, *, engine, config, variables):
        seen.update(prompt=prompt, engine=engine, rule=variables["draft_rule"], text=text)
        return AgentTurn(say="Here you go.", calls=[AgentCall(name="integrationSchedulePostTool", arguments={"type": "draft"}),
                                                    AgentCall(name="publishNowTool")])  # fmt: skip

    t = agent_llm.decide(cfg("codex:gpt-5.5"), "/responses", {"input": "post it", "tools": [TOOL]}, complete=fake)
    assert seen["prompt"] == "agent_turn.md" and seen["engine"] == "codex:gpt-5.5" and "draft" in seen["rule"]
    assert [c.name for c in t.calls] == ["integrationSchedulePostTool"] and "publishNowTool" in t.say


def test_streamed_responses_answer_has_text_and_function_calls():
    turn = AgentTurn(say="Saving it as a draft.", calls=[AgentCall(name="integrationSchedulePostTool", arguments={"type": "draft"})])
    code, headers, chunks = agent_llm.answer(cfg(), "/responses", {"stream": True}, decider=lambda *a: turn)
    ev = _events(chunks)
    assert code == 200 and headers["Content-Type"] == "text/event-stream"
    assert ev[0]["type"] == "response.created" and ev[-1]["type"] == "response.completed"
    assert [e["sequence_number"] for e in ev] == list(range(len(ev)))
    done = ev[-1]["response"]["output"]
    assert done[0]["content"][0]["text"] == "Saving it as a draft."
    assert done[1]["type"] == "function_call" and json.loads(done[1]["arguments"]) == {"type": "draft"} and done[1]["call_id"].startswith("call_")
    assert ev[-1]["response"]["id"] == ev[0]["response"]["id"]


def test_slow_model_gets_keepalives_and_errors_become_a_message():
    import time

    from pipeline.errors import ErrorCode, PipelineError

    def slow(*a):
        time.sleep(0.25)
        raise PipelineError(ErrorCode.LLM_TIMEOUT, "claude did not answer")

    _, _, chunks = agent_llm.answer(cfg(), "/responses", {"stream": True}, decider=slow, keepalive_s=0.05)
    raw = b"".join(chunks).decode()
    assert ": the model is still thinking" in raw
    assert "Claude Opus could not answer: claude did not answer" in json.dumps(_events([raw.encode()])[-1])


def test_chat_completions_answer_with_tool_calls():
    turn = AgentTurn(say="", calls=[AgentCall(name="f", arguments={"a": 1})])
    _, _, chunks = agent_llm.answer(cfg(), "/chat/completions", {}, decider=lambda *a: turn)
    out = json.loads(b"".join(chunks))
    ch = out["choices"][0]
    assert ch["finish_reason"] == "tool_calls" and ch["message"]["tool_calls"][0]["function"] == {"name": "f", "arguments": '{"a": 1}'}
    _, _, chunks = agent_llm.answer(cfg(), "/chat/completions", {"stream": True}, decider=lambda *a: turn)
    ev = _events(chunks)
    assert ev[0]["choices"][0]["delta"] == {"role": "assistant"} and ev[-1]["choices"][0]["finish_reason"] == "tool_calls"


def test_chat_switch_and_status():
    body = {"input": [{"role": "user", "content": "old"}, {"role": "user", "content": [{"type": "input_text", "text": "@Sonnet write it"}]}]}
    assert agent_llm.switch_in_chat("/responses", body) == "claude:sonnet"
    assert agent_llm.switch_in_chat("/chat/completions", {"messages": [{"role": "user", "content": "@codex hi"}]}) == "codex"
    assert agent_llm.switch_in_chat("/responses", {"input": "email me @claude"}) is None
    assert agent_llm.check(cfg(), claude_exe=lambda: "claude.exe")["status"] == "ready"
    assert agent_llm.check(cfg(), claude_exe=lambda: None)["status"] == "off"
    assert agent_llm.check(cfg("codex"), codex=lambda: {"installed": True, "signed_in": False})["status"] == "off"
    assert agent_llm.check(cfg("codex"), codex=lambda: {"installed": True, "signed_in": True})["status"] == "ready"
