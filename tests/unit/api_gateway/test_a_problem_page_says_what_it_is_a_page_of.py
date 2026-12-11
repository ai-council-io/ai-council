"""Every key the problem read returns must survive the gateway hop, and the page must be a PAGE.

`response_model` is a filter, not documentation: a key graph-service returns and `SmellsResponse`
does not declare is dropped between the two services, and nothing fails while it happens — this
hop has already eaten four fields (`a-field-the-producer-returns-must-be-declared-at-every-hop-to-the-reader`).
The read became a page on 2026-10-16, which added three keys at once: whether the rows were
narrowed to the caller's files, and how many of those files the graph could and could not place.

## Why the keys matter, not just their presence

A page of 15 problems says two opposite things depending on `filtered_to_paths`: "these files are
nearly clean" when true, "here is the start of the project's pile" when false. And a path the
graph could not place contributes no problems at all, so silence about it reads as a clean file —
`paths_unresolved` is the difference between "no problems here" and "I could not look".

The expectations are COMPUTED: the real domain function runs against a fake repository over both
shapes it can answer in, and whatever it returns is what the schema must carry. A list of
expected keys typed here would be written by the same person who forgot one.
"""

from __future__ import annotations

from typing import Any

import pytest
from api_gateway.schemas.quality import SmellsResponse
from graph_service.domain.quality import get_smells_for_paths


class _FakeRepo:
    """Answers each query by what it asks for — the page, the totals, or a path resolution."""

    def __init__(self, *, rows: list[dict[str, Any]], totals: list[dict[str, Any]]) -> None:
        self._rows = rows
        self._totals = totals
        self.asked: list[str] = []

    async def query(self, cypher: str, **_params: Any) -> list[dict[str, Any]]:  # noqa: ANN401
        self.asked.append(cypher)
        if "count(*) AS cnt" in cypher:
            return self._totals
        if ":File" in cypher:
            # A path nobody could place: the graph holds no file by that spelling.
            return []
        return self._rows


def _repo() -> _FakeRepo:
    return _FakeRepo(
        rows=[{
            "type": "long_method", "severity": "high", "category": "code",
            "description": "a method", "file_path": "keycloak/A.java", "start_line": 10,
            "entity_fqn": "p::function/a", "detected_entities": [],
        }],
        totals=[{"severity": "high", "cnt": 561}, {"severity": "medium", "cnt": 6_000}],
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("paths", "limit"),
    [
        pytest.param([], 15, id="a page of the project"),
        pytest.param(["services/A.java"], 15, id="narrowed to a file the graph cannot place"),
    ],
)
async def test_every_key_the_problem_read_returns_is_declared_at_the_gateway(
    paths: list[str], limit: int,
) -> None:
    produced = await get_smells_for_paths(_repo(), "p1", paths, limit)  # type: ignore[arg-type]

    declared = set(SmellsResponse.model_fields)
    missing = sorted(set(produced) - declared)
    assert not missing, (
        "graph-service returns these and SmellsResponse drops them silently: " + ", ".join(missing)
    )


@pytest.mark.asyncio
async def test_the_total_is_the_project_s_and_the_narrowing_is_stated() -> None:
    narrowed = await get_smells_for_paths(_repo(), "p1", ["services/A.java"], 15)  # type: ignore[arg-type]
    whole = await get_smells_for_paths(_repo(), "p1", [], 15)  # type: ignore[arg-type]

    # The project's own count, from the count query — not the one row the page carries.
    assert narrowed["total"] == 6_561
    assert whole["total"] == 6_561
    assert narrowed["filtered_to_paths"] is True
    assert whole["filtered_to_paths"] is False
    # A path the graph could not place is SAID, so an empty page is not read as a clean file.
    assert narrowed["paths_unresolved"] == 1
    assert narrowed["paths_resolved"] == 0


@pytest.mark.asyncio
async def test_a_count_that_did_not_answer_falls_back_to_the_rows_never_to_zero() -> None:
    """The control for `A metric that cannot be computed says so, and never reports zero`."""
    repo = _FakeRepo(rows=[{"type": "god_class", "severity": "high"}], totals=[])

    page = await get_smells_for_paths(repo, "p1", [], 15)  # type: ignore[arg-type]

    assert page["total"] == 1, "the page's own rows are all this read knows"
    assert page["by_severity"] == {"high": 1}
