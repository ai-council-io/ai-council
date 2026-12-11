"""The review contract must not flatten "not computable" into zero.

Every share in this contract is over a denominator that can be empty, and proto3
gives a bare `double` the value 0.0 when it is absent. So a plain field would
make "no data" and "genuinely zero" the same bytes, and no renderer downstream
could tell them apart — the tri-state would die at the wire, one hop before the
surface whose acceptance criterion is that it renders a dash and never a zero.

Two checks, deliberately of different kinds:

* a BEHAVIOURAL one, over the generated classes, that absence survives a
  round-trip;
* a STRUCTURAL one, derived from the .proto SOURCE, that no future `double`
  arrives without presence. The behavioural test cannot see a field nobody has
  added yet, and this contract's whole risk is a field added later by someone
  who does not know the rule.
"""

from __future__ import annotations

import pathlib
import re

import pytest
from ai_council_proto.ai_council.review.v1 import (
    Coverage,
    GetReviewStateResponse,
    GroupingCounts,
    Place,
    PlacementCounts,
    ReviewFinding,
    Unplaceable,
)

_PROTO = pathlib.Path(__file__).resolve().parents[3] / "proto/ai_council/review/v1/review.proto"


# --- behavioural: absence survives the wire -----------------------------------


def test_a_share_over_an_empty_denominator_arrives_absent() -> None:
    """The discriminating pair. Both are "no rate"; only one means zero."""
    empty = Coverage().parse(bytes(Coverage(selected=0)))
    assert empty.rate is None

    genuinely_zero = Coverage().parse(bytes(Coverage(selected=4, rate=0.0)))
    assert genuinely_zero.rate == 0.0


def test_every_share_in_the_contract_carries_presence() -> None:
    """Written out rather than looped with `**{field: value}`.

    A dynamic unpack hands pyright a value it cannot bind to one parameter, so a
    single line produced TWELVE errors — one per field of every message in the
    loop. Third time today for that shape (`**kwargs: object`, `**_native()`,
    this). The explicit form costs six lines and is checkable.
    """
    assert Coverage().parse(bytes(Coverage())).rate is None
    assert Coverage().parse(bytes(Coverage(rate=0.75))).rate == 0.75

    assert GroupingCounts().parse(bytes(GroupingCounts())).lone_share is None
    assert GroupingCounts().parse(
        bytes(GroupingCounts(lone_share=0.5))).lone_share == 0.5

    assert PlacementCounts().parse(bytes(PlacementCounts())).placed_share is None
    assert PlacementCounts().parse(
        bytes(PlacementCounts(placed_share=1.0))).placed_share == 1.0


def test_a_denominator_travels_beside_every_share() -> None:
    """A reader that distrusts the presence bit can still reach the same verdict
    from the counts. Belt and braces, because this hop has eaten four fields in
    this repository."""
    for message, counts in (
        (Coverage, ("selected",)),
        (GroupingCounts, ("grouped_units", "lone_units")),
        (PlacementCounts, ("placed", "unplaced")),
    ):
        fields = set(message.__dataclass_fields__)
        assert set(counts) <= fields, message.__name__


# --- structural: derived from the source, so a FUTURE field cannot slip in ----


def test_no_bare_double_may_be_added_to_this_contract() -> None:
    """Derived from the .proto, not from a list of today's fields.

    Every `double` here is a share over a denominator that can be empty, so a
    bare one is always the defect. A test enumerating the three current shares
    would be written by the same person who adds the fourth.
    """
    source = _PROTO.read_text()
    bare = [
        line.strip()
        for line in source.splitlines()
        if re.match(r"\s*double\s+\w+\s*=", line)
    ]
    assert not bare, (
        "a bare `double` cannot express absence — proto3 reads it as 0.0, which "
        f"is indistinguishable from a genuine zero: {bare}"
    )


def test_the_proto_actually_declares_optional_doubles() -> None:
    """The positive control for the test above.

    A walk that matched nothing — a moved file, a renamed field type — would
    pass it in silence, and the check would be measuring an empty set.
    """
    source = _PROTO.read_text()
    assert len(re.findall(r"optional\s+double\s+\w+\s*=", source)) >= 3


# --- causes cross as an enum, never as a count --------------------------------


def test_the_unplaceable_causes_are_distinct_values() -> None:
    """One shared bucket would tell the reader the opposite of the truth for half
    of them: "not in the diff" reads as probably-wrong, "only on the removed
    side" reads as probably-right."""
    assert len({m.value for m in Unplaceable}) == len(list(Unplaceable))
    assert Unplaceable.UNSPECIFIED.value == 0


def test_the_zero_value_is_unspecified_in_every_enum_of_this_contract() -> None:
    """proto3 forces a zero value. An unnamed one silently becomes whichever
    cause was declared first, which is the collapse the enum exists to prevent.
    """
    source = _PROTO.read_text()
    zero_values = re.findall(r"^\s*(\w+)\s*=\s*0;", source, re.MULTILINE)
    assert zero_values, "no enum zero values found — the walk matched nothing"
    assert all(v.endswith("UNSPECIFIED") for v in zero_values), zero_values


# --- the finding carries no line, structurally --------------------------------


