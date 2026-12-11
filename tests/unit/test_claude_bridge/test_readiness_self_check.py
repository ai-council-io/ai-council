"""Fail-closed persistence-auth self-check (rock-solid tokens, phase 2 / #1).

At boot the bridge mints a token and calls api-gateway ``/auth/whoami`` to prove
the gateway accepts what it mints. A 401 (jwt_secret mismatch) is a config error
that would silently break ALL chat persistence → the bridge refuses to start.
An unreachable gateway is transient → it proceeds (the outbox buffers).
"""
from __future__ import annotations

from typing import Any

import httpx
import pytest
from claude_bridge.config import BridgeSettings
from claude_bridge.main import BridgeServer

_SECRET = "test-secret-at-least-32-bytes-long-xxxxx"


class _FakeResp:
    def __init__(self, status: int) -> None:
        self.status_code = status


class _FakeClient:
    """Async-context httpx.AsyncClient stand-in returning scripted statuses."""

    def __init__(self, *, statuses: list[int] | None = None, exc: Exception | None = None) -> None:
        self._statuses = list(statuses or [])
        self._exc = exc
        self.calls = 0

    async def __aenter__(self) -> _FakeClient:
        return self

    async def __aexit__(self, *_a: Any) -> bool:  # noqa: ANN401
        return False

    async def get(self, _url: str, headers: dict[str, str] | None = None) -> _FakeResp:  # noqa: ARG002
        self.calls += 1
        if self._exc is not None:
            raise self._exc
        return _FakeResp(self._statuses.pop(0))


def _server() -> BridgeServer:
    return BridgeServer(BridgeSettings(
        jwt_secret=_SECRET, wal_path=":memory:",
        readiness_probe_attempts=3, readiness_probe_backoff_seconds=0.0,
    ))


def _patch_client(monkeypatch: pytest.MonkeyPatch, client: _FakeClient) -> None:
    monkeypatch.setattr(
        "claude_bridge.main.httpx.AsyncClient", lambda **_kw: client,
    )


@pytest.mark.asyncio
async def test_200_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_client(monkeypatch, _FakeClient(statuses=[200]))
    await _server()._verify_persistence_auth()  # noqa: SLF001 — must not raise


@pytest.mark.asyncio
async def test_401_is_fatal_refuses_to_start(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_client(monkeypatch, _FakeClient(statuses=[401]))
    with pytest.raises(RuntimeError, match="FATAL"):
        await _server()._verify_persistence_auth()  # noqa: SLF001


@pytest.mark.asyncio
async def test_unreachable_proceeds(monkeypatch: pytest.MonkeyPatch) -> None:
    # Gateway down at boot is transient — proceed (the outbox buffers), don't crash.
    client = _FakeClient(exc=httpx.ConnectError("connection refused"))
    _patch_client(monkeypatch, client)
    await _server()._verify_persistence_auth()  # noqa: SLF001 — must not raise
    assert client.calls == 3  # retried up to readiness_probe_attempts


@pytest.mark.asyncio
async def test_transient_5xx_then_200_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    # Gateway still wiring (503) then ready (200) — the probe retries and passes.
    _patch_client(monkeypatch, _FakeClient(statuses=[503, 200]))
    await _server()._verify_persistence_auth()  # noqa: SLF001 — must not raise
