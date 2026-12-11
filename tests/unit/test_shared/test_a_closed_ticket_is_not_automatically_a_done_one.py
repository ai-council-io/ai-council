"""What a tracker's status MEANS is a per-installation fact, and the tracker answers half of it.

## The gap

Redmine reports one bit about a status: `is_closed`. A REJECTED ticket is closed, a ticket
waiting for the customer to accept it is open, and both read as their opposite through that bit
— so a distilled note records a feature that was never built, or reports as pending work that
shipped a month ago. The status NAMES that would tell them apart ("Отклонён", "На приёмке")
belong to the installation, not to the product: one customer's "Feedback" is another's
"Awaiting acceptance".

So the mapping is per source, the operator owns it, and the tracker's own bit is the DEFAULT
rather than the answer.

## Why the verdict carries who decided it

"Done, because the operator said status 12 means done" and "done, because the tracker says the
status is closed" are different claims, and the second is a guess dressed as a fact for exactly
the two statuses above. The prompt shows which one it got, so the agent can weigh it — and a
ticket whose status id the tracker never reported gets NO verdict at all rather than "open",
which is what `is_closed=False` would have said for a row that was simply never measured.
"""

from __future__ import annotations

import pytest
from ai_council_shared.ticket_lifecycle import (
    LIFECYCLE_STATES,
    classify_ticket_lifecycle,
    parse_status_mapping,
)

#: "12 is Rejected, 5 is Closed(done), 9 is waiting for acceptance" — the shape an
#: operator's edit produces. Keys are ids, not names: a rename in Redmine must not
#: silently unmap a status the operator already classified.
_MAPPING = {"12": "rejected", "5": "done", "9": "awaiting_acceptance"}


class TestWhatTheOperatorDecided:
    def test_a_mapped_status_answers_with_the_mapping(self) -> None:
        got = classify_ticket_lifecycle(status_id=12, is_closed=True, mapping=_MAPPING)

        assert got.state == "rejected"
        assert got.decided_by == "mapping"

    def test_the_mapping_can_contradict_the_tracker_in_both_directions(self) -> None:
        """The founding case, and the reason the mapping outranks `is_closed` rather than
        refining it: a rejected ticket IS closed, and a ticket on acceptance is NOT."""
        rejected = classify_ticket_lifecycle(status_id=12, is_closed=True, mapping=_MAPPING)
        accepting = classify_ticket_lifecycle(status_id=9, is_closed=False, mapping=_MAPPING)

        assert (rejected.state, accepting.state) == ("rejected", "awaiting_acceptance")

    def test_an_unmapped_status_falls_back_to_the_tracker_and_says_so(self) -> None:
        """A partial mapping is the normal state — an operator classifies the statuses that
        matter and leaves the rest. The rest must still get an answer, marked as a guess."""
        done = classify_ticket_lifecycle(status_id=77, is_closed=True, mapping=_MAPPING)
        open_ = classify_ticket_lifecycle(status_id=78, is_closed=False, mapping=_MAPPING)

        assert (done.state, done.decided_by) == ("done", "tracker")
        assert (open_.state, open_.decided_by) == ("open", "tracker")

    def test_no_mapping_at_all_is_the_tracker_alone(self) -> None:
        """Every source starts here, and nothing about it may change."""
        for mapping in (None, {}):
            got = classify_ticket_lifecycle(status_id=5, is_closed=True, mapping=mapping)

            assert (got.state, got.decided_by) == ("done", "tracker")


class TestWhatNobodyCanDecide:
    def test_a_ticket_whose_status_id_never_arrived_gets_no_verdict(self) -> None:
        """`is_closed` defaults to False, so a ticket projected before the tracker's own
        classification existed would read "open" — an unmeasured row presented as a fact.
        A missing id is an absence, and it is rendered as one.
        """
        got = classify_ticket_lifecycle(status_id=0, is_closed=False, mapping=_MAPPING)

        assert got.state == ""
        assert got.decided_by == "unknown"

    def test_an_unusable_entry_in_a_stored_mapping_does_not_decide_anything(self) -> None:
        """A row written by an older version, or by hand. Reading it as a lifecycle would
        put an arbitrary string in front of the agent; the tracker answers instead."""
        got = classify_ticket_lifecycle(
            status_id=3, is_closed=True, mapping={"3": "finished-ish"},
        )

        assert (got.state, got.decided_by) == ("done", "tracker")


