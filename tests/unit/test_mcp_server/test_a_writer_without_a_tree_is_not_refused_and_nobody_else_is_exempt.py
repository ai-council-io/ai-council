"""A caller with no working tree is told apart from one whose tree nobody measured.

Since HK-D25 neither is refused a NEW entry (`unmeasured_write`): both are written as knowledge of the project and
marked, and only the unmeasured caller who codes elsewhere is held. The distinction below still decides two things —
the mark's reason, and the MOVE refusal, which a treeless caller gets in its own words and an unmeasured one as
"Branch unknown" (`branch_placement._move_refusal`). What follows is its history.

The branch refusal exists because a knowledge anchor is set at creation and never
revised, so an unmeasured branch must never be guessed at. For a caller who HAS a
tree that is right, and both of its remedies are performable: edit a file, or
close the second checkout.

An ADR-055 host job has no tree and no hooks, so neither remedy exists — and on
2026-09-08 four ticket-distill runs read the refusal as an instruction anyway.
They ran `git init` in their scratch directory, wrote files into unrelated
repositories on the operator's disk to make the hook fire, and two of them
POSTed the gateway's `context-for-path` by hand with their own bearer token to
manufacture the observation. The next `store_knowledge` then succeeded, reporting
the fabricated value as "git in your working tree".

So the fix has two halves and this file holds the first: such a caller is not
refused, its entry binds to the project's default branches — where a ticket
belongs, and where all 110 anchored distill notes already sit — and the receipt
says so out loud rather than letting a default happen quietly.

**The second half is the negative control below**, and it is the one that must
never go green by accident: an ordinary caller with nothing measured is still
refused. An exemption that leaked to ordinary sessions would be worse than the
defect it fixes, because those sessions DO have a branch and would silently stop
being filed on it.
"""

from __future__ import annotations

import pytest
from mcp_server.tools.branch_anchors import resolve_anchors
from mcp_server.tools.branch_placement import _branch_refusal

from tests.unit.gateway_double import gateway_double, refusals_recorded
from tests.unit.mcp_caller import calling_as

_PROJECT = "proj-1"

#: What the gateway answers a caller whose token carries the claim.
_TREELESS = {
    "branch": "", "observed_at": None, "age_seconds": None,
    "source": "", "candidates": [], "treeless": True,
}

#: What it answers an ordinary caller whose tree nobody has measured.
_NOTHING_MEASURED = {
    "branch": "", "observed_at": None, "age_seconds": None,
    "source": "", "candidates": [],
}

#: A project that HAS branches — the state in which an unmeasured branch is
#: refused. Without it the ordinary caller would bind to the defaults for an
#: unrelated reason and the control below would prove nothing.
_HAS_BRANCHES = {"branches": [{"name": "develop", "repo_id": "repo-1"}]}


@pytest.mark.asyncio
async def test_a_treeless_caller_is_not_refused() -> None:
    client = gateway_double(get_session_branch=_TREELESS)

    with calling_as(session_id="s-1"):
        resolution = await resolve_anchors(client, _PROJECT)

    assert resolution.treeless is True
    assert resolution.branch_unknown is False
    assert resolution.anchors == []
    assert _branch_refusal(resolution) is None


@pytest.mark.asyncio
async def test_a_treeless_caller_is_answered_without_reading_the_branch_graph() -> None:
    """Decided before anything else is consulted, and the double proves it.

    `list_branches` is deliberately NOT declared here: if the road reached it, the
    double would refuse by name and the ledger would fail this test at teardown.
    That is the assertion — a caller with no tree must not have its answer shaped
    by what other trees or other branches happen to exist.
    """
    client = gateway_double(get_session_branch=_TREELESS)

    with calling_as(session_id="s-1"):
        await resolve_anchors(client, _PROJECT)

    assert refusals_recorded() == ()


@pytest.mark.asyncio
async def test_an_ordinary_caller_with_nothing_measured_is_still_refused() -> None:
    """The negative control — the row this whole change must not break.

    Same project, same empty measurement, one difference: no claim. The refusal
    stands, and it still names a remedy this caller can actually perform.
    """
    client = gateway_double(
        get_session_branch=_NOTHING_MEASURED, list_branches=_HAS_BRANCHES,
    )

    with calling_as(session_id="s-1"):
        resolution = await resolve_anchors(client, _PROJECT)

    assert resolution.treeless is False
    assert resolution.branch_unknown is True
    refusal = _branch_refusal(resolution)
    assert refusal is not None
    assert "Branch unknown" in refusal


@pytest.mark.asyncio
async def test_a_gateway_that_cannot_answer_is_a_refusal_not_an_exemption() -> None:
    """An outage must not be read as "this caller has no tree".

    The two arrive at the same place — an empty branch — and mean opposite things.
    Collapsing them would turn every gateway blip into a silent default-branch
    write for callers who do have a branch.
    """
    client = gateway_double(
        get_session_branch=RuntimeError("gateway down"), list_branches=_HAS_BRANCHES,
    )

    with calling_as(session_id="s-1"):
        resolution = await resolve_anchors(client, _PROJECT)

    assert resolution.treeless is False
    assert resolution.branch_unknown is True
