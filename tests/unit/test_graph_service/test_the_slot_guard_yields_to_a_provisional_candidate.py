"""AF-111 — SETTLED 2026-08-27 by the owner: the source-key guard yields to a provisional
candidate, and promotion gains the road that can actually be walked.

## What this file used to pin, and why the characterisation changed

It recorded that an EXACT title-and-type match does not promote a slotted draft, because
`_find_entry_by_title_type` compared the incoming write's SLOT against the candidate's and an
ordinary `store_knowledge` carries none. That measurement was right and is now history: the
owner ruled that of the two rules in collision, `knowledge_source_key` gives way for a
PROVISIONAL candidate and AM-6.2 wins.

    knowledge_source_key   a title is a key only WITHIN one source, or a ticket's
                           distillation overwrites another ticket's note (10599/10622)
    AM-6.2                 writing over a provisional entry IS the review that promotes it

The 10599/10622 loss is still prevented: a TRUSTED entry belonging to another source is
refused exactly as before. Only the provisional candidate yields.

## The half that moves the number, and it is NOT this one

Measured on the live graph the same day, whole population, controls first:

    provisional entries                                        390
    promoted_at ever                                             0
    drafts whose (project,type,title) a NON-provisional entry
      also carries                                               0   <- would promote here
    CONTROL 1  drafts sharing a title with ANYTHING            132
    CONTROL 2  titles carried by >=2 live entries       57 titles / 132 entries

Control 1 equals control 2's entry count, so **every title collision in the base is
draft-against-draft**. The case the loosened guard admits — an ordinary writer landing on a
draft's title — has zero members in the whole history of this base, because those titles are
commit subjects and MR themes. So the guard change is correct and, on its own, promotes
nothing.

What promotes the 389 is the second half: `update_knowledge` on the entry's own FQN, carrying
`expected_content_hash`. That road is pinned in
`test_a_provisional_draft_is_promoted_by_a_reviewed_write.py`; this file keeps the guard.

## Why the guard was changed anyway

Refusing was what left the draft layer with no reachable promotion at all, and the two roads
answer different callers: one has the draft's FQN, the other only its title. Widening exactly
one of them would have re-created the asymmetry AF-377's message had to apologise for.
"""

from __future__ import annotations

import ast
import inspect
import json
from typing import Any

import pytest
from graph_service.domain.knowledge import rows as knowledge_rows
from graph_service.domain.knowledge.promotion import _promote_if_provisional
from graph_service.domain.knowledge.rows import TitleAsk, _find_entry_by_title_type
from graph_service.domain.provisional import PROMOTED_AT, PROVISIONAL_UNTIL

_MR = "https://forge.example/group/repo/-/merge_requests/9"


class _Repo:
    """One row shaped as `_FIND_BY_TITLE_TYPE_CYPHER` RETURNs it.

    The shape is taken from that projection — `fqn`, `deleted_at`, `tags`, `work_ref` — and
    not invented: a fixture carrying a key the query never asks for would test the author's
    belief about the row rather than the row.
    """

    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = rows

    async def query(self, *_a: object, **_k: object) -> list[dict[str, Any]]:
        return self.rows


def _row(
    fqn: str,
    work_ref: str | None,
    tags: list[str] | None = None,
    *,
    provisional: bool = False,
    promoted: bool = False,
) -> dict[str, Any]:
    """One row shaped as the projection RETURNs it, including the fields AF-111 and AF-385 added.

    `provisional_until` and `promoted_at` are here because the QUERY asks for them — each
    projection was extended in the same change as the guard that reads it. A fixture carrying
    a key the query never asks for tests the author's belief about the row rather than the
    row, and OMITTING one the query does ask for is the same error pointing the other way:
    `row.get` would then answer None because the fixture is short, not because the graph is.
    """
    return {
        "fqn": fqn,
        "deleted_at": None,
        "tags": json.dumps(tags or []),
        "work_ref": work_ref,
        PROVISIONAL_UNTIL: "2026-08-29T00:00:00+00:00" if provisional else None,
        PROMOTED_AT: "2026-08-27T00:00:00+00:00" if promoted else None,
    }