class TestWhenTheTrackerSaysHowItEnded:
    """ADR-173. GitHub closes an issue as completed, not planned or duplicate — the tracker's
    own statement, which the closed bit cannot carry."""

    def test_closed_as_not_planned_is_rejected_on_the_trackers_word(self) -> None:
        got = classify_ticket_lifecycle(
            status_id=3, is_closed=True, mapping={}, tracker_lifecycle="rejected",
        )

        assert (got.state, got.decided_by) == ("rejected", "tracker_reason")

    def test_the_installations_mapping_still_has_the_last_word(self) -> None:
        got = classify_ticket_lifecycle(
            status_id=3, is_closed=True, mapping={"3": "done"}, tracker_lifecycle="rejected",
        )

        assert (got.state, got.decided_by) == ("done", "mapping")

    def test_a_tracker_that_says_nothing_more_leaves_the_bit_to_answer(self) -> None:
        """Control: an issue closed with no reason given — the bit, marked as the bit."""
        got = classify_ticket_lifecycle(
            status_id=5, is_closed=True, mapping={}, tracker_lifecycle="",
        )

        assert (got.state, got.decided_by) == ("done", "tracker")

    def test_a_word_outside_the_vocabulary_decides_nothing(self) -> None:
        got = classify_ticket_lifecycle(
            status_id=5, is_closed=True, mapping={}, tracker_lifecycle="wontfix",
        )

        assert (got.state, got.decided_by) == ("done", "tracker")

    def test_no_status_id_is_still_no_verdict(self) -> None:
        got = classify_ticket_lifecycle(
            status_id=0, is_closed=True, mapping={}, tracker_lifecycle="rejected",
        )

        assert (got.state, got.decided_by) == ("", "unknown")


class TestWhatMayBeStored:
    def test_a_well_formed_mapping_survives_whole(self) -> None:
        mapping, rejected = parse_status_mapping(_MAPPING)

        assert mapping == _MAPPING
        assert rejected == []

    def test_an_id_that_is_not_a_number_is_rejected_by_name(self) -> None:
        """The write hop refuses rather than dropping: a rule that silently governs nothing
        is the failure this whole block exists to stop."""
        _, rejected = parse_status_mapping({"Closed": "done"})

        assert len(rejected) == 1
        assert "Closed" in rejected[0]

    def test_a_state_outside_the_vocabulary_is_rejected_by_name(self) -> None:
        _, rejected = parse_status_mapping({"5": "finished"})

        assert len(rejected) == 1
        assert "finished" in rejected[0]
        assert "done" in rejected[0], "the refusal names what it would have accepted"

    def test_an_integer_key_is_read_as_the_id_it_is(self) -> None:
        """JSON gives strings, a Python caller gives ints, and both mean status 5."""
        mapping, rejected = parse_status_mapping({5: "done"})

        assert mapping == {"5": "done"}
        assert rejected == []

    def test_nothing_is_a_valid_mapping(self) -> None:
        """Clearing the mapping is how an operator goes back to the tracker's own answer."""
        assert parse_status_mapping(None) == ({}, [])
        assert parse_status_mapping({}) == ({}, [])

    def test_something_that_is_not_a_mapping_at_all_is_rejected(self) -> None:
        _, rejected = parse_status_mapping(["5", "done"])

        assert len(rejected) == 1

    @pytest.mark.parametrize("state", LIFECYCLE_STATES)
    def test_every_state_in_the_vocabulary_is_accepted(self, state: str) -> None:
        """Derived from the vocabulary rather than listed: a state added later without a
        home in the parser would pass a hand-written list and fail here."""
        mapping, rejected = parse_status_mapping({"1": state})

        assert mapping == {"1": state}
        assert rejected == []
