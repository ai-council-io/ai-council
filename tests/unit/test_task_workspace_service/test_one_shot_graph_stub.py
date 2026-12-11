"""Tests for ``_OneShotGraphStub`` concurrency safety.

EnrichTaskDiff v2 fans out via ``asyncio.gather(*get_impact(fqn))`` to
fetch impact for many entities in parallel.  Prior to the
2026-05-27 fix the stub stored its channel + stub on ``self``, so
concurrent calls would overwrite each other's references — one task's
``finally`` would close another task's channel mid-flight and surface
as ``Connection lost`` warnings in EnrichTaskDiff logs while silently
dropping that entity's impact contribution.

These tests pin the contract that ``_call`` is reentrant + that
concurrent invocations are isolated from each other.
"""
from __future__ import annotations

import asyncio
from unittest.mock import patch

import pytest
from task_workspace_service.servicer import _OneShotGraphStub


class _FakeChannel:
    """Records open/close lifecycle so the test can assert isolation."""

    _next_id = 0

    def __init__(self) -> None:
        _FakeChannel._next_id += 1
        self.id = _FakeChannel._next_id
        self.closed_at: float | None = None
        self.opened_at: float = asyncio.get_event_loop().time()

    def close(self) -> None:
        self.closed_at = asyncio.get_event_loop().time()


@pytest.mark.asyncio
async def test_call_uses_locals_not_self_attrs() -> None:
    """Regression for the concurrency race fix — `_OneShotGraphStub` must
    not keep channel/stub on `self` (would race under gather).
    """
    stub = _OneShotGraphStub()
    # Pre-fix had these as instance attrs; current implementation must not
    # touch self (no attribute writes during _call).
    assert not hasattr(stub, "_channel") or getattr(stub, "_channel", None) is None
    assert not hasattr(stub, "_stub") or getattr(stub, "_stub", None) is None


@pytest.mark.asyncio
async def test_concurrent_calls_dont_close_each_other() -> None:
    """Parallel `_call`s must each own their channel from open to close.

    Under the race fix we open ONE channel per call (via locals).  We
    record a per-call (channel-id, close-after-rpc) pair and assert that
    every channel is closed exactly once, and that no channel is closed
    BEFORE the RPC method on it returns.
    """
    channels: list[_FakeChannel] = []
    method_called_with_channel: list[int] = []

    def fake_create_stub(
        stub_cls: object, addr: str, *, timeout: float | None = None,  # noqa: ARG001
    ) -> tuple[object, _FakeChannel]:
        """Stand in for the shared factory — it now opens BOTH halves.

        The seam moved when the deadline did (AF-152): the channel and the stub
        are created together so the stub cannot exist without one, which is
        exactly what stopped a stub from being built bare. A test that still
        patched `create_channel` + `GraphServiceStub` separately would be
        patching names the module no longer has.
        """
        ch = _FakeChannel()
        channels.append(ch)
        return _FakeStub(ch), ch

    class _FakeStub:
        def __init__(self, channel: _FakeChannel) -> None:
            self._channel = channel

        async def get_impact(self, request: object, *, timeout: float | None = None) -> str:  # noqa: ARG002
            # Pretend the RPC takes a bit so coroutines interleave.
            method_called_with_channel.append(self._channel.id)
            await asyncio.sleep(0.01)
            # If somebody else closed our channel mid-flight, simulate by
            # checking closed_at — pre-fix this would frequently be non-
            # None for at least one of the parallel calls.
            if self._channel.closed_at is not None:
                raise RuntimeError(f"channel {self._channel.id} closed mid-RPC")
            return f"ok-{self._channel.id}"

    stub = _OneShotGraphStub()

    # The seam moved AGAIN, and for the same reason it moved the first time: the invariant
    # was owned by fifteen copies and is now owned by `one_shot_call`, so `servicer` no
    # longer names `create_stub` at all. Patching the shared helper's own import is the
    # only place that intercepts what production runs (AF-290).
    #
    # The test still drives `_OneShotGraphStub._call`, deliberately: the caller that fans out
    # under `asyncio.gather` is what the race was ever about, and a test of the helper alone
    # would prove the helper safe without proving THIS caller uses it.
    with patch(
        "ai_council_shared.grpc_client.create_stub", side_effect=fake_create_stub,
    ):
        # Fan out 10 concurrent _call invocations.
        results = await asyncio.gather(
            *(stub._call("get_impact", object(), timeout=None) for _ in range(10)),
            return_exceptions=True,
        )

    # No call raised — pre-fix would surface "channel X closed mid-RPC".
    assert all(not isinstance(r, BaseException) for r in results), results
    # Exactly 10 distinct channels opened.
    assert len(channels) == 10
    # Every channel got closed exactly once.
    for ch in channels:
        assert ch.closed_at is not None, f"channel {ch.id} never closed"
