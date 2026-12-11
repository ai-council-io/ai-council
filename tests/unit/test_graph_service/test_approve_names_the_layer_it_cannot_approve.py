"""AF-377 — "Entry is not a draft" is true, useless, and points at the wrong axis.

Found by session `c0` while enumerating promotion surfaces for AF-111. Two mechanisms share
the word "review" and are unrelated:

    draft mode          `is_draft` + `draft_owner_id` — a PERSON hid their own entry
    provisional layer   `provisional_until` — a MACHINE wrote it and nobody has checked it

`approve_knowledge` implements the first. Its projection asked for `is_draft` and
`draft_owner_id` and nothing else, so it could not tell a provisional entry from ordinary
trusted knowledge: both were answered `Entry is not a draft`.

WHO MEETS THIS. The UI renders `unreviewed` / `unreviewed · expired` on exactly these
entries and offers no action (`grep 'promote' ui/src` -> 0, measured by `c0`), so the person
most likely to reach for approve is looking at a badge that says the entry is unreviewed.
They get an error about a different axis, with no cause and no next step — the shape the
"carry the cause into the user-visible failure record" MUST forbids in as many words.

AND THE NEXT STEP IS NOT THE SAME FOR EVERY PROVISIONAL ENTRY, which is why one sentence
would have been a second lie. An UNSLOTTED draft is promoted by storing your own version
over it (AM-6.2, measured sound). A SLOTTED one cannot be reached that way at all — the
source-key guard refuses the title match (AF-111) — so telling its reader to "just write over
it" would send them at a door that does not open.
"""
from __future__ import annotations

import ast
import inspect
import json
from typing import Any

import pytest
from graph_service.domain import provisional
from graph_service.domain.knowledge import draft_entries as knowledge_draft_entries
from graph_service.domain.knowledge.draft_entries import _not_a_draft_reason

_MR = "https://forge.example/group/repo/-/merge_requests/9"


def _row(**over: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "is_draft": None,
        "draft_owner_id": None,
        "provisional_until": None,
        "tags": json.dumps([]),
        "work_ref": None,
    }
    base.update(over)
    return base


class TestOrdinaryKnowledge:
    def test_a_trusted_entry_keeps_the_short_true_answer(self) -> None:
        """THE CONTROL, and it is the reason the fix is not "always say more".

        Most entries really are neither drafts nor provisional. Explaining the provisional
        layer to their reader would be a wrong explanation delivered confidently — the same
        failure this fix removes, pointing the other way.
        """
        assert _not_a_draft_reason(_row()) == "Entry is not a draft"


class TestAProvisionalEntry:
    def test_it_says_which_mechanism_it_actually_is(self) -> None:
        """Dies on: the pre-AF-377 message, which named the axis the entry is not on."""
        reason = _not_a_draft_reason(_row(provisional_until="2026-08-29T00:00:00+00:00"))
        assert "provisional" in reason.lower()
        assert reason != "Entry is not a draft"

    def test_every_draft_is_given_the_road_that_works_on_its_own_fqn(self) -> None:
        """CHANGED DELIBERATELY, 2026-08-27, when AF-111 was settled by the owner.

        This used to assert that an unslotted draft is told `store_knowledge`. That road
        still works and is still mentioned below — but it was never the road that could
        reach the 389 machine drafts, because their titles are commit subjects no agent
        writes. The road that reaches them is a full-body write on the entry's own FQN
        carrying the hash the writer just read, so THAT is what every draft is told first.

        Dies on: a message that names no way to promote, or one that omits the hash — which
        would send the reader to a write that lands and silently leaves the stamp on.
        """
        reason = _not_a_draft_reason(_row(provisional_until="2026-08-29T00:00:00+00:00"))
        assert "update_knowledge" in reason
        assert "expected_content_hash" in reason

    def test_the_unslotted_draft_keeps_its_second_road(self) -> None:
        """Two roads exist and the cheaper one must not be lost in the rewrite: an unslotted
        draft is still promoted by storing your own version under the same title and type."""
        reason = _not_a_draft_reason(_row(provisional_until="2026-08-29T00:00:00+00:00"))
        assert "exact title and type" in reason

    def test_a_slotted_draft_is_no_longer_told_a_door_is_shut_that_now_opens(self) -> None:
        """THE CHANGED CHARACTERISATION, and it is the point of this file.

        Until AF-111 was settled this message ended "no surface promotes it" for a slotted
        draft — TRUE then, and false the moment the guard yielded. A message naming a door
        that has since opened is worse than one naming none, because a reader who believes it
        stops looking; that is the same defect this file was written to close, pointing the
        other way.

        The slot is still NAMED. The write overwrites text another unit of work produced, and
        that is the writer's to know before doing it — the fact stayed, the verdict changed.
        """
        reason = _not_a_draft_reason(
            _row(provisional_until="2026-08-29T00:00:00+00:00", work_ref=_MR),
        )
        assert "no surface" not in reason.lower(), "the door opened; the sentence must go"
        assert _MR in reason, "the slot is still the fact the reader cannot otherwise see"
        assert "update_knowledge" in reason

    def test_a_ticket_slot_counts_as_a_slot_too(self) -> None:
        """The slot is read through `source_keys`, the same function the guard itself uses,
        so the two cannot drift into disagreeing about what "slotted" means. A distilled
        ticket note is slotted by its tag, with no work reference at all."""
        reason = _not_a_draft_reason(
            _row(
                provisional_until="2026-08-29T00:00:00+00:00",
                tags=json.dumps(["ticket_id=123"]),
            ),
        )
        assert "ticket:123" in reason

    def test_an_expired_stamp_is_still_a_provisional_entry(self) -> None:
        """The delivery filter tests the stamp's PRESENCE, not its expiry, so an entry whose
        date has passed is exactly as withheld as a fresh one. A message keyed on "is it
        still in date" would go silent precisely on the oldest, most stranded drafts."""
        reason = _not_a_draft_reason(_row(provisional_until="2020-01-01T00:00:00+00:00"))
        assert "provisional" in reason.lower()


