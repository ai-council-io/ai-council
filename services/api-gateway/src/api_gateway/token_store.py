"""Refresh token store using Redis with atomic Lua-based rotation.

ADR-028: rotation is performed by a single ``EVAL`` (LUA_ROTATE) so the
decision tree (idempotency check → reuse detection → payload load → state
transition) executes atomically.  A short replay-aware grace window
(``rt_idempotency:{H_old}`` → cached response) absorbs legitimate retries
from frozen tabs, mobile-background resumes, and lost network responses
without triggering family-wide revocation.  Reuse beyond the grace window
is still treated as a real theft signal — the entire token family is
revoked.

Redis keys
~~~~~~~~~~
``rt:{H}``                JSON {user_id, email, family_id}    TTL = refresh_ttl
``rt_family:{F}``         SET of token hashes                  EXPIREAT = anchored
``rt_family_meta:{F}``    expires_at unix-seconds              TTL = refresh_ttl
``rt_revoked:{H}``        "1"                                  TTL = refresh_ttl
``rt_revoked_family:{H}`` family_id                            TTL = refresh_ttl
``rt_idempotency:{H_old}`` JSON {user_id, email, new_token}    TTL = grace_seconds

Family TTL is anchored at family creation (``rt_family_meta`` carries the
absolute expiry) and re-applied via ``EXPIREAT`` on every rotation, so the
TTL does NOT slide forward.  A stolen family hits its kill date on schedule
even if the legitimate user keeps rotating.
"""

from __future__ import annotations

import hashlib
import json
import logging
import secrets
import time
from typing import Any

import redis.asyncio as redis
from ai_council_shared.metrics import (
    refresh_token_family_revoked_total,
    refresh_token_rotated_total,
)

from api_gateway.config import settings

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Lua scripts
# ---------------------------------------------------------------------------
#
# LUA_ROTATE — atomic refresh-token rotation.
#
# KEYS[1]=rt:{H_old}       KEYS[2]=rt_revoked:{H_old}
# KEYS[3]=rt_revoked_family:{H_old}
# KEYS[4]=rt_idempotency:{H_old}
# KEYS[5]=rt:{H_new}
#
# ARGV[1]=H_new   ARGV[2]=refresh_ttl_seconds   ARGV[3]=grace_seconds
# ARGV[4]=new_raw_token   ARGV[5]=now_unix_seconds
#
# Returns one of:
#   {"replayed", cached_response_json}  -- within grace window
#   {"ok",        cached_response_json}  -- fresh rotation (response also cached)
#   {"revoked",   family_id_or_empty}    -- caller must invoke LUA_REVOKE_FAMILY
#   {"not_found"}                         -- bogus token, do not write any state
#
# The dynamic key access (``rt_family:`` ..) is single-instance Redis only;
# moving to Redis Cluster would require hash-tagging on family_id.  Tracked
# in the ADR-029 Postgres-migration backlog item.
LUA_ROTATE = """
local cached = redis.call('GET', KEYS[4])
if cached then
  return {'replayed', cached}
end

local payload = redis.call('GET', KEYS[1])
if not payload then
  if redis.call('EXISTS', KEYS[2]) == 1 then
    local fam = redis.call('GET', KEYS[3]) or ''
    return {'revoked', fam}
  end
  return {'not_found'}
end

local payload_obj = cjson.decode(payload)
local family_id = payload_obj.family_id
local ttl = tonumber(ARGV[2])
local grace = tonumber(ARGV[3])

redis.call('SET', KEYS[5], payload, 'EX', ttl)

local family_set = 'rt_family:' .. family_id
local family_meta = 'rt_family_meta:' .. family_id
redis.call('SADD', family_set, ARGV[1])

local meta = redis.call('GET', family_meta)
local expires_at
if meta then
  expires_at = tonumber(meta)
else
  expires_at = tonumber(ARGV[5]) + ttl
  redis.call('SET', family_meta, expires_at, 'EX', ttl)
end
redis.call('EXPIREAT', family_set, expires_at)

redis.call('DEL', KEYS[1])
redis.call('SET', KEYS[2], '1', 'EX', ttl)
redis.call('SET', KEYS[3], family_id, 'EX', ttl)

local cached_response = cjson.encode({
  user_id = payload_obj.user_id,
  email = payload_obj.email,
  new_token = ARGV[4],
})
redis.call('SET', KEYS[4], cached_response, 'EX', grace)

return {'ok', cached_response}
"""


