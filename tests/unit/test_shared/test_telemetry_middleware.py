"""Unit tests for the shared telemetry middleware and token estimators.

Covers:

- :class:`CharCountEstimator` / :class:`AnthropicEstimator` fallback behaviour
- :class:`TiktokenEstimator` graceful absence
- :class:`ToolRegistry` lookup semantics (missing -> KeyError)
- :func:`instrument_tool` success + error paths, deterministic args hash
"""
from __future__ import annotations

import asyncio
import sys
from dataclasses import dataclass, field
from typing import Any
from unittest.mock import patch

import pytest
from ai_council_shared.telemetry.mcp_middleware import (
    DispatcherProtocol,
    TelemetryContext,
    ToolArgsFingerprintExtractor,
    ToolRegistry,
    instrument_tool,
)
from ai_council_shared.telemetry.token_estimators import (
    AnthropicEstimator,
    CharCountEstimator,
    TiktokenEstimator,
)

# ---------------------------------------------------------------------------
# Token estimators
# ---------------------------------------------------------------------------


def test_char_count_estimator_returns_quarter_length():
    est = CharCountEstimator()
    assert est.estimate("hello world") == 2  # len == 11, 11 // 4 == 2
    assert est.estimate("") == 0
    assert est.name == "char_count"


def test_tiktoken_estimator_graceful_absence():
    """If tiktoken import fails, instantiation still succeeds but .estimate raises."""
    # Force the lazy import inside TiktokenEstimator.__init__ to fail by
    # shadowing ``tiktoken`` in sys.modules with ``None``.
    with patch.dict(sys.modules, {"tiktoken": None}):
        est = TiktokenEstimator()
    # Regardless of whether tiktoken is actually installed in the dev env,
    # we force the internal state that mimics "not installed" and assert the
    # raise. This keeps the test hermetic.
    est._encoding = None
    with pytest.raises(RuntimeError, match="tiktoken not installed"):
        est.estimate("hello")


def test_anthropic_estimator_fallback_non_zero():
    """When SDK is missing, a non-empty string should still return > 0."""
    est = AnthropicEstimator()
    est._client = None  # force fallback regardless of install state
    assert est.estimate("hello world") > 0
    assert est.estimate("") == 0
    assert est.name == "anthropic"


# ---------------------------------------------------------------------------
# ToolRegistry
# ---------------------------------------------------------------------------


class _StubExtractor:
    def extract(self, args: dict[str, object]) -> dict[str, str]:
        return {"count": str(len(args))}


def test_tool_registry_register_and_get():
    reg = ToolRegistry()
    extractor = _StubExtractor()
    reg.register("foo", extractor)
    assert reg.get("foo") is extractor
    assert "foo" in reg
    assert reg.tool_names() == ["foo"]


def test_tool_registry_missing_lookup_raises_key_error():
    reg = ToolRegistry()
    with pytest.raises(KeyError, match="no fingerprint extractor registered"):
        reg.get("missing_tool")


# ---------------------------------------------------------------------------
# instrument_tool
# ---------------------------------------------------------------------------


@dataclass
class SpyDispatcher:
    """DispatcherProtocol test double that records enqueued events."""

    events: list[Any] = field(default_factory=list)
    raise_on_enqueue: bool = False

    def enqueue(self, event: object) -> None:
        if self.raise_on_enqueue:
            raise RuntimeError("simulated dispatcher failure")
        self.events.append(event)


def _context() -> TelemetryContext:
    return TelemetryContext(
        session_id="sess-42",
        user_id="user-1",
        user_name="Test User",
        client_name="ai-council-mcp",
        client_version="0.1.0",
        project_id="proj-1",
        active_feature_flags={"flag_x": "on"},
        mcp_profile="dev",
        active_modes=["analyze"],
    )


class _FqnExtractor:
    def extract(self, args: dict[str, object]) -> dict[str, str]:
        return {
            "has_fqn": "true" if args.get("fqn") else "false",
            "fqn_depth": str(str(args.get("fqn", "")).count(".")),
        }


async def _noop_tool(**kwargs: Any) -> str:
    return f"result for {kwargs.get('fqn', '')}"


async def _boom_tool(**kwargs: Any) -> str:
    raise ValueError("boom")


async def test_instrument_tool_success_records_event_and_metrics():
    dispatcher = SpyDispatcher()
    wrapped = instrument_tool(
        "explore_entity",
        _noop_tool,
        extractor=_FqnExtractor(),
        context_provider=_context,
        dispatcher=dispatcher,
    )

    result = await wrapped(fqn="pkg.mod.Class")
    assert result == "result for pkg.mod.Class"

    # Exactly one event enqueued
    assert len(dispatcher.events) == 1
    event = dispatcher.events[0]
    assert event.tool_name == "explore_entity"
    assert event.session_id == "sess-42"
    assert event.user_id == "user-1"
    assert event.success is True
    assert event.error_type == ""
    assert event.args_fingerprint["has_fqn"] == "true"
    assert event.args_fingerprint["fqn_depth"] == "2"
    assert event.args_hash  # non-empty
    assert event.feature_flags == {"flag_x": "on"}
    assert event.mcp_profile == "dev"
    assert event.active_modes == ["analyze"]
    assert event.duration_ms >= 0
    assert event.response_size_bytes > 0


async def test_instrument_tool_error_still_enqueues_with_error_type():
    dispatcher = SpyDispatcher()
    wrapped = instrument_tool(
        "grep_code",
        _boom_tool,
        extractor=_FqnExtractor(),
        context_provider=_context,
        dispatcher=dispatcher,
    )

    with pytest.raises(ValueError, match="boom"):
        await wrapped(fqn="x.y")

    assert len(dispatcher.events) == 1
    event = dispatcher.events[0]
    assert event.success is False
    assert event.error_type == "ValueError"


async def test_instrument_tool_args_hash_is_deterministic():
    dispatcher = SpyDispatcher()
    wrapped = instrument_tool(
        "search_code",
        _noop_tool,
        extractor=_FqnExtractor(),
        context_provider=_context,
        dispatcher=dispatcher,
    )

    await wrapped(fqn="a.b", project="p1")
    await wrapped(fqn="a.b", project="p1")
    await wrapped(fqn="a.b", project="p2")

    assert dispatcher.events[0].args_hash == dispatcher.events[1].args_hash
    assert dispatcher.events[0].args_hash != dispatcher.events[2].args_hash


async def test_instrument_tool_dispatcher_failure_is_swallowed():
    """Dispatcher raising on enqueue must not propagate to the caller."""
    dispatcher = SpyDispatcher(raise_on_enqueue=True)
    wrapped = instrument_tool(
        "list_projects",
        _noop_tool,
        extractor=_FqnExtractor(),
        context_provider=_context,
        dispatcher=dispatcher,
    )

    # Caller still sees the tool result
    assert await wrapped() == "result for "


# ---------------------------------------------------------------------------
# Integration-style smoke: instrumented wrapper preserves signature / semantics
# ---------------------------------------------------------------------------


async def test_instrument_tool_returns_same_value_as_inner():
    dispatcher = SpyDispatcher()
    async def tool(a: int, b: int) -> int:
        return a + b
    wrapped = instrument_tool(
        "sum_ints",
        tool,
        extractor=_FqnExtractor(),
        context_provider=_context,
        dispatcher=dispatcher,
    )
    assert await wrapped(a=3, b=4) == 7


# Silence unused-imports warnings from dataclass helpers when running isolated
_ = asyncio
_ = DispatcherProtocol
_ = ToolArgsFingerprintExtractor
