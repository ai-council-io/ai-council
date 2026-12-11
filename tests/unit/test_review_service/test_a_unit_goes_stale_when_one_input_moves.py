"""A review unit has TWO identities, and they answer different questions.

``UnitKey``      — what this unit IS, so coverage survives an edit.
``Fingerprint``  — whether a stored result still applies.

The tests below are shaped by one observation from the design: **"byte-identical
diff → everything is reused" cannot fail on a wrong fingerprint.** That input is
exactly where a fingerprint ignoring rules, prompt, reviewer class, group anchor
or overlay watermark behaves identically to a correct one. The discriminating
input is the opposite — the same diff with ONE input moved — so every axis below
gets its own test.

The overlay axis gets TWO, because an overlay is a relation between two commits
and only one of them used to be recorded (AF-66). A fingerprint carrying the
branch tip alone would repeat that defect one level up.
"""

from __future__ import annotations

import dataclasses

import pytest
from review_service.domain import unit_identity as ui
from review_service.domain.unit_identity import (
    OverlayWatermark,
    ReviewerIdentity,
    ReviewUnit,
    RuleIdentity,
    UnitKey,
    fingerprint,
    unit_key,
)

_REVIEWER = ReviewerIdentity(
    reviewer_class="conventions",
    prompt_text="Judge this hunk against the rules below.",
)
_OVERLAY = OverlayWatermark(tip_sha="tip-aaa", base_sha="base-bbb")


_GATEWAY = RuleIdentity(fqn="convention/no-smart-gateway", content_hash="h1")
_TDD = RuleIdentity(fqn="convention/tdd", content_hash="h2")
#: The same rule with its TEXT changed — the only axis that must move a
#: fingerprint while the address stays put.
_TDD_EDITED = RuleIdentity(fqn="convention/tdd", content_hash="CHANGED")


def _inputs(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "key": unit_key("modified", "services/api/main.py"),
        "material": "@@ -1 +1 @@\n-old\n+new\n",
        "rules": (_GATEWAY, _TDD),
        "reviewer": _REVIEWER,
        "group_anchor": "services/api",
        "overlay": _OVERLAY,
    }
    base.update(overrides)
    return base


def _fp(**overrides: object) -> str:
    result = fingerprint(**_inputs(**overrides))  # type: ignore[arg-type]
    assert not result.unusable_reason, result.unusable_reason
    return result.value


# --- the key: identity that survives an edit --------------------------------


def test_the_key_ignores_content_entirely() -> None:
    """Coverage must not reset every time somebody edits the file.

    A content-derived key makes each edit a brand-new unit, so nothing is ever
    'already reviewed' and the reuse bucket stays empty forever.
    """
    assert unit_key("modified", "a/b.py") == unit_key("modified", "a/b.py")


def test_the_key_carries_nothing_but_operation_and_current_path() -> None:
    """Structural, because the interesting failure is a future ADDITION.

    Keying on the (old, new) pair — which is what a diff item's identity
    naturally is — gives one and the same content two different keys depending
    on whether it arrived as a rename or an addition, so a refactor that renames
    a thousand untouched files re-reviews all thousand. The temptation to add
    ``old_path`` here is real; this is what refuses it.

    Asserting `"old.py" not in key.token()` would NOT: `unit_key` takes no old
    path, so that passes on every implementation, including one with the field.
    """
    assert {f.name for f in dataclasses.fields(UnitKey)} == {"operation", "path"}


def test_the_old_path_travels_beside_the_unit_as_a_search_attribute() -> None:
    """A rename with no content change must land in REUSED, not in CHECKED —
    which needs the old path SOMEWHERE, just not in the identity."""
    renamed = ReviewUnit(
        key=unit_key("modified", "services/api/new.py"),
        previous_path="services/api/old.py",
    )
    assert renamed.lookup_paths() == ("services/api/new.py", "services/api/old.py")
    # ... and a unit that was not renamed does not look twice.
    plain = ReviewUnit(key=unit_key("modified", "services/api/new.py"))
    assert plain.lookup_paths() == ("services/api/new.py",)
    # ... nor does one whose "previous" path is its own.
    same = ReviewUnit(
        key=unit_key("modified", "a.py"), previous_path="a.py")
    assert same.lookup_paths() == ("a.py",)


