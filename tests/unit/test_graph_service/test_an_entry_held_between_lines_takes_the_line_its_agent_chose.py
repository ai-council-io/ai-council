"""An entry held between two unrelated lines takes the line its agent chooses — only one Council offered (HK-D25).

HK-D25, third amendment: when what a session read pulls a new entry to two branches neither of which sees the other,
the entry is held, the lines are named, and the AGENT chooses — from those lines only; there is no free branch name
(ADR-132), no "both", and no choice means the entry stays held.

The offered lines live on the entry (`held_lines`), written by the writer rule beside `held_reason`, so the choice is
judged by the graph — never by what a caller says was offered. The choice travels as a move (`MoveKnowledge` with
`chosen_line`): who may make it is who may move the entry, the target anchors arrive resolved, and the hold is lifted
only when the move landed whole. Every refusal comes before anything is written.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock

import pytest
from graph_service.domain.anchors import AnchorResult, BranchAnchor, MoveResult
from graph_service.domain.held import HELD_LINES, HELD_REASON, EntryLayer, held_props
from graph_service.domain.knowledge import lifecycle as knowledge_lifecycle
from graph_service.domain.knowledge.lifecycle import (
    MOVE_REFUSED_LINE_NOT_OFFERED,
    MOVE_REFUSED_NOT_HELD,
    KnowledgeMoveRefused,
    MoveAsk,
    move_knowledge,
)

PID = "11111111-1111-1111-1111-111111111111"
REPO = "22222222-2222-2222-2222-222222222222"
FQN = f"{PID}::knowledge/note/between"
AUTHOR = "aaaaaaaa-0000-0000-0000-000000000001"
REASON = "this session read knowledge of branches that are not one line (feat/x, feat/y)"
AT = "2026-12-07T00:00:00+00:00"


class TestTheOfferedLinesAreStampedWithTheHold:
    def test_a_hold_carries_its_lines(self) -> None:
        stamp = EntryLayer(held_reason=REASON, held_lines=("feat/x", "feat/y")).stamp(AT)
        assert json.loads(stamp[HELD_LINES]) == ["feat/x", "feat/y"]

    def test_no_hold_no_lines(self) -> None:
        """Lines without a hold would offer a choice nothing asks for."""
        assert HELD_LINES not in EntryLayer(held_lines=("feat/x", "feat/y")).stamp(AT)

    def test_a_hold_without_lines_writes_none(self) -> None:
        assert HELD_LINES not in EntryLayer(held_reason=REASON).stamp(AT)

    def test_a_read_gives_the_lines_back_as_a_list(self) -> None:
        row = {HELD_REASON: REASON, "held_at": AT, HELD_LINES: json.dumps(["feat/x", "feat/y"])}
        assert held_props(row)[HELD_LINES] == ["feat/x", "feat/y"]

    def test_a_read_of_an_entry_held_without_lines_has_no_lines_key(self) -> None:
        assert HELD_LINES not in held_props({HELD_REASON: REASON, "held_at": AT})


def _entry(**overrides: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "title": "t", "deleted_at": None, "author_ids": json.dumps([AUTHOR]),
        "is_draft": None, "draft_owner_id": None,
        "held_reason": REASON, "held_lines": json.dumps(["feat/x", "feat/y"]),
    }
    row.update(overrides)
    return row


def _repo(row: dict[str, Any]) -> AsyncMock:
    repo = AsyncMock()
    repo.released = False

    async def dispatch(cypher: str, **params: Any) -> list[dict[str, Any]]:
        if "// knowledge:move-subject" in cypher:
            return [row]
        if "REMOVE k.held_reason" in cypher:
            assert params["fqn"] == FQN
            repo.released = True
            return []
        raise AssertionError(f"unexpected query: {cypher[:60]}")

    repo.query.side_effect = dispatch
    return repo


def _on(branch: str) -> list[BranchAnchor]:
    return [BranchAnchor(repo_id=REPO, branch=branch)]


@pytest.fixture
def moves(monkeypatch: pytest.MonkeyPatch) -> list[list[BranchAnchor]]:
    seen: list[list[BranchAnchor]] = []

    async def record(_store: Any, **kwargs: Any) -> MoveResult:
        seen.append(kwargs["anchors"])
        after = sorted({a.branch for a in kwargs["anchors"]})
        return MoveResult(before=["main"], after=after,
                          added=AnchorResult(written=1, written_branch_names=after), detached=["main"])

    monkeypatch.setattr(knowledge_lifecycle, "move_entry_anchors", record)
    return seen


async def _choose(repo: AsyncMock, line: str, anchors: list[BranchAnchor] | None = None) -> dict[str, Any]:
    return await move_knowledge(repo, PID, FQN, MoveAsk(
        anchors=_on(line) if anchors is None else anchors, caller_user_id=AUTHOR, caller_may_move_any=False,
        chosen_line=line,
    ))


class TestTheChoice:
    @pytest.mark.asyncio
    async def test_an_offered_line_takes_the_entry_and_lifts_the_hold(self, moves: list[list[BranchAnchor]]) -> None:
        repo = _repo(_entry())
        result = await _choose(repo, "feat/y")
        assert [a.branch for a in moves[0]] == ["feat/y"]
        assert repo.released
        assert result["hold_released"] is True
        assert result["anchored_branches"] == ["feat/y"]

    @pytest.mark.asyncio
    async def test_a_line_nobody_offered_is_refused_before_anything_moves(
        self, moves: list[list[BranchAnchor]],
    ) -> None:
        repo = _repo(_entry())
        with pytest.raises(KnowledgeMoveRefused) as caught:
            await _choose(repo, "feat/z")
        assert caught.value.reason == MOVE_REFUSED_LINE_NOT_OFFERED
        assert "feat/x" in str(caught.value)
        assert "feat/y" in str(caught.value)
        assert moves == []
        assert not repo.released

    @pytest.mark.asyncio
    async def test_anchors_on_another_branch_than_the_chosen_one_are_refused(
        self, moves: list[list[BranchAnchor]],
    ) -> None:
        """The graph judges what it is asked to write, not the name it is told."""
        repo = _repo(_entry())
        with pytest.raises(KnowledgeMoveRefused) as caught:
            await _choose(repo, "feat/y", anchors=_on("feat/z"))
        assert caught.value.reason == MOVE_REFUSED_LINE_NOT_OFFERED
        assert moves == []

    @pytest.mark.asyncio
    async def test_an_entry_that_is_not_held_has_nothing_to_choose(self, moves: list[list[BranchAnchor]]) -> None:
        repo = _repo(_entry(held_reason=None, held_lines=None))
        with pytest.raises(KnowledgeMoveRefused) as caught:
            await _choose(repo, "feat/y")
        assert caught.value.reason == MOVE_REFUSED_NOT_HELD
        assert moves == []

    @pytest.mark.asyncio
    async def test_a_hold_with_no_offered_lines_has_nothing_to_choose(self, moves: list[list[BranchAnchor]]) -> None:
        """A conditional hold (tied to code, writer codes elsewhere) names no lines: the system resolves it (4d)."""
        repo = _repo(_entry(held_lines=None))
        with pytest.raises(KnowledgeMoveRefused) as caught:
            await _choose(repo, "feat/y")
        assert caught.value.reason == MOVE_REFUSED_NOT_HELD
        assert moves == []

    @pytest.mark.asyncio
    async def test_a_move_that_did_not_land_keeps_the_hold(self, monkeypatch: pytest.MonkeyPatch) -> None:
        async def refused(_store: Any, **_kwargs: Any) -> MoveResult:
            return MoveResult(before=["main"], after=["main"],
                              added=AnchorResult(written=0, missing_branches=["feat/y"]))

        monkeypatch.setattr(knowledge_lifecycle, "move_entry_anchors", refused)
        repo = _repo(_entry())
        result = await _choose(repo, "feat/y")
        assert not repo.released
        assert result["hold_released"] is False

    @pytest.mark.asyncio
    async def test_an_ordinary_move_never_lifts_a_hold(self, moves: list[list[BranchAnchor]]) -> None:
        """The control: a measured move of a held entry is resolution by the system (4d), not this choice."""
        repo = _repo(_entry())
        result = await move_knowledge(repo, PID, FQN, MoveAsk(
            anchors=_on("feat/y"), caller_user_id=AUTHOR, caller_may_move_any=False,
        ))
        assert moves
        assert not repo.released
        assert result["hold_released"] is False
