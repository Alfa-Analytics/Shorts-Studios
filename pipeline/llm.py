"""The ONE interface for LLM calls: complete(prompt_file, input_text, schema) -> model.

Stages never know which backend ran. Each backend's reply is validated against the
pydantic schema; on failure we retry once with the validation error appended, then
(if llm.fallback is true and another backend is registered) fall through to it.

Owner decision: Claude by default. `local` (LM Studio, OpenAI-compatible) is for owner-requested
test runs: llm.analyze_engine / llm.script_engine: local.

Every call is recorded (backend, attempt, cost) for the run log, and the full prompt /
input / reply is written to runs/<id>/llm/ for prompt debugging.
"""

from __future__ import annotations

import base64
import contextvars
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Protocol, TypeVar

from pydantic import BaseModel, ValidationError

from pipeline import PROMPTS_DIR
from pipeline.config import ClaudeCfg, Config
from pipeline.errors import ErrorCode, PipelineError

T = TypeVar("T", bound=BaseModel)


class LLMError(PipelineError):
    pass


@dataclass
class RawReply:
    text: str
    cost_usd: float | None = None
    usage: dict[str, Any] = field(default_factory=dict)


@dataclass
class CallRecord:
    prompt_file: str
    backend: str
    attempt: int
    ok: bool
    duration_s: float
    cost_usd: float | None = None
    usage: dict[str, Any] = field(default_factory=dict)
    error: str | None = None


# The runner sets these per stage; complete() appends to / writes into them.
call_log: contextvars.ContextVar[list[CallRecord] | None] = contextvars.ContextVar("call_log", default=None)
debug_dir: contextvars.ContextVar[Path | None] = contextvars.ContextVar("debug_dir", default=None)


class Backend(Protocol):
    name: str

    def raw(self, system_prompt: str, user_input: str, images: list[Path] | None = None) -> RawReply: ...


# ---------------------------------------------------------------------------
# Reply parsing (shared by all backends)
# ---------------------------------------------------------------------------

_FENCE_RE = re.compile(r"^\s*```[a-zA-Z0-9_-]*\s*\n(.*?)\n?\s*```\s*$", re.DOTALL)


def strip_code_fences(text: str) -> str:
    m = _FENCE_RE.match(text)
    return m.group(1) if m else text.strip()


def extract_json(text: str) -> Any:
    """Parse JSON from a model reply: tolerate code fences and stray prose around one object."""
    body = strip_code_fences(text)
    try:
        return json.loads(body)
    except json.JSONDecodeError:
        pass
    start = body.find("{")
    end = body.rfind("}")
    if start != -1 and end > start:
        try:
            return json.loads(body[start : end + 1])
        except json.JSONDecodeError:
            pass
    raise ValueError(f"reply is not valid JSON (first 200 chars: {body[:200]!r})")


def parse_claude_envelope(stdout: str) -> RawReply:
    """`claude -p --output-format json` prints one JSON envelope; the answer is in `result`."""
    try:
        env = json.loads(stdout)
    except json.JSONDecodeError as e:
        raise LLMError(ErrorCode.LLM_ERROR, f"claude printed a non-JSON envelope: {stdout[:300]!r}") from e
    if not isinstance(env, dict):
        raise LLMError(ErrorCode.LLM_ERROR, f"unexpected claude envelope: {stdout[:300]!r}")
    if env.get("is_error") or env.get("subtype") not in (None, "success"):
        raise LLMError(
            ErrorCode.LLM_ERROR,
            f"claude returned an error: subtype={env.get('subtype')} "
            f"api_error_status={env.get('api_error_status')} result={str(env.get('result'))[:300]!r}",
        )
    result = env.get("result")
    if not isinstance(result, str):
        raise LLMError(ErrorCode.LLM_ERROR, "claude envelope has no string `result` field")
    usage = env.get("usage") or {}
    return RawReply(
        text=result,
        cost_usd=env.get("total_cost_usd"),
        usage={
            k: usage.get(k)
            for k in ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
            if k in usage
        }
        | {"duration_ms": env.get("duration_ms"), "num_turns": env.get("num_turns")},
    )


