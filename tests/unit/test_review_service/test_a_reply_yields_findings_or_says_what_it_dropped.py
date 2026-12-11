"""Reading the model's structured answer (block B3).

Findings are assembled from STRUCTURED output, never from prose, and that is a
measured decision rather than a taste: once a model is given tools it stops
"writing" and starts "exploring" — the substance goes into tool calls and the
text becomes a short closing sentence. The commit-message generator broke exactly
that way, reading only the text and receiving a stub.

What the model returns per finding::

    file path · verbatim fragment · comment · category · severity
    suggestion (optional) · reasoning (optional)

**No line number, in any form.** The place is computed by matching the quoted
fragment against the diff (block B4), so the fragment must exist there verbatim.
That is also a defence: a model that never names a line cannot point a finding at
an arbitrary one.

Two rules the parse obeys, and they pull against each other on purpose:

* **fall toward silence** — an item that cannot be read must not become an
  invented defect;
* **never be silent about the silence** — every drop is counted with its cause,
  or "the model found nothing" and "we could not read what it found" become the
  same empty answer.
"""

from __future__ import annotations

from ai_council_shared.agent_job_contract import REVIEW_FINDING_FIELDS
from ai_council_shared.severity import Severity
from review_service.domain.reply import (
    MAX_FINDINGS,
    Dropped,
    RawFinding,
    read_findings,
)

#: Wire keys read off the shared contract, never spelled here.
#:
#: This fixture used to carry `file_path` / `fragment` — the reader's INTERNAL
#: names — while the prompt asked the model for `file` / `quote`. Every test in
#: this file passed, and every finding a real model produced would have been
#: dropped as "the item named no file". A fixture that spells another component's
#: output tests its author's belief about that output; this one is derived from it.
_W = REVIEW_FINDING_FIELDS


def _item(**over: object) -> dict[str, object]:
    """A model item, keyed the way the wire keys it.

    Overrides are named in the READER's vocabulary (``fragment=""``) and translated
    through the map, so every call site below still reads in the words this module
    thinks in while the dict that reaches `read_findings` is the one a model would
    actually send. An override that missed the translation would ADD a key rather
    than replace one, and the test would silently stop exercising its own case —
    which is exactly what happened when the map arrived.
    """
    base: dict[str, object] = {
        _W["file_path"]: "api/main.py",
        _W["fragment"]: "return db.query('select 1')",
        _W["comment"]: "reaches the database around the repository",
        _W["category"]: "architecture",
        _W["severity"]: "high",
    }
    for name, value in over.items():
        # A name the contract knows is translated to its wire key; anything else
        # goes through verbatim, which is what `test_a_line_supplied_by_the_model`
        # needs — it sends a field the contract deliberately does NOT carry.
        base[_W.get(name, name)] = value
    return base


# --- the ordinary answer ------------------------------------------------------


def test_a_well_formed_item_is_read() -> None:
    read = read_findings([_item()])
    assert len(read.findings) == 1
    assert read.findings[0].fragment == "return db.query('select 1')"
    assert read.findings[0].severity is Severity.HIGH
    assert read.dropped == {}


def test_the_name_the_model_gave_a_finding_is_read() -> None:
    read = read_findings([_item(title="  Query bypasses the repository  ")])
    assert read.findings[0].title == "Query bypasses the repository"


def test_a_finding_without_a_name_is_kept_not_dropped() -> None:
    """The schema makes the model name every finding, and the reader still keeps a
    nameless one: losing a real problem over a presentation field is the worse trade.
    The screen names it by its category instead."""
    read = read_findings([_item(), _item(title="   ")])
    assert [f.title for f in read.findings] == ["", ""]
    assert read.dropped == {}


def test_optional_fields_stay_optional() -> None:
    read = read_findings([_item(suggestion="use the repository", reasoning="because")])
    assert read.findings[0].suggestion == "use the repository"
    assert read.findings[0].reasoning == "because"


def test_no_findings_is_a_real_answer() -> None:
    """"I looked and found nothing" is frequent, cheap and correct. A reviewer
    that always finds something is a reviewer nobody believes."""
    read = read_findings([])
    assert read.findings == ()
    assert read.dropped == {}


# --- the discriminating pair --------------------------------------------------


