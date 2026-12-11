"""`update_knowledge(move_to_current_branch=True)` — the repair for a misfiled entry (ADR-116).

The reported case: an entry anchored on a neighbour worktree's branch, and no way to move it —
the anchor was never revised, and deleting and re-storing brought it back where it was.

The move takes NO branch name. It resolves the target exactly as `store_knowledge` places a new
entry — `branch_anchors.resolve_anchors`, the caller's own tree — with the same refusals, so a
move can never be the door through which a remembered branch name gets back in (AF-345). Every
test below drives the real tool against a gateway double that answers only what it is asked.
"""
from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from mcp_server.tools.knowledge_tool import update_knowledge

from tests.unit.gateway_double import gateway_double
from tests.unit.mcp_caller import calling_as

_REPO = "22222222-2222-2222-2222-222222222222"
_FQN = "pid::knowledge/note/misfiled"

_MEASURED = {
    "branch": "PROJ-10831", "observed_at": 1, "age_seconds": 5,
    "source": "session", "candidates": [],
}
_NOTHING_MEASURED = {
    "branch": "", "observed_at": None, "age_seconds": None,
    "source": "", "candidates": [],
}
_TREELESS = {**_NOTHING_MEASURED, "treeless": True}
_BRANCHES = {"branches": [
    {"name": "PROJ-10831", "repo_id": _REPO, "status": "active"},
    {"name": "develop", "repo_id": _REPO, "status": "active"},
]}
_MOVED = {
    "fqn": _FQN, "title": "t", "moved": True, "unchanged": False,
    "anchored_before": ["PROJ-10853"], "anchored_branches": ["PROJ-10831"],
    "detached_branches": ["PROJ-10853"], "anchor_failures": [],
}


async def _run(client: AsyncMock, **kwargs: Any) -> str:
    with (
        patch("mcp_server.tools.knowledge_tool.resolve_project",
              new=AsyncMock(return_value="pid")),
        patch("mcp_server.tools.knowledge_tool.get_client", return_value=client),
        calling_as(session_id="s-1"),
    ):
        return await update_knowledge(fqn=_FQN, project="p", **kwargs)


@pytest.mark.asyncio
async def test_the_move_sends_the_branch_the_tree_measured_and_says_where_it_went() -> None:
    client = gateway_double(
        get_session_branch=_MEASURED, list_branches=_BRANCHES, move_knowledge=_MOVED,
    )

    out = await _run(client, move_to_current_branch=True)

    client.move_knowledge.assert_awaited_once_with(
        "pid", _FQN, [{"repo_id": _REPO, "branch": "PROJ-10831", "commit_sha": ""}], "",
    )
    assert "<branch_moved" in out
    assert 'from="PROJ-10853"' in out
    assert 'to="PROJ-10831"' in out
    assert "No fields provided" not in out, "a move alone is a complete request"


@pytest.mark.asyncio
async def test_an_unmeasured_branch_moves_nothing_and_says_how_to_measure_it() -> None:
    """The same refusal a write gets, with its remedy — and no call that could move
    anything: the double refuses `move_knowledge` because this test did not answer it."""
    client = gateway_double(get_session_branch=_NOTHING_MEASURED, list_branches=_BRANCHES)

    out = await _run(client, move_to_current_branch=True)

    assert "Branch unknown" in out
    assert "NOT moved" in out
    assert "READ" in out


@pytest.mark.asyncio
async def test_a_caller_with_no_working_tree_cannot_move_an_entry() -> None:
    """A treeless job is exempt from the WRITE refusal because a ticket belongs on the
    defaults. It has no tree to move anything TO, so the exemption does not carry over."""
    client = gateway_double(get_session_branch=_TREELESS)

    out = await _run(client, move_to_current_branch=True)

    assert "<knowledge_error>" in out
    assert "no working tree" in out.lower()


@pytest.mark.asyncio
async def test_an_unmeasured_move_refuses_the_whole_call_before_the_body_is_touched() -> None:
    """Asked for an edit AND a move, a move that cannot be measured must not leave the
    body edited and the branch unchanged — half a request applied reads as all of it."""
    client = gateway_double(get_session_branch=_NOTHING_MEASURED, list_branches=_BRANCHES)

    out = await _run(client, content="new body", move_to_current_branch=True)

    assert "NOT moved" in out
    client.update_knowledge.assert_not_awaited()


@pytest.mark.asyncio
async def test_an_edit_and_a_move_both_land_and_both_are_reported() -> None:
    client = gateway_double(
        get_session_branch=_MEASURED, list_branches=_BRANCHES,
        update_knowledge={"fqn": _FQN, "title": "t", "linked_count": 3},
        move_knowledge=_MOVED,
    )

    out = await _run(client, content="new body", move_to_current_branch=True)

    client.update_knowledge.assert_awaited_once()
    client.move_knowledge.assert_awaited_once()
    assert "<knowledge_updated" in out
    assert "<branch_moved" in out


