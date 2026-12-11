"""Structure is the share of packages outside a dependency cycle — never a count past a cap.

It was `1 - min(cycles / 5, 1)`: the fifth cycle zeroed the dimension for good, so Keycloak (a
couple of hundred) and a project with six small loops both read "Structure 0%" on the first screen
of the product — the saturation ADR-154 removed from reliability, left standing one dimension over.
And the count it capped was not a count of anything stable: `_detect_cycles` recorded one cycle per
DFS back edge, so the number depended on the order the walk met the packages, and a package reached
through a cross edge was in no recorded cycle at all.

Now a package is "in a cycle" when it sits in a strongly connected group of more than one package,
and the dimension is the share of the DSM's packages that are not. The DSMs here are PRODUCED by
`dependencies.get_dsm` from rows a store would return, so the shape under test is the producer's.
"""

from __future__ import annotations

from typing import Any

import pytest
from graph_service.domain import dependencies
from graph_service.domain.health_score import _compute

_NO_MEASURES: dict[str, Any] = {"by_source": {}, "total": 0}
_NO_QUALITY: dict[str, Any] = {"quality_scores": []}


class _Store:
    def __init__(self, edges: list[tuple[str, str]]) -> None:
        self._rows = [{"source": f"p::pkg/{a}", "target": f"p::pkg/{b}", "weight": 1} for a, b in edges]

    async def query(self, _cypher: str, **_params: Any) -> list[dict[str, Any]]:
        return self._rows


async def _structure(edges: list[tuple[str, str]]) -> float | None:
    dsm = await dependencies.get_dsm(_Store(edges), "p")  # type: ignore[arg-type]
    return _compute(_NO_QUALITY, _NO_MEASURES, dsm, 0)["breakdown"]["structure"]


def _chain(n: int) -> list[tuple[str, str]]:
    return [(f"c{i}", f"c{i + 1}") for i in range(n - 1)]


async def test_three_of_ten_packages_in_a_loop_is_seven_tenths() -> None:
    edges = [*_chain(7), ("a", "b"), ("b", "c"), ("c", "a"), ("c6", "a")]

    assert await _structure(edges) == 0.7


async def test_six_small_loops_among_a_hundred_packages_do_not_zero_it() -> None:
    """The saturating formula read this project exactly like one with every package in a loop."""
    loops = [(f"l{i}a", f"l{i}b") for i in range(6)] + [(f"l{i}b", f"l{i}a") for i in range(6)]

    assert await _structure([*_chain(88), *loops]) == 0.88


async def test_a_package_reached_by_a_cross_edge_is_in_the_loop_it_closes() -> None:
    """a→b→a, a→c, c→b: c is on the cycle a→c→b→a, though the depth-first walk meets it by a cross
    edge and records no back edge through it. d, depended on by c, is on no cycle."""
    edges = [("a", "b"), ("b", "a"), ("a", "c"), ("c", "b"), ("c", "d")]

    assert await _structure(edges) == 0.25


async def test_every_package_in_one_loop_is_zero_and_none_is_one() -> None:
    assert await _structure([("a", "b"), ("b", "c"), ("c", "a")]) == 0.0
    assert await _structure(_chain(5)) == 1.0


async def test_no_package_dependencies_is_not_measured() -> None:
    assert await _structure([]) is None


@pytest.mark.parametrize("edges", [
    [("a", "b"), ("b", "a"), ("a", "c"), ("c", "b"), ("c", "d")],
    [("x", "y"), ("y", "z"), ("z", "x"), ("z", "w"), ("w", "v"), ("v", "w")],
])
async def test_the_groups_do_not_depend_on_the_order_the_store_returns_rows(edges: list[tuple[str, str]]) -> None:
    forward = await dependencies.get_dsm(_Store(edges), "p")  # type: ignore[arg-type]
    backward = await dependencies.get_dsm(_Store(list(reversed(edges))), "p")  # type: ignore[arg-type]

    assert forward["cyclic_groups"] == backward["cyclic_groups"]
