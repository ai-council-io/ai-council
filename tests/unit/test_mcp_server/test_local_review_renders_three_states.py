"""The local-review surface renders three states, and only one of them can say "clean".

`GetReviewStateResponse` carries the distinction in field PRESENCE, not in a flag:

    reviewed        coverage PRESENT, reason empty       "reviewed, nothing raised"
    never reviewed  coverage ABSENT,  reason empty       "nobody looked"
    unavailable     coverage ABSENT,  reason NON-empty   "could not find out"

The fourth combination is unspellable on the producing side. This file is the reader's
half of that guarantee: the renderer must not put the three back together.

**The failure this guards is specific and it is mine.** An empty `findings` list is what a
clean review looks like. It is ALSO what an unreviewed line looks like, and what a failed
read looks like, because in all three cases there are no findings to print. A renderer that
keys on `findings` alone reports "nothing raised" for a line nobody has ever reviewed — the
strongest claim the service makes, manufactured out of silence.

Every fixture here is built from the REAL generated message rather than a hand-made
stand-in, so a field that stopped existing fails at construction rather than being invented
by the test.
"""

from __future__ import annotations

import pytest
from ai_council_proto.ai_council.review.v1 import (
    Coverage,
    GetReviewStateResponse,
    GroupingCounts,
    PlacementCounts,
    ReviewFinding,
    Severity,
)
from mcp_server.tools.local_review import render_review_state


def _reviewed(
    *,
    findings: list[ReviewFinding] | None = None,
    selected: int = 4,
    rate: float | None = 1.0,
) -> GetReviewStateResponse:
    """A line that WAS reviewed: coverage present, reason empty."""
    return GetReviewStateResponse(
        coverage=Coverage(selected=selected, rate=rate),
        findings=findings or [],
        grouping=GroupingCounts(),
        placement=PlacementCounts(),
        unavailable_reason="",
    )


def _never_reviewed() -> GetReviewStateResponse:
    """Nobody has run a review here: coverage ABSENT, reason empty."""
    return GetReviewStateResponse(unavailable_reason="")


def _unavailable(reason: str) -> GetReviewStateResponse:
    """The state could not be read: coverage ABSENT, reason non-empty."""
    return GetReviewStateResponse(unavailable_reason=reason)


class TestTheThreeStatesAreDistinguishable:
    def test_reviewed_with_no_findings_says_reviewed_and_clean(self) -> None:
        out = render_review_state(_reviewed())
        assert "nothing raised" in out.lower()

    def test_never_reviewed_says_nobody_looked_and_never_clean(self) -> None:
        out = render_review_state(_never_reviewed()).lower()
        assert "no review" in out or "nobody" in out, out
        assert "nothing raised" not in out, (
            "an unreviewed line rendered as a clean review — the strongest claim this "
            "service makes, manufactured out of an empty findings list"
        )

    def test_unavailable_says_so_and_carries_the_reason(self) -> None:
        out = render_review_state(_unavailable("neo4j refused the read"))
        assert "neo4j refused the read" in out, (
            "the cause was dropped; a reader cannot tell an unreadable line from a "
            "healthy one without it"
        )
        assert "nothing raised" not in out.lower()

    def test_the_three_renderings_are_pairwise_different(self) -> None:
        """Not merely 'each contains the right words' — no two collapse onto one text."""
        rendered = {
            render_review_state(_reviewed()),
            render_review_state(_never_reviewed()),
            render_review_state(_unavailable("boom")),
        }
        assert len(rendered) == 3


class TestOnlyOneStateCanSayClean:
    @pytest.mark.parametrize(
        ("label", "response"),
        [
            ("never reviewed", _never_reviewed()),
            ("unavailable", _unavailable("reader raised")),
        ],
        ids=["never-reviewed", "unavailable"],
    )
    def test_an_empty_findings_list_is_not_enough_to_claim_clean(
        self, label: str, response: GetReviewStateResponse,
    ) -> None:
        """All three carry zero findings. Only the reviewed one may say so.

        This is the discriminating input: a renderer keyed on `len(findings) == 0`
        passes every other test in this file and fails all of these.
        """
        assert not response.findings, "fixture must carry zero findings to discriminate"
        out = render_review_state(response).lower()
        assert "nothing raised" not in out, f"{label} rendered as a clean review"
        # Deliberately NOT `"clean" not in out`: both renderings mention the word in
        # order to DENY it ("says nothing about whether the line is clean"). The
        # property is the claim, not the vocabulary, and a word-level assertion would
        # push the fix toward removing the denial — the opposite of what is wanted.
        assert "reviewed, and nothing" not in out, f"{label} claimed a clean review"