def test_nothing_found_and_nothing_readable_are_told_apart() -> None:
    """Both end with zero findings and they mean opposite things: one is a clean
    review, the other is a review whose output nobody could read. An emptiness
    check cannot separate them — which is why every drop is counted.
    """
    clean = read_findings([])
    unreadable = read_findings([{"nonsense": True}, {"also": "nonsense"}])

    assert clean.findings == unreadable.findings == ()
    assert clean.dropped == {}
    assert sum(unreadable.dropped.values()) == 2


# --- falling toward silence, with the cause named -----------------------------


def test_an_item_without_a_fragment_is_dropped_not_kept_empty() -> None:
    """A finding with no fragment cannot be placed. Keeping it would send it to
    block B4 with nothing to match, and an unplaceable finding invented here is
    worse than one the model never made."""
    read = read_findings([_item(fragment="")])
    assert read.findings == ()
    assert read.dropped[Dropped.NO_FRAGMENT] == 1


def test_an_unknown_severity_is_dropped_not_coerced() -> None:
    """Coercing a typo to `medium` turns a malformed item into a real-looking
    finding, and nothing downstream can see that it was invented."""
    read = read_findings([_item(severity="catastrophic")])
    assert read.findings == ()
    assert read.dropped[Dropped.BAD_SEVERITY] == 1


def test_a_missing_comment_is_dropped() -> None:
    """A finding with no judgement is not a finding."""
    assert read_findings([_item(comment="  ")]).findings == ()


def test_the_causes_are_distinct() -> None:
    """Positive control: one shared cause would satisfy each assertion above read
    alone, and tell the reader nothing about what the model actually did."""
    assert len({d.value for d in Dropped}) == len(list(Dropped))


def test_one_bad_item_does_not_lose_the_good_ones() -> None:
    """The parse is per item. Refusing the whole reply over one malformed entry
    would throw away findings the model got right."""
    read = read_findings([_item(), {"nonsense": True}, _item(comment="second")])
    assert len(read.findings) == 2
    assert sum(read.dropped.values()) == 1


# --- no line number, in any form ---------------------------------------------


def test_a_finding_carries_no_line_field_at_all() -> None:
    """Structural, because the interesting failure is a future ADDITION: a line
    field would let the model point a finding at any line it liked, and the
    fragment-matching defence would quietly stop mattering."""
    import dataclasses

    assert "line" not in {f.name for f in dataclasses.fields(RawFinding)}


def test_a_line_supplied_by_the_model_is_ignored() -> None:
    read = read_findings([_item(line=999)])
    assert len(read.findings) == 1
    assert not hasattr(read.findings[0], "line")


# --- the ceiling --------------------------------------------------------------


def test_the_ceiling_keeps_the_worst_and_reports_what_it_cut() -> None:
    """Three worst first: a long list triages as noise. Cutting silently would
    lose real findings with nothing saying so, so the count travels."""
    items = [
        _item(severity="low", comment="low one"),
        _item(severity="critical", comment="critical one"),
        _item(severity="info", comment="info one"),
        _item(severity="high", comment="high one"),
        _item(severity="medium", comment="medium one"),
    ]
    read = read_findings(items)

    assert len(read.findings) == MAX_FINDINGS == 3
    assert [f.severity for f in read.findings] == [
        Severity.CRITICAL, Severity.HIGH, Severity.MEDIUM]
    assert read.over_ceiling == 2


def test_a_short_list_reports_no_overflow() -> None:
    """The positive control for the counter: an implementation always reporting
    an overflow would satisfy the test above."""
    assert read_findings([_item()]).over_ceiling == 0


def test_equal_severities_keep_the_order_they_arrived_in() -> None:
    """Otherwise one reply produces two different top-three lists on two reads,
    and the unit's stored result stops being reproducible."""
    items = [_item(comment=f"n{i}", severity="high") for i in range(3)]
    assert [f.comment for f in read_findings(items).findings] == ["n0", "n1", "n2"]


def test_the_order_comes_from_the_shared_scale() -> None:
    """A private ranking beside the shared enum is the second vocabulary this
    project keeps paying for; this fails if the order stops following it."""
    items = [_item(severity=s.value, comment=s.value) for s in reversed(list(Severity))]
    read = read_findings(items)
    assert [f.severity for f in read.findings] == list(Severity)[:MAX_FINDINGS]
