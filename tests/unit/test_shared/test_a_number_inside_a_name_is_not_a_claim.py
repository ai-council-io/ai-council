"""`correction_placement` stops reading roadmap identifiers as retracted claims (AF-327).

## The false alarm

Session a4 lifted a blocker and titled the entry

    [BLOCKER LIFTED 2026-08-24] AM-11.2 stops one line short: the proto could not carry `provisional`

and was told the title "still asserts 11.2, which this correction takes back". It asserts nothing
of the sort: `11.2` names the roadmap item, the withdrawn claim was about the proto.

Worse than a one-off: an identifier is stable BY NATURE. It stands in the old title and the new
one alike, so the `still_standing` filter — "the number survived the edit, it was not introduced
by it" — can never remove it. For an entry named after a roadmap item, every correction that
mentions that item fires, every time, forever.

The reach was measured, not guessed: `AM-11.2`, `ADR-063`, `AF-158`, `AM-9.2`, `AM-1.6.c-4`,
`T-WD-001`, `ADR-081` — nearly every roadmap item, ADR and tracker entry here, because three
digits is the ordinary width.

## Why the rows below and not others

Two discriminators were proposed across three sessions and **both died on a measured input**;
each survivor is in the table because it kills something:

    v1.2.3     match starts at `2.3`, after a DOT — no `<letters>-` prefix, still a name
    AM_11.2    silent already: `_` is a word character, so `\\b` never opens before the digit
    1,234      a comma INSIDE a number — a name-looking separator that is not one
    AF-51      silent for a different reason (below the length threshold), so it must not be
               read as evidence that names are excluded

The last row is the one worth keeping: two cases that agree on the answer for different reasons
look like confirmation and are not.
"""

from __future__ import annotations

import pytest
from ai_council_shared.correction_placement import _title_tokens_the_edit_rewrote

#: a4's real title, and the correction that mentions the item by name.
_TITLE = "[BLOCKER LIFTED 2026-08-24] AM-11.2 stops one line short: the proto could not carry it"
_EDIT = "Correction: AM-11.2 is not blocked — the proto now carries `provisional`."


class TestAnIdentifierIsNotAWithdrawnClaim:
    def test_the_live_false_alarm_is_gone(self) -> None:
        assert _title_tokens_the_edit_rewrote(_TITLE, _EDIT) == (), (
            "`11.2` is the roadmap item's name; the entry advertises itself by it and takes "
            "nothing back by repeating it"
        )

    @pytest.mark.parametrize(
        "identifier",
        ["AM-11.2", "ADR-063", "AF-158", "AM-9.2", "AM-1.6.c-4", "T-WD-001", "ADR-081",
         "v1.2.3"],
    )
    def test_no_identifier_shape_in_this_repository_is_read_as_a_claim(
        self, identifier: str,
    ) -> None:
        title = f"{identifier} does the thing"
        edit = f"Correction: {identifier} does something else."
        assert _title_tokens_the_edit_rewrote(title, edit) == (), (
            f"{identifier} is a name; flagging it would fire on every correction that mentions "
            f"the item the entry is named after"
        )


class TestAMeasurementIsStillAClaim:
    """The controls. Without them, a rule that silenced everything would pass the tests above."""

    @pytest.mark.parametrize("number", ["326", "15.3 %", "1,234", "410"])
    def test_a_bare_number_in_the_title_is_still_flagged(self, number: str) -> None:
        title = f"The ratio was {number} before the fix"
        edit = f"Correction: it is not {number}, the real figure is different."
        assert _title_tokens_the_edit_rewrote(title, edit), (
            f"{number} is a measurement the title asserts and the correction withdraws — "
            f"exactly the case this mechanism exists for"
        )

    def test_a_number_the_edit_introduced_is_not_a_withdrawal(self) -> None:
        """The pre-existing guard must survive: a NEW number is the replacement, not the claim."""
        assert _title_tokens_the_edit_rewrote(
            "The ratio is 527 now", "Correction: it is 527, up from 247.", "The ratio is 247 now",
        ) == ()

    def test_a_short_identifier_is_silent_for_its_own_reason(self) -> None:
        """`AF-51` never matched the token rule at all — agreement here is not evidence."""
        assert _title_tokens_the_edit_rewrote(
            "AF-51 is open", "Correction: AF-51 is closed.",
        ) == ()
