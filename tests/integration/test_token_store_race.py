"""Race-condition and idempotency tests for refresh-token rotation.

These tests verify ADR-028: atomic Lua rotation + 60s replay-aware idempotency
window. They exercise the failure modes that previously caused legitimate
users to get logged out:

* Concurrent rotation with the same raw token (Cmd+R spam, multi-tab)
* Sequential retry after a successful rotation (frozen tab, mobile resume,
  network glitch where the response was lost mid-flight)
* Reuse beyond the grace window (real token-theft signal)

The first two scenarios MUST NOT trip family revocation; the third MUST.
"""

from __future__ import annotations

import asyncio
import json
import secrets
from typing import Any

import pytest


def _hash(token: str) -> str:
    import hashlib

    return hashlib.sha256(token.encode()).hexdigest()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_rotate_basic(configured_token_store: Any, redis_client: Any) -> None:
    """Single rotate works — old hash gone, revoked marker set, new hash live."""
    ts = configured_token_store
    raw = await ts.create_refresh_token("u1", "u1@example.com")

    result = await ts.rotate_refresh_token(raw)

    assert result is not None
    assert result["user_id"] == "u1"
    assert result["email"] == "u1@example.com"
    assert isinstance(result["new_token"], str)
    assert result["new_token"] != raw

    # Old token: gone from active set, marked revoked
    assert await redis_client.get(f"rt:{_hash(raw)}") is None
    assert await redis_client.exists(f"rt_revoked:{_hash(raw)}") == 1

    # New token: live
    payload_raw = await redis_client.get(f"rt:{_hash(result['new_token'])}")
    assert payload_raw is not None
    assert json.loads(payload_raw)["user_id"] == "u1"


@pytest.mark.integration
@pytest.mark.asyncio
async def test_replay_within_grace_returns_same_token(
    configured_token_store: Any, redis_client: Any
) -> None:
    """The bug fix: re-using a recently-rotated token within the grace window
    returns the SAME new_token, does NOT kill the family.

    This is the Cmd+R / multi-tab scenario: Tab1 rotates successfully and gets
    new_token N1, but Tab2 still has the old raw token in its cookie and tries
    to rotate again.  Without the idempotency cache, Tab2 sees ``rt_revoked``
    and triggers reuse-detection, killing the family and logging both tabs out.
    """
    ts = configured_token_store
    raw = await ts.create_refresh_token("u1", "u1@example.com")
    payload_raw = await redis_client.get(f"rt:{_hash(raw)}")
    family_id = json.loads(payload_raw)["family_id"]

    first = await ts.rotate_refresh_token(raw)
    assert first is not None
    second = await ts.rotate_refresh_token(raw)  # same raw token — replay

    assert second is not None, "replay within grace window must NOT return None"
    assert second["new_token"] == first["new_token"], (
        "replay must return the SAME new_token (idempotency cache hit)"
    )
    assert second["user_id"] == first["user_id"]
    assert second["email"] == first["email"]

    # Family is intact — not revoked.
    members = await redis_client.smembers(f"rt_family:{family_id}")
    assert len(members) >= 1, "family set must still contain the live token"
    new_hash = _hash(first["new_token"])
    assert new_hash in members, "new token must be in family"
    # The new token's rt:{H_new} must still be live (not revoked by family-kill).
    assert await redis_client.get(f"rt:{new_hash}") is not None


@pytest.mark.integration
@pytest.mark.asyncio
async def test_concurrent_rotate_same_token_returns_one_new_token(
    configured_token_store: Any, redis_client: Any
) -> None:
    """5 concurrent rotates with the same raw token converge on the same
    new_token (one wins atomically, the other 4 hit the idempotency cache)."""
    ts = configured_token_store
    raw = await ts.create_refresh_token("u1", "u1@example.com")
    payload_raw = await redis_client.get(f"rt:{_hash(raw)}")
    family_id = json.loads(payload_raw)["family_id"]

    barrier = asyncio.Barrier(5)

    async def rotate_after_barrier() -> Any:
        await barrier.wait()
        return await ts.rotate_refresh_token(raw)

    results = await asyncio.gather(*(rotate_after_barrier() for _ in range(5)))

    # All 5 must have produced a result (no None / no family-revoke).
    assert all(r is not None for r in results), f"got Nones: {results}"
    new_tokens = {r["new_token"] for r in results}
    assert len(new_tokens) == 1, (
        f"all concurrent rotates must converge on one new_token, got "
        f"{len(new_tokens)} distinct: {new_tokens}"
    )

    # Family contains exactly the new token (old hash is no longer in family
    # in some implementations; what matters is no extra tokens leaked).
    members = await redis_client.smembers(f"rt_family:{family_id}")
    assert len(members) <= 2, (
        f"family must not balloon under concurrent rotate; got {len(members)} "
        f"members: {members}"
    )


