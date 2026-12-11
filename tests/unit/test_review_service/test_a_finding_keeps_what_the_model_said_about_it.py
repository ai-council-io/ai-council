"""What the model said about a finding must survive to whoever reads it.

The model states seven things about a finding. Four of them — ``category``,
``severity``, ``suggestion``, ``reasoning`` — reached ``RawFinding`` and died
there: the domain finding had no field for them, so both readers produced a
judgement with no importance and the proto's own fields stayed furniture,
reading as measured-and-empty on every surface that renders them.

Nothing failed. `reply.py` even SORTS by severity, so the value is real and
load-bearing right up to the hop where it is dropped.

The writer was never the problem — ``author_finding`` has stored all four as
node properties from the start. What was missing is a field to put them in and
a projection that asks for them: the same shape as the ``content_hash`` that a
paged listing never projected while `GetKnowledge` did, where every fixture
carried the key because its author knew the mechanism needed it.

So the two gates below are derived from the PRODUCERS — `RawFinding` and
`ReviewFinding` — rather than from a list of expected keys. A list is written by
whoever forgot one, and forgets the same one.
"""

from __future__ import annotations

import dataclasses

from ai_council_proto.ai_council.review.v1 import ReviewFinding as ProtoFinding
from ai_council_proto.ai_council.review.v1 import Severity as ProtoSeverity
from ai_council_shared.severity import Severity
from review_service.domain.finding import Place, ReviewFinding
from review_service.domain.reply import RawFinding, ReadReply
from review_service.domain.run import _findings_of
from review_service.graph_reader import READ_REVIEW_FINDINGS, _severity
from review_service.servicer import _finding_to_proto


def _raw(**over: object) -> RawFinding:
    base: dict[str, object] = {
        "file_path": "app/src/x.py",
        "fragment": "def f():",
        "comment": "this reaches the database without going through the repository",
        "category": "layering",
        "severity": Severity.HIGH,
        "suggestion": "call the repository",
        "reasoning": "every other caller does",
    }
    base.update(over)
    return RawFinding(**base)  # type: ignore[arg-type]


# --- the two derived gates ---------------------------------------------------


def test_every_field_the_model_states_reaches_the_finding() -> None:
    """Derived from `RawFinding`, so the next field cannot be forgotten.

    Adding one to the model's reply then fails the build until somebody decides
    whether it crosses — which is the only thing that separates a deliberate
    omission from the four this file exists to recover.
    """
    carried = {
        "file_path": "places",
        "fragment": "places",
        "comment": "judgement",
        "category": "category",
        "severity": "severity",
        "suggestion": "suggestion",
        "reasoning": "reasoning",
        "title": "title",
        # The rule the reviewer named, once read against the call's rules (defect b23c7fb8).
        "rule_named": "violates_name",
        "violates_fqn": "violates_fqn",
    }
    not_carried: set[str] = set()

    stated = {f.name for f in dataclasses.fields(RawFinding)}
    assert len(stated) >= 5, (
        "the reply shape read as nearly empty — this comparison is not reading "
        "the producer, and its agreement means nothing"
    )
    undecided = stated - set(carried) - not_carried
    assert not undecided, (
        f"the model states {sorted(undecided)} and nothing here says whether it "
        f"reaches the finding; a field with no home is dropped in silence"
    )

    declared = {f.name for f in dataclasses.fields(ReviewFinding)}
    missing = set(carried.values()) - declared
    assert not missing, f"{sorted(missing)} is stated by the model and has no field"


