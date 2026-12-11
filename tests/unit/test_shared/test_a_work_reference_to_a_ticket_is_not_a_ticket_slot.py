"""AF-160 — a knowledge entry may NAME a ticket without CLAIMING it.

Two vocabularies live on one `tags` list and they must never bleed into each other:

    ticket_id=<id>    THIS ENTRY IS THE TICKET'S NOTE. It is an upsert SLOT
                      (`knowledge_source_key.source_keys`), so a later distillation of
                      that ticket finds the entry and writes into it.
    ticket_ref=<id>   THE WORK THIS ENTRY RECORDS REFERENCED THE TICKET. A merge request
                      that says "closes #123" is not the ticket's note; it is a different
                      piece of work that happens to answer it.

Collapsing them is the conflation `:TOUCHED` was introduced to prevent one seam over
(`knowledge/decision/a11f5dbf`): "the author says this entry is about X" and "the work
touched X" are different claims. Here the cost of collapsing is concrete rather than
philosophical — a ticket's distillation would upsert INTO a merge request's draft and the
draft's body would be gone, which is the 10599/10622 loss this module was written for.

The separation holds because the PREFIX differs, so it is a property of the data and not
of anybody remembering it. This file measures it in BOTH directions: the ref claims no
slot, AND the id still does — an assertion about emptiness is worth nothing beside a
function that returns empty for everything.
"""
from __future__ import annotations

from ai_council_shared.knowledge_source_key import (
    TICKET_REF_TAG_PREFIX,
    align_source_title,
    source_keys,
    ticket_ids_from_tags,
    ticket_ref_tags,
    ticket_refs_from_tags,
)

_MR = "https://forge.example/group/repo/-/merge_requests/7"


class TestTheTwoVocabulariesDoNotBleed:
    def test_a_work_reference_claims_no_upsert_slot(self) -> None:
        """THE LOAD-BEARING ONE. Dies on: spelling a reference as `ticket_id=`.

        The entry's only slot stays the unit of work it actually came from, so a
        distillation of ticket 123 cannot find this draft and overwrite it.
        """
        assert source_keys(["ticket_ref=123", "ticket_ref=456"], _MR) == frozenset(
            {f"work:{_MR}"},
        )

    def test_a_ticket_id_tag_still_claims_one(self) -> None:
        """The opposed control, and it is what makes the test above mean anything.

        Without it a `source_keys` that had stopped reading tags at all would pass the
        emptiness assertion perfectly — and would read as MORE careful than the correct
        version, because it claims fewer slots.
        """
        assert source_keys(["ticket_id=123"], "") == frozenset({"ticket:123"})

    def test_a_ticket_id_tag_is_not_read_as_a_reference(self) -> None:
        """The other direction of the same wall: the ticket's own note is not a reference
        to itself, so it must not turn up as a second, independent witness beside it."""
        assert ticket_refs_from_tags(["ticket_id=123"]) == ()

    def test_a_reference_is_not_read_as_a_ticket_id(self) -> None:
        assert ticket_ids_from_tags(["ticket_ref=123"]) == ()

    def test_a_reference_does_not_rewrite_the_title(self) -> None:
        """`align_source_title` corrects a `Ticket #<id>` title against the entry's OWN
        ticket. A merge request that merely cites one has no such claim, so a draft
        titled after somebody else's ticket comes back untouched rather than renamed."""
        assert align_source_title("Ticket #999: x", ["ticket_ref=123"]) == (
            "Ticket #999: x",
            "",
        )

    def test_the_control_for_that_title_rule_still_fires(self) -> None:
        title, fix = align_source_title("Ticket #999: x", ["ticket_id=123"])
        assert title == "Ticket #123: x"
        assert fix


class TestReadingReferencesOffAnEntry:
    def test_every_reference_is_returned_in_order(self) -> None:
        """One merge request may answer several tickets and all of them are real —
        unlike `ticket_id_from_tags`, which goes empty on several because "which ticket
        is this note about" has no answer for an assembly. Here the question is "which
        tickets did this work touch", and several is the ordinary answer."""
        assert ticket_refs_from_tags(
            ["ticket_ref=10", "source=redmine", "ticket_ref=11"],
        ) == ("10", "11")

    def test_a_repeated_reference_is_returned_once(self) -> None:
        assert ticket_refs_from_tags(["ticket_ref=10", "ticket_ref=10"]) == ("10",)

    def test_an_empty_value_is_not_a_reference(self) -> None:
        """`ticket_ref=` with nothing after it would become the id `""`, which joins to
        every ticket and to none."""
        assert ticket_refs_from_tags(["ticket_ref=", "ticket_ref=  "]) == ()

    def test_no_tags_at_all_is_not_an_error(self) -> None:
        assert ticket_refs_from_tags(None) == ()
        assert ticket_refs_from_tags([]) == ()


class TestWritingReferencesOntoAnEntry:
    def test_the_writer_and_the_reader_are_inverses(self) -> None:
        """The producer builds tags, the reader takes them back off. Two spellings of one
        prefix would drift, and the drift would be silent in the direction of an entry
        written with references nothing can read."""
        assert ticket_refs_from_tags(ticket_ref_tags(["10", "11"])) == ("10", "11")

    def test_the_prefix_is_the_one_the_reader_looks_for(self) -> None:
        assert ticket_ref_tags(["10"]) == [f"{TICKET_REF_TAG_PREFIX}10"]

    def test_nothing_resolved_means_no_tags_rather_than_an_empty_one(self) -> None:
        """A merge request that cited no ticket, or whose citations answered to nothing in
        this project, carries no tag at all — the same rule the work-reference slot
        follows, and for the same reason: a blank tag is a shared slot."""
        assert ticket_ref_tags([]) == []
        assert ticket_ref_tags(["", "  "]) == []
