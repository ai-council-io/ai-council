"""A branch the caller asked for and did not get is said out loud.

An entry's branch anchor is written when it is CREATED and no EDIT moves it. That is deliberate:
an edit made from somebody's feature branch must not drag a settled entry out of the default
view. Moving it is a separate, deliberate act by its author or an admin (ADR-116,
`update_knowledge(move_to_current_branch=True)`), never a side effect of storing.

What was wrong is that `store_knowledge` accepts a `branch` argument, documents it as deciding
the anchor, and — on an entry that already exists — dropped it without a word. Found
2026-08-23 by storing an entry while on `research/associative-memory`, finding it anchored to
`stable`, re-storing WITH the branch named, and watching nothing change. The response said
"stored".

Same defect class this module has now paid for four times in the other direction — a computed
value dropped before its reader. Here a supplied value dies just as quietly on the way in.
"""
from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock

import pytest
from graph_service.domain.anchors import BranchAnchor
from graph_service.domain.knowledge.entries import _upsert_existing_entry
from graph_service.domain.knowledge.rows import _TitleLookup

PID = "11111111-1111-1111-1111-111111111111"
FQN = f"{PID}::knowledge/decision/subject"


def _repo(anchored_to: list[str]) -> Any:
    repo = AsyncMock()

    async def dispatch(cypher: str, **params: Any) -> list[dict[str, Any]]:
        if "ANCHORED_IN" in cypher and "collect(DISTINCT b.name)" in cypher:
            return [{"names": anchored_to}]
        if "RETURN k.fqn AS fqn" in cypher or "SET" in cypher:
            return [{"fqn": FQN, "type": "decision", "title": "t",
                     "format": "markdown", "tags": "[]", "linked_count": 0,
                     "content": "body"}]
        return []

    repo.query.side_effect = dispatch
    return repo


async def _upsert(anchored_to: list[str], requested: list[str] | None) -> dict[str, Any]:
    return await _upsert_existing_entry(
        _repo(anchored_to), PID, FQN,
        requested_anchors=(
            None if requested is None
            else [BranchAnchor(repo_id="r", branch=b) for b in requested]
        ),
        entry_type="decision", title="t", content="body", fmt="markdown",
        tags=None, affected_patterns=None, author_ids=None, found=_TitleLookup(),
    )


@pytest.mark.asyncio
async def test_a_branch_that_was_asked_for_and_not_applied_is_named() -> None:
    result = await _upsert(["stable"], ["research/associative-memory"])

    assert result["anchor_request_ignored"] == ["research/associative-memory"]
    assert result["anchored_branches"] == ["stable"], (
        "and the caller is told where the entry actually lives"
    )


@pytest.mark.asyncio
async def test_asking_for_the_branch_it_is_already_on_reports_nothing() -> None:
    """Silence is right when nothing was refused. A notice on every store would be noise,
    and noise is how a real notice stops being read."""
    result = await _upsert(["stable"], ["stable"])

    assert result["anchor_request_ignored"] == []


@pytest.mark.asyncio
async def test_asking_for_no_branch_reports_nothing() -> None:
    """Omitting `branch` is not a refused request — it is not a request."""
    result = await _upsert(["stable"], None)

    assert result["anchor_request_ignored"] == []


@pytest.mark.asyncio
async def test_the_branches_reported_come_from_the_graph_not_the_request() -> None:
    """The whole point of the report is that the request did not decide them.

    Echoing the request back would reproduce the original lie in a new field: the caller
    would read the branch they asked for and believe it was applied.
    """
    result = await _upsert(["stable", "main"], ["feature/x"])

    assert sorted(result["anchored_branches"]) == ["main", "stable"]
    assert result["anchor_request_ignored"] == ["feature/x"]


def test_the_renderer_shows_it() -> None:
    """The last hop. A signal computed and not rendered is a signal nobody receives."""
    import inspect

    from mcp_server.tools import knowledge_tool

    src = inspect.getsource(knowledge_tool)
    assert 'result.get("anchor_request_ignored")' in src
    assert "branch_not_changed" in src
