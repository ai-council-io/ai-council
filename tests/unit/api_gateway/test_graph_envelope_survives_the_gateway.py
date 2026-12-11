"""Every key `get_project_graph` produces must survive the gateway hop (AF-245).

`response_model` is a filter, not documentation. A key graph-service returns and
`GraphDataResponse` does not declare is dropped between the two services, and
nothing fails while it happens — no error, no warning, no red test.

## The live defect this was written for

The ego view marks the entity the user asked about, so "the neighbourhood of X"
and "some graph" do not look identical. The renderer used to decide which node
that was by comparing its OWN `start_fqn` argument against the fqns coming back.
That can never match, and on 2026-08-20 it was watched not matching in a real
browser:

```
URL      ?start_fqn=python_package/ai-council.graph_service
payload  59 nodes, every fqn beginning a1000000-…::python_package/…
marked   0
```

`resolve_fqn` exists precisely so a caller MAY pass a shortened FQN, so the
caller's own string is the one identifier guaranteed not to appear in the
answer. The fix is for graph-service to name the centre it resolved — which
puts a new key on this envelope, and therefore under this gate.

## Why this runs the producer instead of listing the fields

A test that enumerates the expected keys is written by the same person who
forgot one, so it forgets the same key. Here the expected set is COMPUTED: the
domain function is executed against a fake repository over the scenarios whose
envelopes differ, and whatever it returns is what the schema must carry. A field
added upstream fails this test on the day it is added.
"""

from __future__ import annotations

from typing import Any

import pytest
from api_gateway.schemas.graph import CallCoverageItem, GraphDataResponse
from graph_service.domain.graph_view import get_project_graph

_A = "p1::python_package/proj.alpha"
_B = "p1::python_package/proj.beta"


class _FakeRepo:
    """Enough of a repository to let the domain function build its envelope."""

    def __init__(self, *, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    async def query(self, cypher: str, **_params: Any) -> list[dict[str, Any]]:
        # The lone-start-node fallback asks for one node and no relationship.
        if "type(r)" not in cypher:
            return [{"a_fqn": _A, "a_name": "alpha", "a_type": "PythonPackage"}]
        return self._rows


_EDGE_ROW: dict[str, Any] = {
    "a_fqn": _A, "a_name": "alpha", "a_type": "PythonPackage",
    "b_fqn": _B, "b_name": "beta", "b_type": "PythonPackage",
    "rel_type": "DEPENDS_ON", "weight": 3,
}

#: The scenarios whose envelopes differ. Each is a shape the REST edge must carry
#: whole: the whole-project view (no centre), a neighbourhood, and an entity whose
#: neighbourhood is empty — which graph-service answers with the start node alone,
#: on purpose, so "nothing depends on this" and "this does not exist" stay apart.
_SCENARIOS: list[tuple[str, list[dict[str, Any]], str | None]] = [
    ("whole project", [_EDGE_ROW], None),
    ("neighbourhood", [_EDGE_ROW], _A),
    ("lone entity", [], _A),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(("name", "rows", "start_fqn"), _SCENARIOS)
async def test_every_key_the_producer_returns_is_declared(
    name: str, rows: list[dict[str, Any]], start_fqn: str | None,
) -> None:
    produced = await get_project_graph(
        _FakeRepo(rows=rows),  # type: ignore[arg-type]
        project_id="p1",
        level="package",
        start_fqn=start_fqn,
    )
    declared = set(GraphDataResponse.model_fields)
    missing = set(produced) - declared
    assert not missing, (
        f"{name}: graph-service returns {sorted(missing)}, which GraphDataResponse does not "
        "declare — pydantic drops them silently between the two services"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("start_fqn", [None, _A], ids=["whole project", "neighbourhood"])
async def test_a_level_that_reads_calls_carries_its_coverage_through(start_fqn: str | None) -> None:
    """`call_coverage` (ADR-158) is non-empty only where a level reads CALLS: the nested items
    must be declared too, or pydantic drops their fields while keeping an empty-looking list."""

    class _CallRepo(_FakeRepo):
        async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:
            if "language" in cypher:
                return [{"language": "java"}, {"language": "kotlin"}]
            return await super().query(cypher, **params)

    produced = await get_project_graph(
        _CallRepo(rows=[_EDGE_ROW]),  # type: ignore[arg-type]
        project_id="p1", level="function", start_fqn=start_fqn,
    )

    assert produced["call_coverage"], "the scenario must exercise a non-empty coverage"
    for told in produced["call_coverage"]:
        assert set(told) <= set(CallCoverageItem.model_fields)
    assert GraphDataResponse.model_validate(produced).model_dump()["call_coverage"] == produced["call_coverage"]


@pytest.mark.asyncio
async def test_the_centre_is_the_resolved_fqn_not_the_argument() -> None:
    """The whole point: the answer names a node that IS in the answer.

    A renderer can only mark the centre if the identifier it is given appears
    among the nodes. `resolve_fqn` is allowed to rewrite the caller's argument,
    so the argument itself is the one string that may not.
    """
    produced = await get_project_graph(
        _FakeRepo(rows=[_EDGE_ROW]),  # type: ignore[arg-type]
        project_id="p1", level="package", start_fqn=_A,
    )
    assert produced["start_fqn"] == _A
    assert any(node["fqn"] == produced["start_fqn"] for node in produced["nodes"])


@pytest.mark.asyncio
async def test_the_whole_project_view_says_it_has_no_centre() -> None:
    """Empty rather than absent (control).

    A missing key and "not focused" must not look the same to a reader: one is a
    fact about this request, the other is a fact about which build answered it.
    """
    produced = await get_project_graph(
        _FakeRepo(rows=[_EDGE_ROW]),  # type: ignore[arg-type]
        project_id="p1", level="package",
    )
    assert produced["start_fqn"] == ""
