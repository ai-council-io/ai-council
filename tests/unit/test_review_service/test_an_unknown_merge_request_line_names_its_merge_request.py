"""A merge request's line the graph does not know yet is named as one (ADR-181).

``pull/53258`` is not a branch anybody pushed: it is the head of merge request !53258, opened from a
fork, which the branch pass brings in from the forge's own ref. "check the name" would send the
reader after a typo that does not exist — the sentence names the merge request and the pass that
brings it, the same two causes the branch sentence names, in the merge request's terms.
"""
from __future__ import annotations

import pytest
from review_service.graph_reader import GraphReviewStateReader

from tests.unit.test_review_service.test_the_queue_counts_findings_a_line_actually_has import (
    _Graph,
)


async def _unknown(branch: str) -> str:
    reader = GraphReviewStateReader(_Graph([]))  # type: ignore[arg-type]
    identity = await reader.read_line_identity(
        project_id="p1", repo_id="r1", branch=branch,
    )
    assert not identity.known
    return identity.unknown_reason


@pytest.mark.asyncio
class TestTheSentenceNamesWhatTheLineIs:
    async def test_a_merge_request_line_is_named_as_a_merge_request(self) -> None:
        reason = await _unknown("pull/53258")

        assert "merge request !53258" in reason
        assert "fork" in reason
        assert "re-read" in reason, "the one step that brings it in"
        assert "check the name" not in reason

    async def test_a_gitlab_line_is_named_the_same_way(self) -> None:
        assert "merge request !9" in await _unknown("merge-requests/9")

    async def test_an_ordinary_branch_keeps_its_sentence(self) -> None:
        """The control: the branch sentence is unchanged, so the rule above is about lines."""
        reason = await _unknown("feat/x")

        assert "check the name" in reason
        assert "merge request" not in reason
