"""A page of one problem kind says how many problems the kind has and where the next page starts.

Before (defect `knowledge/note/ef2e77f19f394e2590d162fc83a31638`, measured 2026-11-17): the page printed
`total="300"` for a kind of 2 220, offered no way past the 300th row, and 300 rows came to 71 757
characters — more than the client takes, so the whole answer was set aside as a file.

Every payload here is PRODUCED by graph-service's `get_problems_by_kind` over the row its query returns,
so the renderer is read against what the producer emits rather than against a hand-built dict.

What this does NOT cover: whether the query itself counts and slices correctly on a real store — that is
`tests/integration/test_a_kind_is_paged_through_every_problem_neo4j.py`.
"""

from __future__ import annotations

import asyncio
import xml.etree.ElementTree as ET
from typing import TYPE_CHECKING, Any, cast

from graph_service.domain.quality import KindPage, get_problems_by_kind
from mcp_server.tools.formatters import format_problems
from mcp_server.tools.response_budget import RESPONSE_TOKEN_BUDGET, estimate_tokens

if TYPE_CHECKING:
    from graph_service.repository import Neo4jRepository

PID = "p"
OVERLAY = "p::overlay/branch/r1/feature-x"
KIND = "python:S7503"


class _Store:
    def __init__(self, answer: list[dict[str, Any]]) -> None:
        self.answer = answer

    async def query(self, _cypher: str, **_params: Any) -> list[dict[str, Any]]:  # noqa: ANN401
        return self.answer


def _row(i: int, *, origin: str = "base", message: str = "") -> dict[str, Any]:
    return {
        "source": "sonarqube", "severity": "low", "origin": origin,
        "origin_scope": PID if origin == "base" else OVERLAY,
        "message": message or f"Use asynchronous features in this function ({i}).", "title": "",
        "file_path": f"tests/unit/test_{i:04d}.py", "line": i + 1, "rule": KIND,
        "entities": [], "package": None, "blast_radius": 0,
    }


def _render(
    total: int, rows: list[dict[str, Any]], *, offset: int = 0, limit: int = 50,
    base_total: int | None = None, on_branch: bool = False,
) -> str:
    answer = [{"total": total, "base_total": total if base_total is None else base_total, "page": rows}]
    repo = cast("Neo4jRepository", _Store(answer))
    scopes = [PID, OVERLAY] if on_branch else None
    data = asyncio.run(get_problems_by_kind(repo, PID, KindPage(KIND, offset, limit), scopes=scopes))
    return format_problems(data)


def _int(element: ET.Element, attr: str) -> int:
    return int(element.attrib[attr])


def test_the_head_names_the_kinds_count_and_the_page() -> None:
    out = _render(2220, [_row(i) for i in range(3)], limit=3)
    root = ET.fromstring(out)

    assert (_int(root, "total"), _int(root, "offset"), _int(root, "shown")) == (2220, 0, 3)
    more = root.find("more")
    assert more is not None, "a page with 2 217 problems after it must say so"
    assert (_int(more, "next_offset"), _int(more, "remaining")) == (3, 2217)
    assert "offset=3" in (more.text or "")


def test_a_page_longer_than_the_client_takes_is_cut_and_the_next_one_starts_where_it_stopped() -> None:
    """The cut rows are not lost: the next page starts at the first row this one did not show.

    Red on `next_offset = offset + limit`, which would skip every row the budget cut.
    """
    long = "x" * 400
    out = _render(5000, [_row(i, message=long) for i in range(500)], offset=1000, limit=500)
    root = ET.fromstring(out)

    assert estimate_tokens(out) <= RESPONSE_TOKEN_BUDGET
    shown, cut = _int(root, "shown"), _int(root, "budget_omitted")
    assert shown > 0 and cut > 0
    assert shown + cut == 500
    assert len(root.findall("problem")) == shown
    more = root.find("more")
    assert more is not None
    assert _int(more, "next_offset") == 1000 + shown
    assert _int(more, "remaining") == 5000 - 1000 - shown


def test_the_last_page_offers_no_more() -> None:
    root = ET.fromstring(_render(3, [_row(i) for i in range(3)]))

    assert root.find("more") is None
    assert "budget_omitted" not in root.attrib


def test_an_offset_past_the_end_says_how_many_there_are() -> None:
    out = _render(2220, [], offset=5000)
    root = ET.fromstring(out)

    assert (_int(root, "total"), _int(root, "shown")) == (2220, 0)
    assert "None found" not in out, "the kind has problems; this offset is past them"
    note = root.find("note")
    assert note is not None and "2220" in (note.text or "")
    assert root.find("more") is None


def test_an_empty_kind_says_none_found() -> None:
    assert "None found" in _render(0, [])


def test_a_branch_page_counts_its_lines_apart() -> None:
    root = ET.fromstring(_render(
        5, [_row(0), _row(1, origin="branch")], base_total=3, on_branch=True,
    ))

    assert (_int(root, "base"), _int(root, "branch")) == (3, 2)


def test_a_base_page_carries_no_line_counts() -> None:
    """The control: a reader on the base line gets no branch vocabulary."""
    root = ET.fromstring(_render(5, [_row(0)]))

    assert "base" not in root.attrib and "branch" not in root.attrib
