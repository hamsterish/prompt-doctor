from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
from typing import Any

import anthropic


class JudgeError(RuntimeError):
    pass


class JudgeStopped(JudgeError):
    pass


# Explicit breakpoint on the stable prefix (system + tools). Do not mark the
# per-file user message: automatic caching would write a new entry every file.
CACHE_CONTROL = {"type": "ephemeral", "ttl": "1h"}

# `judge.model` / `judge.worker_model` are Claude Code CLI aliases ("opus",
# "sonnet", ...) — the CLI backend accepts those directly. The Anthropic API
# does not: it needs a concrete model id. This is the default alias -> api
# model id mapping for backend "api"; `judge.api_models` in config overrides
# or extends it (e.g. to point at a LiteLLM gateway's own model names).
DEFAULT_API_MODEL_ALIASES: dict[str, str] = {
    "opus": "claude-opus-5",
    "sonnet": "claude-sonnet-5",
    "haiku": "claude-haiku-4-5",
    "fable": "claude-fable-5",
}


def resolve_api_model(model: str, *, aliases: dict[str, str] | None = None) -> str:
    table = {**DEFAULT_API_MODEL_ALIASES, **(aliases or {})}
    return table.get(model, model)


def cli_command(
    *,
    binary: str,
    system: str,
    schema: str,
    model: str,
    effort: str,
) -> list[str]:
    return [
        binary,
        "--print",
        "--output-format",
        "json",
        "--json-schema",
        schema,
        "--system-prompt",
        system,
        "--model",
        model,
        "--effort",
        effort,
        "--disable-slash-commands",
        "--permission-mode",
        "dontAsk",
        "--no-session-persistence",
        "--no-chrome",
        "--safe-mode",
    ]


