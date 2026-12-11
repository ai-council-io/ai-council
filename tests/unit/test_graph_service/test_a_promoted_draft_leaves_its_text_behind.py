"""AF-36: `promoted_from_hash` stops pointing at text that no longer exists.

## What was parked, and why the park was right

The field is written on every promotion (AM-6.2) and resolved by NOBODY. Measured twice with a
control — the sibling `promoted_from_provisional` IS found at a reader by the same grep, so the
zero was about the subject, not the instrument. The cause is structural rather than an
oversight: promotion happens IN PLACE, so the draft text the hash names is overwritten by the
same write that records the hash.

The item stayed open on a question no implementer may answer for the owner: keeping the text is
a storage decision. It was decided 2026-08-27 — the history is kept — and what follows is the
missing READER plus the storage that gives it something to return. Deliberately NOT a second
writer: adding one would have made a field with no readers into two fields with no readers.

## Why a node and not a property

A property is one slot, and a second promotion overwrites the first in silence. Keyed by the
hash, the capture is idempotent under MERGE and accumulates — which is what "history" means.
"""
from __future__ import annotations

import re
from typing import Any

import pytest
from graph_service.domain.knowledge import promotion as knowledge_promotion
from graph_service.domain.knowledge import reads as knowledge_reads


class _Repo:
    """Answers by query SHAPE and records every write, so ORDER can be asserted.

    Order is the correctness here exactly as it is for the hash itself: the capture must run
    before the stamp comes off and before the caller overwrites the body. A repo that only
    recorded WHETHER a write happened could not tell a correct capture from one that stored
    the reviewed text and called it the draft's.
    """

    def __init__(self, *, provisional: bool = True, content_hash: str = "h-draft") -> None:
        self.provisional = provisional
        self.content_hash = content_hash
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:
        if "AS until" in cypher:
            self.calls.append(("read", params))
            if not self.provisional:
                return []
            return [{
                "until": "2026-08-29T00:00:00+00:00",
                "content_hash": self.content_hash,
                "draft_content": "the machine's words",
                "title": "feat(x): a commit subject",
                "project_id": "p",
            }]
        if f"MERGE (d:{knowledge_promotion.DRAFT_LABEL}" in cypher:
            self.calls.append(("capture", params))
            return []
        if "REMOVE" in cypher:
            self.calls.append(("stamp-off", params))
            return []
        self.calls.append(("other", params))
        return []

    @property
    def order(self) -> list[str]:
        return [name for name, _ in self.calls]


class TestThePromotionLeavesTheTextBehind:
    @pytest.mark.asyncio
    async def test_the_draft_body_is_captured_under_the_hash_that_is_recorded(self) -> None:
        """THE SUBJECT. The hash written on the entry and the key of the stored text are the
        same value, or the field points at nothing exactly as before."""
        repo = _Repo()

        assert await knowledge_promotion._promote_if_provisional(repo, "p::knowledge/changelog/d")  # type: ignore[arg-type]

        captured = next(p for name, p in repo.calls if name == "capture")
        stamped = next(p for name, p in repo.calls if name == "stamp-off")
        assert captured["content_hash"] == stamped["promoted_from_hash"]
        assert captured["content"] == "the machine's words"

    @pytest.mark.asyncio
    async def test_the_capture_runs_before_the_stamp_comes_off(self) -> None:
        """ORDER, and it is the whole correctness.

        `_promote_if_provisional` is called before the caller overwrites the body — that is
        already pinned for the hash. The capture inherits the same requirement: run it later
        and it stores the REVIEWED text while claiming it is the draft's, which is a false
        provenance on a record whose entire value is being trustworthy.

        Dies on: moving the capture after the stamp write, which no assertion about presence
        alone would catch.
        """
        repo = _Repo()

        await knowledge_promotion._promote_if_provisional(repo, "p::knowledge/changelog/d")  # type: ignore[arg-type]

        assert repo.order == ["read", "capture", "stamp-off"]

    @pytest.mark.asyncio
    async def test_an_entry_that_was_never_provisional_captures_nothing(self) -> None:
        """THE CONTROL. Most writes are not promotions.

        A version that captured whatever it was handed would pass the two tests above and fill
        the graph with `KnowledgeDraft` nodes for ordinary knowledge — records saying "this was
        once a machine draft" about text no machine ever wrote.
        """
        repo = _Repo(provisional=False)

        assert not await knowledge_promotion._promote_if_provisional(repo, "p::knowledge/note/plain")  # type: ignore[arg-type]
        assert "capture" not in repo.order

    @pytest.mark.asyncio
    async def test_an_entry_with_no_stored_hash_captures_nothing(self) -> None:
        """THE SECOND CONTROL, and it is about a real population rather than a hypothetical.

        Entries predating ADR-053 carry no `content_hash`. A node keyed by "" would collect
        every one of them into a single bucket whose content is whichever promotion wrote last
        — a false record indistinguishable from a true one, which is worse than storing none.
        """
        repo = _Repo(content_hash="")

        await knowledge_promotion._promote_if_provisional(repo, "p::knowledge/changelog/d")  # type: ignore[arg-type]

        assert "capture" not in repo.order
        assert "stamp-off" in repo.order, "the promotion itself must still happen"


