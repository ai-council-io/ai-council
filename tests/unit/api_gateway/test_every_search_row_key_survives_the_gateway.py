"""Every key a lexical search row carries must survive the gateway hop (ADR-204).

`SearchResultItem` is a `response_model` filter: a key graph-service puts on a search row and the
schema does not declare is dropped between the services with no error. Measured 2026-10-13 while
adding the test-code mark (`is_test`): the hop was already dropping `match_tier` and
`name_hits` — how a row matched, which `search_entities` documents as the thing a caller needs to
tell "the entity you named" from "something whose path holds one of your words" — and would
have dropped the new mark the same way.

The expected keys are COMPUTED by running the producer against a fake repository over the two
shapes a row takes (a search, and a label browse with no query), never listed here. The fake row
SETS every value — a key the producer only emits when a value is present would otherwise be
absent from both sides of the comparison — and a second test follows the value, not just the key.
"""

from __future__ import annotations

from typing import Any

import pytest
from api_gateway.schemas.search import SearchResponse, SearchResultItem
from graph_service.domain.search import search_entities


class _FakeRepo:
    """Answers the label catalogue, the repository segments, and one search row."""

    async def query(self, cypher: str, **_params: Any) -> list[dict[str, Any]]:
        if "db.labels()" in cypher:
            return [{"label": "Table"}, {"label": "Class"}]
        if cypher.startswith("MATCH (d:Directory)"):
            return [{"name": "keycloak"}]
        row = {
            "fqn": "p::table/Realm", "name": "Realm", "node_type": "Table", "loc": 12,
            "file_path": "a/b.java", "start_line": 3, "rank": 0, "name_hits": 1, "is_test": True,
        }
        return [{"results": [row], "total": 150}]


@pytest.mark.parametrize(("query", "label"), [("realm", ""), ("", "Table")])
async def test_the_schema_declares_every_key_of_a_search_row(query: str, label: str) -> None:
    produced = await search_entities(_FakeRepo(), "p", query, label=label)  # type: ignore[arg-type]
    row_keys = {key for row in produced["results"] for key in row}
    assert row_keys, "the fake produced no row — the gate would check nothing"
    assert row_keys <= set(SearchResultItem.model_fields), (
        f"dropped at the gateway: {sorted(row_keys - set(SearchResultItem.model_fields))}"
    )
    assert set(produced) <= set(SearchResponse.model_fields)


async def test_the_values_cross_the_gateway_not_only_the_keys() -> None:
    produced = await search_entities(_FakeRepo(), "p", "realm")  # type: ignore[arg-type]
    page = SearchResponse.model_validate(produced)
    item = page.results[0]
    assert (item.is_test, item.match_tier, item.name_hits) == (True, 0, 1)
    assert page.total == 150
