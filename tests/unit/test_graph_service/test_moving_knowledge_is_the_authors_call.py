"""Who may move a knowledge entry to another branch, and what a refusal says (ADR-116).

Moving an entry takes it out of view for everyone reading the branches it is on now, so the
owner's decision (2026-09-21) is: the entry's AUTHOR, or a project admin — platform admin,
project owner, company manager. The admin half is decided by the gateway, which holds the
caller's roles; the author half is decided here, because graph-service owns `author_ids`
exactly as it owns `draft_owner_id`.

The branch placement itself is `move_entry_anchors`, proven on its own in
`test_moving_an_entry_between_branches.py`. It is replaced by a recorder here, so every test
below can ask the one question this layer answers: was the move ATTEMPTED?
"""
from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock

import pytest
from graph_service.domain.anchors import AnchorResult, BranchAnchor, MoveResult
from graph_service.domain.knowledge import lifecycle as knowledge_lifecycle
from graph_service.domain.knowledge.lifecycle import (
    MOVE_REFUSED_DELETED,
    MOVE_REFUSED_NO_TARGET,
    MOVE_REFUSED_NOT_AUTHOR,
    MOVE_REFUSED_NOT_FOUND,
    KnowledgeMoveRefused,
    MoveAsk,
    move_knowledge,
)

PID = "11111111-1111-1111-1111-111111111111"
REPO = "22222222-2222-2222-2222-222222222222"
FQN = f"{PID}::knowledge/note/misfiled"
AUTHOR = "aaaaaaaa-0000-0000-0000-000000000001"
STRANGER = "bbbbbbbb-0000-0000-0000-000000000002"
TARGET = [BranchAnchor(repo_id=REPO, branch="PROJ-10831")]


def _repo(row: dict[str, Any] | None) -> Any:
    repo = AsyncMock()

    async def dispatch(cypher: str, **params: Any) -> list[dict[str, Any]]:
        if "// knowledge:move-subject" in cypher:
            assert params["fqn"] == FQN
            return [row] if row is not None else []
        raise AssertionError(f"unexpected query: {cypher[:60]}")

    repo.query.side_effect = dispatch
    return repo


def _entry(**overrides: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "title": "t",
        "deleted_at": None,
        # Stored the way the create path stores it: a JSON array in a string property.
        "author_ids": json.dumps([AUTHOR]),
        "is_draft": None,
        "draft_owner_id": None,
    }
    row.update(overrides)
    return row


@pytest.fixture
def moves(monkeypatch: pytest.MonkeyPatch) -> list[list[BranchAnchor]]:
    seen: list[list[BranchAnchor]] = []

    async def record(_store: Any, **kwargs: Any) -> MoveResult:
        seen.append(kwargs["anchors"])
        return MoveResult(
            before=["PROJ-10853"], after=["PROJ-10831"],
            added=AnchorResult(written=1, written_branch_names=["PROJ-10831"]),
            detached=["PROJ-10853"],
        )

    monkeypatch.setattr(knowledge_lifecycle, "move_entry_anchors", record)
    return seen


async def _move(
    row: dict[str, Any] | None,
    *,
    caller: str = AUTHOR,
    admin: bool = False,
    anchors: list[BranchAnchor] | None = None,
) -> dict[str, Any]:
    return await move_knowledge(_repo(row), PID, FQN, MoveAsk(
        anchors=TARGET if anchors is None else anchors,
        caller_user_id=caller,
        caller_may_move_any=admin,
    ))


@pytest.mark.asyncio
class TestWhoMayMoveAnEntry:
    async def test_its_author_may(self, moves: list[list[BranchAnchor]]) -> None:
        result = await _move(_entry())

        assert moves == [TARGET]
        assert result["moved"] is True
        assert result["anchored_before"] == ["PROJ-10853"]
        assert result["anchored_branches"] == ["PROJ-10831"]

    async def test_somebody_else_may_not(self, moves: list[list[BranchAnchor]]) -> None:
        with pytest.raises(KnowledgeMoveRefused) as refused:
            await _move(_entry(), caller=STRANGER)

        assert refused.value.reason == MOVE_REFUSED_NOT_AUTHOR
        assert "author" in str(refused.value)
        assert moves == [], "a refusal must be decided BEFORE anything is written"

    async def test_an_admin_may_move_somebody_elses_entry(
        self, moves: list[list[BranchAnchor]],
    ) -> None:
        """The positive control for the refusal above: without it, "nobody may move
        anything" would pass every other test in this class."""
        result = await _move(_entry(), caller=STRANGER, admin=True)

        assert moves == [TARGET]
        assert result["moved"] is True

    async def test_a_caller_with_no_identity_is_nobodys_author(
        self, moves: list[list[BranchAnchor]],
    ) -> None:
        """An empty id must not match an entry whose authors are unknown — the
        comparison `"" in []` is False, but `"" == ""` against a blank author is not."""
        with pytest.raises(KnowledgeMoveRefused) as refused:
            await _move(_entry(author_ids=json.dumps([""])), caller="")

        assert refused.value.reason == MOVE_REFUSED_NOT_AUTHOR
        assert moves == []

    async def test_an_entry_with_no_recorded_author_is_an_admins_call(
        self, moves: list[list[BranchAnchor]],
    ) -> None:
        with pytest.raises(KnowledgeMoveRefused):
            await _move(_entry(author_ids=None))
        await _move(_entry(author_ids=None), caller=STRANGER, admin=True)

        assert moves == [TARGET]