def _kill_process(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            proc.kill()
        except OSError:
            return
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()


def extract_cli_payload(raw: str) -> dict[str, Any]:
    """Parse `claude -p --output-format json` into the structured object we asked for."""
    text = raw.strip()
    if not text:
        raise JudgeError("claude CLI returned empty output")
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise JudgeError(f"claude CLI output was not JSON: {exc}") from exc

    if isinstance(data, dict) and data.get("is_error"):
        raise JudgeError(str(data.get("result") or data.get("error") or "claude CLI reported an error"))

    if isinstance(data, dict) and isinstance(data.get("structured_output"), dict):
        return data["structured_output"]

    result = data.get("result", data) if isinstance(data, dict) else data
    if isinstance(result, str):
        snippet = result.strip()
        if snippet.startswith("```"):
            snippet = snippet.strip("`")
            snippet = snippet.removeprefix("json").strip()
        try:
            result = json.loads(snippet)
        except json.JSONDecodeError as exc:
            raise JudgeError(f"claude CLI result was not JSON: {exc}") from exc
    if not isinstance(result, dict):
        raise JudgeError("claude CLI result was not an object")
    return result


class Judge:
    def __init__(
        self,
        *,
        backend: str = "claude-cli",
        model: str = "opus",
        effort: str = "high",
        max_tokens: int = 16384,
        cli: str = "claude",
        cwd: str | None = None,
        api_key: str | None = None,
        base_url: str | None = None,
        timeout_s: int = 300,
        api_model_aliases: dict[str, str] | None = None,
    ) -> None:
        self.backend = backend
        self.model = model
        self.effort = effort
        self.max_tokens = max_tokens
        self.cli = cli
        self.cwd = cwd
        self.timeout_s = timeout_s
        self.control = None
        self._client: anthropic.Anthropic | None = None
        if backend == "api":
            if not api_key:
                raise JudgeError(
                    "judge.backend is api but no ANTHROPIC_API_KEY is set. "
                    "Leave backend as claude-cli to use your Claude Code login."
                )
            # The CLI accepts the bare alias ("opus"/"sonnet"/...); the API needs
            # a concrete model id, so resolve it here and keep using that id.
            self.model = resolve_api_model(model, aliases=api_model_aliases)
            kwargs: dict[str, Any] = {"api_key": api_key}
            if base_url:
                kwargs["base_url"] = base_url
            self._client = anthropic.Anthropic(**kwargs)

    def complete_tool(self, *, system: str, user: str, tool: dict[str, Any]) -> dict[str, Any]:
        if self.backend == "api":
            return self._complete_api(system=system, user=user, tool=tool)
        return self._complete_cli(system=system, user=user, tool=tool)

    def _complete_cli(self, *, system: str, user: str, tool: dict[str, Any]) -> dict[str, Any]:
        binary = shutil.which(self.cli) or self.cli
        if not shutil.which(self.cli) and not os.path.isfile(binary):
            raise JudgeError(
                f"{self.cli} is not on PATH. Prompt Doctor uses your Claude Code login "
                f"(the same `claude` you already use). Install Claude Code or set judge.cli."
            )
        schema = json.dumps(tool.get("input_schema") or {"type": "object"})
        cmd = cli_command(
            binary=binary,
            system=system,
            schema=schema,
            model=self.model,
            effort=self.effort,
        )
        env = os.environ.copy()
        # A console API key, if one is hanging around, shadows the Claude Code login.
        env.pop("ANTHROPIC_API_KEY", None)
        # Subscription already uses 1h; keep it if the audit pauses past 5 minutes.
        env.setdefault("ENABLE_PROMPT_CACHING_1H", "1")
        try:
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                cwd=self.cwd,
                env=env,
                start_new_session=True,
            )
        except FileNotFoundError as exc:
            raise JudgeError(
                f"{self.cli} is not on PATH. Prompt Doctor uses your Claude Code login."
            ) from exc
        if self.control is not None:
            self.control.attach(proc)
        try:
            stdout, stderr = proc.communicate(input=user, timeout=self.timeout_s)
        except subprocess.TimeoutExpired as exc:
            _kill_process(proc)
            raise JudgeError(f"claude CLI timed out after {self.timeout_s}s") from exc
        finally:
            if self.control is not None:
                self.control.detach(proc)
        blob = (stdout or "").strip() or (stderr or "").strip()
        if proc.returncode and proc.returncode < 0:
            raise JudgeStopped("audit stopped")
        if proc.returncode != 0:
            err = (stderr or stdout or "").strip()
            lowered = err.lower()
            if "stopped" in lowered or "killed" in lowered:
                raise JudgeStopped("audit stopped")
            if any(s in lowered for s in ("not logged in", "auth", "login", "unauthorized")):
                raise JudgeError(
                    "claude CLI is not logged in. In a terminal run `claude` and complete /login, "
                    "then retry the audit. Prompt Doctor uses that login, not an API key."
                )
            raise JudgeError(err or f"claude CLI exited {proc.returncode}")
        return extract_cli_payload(blob)

    def _complete_api(self, *, system: str, user: str, tool: dict[str, Any]) -> dict[str, Any]:
        assert self._client is not None
        kwargs: dict[str, Any] = {
            "model": self.model,
            "max_tokens": self.max_tokens,
            "system": [
                {
                    "type": "text",
                    "text": system,
                    "cache_control": dict(CACHE_CONTROL),
                }
            ],
            "tools": [tool],
            "tool_choice": {"type": "tool", "name": tool["name"]},
            "messages": [{"role": "user", "content": user}],
            "extra_body": {"effort": self.effort},
            # There is no subprocess to kill for this backend (see
            # ci.py's _KillSwitch), so this request timeout — not a
            # process kill — is what bounds an api-backend judge call.
            "timeout": self.timeout_s,
        }
        try:
            message = self._client.messages.create(**kwargs)
        except TypeError:
            kwargs.pop("extra_body", None)
            try:
                message = self._client.messages.create(**kwargs)
            except TypeError:
                kwargs["system"] = [
                    {"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}
                ]
                message = self._client.messages.create(**kwargs)
        for block in message.content:
            if getattr(block, "type", None) == "tool_use" and block.name == tool["name"]:
                inp = block.input
                if isinstance(inp, str):
                    return json.loads(inp)
                return dict(inp)
        raise JudgeError("judge returned no tool payload")
