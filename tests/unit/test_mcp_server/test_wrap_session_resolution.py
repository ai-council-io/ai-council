"""Tests for session ID resolution in telemetry tool wrappers.

Verifies that the context_provider lambda in wrap.py reads the
``mcp-session-id`` header from the MCP protocol's request ContextVar
and passes it to the TelemetryContext, instead of falling back to the
an unattributed call (no session id at all).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pytest
from mcp_server.incoming import _REQUEST
from mcp_server.telemetry.context import (
    TelemetryContextProvider,
)
from mcp_server.telemetry.wrap import _make_context_provider


@dataclass
class FakeRequest:
    """Simulates a Starlette Request with headers."""

    headers: dict[str, str] = field(default_factory=dict)


@dataclass
class FakeRequestContext:
    """Simulates MCP's RequestContext with a .request (Starlette Request)."""

    request: FakeRequest | None = None
    request_id: str = "req-1"
    meta: Any = None
    session: Any = None
    lifespan_context: Any = None


class TestMakeContextProvider:
    """Tests for _make_context_provider helper."""

    def test_reads_mcp_session_id_from_request_context(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Should extract mcp-session-id from the MCP request ContextVar."""
        monkeypatch.delenv("AI_COUNCIL_SESSION_ID", raising=False)

        provider = TelemetryContextProvider()
        request = FakeRequest(headers={"mcp-session-id": "proto-session-42"})
        token = _REQUEST.set(request)  # type: ignore[arg-type]

        try:
            context_fn = _make_context_provider(provider)
            ctx = context_fn()
            assert ctx.session_id == "proto-session-42"
        finally:
            _REQUEST.reset(token)

    def test_no_request_on_this_task_is_unattributed(self) -> None:
        """No request, no session — and no invented one.

        The old fallback minted a per-process id here, which merged every
        unidentified client into a single fake session and defeated the
        ambiguity refusal in `decide_link`.
        """
        provider = TelemetryContextProvider()
        # Explicitly "no request on this task" — set rather than assumed, so the
        # case holds regardless of what ran before.
        token = _REQUEST.set(None)
        try:
            context_fn = _make_context_provider(provider)
            assert context_fn().session_id == ""
        finally:
            _REQUEST.reset(token)

    def test_custom_header_overrides_mcp_session_id(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """X-AI-Council-Session-ID takes priority over mcp-session-id."""
        monkeypatch.delenv("AI_COUNCIL_SESSION_ID", raising=False)

        provider = TelemetryContextProvider()
        request = FakeRequest(headers={
            "X-AI-Council-Session-ID": "custom-session",
            "mcp-session-id": "proto-session",
        })
        token = _REQUEST.set(request)  # type: ignore[arg-type]

        try:
            context_fn = _make_context_provider(provider)
            ctx = context_fn()
            assert ctx.session_id == "custom-session"
        finally:
            _REQUEST.reset(token)

    def test_session_override_contextvar_wins(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """When _SESSION_OVERRIDE is set, it wins over header values.

        Regression: agent_session.session_id and mcp_tool_call.session_id
        used to diverge whenever the boundary detector remapped a session
        to ``-resumed-N``. The override now propagates the remapped id
        into every subsequent context_provider() call within the task.
        """
        from mcp_server.telemetry.wrap import _SESSION_OVERRIDE

        monkeypatch.delenv("AI_COUNCIL_SESSION_ID", raising=False)

        provider = TelemetryContextProvider()
        request = FakeRequest(headers={"mcp-session-id": "foo"})
        token = _REQUEST.set(request)  # type: ignore[arg-type]
        override_token = _SESSION_OVERRIDE.set("foo-resumed-3")

        try:
            context_fn = _make_context_provider(provider)
            ctx = context_fn()
            assert ctx.session_id == "foo-resumed-3"
        finally:
            _SESSION_OVERRIDE.reset(override_token)
            _REQUEST.reset(token)


class TestSessionHookPropagation:
    """End-to-end propagation: session_detector remap → instrumented_fn ctx."""

    @pytest.mark.asyncio
    async def test_remapped_id_reaches_inner_context_fn(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """After the detector remaps to ``-resumed-1``, inner ctx sees it.

        Setup: make the session_detector return a different id from what
        the header carries (simulating the resume case). Verify that
        when ``instrumented_fn`` then calls ``context_fn()``, it gets the
        remapped id — exactly the contract the bug fix is enforcing.
        """
        monkeypatch.delenv("AI_COUNCIL_SESSION_ID", raising=False)

        from mcp_server.telemetry.wrap import _with_session_hook

        provider = TelemetryContextProvider()
        request = FakeRequest(headers={"mcp-session-id": "foo"})
        token = _REQUEST.set(request)  # type: ignore[arg-type]
        context_fn = _make_context_provider(provider)

        # Fake detector that always remaps to "foo-resumed-1"
        class _FakeDetector:
            async def handle_event(self, _event: Any, *, user_name: str | None = None) -> str:  # noqa: ARG002
                return "foo-resumed-1"

        seen_session_ids: list[str] = []

        async def fake_instrumented(**_kwargs: Any) -> str:
            # Simulate what instrument_tool() does: call context_fn() to
            # get the per-call session_id and stash it for assertion.
            seen_session_ids.append(context_fn().session_id)
            return "ok"

        wrapped = _with_session_hook(
            fake_instrumented, dispatcher=None, session_detector=_FakeDetector(),  # type: ignore[arg-type]
            context_fn=context_fn,
        )

        try:
            result = await wrapped()
            assert result == "ok"
            # Without the fix this would be "foo" (header value).
            assert seen_session_ids == ["foo-resumed-1"]
        finally:
            _REQUEST.reset(token)

    @pytest.mark.asyncio
    async def test_no_remap_keeps_original_id(
        self,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """When detector returns the same id (no resume), no override leaks."""
        monkeypatch.delenv("AI_COUNCIL_SESSION_ID", raising=False)

        from mcp_server.telemetry.wrap import _SESSION_OVERRIDE, _with_session_hook

        provider = TelemetryContextProvider()
        request = FakeRequest(headers={"mcp-session-id": "foo"})
        token = _REQUEST.set(request)  # type: ignore[arg-type]
        context_fn = _make_context_provider(provider)

        class _FakeDetector:
            async def handle_event(self, _event: Any, *, user_name: str | None = None) -> str:  # noqa: ARG002
                return "foo"

        seen: list[str] = []

        async def fake_instrumented(**_kwargs: Any) -> None:
            seen.append(context_fn().session_id)

        wrapped = _with_session_hook(
            fake_instrumented, dispatcher=None, session_detector=_FakeDetector(),  # type: ignore[arg-type]
            context_fn=context_fn,
        )

        try:
            await wrapped()
            assert seen == ["foo"]
            # Override must be reset after the call so other tasks aren't polluted.
            assert _SESSION_OVERRIDE.get() is None
        finally:
            _REQUEST.reset(token)


class TestRequestIdentityPropagation:
    """_with_request_identity resolves the caller and stamps every event."""

    @pytest.mark.asyncio
    async def test_resolved_identity_reaches_inner_context_fn(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from unittest.mock import AsyncMock

        monkeypatch.delenv("AI_COUNCIL_SESSION_ID", raising=False)
        from mcp_server.telemetry.wrap import (
            _IDENTITY_OVERRIDE,
            _with_request_identity,
        )

        provider = TelemetryContextProvider()
        # Stub the gateway round-trip — resolve to a known caller.
        provider.resolve_identity_cached = AsyncMock(  # type: ignore[method-assign]
            return_value=("user-9", "e@x.y", "co-9"),
        )
        request = FakeRequest(headers={"mcp-session-id": "foo"})
        token = _REQUEST.set(request)  # type: ignore[arg-type]
        context_fn = _make_context_provider(provider)

        seen: list[tuple[str | None, str | None]] = []

        async def fake_instrumented(**_kwargs: Any) -> str:
            ctx = context_fn()
            seen.append((ctx.user_id, ctx.company_id))
            return "ok"

        wrapped = _with_request_identity(fake_instrumented, provider)
        try:
            assert await wrapped() == "ok"
            assert seen == [("user-9", "co-9")]
            # Override reset after the call — no leakage to other tasks.
            assert _IDENTITY_OVERRIDE.get() is None
        finally:
            _REQUEST.reset(token)

    @pytest.mark.asyncio
    async def test_resolution_failure_is_anonymous_not_fatal(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from unittest.mock import AsyncMock

        from mcp_server.telemetry.wrap import _with_request_identity

        provider = TelemetryContextProvider()
        provider.resolve_identity_cached = AsyncMock(  # type: ignore[method-assign]
            side_effect=RuntimeError("gateway down"),
        )

        async def fake_instrumented(**_kwargs: Any) -> str:
            return "ok"

        wrapped = _with_request_identity(fake_instrumented, provider)
        # A resolution failure must never break the tool call.
        assert await wrapped() == "ok"
