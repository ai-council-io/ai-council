"""The points of a `ListPointHashes` page: one JSON document, written by vector-service, read by every writer.

What it does not do: bound a page. The page size is the request's (`ListPointHashesRequest.page_size`,
clamped by vector-service), and a reader walks the pages itself.

`ListPointHashesResponse.hashes` replaced `repeated PointHash { id, content_hash }` (ADR-219). betterproto
decodes such a message in ~53 µs, in pure Python, in the event loop of the writer reading the page: a
2 000-point page took 106 ms and a 10 000-point page 565 ms in analysis-worker's image, against 0.8 ms and
3.9 ms for the same pages as one document (measured 2026-10-24). keycloak's vector pass reads ~112 000
hashes a collection.

The document is a JSON list of `[point_id, content_hash]` pairs. A `content_hash` is empty for a point
that predates content-hash tracking; the writer treats it as changed.
"""

from __future__ import annotations

from collections.abc import Mapping

from ai_council_proto.ai_council.vector.v1 import ListPointHashesResponse
from grpclib.const import Status

from ai_council_shared.wire_document import WireDocumentUnreadableError, read_document, write_document

__all__ = ["PointHashesUnreadableError", "encode_point_hashes", "point_hashes"]


class PointHashesUnreadableError(WireDocumentUnreadableError):
    """A `ListPointHashes` page whose points cannot be read.

    An EMPTY field is a vector-service older than ADR-219 (`UNIMPLEMENTED` — it fills `points`, which no
    reader has any more). Read as "no points", it would make every point look new to the writer — a full
    re-embed — and none of them a prune candidate. A document that is not pairs is `INTERNAL`.
    """


def encode_point_hashes(hashes: Mapping[str, str]) -> bytes:
    """The `ListPointHashesResponse.hashes` document for *hashes* (point id to content hash)."""
    return write_document([[point_id, content_hash] for point_id, content_hash in hashes.items()])


def point_hashes(reply: ListPointHashesResponse) -> dict[str, str]:
    """The page's points, point id (as vector-service stores it) to content hash.

    Raises `PointHashesUnreadableError` for a page with no document (a vector-service older than ADR-219)
    and for a document that is not a JSON list of `[point_id, content_hash]` string pairs.
    """
    pairs = read_document(
        reply.hashes, field="the point hashes", sender="vector-service",
        since="ADR-219 (ListPointHashesResponse.hashes)", error=PointHashesUnreadableError,
    )
    if not isinstance(pairs, list) or not all(_is_pair(pair) for pair in pairs):
        raise PointHashesUnreadableError(
            Status.INTERNAL, "the point hashes are not a JSON list of [point_id, content_hash] pairs",
        )
    return dict(pairs)


def _is_pair(value: object) -> bool:
    return (
        isinstance(value, list) and len(value) == 2
        and isinstance(value[0], str) and isinstance(value[1], str)
    )
