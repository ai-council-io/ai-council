"""Dropping the stored addresses telemetry may not hold (KR-53).

Until KR-53 the identifier rule kept any project-scoped address, so a code entity whose project prefix
reached a tool answer was stored with a hashed tail — and that tail, an unkeyed hash of a known path,
is recovered by hashing candidate paths. The rule now keeps only `RECORDABLE_KINDS`; this removes what it
let through before, once, from every place an address is stored:

* the aggregate `knowledge_access_daily` — carryover rows included;
* the raw `mcp_tool_call.delivered_knowledge` lists the aggregate is rebuilt from — without this the next
  reconcile of their day would fold the rows back;
* the identifier keys of `client_hook_event.payload` (the hook vocabulary's `identifier_keys`), with the
  `kinds` list of a delivery trimmed at the same positions as its `delivered` list.

The fingerprints (`knowledge_access_day`) of every day whose raw rows were rewritten are cleared, as the
reconcile's own rule requires of an in-place rewrite (`rollup.py`): the fingerprint is blind to it.

## What decides a row

The address grammar, and nothing else: SQL applies `address_rule(kind)` for each recordable kind to find
the rows, Python applies `is_recordable` — the same grammar (`TestTheKindIsReadByOneRule` holds the two
equal) — to rewrite a list. An address goes only when the grammar names it neither knowledge nor a
convention; anything it cannot read at all goes too, since `safe_identifier` would not have kept it.

## What it does not do

It cannot reach a day whose raw rows retention has already dropped except through the aggregate row
itself, which it deletes. It does not keep what it removed: the purge is the point.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import TYPE_CHECKING, Any

from ai_council_shared.hook_events import HookEvent
from ai_council_shared.telemetry.identifiers import RECORDABLE_KINDS, address_rule, is_recordable
from sqlalchemy import text

if TYPE_CHECKING:
    from sqlalchemy.engine import Connection

__all__ = ["PurgedAddresses", "purge_unrecordable_addresses"]

#: How a payload packs several identifiers into one value (`api_gateway.telemetry_delivery`).
_SEPARATOR = ","

#: A payload key whose parts stand position by position beside an identifier key's parts: a delivery's
#: `kinds` names the kind of each `delivered` address (`api_gateway.routes.conventions`). Trimming one
#: and not the other would shift every kind after the first removed address onto the wrong entry.
_PARALLEL_KEYS = {"delivered": "kinds"}


@dataclass(frozen=True)
class PurgedAddresses:
    """What one pass removed. Every count is reported, zero included."""

    aggregate_rows: int
    tool_calls: int
    #: Identifier values rewritten — one event can carry refused addresses in several keys.
    hook_values: int
    day_fingerprints_cleared: int


def _recordable_sql(column: str) -> tuple[str, dict[str, Any]]:
    """`column` is an address the grammar names one of `RECORDABLE_KINDS` — as SQL, with its parameters."""
    clauses: list[str] = []
    params: dict[str, Any] = {}
    for index, kind in enumerate(RECORDABLE_KINDS):
        rule = address_rule(kind)
        clauses.append(f"({column} ~ :kind_{index} AND strpos({column}, :separator) = :separator_at)")
        params[f"kind_{index}"] = rule.pattern
        params["separator"] = rule.separator
        params["separator_at"] = rule.separator_at
    return "(" + " OR ".join(clauses) + ")", params


def _utc_day(moment: datetime) -> date:
    return moment.astimezone(UTC).date()


def _purge_aggregate(conn: Connection) -> int:
    keep, params = _recordable_sql("fqn")
    return conn.execute(text(f"DELETE FROM knowledge_access_daily WHERE NOT {keep}"), params).rowcount


def _purge_tool_calls(conn: Connection) -> tuple[int, set[date]]:
    keep, params = _recordable_sql("e.address")
    rows = conn.execute(
        text(
            "SELECT id, started_at, delivered_knowledge FROM mcp_tool_call "
            "WHERE jsonb_typeof(delivered_knowledge) = 'array' AND delivered_knowledge <> '[]'::jsonb "
            f"AND EXISTS (SELECT 1 FROM jsonb_array_elements_text(delivered_knowledge) AS e(address) WHERE NOT {keep})",
        ),
        params,
    ).all()
    for row in rows:
        kept = [address for address in row.delivered_knowledge if isinstance(address, str) and is_recordable(address)]
        conn.execute(
            text(
                "UPDATE mcp_tool_call SET delivered_knowledge = CAST(:kept AS jsonb) "
                "WHERE id = :id AND started_at = :started_at",
            ),
            {"kept": json.dumps(kept), "id": row.id, "started_at": row.started_at},
        )
    return len(rows), {_utc_day(row.started_at) for row in rows}


def _trimmed(payload: dict[str, Any], keys: tuple[str, ...]) -> tuple[dict[str, Any], int]:
    """The payload with every refused address cut from its identifier keys, and how many values changed."""
    out = dict(payload)
    changed = 0
    for key in keys:
        value = out.get(key)
        if not isinstance(value, str):
            continue
        parts = value.split(_SEPARATOR)
        kept = [index for index, part in enumerate(parts) if part and is_recordable(part)]
        if len(kept) == len([part for part in parts if part]):
            continue
        changed += 1
        out[key] = _SEPARATOR.join(parts[index] for index in kept)
        parallel = _PARALLEL_KEYS.get(key)
        beside = out.get(parallel) if parallel else None
        if parallel and isinstance(beside, str) and len(beside.split(_SEPARATOR)) == len(parts):
            beside_parts = beside.split(_SEPARATOR)
            out[parallel] = _SEPARATOR.join(beside_parts[index] for index in kept)
    return out, changed


def _hook_rows_carrying_refused(conn: Connection, event: HookEvent) -> list[Any]:
    """The events of `event`'s type whose identifier keys hold an address the rule refuses."""
    keep, params = _recordable_sql("p.address")
    refused_in = " OR ".join(
        f"EXISTS (SELECT 1 FROM regexp_split_to_table(coalesce(payload ->> :key_{i}, ''), ',') AS p(address) "
        f"WHERE p.address <> '' AND NOT {keep})"
        for i in range(len(event.identifier_keys))
    )
    keys = {f"key_{i}": key for i, key in enumerate(event.identifier_keys)}
    return list(conn.execute(
        text(
            "SELECT id, occurred_at, payload FROM client_hook_event "
            f"WHERE event_type = :event_type AND jsonb_typeof(payload) = 'object' AND ({refused_in})",
        ),
        {**params, **keys, "event_type": event.value},
    ).all())


