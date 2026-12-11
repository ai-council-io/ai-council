"""A local review (source I5) refuses in three distinguishable ways, and none reads as clean.

Source I5 is a delta measured by `git` on somebody else's machine and carried here by a
hook. Council never saw that tree, so it cannot recount the path list — it can only check
that what arrived arrived WHOLE, and say so when it did not
(review design, block B1, row I5: `knowledge/decision/dc54b694d6ab49f395b2d4c40fcff5f1`). That makes the refusal surface
load-bearing rather than cosmetic: everything Council cannot verify has to be visible as a
refusal, or it silently becomes a verdict.

The three are not a taxonomy for its own sake. Each has a DIFFERENT owner and a different
next action, and each is named in the design:

  MATERIAL_TRUNCATED    the patch disagrees with the numstat the hook sent   row I5
                        -> the hook or the transport lost content; re-send
  BASE_NOT_RESOLVED     the named base sha is not reachable in our clone     decision 9
                        -> Council must fetch deeper, or the sha is wrong
  INSUFFICIENT_GRANTS   the owner's grants do not cover the context needed   decision 16
                        -> an admin grants access; nobody re-sends anything

Collapsing any two of them tells the reader to do the wrong thing. The load-bearing
assertion is the last class: a refusal must never be representable as a review that found
nothing, because that is the shape in which 100% coverage is achieved by refusing on every
group (block B1, decision 2 — the same entry as row I5).
"""

from __future__ import annotations

from collections.abc import Callable

import pytest
from mcp_server.tools.local_review import (
    AcceptedMaterial,
    LocalReviewRefusedError,
    Refusal,
    accept_material,
)

_PATCH = (
    "diff --git a/app/one.py b/app/one.py\n"
    "--- a/app/one.py\n"
    "+++ b/app/one.py\n"
    "@@ -1,2 +1,3 @@\n"
    " keep\n"
    "+added\n"
    "-removed\n"
)
#: What `git diff --numstat` reported on the developer's machine for that patch.
_NUMSTAT = "1\t1\tapp/one.py\n"
#: The same numstat claiming a second file the patch does not carry — the shape a lost
#: chunk produces, and the only truncation Council can actually see.
_NUMSTAT_CLAIMING_MORE = "1\t1\tapp/one.py\n5\t0\tapp/two.py\n"


def _accept(
    *,
    patch: str = _PATCH,
    numstat: str = _NUMSTAT,
    base_sha: str = "abc123",
    resolvable_shas: frozenset[str] = frozenset({"abc123"}),
    granted: bool = True,
) -> AcceptedMaterial:
    """Healthy material, with exactly one thing overridden per test.

    Typed rather than `**kwargs: object`: a wide type on an unpacked dict moves the error
    onto every parameter of the call and hides which one is wrong — the same class the base
    records for `**kwargs: str` in `finding_identity`'s tests, and the reason this file's
    first draft cost three pyright errors.
    """
    return accept_material(
        patch=patch,
        numstat=numstat,
        base_sha=base_sha,
        resolvable_shas=resolvable_shas,
        granted=granted,
    )


#: The three broken inputs, each paired with the refusal it must produce. A callable rather
#: than a kwargs dict so the call stays typed all the way into `accept_material`.
_BROKEN: list[tuple[str, Callable[[], AcceptedMaterial], Refusal]] = [
    (
        "numstat claims a file the patch lacks",
        lambda: _accept(numstat=_NUMSTAT_CLAIMING_MORE),
        Refusal.MATERIAL_TRUNCATED,
    ),
    (
        "base sha is not in our clone",
        lambda: _accept(base_sha="deadbee", resolvable_shas=frozenset()),
        Refusal.BASE_NOT_RESOLVED,
    ),
    (
        "owner grants do not cover the context",
        lambda: _accept(granted=False),
        Refusal.INSUFFICIENT_GRANTS,
    ),
]
_IDS = [case[0] for case in _BROKEN]