# ---------------------------------------------------------------------------
# Claude backend: headless Claude Code (`claude -p`)
# ---------------------------------------------------------------------------


def find_claude_exe() -> str | None:
    """Locate the real claude executable (on Windows, skip npm's .cmd/.ps1 shims)."""
    exe = shutil.which("claude.exe") if os.name == "nt" else None
    if exe:
        return exe
    shim = shutil.which("claude")
    if shim and os.name == "nt":
        native = Path(shim).parent / "node_modules" / "@anthropic-ai" / "claude-code" / "bin" / "claude.exe"
        if native.exists():
            return str(native)
    return shim


Runner = Callable[..., subprocess.CompletedProcess]


CLAUDE_SLOTS = threading.BoundedSemaphore(8)  # shorts are designed and drawn in parallel; this caps the claude processes


class ClaudeBackend:
    name = "claude"

    def __init__(self, cfg: ClaudeCfg, *, runner: Runner = subprocess.run, exe: str | None = None) -> None:
        self.cfg = cfg
        self.runner = runner
        self.exe = exe

    def command(self, system_prompt_file: str) -> list[str]:
        exe = self.exe or find_claude_exe()
        if not exe:
            raise LLMError(ErrorCode.LLM_ERROR, "`claude` CLI not found on PATH (npm i -g @anthropic-ai/claude-code)")
        return [
            exe, "-p",
            "--model", self.cfg.model,
            "--output-format", "json",
            "--max-turns", "1",
            "--tools", "",               # no tools at all (--allowedTools only auto-approves)
            "--strict-mcp-config",       # don't start the user's MCP servers
            "--no-session-persistence",
            "--system-prompt-file", system_prompt_file,
        ]  # fmt: skip

    def raw(self, system_prompt: str, user_input: str, images: list[Path] | None = None) -> RawReply:
        # Prompt goes in a file and input on stdin: no argv length/quoting limits (Windows).
        # With images, the input is one stream-json user message: the text, then each image (base64), still no tools.
        cmd_extra, stdin = [], user_input
        if images:
            cmd_extra = ["--input-format", "stream-json", "--output-format", "stream-json", "--verbose"]
            stdin = json.dumps({"type": "user", "message": {"role": "user", "content": [{"type": "text", "text": user_input}] + [
                {"type": "image", "source": {"type": "base64", "media_type": _media_type(i), "data": base64.b64encode(Path(i).read_bytes()).decode()}}
                for i in images]}}) + chr(10)  # fmt: skip
        with CLAUDE_SLOTS, tempfile.TemporaryDirectory(prefix="pipeline-claude-") as tmp:  # at most 8 claude processes at once
            sp = Path(tmp) / "system_prompt.md"
            sp.write_text(system_prompt, encoding="utf-8")
            cmd = self.command(str(sp))
            if images:
                i = cmd.index("--output-format")
                cmd = cmd[:i] + cmd[i + 2 :] + cmd_extra
            try:
                proc = self.runner(
                    cmd,
                    input=stdin,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=self.cfg.timeout_s,
                    cwd=tmp,  # neutral cwd: don't pick up this repo's CLAUDE.md
                    env=_claude_env(),
                )
            except subprocess.TimeoutExpired as e:
                raise LLMError(ErrorCode.LLM_TIMEOUT, f"claude did not answer within {self.cfg.timeout_s}s") from e
        if proc.returncode != 0 and not proc.stdout.strip():
            raise LLMError(ErrorCode.LLM_ERROR, f"claude exited {proc.returncode}: {proc.stderr.strip()[:500]}")
        if images:  # stream-json: one JSON object per line; the last `result` line is the usual envelope
            res = [ln for ln in proc.stdout.splitlines() if ln.startswith("{") and '"type":"result"' in ln.replace(" ", "")]
            if not res:
                raise LLMError(ErrorCode.LLM_ERROR, f"claude printed no result line: {proc.stdout[-300:]!r}")
            return parse_claude_envelope(res[-1])
        return parse_claude_envelope(proc.stdout)