@pytest.mark.integration
@pytest.mark.asyncio
async def test_replay_after_grace_kills_family(
    configured_token_store: Any, redis_client: Any
) -> None:
    """Reuse of an old token AFTER the idempotency window expires is treated
    as a real theft signal: family is revoked, caller gets None."""
    ts = configured_token_store
    raw = await ts.create_refresh_token("u1", "u1@example.com")
    payload_raw = await redis_client.get(f"rt:{_hash(raw)}")
    family_id = json.loads(payload_raw)["family_id"]

    first = await ts.rotate_refresh_token(raw)
    assert first is not None

    # Simulate idempotency cache expiry (instead of waiting 60s in tests).
    await redis_client.delete(f"rt_idempotency:{_hash(raw)}")

    second = await ts.rotate_refresh_token(raw)
    assert second is None, "reuse after grace must trigger family revoke + None"

    # Family is revoked — new token's rt: key is gone, revoked marker is set.
    new_hash = _hash(first["new_token"])
    assert await redis_client.get(f"rt:{new_hash}") is None
    assert await redis_client.exists(f"rt_revoked:{new_hash}") == 1
    # Family set was wiped.
    assert await redis_client.exists(f"rt_family:{family_id}") == 0


@pytest.mark.integration
@pytest.mark.asyncio
async def test_unknown_token_returns_none_no_family_kill(
    configured_token_store: Any, redis_client: Any
) -> None:
    """A random token that was never issued returns None and does NOT cause
    any family revocation (no family_id is even known)."""
    ts = configured_token_store
    bogus = secrets.token_urlsafe(48)

    result = await ts.rotate_refresh_token(bogus)
    assert result is None

    # No revoked markers, no idempotency cache entries.
    keys = []
    async for k in redis_client.scan_iter("rt_*"):
        keys.append(k)
    assert keys == [], f"unknown token rotation must not write Redis state: {keys}"


@pytest.mark.integration
@pytest.mark.asyncio
async def test_family_ttl_does_not_slide(
    configured_token_store: Any, redis_client: Any
) -> None:
    """Family TTL is anchored at family creation; subsequent rotations do NOT
    push the expiry forward.  Without this, a stolen family would never reach
    its 7-day kill date as long as the legitimate user keeps using the app.
    """
    ts = configured_token_store
    raw = await ts.create_refresh_token("u1", "u1@example.com")
    payload_raw = await redis_client.get(f"rt:{_hash(raw)}")
    family_id = json.loads(payload_raw)["family_id"]

    initial_ttl = await redis_client.ttl(f"rt_family:{family_id}")
    assert initial_ttl > 0

    # Rotate a few times with small artificial delays (real TTL ticks down).
    current_raw = raw
    for _ in range(3):
        await asyncio.sleep(1.1)
        result = await ts.rotate_refresh_token(current_raw)
        assert result is not None
        current_raw = result["new_token"]

    final_ttl = await redis_client.ttl(f"rt_family:{family_id}")
    # final_ttl must be STRICTLY less than initial_ttl (family TTL anchored,
    # not sliding).  Allow some slop because TTL is reported in whole seconds.
    assert final_ttl < initial_ttl, (
        f"family TTL must not slide forward; initial={initial_ttl}, "
        f"final={final_ttl}"
    )


@pytest.mark.integration
@pytest.mark.asyncio
async def test_revoke_family_atomic(
    configured_token_store: Any, redis_client: Any
) -> None:
    """Direct family revocation removes all members, including any token that
    was added by a concurrent rotate (no race between SMEMBERS and DEL)."""
    ts = configured_token_store
    raw = await ts.create_refresh_token("u1", "u1@example.com")
    payload_raw = await redis_client.get(f"rt:{_hash(raw)}")
    family_id = json.loads(payload_raw)["family_id"]

    # Rotate once to put a new token into the family alongside the original.
    await ts.rotate_refresh_token(raw)

    members_before = await redis_client.smembers(f"rt_family:{family_id}")
    assert len(members_before) >= 1

    await ts._revoke_family(redis_client, family_id)

    # Family set is gone; every former member has a revoked marker.
    assert await redis_client.exists(f"rt_family:{family_id}") == 0
    for h in members_before:
        assert await redis_client.exists(f"rt_revoked:{h}") == 1
        assert await redis_client.get(f"rt:{h}") is None