def _module_string_constants() -> dict[str, str]:
    """Every string name visible in the module, so a NAME-keyed read resolves.

    Read off the module's NAMESPACE rather than its source. The first version walked the
    AST for `NAME = "literal"` and found nothing: `PROVISIONAL_UNTIL` is IMPORTED from
    `provisional.py`, so no assignment for it exists in this file. A source walk would have
    silently returned one key fewer — the same shape as the blind spot it was written to
    cover, one level up.
    """
    # The reader's OWN module namespace, so the function may live in any module of the package.
    names = _not_a_draft_reason.__globals__
    return {n: v for n, v in names.items() if isinstance(v, str) and not n.startswith("__")}


def _keys_the_message_reads() -> set[str]:
    """Every row key `_not_a_draft_reason` reads, DERIVED from it rather than restated."""
    constants = _module_string_constants()
    found: set[str] = set()
    for node in ast.walk(ast.parse(inspect.getsource(_not_a_draft_reason))):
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
            # `row.get(PROVISIONAL_UNTIL)` is an ast.Name. A walker collecting only literals
            # would report one key fewer and look complete — the documented blind spot of
            # every literal-key sweep in this repository.
            found.add(constants[arg.id])
    return found


class TestTheProjectionAsksForWhatTheMessageReads:
    """The HOP, and without it every test above passes over a query that fetches nothing.

    The tests above hand `_not_a_draft_reason` a row built by hand, so they cannot see the
    query. A projection that stopped asking for `provisional_until` would leave them green
    and put the old useless sentence back in front of every reader — this repository's own
    "a field the producer returns must be declared at every hop", arriving from the
    consumer's side. So the expectation is DERIVED from the helper, never restated.
    """

    def test_the_walker_found_something_to_check(self) -> None:
        """Anti-vacuity: an empty set makes the test below assert nothing, and it would read
        exactly like a passing check."""
        keys = _keys_the_message_reads()
        assert len(keys) >= 3, f"expected several row keys, found {keys}"
        assert provisional.PROVISIONAL_UNTIL in keys, "the NAME-keyed read was not resolved"

    @pytest.mark.asyncio
    async def test_the_query_names_every_key_the_message_reads(self) -> None:
        seen: list[str] = []

        class _Repo:
            async def query(self, cypher: str, **_k: Any) -> list[dict[str, Any]]:
                seen.append(cypher)
                return []

        await knowledge_draft_entries.approve_knowledge(_Repo(), "p", "p::knowledge/note/x")  # type: ignore[arg-type]
        assert seen, "approve_knowledge asked the graph nothing"
        missing = sorted(k for k in _keys_the_message_reads() if k not in seen[0])
        assert not missing, (
            "the refusal reads these row keys and the query does not return them, so they "
            f"arrive as None and the message silently degrades: {missing}"
        )