class TestWhatTheGuardNowAdmits:
    @pytest.mark.asyncio
    async def test_a_provisional_slotted_draft_is_reached_by_an_ordinary_write(self) -> None:
        """THE CHANGED CHARACTERISATION. This assertion was inverted on purpose.

        It used to require `fqn == ""` and `blocked_by_source == work:<mr>` — the state the
        owner overruled. Same input, opposite verdict: the write reaches the draft, and there
        is nothing to report as blocked.

        Dies on: restoring the old predicate, which is the whole point of keeping this file
        rather than deleting it.
        """
        found = await _find_entry_by_title_type(
            _Repo([_row("p::knowledge/changelog/draft", _MR, provisional=True)]),  # type: ignore[arg-type]
            "p", TitleAsk("Cap the convention payload", "changelog", "", ""),
        )
        assert found.fqn == "p::knowledge/changelog/draft"
        assert found.blocked_by_source == ""

    @pytest.mark.asyncio
    async def test_a_trusted_entry_of_another_source_is_still_refused(self) -> None:
        """THE CONTROL, and it is the one that keeps the 10599/10622 loss shut.

        Identical to the test above but for the stamp. If this also passed, the owner's
        decision would have been implemented as "the source key stops mattering", which is a
        different and much larger change than the one that was made — and the failure it
        re-opens is a ticket's distillation silently overwriting another ticket's note.
        """
        found = await _find_entry_by_title_type(
            _Repo([_row("p::knowledge/changelog/trusted", _MR)]),  # type: ignore[arg-type]
            "p", TitleAsk("Cap the convention payload", "changelog", "", ""),
        )
        assert found.fqn == ""
        assert found.blocked_by_source == f"work:{_MR}"

    @pytest.mark.asyncio
    async def test_a_promoted_entry_takes_the_reviewer_s_next_edit(self) -> None:
        """AF-385. The reviewed entry keeps the draft's slot, and must still behave normally.

        The input differs from the CONTROL above in exactly one field — `promoted_at` — and
        that is what makes the pair worth anything. Both rows are non-provisional and both
        carry `work:<mr>`, so a fix that simply stopped consulting the source key would turn
        the control green too and be indistinguishable here from the change actually made.

        The sequence this stands for, measured live on a throwaway Neo4j before the fix: an
        agent reviews a machine draft (promotes it in place, slot preserved), then edits its
        own reviewed entry the next day and gets a SECOND node with the same title, while
        `store_knowledge` reports success.
        """
        found = await _find_entry_by_title_type(
            _Repo([_row("p::knowledge/changelog/reviewed", _MR, promoted=True)]),  # type: ignore[arg-type]
            "p", TitleAsk("Cap the convention payload", "changelog", "", ""),
        )
        assert found.fqn == "p::knowledge/changelog/reviewed"
        assert found.blocked_by_source == ""

    @pytest.mark.asyncio
    async def test_a_promoted_entry_still_refuses_another_source_s_slotted_write(self) -> None:
        """The widening stays one-directional across promotion too.

        A promoted entry is ordinary trusted knowledge, and ordinary trusted knowledge does
        not accept a write claiming somebody else's slot. Without this, "a promoted entry
        behaves like a normal entry" would have been implemented as "a promoted entry accepts
        anything", which is the larger change nobody asked for.
        """
        found = await _find_entry_by_title_type(
            _Repo([_row("p::knowledge/changelog/reviewed", _MR, promoted=True)]),  # type: ignore[arg-type]
            "p", TitleAsk("Cap the convention payload", "changelog", "", "ticket:10622"),
        )
        assert found.fqn == ""
        assert found.blocked_by_source == f"work:{_MR}"

    @pytest.mark.asyncio
    async def test_a_slotted_writer_gains_nothing_from_the_widening(self) -> None:
        """The asymmetry is deliberate and one-directional.

        A write that DOES claim a slot still matches only its own. Widening that side too
        would let one machine source upsert over another's draft — the original defect,
        arriving through the door opened for the fix.
        """
        found = await _find_entry_by_title_type(
            _Repo([_row("p::knowledge/changelog/draft", _MR, provisional=True)]),  # type: ignore[arg-type]
            "p", TitleAsk("Cap the convention payload", "changelog", "", "ticket:999"),
        )
        assert found.fqn == ""
        assert found.blocked_by_source == f"work:{_MR}"

    @pytest.mark.asyncio
    async def test_the_same_write_reaches_an_unslotted_entry(self) -> None:
        """THE CONTROL, and it is what makes the test above a measurement rather than a
        statement that this function returns nothing.

        Same caller, same exact match, candidate carrying no slot: found. So the refusal
        above is about the SLOT, and the split between the two cases is real rather than an
        artefact of the fixture.
        """
        found = await _find_entry_by_title_type(
            _Repo([_row("p::knowledge/note/plain", None)]),  # type: ignore[arg-type]
            "p", TitleAsk("Cap the convention payload", "note", "", ""),
        )
        assert found.fqn == "p::knowledge/note/plain"
        assert found.blocked_by_source == ""

    @pytest.mark.asyncio
    async def test_a_writer_carrying_the_same_slot_does_reach_it(self) -> None:
        """The door exists — it is simply not one an agent can walk through.

        A caller declaring the draft's own work reference matches. Today the only such
        caller is the seed itself, and `create_knowledge` excludes it from promotion with
        `not provisional`, which is why the measured count of promoted MR drafts is 0 of 388.
        """
        found = await _find_entry_by_title_type(
            _Repo([_row("p::knowledge/changelog/draft", _MR)]),  # type: ignore[arg-type]
            "p", TitleAsk("Cap the convention payload", "changelog", "", f"work:{_MR}"),
        )
        assert found.fqn == "p::knowledge/changelog/draft"
        assert found.blocked_by_source == ""

    @pytest.mark.asyncio
    async def test_a_ticket_slot_refuses_the_same_way_when_the_entry_is_trusted(self) -> None:
        """The guard is not about merge requests: a distilled ticket note is slotted too, by
        its `ticket_id=` tag. Pinned so a reader does not conclude the rule is a quirk of the
        seed rather than a property of every slotted entry — and so the refusal survives on
        the vocabulary that carries no `work_ref` at all."""
        found = await _find_entry_by_title_type(
            _Repo([_row("p::knowledge/note/t", None, ["ticket_id=123"])]),  # type: ignore[arg-type]
            "p", TitleAsk("Ticket #123: x", "note", "", ""),
        )
        assert found.fqn == ""
        assert found.blocked_by_source == "ticket:123"

    @pytest.mark.asyncio
    async def test_a_provisional_ticket_note_yields_like_any_other_draft(self) -> None:
        """The pair to the test above: the rule is about PROVISIONALITY, not about which
        vocabulary named the slot. Without this the widening could have been written for
        `work:` only and read as complete."""
        found = await _find_entry_by_title_type(
            _Repo([_row("p::knowledge/note/t", None, ["ticket_id=123"], provisional=True)]),  # type: ignore[arg-type]
            "p", TitleAsk("Ticket #123: x", "note", "", ""),
        )
        assert found.fqn == "p::knowledge/note/t"
        assert found.blocked_by_source == ""


