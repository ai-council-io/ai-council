"""A graph `Query` reply carries its rows as one JSON document, read back value for value (ADR-218).

`QueryResponse` carried its rows as `repeated Record { map<string, string> values }` until ADR-218. betterproto
decodes a map entry in ~70 µs, in pure Python, in the caller's event loop: one 500-row page of the vector
pass (14 columns) decoded in 0.42–0.58 s inside analysis-worker's image (2026-10-24), and keycloak's pass
reads ~225 such pages. Every non-string value travelled as its JSON text, so NULL arrived as "null" and
each reader decoded fields by hand.

What this pins, on the codec graph-service writes with and every caller reads with
(`ai_council_shared.graph_query`):

* every value comes back in its own JSON type — a string, a number, NULL as `None`, a boolean, a list,
  a map — and a value JSON has no type for goes as its ISO text, or as its text;
* no rows is a fact (`[]`); an EMPTY field is a server that predates ADR-218 and is refused, never read
  as "no rows" — a reader that took it for an empty result would answer every question with nothing;
* a document that is not a list of rows is refused, naming what it was;
* the page that held the loop for half a second decodes in milliseconds.
"""

from __future__ import annotations

import datetime
import json
import time

import pytest
from ai_council_proto.ai_council.graph.v1 import QueryResponse
from ai_council_shared.graph_query import QueryRowsUnreadableError, encode_rows, query_rows
from grpclib.const import Status


def _reply(rows: bytes) -> QueryResponse:
    """The reply as it crosses the wire: encoded and parsed, not handed over as an object."""
    return QueryResponse().parse(bytes(QueryResponse(rows=rows, columns=["x"])))


def test_every_value_comes_back_in_its_own_type() -> None:
    row = {
        "fqn": "p::java_class/org.acme.Gzip", "count": 3, "ratio": 0.5, "missing": None, "flag": True,
        "labels": ["Entity", "Class"], "props": {"name": "Gzip", "loc": 12}, "json_text": '["kept", "as text"]',
    }

    [back] = query_rows(_reply(encode_rows([row])))

    assert back == row
    assert back["json_text"] == '["kept", "as text"]', "a string that looks like JSON stays the string it was"


def test_a_value_json_has_no_type_for_goes_as_its_iso_text_or_its_text() -> None:
    """A Neo4j date has `isoformat`; a value with neither a JSON type nor `isoformat` goes as `str`."""
    when = datetime.datetime(2026, 10, 24, 1, 2, 3, tzinfo=datetime.UTC)

    [back] = query_rows(_reply(encode_rows([{"at": when, "span": datetime.timedelta(seconds=90)}])))

    assert back == {"at": "2026-10-24T01:02:03+00:00", "span": "0:01:30"}


def test_no_rows_is_an_empty_list() -> None:
    assert query_rows(_reply(encode_rows([]))) == []


def test_an_empty_field_is_a_server_older_than_the_field_and_is_refused() -> None:
    """A server before ADR-218 fills `records`, which a new reader no longer has: the reply arrives with
    `rows` empty. Read as no rows, every lookup would answer "nothing there" until the server restarts."""
    with pytest.raises(QueryRowsUnreadableError) as caught:
        query_rows(_reply(b""))

    assert caught.value.status is Status.UNIMPLEMENTED
    assert "graph-service" in str(caught.value.message) and "ADR-218" in str(caught.value.message)


@pytest.mark.parametrize(("document", "named"), [
    (b"not json", "not JSON"),
    (b'{"fqn": "x"}', "not a JSON list of rows"),
    (b'[["fqn", "x"]]', "not a JSON list of rows"),
])
def test_a_document_that_is_not_rows_is_refused_naming_what_it_was(document: bytes, named: str) -> None:
    with pytest.raises(QueryRowsUnreadableError) as caught:
        query_rows(_reply(document))

    assert caught.value.status is Status.INTERNAL
    assert named in str(caught.value.message)


def test_the_vector_pass_page_decodes_in_milliseconds() -> None:
    """500 rows of the 14 columns the vector pass reads, each the size it is on keycloak (2026-10-24: a
    page was 215–233 KB). The `map<string, string>` form of this page decoded in 0.42–0.58 s."""
    rows = [
        {
            "fqn": f"12e860e7-5b33-4bdf-969b-978719d3c8af::java_function/org.keycloak.services.Resource{i}.method{i}",
            **{f"field_{c}": "x" * 24 for c in range(12)},
            "file_path": f"keycloak/services/src/main/java/org/keycloak/services/Resource{i}.java",
        }
        for i in range(500)
    ]
    wire = bytes(QueryResponse(rows=encode_rows(rows), columns=list(rows[0])))
    assert len(wire) > 200_000, "the page is the size it is on keycloak"

    best = min(_decode_seconds(wire) for _ in range(3))

    assert best < 0.05, f"a vector-pass page took {best * 1000:.0f} ms to decode in the caller's loop"


def _decode_seconds(wire: bytes) -> float:
    start = time.perf_counter()
    rows = query_rows(QueryResponse().parse(wire))
    elapsed = time.perf_counter() - start
    assert len(rows) == 500
    return elapsed


def test_the_codec_writes_one_document_for_the_whole_reply() -> None:
    """One `json.dumps` for the reply, not one per value: what the server sends is a single JSON list."""
    assert json.loads(encode_rows([{"a": 1}, {"a": 2}])) == [{"a": 1}, {"a": 2}]
