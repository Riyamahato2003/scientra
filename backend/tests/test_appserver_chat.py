"""Deterministic tests for the Luna App Server transport boundary."""

from __future__ import annotations

import io
import json
import time
from types import SimpleNamespace

import pytest
from langchain_core.messages import HumanMessage
from langchain_core.tools import StructuredTool

import app.appserver_chat as appserver_chat
from app.appserver_chat import (
    AppServerProtocolError,
    CodexAppServerChatModel,
    InferenceRecord,
    _mcp_enabled_override,
    _safe_error_summary,
)


def _probe(payload: str) -> str:
    """Return a transport-only acknowledgement."""
    return payload


def test_arguments_json_schema_and_tool_call_parsing(monkeypatch) -> None:
    record = InferenceRecord(
        model="gpt-6-luna",
        provider="openai",
        effort="medium",
        thread_id="thread-test",
        turn_id="turn-test",
        input_tokens=10,
        output_tokens=5,
        total_tokens=15,
        content_tokens=5,
    )

    def fake_invoke(self, **kwargs):
        schema = kwargs["output_schema"]
        assert schema["properties"]["arguments_json"] == {"type": "string"}
        assert "arguments" not in schema["properties"]
        return (
            json.dumps(
                {
                    "kind": "tool_call",
                    "name": "probe",
                    "arguments_json": '{"payload":"transport-ok"}',
                    "content": "",
                }
            ),
            record,
        )

    monkeypatch.setattr(CodexAppServerChatModel, "_invoke_app_server", fake_invoke)
    model = CodexAppServerChatModel(allowed_tool_names=("probe",), max_inference_turns=1)
    bound = model.bind_tools([StructuredTool.from_function(_probe, name="probe")])

    response = bound.invoke([HumanMessage(content="Call the probe tool with transport-ok.")])

    assert response.tool_calls[0]["name"] == "probe"
    assert response.tool_calls[0]["args"] == {"payload": "transport-ok"}
    assert model.usage_ledger.summary()["attempted_turns"] == 1
    assert model.usage_ledger.summary()["inference_turns"] == 1


def test_unbound_tool_response_is_rejected(monkeypatch) -> None:
    record = InferenceRecord(
        model="gpt-6-luna",
        provider="openai",
        effort="medium",
        thread_id="thread-test",
        turn_id="turn-test",
        input_tokens=None,
        output_tokens=None,
        total_tokens=None,
        content_tokens=None,
    )

    def fake_invoke(self, **kwargs):
        del self, kwargs
        return (
            json.dumps(
                {
                    "kind": "tool_call",
                    "name": "filesystem_write",
                    "arguments_json": "{}",
                    "content": "",
                }
            ),
            record,
        )

    monkeypatch.setattr(CodexAppServerChatModel, "_invoke_app_server", fake_invoke)
    model = CodexAppServerChatModel(allowed_tool_names=("probe",), max_inference_turns=1)
    bound = model.bind_tools([StructuredTool.from_function(_probe, name="probe")])

    try:
        bound.invoke([HumanMessage(content="Do not call an unbound tool.")])
    except AppServerProtocolError as exc:
        assert "unbound tool" in str(exc)
    else:
        raise AssertionError("unbound tool response should be rejected")


def test_unbound_model_still_accepts_plain_final_response(monkeypatch) -> None:
    record = InferenceRecord(
        model="gpt-6-luna",
        provider="openai",
        effort="medium",
        thread_id="thread-test",
        turn_id="turn-test",
        input_tokens=None,
        output_tokens=None,
        total_tokens=None,
        content_tokens=None,
    )

    def fake_invoke(self, **kwargs):
        del self
        schema = kwargs["output_schema"]
        assert schema["properties"]["kind"]["enum"] == ["tool_call", "final"]
        return (
            json.dumps(
                {
                    "kind": "final",
                    "name": "",
                    "arguments_json": "{}",
                    "content": "Interpretation complete.",
                }
            ),
            record,
        )

    monkeypatch.setattr(CodexAppServerChatModel, "_invoke_app_server", fake_invoke)
    model = CodexAppServerChatModel(allowed_tool_names=(), max_inference_turns=1)
    response = model.invoke([HumanMessage(content="Return a plain interpretation.")])

    assert response.content == "Interpretation complete."


def test_error_summary_classifies_without_persisting_message() -> None:
    summary = _safe_error_summary(
        {
            "type": "invalid_request_error",
            "code": "invalid_json_schema",
            "status": 400,
            "message": "Invalid schema for response with prompt content that must not be stored",
        }
    )

    assert summary == {
        "category": "invalid_schema",
        "type": "invalid_request_error",
        "code": "invalid_json_schema",
        "status": 400,
    }
    assert all("prompt" not in str(value) for value in summary.values())


