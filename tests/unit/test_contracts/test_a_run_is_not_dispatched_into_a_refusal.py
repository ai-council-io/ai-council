"""One question, asked twice, by two services that must agree.

`ReviewBranch` sends an address and the prologue decides whether a tree can be
stood up at both ends of it. Until 2026-09-11 those were two OPINIONS: the
prologue refused an address with an unresolved end, and review-service dispatched
one anyway — because its own test said an empty watermark was fine, and the fake
measurer standing in for the prologue answered happily.

**What that cost, and why it is worse than a wasted call.** The MR sweep dispatches
a review, gets a run id back, and stamps a watermark on the strength of it. The run
then fails inside the prologue. The head is now recorded as reviewed, and the
sweep's own module docstring says what follows: an unreviewed head recorded as
reviewed is never retried. So the line is never reviewed again, silently, and the
only trace is a FAILED run nobody polls.

Measured on this deployment 2026-09-11: 24 of 74 branches carry an
`overlay_base_sha`, and the single branch with an open merge request did not.

This file is the seam. It derives the answer from the PROLOGUE — the side that
actually refuses — rather than from either party's belief about the other, which
is the only shape that could have caught the original defect: a fixture written by
the author who holds the wrong belief cannot contradict it.
"""

from __future__ import annotations

from unittest.mock import patch

import pytest
from ai_council_shared.workflows.review_groups import ReviewMaterialAddress
from orchestrator_service.workflows.review_prologue import stand_up_material

_UNRESOLVED = [
    pytest.param("", "h", id="no base — the branch has no overlay yet"),
    pytest.param("b", "", id="no head — the branch has no tip on record"),
    pytest.param("", "", id="neither — nothing was read at all"),
]


def _address(base: str, head: str) -> ReviewMaterialAddress:
    """What `_perform_branch_run` builds out of a `LineIdentity`."""
    return ReviewMaterialAddress(
        project_id="pid", repo_id="repo", base_sha=base, head_sha=head,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(("base", "head"), _UNRESOLVED)
async def test_the_prologue_refuses_a_comparison_with_an_unresolved_end(
    base: str, head: str,
) -> None:
    """The fact of record, read off the code that produces it.

    Called directly rather than through a workflow environment: the check is the
    prologue's FIRST statement and costs no activity, which is itself the point —
    the refusal is decidable from the input alone, so anything that dispatches
    into it has spent a run to be told something it could have worked out.
    """
    refusal, identity = await stand_up_material(_address(base, head))

    assert "both ends of the comparison" in refusal
    assert identity == {}


@pytest.mark.asyncio
async def test_a_resolved_pair_gets_past_that_check() -> None:
    """The positive control, without which every assertion above is vacuous.

    A prologue that refused EVERY address would satisfy the three cases above
    perfectly. Here it must NOT refuse — and the proof that it did not is that it
    went on to do real work and tripped over the missing workflow event loop. The
    exception is the evidence, not a failure.
    """
    with pytest.raises(BaseException, match="workflow event loop"):
        await stand_up_material(_address("b", "h"))


async def _prologue_refuses(address: ReviewMaterialAddress) -> bool:
    """The PROLOGUE's own answer, obtained without consulting the predicate.

    Called for every address, including the ones the predicate considers
    resolved. A resolved pair gets past the ends check and goes on to real work,
    where it trips over the missing workflow event loop — that trip is the
    evidence it did not refuse, and it is the same evidence the positive control
    above rests on. Any OTHER exception is re-raised: swallowing it would turn a
    broken prologue into a confident "did not refuse".
    """
    try:
        refusal, _ = await stand_up_material(address)
    except BaseException as exc:  # noqa: BLE001 — narrowed on the next line
        if "workflow event loop" not in str(exc):
            raise
        return False
    return bool(refusal)


@pytest.mark.asyncio
async def test_the_prologue_reads_that_predicate_rather_than_keeping_a_copy() -> None:
    """The one thing the assertions above structurally cannot see.

    They compare the prologue's behaviour against the predicate's answer — but
    the prologue now CALLS the predicate, so mutating it moves both sides
    together and they keep agreeing. Measured: setting `ends_resolved` to a
    constant reddens the three refusal cases and the positive control, and a
    "do these two agree" assertion passes through all of it. That assertion was
    a restatement of its neighbours and is gone; this is what replaced it.

    What a second copy inside the prologue would cost: nothing, until somebody
    tunes one side. Then review-service dispatches a run the prologue refuses,
    the MR sweep stamps a watermark on the run id, and the line is never
    reviewed again — the exact defect this file exists for.

    So the predicate is MOVED under the prologue's feet and the prologue is
    asked again. It must follow. The unpatched call above it is the control: an
    address that refuses in neither run would satisfy the second assertion
    vacuously.
    """
    address = _address("", "h")
    assert await _prologue_refuses(address) is True, (
        "control: today this address is refused, so the patched run below has "
        "something to change"
    )

    with patch.object(
        ReviewMaterialAddress, "ends_resolved", property(lambda _self: True),
    ):
        assert await _prologue_refuses(address) is False, (
            "the prologue refused an address the predicate now calls resolved, "
            "so it is judging by a copy of the rule rather than by the rule"
        )
