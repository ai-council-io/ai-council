"""Moving one input stales EXACTLY the units it reaches — no more, no fewer.

The sibling file proves each axis on a single unit: shift the prompt, the unit
goes stale. That is necessary and it cannot show SCOPE, which is the property the
plan's headline acceptance is about::

    a rule            -> exactly the units that rule applies to
    the prompt        -> every unit, it is one text for all of them
    a reviewer class  -> exactly the units reviewed by that class
    the overlay       -> every unit of the line, it is a fact about the line

A single-unit test is green under an implementation that stales EVERYTHING on any
change — which would make reuse impossible while every "X stales the unit"
assertion still passed. The control below is what separates the two, and it is
the load-bearing test in this file rather than a formality.

**No caller exists yet.** These are properties of the fingerprint over a
population a run will build; the run is step 5. What they pin today is the
contract the caller must satisfy — per-unit applicable rules rather than a
project-wide set — so the later step wires rather than decides.
"""

from __future__ import annotations

from review_service.domain.unit_identity import (
    OverlayWatermark,
    ReviewerIdentity,
    RuleIdentity,
    fingerprint,
    unit_key,
)

_GATEWAY_RULE = RuleIdentity(fqn="convention/no-smart-gateway", content_hash="h1")
_TDD_RULE = RuleIdentity(fqn="convention/tdd", content_hash="h2")

_CONVENTIONS = ReviewerIdentity(
    reviewer_class="conventions",
    prompt_text="Judge this hunk against the rules below.",
)
_SECURITY = ReviewerIdentity(
    reviewer_class="security",
    prompt_text="Judge this hunk against the rules below.",
)
_OVERLAY = OverlayWatermark(tip_sha="tip-aaa", base_sha="base-bbb")

#: Four units of one line. `gateway.py` and `routes.py` carry the gateway rule;
#: `tdd_helper.py` carries only the TDD rule; `security.py` is reviewed by a
#: different class. Every axis below reaches a DIFFERENT subset of these four,
#: which is what makes "exactly" checkable at all.
_POPULATION: dict[str, tuple[RuleIdentity, ...]] = {
    "gateway.py": (_GATEWAY_RULE, _TDD_RULE),
    "routes.py": (_GATEWAY_RULE,),
    "tdd_helper.py": (_TDD_RULE,),
    "security.py": (_TDD_RULE,),
}
_REVIEWED_BY_SECURITY = {"security.py"}


def _sign(
    *,
    rules: dict[str, tuple[RuleIdentity, ...]] | None = None,
    conventions: ReviewerIdentity = _CONVENTIONS,
    security: ReviewerIdentity = _SECURITY,
    overlay: OverlayWatermark = _OVERLAY,
) -> dict[str, str]:
    """Fingerprint every unit of the population under one set of inputs."""
    applicable = rules if rules is not None else _POPULATION
    signed: dict[str, str] = {}
    for path, unit_rules in applicable.items():
        result = fingerprint(
            key=unit_key("modified", f"services/api/{path}"),
            material=f"@@ -1 +1 @@\n-old\n+new {path}\n",
            rules=unit_rules,
            reviewer=security if path in _REVIEWED_BY_SECURITY else conventions,
            group_anchor="services/api",
            overlay=overlay,
        )
        assert not result.unusable_reason, result.unusable_reason
        signed[path] = result.value
    return signed


def _moved(before: dict[str, str], after: dict[str, str]) -> set[str]:
    return {path for path, value in before.items() if after[path] != value}


# --- the control, without which every assertion below is vacuous ------------


def test_nothing_moves_when_nothing_moves() -> None:
    """The load-bearing control.

    An implementation whose fingerprint changed on every call — a timestamp, a
    nonce, a dict iteration order — would satisfy every "exactly these went
    stale" assertion in this file by staling everything, always. This is the only
    test that notices, and it is why it comes first.
    """
    assert _moved(_sign(), _sign()) == set()


def test_the_units_are_distinguishable_from_each_other() -> None:
    """The second control: a fingerprint ignoring its inputs entirely would give
    all four units one value, and "exactly two moved" could never be measured
    because there would be nothing to compare."""
    signed = _sign()

    assert len(set(signed.values())) == len(_POPULATION)


