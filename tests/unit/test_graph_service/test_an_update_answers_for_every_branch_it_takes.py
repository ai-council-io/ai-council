"""What `update_knowledge` does on each of its branches, pinned before the function is cut into steps.

Characterization for RF-2.7. Measured 2026-11-23 over every unit reader of the knowledge package
(2 609 tests, branch coverage): these branches of `update_knowledge` were reached by none of them —
the three refusals before the write (no entry, a deleted entry, a refused requirement number), the
race after it, the ticket-title repair, `applies_when`, and the whole rename road that keeps a
title's old wording in `former_titles`. Each test below states what the code does TODAY; a branch
whose behaviour changes while the function is split turns its test red.

The repository double answers by the statement it is handed and records the one write, so each
test reads what was SENT rather than what a double was told to return.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from ai_council_shared.knowledge_source_key import TICKET_ID_TAG_PREFIX, align_source_title
from graph_service.domain.knowledge import entries as knowledge_entries
from graph_service.domain.knowledge.queries import ENTRY_HEAD_CYPHER

PID = "p-1"
FQN = f"{PID}::knowledge/note/abc"
_WRITE_HEAD = "MATCH (k:KnowledgeEntry {fqn: $fqn, project_id: $pid}) SET "


def _stored(**over: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "fqn": FQN, "type": "note", "title": "Old title", "content": "body", "format": "markdown",
        "tags": "[]", "affected_patterns": "[]", "author_ids": "[]", "content_hash": "h" * 64,
    }
    row.update(over)
    return row


class _Repo:
    """Answers the read with `stored`, the write with `written`, and keeps what the write sent."""

    def __init__(self, stored: dict[str, Any] | None, *, written: bool = True) -> None:
        self.stored = stored
        self.written = written
        self.writes: list[tuple[str, dict[str, Any]]] = []

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:
        if cypher == ENTRY_HEAD_CYPHER:
            return [self.stored] if self.stored is not None else []
        if cypher.startswith(_WRITE_HEAD):
            self.writes.append((cypher, params))
            if not self.written:
                return []
            return [{"fqn": FQN, "type": "note", "title": params.get("title", "Old title"),
                     "format": "markdown", "tags": "[]", "content_hash": params["content_hash"]}]
        if "count(" in cypher:
            return [{"linked": 0}]
        return []


async def _update(repo: _Repo, **kwargs: Any) -> dict[str, Any]:
    with (
        patch.object(knowledge_entries, "_requirement_number_refusal", AsyncMock(return_value=None)),
        patch.object(knowledge_entries, "with_whereabouts", AsyncMock(return_value=[])),
    ):
        return await knowledge_entries.update_knowledge(repo, PID, FQN, **kwargs)  # type: ignore[arg-type]


class TestTheRefusalsBeforeTheWrite:
    @pytest.mark.asyncio
    async def test_an_entry_nobody_can_find_is_not_found_and_nothing_is_written(self) -> None:
        repo = _Repo(None)

        result = await _update(repo, title="New")

        assert result == {"error": "Knowledge entry not found", "fqn": FQN, "not_found": True}
        assert repo.writes == []

    @pytest.mark.asyncio
    async def test_a_deleted_entry_names_the_precondition_and_nothing_is_written(self) -> None:
        repo = _Repo(_stored(deleted_at="2026-11-01T00:00:00Z"))

        result = await _update(repo, title="New")

        assert result == {
            "error": "Cannot update a deleted entry — restore it first", "fqn": FQN,
            "precondition": "deleted",
        }
        assert repo.writes == []

    @pytest.mark.asyncio
    async def test_a_refused_requirement_number_is_returned_as_it_came_and_nothing_is_written(
        self,
    ) -> None:
        repo = _Repo(_stored())
        refusal = {"error": "number taken", "conflict": "requirement_number"}
        with (
            patch.object(knowledge_entries, "_requirement_number_refusal",
                         AsyncMock(return_value=refusal)) as judge,
            patch.object(knowledge_entries, "with_whereabouts", AsyncMock(return_value=[])),
        ):
            result = await knowledge_entries.update_knowledge(
                repo, PID, FQN, title="FR-7 New", tags=["fr"],  # type: ignore[arg-type]
            )

        assert result is refusal
        assert repo.writes == []
        # Judged by what the entry WILL carry: the new title and the new tags.
        assert judge.await_args is not None
        assert judge.await_args.kwargs["title"] == "FR-7 New"
        assert judge.await_args.kwargs["tags"] == ["fr"]

    @pytest.mark.asyncio
    async def test_the_requirement_number_is_judged_by_the_stored_title_when_none_is_sent(
        self,
    ) -> None:
        repo = _Repo(_stored(title="Stored title", tags='["kept"]'))
        with (
            patch.object(knowledge_entries, "_requirement_number_refusal",
                         AsyncMock(return_value=None)) as judge,
            patch.object(knowledge_entries, "with_whereabouts", AsyncMock(return_value=[])),
        ):
            await knowledge_entries.update_knowledge(repo, PID, FQN, content="x")  # type: ignore[arg-type]

        assert judge.await_args is not None
        assert judge.await_args.kwargs["title"] == "Stored title"
        assert judge.await_args.kwargs["tags"] == ["kept"]


class TestTheRaceAfterTheRead:
    @pytest.mark.asyncio
    async def test_an_entry_gone_by_the_write_is_a_race_not_an_absence(self) -> None:
        repo = _Repo(_stored(), written=False)

        result = await _update(repo, content="new body")

        assert result == {
            "error": "The entry was deleted or changed while this update ran — read it again",
            "fqn": FQN, "race": True,
        }
        assert len(repo.writes) == 1


class TestWhatTheWriteSets:
    @pytest.mark.asyncio
    async def test_applies_when_is_written_stripped(self) -> None:
        repo = _Repo(_stored())

        await _update(repo, applies_when="  when the cache is cold  ")

        cypher, params = repo.writes[0]
        assert "k.applies_when = $applies_when" in cypher
        assert params["applies_when"] == "when the cache is cold"

    @pytest.mark.asyncio
    async def test_a_blank_applies_when_is_not_written(self) -> None:
        repo = _Repo(_stored())

        await _update(repo, applies_when="   ", content="x")

        cypher, params = repo.writes[0]
        assert "applies_when" not in cypher
        assert "applies_when" not in params

    @pytest.mark.asyncio
    async def test_a_ticket_title_that_disagrees_with_its_tag_is_repaired_and_said(self) -> None:
        tags = [f"{TICKET_ID_TAG_PREFIX}42"]
        expected_title, expected_fix = align_source_title("Ticket #7: notes", tags)
        assert expected_fix, "the input must be one the repair acts on"
        repo = _Repo(_stored())

        result = await _update(repo, title="Ticket #7: notes", tags=tags)

        _cypher, params = repo.writes[0]
        assert params["title"] == expected_title
        assert {"rule": "source_title", "message": expected_fix} in result["fixes"]

    @pytest.mark.asyncio
    async def test_the_stored_tags_decide_the_repair_when_the_call_sends_none(self) -> None:
        tags = [f"{TICKET_ID_TAG_PREFIX}42"]
        expected_title, _fix = align_source_title("Ticket #7: notes", tags)
        repo = _Repo(_stored(tags=json.dumps(tags)))

        await _update(repo, title="Ticket #7: notes")

        _cypher, params = repo.writes[0]
        assert params["title"] == expected_title


class TestARenameKeepsTheOldWording:
    @pytest.mark.asyncio
    async def test_the_old_title_joins_former_titles(self) -> None:
        repo = _Repo(_stored(title="Old title"))

        await _update(repo, title="New title")

        cypher, params = repo.writes[0]
        assert "k.title = $title" in cypher
        assert params["title"] == "New title"
        assert "k.former_titles = $former_titles" in cypher
        assert json.loads(params["former_titles"]) == ["Old title"]

    @pytest.mark.asyncio
    async def test_former_titles_keep_only_the_newest_few(self) -> None:
        kept = [f"T{i}" for i in range(knowledge_entries.MAX_FORMER_TITLES)]
        repo = _Repo(_stored(title="Old title", former_titles=json.dumps(kept)))

        await _update(repo, title="New title")

        _cypher, params = repo.writes[0]
        assert json.loads(params["former_titles"]) == [*kept, "Old title"][
            -knowledge_entries.MAX_FORMER_TITLES:
        ]

    @pytest.mark.asyncio
    async def test_a_title_already_remembered_is_not_written_again(self) -> None:
        repo = _Repo(_stored(title="Old title", former_titles=json.dumps(["Old title"])))

        await _update(repo, title="New title")

        cypher, params = repo.writes[0]
        assert "k.title = $title" in cypher
        assert "former_titles" not in cypher
        assert "former_titles" not in params

    @pytest.mark.asyncio
    async def test_the_same_title_sent_again_is_not_a_rename(self) -> None:
        repo = _Repo(_stored(title="Old title"))

        await _update(repo, title="Old title")

        cypher, _params = repo.writes[0]
        assert "k.title = $title" in cypher
        assert "former_titles" not in cypher

    @pytest.mark.asyncio
    async def test_an_entry_with_no_stored_title_has_nothing_to_remember(self) -> None:
        repo = _Repo(_stored(title=""))

        await _update(repo, title="New title")

        cypher, _params = repo.writes[0]
        assert "former_titles" not in cypher

    @pytest.mark.asyncio
    async def test_an_edit_without_a_title_neither_renames_nor_remembers(self) -> None:
        repo = _Repo(_stored(title="Old title"))

        result = await _update(repo, content="new body")

        cypher, _params = repo.writes[0]
        assert "k.title = $title" not in cypher
        assert "former_titles" not in cypher
        assert result["updated"] is True
