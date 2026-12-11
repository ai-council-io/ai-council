"""The api-gateway's branch memo, run for real over an in-memory Redis.

Shared because the memo is read from both sides of a seam: the gateway's own tests drive
`get_session_branch`, and mcp-server's tests need what that route ACTUALLY returns to feed the
refusal text — a hand-written payload there would restate the author's belief about the gateway,
which is the thing such a test exists to check.

**What it does NOT do.** TTLs are ignored: `set(..., ex=...)` keeps the value for ever and
`expire` only records the key. The memo filters stale readings itself by `observed_at`, so a
test that needs an old reading writes one with an old timestamp; nothing here ages a key out.
"""

from __future__ import annotations

from typing import Any

import pytest
from api_gateway import branch_memo


class FakeRedis:
    """Enough of Redis for both indexes the memo keeps: strings and hashes."""

    def __init__(self) -> None:
        self.strings: dict[str, str] = {}
        self.hashes: dict[str, dict[str, str]] = {}
        #: Every key `expire` was called on, in order — the memo's TTL refreshes.
        self.expired: list[str] = []

    async def set(self, key: str, value: str, ex: int | None = None) -> None:
        self.strings[key] = value

    async def get(self, key: str) -> str | None:
        return self.strings.get(key)

    async def hset(self, key: str, field: str, value: str) -> None:
        self.hashes.setdefault(key, {})[field] = value

    async def hget(self, key: str, field: str) -> str | None:
        return self.hashes.get(key, {}).get(field)

    async def hgetall(self, key: str) -> dict[str, str]:
        return dict(self.hashes.get(key, {}))

    async def hdel(self, key: str, *fields: str) -> None:
        bucket = self.hashes.get(key, {})
        for field in fields:
            bucket.pop(field, None)

    async def expire(self, key: str, seconds: int) -> None:
        self.expired.append(key)


def use_fake_redis(monkeypatch: pytest.MonkeyPatch) -> FakeRedis:
    """Point the memo at a fresh `FakeRedis` for the rest of the test."""
    fake = FakeRedis()

    async def _get_redis() -> Any:  # noqa: ANN401 — stands in for redis.asyncio.Redis
        return fake

    monkeypatch.setattr(branch_memo, "_get_redis", _get_redis)
    return fake