# --- a rule reaches exactly the units it applies to -------------------------


def test_editing_a_rule_stales_exactly_the_units_it_is_bound_to() -> None:
    """The plan's headline, and the reason the caller must pass PER-UNIT rules.

    A fingerprint signed with the project's whole rule set would pass every
    single-unit test in the sibling file and stale all four here — turning "edit
    one rule, re-review ten files" into "edit one rule, re-review everything",
    which is the cost the reconciliation exists to avoid.
    """
    edited = {
        path: tuple(
            RuleIdentity(fqn="convention/no-smart-gateway", content_hash="EDITED")
            if rule == _GATEWAY_RULE else rule
            for rule in rules
        )
        for path, rules in _POPULATION.items()
    }

    assert _moved(_sign(), _sign(rules=edited)) == {"gateway.py", "routes.py"}


def test_a_rule_nobody_is_bound_to_stales_nothing() -> None:
    """A rule edited somewhere else in the project reaches none of these units.

    The discriminating input for the scoping: an implementation that stales on
    "some rule changed" rather than on "MY rules changed" is green on the test
    above — two units really did move — and wrong here.
    """
    assert _moved(_sign(), _sign(rules=_POPULATION)) == set()


# --- the prompt is one text, so it reaches everything -----------------------


def test_changing_the_prompt_stales_every_unit() -> None:
    reworded = ReviewerIdentity(
        reviewer_class="conventions",
        prompt_text="Judge this hunk against the rules below. Be brief.",
    )
    security_reworded = ReviewerIdentity(
        reviewer_class="security",
        prompt_text="Judge this hunk against the rules below. Be brief.",
    )

    moved = _moved(
        _sign(), _sign(conventions=reworded, security=security_reworded))

    assert moved == set(_POPULATION)


# --- a reviewer class reaches exactly its own units -------------------------


def test_changing_one_reviewer_class_stales_only_its_units() -> None:
    """Two classes review one line; renaming one must not invalidate the other's
    verdicts. Without the class in the fingerprint the two share an identity, and
    a verdict from one would be reused for the other."""
    renamed = ReviewerIdentity(
        reviewer_class="security-v2", prompt_text=_SECURITY.prompt_text)

    assert _moved(_sign(), _sign(security=renamed)) == _REVIEWED_BY_SECURITY


# --- the overlay is a fact about the LINE, so it reaches everything ---------


def test_an_overlay_recompute_stales_the_whole_line() -> None:
    """The most mobile axis, and the one that moves with nobody's edit.

    The overlay is recomputed by a sweep on its own schedule, so the diff can
    stand still while the graph under it moves. The direction is deliberate:
    this OVER-invalidates — a recompute that changed nothing still stales the
    line — and that is the safe side, chosen twice before in this project.
    """
    recomputed = OverlayWatermark(tip_sha="tip-CCC", base_sha="base-bbb")

    assert _moved(_sign(), _sign(overlay=recomputed)) == set(_POPULATION)


def test_the_base_half_of_the_watermark_reaches_everything_too() -> None:
    """The pair's second half, and the one AF-66 lost: a branch can stand still
    for a month while its base moves a hundred commits, and every answer about
    it looks fresh. Tested separately because a fingerprint carrying only the tip
    passes the test above."""
    rebased = OverlayWatermark(tip_sha="tip-aaa", base_sha="base-CCC")

    assert _moved(_sign(), _sign(overlay=rebased)) == set(_POPULATION)


# --- the axes do not bleed into one another ---------------------------------


def test_two_axes_moving_together_stale_the_union_not_more() -> None:
    """Composition, asserted because the interesting failure is an implementation
    that stales everything as soon as more than one input moves — which would
    look correct on every single-axis test above."""
    edited = {
        path: tuple(
            RuleIdentity(fqn="convention/no-smart-gateway", content_hash="EDITED")
            if rule == _GATEWAY_RULE else rule
            for rule in rules
        )
        for path, rules in _POPULATION.items()
    }
    renamed = ReviewerIdentity(
        reviewer_class="security-v2", prompt_text=_SECURITY.prompt_text)

    moved = _moved(_sign(), _sign(rules=edited, security=renamed))

    assert moved == {"gateway.py", "routes.py"} | _REVIEWED_BY_SECURITY
