from typing import ClassVar

import pytest

from prompt_doctor.llm import (
    CACHE_CONTROL,
    Judge,
    JudgeError,
    cli_command,
    extract_cli_payload,
    resolve_api_model,
)


def test_extract_cli_payload_from_wrapper():
    raw = """
    {"type":"result","is_error":false,"result":"{\\"n\\": 2}"}
    """
    assert extract_cli_payload(raw) == {"n": 2}


def test_extract_cli_payload_prefers_structured_output():
    raw = '{"is_error":false,"result":"{\\"n\\": 1}","structured_output":{"n":4}}'
    assert extract_cli_payload(raw) == {"n": 4}


def test_extract_cli_payload_already_object():
    raw = '{"type":"result","is_error":false,"result":{"scores":{"opus-5":{"efficiency":80,"bug":90}}}}'
    data = extract_cli_payload(raw)
    assert data["scores"]["opus-5"]["efficiency"] == 80


def test_extract_cli_payload_error():
    with pytest.raises(JudgeError, match="not logged in"):
        extract_cli_payload('{"is_error":true,"result":"not logged in"}')


def test_cli_command_keeps_stable_prefix_flags():
    cmd = cli_command(
        binary="claude",
        system="<rules>[]</rules>",
        schema="{}",
        model="sonnet",
        effort="high",
    )
    assert "--safe-mode" in cmd
    assert cmd[cmd.index("--system-prompt") + 1] == "<rules>[]</rules>"
    assert "--bare" not in cmd


def _fake_anthropic_client(monkeypatch, captured):
    class Block:
        type: ClassVar[str] = "tool_use"
        name: ClassVar[str] = "submit_audit"
        input: ClassVar[dict] = {"scores": {}, "findings": []}

    class FakeMessage:
        content: ClassVar[list] = [Block()]

    class FakeMessages:
        def create(self, **kwargs):
            captured.update(kwargs)
            return FakeMessage()

    class FakeClient:
        def __init__(self, **kwargs):
            self.messages = FakeMessages()

    monkeypatch.setattr("prompt_doctor.llm.anthropic.Anthropic", FakeClient)


def test_api_judge_caches_system_not_the_file(monkeypatch):
    captured = {}
    _fake_anthropic_client(monkeypatch, captured)
    judge = Judge(backend="api", api_key="sk-test", model="sonnet")
    payload = judge.complete_tool(
        system="stable rules",
        user="one file",
        tool={"name": "submit_audit", "input_schema": {"type": "object"}},
    )
    assert payload == {"scores": {}, "findings": []}
    block = captured["system"][0]
    assert block["text"] == "stable rules"
    assert block["cache_control"] == CACHE_CONTROL
    assert captured["messages"][0]["content"] == "one file"
    assert "cache_control" not in captured["messages"][0]


def test_resolve_api_model_maps_known_aliases():
    assert resolve_api_model("opus") == "claude-opus-5"
    assert resolve_api_model("sonnet") == "claude-sonnet-5"
    assert resolve_api_model("haiku") == "claude-haiku-4-5"
    assert resolve_api_model("fable") == "claude-fable-5"


def test_resolve_api_model_passes_through_unknown():
    assert resolve_api_model("claude-opus-5") == "claude-opus-5"
    assert resolve_api_model("some-litellm-name") == "some-litellm-name"


def test_resolve_api_model_config_override_wins():
    assert resolve_api_model("sonnet", aliases={"sonnet": "my-gateway-sonnet"}) == "my-gateway-sonnet"


def test_api_backend_resolves_alias_to_concrete_model_id(monkeypatch):
    captured = {}
    _fake_anthropic_client(monkeypatch, captured)
    judge = Judge(backend="api", api_key="sk-test", model="opus")
    assert judge.model == "claude-opus-5"
    judge.complete_tool(
        system="s", user="u", tool={"name": "submit_audit", "input_schema": {"type": "object"}}
    )
    assert captured["model"] == "claude-opus-5"


def test_api_backend_honours_config_override(monkeypatch):
    captured = {}
    _fake_anthropic_client(monkeypatch, captured)
    judge = Judge(
        backend="api",
        api_key="sk-test",
        model="sonnet",
        api_model_aliases={"sonnet": "litellm-sonnet-5"},
    )
    assert judge.model == "litellm-sonnet-5"


def test_cli_backend_keeps_alias_unresolved():
    judge = Judge(backend="claude-cli", model="opus")
    assert judge.model == "opus"
