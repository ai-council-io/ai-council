"""On a branch, every problem row says which line it came from — the MCP half of `origin`.

graph-service answers a branch read as the base line PLUS the branch's overlay and marks each row
`origin: base | branch` (`knowledge/decision/235088dfade24597897f71dda4722d0f`). The overlay is
partial by construction, so a `base` row means "the branch was not asked about this", never "still
true on the branch". The REST answer carried the mark; none of the three MCP renderers printed it
(found 2026-09-23), so an agent on a branch read one undifferentiated list — and one kind could
appear twice with nothing to tell the two rows apart.

What this does NOT cover: an answer that is NOT branch-scoped cannot say whether the reader was on
the base line or on a branch the graph does not know — graph-service returns the same empty
`branch_scopes` for both. That is the producer's gap, not the renderer's.

The payloads are PRODUCED by the graph-service domain functions, over rows shaped as their Cypher
returns them, with a real overlay scope in `scopes`.
"""

from __future__ import annotations

import asyncio
import re
from typing import TYPE_CHECKING, Any, cast

import pytest
from graph_service.domain.quality import (
    KindPage,
    get_problem_kinds,
    get_problems_by_kind,
    get_riskiest_problems,
)
from mcp_server.tools.formatters import (
    format_problem_kinds,
    format_problems,
    format_riskiest_problems,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from graph_service.repository import Neo4jRepository

_PID = "p"
_OVERLAY = "p::overlay/branch/r1/feature-x"


class _Rows:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = rows

    async def query(self, _cypher: str, **_params: Any) -> list[dict[str, Any]]:
        return self.rows


def _produce(producer: Callable[..., Any], rows: list[dict[str, Any]], **kwargs: Any) -> dict:
    repo = cast("Neo4jRepository", _Rows(rows))
    return asyncio.run(producer(repo, _PID, **kwargs))


def _kind_row(origin: str) -> dict[str, Any]:
    return {
        "kind": "long_method", "label": "Long method", "source": "ai-council",
        "category": "maintainability", "origin": origin,
        "origin_scope": _PID if origin == "base" else _OVERLAY,
        "total": 2, "critical": 0, "high": 0, "medium": 2, "low": 0,
    }


def _problem_row(origin: str) -> dict[str, Any]:
    return {
        "source": "ai-council", "origin": origin, "severity": "medium",
        "message": f"Long method: handler ({origin})", "file_path": "src/app.py",
        "line": 10, "rule": "long_method", "entities": "[]", "package": None,
        "blast_radius": 1,
    }


def _hotspot_row(origin: str) -> dict[str, Any]:
    return {
        "file": f"src/{origin}.py", "package": None, "blast": 1, "problem_count": 1,
        "crit": 0, "high": 0, "medium": 1, "low": 0, "risk_score": 4,
        "problems": [{
            "kind": "long_method", "origin": origin, "origin_scope": _PID,
            "source": "ai-council", "severity": "medium",
            "message": f"Long method ({origin})", "line": 3, "rule": "long_method",
        }],
    }


def _rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """A query that RETURNs one row per item answers with the items themselves."""
    return rows


def _kind_page(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """`GET_PROBLEMS_BY_KIND_CYPHER` answers one row: the kind's count and the page."""
    base = sum(1 for r in rows if r["origin"] == "base")
    return [{"total": len(rows), "base_total": base, "page": rows}]


async def _problems_of_long_method(repo: Neo4jRepository, pid: str, **kw: Any) -> dict:  # noqa: ANN401
    return await get_problems_by_kind(repo, pid, KindPage("long_method"), **kw)


_SURFACES: dict[str, tuple[
    Callable[..., Any], Callable[[str], dict], Callable[[list[dict[str, Any]]], list[dict[str, Any]]],
    Callable[[dict], str],
]] = {
    "list_problem_kinds": (get_problem_kinds, _kind_row, _rows, format_problem_kinds),
    "get_problems_of_kind": (_problems_of_long_method, _problem_row, _kind_page, format_problems),
    "get_riskiest_problems": (get_riskiest_problems, _hotspot_row, _rows, format_riskiest_problems),
}


def _render(surface: str, *, on_branch: bool) -> str:
    producer, row, answer, formatter = _SURFACES[surface]
    scopes = {"scopes": [_PID, _OVERLAY]} if on_branch else {}
    data = _produce(producer, answer([row("base"), row("branch")]), **scopes)
    return formatter(data)


@pytest.mark.parametrize("surface", sorted(_SURFACES))
class TestEveryRowNamesItsLine:
    def test_both_lines_are_named_on_a_branch(self, surface: str) -> None:
        out = _render(surface, on_branch=True)
        # Read off the ROW tags: the note beside them quotes both values too, and a page whose
        # rows carried nothing would pass a search of the whole text (measured by mutation).
        marks = re.findall(r'<(?:kind|problem)\b[^>]*\borigin="(\w+)"', out)
        assert sorted(marks) == ["base", "branch"], (
            f"{surface}: rows carry {marks!r} — each row must name its own line"
        )

    def test_what_a_base_row_means_is_said_once(self, surface: str) -> None:
        out = _render(surface, on_branch=True)
        assert out.count("not re-checked on your branch") == 1, (
            f"{surface}: a base row reads as 'still true on the branch' unless the page says "
            f"otherwise, and says it once"
        )

    def test_an_answer_about_one_line_carries_no_marks(self, surface: str) -> None:
        """The control: a reader on the base line gets the page it always got."""
        out = _render(surface, on_branch=False)
        assert "origin=" not in out
        assert "not re-checked on your branch" not in out
