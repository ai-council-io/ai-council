"""AF-111, the half that moves `promoted_at`: `update_knowledge` promotes a draft the writer
can PROVE they read.

## Why this road and not the title

The owner's decision loosens the source-key guard so an unslotted write reaches a provisional
candidate by title. Measured on the live graph the day it was implemented, that promotes
nothing on its own:

    provisional entries                                        390
    promoted_at ever                                             0
    drafts whose (project,type,title) a NON-provisional entry
      also carries                                               0
    CONTROL 1  drafts sharing a title with ANYTHING            132
    CONTROL 2  titles carried by >=2 live entries       57 titles / 132 entries

Control 1 equals control 2's entry count, so every title collision in the base is
draft-against-draft. Machine drafts are titled with commit subjects and MR themes; no agent
writes those. `_promote_if_provisional` had exactly ONE call site — the upsert-by-title branch
of `create_knowledge` — so the only road was to guess a machine title letter for letter.

## What decides here, and why it is not the source slot

`47` supplied the distinction and it is the reason this file exists. A slot is a property of
the CALL; AM-6.2 asks about a property of the caller's KNOWLEDGE — that they saw this was a
draft and chose to stand behind it. The two are linked only by convention, enforced nowhere:

    a distillation omitting an optional `ticket_id`   reads as a human
    a caller handed an FQN by a hook or a colleague   never saw it was provisional at all

Both would promote on a slot test. `expected_content_hash` cannot be produced without reading
the body, so it is evidence of knowledge rather than of call shape — and omitting it fails
CLOSED: the edit lands and the stamp stays.

## What promotion does NOT buy, measured

390 of 390 provisional entries carry no anchors (control: 1561 non-provisional entries have
them, 168 do not). Delivery selects on `DOCUMENTS` edges, so clearing the stamp changes
delivery by nothing for this whole population. The number this road moves is `promoted_at`.
"""
from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import pytest
from graph_service.domain import provisional
from graph_service.domain.knowledge import entries as knowledge_entries

_STORED = "c" * 64
_STALE = "d" * 64


class _Repo:
    """Answers by the SHAPE of the query, never by call order.

    An ordered `side_effect` encodes "update_knowledge makes exactly these N queries", which
    is a claim about the implementation rather than about promotion — and it breaks the next
    time the function grows a query it was always free to grow.
    """

    def __init__(self, *, provisional: bool) -> None:
        self.provisional = provisional
        self.writes: list[str] = []

    @asynccontextmanager
    async def write_transaction(self, *_labels: str) -> AsyncIterator[_Repo]:
        yield self

    async def query(self, cypher: str, **_p: Any) -> list[dict[str, Any]]:
        # `AS until`, not the property name: the entry read projects `provisional_until` too,
        # so matching the property would swallow it and the function would answer "not found".
        if "AS until" in cypher:
            return (
                [{"until": "2026-08-29T00:00:00+00:00", "content_hash": _STORED}]
                if self.provisional
                else []
            )
        if "REMOVE" in cypher and provisional.PROVISIONAL_UNTIL in cypher:
            self.writes.append("promote")
            return []
        if "SET " in cypher:
            self.writes.append("update")
            return [{"fqn": "p::knowledge/changelog/d", "type": "changelog", "title": "t",
                     "format": "markdown", "tags": "[]"}]
        return [{
            "fqn": "p::knowledge/changelog/d", "type": "changelog", "title": "t",
            "content": "old body", "format": "markdown", "tags": "[]",
            "affected_patterns": "[]", "author_ids": "[]", "deleted_at": None,
            "content_hash": _STORED, "is_draft": False, "draft_owner_id": "",
            provisional.PROVISIONAL_UNTIL: "2026-08-29T00:00:00+00:00" if self.provisional else None,
        }]


async def _update(repo: _Repo, *, expected: str) -> dict[str, Any]:
    return await knowledge_entries.update_knowledge(
        repo,  # type: ignore[arg-type]
        "p", "p::knowledge/changelog/d",
        content="my reviewed version", expected_content_hash=expected,
    )


