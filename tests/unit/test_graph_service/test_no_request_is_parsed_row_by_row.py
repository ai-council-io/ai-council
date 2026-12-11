"""No graph-service request or reply carries rows as repeated messages with a map inside (ADR-190, ADR-218).

grpclib hands every request to betterproto, which parses it in pure Python on graph-service's
only event loop. One message with a `map<string, string>` costs ~0.9 ms — 1 753 ms for the
2 000 nodes `BatchUpsert` used to carry as `repeated UpsertNodeRequest`, measured 2026-09-30 —
and while it parses, no other caller is served. Bulk rows travel as one JSON document
(`ai_council_shared.graph_batch`), and this holds the shape out of every request type, so a new
bulk RPC cannot bring the stall back by being written the obvious way.

The same holds for replies, decoded the same way in the CALLER's loop: `QueryResponse` carried its rows
as `repeated Record { map<string, string> values }` until ADR-218, and one 500-row page of the vector
pass (14 columns) took 0.42–0.58 s to decode inside analysis-worker's image (measured 2026-10-24).
Query rows travel as one JSON document (`ai_council_shared.graph_query`).

The population is DERIVED: the request and reply types of every route the servicer registers
(`GraphServiceImpl.__mapping__`), not a list of the RPCs somebody remembered.

What it does NOT see: a repeated message WITHOUT a map, which parses faster but still in the loop
(~0.1 ms a row) — no graph-service request carries one in bulk today; and a cost that is not
parsing at all. The behaviour itself — the loop's stall while an analysis writes — is held by
`test_a_bulk_write_does_not_hold_the_loop.py`.
"""

from __future__ import annotations

import dataclasses
from typing import Any
from unittest.mock import MagicMock

import betterproto
from ai_council_proto.ai_council.graph.v1 import (
    BatchUpsertRequest,
    CreateEdgeRequest,
    QueryResponse,
    UpsertNodeRequest,
)
from graph_service.servicer import GraphServiceImpl

#: Replies that carry rows of this shape on purpose, each with the reason its row count is bounded.
#: An entry whose RPC no longer carries the shape fails `test_every_exemption_is_still_needed`.
_BOUNDED_REPLIES: dict[str, tuple[str, str]] = {
    "GetKnowledgeReviewHealth": (
        "projects",
        "one row per project of the installation — the count of projects, not of anything in a graph",
    ),
}


@dataclasses.dataclass(eq=False, repr=False)
class _RetiredRecord(betterproto.Message):
    values: dict[str, str] = betterproto.map_field(1, betterproto.TYPE_STRING, betterproto.TYPE_STRING)


@dataclasses.dataclass(eq=False, repr=False)
class _RetiredQueryReply(betterproto.Message):
    """`QueryResponse` as it was before ADR-218 — the control the detector must flag on a reply."""

    records: list[_RetiredRecord] = betterproto.message_field(1)
    columns: list[str] = betterproto.string_field(2)


@dataclasses.dataclass(eq=False, repr=False)
class _RetiredBatch(betterproto.Message):
    """`BatchUpsertRequest` as it was before ADR-190 — the control the detector must flag."""

    nodes: list[UpsertNodeRequest] = betterproto.message_field(1)
    edges: list[CreateEdgeRequest] = betterproto.message_field(2)


def _is_repeated(cls: type[betterproto.Message], name: str) -> bool:
    return cls._betterproto.default_gen[name] is list


def _carries_a_map(cls: type[betterproto.Message], seen: frozenset[type] = frozenset()) -> bool:
    if cls in seen:
        return False
    for name, meta in cls._betterproto.meta_by_field_name.items():
        if meta.proto_type == betterproto.TYPE_MAP:
            return True
        if meta.proto_type == betterproto.TYPE_MESSAGE:
            inner = cls._betterproto.cls_by_field[name]
            if _carries_a_map(inner, seen | {cls}):
                return True
    return False


def _row_by_row_fields(cls: type[betterproto.Message]) -> list[str]:
    """The fields of `cls` that carry rows as repeated messages holding a map."""
    return [
        name
        for name, meta in cls._betterproto.meta_by_field_name.items()
        if meta.proto_type == betterproto.TYPE_MESSAGE
        and _is_repeated(cls, name)
        and _carries_a_map(cls._betterproto.cls_by_field[name])
    ]


def _request_types() -> dict[str, type[betterproto.Message]]:
    mapping = GraphServiceImpl(repository=MagicMock()).__mapping__()
    return {route.rsplit("/", 1)[-1]: handler.request_type for route, handler in mapping.items()}


def _reply_types() -> dict[str, type[betterproto.Message]]:
    mapping = GraphServiceImpl(repository=MagicMock()).__mapping__()
    return {route.rsplit("/", 1)[-1]: handler.reply_type for route, handler in mapping.items()}


def test_the_walk_reads_every_route() -> None:
    # A walk that found no routes passes the assertion below.
    assert len(_request_types()) > 50


def test_it_flags_the_retired_shape_and_not_its_replacement() -> None:
    assert _row_by_row_fields(_RetiredBatch) == ["nodes", "edges"]
    assert _row_by_row_fields(BatchUpsertRequest) == []
    assert _row_by_row_fields(_RetiredQueryReply) == ["records"]
    assert _row_by_row_fields(QueryResponse) == []
    # A single message with a map is one message, not rows: the single-node RPC stays as it is.
    assert _row_by_row_fields(UpsertNodeRequest) == []


def test_no_request_carries_rows_as_repeated_messages_with_a_map() -> None:
    offenders: dict[str, Any] = {
        rpc: fields for rpc, cls in _request_types().items() if (fields := _row_by_row_fields(cls))
    }
    assert not offenders, (
        "these requests carry rows as repeated messages holding a map, which betterproto parses "
        "in pure Python on graph-service's only event loop (~0.9 ms a row) — send rows as one "
        f"document through ai_council_shared.graph_batch instead (ADR-190): {offenders}"
    )


def test_no_reply_carries_rows_as_repeated_messages_with_a_map() -> None:
    offenders: dict[str, Any] = {
        rpc: fields for rpc, cls in _reply_types().items()
        if (fields := [f for f in _row_by_row_fields(cls) if _BOUNDED_REPLIES.get(rpc, ("",))[0] != f])
    }
    assert not offenders, (
        "these replies carry rows as repeated messages holding a map, which betterproto decodes "
        "in pure Python in the CALLER's event loop (~70 us a field) — send rows as one document, "
        "as `QueryResponse.rows` does (ADR-218), or name the reason the row count is bounded in "
        f"_BOUNDED_REPLIES: {offenders}"
    )


def test_every_exemption_is_still_needed() -> None:
    replies = _reply_types()
    stale = {
        rpc: field for rpc, (field, _why) in _BOUNDED_REPLIES.items()
        if rpc not in replies or field not in _row_by_row_fields(replies[rpc])
    }
    assert not stale, f"these exemptions excuse a shape the reply no longer has: {stale}"