@pytest.mark.asyncio
async def test_a_refused_move_reaches_the_model_in_the_servers_own_words() -> None:
    request = httpx.Request("POST", "http://gw/api/v1/projects/pid/knowledge/x/move")
    response = httpx.Response(
        403,
        json={"detail": {"error": "permission_denied",
                         "message": "Only the entry's author or a project admin may move it"}},
        request=request,
    )
    refusal = httpx.HTTPStatusError("Client error '403 Forbidden'", request=request,
                                    response=response)
    client = gateway_double(
        get_session_branch=_MEASURED, list_branches=_BRANCHES, move_knowledge=refusal,
    )

    out = await _run(client, move_to_current_branch=True)

    assert "Only the entry&apos;s author or a project admin may move it" in out \
        or "Only the entry's author or a project admin may move it" in out
    assert "Client error" not in out


@pytest.mark.asyncio
async def test_a_move_onto_where_it_already_is_says_nothing_moved() -> None:
    client = gateway_double(
        get_session_branch=_MEASURED, list_branches=_BRANCHES,
        move_knowledge={**_MOVED, "moved": False, "unchanged": True,
                        "anchored_before": ["PROJ-10831"], "detached_branches": []},
    )

    out = await _run(client, move_to_current_branch=True)

    assert "<branch_unchanged" in out
    assert "<branch_moved" not in out


@pytest.mark.asyncio
async def test_a_target_that_did_not_take_the_entry_is_named_and_the_old_place_kept() -> None:
    client = gateway_double(
        get_session_branch=_MEASURED, list_branches=_BRANCHES,
        move_knowledge={
            **_MOVED, "moved": False, "anchored_branches": ["PROJ-10853"],
            "detached_branches": [],
            "anchor_failures": [{"branch": f"{_REPO}/PROJ-10831",
                                 "reason": "branch_not_in_graph"}],
        },
    )

    out = await _run(client, move_to_current_branch=True)

    assert "<branch_not_moved" in out
    assert "branch_not_in_graph" in out
    assert "PROJ-10853" in out, "and the reader is told where the entry still is"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("branches", "says"),
    [
        pytest.param({"branches": []}, "no branches in the graph yet", id="no-branches"),
        pytest.param(
            {"branches": [
                {"name": "develop", "repo_id": "repo-a", "status": "active"},
                {"name": "main", "repo_id": "repo-b", "status": "active"},
            ]},
            "multi-repository project knows yet",
            id="ambiguous-repository",
        ),
        pytest.param(RuntimeError("gateway down"), "could not be read", id="lookup-failed"),
    ],
)
async def test_a_measured_branch_with_nowhere_to_go_is_refused_in_the_move_s_own_words(
    branches: object, says: str,
) -> None:
    """The write path answers these three with a warning written for a WRITE — "the entry
    was bound to the default branches", "name one with `repo`". For a move both halves are
    false (nothing is bound; this tool takes no repository), so each reason gets its own
    sentence, and none of them may claim a placement that did not happen."""
    client = gateway_double(get_session_branch=_MEASURED, list_branches=branches)

    out = await _run(client, move_to_current_branch=True)

    assert says in out
    assert "Nothing was changed" in out
    assert "bound to the default branches" not in out
    assert "`repo`" not in out


def _ordered(client: AsyncMock, update: object, move: object) -> list[str]:
    """Answer the two writes as given and remember the order they were sent in."""
    order: list[str] = []

    async def _update(*_a: object, **_k: object) -> object:
        order.append("update")
        return update

    async def _move(*_a: object, **_k: object) -> object:
        order.append("move")
        return move

    client.update_knowledge = AsyncMock(side_effect=_update)
    client.move_knowledge = AsyncMock(side_effect=_move)
    return order


@pytest.mark.asyncio
async def test_an_edit_and_a_move_move_first_so_the_edit_comes_from_the_entry_s_new_line() -> None:
    """BR-1.2: graph-service refuses an edit from a line that does not see the entry, and a
    misfiled entry is out of its author's line until it is moved. Edit first, and the repair
    of exactly the case ADR-116 exists for is refused before the move is ever sent."""
    client = gateway_double(get_session_branch=_MEASURED, list_branches=_BRANCHES)
    order = _ordered(client, {"fqn": _FQN, "title": "t", "linked_count": 3}, _MOVED)

    out = await _run(client, content="new body", move_to_current_branch=True)

    assert order == ["move", "update"]
    assert "<branch_moved" in out
    assert "<knowledge_updated" in out


@pytest.mark.asyncio
async def test_a_move_that_did_not_land_leaves_the_body_unedited_and_says_so() -> None:
    """Half a request applied reads as all of it: no move, no edit."""
    client = gateway_double(get_session_branch=_MEASURED, list_branches=_BRANCHES)
    not_moved = {**_MOVED, "moved": False, "anchored_branches": ["PROJ-10853"],
                 "anchor_failures": [{"branch": "PROJ-10831", "reason": "unknown branch"}]}
    order = _ordered(client, {"fqn": _FQN, "title": "t"}, not_moved)

    out = await _run(client, content="new body", move_to_current_branch=True)

    assert order == ["move"]
    assert "<branch_not_moved" in out
    assert "body was not changed" in out
