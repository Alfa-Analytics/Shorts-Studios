"""llm.py: envelope parsing, code-fence stripping, schema retry and fallback. Never calls real Claude."""

import json
import subprocess

import pytest
from pydantic import BaseModel

from pipeline import llm
from pipeline.errors import ErrorCode
from pipeline.llm import (
    ClaudeBackend,
    LLMError,
    RawReply,
    complete,
    extract_json,
    parse_claude_envelope,
    render_prompt,
    strip_code_fences,
)


class Answer(BaseModel):
    answer: str
    score: int


def envelope(result, **extra):
    return json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": result,
                       "total_cost_usd": 0.0123, "usage": {"input_tokens": 10, "output_tokens": 5}} | extra)  # fmt: skip


@pytest.fixture
def prompt(tmp_path):
    p = tmp_path / "p.md"
    p.write_text("Rate the input. Give {{n}} answers.", encoding="utf-8")
    return p


# --- parsing ---------------------------------------------------------------


def test_envelope_success():
    r = parse_claude_envelope(envelope('{"answer": "x", "score": 1}'))
    assert r.text == '{"answer": "x", "score": 1}'
    assert r.cost_usd == 0.0123
    assert r.usage["input_tokens"] == 10


@pytest.mark.parametrize(
    "stdout",
    [
        "not json at all",
        json.dumps([1, 2]),
        envelope("boom", is_error=True),
        envelope("x", subtype="error_max_turns"),
        json.dumps({"type": "result", "subtype": "success", "is_error": False}),
    ],
)
def test_envelope_errors(stdout):
    with pytest.raises(LLMError) as e:
        parse_claude_envelope(stdout)
    assert e.value.code == ErrorCode.LLM_ERROR


@pytest.mark.parametrize(
    "text",
    [
        '```json\n{"a": 1}\n```',
        '```\n{"a": 1}\n```',
        '  ```JSON\n{"a": 1}```  ',
        '{"a": 1}',
    ],
)
def test_strip_code_fences(text):
    assert json.loads(strip_code_fences(text)) == {"a": 1}


def test_extract_json_with_prose():
    assert extract_json('Here you go:\n{"a": {"b": 2}}\nHope that helps!') == {"a": {"b": 2}}
    with pytest.raises(ValueError):
        extract_json("no json here")


def test_render_prompt_placeholders(prompt):
    text = render_prompt(prompt, Answer, {"n": 3})
    assert "Give 3 answers." in text
    assert '"score"' in text  # JSON schema appended
    with pytest.raises(LLMError):
        render_prompt(prompt, Answer, {})  # {{n}} left unfilled


# --- Claude backend (subprocess mocked) -----------------------------------


def test_claude_backend_command_and_stdin(cfg):
    seen = {}

    def fake_run(cmd, **kw):
        seen["cmd"] = cmd
        seen["input"] = kw["input"]
        seen["system"] = open(cmd[cmd.index("--system-prompt-file") + 1], encoding="utf-8").read()
        return subprocess.CompletedProcess(cmd, 0, stdout=envelope("```json\n{\"answer\":\"ok\",\"score\":7}\n```"), stderr="")

    be = ClaudeBackend(cfg.llm.claude, runner=fake_run, exe="claude")
    reply = be.raw("SYSTEM PROMPT", "the transcript")
    cmd = seen["cmd"]
    assert cmd[:2] == ["claude", "-p"]
    assert cmd[cmd.index("--model") + 1] == "opus"
    assert cmd[cmd.index("--output-format") + 1] == "json"
    assert cmd[cmd.index("--max-turns") + 1] == "1"
    assert cmd[cmd.index("--tools") + 1] == ""
    assert seen["input"] == "the transcript"
    assert seen["system"] == "SYSTEM PROMPT"
    assert extract_json(reply.text) == {"answer": "ok", "score": 7}


def test_claude_backend_timeout(cfg):
    def fake_run(cmd, **kw):
        raise subprocess.TimeoutExpired(cmd, kw["timeout"])

    with pytest.raises(LLMError) as e:
        ClaudeBackend(cfg.llm.claude, runner=fake_run, exe="claude").raw("s", "i")
    assert e.value.code == ErrorCode.LLM_TIMEOUT


def test_claude_backend_crash(cfg):
    def fake_run(cmd, **kw):
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="Invalid API key")

    with pytest.raises(LLMError, match="Invalid API key"):
        ClaudeBackend(cfg.llm.claude, runner=fake_run, exe="claude").raw("s", "i")


# --- complete(): retry + fallback ------------------------------------------


