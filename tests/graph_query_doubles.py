"""Replies of graph-service's `Query` RPC for test doubles — built by the codec graph-service writes with.

A double that hands a reader a dict it typed by hand proves the reader against its author's belief about
the wire. This builds the reply with `ai_council_shared.graph_query.encode_rows`, the server's own codec,
and passes it through the message's bytes, so a reader under test meets what graph-service sends (ADR-218).
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import asynccontextmanager
from typing import Any

from ai_council_proto.ai_council.graph.v1 import QueryResponse
from ai_council_shared.graph_query import encode_rows


def with_write_transactions(repo: Any) -> Any:  # noqa: ANN401 — a mock, whichever kind the test built
    """A mocked repository with the ``write_transaction`` the real one has (KR-29).

    The block runs on the repository itself, so a statement inside it lands in the same ``query`` record as
    one outside it: the tests that use this ask what was asked of the graph. What a transaction was told is
    remembered in ``repo.opened_labels``; the boundary itself is judged on a real store, in
    ``tests/integration/test_a_bare_writer_leaves_its_label_indexed_neo4j.py``.
    """
    opened: list[tuple[str, ...]] = []

    @asynccontextmanager
    async def write_transaction(*labels: str) -> AsyncIterator[Any]:
        opened.append(labels)
        yield repo

    repo.write_transaction = write_transaction
    repo.opened_labels = opened
    return repo


def query_reply(*rows: Mapping[str, Any]) -> QueryResponse:
    """A `Query` reply carrying *rows*, as it arrives off the wire."""
    reply = QueryResponse(rows=encode_rows(rows), columns=list(rows[0]) if rows else [])
    return QueryResponse().parse(bytes(reply))


def keyset_page(rows: Sequence[Mapping[str, Any]], key: str, after: str, limit: int) -> QueryResponse:
    """The page graph-service answers to a layer read past *after* over *rows* (ADR-220).

    The shape of `analysis_worker.storage._LOAD_NODES_CYPHER` / `_LOAD_EDGES_CYPHER`: the keys of the
    first *limit* rows in *key* order, then every row of those keys. That the Cypher answers this shape
    is held against a real Neo4j by `tests/integration/test_a_layer_reads_back_whole_a_page_at_a_time_neo4j.py`.
    """
    ordered = sorted((row for row in rows if row[key] > after), key=lambda row: row[key])
    keys = {row[key] for row in ordered[:limit]}
    return query_reply(*(row for row in ordered if row[key] in keys))