@pytest.mark.parametrize(
    "raw",
    ["./services/api/main.py", "services/api/main.py", "services//api/main.py"],
)
def test_the_key_normalises_the_path(raw: str) -> None:
    assert unit_key("modified", raw) == unit_key("modified", "services/api/main.py")


def test_the_operation_is_part_of_the_key() -> None:
    """Deleting a file and adding one at the same path are different units."""
    assert unit_key("added", "a.py") != unit_key("deleted", "a.py")


# --- the positive control, without which every test below is vacuous --------


def test_two_identical_units_agree() -> None:
    """A fingerprint that returned a fresh random value would pass every
    'differs' test below and reuse NOTHING. This is the row that catches it."""
    assert _fp() == _fp()


# --- one input moved at a time ----------------------------------------------


def test_editing_an_applicable_rule_stales_the_unit() -> None:
    assert _fp() != _fp(rules=(_GATEWAY, _TDD_EDITED))


def test_a_rule_that_stops_applying_stales_the_unit() -> None:
    assert _fp() != _fp(rules=(_GATEWAY,))


def test_rule_order_alone_does_not_stale_the_unit() -> None:
    """The set of applicable rules is a set. The order a query returns them in
    is not a fact about the unit, and letting it in would stale everything on
    an unrelated change to the query's ORDER BY."""
    assert _fp() == _fp(rules=(_TDD, _GATEWAY))


def test_changing_the_prompt_text_itself_stales_the_unit() -> None:
    """Folded by VALUE, following EmbeddingModel.identity: the prompt IS the
    text that reaches the model, so a declared version number could be bumped
    or not bumped independently of the text — and AF-221 measured what that
    costs (a cap outside the identity, so nothing ever looked stale)."""
    moved = dataclasses.replace(_REVIEWER, prompt_text=_REVIEWER.prompt_text + " Be brief.")
    assert _fp() != _fp(reviewer=moved)


def test_changing_the_reviewer_class_stales_the_unit() -> None:
    moved = dataclasses.replace(_REVIEWER, reviewer_class="security")
    assert _fp() != _fp(reviewer=moved)


def test_the_repository_root_is_an_anchor_and_not_an_unknown_one() -> None:
    """A file at the repository root groups under `""` — `posixpath.dirname` of
    `export_report.py` — and that is a DIRECTORY, not a missing answer.

    Read as "unknown", the root refused every fingerprint, so a root file was
    judged by the model again on every run and never reused: measured 2026-09-23
    on git_test, `review/block6-acceptance` re-run with nothing moved came back
    `reused 0 · checked 1`, `rechecked_because` "the group anchor is unknown".
    Unknown is `None` now, and only `None` refuses.
    """
    root = fingerprint(**_inputs(  # type: ignore[arg-type]
        key=unit_key("added", "export_report.py"), group_anchor="",
    ))
    assert not root.unusable_reason, root.unusable_reason
    assert root.value

    unknown = fingerprint(**_inputs(  # type: ignore[arg-type]
        key=unit_key("added", "export_report.py"), group_anchor=None,
    ))
    assert unknown.unusable_reason and not unknown.value, (
        "the control: an anchor nobody could name must still refuse"
    )
    # The root is its own place, not an alias of any named directory.
    assert root.value != _fp(key=unit_key("added", "export_report.py"),
                             group_anchor="services")


def test_changing_the_group_anchor_stales_the_unit() -> None:
    """A finding depends on what the reviewer saw NEXT TO the unit, so a
    regrouping must not leave results obtained under a different context."""
    assert _fp() != _fp(group_anchor="services")


def test_changing_the_material_stales_the_unit() -> None:
    """What the unit is judged ON. The caller names it — git's blob sha and mode
    where a repository can be asked, the diff text where one was handed over — so
    this axis is stated as an opaque identity rather than as hunks."""
    assert _fp() != _fp(material="@@ -1 +1 @@\n-old\n+other\n")