def test_mcp_disable_override_uses_valid_bare_key() -> None:
    assert _mcp_enabled_override("hermes-tools") == "mcp_servers.hermes-tools.enabled=false"


def _mock_app_server_protocol(monkeypatch, tmp_path, events, *, turn_start_delay=0.0):
    process = SimpleNamespace(stdin=io.StringIO(), poll=lambda: 0)
    monkeypatch.setattr(appserver_chat.shutil, "which", lambda _name: "/fake/codex")
    monkeypatch.setattr(
        appserver_chat.subprocess,
        "run",
        lambda *args, **kwargs: SimpleNamespace(returncode=0, stdout="chatgpt", stderr=""),
    )
    monkeypatch.setattr(
        appserver_chat.subprocess,
        "Popen",
        lambda *args, **kwargs: process,
    )
    monkeypatch.setattr(appserver_chat, "_send", lambda *args, **kwargs: None)
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex-home"))
    monkeypatch.setattr(
        appserver_chat,
        "_request",
        lambda _process, _request_id, method, _params, **kwargs: _mock_request(
            method, kwargs, turn_start_delay
        ),
    )
    iterator = iter(events)

    def read_message(_process, timeout):
        assert timeout > 0
        try:
            return next(iterator)
        except StopIteration:
            raise TimeoutError("synthetic no event") from None

    monkeypatch.setattr(appserver_chat, "_read_message", read_message)


def _mock_request(method, kwargs, delay):
    if method == "initialize":
        return {"userAgent": "scientra-deep-agent/0.1.0"}
    if method == "model/list":
        return {"data": [{"id": "gpt-6-luna"}]}
    if method == "thread/start":
        return {
            "model": "gpt-6-luna",
            "modelProvider": "openai",
            "thread": {"id": "thread-1"},
        }
    if method == "turn/start":
        if kwargs.get("on_sent") is not None:
            kwargs["on_sent"]()
        if delay:
            time.sleep(delay)
        return {}
    raise AssertionError(f"unexpected App Server request: {method}")


def _run_mock_protocol(monkeypatch, tmp_path, events, *, timeout_seconds=1, delay=0.0):
    _mock_app_server_protocol(monkeypatch, tmp_path, events, turn_start_delay=delay)
    model = CodexAppServerChatModel(timeout_seconds=timeout_seconds, max_inference_turns=1)
    return model._invoke_app_server(
        developer_instructions="offline mock",
        prompt_text="offline mock",
        output_schema={"type": "object"},
    )


def test_mock_protocol_rejects_cross_thread_usage_notification(monkeypatch, tmp_path):
    events = [
        {
            "method": "thread/tokenUsage/updated",
            "params": {
                "threadId": "other-thread",
                "turnId": "turn-1",
                "tokenUsage": {"last": {"totalTokens": 1}},
            },
        }
    ]
    with pytest.raises(AppServerProtocolError, match="another thread"):
        _run_mock_protocol(monkeypatch, tmp_path, events)


def test_mock_protocol_rejects_completion_for_different_turn(monkeypatch, tmp_path):
    events = [
        {
            "method": "thread/tokenUsage/updated",
            "params": {
                "threadId": "thread-1",
                "turnId": "turn-1",
                "tokenUsage": {"last": {"totalTokens": 1}},
            },
        },
        {
            "method": "turn/completed",
            "params": {
                "threadId": "thread-1",
                "turn": {"id": "turn-2", "status": "completed"},
            },
        },
    ]
    with pytest.raises(AppServerProtocolError, match="changed turn identity"):
        _run_mock_protocol(monkeypatch, tmp_path, events)


def test_mock_protocol_deadline_includes_turn_start_ack(monkeypatch, tmp_path):
    with pytest.raises(TimeoutError, match="exceeded the configured timeout"):
        _run_mock_protocol(monkeypatch, tmp_path, [], timeout_seconds=0.01, delay=0.03)


def test_mock_protocol_accepts_matching_turn_identity(monkeypatch, tmp_path):
    events = [
        {
            "method": "thread/tokenUsage/updated",
            "params": {
                "threadId": "thread-1",
                "turnId": "turn-1",
                "tokenUsage": {"last": {"inputTokens": 11, "outputTokens": 2, "totalTokens": 13}},
            },
        },
        {
            "method": "item/completed",
            "params": {
                "threadId": "thread-1",
                "turnId": "turn-1",
                "contentTokenCount": 2,
                "item": {"type": "agentMessage", "text": '{"ok":true}'},
            },
        },
        {
            "method": "turn/completed",
            "params": {
                "threadId": "thread-1",
                "turn": {"id": "turn-1", "status": "completed"},
            },
        },
    ]
    response, record = _run_mock_protocol(monkeypatch, tmp_path, events)
    assert json.loads(response) == {"ok": True}
    assert record.thread_id == "thread-1"
    assert record.turn_id == "turn-1"