def test_every_field_the_finding_holds_has_a_home_on_the_wire() -> None:
    """The second hop, same discipline. `_finding_to_proto` is the only mapper
    both RPCs use, so a field it does not set is invisible to every caller."""
    carried = {
        "rule": "rule",
        "judgement": "judgement",
        "places": "places",
        "severity": "severity",
        "category": "category",
        "suggestion": "suggestion",
        "reasoning": "reasoning",
        # Crosses under its own name. The four causes say opposite things to
        # anyone filtering on them, and the second-pass filter reads exactly one
        # of them as a ground for removal — so folding them into one boolean
        # would hand that filter three populations it must keep.
        "unplaceable": "unplaceable",
        # BOTH halves cross, and neither is derivable from the other: an empty
        # `fingerprint` beside an empty reason means the run never asked (the
        # supplied road has no line to address a node under), while an empty one
        # beside a reason means the finding could not be identified. A reader
        # deciding "already judged" needs to tell those apart.
        "fingerprint": "fingerprint",
        "fingerprint_unusable_reason": "fingerprint_unusable_reason",
        # Crosses because a PUBLISHER acts on it: only a finding the second pass
        # checked goes into somebody else's merge request without a person
        # confirming it, and the page reads findings of many runs side by side.
        "second_pass": "second_pass",
        # The reviewer's name for the problem and the code it was placed on
        # (ADR-160): what a person reads first, and what they read it against.
        "title": "title",
        "excerpt": "excerpt",
        # A person's "not an issue" on this finding of this change (ADR-162): the
        # merge check and the publication plan read it, so it crosses whole.
        "dismissal": "dismissal",
        # The project rule the finding breaks — apart from `rule`, the kind (defect b23c7fb8).
        "violates_fqn": "violates_fqn",
        "violates_name": "violates_name",
    }
    # Every field crosses under its own name since ADR-171, when `lost_its_places`
    # left the domain — a finding cannot lose its places, and the cause says why
    # it has none.
    not_carried: set[str] = set()

    held = {f.name for f in dataclasses.fields(ReviewFinding)}
    undecided = held - set(carried) - not_carried
    assert not undecided, (
        f"the finding holds {sorted(undecided)} and nothing here says whether it "
        f"crosses; a field a schema does not name is dropped in silence"
    )

    declared = {f.name for f in dataclasses.fields(ProtoFinding)}
    missing = set(carried.values()) - declared
    assert not missing, f"{sorted(missing)} is held and not on the wire"


# --- the live run road -------------------------------------------------------


def test_the_run_carries_what_the_model_said() -> None:
    """The discriminating input, and the reason the file exists.

    A version that keeps only `rule` and `judgement` answers every other test in
    this repository, because none of them look at the other four.
    """
    findings = _findings_of(
        ReadReply(findings=(_raw(),), dropped={}, over_ceiling=0),
        hunks=[], anchors=[],
    )

    assert len(findings) == 1
    finding = findings[0]
    assert finding.severity is Severity.HIGH
    assert finding.category == "layering"
    assert finding.suggestion == "call the repository"
    assert finding.reasoning == "every other caller does"


def test_the_judgement_still_arrives() -> None:
    """The positive control. A `_findings_of` that produced nothing at all would
    satisfy nothing above by accident, but one that produced a finding with every
    NEW field and lost an old one would — this is the row that says so."""
    findings = _findings_of(
        ReadReply(findings=(_raw(),), dropped={}, over_ceiling=0),
        hunks=[], anchors=[],
    )

    assert findings[0].judgement.startswith("this reaches the database")
    assert findings[0].rule == "layering"


# --- the wire ----------------------------------------------------------------


def test_the_wire_carries_the_severity_the_model_assigned() -> None:
    on_wire = _finding_to_proto(ReviewFinding(
        rule="layering", judgement="j", severity=Severity.HIGH,
        category="layering", suggestion="s", reasoning="r",
    ))

    assert on_wire.severity == ProtoSeverity.HIGH
    assert on_wire.category == "layering"
    assert on_wire.suggestion == "s"
    assert on_wire.reasoning == "r"


def test_an_unknown_severity_is_unspecified_and_not_the_lowest_one() -> None:
    """The tri-state, and the whole reason `severity` is optional in the domain.

    A finding read back from a row that carries no severity has an UNKNOWN
    importance, which is a different fact from `INFO` — the lowest real value a
    model can assign. Folding the first into the second makes a finding nobody
    graded indistinguishable from one graded as trivial, and `reply.py` sorts by
    this scale, so the fold would quietly bury it.
    """
    on_wire = _finding_to_proto(ReviewFinding(rule="r", judgement="j"))

    assert on_wire.severity == ProtoSeverity.UNSPECIFIED
    assert on_wire.severity != ProtoSeverity.INFO


def test_every_severity_the_scale_has_crosses_and_survives_the_wire() -> None:
    """Derived from the shared scale, not from five hand-written rows.

    A mapper missing one member would answer UNSPECIFIED for it — "nobody graded
    this" for a finding that WAS graded — and only that member's own row would
    catch it.

    **Both shapes are asserted, because betterproto has two.** It coerces an enum
    field to a plain ``int`` on CONSTRUCTION and restores the enum only when a
    message is decoded off the wire, so ``resp.severity.name`` raises in-process
    and works after a round trip. An in-process assertion alone would pass over a
    mapper that stored a number nobody can name; a round-trip assertion alone
    would not run against the object every caller in this repository holds.
    """
    for member in Severity:
        on_wire = _finding_to_proto(
            ReviewFinding(rule="r", judgement="j", severity=member),
        )

        assert on_wire.severity != ProtoSeverity.UNSPECIFIED, (
            f"{member.value} has no place on the wire and reads as ungraded"
        )
        assert on_wire.severity == ProtoSeverity[member.name]

        decoded = ProtoFinding().parse(bytes(on_wire))
        assert decoded.severity.name == member.name


