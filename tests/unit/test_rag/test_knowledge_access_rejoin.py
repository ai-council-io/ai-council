"""Rejoining hashed access counts to real entries (AM-2.3.b-2-a).

Telemetry records which entries were delivered, but AM-2.2 keeps only
`<pid>::knowledge/<type>/h<digest>` — no title, because a title is project content
and that table's contract forbids content. So the aggregate alone cannot answer the
question an operator actually asks, which is "which entries do agents read most".

The rejoin is what makes the hash a live identifier rather than a dead end: the
digest is unsalted, so hashing a candidate FQN from the graph reproduces it exactly.
That property was designed in deliberately when the identifier rule was decided;
this is where it gets used.

Two failure modes worth naming, because both would produce a plausible screen:

* **Reporting a count for an entry that no longer exists.** Deletions and merges
  happen; the aggregate keeps counting the old identifier because the point of the
  aggregate is to outlive its source. An vanished row is a real fact ("something
  that is gone was read 40 times") but it is not a row you can put a title on, so it
  is reported separately rather than dropped silently or shown as a hash.
* **Matching the wrong entry.** Two entries of DIFFERENT types could in principle
  digest to the same tail; the identifier keeps the type precisely so the join has
  more than the digest to agree on.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

import pytest
from ai_council_shared.telemetry.identifiers import safe_identifier
from rag_service.knowledge_access import AccessRow, KnowledgeCandidate, rejoin_access

PROJECT = "a1000000-0000-4000-8000-000000000001"
NOW = datetime(2026, 8, 13, 12, 0, tzinfo=UTC)

FQN_DECISION = f"{PROJECT}::knowledge/decision/2a2a7b4d8edc4ef595211322c22a62c4"
FQN_NOTE = f"{PROJECT}::knowledge/note/adding-a-new-mcp-tool-required-telemetry-steps"


@dataclass(frozen=True)
class _Candidate:
    fqn: str
    title: str
    type: str


def _access(fqn: str, count: int) -> AccessRow:
    """An aggregate row, keyed the way telemetry stores it."""
    return AccessRow(fqn=safe_identifier(fqn), access_count=count, last_at=NOW)


def _candidates(*items: tuple[str, str, str]) -> list[KnowledgeCandidate]:
    return [KnowledgeCandidate(fqn=f, title=t, type=k) for f, t, k in items]


def test_a_hashed_row_is_matched_back_to_its_title() -> None:
    matched, vanished, _ = rejoin_access(
        [_access(FQN_DECISION, 7)],
        _candidates((FQN_DECISION, "Result-side fingerprint", "decision")),
    )

    assert vanished == []
    assert len(matched) == 1
    assert matched[0].title == "Result-side fingerprint"
    assert matched[0].access_count == 7
    assert matched[0].fqn == FQN_DECISION, "the real FQN is what the UI links to"


def test_the_slug_form_matches_too() -> None:
    """The form whose tail is a title — the reason hashing was needed at all."""
    matched, _, _ = rejoin_access(
        [_access(FQN_NOTE, 3)],
        _candidates((FQN_NOTE, "PII-safe telemetry", "note")),
    )
    assert matched[0].title == "PII-safe telemetry"


def test_results_are_ordered_by_how_much_they_are_read() -> None:
    matched, _, _ = rejoin_access(
        [_access(FQN_NOTE, 2), _access(FQN_DECISION, 9)],
        _candidates(
            (FQN_NOTE, "quiet one", "note"),
            (FQN_DECISION, "popular one", "decision"),
        ),
    )
    assert [m.title for m in matched] == ["popular one", "quiet one"]


def test_a_count_for_a_vanished_entry_is_reported_not_dropped() -> None:
    """The aggregate outlives its subject on purpose, so this is normal.

    Dropping it would quietly under-report reading activity; showing it as a hash
    would put a meaningless string on the screen. It is a separate, counted fact.
    """
    matched, vanished, _ = rejoin_access(
        [_access(FQN_DECISION, 40)],
        _candidates((FQN_NOTE, "a different entry", "note")),
    )

    assert matched == []
    assert len(vanished) == 1
    assert vanished[0].access_count == 40


def test_an_entry_nobody_read_is_absent_rather_than_zero() -> None:
    """This report answers "what is read", not "what exists".

    A zero row here would be indistinguishable from an entry whose accesses were
    lost with a dropped partition, and those are different facts.
    """
    matched, vanished, _ = rejoin_access(
        [],
        _candidates((FQN_DECISION, "never opened", "decision")),
    )
    assert matched == []
    assert vanished == []


def test_the_type_has_to_agree_not_just_the_digest() -> None:
    """The identifier keeps the type so the join rests on more than a digest."""
    row = _access(FQN_DECISION, 5)
    tampered = AccessRow(
        fqn=row.fqn.replace("/decision/", "/note/"),
        access_count=row.access_count,
        last_at=row.last_at,
    )

    matched, vanished, _ = rejoin_access(
        [tampered],
        _candidates((FQN_DECISION, "Result-side fingerprint", "decision")),
    )

    assert matched == [], "matched across a type mismatch"
    assert len(vanished) == 1


def test_each_candidate_is_hashed_once_regardless_of_row_count(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Guards the O(rows + entries) shape against an accidental nested loop.

    Hashing per (row, candidate) pair would turn a dashboard panel into a CPU
    burner on a project with thousands of entries and a full aggregate.
    """
    from rag_service import knowledge_access

    calls: list[str] = []
    real = knowledge_access.safe_identifier

    def counting(value: str) -> str:
        calls.append(value)
        return real(value)

    monkeypatch.setattr(knowledge_access, "safe_identifier", counting)

    rows = [_access(FQN_DECISION, i + 1) for i in range(20)]
    candidates = _candidates((FQN_DECISION, "x", "decision"), (FQN_NOTE, "y", "note"))

    rejoin_access(rows, candidates)

    assert len(calls) == len(candidates), (
        f"hashed {len(calls)} times for {len(candidates)} candidates and "
        f"{len(rows)} rows — the rejoin is looping over pairs"
    )


