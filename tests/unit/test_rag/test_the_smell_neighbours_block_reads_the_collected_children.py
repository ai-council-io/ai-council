"""The smell-neighbours block reads `children` as the list the query collected (ADR-218).

`SMELL_NEIGHBORS_CYPHER` returns `collect({name, type})` per imported module. Until ADR-218 the list
crossed as its JSON text and the reader parsed it; now it arrives a list, built here by graph-service's
own codec. A child Neo4j collected with no name (`OPTIONAL MATCH` found nothing) is left out.
"""

from __future__ import annotations

import pytest
from rag_service.assembler import ContextAssembler
from rag_service.grpc_server import MAX_CHILDREN_PER_MODULE, SMELL_NEIGHBORS_CYPHER, RAGServiceServicer
from rag_service.router import QueryRouter

from tests.graph_query_doubles import query_reply


class _Graph:
    def __init__(self, *rows: dict[str, object]) -> None:
        self._rows = rows

    async def query(self, request: object, **_kw: object) -> object:
        assert getattr(request, "cypher", None) == SMELL_NEIGHBORS_CYPHER
        return query_reply(*self._rows)


async def _block(*rows: dict[str, object]) -> str:
    servicer = RAGServiceServicer(router=QueryRouter(), assembler=ContextAssembler())
    return await servicer._fetch_smell_neighbors(_Graph(*rows), "pid", ["pid::smell/1"])  # type: ignore[arg-type]  # noqa: SLF001


def test_the_projection_returns_the_columns_read_here() -> None:
    for column in ("AS target_fqn", "AS target_type", "AS children"):
        assert column in SMELL_NEIGHBORS_CYPHER, f"the rows below carry what the query projects: {column}"


@pytest.mark.asyncio
async def test_a_module_lists_its_named_children() -> None:
    block = await _block({
        "target_fqn": "pid::domain.ports", "target_type": "PythonModule",
        "children": [{"name": "Repository", "type": "Class"}, {"name": None, "type": None}],
    })

    assert block == "  PythonModule pid::domain.ports contains: Class Repository"


@pytest.mark.asyncio
async def test_a_module_with_no_children_says_so() -> None:
    block = await _block({"target_fqn": "pid::empty", "target_type": "PythonModule", "children": []})

    assert block == "  PythonModule pid::empty (no children)"


@pytest.mark.asyncio
async def test_a_row_naming_no_module_adds_no_line() -> None:
    assert await _block({"target_fqn": None, "target_type": None, "children": None}) == ""


@pytest.mark.asyncio
async def test_a_module_with_more_children_than_shown_counts_the_rest() -> None:
    children = [{"name": f"C{i}", "type": "Class"} for i in range(MAX_CHILDREN_PER_MODULE + 3)]

    block = await _block({"target_fqn": "pid::big", "target_type": "PythonModule", "children": children})

    assert block.endswith(" (+3 more)")
    assert block.count("Class C") == MAX_CHILDREN_PER_MODULE
