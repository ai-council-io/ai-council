"""The branch the bridge measures in the tree it names places a write the memo could not (defect 09173aad).

Measured 2026-12-14 on the dev stand. A session started at 07:33 and wrote knowledge at 07:34; its bridge named the
session and the tree on every call, but the branch memo — fed only by the `context` hook, which fires on a file
operation — held no reading for that session and none for its tree (the previous day's reading had aged out). The
gateway answered "nothing measured", and the entry was written as knowledge of the project with the mark, although
`git rev-parse --abbrev-ref HEAD` in that very checkout would have answered `stable`.

The bridge is Council's own program on the client's machine and it already measures that checkout for the tree
header. So it measures the branch in the same place, at the moment of the call, and names it (`X-AI-Council-Branch`).
This file holds the server's half: the measurement is used where the gateway has nothing, and NOTHING else changes —
a reading the gateway did send still wins, and a caller with no working tree is still a caller with no tree.

Every case here is a fake gateway (`gateway_double`); the header's own road, from the bridge's git to the wire, is
held by `tests/unit/test_hooks/test_the_bridge_names_the_branch_of_the_tree_it_names.py`.
"""

from __future__ import annotations

from typing import Any

import pytest
from mcp_server.tools.branch_anchors import (
    AnchorResolution,
    measured_branch,
    measured_writer_line,
    resolve_anchors,
)
from mcp_server.tools.unmeasured_write import derived_line, placement_fields

from tests.unit.gateway_double import gateway_double
from tests.unit.mcp_caller import calling_as

_PROJECT = "pid"
_REPO = "22222222-2222-2222-2222-222222222222"
_BRANCHES: dict[str, Any] = {"branches": [
    {"name": "feat/x", "repo_id": _REPO, "status": "active"},
    {"name": "feat/y", "repo_id": _REPO, "status": "active"},
]}

#: The gateway answering what the stand answered at 07:34: the session has no reading, and the tree it
#: names has none either — the two rungs a write can be placed by, both silent.
_OWN_TREE_SILENT: dict[str, Any] = {
    "branch": "", "observed_at": None, "age_seconds": None, "source": "", "candidates": [],
    "lookup": {"session": "miss", "tree": "miss", "tree_source": "client", "project": "not_asked", "readings": []},
}
#: The control: the gateway DID measure this session's line — its reading is the finer one.
_SESSION_SAID_FEAT_Y: dict[str, Any] = {
    "branch": "feat/y", "observed_at": 1, "age_seconds": 3, "source": "session", "candidates": ["feat/y"],
}
#: A caller that declared it has no working tree at all (a batch job) — nothing may be measured for it.
_TREELESS: dict[str, Any] = {
    "branch": "", "observed_at": None, "age_seconds": None, "source": "", "candidates": [], "treeless": True,
}


async def _resolve(
    answer: dict[str, Any], *, branch: str, session_id: str = "s-1", tree: str = "t-1",
) -> AnchorResolution:
    client = gateway_double(get_session_branch=answer, list_branches=_BRANCHES)
    with calling_as(session_id=session_id, tree=tree, branch=branch):
        return await resolve_anchors(client, _PROJECT, new_entry=True)


@pytest.mark.asyncio
async def test_a_write_the_memo_could_not_place_takes_the_branch_the_bridge_measured() -> None:
    resolution = await _resolve(_OWN_TREE_SILENT, branch="feat/x")

    assert resolution.derived_branch == "feat/x"
    assert resolution.derived_source == "bridge", "the receipt must name where the value came from"
    assert resolution.anchors == [{"repo_id": _REPO, "branch": "feat/x", "commit_sha": ""}]
    assert placement_fields(resolution) == {}, "a measured line is not a write to mark as unmeasured"
    assert resolution.branch_unknown is False


@pytest.mark.asyncio
async def test_the_gateway_s_reading_still_wins_over_the_bridge_s() -> None:
    """The hooks report the session's OWN tree, which may have moved since the bridge started."""
    resolution = await _resolve(_SESSION_SAID_FEAT_Y, branch="feat/x")

    assert resolution.derived_branch == "feat/y"
    assert resolution.derived_source == "session"


@pytest.mark.asyncio
async def test_a_caller_with_no_working_tree_is_not_given_one() -> None:
    """A batch job has no checkout; a branch named beside it cannot be its line."""
    resolution = await _resolve(_TREELESS, branch="feat/x")

    assert resolution.treeless is True
    assert resolution.anchors == []


@pytest.mark.asyncio
async def test_with_no_branch_from_the_bridge_the_write_is_unmeasured_as_before() -> None:
    """The control that keeps the fix from fabricating: no bridge, no branch, no change."""
    resolution = await _resolve(_OWN_TREE_SILENT, branch="")

    assert resolution.derived_branch == ""
    assert resolution.branch_unknown is True
    assert placement_fields(resolution)["line_unmeasured"]


@pytest.mark.asyncio
async def test_every_road_that_reads_the_line_gets_the_same_measurement() -> None:
    """An edit or a delete goes out from `measured_writer_line`; a read from `measured_branch`.

    Those roads ask the gateway directly, so a fix applied only inside `resolve_anchors` would place a
    new entry on the caller's line and then refuse to edit it, "a writer with no branch" (measured on
    the stand while fixing this: the first probe entry could not be deleted from its own branch).
    """
    client = gateway_double(get_session_branch=_OWN_TREE_SILENT, list_branches=_BRANCHES)
    with calling_as(session_id="s-1", tree="t-1", branch="feat/x"):
        assert (await measured_writer_line(client, _PROJECT)).branch == "feat/x"
        assert await measured_branch(client, _PROJECT) == "feat/x"


def test_the_receipt_says_the_bridge_measured_it() -> None:
    said = derived_line(AnchorResolution(anchors=[], derived_branch="feat/x", derived_source="bridge"))

    assert 'found_by="bridge"' in said
    assert 'branch="feat/x"' in said
    assert "bridge" in said.lower(), "the source sentence must name the instrument a reader can check"
