"""Pages of vector-service's `ListPointHashes` for test doubles — built by the codec vector-service writes with.

A double that hands a writer a page it typed by hand proves the writer against its author's belief about
the wire. This builds the page with `ai_council_shared.point_hashes.encode_point_hashes`, the server's own
codec, and passes it through the message's bytes, so a writer under test meets what vector-service sends
(ADR-219).
"""

from __future__ import annotations

from collections.abc import Mapping

from ai_council_proto.ai_council.vector.v1 import ListPointHashesResponse
from ai_council_shared.point_hashes import encode_point_hashes


def hash_page(
    hashes: Mapping[str, str] | None = None, *, next_page_offset: str = "",
) -> ListPointHashesResponse:
    """A page carrying *hashes* (point id as Qdrant stores it, to content hash), as it arrives off the wire."""
    page = ListPointHashesResponse(hashes=encode_point_hashes(hashes or {}), next_page_offset=next_page_offset)
    return ListPointHashesResponse().parse(bytes(page))