def _media_type(path) -> str:
    return {".png": "image/png", ".webp": "image/webp", ".gif": "image/gif"}.get(Path(path).suffix.lower(), "image/jpeg")


def _claude_env() -> dict[str, str]:
    env = dict(os.environ)
    # Only use API-key billing if the user put a key in .env / the environment on purpose.
    if not env.get("ANTHROPIC_API_KEY"):
        env.pop("ANTHROPIC_API_KEY", None)
    return env


# ---------------------------------------------------------------------------
# Local backend: an OpenAI-compatible server (LM Studio) with a model the owner loaded
# ---------------------------------------------------------------------------


def find_codex_exe(configured: str = "") -> str | None:
    """codex on PATH, else the newest one bundled with the VS Code ChatGPT extension."""
    if configured and Path(configured).exists():
        return configured
    exe = shutil.which("codex")
    if exe:
        return exe
    found = sorted(Path.home().glob(".vscode/extensions/openai.chatgpt-*/bin/*/codex.exe"), key=lambda p: p.stat().st_mtime, reverse=True)
    return str(found[0]) if found else None


def codex_signed_in(exe: str | None) -> bool:
    if not exe:
        return False
    try:
        out = subprocess.run([exe, "login", "status"], capture_output=True, text=True, timeout=30, encoding="utf-8", errors="replace")
    except (OSError, subprocess.TimeoutExpired):
        return False
    text = (out.stdout + out.stderr).lower()
    return out.returncode == 0 and "not logged in" not in text


def codex_models(exe: str | None) -> list[dict]:
    """The models this Codex sign-in can use (`codex debug models`, the ones Codex itself lists), best first."""
    if not exe:
        return []
    try:
        out = subprocess.run([exe, "debug", "models"], capture_output=True, text=True, timeout=60, encoding="utf-8", errors="replace")
        data = json.loads(out.stdout)
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return []
    models = data.get("models", data) if isinstance(data, dict) else data
    listed = [m for m in models if isinstance(m, dict) and m.get("slug") and m.get("visibility", "list") == "list"]
    return [{"id": m["slug"], "name": m.get("display_name") or m["slug"], "about": m.get("description") or "",
             "vision": "image" in (m.get("input_modalities") or [])} for m in sorted(listed, key=lambda m: m.get("priority", 99))]  # fmt: skip


CODEX_SLOTS = threading.BoundedSemaphore(4)


class CodexBackend:
    """`codex exec` in an empty temp folder with a read-only sandbox: the system prompt + input go in on stdin, the
    final answer comes back through --output-last-message. It is told not to run commands; it has nothing to edit."""

    name = "codex"

    def __init__(self, cfg, *, runner: Runner = subprocess.run) -> None:
        self.cfg, self.runner = cfg, runner

    def raw(self, system_prompt: str, user_input: str, images: list[Path] | None = None) -> RawReply:
        exe = find_codex_exe(self.cfg.exe)
        if not exe:
            raise LLMError(ErrorCode.CONFIG_ERROR, "codex is not installed (VS Code ChatGPT extension or the codex CLI)")
        prompt = (f"{system_prompt}\n\n---\nINPUT\n{user_input}\n\n---\nAnswer with the final JSON only, no commentary. "
                  "Do not run any commands and do not create or edit files: everything you need is above.")  # fmt: skip
        t0 = time.monotonic()
        with CODEX_SLOTS, tempfile.TemporaryDirectory(prefix="pipeline-codex-") as tmp:
            out = Path(tmp) / "answer.txt"
            cmd = [exe, "exec", "--skip-git-repo-check", "--ephemeral", "--sandbox", "read-only", "--ignore-rules", "--color", "never",
                   "-C", tmp, "-o", str(out)]  # fmt: skip
            if self.cfg.model:
                cmd += ["-m", self.cfg.model]
            for i in images or []:
                cmd += ["-i", str(i)]
            cmd.append("-")  # the prompt comes on stdin
            try:
                proc = self.runner(cmd, input=prompt, capture_output=True, text=True, encoding="utf-8", errors="replace",
                                   timeout=self.cfg.timeout_s, cwd=tmp)  # fmt: skip
            except subprocess.TimeoutExpired as e:
                raise LLMError(ErrorCode.LLM_TIMEOUT, f"codex did not answer within {self.cfg.timeout_s}s") from e
            text = out.read_text(encoding="utf-8") if out.exists() else ""
        if proc.returncode != 0 or not text.strip():
            msg = (proc.stderr or proc.stdout or "").strip()[-500:]
            if "login" in msg.lower() or "auth" in msg.lower():
                msg = "codex is not signed in (sign in from the ChatGPT panel in VS Code, or run `codex login`): " + msg
            raise LLMError(ErrorCode.LLM_ERROR, f"codex exited {proc.returncode}: {msg}")
        return RawReply(text=text, cost_usd=0.0, usage={"duration_ms": int((time.monotonic() - t0) * 1000)})