def test_a_finding_has_no_line_field_at_any_nesting() -> None:
    """The place is computed by matching the quoted fragment against the diff, so
    a model that never names a line cannot point a finding at an arbitrary one.
    A line field on the finding would quietly retire that defence."""
    assert "line" not in ReviewFinding.__dataclass_fields__
    assert "line" in Place.__dataclass_fields__


def test_a_place_may_arrive_without_a_line() -> None:
    """An architectural finding is about a package, not a line. `optional`
    rather than 0, because line 0 does not exist and would render as one."""
    assert Place().parse(bytes(Place(file_path="services/api"))).line is None


@pytest.mark.parametrize("line", [1, 42])
def test_a_located_place_keeps_its_line(line: int) -> None:
    assert Place().parse(bytes(Place(file_path="a.py", line=line))).line == line

# --- the JSON hazard: two omitted keys that mean opposite things -------------


def test_an_absent_share_and_a_zero_count_are_both_omitted_keys() -> None:
    """The trap this contract hands to whoever renders it, measured not assumed.

    betterproto's `to_dict` omits proto3 DEFAULTS as well as absent optionals, so
    one `Coverage` object produces two missing keys that mean opposite things::

        Coverage(selected=0, verdict="covered", rate=None).to_dict()
        -> {"verdict": "covered"}

    `selected` is missing because it is ZERO — a real measurement, "there was
    nothing to review". `rate` is missing because it is NOT MEASURABLE. A reader
    defaulting every missing number to 0 renders "0% covered" over an empty
    denominator; one defaulting them all to null renders a dash where a genuine
    zero belongs. **Both rules are correct for one field and wrong for the other**,
    and the payload gives no way to tell which is which.

    A neighbouring session met exactly this shape in a live panel on 2026-09-01:
    a TypeScript type of `number | null` made `undefined` unthinkable, and
    `Intl.NumberFormat.format(undefined)` rendered `NaN` under the label
    "removed" — a non-number presented as a measurement, in the panel built to
    prevent that. Four green gates (vitest, tsc, eslint, the production build)
    saw none of it, because every fixture supplied the key.

    Pinned here rather than left for the renderer to discover: the review display
    (step 5) does not exist yet, and this is the fact it has to be built around.
    The REMEDY is the next test — it belongs in the contract, because no single
    default rule can be correct against this payload.
    """
    absent_rate = Coverage(selected=0, verdict="covered", rate=None).to_dict()
    real_rate = Coverage(selected=4, verdict="covered", rate=0.75).to_dict()

    assert "selected" not in absent_rate, "a zero count is omitted"
    assert "rate" not in absent_rate, "an unmeasurable share is omitted"
    # The control: both keys appear together when both carry a value, so the
    # omissions above are about VALUE, not about the fields being unreachable.
    assert real_rate["selected"] == 4
    assert real_rate["rate"] == pytest.approx(0.75)


def test_an_unreviewed_line_omits_coverage_entirely() -> None:
    """The third state on the wire, and it survives the same serialisation.

    `coverage` is a MESSAGE field declared `optional`, so its absence is a
    missing key rather than an empty object — which is what keeps "nobody looked"
    distinguishable from "a run covered nothing" after the JSON hop.
    """
    never = GetReviewStateResponse(
        coverage=None, findings=[], unavailable_reason="").to_dict()
    reviewed = GetReviewStateResponse(
        coverage=Coverage(selected=0, verdict="covered"), findings=[],
        unavailable_reason="").to_dict()

    assert "coverage" not in never
    assert "coverage" in reviewed, (
        "a run over an empty diff must still say a run happened; if this key "
        "vanished too, the two states would be one payload"
    )

def test_emitting_defaults_makes_one_rule_correct_for_every_field() -> None:
    """The contract-level fix, and the route that will serve this must use it.

    `to_dict(include_default_values=True)` turns two indistinguishable omissions
    into two distinguishable values::

        default          {'verdict': 'covered'}
        with defaults    {'selected': 0, ..., 'rate': None}

    A genuine zero becomes a number; an unmeasurable share becomes an explicit
    `null`. The reader's rule is then uniform and correct — **null means not
    measurable, a number means measured, nothing is missing** — instead of one
    rule per field that the payload gives no way to choose between.

    This is not a renderer's concern to solve later. A route serialising the
    default way hands every consumer a payload that cannot be read correctly, and
    the consumer's own type will make the gap invisible: a neighbouring session's
    `number | null` was RIGHT about the domain and wrong only because the wire
    sent `undefined` instead of `null`. With defaults emitted, that type would
    have been exactly right.
    """
    absent = Coverage(selected=0, verdict="covered", rate=None).to_dict(
        include_default_values=True)
    measured = Coverage(selected=4, verdict="covered", rate=0.75).to_dict(
        include_default_values=True)

    assert absent["selected"] == 0, "a genuine zero is a number, not a gap"
    assert absent["rate"] is None, "an unmeasurable share is null, not a gap"
    assert measured["rate"] == pytest.approx(0.75)
    # The control: with defaults emitted, NOTHING is missing — which is the
    # property that lets a single rule be right. If a key could still be absent
    # here, the reader would need the per-field rule after all.
    assert set(absent) == set(measured)

