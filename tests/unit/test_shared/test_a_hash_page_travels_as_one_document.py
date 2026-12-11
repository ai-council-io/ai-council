"""A `ListPointHashes` page carries its points as one JSON document, read back pair for pair (ADR-219).

The page carried `repeated PointHash { id, content_hash }` until ADR-219. betterproto decodes such a message
in ~53 µs, in the event loop of the writer reading the page: a 2 000-point page took 106 ms and a 10 000-point
page 565 ms in analysis-worker's image (2026-10-24), and a keycloak vector pass reads ~112 000 hashes a
collection.

What this pins, on the codec vector-service writes with and every writer reads with
(`ai_council_shared.point_hashes`):

* every pair comes back as it was written, an empty hash (a point older than content hashes) included;
* no points is a fact (`{}`); an EMPTY field is a vector-service that predates ADR-219 and is refused —
  read as "no points", it would make every point new to the writer and none of them a prune candidate;
* a document that is not pairs is refused;
* the page that held the loop for half a second decodes in milliseconds.
"""

from __future__ import annotations

import hashlib
import time
import uuid

import pytest
from ai_council_proto.ai_council.vector.v1 import ListPointHashesResponse
from ai_council_shared.point_hashes import PointHashesUnreadableError, encode_point_hashes, point_hashes
from grpclib.const import Status


def _page(hashes: bytes) -> ListPointHashesResponse:
    """The page as it crosses the wire: encoded and parsed, not handed over as an object."""
    return ListPointHashesResponse().parse(bytes(ListPointHashesResponse(hashes=hashes, next_page_offset="c")))


def test_every_pair_comes_back_as_it_was_written() -> None:
    stored = {str(uuid.UUID(int=1)): "a" * 64, str(uuid.UUID(int=2)): ""}

    assert point_hashes(_page(encode_point_hashes(stored))) == stored


def test_no_points_is_an_empty_map() -> None:
    assert point_hashes(_page(encode_point_hashes({}))) == {}


def test_an_empty_field_is_a_vector_service_older_than_the_field_and_is_refused() -> None:
    with pytest.raises(PointHashesUnreadableError) as caught:
        point_hashes(_page(b""))

    assert caught.value.status is Status.UNIMPLEMENTED
    message = str(caught.value.message)
    assert "vector-service" in message and "ADR-219" in message


@pytest.mark.parametrize(("document", "named"), [
    (b"not json", "not JSON"),
    (b'{"id": "h"}', "not a JSON list of [point_id, content_hash] pairs"),
    (b'[["id"]]', "not a JSON list of [point_id, content_hash] pairs"),
    (b'[["id", 1]]', "not a JSON list of [point_id, content_hash] pairs"),
])
def test_a_document_that_is_not_pairs_is_refused_naming_what_it_was(document: bytes, named: str) -> None:
    with pytest.raises(PointHashesUnreadableError) as caught:
        point_hashes(_page(document))

    assert caught.value.status is Status.INTERNAL
    assert named in str(caught.value.message)


def test_a_full_page_decodes_in_milliseconds() -> None:
    """10 000 points — `_HASH_PAGE_SIZE` — as vector-service sends them. The message form took 565 ms."""
    stored = {str(uuid.uuid4()): hashlib.sha256(str(i).encode()).hexdigest() for i in range(10_000)}
    wire = bytes(ListPointHashesResponse(hashes=encode_point_hashes(stored)))

    best = min(_decode_seconds(wire) for _ in range(3))

    assert best < 0.05, f"a full hash page took {best * 1000:.0f} ms to decode in the writer's loop"


def _decode_seconds(wire: bytes) -> float:
    start = time.perf_counter()
    page = point_hashes(ListPointHashesResponse().parse(wire))
    elapsed = time.perf_counter() - start
    assert len(page) == 10_000
    return elapsed