def engine_for(cfg, part: str) -> str:
    """The model for one part of the pipeline (config llm.<part>_engine; empty later parts follow script_engine)."""
    f = getattr(cfg.llm, "engine_for", None)
    return f(part) if callable(f) else getattr(cfg.llm, f"{part}_engine", None) or getattr(cfg.llm, "script_engine", "claude")


def lmstudio_models(base_url: str = "http://127.0.0.1:1234/v1", timeout: float = 4) -> list[dict]:
    """LM Studio's models with their state (loaded / not-loaded) and type (llm / vlm / embeddings), from its REST API
    (/api/v0/models); [] when LM Studio is not running. Reading this never loads anything."""
    import urllib.request

    root = base_url.rstrip("/").removesuffix("/v1")
    try:
        with urllib.request.urlopen(root + "/api/v0/models", timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8")).get("data", [])
    except (OSError, ValueError):
        return []


def lmstudio_state(base_url: str, model: str) -> str | None:
    """"loaded", "not-loaded", or None (unknown: LM Studio unreachable or an older server without /api/v0)."""
    return next((m.get("state") for m in lmstudio_models(base_url) if m.get("id") == model), None)


class LocalBackend:
    """POST /v1/chat/completions (the model is loaded first if needed: pipeline/lmturn.py). Reasoning models put their thinking in
    `reasoning_content`; the answer is `content`. Images go in as base64 data URLs (vision models)."""

    name = "local"
    takes_schema = True

    def __init__(self, cfg) -> None:
        self.cfg = cfg

    def _post(self, body: dict) -> dict:
        import urllib.error
        import urllib.request

        req = urllib.request.Request(self.cfg.base_url.rstrip("/") + "/chat/completions", data=json.dumps(body).encode("utf-8"),
                                     headers={"Content-Type": "application/json"}, method="POST")  # fmt: skip
        try:
            with urllib.request.urlopen(req, timeout=self.cfg.timeout_s) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            raise LLMError(ErrorCode.LLM_ERROR, f"local model HTTP {e.code}: {e.read().decode('utf-8', 'replace')[:400]}") from e
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise LLMError(ErrorCode.LLM_TIMEOUT if isinstance(e, TimeoutError) else ErrorCode.LLM_ERROR,
                           f"local model at {self.cfg.base_url} did not answer: {e}") from e  # fmt: skip

    def raw(self, system_prompt: str, user_input: str, images: list[Path] | None = None, schema: type[BaseModel] | None = None,
            prompt_file: str | None = None) -> RawReply:  # fmt: skip
        """OWNER 2026-12-07: the model is loaded when it is not (pipeline/lmturn.py), never while a GPU worker runs."""
        from pipeline import lmturn

        try:
            with lmturn.llm_turn(self.cfg, self.cfg.model):
                return self._raw(system_prompt, user_input, images, schema, prompt_file)
        except lmturn.LoadError as e:
            raise LLMError(ErrorCode.CONFIG_ERROR, str(e)) from e

    def _raw(self, system_prompt: str, user_input: str, images: list[Path] | None, schema: type[BaseModel] | None,
             prompt_file: str | None) -> RawReply:  # fmt: skip
        content: Any = user_input
        if images:
            content = [{"type": "text", "text": user_input}] + [
                {"type": "image_url", "image_url": {"url": f"data:{_media_type(i)};base64,{base64.b64encode(Path(i).read_bytes()).decode()}"}}
                for i in images]  # fmt: skip
        body: dict[str, Any] = {"model": self.cfg.model, "messages": [{"role": "system", "content": system_prompt}, {"role": "user", "content": content}],
                                "max_tokens": self.cfg.max_tokens, "temperature": self.cfg.temperature, "stream": False}  # fmt: skip
        if not self.cfg.thinking or (prompt_file and Path(prompt_file).name in self.cfg.thinking_off_for):
            body["reasoning_effort"] = "none"
        t0 = time.monotonic()
        if schema is not None and self.cfg.json_schema:
            try:
                out = self._post(body | {"response_format": {"type": "json_schema", "json_schema": {
                    "name": schema.__name__, "strict": True, "schema": schema.model_json_schema()}}})  # fmt: skip
            except LLMError as e:
                if "HTTP 4" not in str(e):
                    raise
                out = self._post(body)  # the server refused the schema: free text, validated as usual
        else:
            out = self._post(body)
        try:
            msg = out["choices"][0]["message"]
        except (KeyError, IndexError, TypeError) as e:
            raise LLMError(ErrorCode.LLM_ERROR, f"unexpected local reply: {str(out)[:300]}") from e
        text = msg.get("content") or ""
        usage = out.get("usage") or {}
        if not text.strip():
            raise LLMError(ErrorCode.LLM_ERROR, f"local model returned no answer (finish_reason={out['choices'][0].get('finish_reason')}, "
                                                f"{usage.get('completion_tokens')} tokens, likely all spent thinking)")  # fmt: skip
        return RawReply(text=text, cost_usd=0.0, usage={"input_tokens": usage.get("prompt_tokens"), "output_tokens": usage.get("completion_tokens"),
                                                         "duration_ms": int((time.monotonic() - t0) * 1000)})  # fmt: skip


# ---------------------------------------------------------------------------
# Backend registry + complete()
# ---------------------------------------------------------------------------

BackendFactory = Callable[[Config], Backend]
BACKENDS: dict[str, BackendFactory] = {
    "claude": lambda cfg: ClaudeBackend(cfg.llm.claude),
    "codex": lambda cfg: CodexBackend(cfg.llm.codex),
    "local": lambda cfg: LocalBackend(cfg.llm.local),
}


def render_prompt(prompt_file: str | Path, schema: type[BaseModel], variables: dict[str, Any] | None = None) -> str:
    path = Path(prompt_file)
    if not path.is_absolute():
        path = PROMPTS_DIR / path
    if not path.exists():
        raise LLMError(ErrorCode.CONFIG_ERROR, f"prompt file not found: {path}")
    text = path.read_text(encoding="utf-8")
    for key, val in (variables or {}).items():
        text = text.replace("{{" + key + "}}", str(val))
    leftover = re.findall(r"\{\{(\w+)\}\}", text)
    if leftover:
        raise LLMError(ErrorCode.CONFIG_ERROR, f"{path.name}: unfilled placeholders {leftover}")
    schema_json = json.dumps(schema.model_json_schema(), indent=1)
    return (
        f"{text.rstrip()}\n\n## Output format\n"
        "Reply with ONLY one JSON object: no prose before or after it, no markdown code fences. "
        f"It must validate against this JSON Schema:\n\n{schema_json}\n"
    )


def _retry_input(user_input: str, reply_text: str, error: str) -> str:
    return (
        f"{user_input}\n\n---\nYOUR PREVIOUS REPLY FAILED VALIDATION.\nError:\n{error}\n\n"
        f"Previous reply (truncated):\n{reply_text[:3000]}\n\n"
        "Return the corrected JSON object only."
    )


def _validate(schema: type[T], text: str) -> T:
    data = extract_json(text)
    return schema.model_validate(data)


def complete(
    prompt_file: str | Path,
    input_text: str,
    schema: type[T],
    *,
    engine: str = "claude",
    config: Config | None = None,
    variables: dict[str, Any] | None = None,
    backends: dict[str, BackendFactory] | None = None,
    images: list[Path] | None = None,
) -> T:
    from pipeline.config import load_config

    config = config or load_config()
    registry = backends if backends is not None else BACKENDS
    engine, _, model = (engine or "claude").partition(":")  # "local:<LM Studio model id>" = the local backend with that model
    if engine not in registry:
        raise LLMError(ErrorCode.CONFIG_ERROR, f"unknown LLM engine {engine!r}; registered: {sorted(registry)}")
    if model and engine in ("local", "codex", "claude"):  # "claude:sonnet" = Claude with that model
        config = config.model_copy(deep=True)
        getattr(config.llm, engine).model = model
    order = [engine] + ([n for n in registry if n != engine] if config.llm.fallback else [])
    system_prompt = render_prompt(prompt_file, schema, variables)
    errors: list[str] = []

    for name in order:
        backend = registry[name](config)
        user_input = input_text
        for attempt in (1, 2):
            t0 = time.monotonic()
            reply: RawReply | None = None
            try:
                kw = {"schema": schema, "prompt_file": str(prompt_file)} if getattr(backend, "takes_schema", False) else {}
                reply = backend.raw(system_prompt, user_input, images, **kw) if images else backend.raw(system_prompt, user_input, **kw)
                _dump(prompt_file, name, attempt, system_prompt, user_input, reply.text)
                model = _validate(schema, reply.text)
            except (ValueError, ValidationError) as e:  # bad JSON or schema mismatch: retry
                err = str(e)
                _record(prompt_file, name, attempt, False, t0, reply, err)
                errors.append(f"{name} attempt {attempt}: {err[:500]}")
                user_input = _retry_input(input_text, reply.text if reply else "", err)
                continue
            except LLMError as e:  # backend failure (timeout, auth, crash): no point retrying same prompt
                _record(prompt_file, name, attempt, False, t0, reply, str(e))
                errors.append(f"{name} attempt {attempt}: {e}")
                break
            _record(prompt_file, name, attempt, True, t0, reply, None)
            return model

    raise LLMError(
        ErrorCode.LLM_INVALID_OUTPUT,
        f"no backend produced valid {schema.__name__} for {Path(prompt_file).name}:\n  " + "\n  ".join(errors),
    )


def _record(prompt_file, backend, attempt, ok, t0, reply: RawReply | None, error) -> None:
    rec = CallRecord(
        prompt_file=Path(prompt_file).name,
        backend=backend,
        attempt=attempt,
        ok=ok,
        duration_s=round(time.monotonic() - t0, 2),
        cost_usd=reply.cost_usd if reply else None,
        usage=reply.usage if reply else {},
        error=error,
    )
    log = call_log.get()
    if log is not None:
        log.append(rec)


def _dump(prompt_file, backend, attempt, system_prompt, user_input, reply_text) -> None:
    d = debug_dir.get()
    if d is None:
        return
    d.mkdir(parents=True, exist_ok=True)
    stem = f"{Path(prompt_file).stem}.{backend}.a{attempt}"
    (d / f"{stem}.system.md").write_text(system_prompt, encoding="utf-8")
    (d / f"{stem}.input.txt").write_text(user_input, encoding="utf-8")
    (d / f"{stem}.reply.txt").write_text(reply_text, encoding="utf-8")
