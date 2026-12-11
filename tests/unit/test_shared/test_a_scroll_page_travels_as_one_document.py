"""A `ScrollPoints` page carries its points as one JSON document, built and read by one codec (ADR-191).

The measurement of ADR-190, met again one RPC later: betterproto parses a response in pure Python,
and a page of 1 000 four-string point messages (200 KiB) took 84.8 ms to parse in the process that
reads it — a slice of the orchestrator worker's event loop per page, 4 756 pages at ten times the
largest collection. The same page as one document decodes in one to two milliseconds.

Pinned here: the round trip, the refusals (each names the point and what is wrong), the empty page
that is a page and the empty field that is not, and the response's shape — read off the generated
message, so a field that brings the per-point messages back fails here.
"""

from __future__ import annotations

import dataclasses
import json
import typing

import betterproto
import pytest
from ai_council_proto.ai_council.vector.v1 import ScrollPointsResponse
from ai_council_shared.vector_scroll import (
    PointRow,
    ScrollPayloadError,
    decode_point_rows,
    encode_point_rows,
)

ROWS = [
    PointRow(id="7c9e6679-7425-40de-944b-e07fc1f90ae7", fqn="p::python_class/a.A", project_id="p",
             label="Class"),
    PointRow(id="12", fqn="", project_id="p", label="Function"),
    PointRow(id="13", fqn="p::knowledge/note/ünïcode", project_id="p::overlay/r/main",
             label="KnowledgeEntry"),
]


def test_a_page_comes_back_as_it_went() -> None:
    assert decode_point_rows(encode_point_rows(ROWS)) == ROWS


def test_an_empty_page_is_a_page() -> None:
    encoded = encode_point_rows([])
    assert encoded == b"[]"
    assert decode_point_rows(encoded) == []


def test_a_page_without_its_document_is_refused() -> None:
    """proto3 sends no field as b"" — a server that did not write the document at all. Read as an
    empty page it would end a collection's pass in silence, as if the collection were empty."""
    with pytest.raises(ScrollPayloadError, match="no document"):
        decode_point_rows(b"")


@pytest.mark.parametrize(
    ("document", "named"),
    [
        (b"{not json", "not a JSON document"),
        (json.dumps({"points": []}).encode(), "array"),
        (json.dumps([["1", "p::a", "p", "Class"]]).encode(), "point 0"),
        (json.dumps([{"id": "1", "fqn": "p::a", "project_id": "p"}]).encode(), "label"),
        (json.dumps([{"id": "1", "fqn": "p::a", "project_id": "p", "label": "C", "vector": []}]).encode(),
         "vector"),
        (json.dumps([{"id": 1, "fqn": "p::a", "project_id": "p", "label": "C"}]).encode(), "id"),
    ],
    ids=["not json", "not an array", "a row that is not an object", "a missing key",
         "an unknown key", "a value that is not a string"],
)
def test_a_document_of_the_wrong_shape_is_refused_by_name(document: bytes, named: str) -> None:
    with pytest.raises(ScrollPayloadError, match=named):
        decode_point_rows(document)


def test_the_response_carries_no_message_per_point() -> None:
    """Read off the generated class: a repeated message field is the per-point parse coming back."""
    hints = typing.get_type_hints(ScrollPointsResponse)
    repeated_messages = [
        f.name for f in dataclasses.fields(ScrollPointsResponse)
        if typing.get_origin(hints[f.name]) is list
        and any(isinstance(arg, type) and issubclass(arg, betterproto.Message)
                for arg in typing.get_args(hints[f.name]))
    ]
    assert repeated_messages == [], (
        f"ScrollPointsResponse carries {repeated_messages} as repeated messages again — betterproto "
        "parses each one in pure Python, 84.8 ms a page of 1 000 (ADR-191)"
    )
    assert hints["rows"] is bytes
