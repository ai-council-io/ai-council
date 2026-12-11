"""A title is a key only inside one source (AF-147).

Two tickets, 10599 and 10622, both produced a note titled

    Ticket #10599: <the same title>

on the live base. ``upsert_by_title`` matches ``(project_id, type, title)``
exactly, so the second distillation overwrote the first ticket's note, the
orchestrator hung a second ``DISTILLED_FROM`` edge on the survivor, and the
reconcile sweep re-asserted that edge on every pass. One entry, two tickets, one
body — and the body that lost is not recoverable.

The requirement "use your own number" lived in the distillation prompt and nowhere
else. These are the two rules that replace it, and the reason they are two:

* :func:`source_key` decides WHETHER an upsert may land on an existing entry;
* :func:`align_source_title` decides WHAT the title says when the entry's prose and
  its structured tag disagree.

Every case below has a counterpart that must answer differently — an unslotted
entry that must keep behaving exactly as it did before slots existed, and a title
that already agrees and must not be rewritten.
"""

from __future__ import annotations

import pytest
from ai_council_shared.knowledge_source_key import (
    align_source_title,
    source_key,
    source_keys,
    ticket_id_from_tags,
    ticket_ids_from_tags,
    ticket_number_in_title,
)


class TestSourceKey:
    def test_a_ticket_tag_is_a_slot(self) -> None:
        assert source_key(["source=redmine", "ticket_id=10622"]) == "ticket:10622"

    def test_a_work_reference_wins_over_a_tag(self) -> None:
        """AM-11.3's slot is the explicit one: the entry named its unit of work."""
        assert source_key(["ticket_id=10622"], work_ref="mr/42") == "work:mr/42"

    def test_an_ordinary_note_declares_no_slot(self) -> None:
        """The control case, and the common one.

        Most knowledge is an agent writing about the code in front of it. Those
        entries must keep upserting by title exactly as they always have — a rule
        that changed their behaviour would be a regression dressed as a fix.
        """
        assert source_key(["architecture", "hooks"]) == ""
        assert source_key([]) == ""
        assert source_key(None) == ""

    def test_two_tickets_never_share_a_slot(self) -> None:
        assert source_key(["ticket_id=10599"]) != source_key(["ticket_id=10622"])


class TestTicketIdFromTags:
    def test_it_reads_the_tag_distillation_writes(self) -> None:
        assert ticket_id_from_tags(["source=redmine", "ticket_id=10599"]) == "10599"

    def test_whitespace_around_the_value_is_not_a_different_ticket(self) -> None:
        assert ticket_id_from_tags(["ticket_id= 10599 "]) == "10599"

    @pytest.mark.parametrize("tags", [[], ["source=redmine"], ["ticketing=10599"]])
    def test_absent_is_empty_not_a_guess(self, tags: list[str]) -> None:
        assert ticket_id_from_tags(tags) == ""


class TestTicketNumberInTitle:
    @pytest.mark.parametrize(("title", "expected"), [
        ("Ticket #10599: Дозаполнение", "10599"),
        ("Ticket  #10599 : spaced", "10599"),
        ("Ticket #ABC-7: a non-numeric tracker", "ABC-7"),
        ("Corefy field mapping", ""),
        ("", ""),
        # Not the shape: no colon, so nothing is claimed.
        ("Ticket #10599 without a colon", ""),
    ])
    def test_it_claims_only_the_documented_shape(
        self, title: str, expected: str,
    ) -> None:
        assert ticket_number_in_title(title) == expected