class TestPromotionItselfIsSound:
    """The other half, and it matters: what is broken is REACHING promotion, not promotion.

    Without these a reader could conclude the whole mechanism is defective and go rewrite
    `_promote_if_provisional`, which does exactly what it says the moment a candidate is
    handed to it. The defect is one function earlier.
    """

    class _Repo:
        """Rows shaped as the promote lookup RETURNs them, plus a record of what was written."""

        def __init__(self, rows: list[dict[str, Any]]) -> None:
            self.rows = rows
            self.writes: list[dict[str, Any]] = []

        async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:
            if "REMOVE k.provisional_until" in cypher:
                self.writes.append(params)
                return []
            return self.rows

    @pytest.mark.asyncio
    async def test_a_reached_draft_is_promoted_and_records_the_body_it_grew_from(self) -> None:
        repo = self._Repo([{"until": "2026-08-29T00:00:00+00:00", "content_hash": "abc"}])
        assert await _promote_if_provisional(repo, "p::knowledge/changelog/draft")  # type: ignore[arg-type]
        assert len(repo.writes) == 1
        assert repo.writes[0]["promoted_from_hash"] == "abc"

    @pytest.mark.asyncio
    async def test_an_entry_carrying_no_stamp_is_left_alone(self) -> None:
        """THE CONTROL. A version that stamped everything it was handed would pass the test
        above perfectly and quietly mark ordinary knowledge as promoted-from-a-draft — a
        false provenance, which is worse than a missing one."""
        repo = self._Repo([{"until": None, "content_hash": "abc"}])
        assert not await _promote_if_provisional(repo, "p::knowledge/note/plain")  # type: ignore[arg-type]
        assert repo.writes == []

    @pytest.mark.asyncio
    async def test_no_such_entry_writes_nothing(self) -> None:
        repo = self._Repo([])
        assert not await _promote_if_provisional(repo, "p::knowledge/note/missing")  # type: ignore[arg-type]
        assert repo.writes == []