# --- the stored road ---------------------------------------------------------


def test_the_read_asks_for_what_it_signs_with() -> None:
    """Structural, because a fake answers whatever it was given.

    The writer has stored all four as node properties from the start; what was
    missing is a projection that asks. A test driving a fake repository proves
    nothing about which columns the store is ASKED for — the shape that let a
    paged listing omit `content_hash` while twelve tests fed it by hand.
    """
    for column in ("severity", "category", "suggestion", "reasoning", "title", "excerpt"):
        assert f"AS {column}" in READ_REVIEW_FINDINGS, (
            f"the read never asks for {column}, so the reader cannot return it "
            f"however many fixtures supply it"
        )
    # The control: the projection is read at all, rather than this passing over
    # a query that happens to contain the words.
    assert READ_REVIEW_FINDINGS.count(" AS ") >= 6


def test_a_stored_grade_the_scale_does_not_know_is_absence_not_a_guess() -> None:
    """The read side's own third state.

    A row written by an older build, or by a provider whose scale moved, carries
    a word this scale has no member for. Coercing it puts the finding at a rank
    nobody assigned, on a surface that sorts by rank; refusing the row loses a
    judgement over its label. Absence is the only honest third answer.
    """
    assert _severity("high") is Severity.HIGH
    assert _severity("") is None
    assert _severity(None) is None
    assert _severity("catastrophic") is None, (
        "a word the scale does not know was coerced onto it"
    )


def test_a_place_is_still_a_place() -> None:
    """Floor: the fields added here must not disturb the shape the publisher
    already depends on."""
    on_wire = _finding_to_proto(ReviewFinding(
        rule="r", judgement="j", places=(Place(file_path="a.py", line=3),),
    ))

    assert [(p.file_path, p.line) for p in on_wire.places] == [("a.py", 3)]


# --- a grade is a judgement ABOUT a finding, not which finding it is ----------


def test_regrading_a_finding_does_not_make_it_a_different_finding() -> None:
    """The discriminating input: one finding, two runs, two severities.

    `rule` is hashed into `finding_fingerprint`, so whatever stands in for a
    missing category becomes part of the finding's IDENTITY. It used to be the
    severity — which the model re-decides on every run. A re-grade therefore
    produced a second stored node for one finding and never retired the first,
    and nothing anywhere reported a duplicate.

    Two severities is the whole test. On one severity the broken version and the
    fixed one agree exactly, which is why every other test in this file passed
    over it.
    """
    from ai_council_shared.finding_identity import (
        SourceKind,
        finding_fingerprint,
    )
    from ai_council_shared.severity import Severity
    from review_service.domain.reply import RawFinding, ReadReply
    from review_service.domain.run import UNCATEGORISED, _findings_of

    def _rule_for(severity: Severity) -> str:
        raw = RawFinding(
            file_path="src/a.py", fragment="+b", comment="wrong",
            category="", severity=severity, suggestion="", reasoning="",
        )
        found = _findings_of(
            ReadReply(findings=(raw,), dropped={}, over_ceiling=0),
            hunks=(), anchors=[],
        )
        return found[0].rule

    high, medium = _rule_for(Severity.HIGH), _rule_for(Severity.MEDIUM)
    assert high == medium == UNCATEGORISED, (
        "the stand-in for a missing category moves with the grade, so a re-graded "
        "finding signs as a new one"
    )

    prints = {
        finding_fingerprint(
            kind=SourceKind.MODEL, rule=rule, fragment="+b",
        ).value
        for rule in (high, medium)
    }
    assert len(prints) == 1, "one finding produced two identities across a re-grade"


def test_an_uncategorised_finding_is_still_addressable() -> None:
    """The stand-in must not be empty, and this is why.

    `finding_fingerprint` refuses an empty rule outright — "two different findings
    would sign alike" — so falling back to nothing would REFUSE every finding the
    model left uncategorised rather than merely blurring it. The cure has to be a
    constant, not an absence.
    """
    from ai_council_shared.finding_identity import (
        SourceKind,
        finding_fingerprint,
    )
    from review_service.domain.run import UNCATEGORISED

    assert UNCATEGORISED.strip(), "an empty stand-in is refused by the fingerprint"
    usable = finding_fingerprint(
        kind=SourceKind.MODEL, rule=UNCATEGORISED, fragment="+b",
    )
    assert usable.unusable_reason == ""
    assert finding_fingerprint(
        kind=SourceKind.MODEL, rule="", fragment="+b",
    ).unusable_reason, "the empty rule is expected to be refused; it was not"
