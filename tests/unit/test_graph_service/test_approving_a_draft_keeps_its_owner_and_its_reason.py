"""`approve_knowledge` approves only its owner's draft, and a refusal carries the reason its reader acts on.

The reason itself is pinned in `test_approve_names_the_layer_it_cannot_approve.py`, which calls
`_not_a_draft_reason` directly; nothing there sees whether `approve_knowledge` hands that reason
on. And no test held the owner check: a draft another user wrote must not be approved by the
caller. Both are driven here through `approve_knowledge` itself, against a repository double that
answers the two statements the function sends.

What this does not see: the Cypher (the double answers whatever is asked), so whether the approve
statement really clears `is_draft` is held by the store, not by this file.
"""

from __future__ import annotations

from typing import Any

import pytest
from graph_service.domain.knowledge import draft_entries

PID = "11111111-1111-1111-1111-111111111111"
FQN = f"{PID}::knowledge/note/0123456789abcdef0123456789abcdef"


class _Repo:
    """Answers the projection with `row`, and the approve statement with one row or none."""

    def __init__(self, row: dict[str, Any] | None, *, approved: bool = True) -> None:
        self._row = row
        self._approved = approved
        self.approve_sent = False

    async def query(self, cypher: str, **_params: Any) -> list[dict[str, Any]]:
        if cypher == draft_entries._APPROVE_KNOWLEDGE_CYPHER:  # noqa: SLF001
            self.approve_sent = True
            return [{"title": "A draft"}] if self._approved else []
        return [] if self._row is None else [self._row]


def _draft(owner: str) -> dict[str, Any]:
    return {"is_draft": "true", "draft_owner_id": owner, "tags": "[]", "work_ref": None}


@pytest.mark.asyncio
async def test_the_owner_approves_their_draft() -> None:
    repo = _Repo(_draft("alice"))
    result = await draft_entries.approve_knowledge(repo, PID, FQN, caller_user_id="alice")  # type: ignore[arg-type]
    assert result.get("approved") is True, result
    assert repo.approve_sent


@pytest.mark.asyncio
async def test_another_user_cannot_approve_it_and_nothing_is_written() -> None:
    repo = _Repo(_draft("alice"))
    result = await draft_entries.approve_knowledge(repo, PID, FQN, caller_user_id="bob")  # type: ignore[arg-type]
    assert result.get("forbidden") is True, result
    assert not repo.approve_sent, "a refused approval must not send the approve statement"


@pytest.mark.asyncio
async def test_a_refusal_carries_the_reason_the_reason_function_gives() -> None:
    row = {"is_draft": None, "draft_owner_id": None, "provisional_until": "2026-08-29T00:00:00+00:00",
           "tags": "[]", "work_ref": None}
    repo = _Repo(row)
    result = await draft_entries.approve_knowledge(repo, PID, FQN, caller_user_id="alice")  # type: ignore[arg-type]
    assert result.get("precondition") == "not_a_draft", result
    assert result["error"] == draft_entries._not_a_draft_reason(row), (  # noqa: SLF001
        "the refusal must say what `_not_a_draft_reason` says about this entry, not a fixed sentence"
    )
    assert result["error"] != "Entry is not a draft", "a provisional entry is told which mechanism it is"
    assert not repo.approve_sent