@pytest.mark.asyncio
class TestWhatCannotBeMoved:
    async def test_a_missing_entry(self, moves: list[list[BranchAnchor]]) -> None:
        with pytest.raises(KnowledgeMoveRefused) as refused:
            await _move(None)

        assert refused.value.reason == MOVE_REFUSED_NOT_FOUND
        assert moves == []

    async def test_a_deleted_entry_names_the_two_ways_back(
        self, moves: list[list[BranchAnchor]],
    ) -> None:
        """A deleted entry is not moved: nobody reads it, and bringing it back is its own
        act. The refusal names both roads, because the one the caller most likely wants —
        store it again from the right tree — now re-measures the placement."""
        with pytest.raises(KnowledgeMoveRefused) as refused:
            await _move(_entry(deleted_at="2026-09-18T15:00:00Z"))

        assert refused.value.reason == MOVE_REFUSED_DELETED
        assert "store" in str(refused.value).lower()
        assert "restore" in str(refused.value).lower()
        assert moves == []

    async def test_someone_elses_draft_does_not_exist_even_for_an_admin(
        self, moves: list[list[BranchAnchor]],
    ) -> None:
        """Drafts are private to their owner on every read; a move must not be the one
        door that confirms a foreign draft exists (AF-310's rule for reads by identity)."""
        with pytest.raises(KnowledgeMoveRefused) as refused:
            await _move(
                _entry(is_draft="true", draft_owner_id=AUTHOR),
                caller=STRANGER, admin=True,
            )

        assert refused.value.reason == MOVE_REFUSED_NOT_FOUND
        assert moves == []

    async def test_ones_own_draft_moves(self, moves: list[list[BranchAnchor]]) -> None:
        await _move(_entry(is_draft="true", draft_owner_id=AUTHOR))

        assert moves == [TARGET]

    async def test_no_target_is_refused_before_the_entry_is_read(
        self, moves: list[list[BranchAnchor]],
    ) -> None:
        with pytest.raises(KnowledgeMoveRefused) as refused:
            await _move(_entry(), anchors=[])

        assert refused.value.reason == MOVE_REFUSED_NO_TARGET
        assert moves == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("outcome", "says_moved"),
    [
        (MoveResult(before=["PROJ-10853"], after=["PROJ-10831"],
                    added=AnchorResult(written=1, written_branch_names=["PROJ-10831"]),
                    detached=["PROJ-10853"]), True),
        (MoveResult(before=["PROJ-10831"], after=["PROJ-10831"]), False),
        (MoveResult(before=["PROJ-10831"], after=["PROJ-10831"],
                    added=AnchorResult(invalid_branches=["repo/*"])), False),
    ],
    ids=["moved", "already-there", "target-refused"],
)
async def test_the_log_says_moved_only_when_the_entry_moved(
    outcome: MoveResult, says_moved: bool,
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    """Found live on 2026-09-21: a move refused for its target's name logged "Moved … stable ->
    stable". An operator reading that line would conclude the move happened; the audit log
    (correctly) has no row for it, and the two disagree about the same second."""
    async def done(_store: Any, **_kwargs: Any) -> MoveResult:
        return outcome

    monkeypatch.setattr(knowledge_lifecycle, "move_entry_anchors", done)

    with caplog.at_level("INFO", logger="graph_service.domain.knowledge"):
        await _move(_entry())

    lines = [r.getMessage() for r in caplog.records]
    assert any("Moved knowledge entry" in line for line in lines) is says_moved, lines
