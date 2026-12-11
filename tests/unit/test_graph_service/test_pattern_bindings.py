"""The per-pattern verdict: one rule, one vocabulary, and a reason for every dead anchor.

Written against the defect these gates exist for: an entry whose patterns bind nothing is
saved successfully and the author is told nothing, because the only signal was a total.
"""

from __future__ import annotations

import pytest
from graph_service.domain.pattern_bindings import (
    BOUND,
    COUNT_UNKNOWN,
    INVALID_PATTERN,
    MAX_PATTERN_MATCHES,
    NO_MATCH,
    TOPIC_WORD,
    UNKNOWN,
    LinkOutcome,
    PatternBinding,
    classify,
    normalise_with_verdicts,
    parse_bindings,
    serialise_bindings,
)


class TestClassify:
    """The line between a reference and a topic word is drawn in exactly one place."""

    def test_zero_is_no_match_not_topic_word(self) -> None:
        assert classify(0) == NO_MATCH

    def test_one_below_the_cap_is_bound(self) -> None:
        assert classify(MAX_PATTERN_MATCHES) == BOUND

    def test_one_above_the_cap_is_a_topic_word(self) -> None:
        assert classify(MAX_PATTERN_MATCHES + 1) == TOPIC_WORD

    def test_unknown_count_claims_nothing(self) -> None:
        # A failed count and "matched nothing" call for opposite repairs. Reporting the
        # first as the second is how a diagnosis starts lying.
        assert classify(COUNT_UNKNOWN) == UNKNOWN
        assert classify(COUNT_UNKNOWN) != NO_MATCH


class TestDeadness:
    """`is_dead` is what every renderer branches on, so it is pinned separately."""

    @pytest.mark.parametrize("verdict", [TOPIC_WORD, NO_MATCH, INVALID_PATTERN])
    def test_fixable_verdicts_are_dead(self, verdict: str) -> None:
        assert PatternBinding("p", 0, verdict).is_dead

    @pytest.mark.parametrize("verdict", [BOUND, UNKNOWN])
    def test_bound_and_unknown_are_not_dead(self, verdict: str) -> None:
        # UNKNOWN especially: nothing was measured, so nothing may be reported as a defect.
        assert not PatternBinding("p", 1, verdict).is_dead

    def test_a_no_match_found_on_a_branch_is_not_dead(self) -> None:
        # ADR-134: the file is in a live branch's overlay, so there is nothing in the pattern
        # for its author to fix — the definition of `is_dead`. Seen live 2026-09-23: the
        # curation report counted such an anchor dead ("2/3 anchors dead") while the entry's
        # own panel, reading the same verdicts, said "1 of 3 anchors reach no code".
        on_branch = PatternBinding("p", 0, NO_MATCH, ("PROJ-10454",))

        assert not on_branch.is_dead
        # Control: the same verdict with no branch recorded is the typo case, and stays dead.
        assert PatternBinding("p", 0, NO_MATCH).is_dead


class TestNormaliseWithVerdicts:
    def test_unusable_pattern_is_reported_not_dropped(self) -> None:
        # A live value, copied verbatim off this project's own graph: a document body
        # reached `affected_patterns` and was split on commas, so a fragment carrying an
        # unbalanced `(` became a "pattern" that cannot compile.
        prose = "C# mis-routes to `cli` → 0 findings).\n2. Step 2.8 `get_enabled(project_id"
        usable, unusable = normalise_with_verdicts(["BookRepository", prose])

        assert [p for p, _ in usable] == ["BookRepository"]
        assert [b.pattern for b in unusable] == [prose]
        assert unusable[0].verdict == INVALID_PATTERN
        assert unusable[0].is_dead

    def test_usable_patterns_keep_the_author_spelling_beside_the_regex(self) -> None:
        usable, _ = normalise_with_verdicts(["services/foo/bar.py"])
        original, regex = usable[0]
        assert original == "services/foo/bar.py"
        assert regex != original, "the regex must be normalised, not the raw string"


class TestOutcome:
    def test_dead_selects_only_the_fixable(self) -> None:
        outcome = LinkOutcome(
            linked=3,
            bindings=(
                PatternBinding("kept", 3, BOUND),
                PatternBinding("broad", 900, TOPIC_WORD),
                PatternBinding("gone", 0, NO_MATCH),
                PatternBinding("branch_only", 0, NO_MATCH, ("feature/x",)),
            ),
        )
        assert [b.pattern for b in outcome.dead] == ["broad", "gone"]
        assert outcome.linked == 3


class TestRefusal:
    """What the incremental linker must not bind: the precision guard's decision, and only it.

    `link_knowledge_for_entities` answers a file save, so it reads the guard's verdict off the
    entry instead of recounting (AF-210). A `no_match` is not a decision — it is what the graph
    held when the entry was written, and a file created since then is exactly what the
    incremental path exists to reach (per-file reanalysis → `RebindEntities`).
    """

    def test_only_a_topic_word_is_refused(self) -> None:
        assert PatternBinding("broad", 900, TOPIC_WORD).is_refused

    @pytest.mark.parametrize(
        "binding",
        [
            PatternBinding("gone", 0, NO_MATCH),
            PatternBinding("branch_only", 0, NO_MATCH, ("feature/x",)),
            PatternBinding("kept", 3, BOUND),
            PatternBinding("unmeasured", COUNT_UNKNOWN, UNKNOWN),
        ],
        ids=["no_match", "no_match_on_branch", "linked", "unknown"],
    )
    def test_a_measurement_is_not_a_refusal(self, binding: PatternBinding) -> None:
        assert not binding.is_refused


class TestRoundTrip:
    def test_bindings_survive_storage(self) -> None:
        bindings = (
            PatternBinding("a", 3, BOUND),
            PatternBinding("b", 900, TOPIC_WORD),
        )
        assert parse_bindings(serialise_bindings(bindings)) == list(bindings)

    @pytest.mark.parametrize("raw", ["", None, "not json", "{}", 7, ['"x"']])
    def test_anything_a_property_can_hold_reads_as_no_decision(self, raw: object) -> None:
        # An entry written before the property existed must read as "nothing recorded",
        # never as an exception on a read path.
        assert parse_bindings(raw) == []
