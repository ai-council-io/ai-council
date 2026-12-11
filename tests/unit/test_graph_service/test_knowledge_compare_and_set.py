"""A merge must not overwrite a body that moved since it was read (AF-82).

Observed 2026-08-17, not theorised. An `update_knowledge(append_content=…)` returned
success — ``appended 2810 chars`` — and the appended section then vanished: the Stop-hook
curation ritual had read that entry BEFORE the append, spent minutes composing a merge,
and wrote its stale copy over the top. The merge reported success and the entry looked
complete. Nothing anywhere reported a loss.

Rarity was the only reason it had not happened sooner — the recorded curation history
shows 0 merges across eight passes. The ninth merged, and the first merge lost content.

The window belongs to the RITUAL, not to ``append``: ``_compose_append`` reads and writes
inside one tool call (milliseconds), while the ritual reads, thinks for minutes, then
writes — and fires automatically on ``Stop``, exactly when an agent is writing up a turn.

So the guard is compare-and-set on the entry's ADR-053 ``content_hash``, which already
exists on every node and whose stability is already pinned by
``test_content_hash_invariant.py``. The caller sends back the hash it read; a body that
moved in between is refused instead of overwritten.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from graph_service.domain.knowledge import entries as knowledge_entries
from graph_service.domain.knowledge import linking as knowledge_linking
from graph_service.domain.knowledge import merge as knowledge_merge

_STORED = "a" * 64
_OTHER = "b" * 64


class TestTheGuardItself:
    """``content_hash_guard`` — pure, so the decision can be read in one place."""

    def test_a_stale_expectation_is_refused(self) -> None:
        guard = knowledge_entries.content_hash_guard(stored=_STORED, expected=_OTHER)

        assert guard.conflict is not None
        assert guard.verified is False

    def test_the_refusal_names_both_sides(self) -> None:
        """The caller has to know it must re-read — a bare 'conflict' does not say so."""
        guard = knowledge_entries.content_hash_guard(stored=_STORED, expected=_OTHER)

        assert guard.conflict is not None
        assert _STORED[:12] in guard.conflict, "the current hash tells the caller what to re-read"
        assert "re-read" in guard.conflict.lower()

    def test_the_current_hash_passes_and_says_it_checked(self) -> None:
        guard = knowledge_entries.content_hash_guard(stored=_STORED, expected=_STORED)

        assert guard.conflict is None
        assert guard.verified is True

    def test_no_expectation_means_no_guard(self) -> None:
        """Back-compat, and it must not claim to have checked anything.

        Every existing caller sends nothing, so an empty expectation has to keep
        working — but reporting ``verified`` for it would turn "nobody asked" into
        "we looked and it was fine".
        """
        guard = knowledge_entries.content_hash_guard(stored=_STORED, expected="")

        assert guard.conflict is None
        assert guard.verified is False

    def test_an_entry_with_no_stored_hash_is_unverifiable_not_refused(self) -> None:
        """An entry predating ADR-053 cannot be compared against anything.

        Refusing would make those entries unmergeable forever; passing SILENTLY would
        tell the caller it was guarded when nothing was compared. So: allowed, and said.
        """
        guard = knowledge_entries.content_hash_guard(stored="", expected=_OTHER)

        assert guard.conflict is None
        assert guard.verified is False


def _target_row(content_hash: str) -> dict[str, Any]:
    return {
        "fqn": "p::knowledge/decision/target",
        "title": "Target",
        "content": "body",
        "format": "markdown",
        "tags": "[]",
        "affected_patterns": "[]",
        "author_ids": "[]",
        "content_hash": content_hash,
    }


class TestTheGuardIsActuallyWired:
    """The seam that matters: a refusal must prevent the WRITE, not just report.

    A guard that returns an error while the update still runs is the same defect with
    a nicer log line.
    """

    @pytest.mark.asyncio
    async def test_a_stale_merge_never_reaches_the_write(self) -> None:
        repo = AsyncMock()
        with (
            patch.object(knowledge_merge, "_verify_active_entry", AsyncMock(return_value=_target_row(_STORED))),
            patch.object(knowledge_merge, "_collect_source_metadata", AsyncMock(return_value=(["src"], None))),
            patch.object(knowledge_merge, "branch_placement_conflict", return_value=None),
            patch.object(knowledge_merge, "_update_merge_target", AsyncMock()) as write,
            patch.object(knowledge_merge, "_soft_delete_sources", AsyncMock(return_value=1)) as delete,
        ):
            result = await knowledge_merge.merge_knowledge(
                repo, "p", "p::knowledge/decision/target", ["src"], "merged body",
                expected_content_hash=_OTHER,
            )

        assert "error" in result
        assert result.get("conflict") == "content_hash_mismatch"
        assert result.get("current_content_hash") == _STORED
        write.assert_not_awaited()
        assert delete.await_count == 0, "a refused merge must not soft-delete the sources either"

    @pytest.mark.asyncio
    async def test_a_current_merge_goes_through_and_reports_that_it_was_checked(self) -> None:
        """The control case. A guard that refuses everything would satisfy the test
        above while disabling curation entirely."""
        repo = AsyncMock()
        with (
            patch.object(knowledge_merge, "_verify_active_entry", AsyncMock(return_value=_target_row(_STORED))),
            patch.object(knowledge_merge, "_collect_source_metadata", AsyncMock(return_value=(["src"], None))),
            patch.object(knowledge_merge, "branch_placement_conflict", return_value=None),
            patch.object(knowledge_merge, "_update_merge_target", AsyncMock(return_value={})) as write,
            patch.object(knowledge_linking, "_link_to_entities", AsyncMock(return_value=0)),
            patch.object(knowledge_merge, "_soft_delete_sources", AsyncMock(return_value=1)),
        ):
            result = await knowledge_merge.merge_knowledge(
                repo, "p", "p::knowledge/decision/target", ["src"], "merged body",
                expected_content_hash=_STORED,
            )

        assert "error" not in result
        assert result.get("hash_verified") is True
        write.assert_awaited()

    @pytest.mark.asyncio
    async def test_an_unguarded_merge_still_works(self) -> None:
        """Every caller today sends no expectation; none of them may break."""
        repo = AsyncMock()
        with (
            patch.object(knowledge_merge, "_verify_active_entry", AsyncMock(return_value=_target_row(_STORED))),
            patch.object(knowledge_merge, "_collect_source_metadata", AsyncMock(return_value=(["src"], None))),
            patch.object(knowledge_merge, "branch_placement_conflict", return_value=None),
            patch.object(knowledge_merge, "_update_merge_target", AsyncMock(return_value={})) as write,
            patch.object(knowledge_linking, "_link_to_entities", AsyncMock(return_value=0)),
            patch.object(knowledge_merge, "_soft_delete_sources", AsyncMock(return_value=1)),
        ):
            result = await knowledge_merge.merge_knowledge(
                repo, "p", "p::knowledge/decision/target", ["src"], "merged body",
            )

        assert "error" not in result
        assert "hash_verified" not in result, "nobody asked, so nothing may be claimed"
        write.assert_awaited()


class TestUpdateCarriesTheSameGuard:
    """``update_knowledge`` needs it too, and gets it almost for free.

    ``_compose_append`` in the MCP tool reads the body and writes the composed one; with
    this field it can hand back the hash it just read, which closes its own
    read-modify-write window without any caller having to know.
    """

    @pytest.mark.asyncio
    async def test_a_stale_update_never_reaches_the_write(self) -> None:
        """``update_knowledge`` writes inline, so the effect asserted is that no
        ``SET`` ever reached the graph — not that a helper was skipped."""
        repo = AsyncMock()
        repo.query = AsyncMock(return_value=[_target_row(_STORED)])

        result = await knowledge_entries.update_knowledge(
            repo, "p", "p::knowledge/decision/target",
            content="new body", expected_content_hash=_OTHER,
        )

        assert "error" in result
        assert result.get("conflict") == "content_hash_mismatch"
        written = [c for c in repo.query.await_args_list if "SET " in str(c.args[0])]
        assert not written, f"a refused update still wrote: {written}"

    @pytest.mark.asyncio
    async def test_a_current_update_goes_through(self) -> None:
        """Control: the guard must not simply refuse everything."""
        # Dispatched by the SHAPE of the query, never by call ORDER. An ordered
        # `side_effect` list encodes "update_knowledge makes exactly these three queries",
        # which is a claim about the implementation rather than about the guard — and it
        # broke the moment AF-111 added the promotion lookup between the first and second.
        # A test that fails because a function grew a query it was always free to grow was
        # asserting the wrong thing.
        def _answer(cypher: str, **_p: object) -> list[dict[str, Any]]:
            if "SET " in cypher:
                return [{"fqn": "f", "type": "note", "title": "t",
                         "format": "markdown", "tags": "[]"}]
            # `AS until`, not the property name: GET_KNOWLEDGE_CYPHER projects
            # `provisional_until` too, so matching the property would swallow the entry read
            # and the function would answer "not found" — a green-looking fixture answering
            # a question nobody asked.
            if "AS until" in cypher:
                return []          # not a draft: promotion has nothing to do here
            return [_target_row(_STORED)]

        repo = AsyncMock()
        repo.query = AsyncMock(side_effect=_answer)

        result = await knowledge_entries.update_knowledge(
            repo, "p", "p::knowledge/decision/target",
            content="new body", expected_content_hash=_STORED,
        )

        assert "error" not in result
        assert any("SET " in str(c.args[0]) for c in repo.query.await_args_list)
