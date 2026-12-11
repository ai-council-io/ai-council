"""A rule identity that carries no content hash is inexpressible, not tolerated.

`rules` used to be `tuple[str, ...]`, documented as "fqn plus content hash" and
enforcing neither half. A caller assembling tokens from graph-service's DELIVERY
queries would have produced `convention/no-smart-gateway` — an address with no
hash — and the fingerprint would have signed it without complaint. Two versions of
one rule then hash identically, the stored verdict is reused, and the unit is
reported covered against a rule that no longer says what it said.

**Not hypothetical, and the measurement is why this file exists.** Measured
2026-09-01 by importing graph-service's convention module and reading its query
constants — twenty of them, classified by what each projects and what each filters::

    project the body AND filter by audience   5    <- the delivery queries
    of those, projecting content_hash         0
    project content_hash                      3    LIST_ / GET_ / _IMPORT_
    of those, filtering by audience           0

    intersection (filter ∩ hash)              EMPTY
    control (body ∩ filter)                   5    <- non-zero: the instrument sees

On the live graph all 445 conventions carry a `content_hash`, so the property is
fully populated and simply not asked for — which is AF-31's exact shape one label
across: there, a listing projection omitted the same field and 354 stored verdicts
signed as `sha256("")`.

With the hash required, the first caller to assemble a rule set cannot express a
rule it could not read. It has to refuse, and the refusal names the cause.
"""

from __future__ import annotations

import pytest
from review_service.domain.unit_identity import (
    OverlayWatermark,
    ReviewerIdentity,
    RuleIdentity,
    fingerprint,
    unit_key,
)

_REVIEWER = ReviewerIdentity(reviewer_class="conventions", prompt_text="Judge it.")
_OVERLAY = OverlayWatermark(tip_sha="tip", base_sha="base")


def _fp(rules: tuple[RuleIdentity, ...]) -> str:
    result = fingerprint(
        key=unit_key("modified", "src/gateway.py"),
        material="@@ -1 +1 @@\n-a\n+b\n",
        rules=rules,
        reviewer=_REVIEWER,
        group_anchor="src",
        overlay=_OVERLAY,
    )
    assert not result.unusable_reason, result.unusable_reason
    return result.value


# --- the discriminating input ------------------------------------------------


def test_two_versions_of_one_rule_do_not_share_a_fingerprint() -> None:
    """The whole point, on the axis a bare address cannot express.

    Same rule, same binding, same everything — only the TEXT moved. An identity
    that carried the address alone would return one value here, and every other
    assertion in the suite would still pass: the addresses really are different
    between different rules, so nothing else notices.
    """
    before = RuleIdentity(fqn="convention/no-smart-gateway", content_hash="h1")
    after = RuleIdentity(fqn="convention/no-smart-gateway", content_hash="h2")

    assert _fp((before,)) != _fp((after,))


def test_the_same_rule_signs_the_same_way_twice() -> None:
    """The control. A fingerprint that moved on every call would satisfy the test
    above by staling everything, always — which is the failure mode that makes
    reuse impossible while looking maximally safe."""
    rule = RuleIdentity(fqn="convention/tdd", content_hash="h9")

    assert _fp((rule,)) == _fp((rule,))


# --- the refusals ------------------------------------------------------------


@pytest.mark.parametrize("content_hash", ["", "   "])
def test_a_rule_with_no_content_hash_cannot_be_built(content_hash: str) -> None:
    """Refused at CONSTRUCTION, not at signing.

    Refusing later would leave the wrong value expressible in every intermediate
    collection — assembled, passed around, logged — and only the last hop would
    object. Here the caller cannot hold one at all, so the missing projection
    surfaces where it is read rather than where it is used.
    """
    with pytest.raises(ValueError, match="carries no content hash"):
        RuleIdentity(fqn="convention/x", content_hash=content_hash)


@pytest.mark.parametrize("fqn", ["", "  "])
def test_a_rule_with_no_address_cannot_be_built(fqn: str) -> None:
    """The other half, tested separately because an implementation guarding only
    the hash passes every test above — the interesting half is the one whose
    absence is easy to produce, and both are."""
    with pytest.raises(ValueError, match="needs an address"):
        RuleIdentity(fqn=fqn, content_hash="h1")


@pytest.mark.parametrize("field", ["fqn", "content_hash"])
def test_a_rule_may_not_carry_the_join_separator(field: str) -> None:
    """A value containing the separator could impersonate a different input set.

    The fingerprint joins its parts with one character; a rule carrying it splits
    into two where the reader expects one, so a crafted rule identity could make
    a unit hash as though it had been reviewed under different conditions.
    """
    parts = {"fqn": "convention/x", "content_hash": "h1"}
    parts[field] = parts[field] + "\x1f" + "smuggled"

    with pytest.raises(ValueError, match="may not contain"):
        RuleIdentity(**parts)


def test_the_token_carries_both_halves() -> None:
    """What actually reaches the hash.

    Asserted because the refusals above are satisfied by an implementation that
    validates both fields and then signs the address alone — every construction
    test stays green and the discriminating test at the top is the only thing
    that moves. Two assertions on one property is cheaper than relying on that.
    """
    token = RuleIdentity(fqn="convention/x", content_hash="h1").token()

    assert "convention/x" in token
    assert "h1" in token