def test_it_handles_a_project_with_no_entries_at_all() -> None:
    matched, vanished, _ = rejoin_access([_access(FQN_DECISION, 1)], [])
    assert matched == []
    assert len(vanished) == 1


FQN_CONVENTION = f"{PROJECT}::convention/never-truncate-convention-text"


class TestAConventionIsNotAKnowledgeEntryThatVanished:
    """A row this report cannot NAME and a row that no longer EXISTS are two facts.

    `knowledge_delivered` carries both kinds — the identifier module says so in its
    own docstring, and keeps the kind segment precisely so a reader can tell them
    apart. The candidate list comes from `knowledge_candidates`, so a convention row
    can never match, and every vanished row used to become `vanished_count`, which
    the panel renders as *"N reads belong to M entries that no longer exist"*.

    Measured live on this installation 2026-09-09, project `a1000000`, limit 100:

        matched  77   vanished 23   vanished reads 12136       <- what the panel said
        of the top 100 rows by the panel's own ordering:
            knowledge   88 rows   34466 reads
            convention  12 rows    7856 reads

    So the sentence was false for 12 of the 23 rows and for 7856 of the 12136 reads
    it blamed on deletion. The other 11 are knowledge identifiers with no candidate
    — the positive control that says the instrument is wrong about ONE class of row
    rather than uniformly, which is what separates a broken subject from a broken
    instrument.

    This is the rule the base already wrote for a different surface, applied here:
    *a matcher must declare which kinds of identifier it can resolve, and REJECT an
    input containing others rather than labelling them zero*
    (`knowledge/decision/140b6657ac9a4397a464d13f54054769`, where the same mixing of
    conventions into a knowledge-only matcher labelled 221 impressions zero).
    """

    def test_a_convention_row_is_not_counted_as_a_vanished_entry(self) -> None:
        matched, vanished, not_knowledge = rejoin_access(
            [_access(FQN_CONVENTION, 3067)],
            _candidates((FQN_DECISION, "a live entry nobody read", "decision")),
        )

        assert matched == []
        assert vanished == [], (
            "a convention exists and was never a knowledge entry, so calling it "
            "an entry that no longer exists is a claim about a deletion that "
            "did not happen"
        )
        assert [row.access_count for row in not_knowledge] == [3067]

    def test_a_deleted_knowledge_entry_is_still_counted_as_vanished(self) -> None:
        """The positive control, and it is the half that must not be lost.

        Without it the fix reads as green against an implementation that simply
        stopped counting vanished entries at all — which would hide the real
        deletions this bucket exists to report.
        """
        matched, vanished, not_knowledge = rejoin_access(
            [_access(FQN_DECISION, 40)],
            _candidates((FQN_NOTE, "a different entry", "note")),
        )

        assert matched == []
        assert [row.access_count for row in vanished] == [40]
        assert not_knowledge == []

    def test_both_kinds_in_one_read_are_split_rather_than_summed(self) -> None:
        """The live shape: the two arrive together, so summing them is the defect."""
        matched, vanished, not_knowledge = rejoin_access(
            [_access(FQN_CONVENTION, 3067), _access(FQN_DECISION, 40)],
            _candidates((FQN_NOTE, "a different entry", "note")),
        )

        assert matched == []
        assert [row.access_count for row in vanished] == [40]
        assert [row.access_count for row in not_knowledge] == [3067]
