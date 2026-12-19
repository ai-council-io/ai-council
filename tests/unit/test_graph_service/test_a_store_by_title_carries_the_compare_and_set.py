"""HK-7.31, part 1 — a rewrite by title carries the same compare-and-set as the edit road.

## The shape of the defect

`store_knowledge` (`upsert_by_title`) reaches `_upsert_existing_entry`, which calls
`update_knowledge` — the function that already owns `content_hash_guard`. Only the argument was
missing, so the guard existed on both roads and was armed on one. These tests hold the seam that was
empty: the value arriving, and being judged before anything is written or promoted.

## What it cannot see

The transport (a REST body → gRPC field → servicer keyword). The two ends are exercised: the domain
refusal, and `create_knowledge` forwarding the argument. A mutation that drops either end is red here.
"""

from __future__ import annotations

from typing import Any

import pytest
from graph_service.domain import provisional
from graph_service.domain.knowledge import entries as knowledge_entries
from graph_service.domain.knowledge import promotion
from graph_service.domain.knowledge.rows import TitleRoad, _TitleLookup

_STORED = "c" * 64
_STALE = "d" * 64
_FQN = "p::knowledge/note/shared"


class _Repo:
    """Answers by the SHAPE of the query, as `test_a_provisional_draft_is_promoted_by_a_reviewed_write`."""

    def __init__(self, *, provisional_: bool = False) -> None:
        self.provisional = provisional_
        self.writes: list[str] = []

    async def query(self, cypher: str, **_p: Any) -> list[dict[str, Any]]:
        # BR-4.7b: the reader asks an entry's line for its texts and reads the key unconditionally.
        if "AS texts" in cypher:
            return [{"texts": []}]
        if "AS until" in cypher:
            return (
                [{"until": "2026-12-18T00:00:00+00:00", "content_hash": _STORED}]
                if self.provisional else []
            )
        if "REMOVE" in cypher and provisional.PROVISIONAL_UNTIL in cypher:
            self.writes.append("promote")
            return []
        if "SET " in cypher:
            self.writes.append("update")
            return [{"fqn": _FQN, "type": "note", "title": "Shared note", "format": "markdown",
                     "tags": "[]"}]
        return [{
            "fqn": _FQN, "type": "note", "title": "Shared note", "content": "old body",
            "format": "markdown", "tags": "[]", "affected_patterns": "[]", "author_ids": "[]",
            "deleted_at": None, "content_hash": _STORED, "is_draft": False, "draft_owner_id": "",
            provisional.PROVISIONAL_UNTIL: "2026-12-18T00:00:00+00:00" if self.provisional else None,
        }]


async def _upsert(repo: _Repo, *, expected: str) -> dict[str, Any]:
    return await knowledge_entries._upsert_existing_entry(  # noqa: SLF001 — the seam this test is about
        repo,  # type: ignore[arg-type]
        "p", _FQN,
        entry_type="note", title="Shared note", content="the re-stored body", fmt="markdown",
        tags=None, affected_patterns=None, author_ids=None,
        found=_TitleLookup(fqn=_FQN, expected=expected),
    )


@pytest.mark.asyncio
async def test_a_rewrite_by_title_over_another_session_s_edit_is_refused() -> None:
    """THE SUBJECT. Dies on: dropping `expected_content_hash` from the call to `update_knowledge`."""
    repo = _Repo()

    result = await _upsert(repo, expected=_STALE)

    assert result.get("conflict") == "content_hash_mismatch"
    assert repo.writes == [], "a refused rewrite touched the graph"


@pytest.mark.asyncio
async def test_a_rewrite_by_title_over_the_version_it_read_lands() -> None:
    """THE CONTROL: the guard refuses the stale hash only, not every hash."""
    repo = _Repo()

    result = await _upsert(repo, expected=_STORED)

    assert "error" not in result, result
    assert repo.writes == ["update"] or "update" in repo.writes


@pytest.mark.asyncio
async def test_a_refused_rewrite_never_promotes_the_draft_it_would_have_overwritten(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Defect `ae957b1f`, on the road HK-7.31 arms.

    Promotion writes: it lifts the draft stamp and captures the text. Before HK-7.31 a title-matched
    write could be refused only for tags or the writer's line, both judged before this point — with a
    compare-and-set, "somebody edited it" became an ordinary refusal, and promoting first would have
    left a trusted entry holding text its reviewer never wrote.
    """
    repo = _Repo(provisional_=True)
    promoted: list[int] = []

    async def _promote(*_a: Any, **_k: Any) -> bool:
        promoted.append(1)
        return True

    monkeypatch.setattr(promotion, "_promote_if_provisional", _promote)

    result = await knowledge_entries.create_knowledge(
        repo,  # type: ignore[arg-type]
        "p", "note", "Shared note", "the re-stored body",
        upsert_by_title=TitleRoad(search=True, expected=_STALE),
    )

    assert result.get("conflict") == "content_hash_mismatch"
    assert promoted == [], "a refused write promoted the draft it was about to overwrite"