class TestTheReaderResolvesTheHash:
    @pytest.mark.asyncio
    async def test_the_reader_returns_the_body_the_capture_stored(self) -> None:
        """The half that was missing. A field nobody can resolve is the defect; a reader that
        returns the text is the fix, and it is what makes the storage worth having."""
        rows = [{
            "content_hash": "h-draft", "content": "the machine's words",
            "title": "feat(x): a commit subject", "captured_at": "2026-08-27T00:00:00+00:00",
        }]

        class _R:
            async def query(self, _c: str, **_p: Any) -> list[dict[str, Any]]:
                return rows

        history = await knowledge_reads.draft_history(_R(), "p", "knowledge/changelog/d")  # type: ignore[arg-type]

        assert [h["content"] for h in history] == ["the machine's words"]
        assert history[0]["content_hash"] == "h-draft"

    @pytest.mark.asyncio
    async def test_an_entry_promoted_from_nothing_returns_an_empty_history(self) -> None:
        """THE CONTROL on the reader: an entry that was never a draft has no history, and the
        empty list must be reachable — a reader that invented a row would be worse than one
        that returned nothing."""

        class _R:
            async def query(self, _c: str, **_p: Any) -> list[dict[str, Any]]:
                return []

        assert await knowledge_reads.draft_history(_R(), "p", "knowledge/note/plain") == []  # type: ignore[arg-type]

    @pytest.mark.asyncio
    async def test_the_reader_asks_for_every_key_it_returns(self) -> None:
        """THE HOP, and the mutation pass on AF-111 is why it is here rather than assumed.

        The tests above hand the reader rows built by hand, so none of them can see the query.
        A projection that stopped asking for `content` would leave them green while every
        caller got an empty body — the field resolvable in form and useless in fact.
        """
        captured: dict[str, str] = {}

        class _R:
            async def query(self, cypher: str, **_p: Any) -> list[dict[str, Any]]:
                captured["cypher"] = cypher
                return []

        await knowledge_reads.draft_history(_R(), "p", "knowledge/note/x")  # type: ignore[arg-type]

        # WHOLE alias, not a substring — and the first version of this gate got that wrong.
        # `"AS content" in "... AS content_hash ..."` is True, so renaming the `content` alias
        # left the gate GREEN while every caller received an empty body. Caught by mutation,
        # not by reading: this is the repository's own "a substring where a field was meant"
        # defect, committed inside the gate written to prevent the field being lost.
        aliases = set(re.findall(r"\bAS\s+(\w+)", captured["cypher"]))
        for key in ("content_hash", "content", "title", "captured_at"):
            assert key in aliases, (
                f"the reader returns {key} and its query projects {sorted(aliases)}; Neo4j "
                f"answers nothing for an unasked property and the row would carry an empty "
                f"string — resolvable in form, useless in fact"
            )
