"""The rows of a graph `Query` reply: one JSON document, written by graph-service and read by every caller.

What it does not do: bound a reply. A query that returns a whole project still arrives whole, in one
document — page it at the contract (`n.fqn > $after … LIMIT`), as every bulk read must be.

`QueryResponse.rows` replaced `repeated Record { map<string, string> values }` (ADR-218, after ADR-190
moved bulk WRITES the same way). betterproto decodes a map entry in ~70 µs, in pure Python, inside the
caller's event loop: one 500-row page of the vector pass (14 columns) took 0.42–0.58 s to decode in
analysis-worker's image (measured 2026-10-24), and keycloak's pass reads ~225 of them. `json.loads` of the
same rows takes milliseconds. The document is `ai_council_shared.wire_document`'s.

A value arrives in its own JSON type — a string stays a string, a number a number, NULL is `None`, a list
or a map is a list or a dict. Before, every value that was not a string travelled as its JSON text, so a
NULL read as the four letters "null" and each reader decoded fields by hand, each its own way.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from ai_council_proto.ai_council.graph.v1 import QueryResponse
from grpclib.const import Status

from ai_council_shared.wire_document import WireDocumentUnreadableError, read_document, write_document

__all__ = ["QueryRowsUnreadableError", "encode_rows", "query_rows"]


class QueryRowsUnreadableError(WireDocumentUnreadableError):
    """A `Query` reply whose rows cannot be read.

    An EMPTY field is a server older than ADR-218 (`UNIMPLEMENTED` — it fills `records`, which no reader
    has any more), and a document that is not rows is `INTERNAL`. Never read as "no rows": no rows is
    `[]`.
    """


def encode_rows(rows: Iterable[Mapping[str, Any]]) -> bytes:
    """The `QueryResponse.rows` document for *rows*: one JSON list, one object per row.

    A value JSON has no type for — a Neo4j date or duration, a node — goes as its ISO text when it
    has one and as its `str` otherwise, the rendering graph-service always gave such values.
    """
    return write_document([dict(row) for row in rows], default=_as_text)


def _as_text(value: object) -> str:
    isoformat = getattr(value, "isoformat", None)
    return str(isoformat()) if callable(isoformat) else str(value)


def query_rows(reply: QueryResponse) -> list[dict[str, Any]]:
    """The rows of a `Query` reply, each a dict of column to value in its own JSON type.

    Raises `QueryRowsUnreadableError` for a reply with no document (a graph-service older than ADR-218)
    and for a document that is not a JSON list of objects.
    """
    rows = read_document(
        reply.rows, field="the Query rows", sender="graph-service",
        since="ADR-218 (QueryResponse.rows)", error=QueryRowsUnreadableError,
    )
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise QueryRowsUnreadableError(Status.INTERNAL, "the Query rows are not a JSON list of rows")
    return rows
