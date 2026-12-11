"""Tests for WebSocket protocol message types."""

from __future__ import annotations

import json

import pytest
from claude_bridge.protocol import (
    ErrorResponse,
    PermissionRequestResponse,
    QuestionRaisedResponse,
    SessionInitResponse,
    SessionStartedResponse,
    TextDeltaResponse,
    ThinkingDeltaResponse,
    ToolResultResponse,
    ToolStartResponse,
    TurnCompleteResponse,
    parse_client_message,
    serialize_server_message,
)


class TestClientMessages:
    """Test parsing of client → server messages."""

    def test_parse_auth_message(self) -> None:
        raw = json.dumps({"type": "auth", "token": "jwt-token-123", "project_id": "proj-uuid"})
        msg = parse_client_message(raw)
        assert msg["type"] == "auth"
        assert msg["token"] == "jwt-token-123"
        assert msg["project_id"] == "proj-uuid"

    def test_parse_user_message(self) -> None:
        raw = json.dumps({"type": "user_message", "content": "explain the arch", "session_id": "sess-1"})
        msg = parse_client_message(raw)
        assert msg["type"] == "user_message"
        assert msg["content"] == "explain the arch"
        assert msg.get("session_id") == "sess-1"

    def test_parse_user_message_no_session(self) -> None:
        raw = json.dumps({"type": "user_message", "content": "hello"})
        msg = parse_client_message(raw)
        assert msg["type"] == "user_message"
        assert msg["content"] == "hello"
        assert msg.get("session_id") is None

    def test_parse_user_message_with_attachments(self) -> None:
        attachments = [
            {"data": "iVBORw0KGgo=", "mime_type": "image/png", "name": "screenshot.png"},
            {"data": "cHJpbnQoJ2hpJyk=", "mime_type": "text/x-python", "name": "script.py"},
        ]
        raw = json.dumps({
            "type": "user_message",
            "content": "describe this",
            "attachments": attachments,
        })
        msg = parse_client_message(raw)
        assert msg["type"] == "user_message"
        assert msg["content"] == "describe this"
        attached = msg.get("attachments")
        assert attached is not None
        assert len(attached) == 2
        assert attached[0]["data"] == "iVBORw0KGgo="
        assert attached[1]["name"] == "script.py"

    def test_parse_user_message_without_attachments(self) -> None:
        raw = json.dumps({"type": "user_message", "content": "no attachments here"})
        msg = parse_client_message(raw)
        assert msg["type"] == "user_message"
        assert msg.get("attachments") is None

    def test_parse_user_message_with_empty_attachments(self) -> None:
        raw = json.dumps({"type": "user_message", "content": "empty list", "attachments": []})
        msg = parse_client_message(raw)
        assert msg["type"] == "user_message"
        assert msg.get("attachments") is None

    def test_parse_user_message_with_null_attachments(self) -> None:
        raw = json.dumps({"type": "user_message", "content": "null attachments", "attachments": None})
        msg = parse_client_message(raw)
        assert msg["type"] == "user_message"
        assert msg.get("attachments") is None

    def test_parse_clear_session(self) -> None:
        raw = json.dumps({"type": "clear_session"})
        msg = parse_client_message(raw)
        assert msg["type"] == "clear_session"

    def test_parse_cancel(self) -> None:
        raw = json.dumps({"type": "cancel"})
        msg = parse_client_message(raw)
        assert msg["type"] == "cancel"

    def test_parse_unknown_type_raises(self) -> None:
        raw = json.dumps({"type": "unknown_stuff"})
        with pytest.raises(ValueError, match="Unknown message type"):
            parse_client_message(raw)

    def test_parse_invalid_json_raises(self) -> None:
        with pytest.raises(ValueError, match="Invalid JSON"):
            parse_client_message("not json {{{")

    def test_parse_missing_type_raises(self) -> None:
        raw = json.dumps({"content": "hello"})
        with pytest.raises(ValueError, match="Missing 'type'"):
            parse_client_message(raw)


