"""Tests for authz best-effort NATS publishing (ADR-041, phase 2.3.b)."""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest
from authz_service import events


@pytest.mark.asyncio
async def test_publish_swallows_nats_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    # A NATS outage must never propagate out of a mutation handler.
    monkeypatch.setattr(events.nats, "connect", AsyncMock(side_effect=OSError("down")))
    await events.publish_permissions_changed("c-1", "u-1")  # must not raise


@pytest.mark.asyncio
async def test_publish_happy_path(monkeypatch: pytest.MonkeyPatch) -> None:
    nc = AsyncMock()
    monkeypatch.setattr(events.nats, "connect", AsyncMock(return_value=nc))
    await events.publish_permissions_changed("c-1", "u-1")
    nc.publish.assert_awaited_once()
    nc.close.assert_awaited_once()