class Scripted:
    """A fake backend that returns queued replies (str) or raises queued LLMErrors."""

    def __init__(self, name, replies):
        self.name = name
        self.replies = list(replies)
        self.inputs = []

    def raw(self, system_prompt, user_input):
        self.inputs.append(user_input)
        r = self.replies.pop(0)
        if isinstance(r, Exception):
            raise r
        return RawReply(text=r, cost_usd=0.01)

    def factory(self, _cfg):
        return self


def run_complete(cfg, prompt, backends, engine="claude"):
    calls = []
    tok = llm.call_log.set(calls)
    try:
        return complete(prompt, "INPUT", Answer, engine=engine, config=cfg, variables={"n": 1},
                        backends={b.name: b.factory for b in backends}), calls  # fmt: skip
    finally:
        llm.call_log.reset(tok)


def test_first_try_valid(cfg, prompt):
    claude = Scripted("claude", ['{"answer": "a", "score": 1}'])
    model, calls = run_complete(cfg, prompt, [claude])
    assert model == Answer(answer="a", score=1)
    assert [(c.backend, c.attempt, c.ok) for c in calls] == [("claude", 1, True)]


def test_schema_retry_appends_validation_error(cfg, prompt):
    claude = Scripted("claude", ['{"answer": "a"}', '{"answer": "a", "score": 2}'])
    model, calls = run_complete(cfg, prompt, [claude])
    assert model.score == 2
    assert [(c.attempt, c.ok) for c in calls] == [(1, False), (2, True)]
    assert claude.inputs[0] == "INPUT"
    assert claude.inputs[1].startswith("INPUT")
    assert "FAILED VALIDATION" in claude.inputs[1] and "score" in claude.inputs[1]


def test_two_failures_without_fallback_raise(cfg, prompt):
    assert cfg.llm.fallback is False
    claude = Scripted("claude", ["not json", '{"answer": 1}'])
    other = Scripted("local", ['{"answer": "x", "score": 1}'])
    with pytest.raises(LLMError) as e:
        run_complete(cfg, prompt, [claude, other])
    assert e.value.code == ErrorCode.LLM_INVALID_OUTPUT
    assert other.inputs == []  # fallback off: second backend never called


def test_fallback_after_two_invalid_replies(cfg, prompt):
    cfg.llm.fallback = True
    claude = Scripted("claude", ["not json", "still not json"])
    other = Scripted("local", ['{"answer": "x", "score": 9}'])
    model, calls = run_complete(cfg, prompt, [claude, other])
    assert model.score == 9
    assert [(c.backend, c.attempt, c.ok) for c in calls] == [("claude", 1, False), ("claude", 2, False), ("local", 1, True)]


def test_backend_error_skips_retry_and_falls_back(cfg, prompt):
    cfg.llm.fallback = True
    claude = Scripted("claude", [LLMError(ErrorCode.LLM_TIMEOUT, "slow")])
    other = Scripted("local", ['{"answer": "x", "score": 3}'])
    model, calls = run_complete(cfg, prompt, [claude, other])
    assert model.score == 3
    assert len(claude.inputs) == 1  # no retry of the same backend after a crash/timeout


def test_unknown_engine(cfg, prompt):
    with pytest.raises(LLMError) as e:
        run_complete(cfg, prompt, [Scripted("claude", [])], engine="nope")
    assert e.value.code == ErrorCode.CONFIG_ERROR


def test_claude_backend_sends_images_as_stream_json(cfg, tmp_path):
    img = tmp_path / "f.jpg"
    img.write_bytes(b"\xff\xd8jpegbytes")
    seen = {}

    def fake_run(cmd, **kw):
        seen["cmd"], seen["input"] = cmd, kw["input"]
        result = json.loads(envelope('{"answer":"ok","score":3}')) | {"type": "result"}
        lines = [json.dumps({"type": "system", "subtype": "init"}), json.dumps(result)]
        return subprocess.CompletedProcess(cmd, 0, stdout="\n".join(lines), stderr="")

    reply = ClaudeBackend(cfg.llm.claude, runner=fake_run, exe="claude").raw("SYS", "look at this", [img])
    cmd = seen["cmd"]
    assert cmd[cmd.index("--input-format") + 1] == "stream-json" and cmd[cmd.index("--output-format") + 1] == "stream-json"
    assert cmd.count("--output-format") == 1 and cmd[cmd.index("--tools") + 1] == ""
    content = json.loads(seen["input"])["message"]["content"]
    assert content[0] == {"type": "text", "text": "look at this"} and content[1]["source"]["media_type"] == "image/jpeg"
    assert extract_json(reply.text) == {"answer": "ok", "score": 3}