class TestTheReviewedWritePromotes:
    @pytest.mark.asyncio
    async def test_a_write_carrying_the_hash_it_read_promotes_the_draft(self) -> None:
        """THE SUBJECT. This is the call that moves 389/0."""
        repo = _Repo(provisional=True)

        result = await _update(repo, expected=_STORED)

        assert "error" not in result
        assert result.get("promoted_from_provisional") is True
        assert "promote" in repo.writes, "the stamp must actually come off, not be reported off"

    @pytest.mark.asyncio
    async def test_a_write_without_the_hash_lands_and_leaves_the_stamp(self) -> None:
        """THE LOAD-BEARING CONTROL, and the whole design rests on it.

        Same entry, same body, one difference: the writer offers no proof they read it. The
        edit must still land — refusing would break every existing caller — and the entry
        must still be a draft. Without this assertion a version that promoted on EVERY update
        would pass the test above perfectly, and every machine rewrite of its own draft would
        walk into the trusted layer, which is the invariant AM-6 exists for.
        """
        repo = _Repo(provisional=True)

        result = await _update(repo, expected="")

        assert "error" not in result, "an unguarded edit must still be allowed"
        assert "promoted_from_provisional" not in result
        assert "promote" not in repo.writes, "no proof of reading, no promotion"

    @pytest.mark.asyncio
    async def test_a_stale_hash_is_refused_and_promotes_nothing(self) -> None:
        """The guard's other arm, checked here rather than assumed from its own tests.

        A refused write must not promote as a side effect of having been offered a hash. Both
        halves are asserted because "refused" and "did not promote" are separate facts, and a
        promotion before the refusal would be invisible in the response.
        """
        repo = _Repo(provisional=True)

        result = await _update(repo, expected=_STALE)

        assert result.get("conflict") == "content_hash_mismatch"
        assert repo.writes == [], "a refused write touched the graph"

    @pytest.mark.asyncio
    async def test_an_append_carries_a_verified_hash_and_still_does_not_promote(self) -> None:
        """THE SECOND CONTROL, and it closes the door beside the first (`47`).

        `_compose_append` reads the body itself and hands its hash back, so `guard.verified`
        is TRUE on an append no matter who called it. A caller handed an FQN by a hook, who
        never saw a line of the draft, would otherwise promote it by adding one paragraph —
        and the entry would carry `promoted_from_hash` pointing at machine text still sitting
        inside it, unreviewed.

        The composed body is `stored + separator + delta`, so an extension is exactly a
        prefix. Dies on: promoting when the new body merely extends the old one.
        """
        repo = _Repo(provisional=True)

        result = await knowledge_entries.update_knowledge(
            repo,  # type: ignore[arg-type]
            "p", "p::knowledge/changelog/d",
            content="old body\n\nmy added paragraph", expected_content_hash=_STORED,
        )

        assert "error" not in result, "the append itself must still land"
        assert "promoted_from_provisional" not in result
        assert "promote" not in repo.writes, "extending is not reviewing"

    @pytest.mark.asyncio
    async def test_a_tag_only_edit_promotes_nothing(self) -> None:
        """A write that changes no body replaces nothing — the text is still the machine's.

        Without this, `content is None` would fall through whatever the prefix test does with
        an absent value, and the answer would be an accident rather than a decision.
        """
        repo = _Repo(provisional=True)

        result = await knowledge_entries.update_knowledge(
            repo,  # type: ignore[arg-type]
            "p", "p::knowledge/changelog/d",
            tags=["reviewed"], expected_content_hash=_STORED,
        )

        assert "error" not in result
        assert "promoted_from_provisional" not in result
        assert "promote" not in repo.writes

    @pytest.mark.asyncio
    async def test_an_ordinary_entry_is_not_stamped_as_promoted(self) -> None:
        """The second control: a verified write onto trusted knowledge must record nothing.

        A version that stamped whatever it was handed would pass every test above and put a
        false origin — "promoted from a draft" — on records whose entire value is being
        trustworthy.
        """
        repo = _Repo(provisional=False)

        result = await _update(repo, expected=_STORED)

        assert "error" not in result
        assert "promoted_from_provisional" not in result
        assert "promote" not in repo.writes


class TestTheComposersOwnReadIsNotProofOfReading:
    """HK-7.31, defect `knowledge/note/bf4e8c53e5db4424821876b0a7fc71c1`.

    AF-111's two conditions were read off the FORM of the call, and one door stayed open: on the
    `old_text` road the MCP tool itself reads the body to compose the replacement and hands that
    read back as `expected_content_hash`. The guard verified for a caller who had seen one
    paragraph of machine text — and the entry became trusted with `promoted_from_hash` pointing at
    the rest, unread.

    The two hashes are now two fields. `composed_over_hash` holds the compare-and-set and nothing
    else; `expected_content_hash` is the caller's own read and is the only proof. These tests are
    the pair: the same body, the same read, one difference — who did the reading.
    """

    @pytest.mark.asyncio
    async def test_a_replacement_composed_over_the_current_body_does_not_promote(self) -> None:
        """THE SUBJECT. Dies on: promoting on `guard.verified`, whichever field verified it."""
        repo = _Repo(provisional=True)

        result = await knowledge_entries.update_knowledge(
            repo,  # type: ignore[arg-type]
            "p", "p::knowledge/changelog/d",
            content="my replacement body", expected_content_hash=knowledge_entries.PriorRead(composed=_STORED),
        )

        assert "error" not in result, "the edit itself must still land"
        assert "promoted_from_provisional" not in result
        assert "promote" not in repo.writes, "the composer's read is not the reviewer's"

    @pytest.mark.asyncio
    async def test_the_same_replacement_promotes_when_the_caller_sent_its_own_read(self) -> None:
        """THE CONTROL. Without it a version that never promoted could pass the test above.

        Same entry, same body, same hash — carried by the field that means "the CALLER read this".
        """
        repo = _Repo(provisional=True)

        result = await knowledge_entries.update_knowledge(
            repo,  # type: ignore[arg-type]
            "p", "p::knowledge/changelog/d",
            content="my replacement body", expected_content_hash=_STORED,
        )

        assert "error" not in result
        assert result.get("promoted_from_provisional") is True
        assert "promote" in repo.writes

    @pytest.mark.asyncio
    async def test_a_composed_read_that_moved_is_still_refused(self) -> None:
        """The compare-and-set is not weakened by the split: a composition over a stale body is
        refused exactly as before, and nothing is written."""
        repo = _Repo(provisional=True)

        result = await knowledge_entries.update_knowledge(
            repo,  # type: ignore[arg-type]
            "p", "p::knowledge/changelog/d",
            content="my replacement body", expected_content_hash=knowledge_entries.PriorRead(composed=_STALE),
        )

        assert result.get("conflict") == "content_hash_mismatch"
        assert repo.writes == []
