"""A finding a person marked "not an issue" leaves the unified problem feed (ADR-162).

The mark is a `:ReviewDismissal` beside the finding, keyed by the line and the
fingerprint (review-service writes it). Every feed query must leave such a finding
out — the Quality list, the kinds, the problems of a kind and the hotspots — or the
feed goes on showing, and ranking by, a finding the change's own page has set aside.

The fragment is shared so the four queries cannot disagree about what "marked" means,
and it is pinned here on every query that must carry it. What the Cypher then leaves
out — and that it leaves every row that is not a model finding alone — is decided by a
real Neo4j in `tests/integration/test_a_mark_leaves_every_reader_neo4j.py`.
"""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest
from ai_council_shared.overlays import branch_overlay_id
from graph_service.domain.quality import (
    GET_FINDINGS_CYPHER,
    GET_PROBLEM_KINDS_CYPHER,
    GET_PROBLEMS_BY_KIND_CYPHER,
    GET_RISKIEST_PROBLEMS_CYPHER,
    not_marked_not_an_issue,
)
from graph_service.servicer import GraphServiceImpl

PID = "11111111-1111-1111-1111-111111111111"

_FEED = {
    "GET_FINDINGS_CYPHER": (GET_FINDINGS_CYPHER, "f"),
    "GET_PROBLEM_KINDS_CYPHER": (GET_PROBLEM_KINDS_CYPHER, "n"),
    "GET_PROBLEMS_BY_KIND_CYPHER": (GET_PROBLEMS_BY_KIND_CYPHER, "n"),
    "GET_RISKIEST_PROBLEMS_CYPHER": (GET_RISKIEST_PROBLEMS_CYPHER, "n"),
}


@pytest.mark.parametrize("name", sorted(_FEED))
def test_every_feed_query_leaves_a_marked_finding_out(name: str) -> None:
    cypher, var = _FEED[name]
    assert not_marked_not_an_issue(var) in cypher, name


def test_the_guard_reads_true_or_false_on_its_own() -> None:
    fragment = not_marked_not_an_issue("n")
    # An analyzer's row has no source_kind. Without the coalesce the row still
    # survives — measured on Neo4j (mutation M1): its EXISTS is false, and
    # `null AND false` is false — but only because of the second half. The coalesce
    # keeps the guard from resting on it.
    assert "coalesce(n.source_kind, '') = 'model'" in fragment
    assert "n.source_kind = 'model'" not in fragment.replace(
        "coalesce(n.source_kind, '') = 'model'", "",
    )
    # Matched by the line the finding lives on and its fingerprint.
    assert "line_scope: n.project_id" in fragment
    assert "fingerprint = n.fingerprint" in fragment


async def test_a_vanished_branch_takes_its_marks_with_its_overlay() -> None:
    repo = AsyncMock()
    repo.delete_project_data = AsyncMock(return_value=3)
    repo.query = AsyncMock(return_value=[{"removed": 2}])

    await GraphServiceImpl(repo)._drop_overlays_of_vanished(  # noqa: SLF001
        PID, "repo-1", ["feat/gone"],
    )

    line = branch_overlay_id(PID, "repo-1", "feat/gone")
    repo.delete_project_data.assert_awaited_once_with(line)
    cypher = repo.query.await_args.args[0]
    assert ":ReviewDismissal" in cypher and "DETACH DELETE" in cypher
    assert repo.query.await_args.kwargs == {"pid": PID, "line_scope": line}


async def test_marks_are_still_dropped_when_the_overlay_delete_failed() -> None:
    # Two independent clean-ups: a failed overlay delete leaves disk behind, and must
    # not also leave the marks of a line that is over.
    repo = AsyncMock()
    repo.delete_project_data = AsyncMock(side_effect=RuntimeError("neo4j busy"))
    repo.query = AsyncMock(return_value=[{"removed": 1}])

    await GraphServiceImpl(repo)._drop_overlays_of_vanished(  # noqa: SLF001
        PID, "repo-1", ["feat/gone"],
    )

    repo.query.assert_awaited_once()