class TestTheHappyPathIsReachable:
    """Positive control. Without it every refusal test passes on a function that always refuses."""

    def test_material_that_agrees_is_accepted(self) -> None:
        material = _accept()
        # The OPERATION is asserted, not just the path: it is read on the far side
        # by `review_service.domain.run._absent_from_the_base`, and this road used
        # to hardcode it, which made that predicate unanswerable on every input.
        assert [(f.operation, f.path, f.previous_path) for f in material.files] == [
            ("modified", "app/one.py", ""),
        ]
        assert material.added == 1
        assert material.removed == 1


class TestThreeDistinguishableRefusals:
    def test_a_patch_that_disagrees_with_its_numstat_is_truncated(self) -> None:
        with pytest.raises(LocalReviewRefusedError) as caught:
            _accept(numstat=_NUMSTAT_CLAIMING_MORE)
        assert caught.value.refusal is Refusal.MATERIAL_TRUNCATED
        # The cause must name what is missing — "truncated" alone sends nobody anywhere.
        assert "app/two.py" in caught.value.detail

    def test_an_unreachable_base_is_not_resolved(self) -> None:
        with pytest.raises(LocalReviewRefusedError) as caught:
            _accept(base_sha="deadbee", resolvable_shas=frozenset())
        assert caught.value.refusal is Refusal.BASE_NOT_RESOLVED
        # Decision 9: the refusal names the sha it could not reach.
        assert "deadbee" in caught.value.detail

    def test_missing_grants_refuse_rather_than_review_an_empty_context(self) -> None:
        with pytest.raises(LocalReviewRefusedError) as caught:
            _accept(granted=False)
        assert caught.value.refusal is Refusal.INSUFFICIENT_GRANTS

    @pytest.mark.parametrize(("label", "call", "expected"), _BROKEN, ids=_IDS)
    def test_each_refusal_is_a_different_value(
        self, label: str, call: Callable[[], AcceptedMaterial], expected: Refusal,
    ) -> None:
        """Distinguishable means three VALUES, not three sentences.

        A caller branching on the reason must not have to parse prose, and a reader
        counting refusals by cause must not merge two owners into one bucket.
        """
        with pytest.raises(LocalReviewRefusedError) as caught:
            call()
        assert caught.value.refusal is expected, label

    def test_the_three_produce_three_distinct_values(self) -> None:
        """Not merely 'each is correct' — no two of them collapse onto one value."""
        seen: set[Refusal] = set()
        for _label, call, _expected in _BROKEN:
            with pytest.raises(LocalReviewRefusedError) as caught:
                call()
            seen.add(caught.value.refusal)
        assert len(seen) == len(_BROKEN)


class TestARefusalIsNeverACleanReview:
    """The load-bearing property, and the reason the taxonomy exists at all.

    Block B1, decision 2: if a refused group is recorded as "checked, nothing to say", then 100%
    coverage is reachable by refusing on every group. The project has already measured
    exactly this once — a mentor that declined to look was reported as a clean review.
    """

    @pytest.mark.parametrize(("label", "call", "expected"), _BROKEN, ids=_IDS)
    def test_a_refusal_raises_rather_than_returning_empty_material(
        self, label: str, call: Callable[[], AcceptedMaterial], expected: Refusal,
    ) -> None:
        with pytest.raises(LocalReviewRefusedError):
            call()

    @pytest.mark.parametrize(("label", "call", "expected"), _BROKEN, ids=_IDS)
    def test_every_refusal_carries_a_cause(
        self, label: str, call: Callable[[], AcceptedMaterial], expected: Refusal,
    ) -> None:
        """An unnamed refusal is a refusal the reader cannot act on."""
        with pytest.raises(LocalReviewRefusedError) as caught:
            call()
        assert caught.value.detail.strip(), f"{expected} carries no cause"

    def test_the_enum_has_no_unnamed_member(self) -> None:
        """A fourth refusal must be added deliberately, not fall out of a default.

        Derived from the enum rather than restated as a list, so adding a member fails here
        until its meaning is decided AND a broken input is added to `_BROKEN` — the
        registry rule applied to a taxonomy.
        """
        assert [r.name for r in Refusal] == [
            "MATERIAL_TRUNCATED",
            "BASE_NOT_RESOLVED",
            "INSUFFICIENT_GRANTS",
        ]
        assert len(_BROKEN) == len(Refusal), (
            "every refusal needs an input that produces it; a member with no broken input "
            "is a value nothing can ever return"
        )