# LUA_REVOKE_FAMILY — atomic revocation of every member of a family.
#
# KEYS[1]=rt_family:{F}    KEYS[2]=rt_family_meta:{F}
# ARGV[1]=refresh_ttl_seconds   ARGV[2]=family_id
#
# For each member ``h``:
#   DEL rt:{h}, SET rt_revoked:{h}, SET rt_revoked_family:{h},
#   DEL rt_idempotency:{h}.
# Then drop the family set + meta.  Returns the member count.
LUA_REVOKE_FAMILY = """
local family_id = ARGV[2]
local ttl = tonumber(ARGV[1])
local members = redis.call('SMEMBERS', KEYS[1])
for i = 1, #members do
  local h = members[i]
  redis.call('DEL', 'rt:' .. h)
  redis.call('SET', 'rt_revoked:' .. h, '1', 'EX', ttl)
  redis.call('SET', 'rt_revoked_family:' .. h, family_id, 'EX', ttl)
  redis.call('DEL', 'rt_idempotency:' .. h)
end
redis.call('DEL', KEYS[1])
redis.call('DEL', KEYS[2])
return #members
"""


# ---------------------------------------------------------------------------
# Module-level state
# ---------------------------------------------------------------------------

_pool: redis.Redis | None = None
_lua_rotate: Any = None
_lua_revoke_family: Any = None


def _hash_token(token: str) -> str:
    """SHA-256 hash of the raw token (never store raw tokens)."""
    return hashlib.sha256(token.encode()).hexdigest()


async def get_redis() -> redis.Redis:
    """Lazily initialise the Redis pool and pre-register Lua scripts."""
    global _pool, _lua_rotate, _lua_revoke_family
    if _pool is None:
        _pool = redis.from_url(settings.redis_url, decode_responses=True)
    if _lua_rotate is None:
        _lua_rotate = _pool.register_script(LUA_ROTATE)
    if _lua_revoke_family is None:
        _lua_revoke_family = _pool.register_script(LUA_REVOKE_FAMILY)
    return _pool


async def close_redis() -> None:
    """Close the pool on shutdown and clear cached script handles."""
    global _pool, _lua_rotate, _lua_revoke_family
    if _pool is not None:
        await _pool.aclose()
        _pool = None
    _lua_rotate = None
    _lua_revoke_family = None


async def create_refresh_token(user_id: str, email: str) -> str:
    """Create a fresh refresh token at the head of a new family.

    Family expiry is anchored via ``rt_family_meta`` so subsequent rotations
    cannot slide the TTL forward (see module docstring).
    """
    r = await get_redis()
    raw_token = secrets.token_urlsafe(48)
    token_hash = _hash_token(raw_token)
    family_id = secrets.token_urlsafe(16)
    ttl = settings.refresh_token_ttl_days * 86400
    expires_at = int(time.time()) + ttl

    payload = json.dumps(
        {"user_id": user_id, "email": email, "family_id": family_id}
    )

    pipe = r.pipeline()
    pipe.set(f"rt:{token_hash}", payload, ex=ttl)
    pipe.sadd(f"rt_family:{family_id}", token_hash)
    pipe.expireat(f"rt_family:{family_id}", expires_at)
    pipe.set(f"rt_family_meta:{family_id}", expires_at, ex=ttl)
    await pipe.execute()

    logger.debug("Refresh token created: user=%s, family=%s", user_id, family_id)
    return raw_token


