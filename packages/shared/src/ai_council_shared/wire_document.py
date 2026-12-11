"""A bulk field that crosses gRPC as ONE JSON document, and the refusal when it is not there.

What it does not do: bound a document. A sender that puts a whole project into one field still sends
it whole — page it at the contract, as every bulk read must be.

betterproto decodes every repeated message in pure Python, in the event loop of whoever reads it:
~70 µs a `map` entry (a graph `Query` row, ADR-218) and ~53 µs a two-string message (a vector point's
hash, ADR-219), measured 2026-10-24 in analysis-worker's image. `json.loads` of the same rows takes
microseconds. So bulk rows travel as one `bytes` field holding one JSON document — the shape ADR-190
gave bulk writes — and both ends of each such field go through here.

An EMPTY field is never read as "nothing": a document always has at least `[]`, so emptiness means
the sender predates the field and filled the one it replaced, which no reader has any more.

Two document fields predate this module and keep their own codecs, each with the same empty-field
rule: `BatchUpsertRequest.rows` (`ai_council_shared.graph_batch`, ADR-190) and `ScrollPointsResponse.rows`
(`ai_council_shared.vector_scroll`, ADR-191, whose strict per-point refusal the index reconcile reads).
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from grpclib.const import Status
from grpclib.exceptions import GRPCError

__all__ = ["WireDocumentUnreadableError", "read_document", "write_document"]


class WireDocumentUnreadableError(GRPCError):
    """A document field that cannot be read.

    A `GRPCError`, so a caller's existing `except GRPCError` treats it as the failed call it is. Two
    causes, two statuses: an EMPTY field is a sender older than the field (`UNIMPLEMENTED`, the
    version-skew status), and bytes that are not JSON — or not the shape the field holds — are
    `INTERNAL`.
    """


def write_document(value: object, *, default: Callable[[Any], Any] | None = None) -> bytes:
    """*value* as the bytes of one JSON document — one `json.dumps`, not one per row."""
    return json.dumps(value, default=default, ensure_ascii=False, separators=(",", ":")).encode()


def read_document(
    raw: bytes,
    *,
    field: str,
    sender: str,
    since: str,
    error: type[WireDocumentUnreadableError] = WireDocumentUnreadableError,
) -> Any:  # noqa: ANN401 - the document's shape is the caller's to check
    """The JSON value *raw* holds, or *error* naming why it cannot be read.

    *field*, *sender* and *since* name the field, the service that fills it and the decision that
    introduced it, so the refusal says who to restart and onto what.
    """
    if not raw:
        raise error(
            Status.UNIMPLEMENTED,
            f"{sender} answered without {field}: it predates {since}; restart {sender} on the code "
            f"its callers run",
        )
    try:
        return json.loads(raw)
    except ValueError as exc:
        raise error(Status.INTERNAL, f"{field} from {sender} is not JSON: {exc}") from exc
