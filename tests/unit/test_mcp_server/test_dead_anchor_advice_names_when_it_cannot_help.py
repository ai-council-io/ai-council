"""A repair that prescribes an expensive action must say when that action does nothing.

`no_match` told every author to "run start_analysis if the entities should exist but the
graph is stale". Measured 2026-08-24 on this project: analysis reads a CLONE
(`<repository>/clones/<project_id>/<repo>`), so a file that exists on disk but is not
committed is absent from the snapshot. Verified by execution inside the live
parser-service, with a control — a committed file was PRESENT at the same root where two
uncommitted ones were ABSENT, which is what separates "the snapshot lacks it" from "I
looked in the wrong place".

For that author the advice is not merely unhelpful, it is the one action that cannot work:
a re-analysis re-reads the same clone, returns the same zero, and leaves them believing the
anchor now links. The repair therefore has to name the precondition that makes its own
advice inapplicable — the same duty `LexicalCoverage` carries when a cap narrows what it
checked, and `delivery_crossing` when a threshold report names the quantity it measured.

The assertions below are properties of the SET, not of one string: any verdict that names
an expensive action inherits the duty, including verdicts added after this file was written.
"""

from __future__ import annotations

import pytest
from mcp_server.tools.formatters import _ANCHOR_REPAIRS

#: Actions whose cost is a full pipeline run. Naming one to an author is a request for
#: minutes of their time, so it carries the duty to say when it is wasted.
EXPENSIVE_ACTIONS = ("start_analysis",)

#: Verdicts decided WITHOUT consulting the snapshot: a topic word matches too much whatever
#: the snapshot holds, and a malformed pattern can never match at all. Telling their authors
#: about committed history would be a true sentence in an irrelevant place.
SNAPSHOT_IRRELEVANT = ("topic_word", "invalid_pattern")


def _names_an_expensive_action(repair: str) -> bool:
    return any(action in repair for action in EXPENSIVE_ACTIONS)


class TestAdviceThatPrescribesADiagnosticInterpretsEveryOutcome:
    """Telling the reader to run a check is only half an instruction.

    The `no_match` repair sends the writer to `grep_code`, and that call has two outcomes with
    OPPOSITE fixes. The first version of this advice named one: "it is not in the analysed
    snapshot". Live counter-example, 2026-08-24, from this base's own write path — the anchor
    `AXIS_QUALIFIER_STATS` was reported dead while

        grep_code("AXIS_QUALIFIER_STATS")   ->  5 hits, two files
        search_code("AXIS_QUALIFIER_STATS") ->  0 entities

    so the token IS in the snapshot and the pattern is dead anyway: patterns match ENTITY
    names, and a module-level constant never appears in an FQN. A writer following the old
    advice ran the diagnostic, got hits, and was left with no next step — the advice had
    named two worlds where there are three.

    Derived from the MENTION rather than from a list of verdicts: any repair that names a
    diagnostic must interpret both of its answers, whichever repair that turns out to be.
    """

    @staticmethod
    def _prescribers() -> dict[str, str]:
        from mcp_server.tools.formatters import _ANCHOR_REPAIRS

        return {k: v for k, v in _ANCHOR_REPAIRS.items() if "grep_code" in v}

    def test_at_least_one_repair_prescribes_one(self) -> None:
        """Vacuity guard: with no prescriber the case below checks nothing."""
        assert self._prescribers(), "no repair mentions grep_code; this gate is empty"

    def test_both_outcomes_of_the_diagnostic_are_interpreted(self) -> None:
        for kind, text in self._prescribers().items():
            lowered = text.lower()
            assert "finds nothing" in lowered, (
                f"{kind} sends the reader to grep_code without saying what an empty "
                f"result means: {text}"
            )
            assert "finds it" in lowered, (
                f"{kind} sends the reader to grep_code and never says what a HIT means — "
                f"the outcome where the obvious fix does not apply: {text}"
            )

    def test_the_hit_case_names_why_a_present_token_still_cannot_bind(self) -> None:
        """A reader told "grep found it, and the anchor is still dead" needs the reason, or
        the only inference left is that the mechanism is broken."""
        for kind, text in self._prescribers().items():
            assert "entity" in text.lower(), (
                f"{kind} does not say that patterns match entity names, so the hit case "
                f"reads as an unexplained failure: {text}"
            )
            assert any(w in text.lower() for w in ("constant", "variable", "literal")), (
                f"{kind} names no example of a token that is never an entity: {text}"
            )

class TestAdviceThatCostsTimeSaysWhenItIsWasted:
    def test_at_least_one_repair_still_names_an_expensive_action(self) -> None:
        """Guards the guard: if nothing names one, every assertion below passes vacuously."""
        assert [v for v, r in _ANCHOR_REPAIRS.items() if _names_an_expensive_action(r)]

    @pytest.mark.parametrize(("verdict", "repair"), sorted(_ANCHOR_REPAIRS.items()))
    def test_an_expensive_action_comes_with_the_case_it_cannot_fix(
        self, verdict: str, repair: str
    ) -> None:
        if not _names_an_expensive_action(repair):
            return
        assert "uncommitted" in repair, (
            f"{verdict!r} sends the author to a full analysis run without saying that an "
            f"uncommitted file cannot be added by one: {repair!r}"
        )

    def test_no_match_still_puts_the_ordinary_cause_first(self) -> None:
        """A typo is commoner than an uncommitted file; the rarer cause must not bury it."""
        repair = _ANCHOR_REPAIRS["no_match"].lower()
        assert repair.index("path or name") < repair.index("snapshot")

    def test_no_match_names_a_check_that_separates_the_two_causes(self) -> None:
        assert "grep_code" in _ANCHOR_REPAIRS["no_match"]

    @pytest.mark.parametrize("verdict", SNAPSHOT_IRRELEVANT)
    def test_a_verdict_decided_without_the_snapshot_does_not_mention_it(
        self, verdict: str
    ) -> None:
        assert "uncommitted" not in _ANCHOR_REPAIRS[verdict]

    def test_a_repair_that_denies_the_cure_names_where_the_cure_works(self) -> None:
        """0d's symmetric case: the fix for one population must not mislead the other.

        `provider='local'` projects are analysed from the working tree, where a missing file
        IS staleness and a re-analysis IS the fix. Measured 2026-08-24 on this install: 25
        projects analysed from a clone, 0 from a local path, 3 never given a path at all — so
        nobody is misled today. The guard is hygiene of the claim, not a rescue: the codebase
        still supports the mode, and an unconditional sentence about it would be false the day
        someone registers one.
        """
        for verdict, repair in sorted(_ANCHOR_REPAIRS.items()):
            if "start_analysis" not in repair or "will not" not in repair:
                continue
            assert "local path" in repair, (
                f"{verdict!r} tells every reader a re-analysis cannot help, without naming the "
                f"mode where it is exactly the fix: {repair!r}"
            )
