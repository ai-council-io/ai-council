"""What `create_knowledge` does on the branches no test reached, pinned before it is cut into steps.

Characterization for RF-2.7, the twin of `test_an_update_answers_for_every_branch_it_takes.py`.
Measured 2026-11-23 over every unit reader of the knowledge package (2 609 tests, branch
coverage), none of them reached these branches of `create_knowledge`:

- on the upsert road, what a revived entry's new placement adds to the answer (`reanchored_from`,
  `anchor_failures`), and the title repair joining the fixes the upsert itself reported;
- on the capture road, a taken slot whose anchorless draft gets anchored now;
- on the new-entry road, a refused requirement number, and the rationale written and read back.

Each test states what the code does TODAY. The neighbouring steps are replaced in `entries`, the
module whose code calls them, so each test isolates one branch and reads the answer it produced.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from ai_council_shared.knowledge_source_key import TICKET_ID_TAG_PREFIX, align_source_title
from graph_service.domain.anchors import AnchorResult, MoveResult
from graph_service.domain.held import EntryLayer
from graph_service.domain.knowledge import anchoring as knowledge_anchoring
from graph_service.domain.knowledge import entries as knowledge_entries
from graph_service.domain.knowledge import title_road
from graph_service.domain.knowledge.rows import _TitleLookup

PID = "p-1"
FOUND = f"{PID}::knowledge/note/found"


def _repo() -> AsyncMock:
    repo = AsyncMock()
    repo.query = AsyncMock(return_value=[])
    return repo


async def _upsert_over(
    *, placement: MoveResult | None, upserted: dict[str, Any], title: str = "T",
    tags: list[str] | None = None,
) -> dict[str, Any]:
    """`create_knowledge` on the upsert road: a same-titled entry exists (deleted when placed)."""
    with (
        patch.object(title_road, "_find_entry_by_title_type", AsyncMock(
            return_value=_TitleLookup(fqn=FOUND, was_deleted=placement is not None))),
        patch.object(knowledge_entries, "_clear_deleted_at", AsyncMock()),
        patch.object(knowledge_entries, "_place_revived_entry", AsyncMock(return_value=placement)),
        patch.object(knowledge_entries, "_promote_if_provisional", AsyncMock(return_value=False)),
        patch.object(knowledge_entries, "_upsert_existing_entry",
                     AsyncMock(side_effect=lambda *a, **k: dict(upserted))),
    ):
        return await knowledge_entries.create_knowledge(
            _repo(), PID, "note", title, "body", tags=tags, upsert_by_title=True,
        )


class TestARevivedEntrySaysWhereItWasPlaced:
    @pytest.mark.asyncio
    async def test_a_moved_placement_names_where_the_entry_was(self) -> None:
        placement = MoveResult(before=["old"], after=["main"], added=AnchorResult(written=1))
        assert placement.complete and not placement.unchanged

        result = await _upsert_over(placement=placement, upserted={"fqn": FOUND})

        assert result["reanchored_from"] == ["old"]
        assert "anchor_failures" not in result

    @pytest.mark.asyncio
    async def test_a_placement_that_changed_nothing_says_nothing(self) -> None:
        placement = MoveResult(before=["main"], after=["main"], added=AnchorResult())
        assert placement.unchanged

        result = await _upsert_over(placement=placement, upserted={"fqn": FOUND})

        assert "reanchored_from" not in result
        assert "anchor_failures" not in result

    @pytest.mark.asyncio
    async def test_a_branch_that_refused_the_entry_is_named_and_the_move_is_not_claimed(
        self,
    ) -> None:
        placement = MoveResult(before=["old"], added=AnchorResult(missing_branches=["gone"]))
        assert not placement.complete

        result = await _upsert_over(placement=placement, upserted={"fqn": FOUND})

        assert "reanchored_from" not in result
        assert result["anchor_failures"] == knowledge_anchoring._anchor_failures(placement.added)
        assert result["anchor_failures"], "the input must carry a failure"

    @pytest.mark.asyncio
    async def test_a_refused_upsert_reports_no_placement(self) -> None:
        placement = MoveResult(before=["old"], added=AnchorResult(missing_branches=["gone"]))

        result = await _upsert_over(placement=placement, upserted={"fqn": FOUND, "error": "no"})

        assert "reanchored_from" not in result
        assert "anchor_failures" not in result

    @pytest.mark.asyncio
    async def test_the_title_repair_comes_before_the_fixes_the_upsert_reported(self) -> None:
        tags = [f"{TICKET_ID_TAG_PREFIX}42"]
        _title, fix = align_source_title("Ticket #7: notes", tags)
        assert fix, "the input must be one the repair acts on"

        result = await _upsert_over(
            placement=None, upserted={"fqn": FOUND, "fixes": [{"rule": "mermaid"}]},
            title="Ticket #7: notes", tags=tags,
        )

        assert result["fixes"] == [{"rule": "source_title", "message": fix}, {"rule": "mermaid"}]


class TestATakenCaptureSlot:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("repaired", [3, 0])
    async def test_the_slot_answers_with_its_entry_and_what_was_anchored_now(
        self, repaired: int,
    ) -> None:
        taken = f"{PID}::knowledge/note/draft"
        repo = _repo()
        with (
            patch.object(knowledge_entries, "_find_provisional_by_work_ref",
                         AsyncMock(return_value=taken)),
            patch.object(knowledge_entries, "_anchor_an_orphaned_draft",
                         AsyncMock(return_value=repaired)) as anchor,
        ):
            result = await knowledge_entries.create_knowledge(
                repo, PID, "note", "T", "body", affected_patterns=["a.b"],
                layer=EntryLayer(provisional=True), work_ref="mr:9",
            )

        assert result == {
            "fqn": taken, "work_ref": "mr:9", "already_captured": True, "anchored_now": repaired,
        }
        assert anchor.await_args is not None
        assert anchor.await_args.args[2:] == (taken, ["a.b"])
        repo.upsert_node.assert_not_awaited()


async def _create_new(**kwargs: Any) -> tuple[dict[str, Any], AsyncMock]:
    repo = _repo()
    with (
        patch.object(knowledge_entries, "_anchor_new_entry", AsyncMock(return_value=AnchorResult())),
        patch.object(knowledge_entries, "with_whereabouts", AsyncMock(return_value=[])),
    ):
        result = await knowledge_entries.create_knowledge(
            repo, PID, "note", "T", "body", affected_patterns=[], **kwargs,
        )
    return result, repo


class TestANewEntry:
    @pytest.mark.asyncio
    async def test_a_refused_requirement_number_is_returned_and_nothing_is_written(self) -> None:
        refusal = {"error": "number taken", "conflict": "requirement_number"}
        with patch.object(knowledge_entries, "_requirement_number_refusal",
                          AsyncMock(return_value=refusal)) as judge:
            result, repo = await _create_new(tags=["fr"])

        assert result is refusal
        repo.upsert_node.assert_not_awaited()
        assert judge.await_args is not None
        assert judge.await_args.kwargs["title"] == "T"
        assert judge.await_args.kwargs["tags"] == ["fr"]

    @pytest.mark.asyncio
    async def test_a_rationale_is_written_on_the_new_node_and_read_back_into_the_answer(
        self,
    ) -> None:
        rationale = object()
        read_back = {"chose": [{"name": "A"}]}
        with (
            patch.object(knowledge_entries, "_requirement_number_refusal",
                         AsyncMock(return_value=None)),
            patch.object(knowledge_entries, "write_rationale", AsyncMock()) as write,
            patch.object(knowledge_entries, "read_rationale",
                         AsyncMock(return_value=read_back)) as read,
        ):
            result, repo = await _create_new(rationale=rationale)

        fqn = result["fqn"]
        repo.upsert_node.assert_awaited_once()
        assert repo.upsert_node.await_args is not None
        assert repo.upsert_node.await_args.args[1] == fqn
        write.assert_awaited_once_with(repo, fqn, PID, rationale)
        read.assert_awaited_once_with(repo, fqn)
        assert result["rationale"] == read_back

    @pytest.mark.asyncio
    async def test_no_rationale_writes_none_and_answers_none(self) -> None:
        with (
            patch.object(knowledge_entries, "_requirement_number_refusal",
                         AsyncMock(return_value=None)),
            patch.object(knowledge_entries, "write_rationale", AsyncMock()) as write,
            patch.object(knowledge_entries, "read_rationale", AsyncMock()) as read,
        ):
            result, _repo_used = await _create_new()

        write.assert_not_awaited()
        read.assert_not_awaited()
        assert "rationale" not in result