def test_an_overlay_recompute_of_the_branch_tip_stales_the_unit() -> None:
    assert _fp() != _fp(overlay=OverlayWatermark(tip_sha="tip-zzz", base_sha="base-bbb"))


def test_an_overlay_recompute_of_the_base_stales_the_unit() -> None:
    """AF-66 one level up: an overlay is a relation between TWO commits, and
    for a long time only the branch tip was recorded — so a branch could stand
    still while its base moved a hundred commits and nothing looked stale.
    Both halves are in the fingerprint, or that returns as a reuse bug."""
    assert _fp() != _fp(overlay=OverlayWatermark(tip_sha="tip-aaa", base_sha="base-zzz"))


def test_the_result_format_is_its_own_declared_constant() -> None:
    """The shape of a stored result — buckets, verdict kind, reader fields —
    changes without the prompt moving. Same split as rag-service's
    ``_POINT_FORMAT`` beside ``EmbeddingModel.identity``: text on the hash
    side, shape as a declared constant, and the gate patches the constant."""
    before = _fp()
    original = ui.RESULT_FORMAT
    try:
        ui.RESULT_FORMAT = "v-something-else"
        after = _fp()
    finally:
        ui.RESULT_FORMAT = original
    assert before != after


# --- the third state: unknown is never "reuse" ------------------------------


def test_unknown_rules_refuse_reuse_with_a_named_reason() -> None:
    """``None`` means the rule set could not be read — which is NOT the same as
    'no rule applies'. Hashing it as empty would make an unread unit look
    exactly like an unbound one, and the reuse would be silent."""
    result = fingerprint(**_inputs(rules=None))  # type: ignore[arg-type]
    assert not result.value
    assert "rules" in result.unusable_reason


def test_no_applicable_rules_is_a_fact_and_resolves() -> None:
    """The other side of the tri-state, and the control for the test above:
    a file no rule binds to is a perfectly reviewable unit."""
    result = fingerprint(**_inputs(rules=()))  # type: ignore[arg-type]
    assert result.value
    assert not result.unusable_reason
    assert result.value != _fp()  # ... and it is not the same unit as a bound one


@pytest.mark.parametrize(
    ("overrides", "expected_word"),
    [
        ({"overlay": OverlayWatermark(tip_sha="", base_sha="base-bbb")}, "overlay"),
        ({"overlay": OverlayWatermark(tip_sha="tip-aaa", base_sha="")}, "overlay"),
        ({"reviewer": ReviewerIdentity(reviewer_class="", prompt_text="p")}, "reviewer"),
        ({"reviewer": ReviewerIdentity(reviewer_class="c", prompt_text="")}, "prompt"),
        ({"group_anchor": None}, "anchor"),
        ({"key": UnitKey(operation="", path="a.py")}, "operation"),
        ({"key": UnitKey(operation="modified", path="")}, "path"),
    ],
)
def test_an_unresolved_input_refuses_rather_than_hashing_a_blank(
    overrides: dict[str, object], expected_word: str,
) -> None:
    """Hashing an unknown as "" makes two DIFFERENT unknowns collide, and the
    collision reads as 'already reviewed'. Every refusal names its input, so
    the report can say why a unit was not reused instead of silently checking
    it again — or worse, silently not checking it."""
    result = fingerprint(**_inputs(**overrides))  # type: ignore[arg-type]
    assert not result.value
    assert expected_word in result.unusable_reason.lower()


def test_a_refusal_never_yields_a_usable_value() -> None:
    """The one invariant a caller may lean on: `value` and `unusable_reason`
    are never both set, so `if result.value:` cannot reuse a broken identity.

    The refusal is asserted FIRST, on purpose. Checking only the exclusivity
    passes vacuously on an implementation that never refuses at all — measured:
    a mutation hashing unknown rules as empty left this test green.
    """
    for overrides in ({"rules": None}, {"group_anchor": None}):
        result = fingerprint(**_inputs(**overrides))  # type: ignore[arg-type]
        assert result.unusable_reason, f"{overrides} must refuse, not resolve"
        assert not result.value
