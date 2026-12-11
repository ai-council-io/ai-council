"""`GetTree` / `GetTreePath` over gRPC: a refusal carries the status that names its fixer (ADR-161).

The domain refuses two things and each must reach the caller as itself: a page outside the bounds
is the caller's to fix (INVALID_ARGUMENT), a parent the tree does not hold is a stale or foreign
link (NOT_FOUND). Falling through as UNKNOWN would reach the browser as a 500 — the one reading
that invites a retry that cannot succeed. The repository is faked at its query seam, so the
domain's own code decides which refusal happens; the level and path semantics themselves are
pinned against a real Neo4j in
`tests/integration/test_the_code_tree_is_served_one_level_at_a_time_neo4j.py`.
"""
from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_proto.ai_council.graph.v1 import ProjectEntityRequest, TreeRequest
from graph_service.domain import tree
from graph_service.servicer import GraphServiceImpl
from grpclib.const import Status as GRPCStatus
from grpclib.exceptions import GRPCError

PID = "11111111-1111-1111-1111-111111111111"
ROOT = f"{PID}::directory/."


def _servicer(answers: dict[str, list[dict[str, Any]]]) -> tuple[GraphServiceImpl, AsyncMock]:
    """A servicer whose store answers each query text with the rows given for it (else none)."""
    repo = MagicMock()

    async def query(cypher: str, **_params: Any) -> list[dict[str, Any]]:
        return answers.get(cypher, [])

    repo.query = AsyncMock(side_effect=query)
    return GraphServiceImpl(repository=repo), repo.query


async def test_a_page_outside_the_bounds_is_the_callers_to_fix() -> None:
    servicer, _ = _servicer({})

    with pytest.raises(GRPCError) as caught:
        await servicer.get_tree(TreeRequest(project_id=PID, limit=tree.TREE_PAGE_MAX + 1))

    assert caught.value.status is GRPCStatus.INVALID_ARGUMENT
    assert str(tree.TREE_PAGE_MAX) in str(caught.value.message), "the refusal names the bound"


async def test_a_parent_the_tree_does_not_hold_is_not_found() -> None:
    servicer, _ = _servicer({})  # the total query finds no such parent

    with pytest.raises(GRPCError) as caught:
        await servicer.get_tree(TreeRequest(project_id=PID, parent_fqn=f"{PID}::python_package/src"))

    assert caught.value.status is GRPCStatus.NOT_FOUND
    assert "python_package/src" in str(caught.value.message)


async def test_no_limit_asks_for_the_default_page() -> None:
    servicer, query = _servicer({
        tree.TREE_ROOTS_TOTAL_CYPHER: [{"total": 1}],
        tree.TREE_ROOTS_PAGE_CYPHER: [{"fqn": ROOT, "node_type": "Directory", "name": ".", "child_count": 3}],
    })

    resp = await servicer.get_tree(TreeRequest(project_id=PID))

    page_calls = [c for c in query.await_args_list if c.args[0] == tree.TREE_ROOTS_PAGE_CYPHER]
    assert [c.kwargs["limit"] for c in page_calls] == [tree.TREE_PAGE_DEFAULT]
    assert json.loads(resp.json_payload) == {
        "parent_fqn": "",
        "nodes": [{"fqn": ROOT, "name": "/", "node_type": "Directory", "child_count": 3, "folded": []}],
        "total": 1,
        "offset": 0,
        "next_offset": None,
    }


async def test_the_path_travels_as_json() -> None:
    servicer, _ = _servicer({
        tree.TREE_CHAIN_CYPHER: [{"chain": [ROOT, f"{PID}::file/a.py"]}],
        tree.TREE_ROOT_INDEX_CYPHER: [{"index": 0}],
        tree.TREE_STEP_INDEX_CYPHER: [{"fqn": f"{PID}::file/a.py", "index": 4}],
    })

    resp = await servicer.get_tree_path(ProjectEntityRequest(project_id=PID, fqn=f"{PID}::file/a.py"))

    assert json.loads(resp.json_payload)["steps"] == [
        {"parent_fqn": "", "fqn": ROOT, "index": 0},
        {"parent_fqn": ROOT, "fqn": f"{PID}::file/a.py", "index": 4},
    ]