def _row_keys_the_guard_reads() -> set[str]:
    """Every `row.get(...)` key `_find_entry_by_title_type` reads, from its AST.

    Derived from the CONSUMER rather than listed here: a list would be written by whoever
    extended the projection, so it agrees with them by construction. Both key SHAPES are
    resolved — `row.get("tags")` is an `ast.Constant`, `row.get(PROVISIONAL_UNTIL)` is an
    `ast.Name`, and a literal-only walker would report one key fewer and look complete. That
    blind spot is documented across this repository; it is not hypothetical here, because the
    key AF-111 added is exactly the Name one.
    """
    # The reader's OWN module namespace: wherever `_find_entry_by_title_type` lives, the names it
    # reads resolve there, imported or defined.
    constants = {
        name: value
        for name, value in _find_entry_by_title_type.__globals__.items()
        if isinstance(value, str) and name.isupper()
    }
    found: set[str] = set()
    for node in ast.walk(ast.parse(inspect.getsource(_find_entry_by_title_type))):
        if not (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "get"
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "row"
            and node.args
        ):
            continue
        arg = node.args[0]
        if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
            found.add(arg.value)
        elif isinstance(arg, ast.Name) and arg.id in constants:
            found.add(constants[arg.id])
    return found


class TestTheProjectionAsksForWhatTheGuardReads:
    """THE HOP, and the mutation pass proved it was missing.

    Every test above hands the guard a row built by hand, so none of them can see the query.
    Deleting `provisional_until` from `_FIND_BY_TITLE_TYPE_CYPHER` left all ten GREEN while
    the live guard would read `None` for every candidate and silently refuse every draft —
    the owner's decision implemented, shipped, and inert.

    Neo4j returns nothing for a property a query did not ask for, and `row.get` answers
    `None` for a key that is not there. There is no error anywhere on that path.
    """

    def test_the_query_projects_every_key_the_guard_reads(self) -> None:
        keys = _row_keys_the_guard_reads()
        assert keys, (
            "no `row.get(...)` found in the guard — either it stopped reading rows, or this "
            "derivation is blind and every assertion above is unanchored"
        )
        cypher = knowledge_rows._FIND_BY_TITLE_TYPE_CYPHER
        missing = sorted(k for k in keys if f"AS {k}" not in cypher)
        assert not missing, (
            f"the guard reads {sorted(keys)} off each candidate row and the query never "
            f"projects {missing}. Neo4j returns nothing for an unasked property and "
            f"`row.get` answers None, so the guard would refuse every draft in silence."
        )

    def test_the_derivation_sees_the_name_key_and_not_only_literals(self) -> None:
        """The control on the instrument itself.

        `provisional_until` reaches the guard as a module constant, not a string literal. If
        this assertion ever fails, the walker above has quietly become literal-only and the
        gate is passing on a smaller key set than the guard actually reads.
        """
        assert PROVISIONAL_UNTIL in _row_keys_the_guard_reads()
        assert "tags" in _row_keys_the_guard_reads(), "and the literal keys too"
