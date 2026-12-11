"""The compare-and-set a store carries when its title matches an existing entry (HK-7.31).

What it does NOT do, first: it does not prepare or word a write. `knowledge_tool` builds the body and
`_rejection_report` says what the gateway refused; this module only answers the three questions around
one store call — which version this session holds under the (type, title) the store will match, what a
refusal of that store reports, and what the session remembers after a write the gateway confirmed.

The version is the compare-and-set, never the proof of reading: a title match is an edit, so the hash
travels as `expected_content_hash` and graph-service refuses a body that moved since. This module never
puts a hash there that the CALLER did not read (AF-111).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Protocol

import httpx

from mcp_server.gateway_client import AsyncHTTPClient
from mcp_server.read_versions import (
    READ_VERSIONS,
    Guard,
    guard_for_a_store_by_title,
    remember_write,
    stale_read_report,
)

#: How `knowledge_tool` words a refusal the store road has no case of its own for.
RejectionReport = Callable[[httpx.HTTPStatusError], str | None]


class TitledEntry(Protocol):
    """What a title-matched store reads off a prepared entry: the request it will send."""

    data: dict[str, object]


async def store_refusal(
    client: AsyncHTTPClient, project_id: str, guard: Guard | None, exc: httpx.HTTPStatusError,
    render_rejection: RejectionReport,
) -> str | None:
    """The refusal a refused store reports: this session's stale read when that is what it met (HK-7.31)."""
    if guard is not None and guard.entry_fqn:
        stale = await stale_read_report(client, project_id, guard.entry_fqn, guard, exc)
        if stale is not None:
            return stale
    return render_rejection(exc)


def title_guarded(
    project_id: str, prepared: TitledEntry,
) -> tuple[Guard | None, dict[str, object]]:
    """The body a title-matched store sends, and the guard it carries (HK-7.31).

    Both roads into a store — one entry and many — reach the same title match, so they carry the same
    compare-and-set: the version this session read of that (type, title). A batch item has no hash of its
    own, and the batch loop is at its size limit, so the two live here.
    """
    guard = guard_for_a_store_by_title(
        project_id, str(prepared.data.get("type") or "note"), str(prepared.data.get("title") or ""),
        caller_hash="",
    )
    if guard is None:
        return None, prepared.data
    return guard, {**prepared.data, "expected_content_hash": guard.expected}


def remember_a_stored_entry(
    project_id: str, guard: Guard, data: dict[str, object], result: dict[str, Any],
) -> None:
    """After a store the gateway confirmed: this session holds what it wrote, under the entry AND its title.

    The title key is what a later ``store_knowledge`` of the same (type, title) is checked against, and it
    is the only key that road ever looks up (HK-7.31).
    """
    fqn = str(result.get("fqn") or "")
    if not fqn:
        return
    remember_write(project_id, fqn, guard, data, result)
    READ_VERSIONS.remember_by_title(
        project_id, str(result.get("type") or data.get("type") or "note"),
        str(result.get("title") or data.get("title") or ""), fqn,
        READ_VERSIONS.held(project_id, fqn),
    )
