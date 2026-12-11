"""Ordering invariant: the produced-downloads row precedes turn_complete.

Regression for the bug the live e2e caught — harvesting artifacts AFTER the
stream's ``turn_complete`` event left the conversation's last row non-terminal
(perpetual in-flight in the UI, Share refused). The fix runs the artifact
provider inside ``_write_turn_complete``, so the artifacts row is always written
BEFORE the terminal row.
"""
from __future__ import annotations

import logging
from typing import Any

import pytest
from ai_council_shared.auth import AuthInfo
from claude_bridge.main import _IncrementalTurnPersister
from claude_bridge.protocol import TurnCompleteResponse


def _turn_complete() -> TurnCompleteResponse:
    """A minimal turn_complete event for ``on_event``.

    Typed rather than a bare dict literal: a mixed-value dict
    (``{"duration_ms": 1, ...}``) infers as ``dict[str, str | int]``,
    which pyright rejects against the ``ServerMessage`` union.
    """
    return TurnCompleteResponse(
        type="turn_complete", session_id="", duration_ms=1, usage={"models": [], "reported": False},
    )


class _FakeOutbox:
    """Records the (kind, attachments) of each enqueued row in order."""

    def __init__(self) -> None:
        self.rows: list[tuple[str, Any]] = []

    async def enqueue(self, *, kind: str, attachments: Any = None, **_: Any) -> None:
        self.rows.append((kind, attachments))


def _persister(outbox: _FakeOutbox, provider: Any) -> _IncrementalTurnPersister:
    return _IncrementalTurnPersister(
        outbox,  # type: ignore[arg-type]
        "conv-1",
        AuthInfo(user_id="user-1", email="u@e.test", company_id="co-1"),
        "prid-1",
        logging.getLogger("test"),
        artifact_provider=provider,
    )


@pytest.mark.asyncio
async def test_artifacts_row_precedes_turn_complete_on_stream_event() -> None:
    outbox = _FakeOutbox()
    refs = [{"kind": "artifact", "artifact_id": "a1", "filename": "x.md"}]

    async def provider() -> list[dict[str, Any]]:
        return refs

    p = _persister(outbox, provider)
    # Stream: some text, then the model's turn_complete event.
    await p.on_event({"type": "text_delta", "text": "done"})
    await p.on_event(_turn_complete())

    kinds = [k for k, _ in outbox.rows]
    assert kinds == ["assistant_text", "assistant_text", "turn_complete"]
    # The SECOND assistant_text is the artifacts row, BEFORE turn_complete.
    assert outbox.rows[1][1] == refs
    assert kinds[-1] == "turn_complete"  # last row is terminal


@pytest.mark.asyncio
async def test_artifacts_harvested_once_even_with_finalize() -> None:
    outbox = _FakeOutbox()
    calls = {"n": 0}

    async def provider() -> list[dict[str, Any]]:
        calls["n"] += 1
        return [{"kind": "artifact", "artifact_id": "a1", "filename": "x.md"}]

    p = _persister(outbox, provider)
    await p.on_event(_turn_complete())
    await p.finalize_success()  # idempotent — must not double-harvest
    assert calls["n"] == 1
    assert [k for k, _ in outbox.rows].count("turn_complete") == 1


@pytest.mark.asyncio
async def test_no_artifacts_row_when_provider_returns_empty() -> None:
    outbox = _FakeOutbox()

    async def provider() -> list[dict[str, Any]]:
        return []

    p = _persister(outbox, provider)
    await p.finalize_success()
    assert [k for k, _ in outbox.rows] == ["turn_complete"]


@pytest.mark.asyncio
async def test_harvest_failure_does_not_block_terminal() -> None:
    outbox = _FakeOutbox()

    async def provider() -> list[dict[str, Any]]:
        raise RuntimeError("upload boom")

    p = _persister(outbox, provider)
    await p.finalize_success()
    # Terminal still written despite the harvest failure.
    assert [k for k, _ in outbox.rows] == ["turn_complete"]