def _purge_hook_events(conn: Connection) -> tuple[int, set[date]]:
    values = 0
    days: set[date] = set()
    for event in HookEvent:
        if not event.identifier_keys:
            continue
        for row in _hook_rows_carrying_refused(conn, event):
            trimmed, changed = _trimmed(row.payload, event.identifier_keys)
            conn.execute(
                text(
                    "UPDATE client_hook_event SET payload = CAST(:payload AS jsonb) "
                    "WHERE id = :id AND occurred_at = :occurred_at",
                ),
                {"payload": json.dumps(trimmed), "id": row.id, "occurred_at": row.occurred_at},
            )
            values += changed
            days.add(_utc_day(row.occurred_at))
    return values, days


def purge_unrecordable_addresses(conn: Connection) -> PurgedAddresses:
    """Remove every stored address the identifier rule refuses, in the caller's transaction."""
    aggregate_rows = _purge_aggregate(conn)
    tool_calls, tool_days = _purge_tool_calls(conn)
    hook_values, hook_days = _purge_hook_events(conn)
    days = sorted(tool_days | hook_days)
    cleared = (
        conn.execute(text("DELETE FROM knowledge_access_day WHERE day = ANY(:days)"), {"days": days}).rowcount
        if days
        else 0
    )
    return PurgedAddresses(
        aggregate_rows=aggregate_rows, tool_calls=tool_calls, hook_values=hook_values, day_fingerprints_cleared=cleared,
    )