class TestAlignSourceTitle:
    def test_the_tag_corrects_the_prose(self) -> None:
        """The exact live defect: the title named another ticket."""
        title, fix = align_source_title(
            "Ticket #10599: Дозаполнение недостающих полей в Corefy",
            ["source=redmine", "ticket_id=10622"],
        )
        assert title.startswith("Ticket #10622:")
        assert "Дозаполнение недостающих полей в Corefy" in title, (
            "only the number is derived; the subject is the model's prose and is not "
            "this function's business"
        )
        assert "10599" in fix and "10622" in fix, (
            "a silent correction leaves the next distillation making the same mistake"
        )

    def test_a_title_that_already_agrees_is_untouched(self) -> None:
        """The control case: agreement must produce no fix and no rewrite."""
        original = "Ticket #10622: Corefy"
        title, fix = align_source_title(original, ["ticket_id=10622"])
        assert title == original
        assert fix == ""

    @pytest.mark.parametrize(("title", "tags"), [
        # Not ticket-shaped: this rule corrects a contradiction, it does not impose
        # a naming scheme on entries that never claimed one.
        ("Curator merge gate", ["ticket_id=10622"]),
        # No tag to derive from — nothing is knowable, so nothing is changed.
        ("Ticket #10599: Corefy", ["source=redmine"]),
        ("Ticket #10599: Corefy", []),
    ])
    def test_it_stays_out_of_what_it_cannot_know(
        self, title: str, tags: list[str],
    ) -> None:
        aligned, fix = align_source_title(title, tags)
        assert (aligned, fix) == (title, "")

    def test_a_multiline_subject_survives(self) -> None:
        """Titles are one line by convention, not by enforcement."""
        title, fix = align_source_title(
            "Ticket #1: first\nsecond", ["ticket_id=2"],
        )
        assert title == "Ticket #2: first\nsecond"
        assert fix


class TestAnEntryThatBelongsToSeveralTickets:
    """The shape the live base had and no fixture did (found 2026-08-20).

    `merge_knowledge` unions the tags of everything it absorbs, so an entry the curator
    assembled out of nine ticket notes carries nine `ticket_id` tags. Measured on the
    live base: 12 such entries, one carrying **62**.

    Reading "the ticket id" off the first match turns that into a confident wrong answer.
    It would have renamed `Ticket #10415: …` — an assembly of ~150 notes — to
    `Ticket #10025: …`, and it would have deleted 61 true `DISTILLED_FROM` edges off the
    entry carrying 62 of them. Both are the failure this whole block exists to stop,
    committed by the fix for it.
    """

    ASSEMBLY = ["source=redmine", "ticket_id=10415", "ticket_id=10025", "ticket_id=8791"]

    def test_every_id_is_readable(self) -> None:
        assert ticket_ids_from_tags(self.ASSEMBLY) == ("10415", "10025", "8791")

    def test_duplicates_collapse(self) -> None:
        assert ticket_ids_from_tags(["ticket_id=7", "ticket_id=7"]) == ("7",)

    def test_no_single_id_is_claimed(self) -> None:
        """"Which ticket is this note about" has no answer for an assembly."""
        assert ticket_id_from_tags(self.ASSEMBLY) == ""

    def test_the_writer_side_declares_no_slot(self) -> None:
        assert source_key(self.ASSEMBLY) == ""

    def test_the_candidate_side_occupies_all_of_them(self) -> None:
        """A later distillation of ANY absorbed ticket must still find the assembly."""
        occupied = source_keys(self.ASSEMBLY)

        assert occupied == {"ticket:10415", "ticket:10025", "ticket:8791"}
        assert source_key(["ticket_id=8791"]) in occupied

    def test_a_work_reference_travels_beside_the_tickets(self) -> None:
        assert source_keys(self.ASSEMBLY, work_ref="mr/42") >= {"work:mr/42"}

    def test_its_title_is_never_rewritten(self) -> None:
        """The control case for the corruption this nearly caused."""
        title = "Ticket #10415: Разбирательство с данными на проде"

        assert align_source_title(title, self.ASSEMBLY) == (title, "")

    def test_a_single_tagged_note_is_still_corrected(self) -> None:
        """…and the ordinary case keeps working, which is the point of the control."""
        fixed, fix = align_source_title("Ticket #1: subject", ["ticket_id=2"])

        assert fixed.startswith("Ticket #2:")
        assert fix
