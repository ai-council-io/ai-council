"""A branch name reaches the author whole, slashes and all (AF-322).

## The failure

`store_knowledge(branch="fix/agent-memory-adoption-defects")` answered:

    <branch_not_changed branch="agent-memory-adoption-defects" .../>

naming a branch that does not exist. The renderer applied `split("/", 1)[-1]` to strip a
repository segment — from a value that had none, because it is the caller's own string.

## Why it survived every test

`anchored_branches` carried TWO SHAPES depending on which write path produced it:

    create   AnchorResult.written_branches   ->  f"{repo_id}/{branch}"   composite
    upsert   collect(DISTINCT b.name)        ->  b.name                  bare

so no reader could know what it held. Both sides were tested, and both fixtures happened to
dodge the defect: the MCP stand fed `repo-1/feature/x` (composite — the split is right), the
graph-service test asserted `["stable"]` (bare, but with no slash to lose). The broken
combination — **bare and slashed**, which is what `fix/…`, `feat/…` and `release/…` all are —
was the population neither chose.

## The rule this pins

The renderer never guesses a shape. Each producer sends what it means, and this file asserts
that from the PRODUCER side, driving the real domain function rather than restating its
output.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from graph_service.domain.anchors import AnchorResult, BranchAnchor
from graph_service.domain.knowledge import entries as knowledge_entries
from graph_service.domain.knowledge.entries import _upsert_existing_entry
from graph_service.domain.knowledge.rows import _TitleLookup

PID = "11111111-1111-1111-1111-111111111111"
FQN = f"{PID}::knowledge/decision/subject"
#: Every ordinary branch prefix contains one. That is the whole point.
SLASHED = "fix/agent-memory-adoption-defects"


def _repo(anchored_to: list[str]) -> Any:
    repo = AsyncMock()

    async def dispatch(cypher: str, **_params: Any) -> list[dict[str, Any]]:
        if "ANCHORED_IN" in cypher and "collect(DISTINCT b.name)" in cypher:
            return [{"names": anchored_to}]
        if "RETURN k.fqn AS fqn" in cypher or "SET" in cypher:
            return [{"fqn": FQN, "type": "decision", "title": "t",
                     "format": "markdown", "tags": "[]", "linked_count": 0,
                     "content": "body"}]
        return []

    repo.query.side_effect = dispatch
    return repo


async def _create_dispatch(cypher: str, **_params: Any) -> list[dict[str, Any]]:
    """Enough of a graph for `create_knowledge` to reach its return statement."""
    if "collect(DISTINCT b.name)" in cypher:
        return [{"names": [SLASHED]}]
    return [{"fqn": FQN, "type": "decision", "title": "t", "format": "markdown",
             "tags": "[]", "linked_count": 0, "content": "body"}]


async def _upsert(anchored_to: list[str], requested: list[str]) -> dict[str, Any]:
    return await _upsert_existing_entry(
        _repo(anchored_to), PID, FQN,
        requested_anchors=[BranchAnchor(repo_id="r", branch=b) for b in requested],
        entry_type="decision", title="t", content="body", fmt="markdown",
        tags=None, affected_patterns=None, author_ids=None, found=_TitleLookup(),
    )


class TestTheProducerEmitsNames:
    @pytest.mark.asyncio
    async def test_a_refused_request_is_echoed_exactly_as_it_was_spelled(self) -> None:
        """The caller has to recognise their own string; a trimmed one names another branch."""
        result = await _upsert(["stable"], [SLASHED])

        assert result["anchor_request_ignored"] == [SLASHED], (
            "this is the caller's own argument travelling back to them, so anything but an "
            f"exact echo is a different branch; got {result['anchor_request_ignored']}"
        )

    @pytest.mark.asyncio
    async def test_where_it_landed_is_a_branch_name_with_no_repository_segment(self) -> None:
        result = await _upsert([SLASHED], [SLASHED])

        assert result["anchored_branches"] == [SLASHED]

    @pytest.mark.asyncio
    async def test_the_create_path_puts_the_same_shape_in_the_same_field(self) -> None:
        """One field, one shape — the split the reader had to make is what broke it.

        Drives the REAL `create_knowledge` wiring. An earlier version of this test built an
        `AnchorResult` by hand and asserted on its own construction; restoring the defect
        (`anchored_branches: anchoring.written_branches`) left it green, which is the same
        flaw it was written to catch — a check whose population is chosen by the author of
        the thing checked.

        The stand returns DIFFERENT values in the two lists, so the field can only be right
        by reading the correct one.
        """
        outcome = AnchorResult()
        outcome.written = 1
        outcome.written_branches.append(f"repo-1/{SLASHED}")
        outcome.written_branch_names.append(SLASHED)

        repo = AsyncMock()
        repo.query.side_effect = _create_dispatch

        with patch.object(knowledge_entries, "_anchor_new_entry", AsyncMock(return_value=outcome),
        ):
            result = await knowledge_entries.create_knowledge(
                repo, PID, "decision", "t", "body",
                anchors=[BranchAnchor(repo_id="repo-1", branch=SLASHED)],
            )

        assert result["anchored_branches"] == [SLASHED], (
            "the create path's report field must carry NAMES, matching what the upsert path "
            f"reads from `b.name`; got {result['anchored_branches']}"
        )


class TestTheControl:
    @pytest.mark.asyncio
    async def test_a_branch_without_a_slash_is_unaffected(self) -> None:
        """The population the old fixtures used. Both versions agree here — that is the point."""
        result = await _upsert(["stable"], ["main"])

        assert result["anchored_branches"] == ["stable"]
        assert result["anchor_request_ignored"] == ["main"]
