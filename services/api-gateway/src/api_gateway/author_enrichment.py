"""Author enrichment — resolve user UUIDs to {id, email, name} dicts.

Used by convention and knowledge routes to enrich responses with
author details fetched from state-service via GetUser RPC.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from ai_council_proto.ai_council.state.v1 import GetUserRequest

from api_gateway.grpc_clients import GRPCClientPool

logger = logging.getLogger(__name__)


def _parse_author_ids(val: object) -> list[str]:
    """Parse author_ids from Neo4j JSON string or Python list.

    `str(v)` on BOTH branches, and on every member. `json.loads` returns whatever the JSON
    held, and `isinstance(parsed, list)` accepts a list of ANYTHING — ints, dicts, nulls —
    so the annotation was a promise this function did not keep. Nothing downstream re-checks
    and pyright cannot see it: `isinstance(val, list)` narrows `object` to `list[Unknown]`,
    which assigns to `list[str]` legally, and `json.loads` returns `Any`. Executing the two
    spellings side by side is the only instrument that sees it — see
    `tests/unit/test_shared/test_a_json_spelling_of_a_list_yields_the_same_strings.py`.

    Here the ids travel on to `resolve_authors(author_ids: list[str])` and from there into
    state-service, so the annotation is load-bearing rather than decorative. Today's data is
    UUIDs and a non-string can only arrive from a corrupted property — which is exactly the
    case a contract exists for, since nothing else on the path would notice.
    """
    if isinstance(val, list):
        return [str(v) for v in val]
    if isinstance(val, str) and val:
        try:
            parsed = json.loads(val)
            return [str(v) for v in parsed] if isinstance(parsed, list) else []
        except (json.JSONDecodeError, TypeError):
            return []
    return []


async def resolve_authors(
    grpc_pool: GRPCClientPool,
    author_ids: list[str],
) -> list[dict[str, str]]:
    """Resolve user UUIDs to {id, email, name} dicts via state-service.

    Best-effort: failed lookups return {id, email: "", name: ""}.
    Deduplicates input IDs for efficient lookup, preserves input order.
    """
    if not author_ids:
        return []

    unique_ids = list(dict.fromkeys(author_ids))
    id_map: dict[str, dict[str, str]] = {}

    async def _fetch(uid: str) -> None:
        try:
            resp = await grpc_pool.state.get_user(GetUserRequest(id=uid))
            id_map[uid] = {
                "id": resp.user.id,
                "email": resp.user.email,
                "name": resp.user.name,
            }
        except Exception:
            logger.debug("Failed to resolve author %s (best-effort)", uid)
            id_map[uid] = {"id": uid, "email": "", "name": ""}

    await asyncio.gather(*[_fetch(uid) for uid in unique_ids])

    fallback = {"id": "", "email": "", "name": ""}
    return [id_map.get(uid, {**fallback, "id": uid}) for uid in author_ids]


async def enrich_with_authors(
    grpc_pool: GRPCClientPool,
    data: dict[str, Any],
    *,
    field: str = "author_ids",
) -> None:
    """Replace author_ids with resolved authors list, in-place."""
    raw_ids = _parse_author_ids(data.get(field))
    data["authors"] = await resolve_authors(grpc_pool, raw_ids) if raw_ids else []


async def enrich_list_with_authors(
    grpc_pool: GRPCClientPool,
    items: list[dict[str, Any]],
    *,
    field: str = "author_ids",
) -> None:
    """Batch-resolve authors for a list of items.

    Collects all unique IDs across all items, resolves once, distributes.
    """
    all_ids: set[str] = set()
    parsed_map: dict[int, list[str]] = {}

    for i, item in enumerate(items):
        ids = _parse_author_ids(item.get(field))
        parsed_map[i] = ids
        all_ids.update(ids)

    if not all_ids:
        for item in items:
            item["authors"] = []
        return

    unique_ids = list(all_ids)
    resolved = await resolve_authors(grpc_pool, unique_ids)
    id_to_info = {r["id"]: r for r in resolved}

    fallback = {"id": "", "email": "", "name": ""}
    for i, item in enumerate(items):
        ids = parsed_map[i]
        item["authors"] = [id_to_info.get(uid, {**fallback, "id": uid}) for uid in ids]