async def rotate_refresh_token(raw_token: str) -> dict[str, str] | None:
    """Atomically rotate a refresh token via ``LUA_ROTATE``.

    Returns ``{user_id, email, new_token}`` on success — including replays
    within the grace window, which receive the cached new_token from the
    previous rotation.  Returns ``None`` for bogus tokens, expired tokens,
    or reuse beyond the grace window (which also revokes the family).
    """
    r = await get_redis()
    assert _lua_rotate is not None  # populated by get_redis()
    h_old = _hash_token(raw_token)
    new_raw = secrets.token_urlsafe(48)
    h_new = _hash_token(new_raw)
    ttl = settings.refresh_token_ttl_days * 86400
    grace = settings.refresh_idempotency_grace_seconds
    now = int(time.time())

    result = await _lua_rotate(
        keys=[
            f"rt:{h_old}",
            f"rt_revoked:{h_old}",
            f"rt_revoked_family:{h_old}",
            f"rt_idempotency:{h_old}",
            f"rt:{h_new}",
        ],
        args=[h_new, ttl, grace, new_raw, now],
        client=r,
    )

    status = result[0] if result else "error"

    if status == "ok":
        refresh_token_rotated_total.labels(result="ok").inc()
        return _decode_cached_response(result[1])
    if status == "replayed":
        refresh_token_rotated_total.labels(result="replayed").inc()
        logger.debug(
            "Refresh token replay within grace; h_old=%s returned cached new_token",
            h_old[:8],
        )
        return _decode_cached_response(result[1])
    if status == "revoked":
        family_id = result[1]
        if family_id:
            await _revoke_family(r, family_id)
            refresh_token_family_revoked_total.labels(reason="reuse_detected").inc()
        refresh_token_rotated_total.labels(result="revoked").inc()
        logger.warning(
            "Refresh token reuse beyond grace; revoked family %s", family_id
        )
        return None
    if status == "not_found":
        refresh_token_rotated_total.labels(result="not_found").inc()
        return None
    raise RuntimeError(f"Unexpected rotate result: {result!r}")


def _decode_cached_response(json_str: str) -> dict[str, str]:
    """Decode the JSON Lua wrote into ``rt_idempotency:{H_old}``."""
    data = json.loads(json_str)
    return {
        "user_id": data["user_id"],
        "email": data["email"],
        "new_token": data["new_token"],
    }


async def revoke_refresh_token(raw_token: str) -> None:
    """Revoke a single refresh token (e.g. on logout).

    An intentional logout does NOT kill the family — only this token.  The
    idempotency cache for this hash is also wiped so a stale tab cannot
    re-acquire the freshly-rotated token after the user logged out.
    """
    r = await get_redis()
    token_hash = _hash_token(raw_token)
    ttl = settings.refresh_token_ttl_days * 86400

    payload_raw = await r.get(f"rt:{token_hash}")
    if payload_raw:
        payload = json.loads(payload_raw)
        family_id = payload["family_id"]
        pipe = r.pipeline()
        pipe.delete(f"rt:{token_hash}")
        pipe.set(f"rt_revoked:{token_hash}", "1", ex=ttl)
        pipe.set(f"rt_revoked_family:{token_hash}", family_id, ex=ttl)
        pipe.delete(f"rt_idempotency:{token_hash}")
        await pipe.execute()


async def _revoke_family(r: redis.Redis, family_id: str) -> int:
    """Atomically revoke every member of a token family via ``LUA_REVOKE_FAMILY``.

    Used both internally on reuse-detection beyond the grace window and as a
    public-shaped helper for the integration tests.  Returns the number of
    members that were revoked.
    """
    assert _lua_revoke_family is not None  # populated by get_redis()
    ttl = settings.refresh_token_ttl_days * 86400
    revoked = await _lua_revoke_family(
        keys=[f"rt_family:{family_id}", f"rt_family_meta:{family_id}"],
        args=[ttl, family_id],
        client=r,
    )
    count = int(revoked or 0)
    if count > 0:
        logger.info("Revoked token family %s (%d tokens)", family_id, count)
    return count