class TestCoverageWithoutARateRendersADash:
    """`Coverage.rate` is `optional double`; absent is not zero.

    A review that covered nothing measurable must not print `0%` — that reads as
    "measured, and it was zero", which is the opposite of "there was nothing to divide
    by".
    """

    def test_absent_rate_is_a_dash_not_a_percentage(self) -> None:
        out = render_review_state(_reviewed(rate=None, selected=0))
        assert "—" in out, out
        assert "0%" not in out and "0.0%" not in out, out

    def test_a_genuine_zero_rate_still_prints_as_a_number(self) -> None:
        """The control. A fix that turned absent into a dash AND a real 0.0 into a dash
        would have traded one collapse for another.
        """
        out = render_review_state(_reviewed(rate=0.0, selected=4))
        assert "0" in out
        assert out.count("—") == 0 or "0%" in out


class TestFindingsAreRenderedWhenPresent:
    def test_a_finding_reaches_the_reader_with_its_judgement(self) -> None:
        out = render_review_state(
            _reviewed(
                findings=[
                    ReviewFinding(
                        rule="db-access-outside-repository",
                        judgement="three modules reach the database directly",
                        severity=Severity.HIGH,
                    ),
                ],
            ),
        )
        assert "three modules reach the database directly" in out
        assert "nothing raised" not in out.lower()

    def test_the_agent_reader_gets_what_the_human_reader_gets(self) -> None:
        """The four fields the model says ABOUT a judgement reach this surface.

        `severity`, `category`, `suggestion` and `reasoning` survive
        RawFinding -> ReviewFinding -> proto and are rendered for the HUMAN
        reader by the gateway. This renderer showed the rule and the judgement
        and dropped all four, so an agent asking for a review of its own change
        was told WHAT is wrong and never how bad, of what kind, or what to do
        instead — the useful half.
        """
        out = render_review_state(
            _reviewed(
                findings=[
                    ReviewFinding(
                        rule="db-access-outside-repository",
                        judgement="three modules reach the database directly",
                        severity=Severity.HIGH,
                        category="architecture",
                        suggestion="route them through the repository",
                        reasoning="the repository is the only place the schema is known",
                    ),
                ],
            ),
        )

        assert "high" in out, "the grade must reach the agent"
        assert "architecture" in out
        assert "route them through the repository" in out
        assert "the repository is the only place the schema is known" in out

    def test_the_reviewer_s_title_names_the_finding_and_the_judgement_follows(
        self,
    ) -> None:
        """The title (ADR-160) is what a reader scans for; the judgement is the substance
        and must still arrive whole beneath it."""
        out = render_review_state(
            _reviewed(
                findings=[
                    ReviewFinding(
                        rule="db-access-outside-repository",
                        title="Handlers query the database directly",
                        judgement="three modules reach the database directly",
                        severity=Severity.HIGH,
                    ),
                ],
            ),
        )

        lines = out.splitlines()
        [head] = [line for line in lines if "Handlers query the database directly" in line]
        assert "[db-access-outside-repository]" in head
        below = lines[lines.index(head) + 1]
        assert below.strip() == "three modules reach the database directly"

    def test_an_ungraded_finding_prints_no_grade_rather_than_the_lowest(self) -> None:
        """Absence is a THIRD state and must not be rendered as `info`.

        The discriminating input: the SAME finding with severity left unset. A
        renderer that defaulted would print the same string for "nobody graded
        this" and "graded lowest", which is the inversion the shared scale's
        tri-state exists against.
        """
        out = render_review_state(
            _reviewed(
                findings=[
                    ReviewFinding(
                        rule="db-access-outside-repository",
                        judgement="three modules reach the database directly",
                    ),
                ],
            ),
        )

        assert "three modules reach the database directly" in out
        assert "info" not in out.lower(), (
            "an ungraded finding was rendered as the lowest grade"
        )


class TestAMarkedFindingIsNamedAsSuch:
    """A finding a person marked "not an issue" (ADR-162) is still a finding the review
    raised — an agent reading the state must see it, and see that it is set aside,
    or it will fix what a person already judged fine."""

    def test_a_marked_finding_says_who_set_it_aside(self) -> None:
        from ai_council_proto.ai_council.review.v1 import FindingDismissal

        out = render_review_state(_reviewed(findings=[
            ReviewFinding(
                rule="correctness", judgement="the command is built from input",
                severity=Severity.HIGH, fingerprint="fp-1",
                dismissal=FindingDismissal(
                    fingerprint="fp-1", dismissed_by="u-7",
                    dismissed_by_name="dev@example.com",
                ),
            ),
            ReviewFinding(rule="convention", judgement="the module sits at the root"),
        ]))

        marked, open_part = out.split("the module sits at the root")
        assert "marked not an issue by dev@example.com" in marked
        assert "marked not an issue" not in open_part

    def test_a_mark_the_review_no_longer_raises_is_reported(self) -> None:
        from ai_council_proto.ai_council.review.v1 import FindingDismissal

        response = _reviewed()
        response.unmatched_dismissals = [FindingDismissal(
            fingerprint="fp-9", dismissed_by="u-7", dismissed_by_name="dev@example.com",
            title="Module placed at the repository root",
        )]

        out = render_review_state(response)

        assert "Module placed at the repository root" in out
        assert "not raised by this review" in out