class TestNewClientMessages:
    """T6.7: answer_permission + answer_question round-trip messages."""

    def test_parse_answer_permission_allow(self) -> None:
        raw = json.dumps(
            {"type": "answer_permission", "request_id": "perm-42", "decision": "allow"},
        )
        msg = parse_client_message(raw)
        assert msg["type"] == "answer_permission"
        assert msg["request_id"] == "perm-42"
        assert msg["decision"] == "allow"

    def test_parse_answer_permission_deny(self) -> None:
        raw = json.dumps(
            {"type": "answer_permission", "request_id": "perm-1", "decision": "deny"},
        )
        msg = parse_client_message(raw)
        assert msg["type"] == "answer_permission"
        assert msg["decision"] == "deny"

    def test_parse_answer_permission_unknown_decision_raises(self) -> None:
        raw = json.dumps(
            {"type": "answer_permission", "request_id": "p", "decision": "maybe"},
        )
        with pytest.raises(ValueError, match="decision must be"):
            parse_client_message(raw)

    def test_parse_answer_permission_missing_request_id_raises(self) -> None:
        raw = json.dumps({"type": "answer_permission", "decision": "allow"})
        with pytest.raises(ValueError, match="request_id"):
            parse_client_message(raw)

    def test_parse_answer_permission_missing_decision_raises(self) -> None:
        raw = json.dumps({"type": "answer_permission", "request_id": "p"})
        with pytest.raises(ValueError, match="decision"):
            parse_client_message(raw)

    def test_parse_answer_question(self) -> None:
        raw = json.dumps(
            {"type": "answer_question", "question_id": "q-1", "answer": "main"},
        )
        msg = parse_client_message(raw)
        assert msg["type"] == "answer_question"
        assert msg["question_id"] == "q-1"
        assert msg["answer"] == "main"

    def test_parse_answer_question_empty_answer_allowed(self) -> None:
        # Empty answer is a valid response — user explicitly chose "no
        # additional context". Don't reject it.
        raw = json.dumps(
            {"type": "answer_question", "question_id": "q-1", "answer": ""},
        )
        msg = parse_client_message(raw)
        assert msg["type"] == "answer_question"
        assert msg["answer"] == ""

    def test_parse_answer_question_missing_question_id_raises(self) -> None:
        raw = json.dumps({"type": "answer_question", "answer": "x"})
        with pytest.raises(ValueError, match="question_id"):
            parse_client_message(raw)

    def test_parse_answer_question_missing_answer_raises(self) -> None:
        raw = json.dumps({"type": "answer_question", "question_id": "q"})
        with pytest.raises(ValueError, match="answer"):
            parse_client_message(raw)


class TestServerMessages:
    """Test serialization of server → client messages."""

    def test_serialize_session_init(self) -> None:
        msg = SessionInitResponse(type="session_init", project_name="my-project")
        data = json.loads(serialize_server_message(msg))
        assert data["type"] == "session_init"
        assert data["project_name"] == "my-project"

    def test_serialize_session_started(self) -> None:
        msg = SessionStartedResponse(type="session_started", session_id="sess-abc", model="sonnet")
        data = json.loads(serialize_server_message(msg))
        assert data["type"] == "session_started"
        assert data["session_id"] == "sess-abc"
        assert data["model"] == "sonnet"

    def test_serialize_text_delta(self) -> None:
        msg = TextDeltaResponse(type="text_delta", text="hello world")
        data = json.loads(serialize_server_message(msg))
        assert data["type"] == "text_delta"
        assert data["text"] == "hello world"

    def test_serialize_tool_start(self) -> None:
        msg = ToolStartResponse(
            type="tool_start",
            tool_use_id="tool-1",
            tool="explore_entity",
            input={"fqn": "my.module"},
        )
        data = json.loads(serialize_server_message(msg))
        assert data["type"] == "tool_start"
        assert data["tool"] == "explore_entity"
        assert data["input"]["fqn"] == "my.module"

    def test_serialize_tool_result(self) -> None:
        msg = ToolResultResponse(
            type="tool_result",
            tool_use_id="tool-1",
            content="Entity found: ...",
            is_error=False,
        )
        data = json.loads(serialize_server_message(msg))
        assert data["type"] == "tool_result"
        assert data["is_error"] is False

    def test_serialize_turn_complete(self) -> None:
        msg = TurnCompleteResponse(
            type="turn_complete",
            session_id="sess-1",
            duration_ms=2500,
            usage={"models": [], "reported": True},
        )
        data = json.loads(serialize_server_message(msg))
        assert data["type"] == "turn_complete"
        assert data["usage"] == {"models": [], "reported": True}
        assert data["duration_ms"] == 2500

    def test_serialize_error(self) -> None:
        msg = ErrorResponse(type="error", message="Something failed", code="process_failed")
        data = json.loads(serialize_server_message(msg))
        assert data["type"] == "error"
        assert data["code"] == "process_failed"


class TestNewServerMessages:
    """T6.7: permission_request + question_raised + thinking_delta server events."""

    def test_serialize_permission_request_destructive(self) -> None:
        msg = PermissionRequestResponse(
            type="permission_request",
            request_id="perm-42",
            prompt="Run rm -rf /tmp/scratch?",
            destructive=True,
        )
        data = json.loads(serialize_server_message(msg))
        assert data["type"] == "permission_request"
        assert data["request_id"] == "perm-42"
        assert data["prompt"] == "Run rm -rf /tmp/scratch?"
        assert data["destructive"] is True

    def test_serialize_permission_request_non_destructive(self) -> None:
        msg = PermissionRequestResponse(
            type="permission_request",
            request_id="perm-1",
            prompt="Read /etc/hosts?",
            destructive=False,
        )
        data = json.loads(serialize_server_message(msg))
        assert data["destructive"] is False

    def test_serialize_question_raised(self) -> None:
        msg = QuestionRaisedResponse(
            type="question_raised",
            question_id="q-7",
            question="Which branch should I base off?",
        )
        data = json.loads(serialize_server_message(msg))
        assert data["type"] == "question_raised"
        assert data["question_id"] == "q-7"
        assert data["question"] == "Which branch should I base off?"

    def test_serialize_thinking_delta(self) -> None:
        msg = ThinkingDeltaResponse(
            type="thinking_delta",
            text="Considering options for refactor",
        )
        data = json.loads(serialize_server_message(msg))
        assert data["type"] == "thinking_delta"
        assert data["text"] == "Considering options for refactor"
