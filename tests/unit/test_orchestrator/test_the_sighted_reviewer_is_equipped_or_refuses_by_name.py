"""Equipping a review run with a tree and a graph — or refusing, by name.

`ReviewGroupsWorkflow._equip_for_sight` is the whole of design fork 16 in code: a
run either stands in a real checkout reading the knowledge base under the
project owner's grants, or it REFUSES with a sentence naming who fixes it. The
one answer it must never produce is an ordinary-looking review over material it
could not read, because nothing downstream can tell that from a real one.

## Why every test here drives the real workflow

The refusals are not a pure function. Five of the eight causes are only
knowable from an ACTIVITY's answer, and one of them is only knowable from an
activity FAILING — so a test that called `_equip_for_sight` directly would be
asserting against a hand-written stand-in for the very thing under test. These
run the workflow on a time-skipping server with the three activities mocked,
which is the seam a real run crosses.

## The discriminating property, and it is not "each branch returns a string"

A workflow that returned one sentence for every cause passes every single-cause
test below. What it fails is `test_no_two_causes_share_a_sentence`, which
collects the reasons from all eight refusals and asserts they are pairwise
distinct — the property 5.M.1.b wrote down and that a reader of the coverage
report actually depends on: "the causes of refusal are not collapsed, because
different people repair them". Four became eight when the project's facts moved into
this workflow; not one of them collapsed into another.

And a workflow that refused CORRECTLY and dispatched anyway would pass all of
those, so every refusal test also asserts that no group reached the host queue.
"""
from __future__ import annotations

import asyncio
import contextlib
from typing import Any

import pytest
from ai_council_shared.agent_job_contract import (
    AGENT_JOB_QUEUE,
    ReviewGroupInput,
    ReviewUnitInput,
)
from ai_council_shared.review_checkout import CHECKOUT_DEPTH
from ai_council_shared.workflows.review_groups import (
    ReviewGroupOutcome,
    ReviewGroupsInput,
    ReviewMaterialAddress,
)
from orchestrator_service.workflows.review_groups import ReviewGroupsWorkflow
from temporalio import activity
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

QUEUE = "test-equip-for-sight"

#: What each mocked activity answers, replaced per test.
_IDENTITY: dict[str, Any] = {}
_BASES: dict[str, Any] = {}
_TOKEN: list[str] = []
#: Raised by `resolve_review_identity` when set — the state-service outage.
_IDENTITY_RAISES: list[str] = []
#: Raised by `resolve_review_bases` when set — a transient failure that outlived
#: its three attempts, carrying the sentence the activity composed.
_BASES_RAISES: list[str] = []

#: Every group the host worker was actually asked to judge, with what it carried.
_DISPATCHED: list[ReviewGroupInput] = []
#: Activity names in call order — a refusal must not pay for work after it.
_CALLED: list[str] = []
#: Everything `resolve_review_bases` was handed, so the workflow's side of the
#: credential decision is readable: it must supply the identity to mint WITH and
#: must never supply the secret itself.
_BASES_ARGS: list[dict[str, Any]] = []
#: What `stand_up_review_checkout` answers (its `reason`), and what it was asked for.
_CHECKOUT: dict[str, str] = {}
_CHECKOUT_RAISES: list[str] = []
_CHECKOUT_ARGS: list[dict[str, Any]] = []


@activity.defn(name="resolve_review_identity")
async def mock_resolve_review_identity(
    project_id: str, repo_id: str,
) -> dict[str, str]:
    _CALLED.append("resolve_review_identity")
    if _IDENTITY_RAISES:
        raise RuntimeError(_IDENTITY_RAISES[0])
    return dict(_IDENTITY)


@activity.defn(name="resolve_review_bases")
async def mock_resolve_review_bases(
    project_id: str,
    repo_id: str,
    remote: str,
    wanted: list[str],
    owner_id: str = "",
    provider: str = "",
    provider_repo_id: str = "",
) -> dict[str, Any]:
    _CALLED.append("resolve_review_bases")
    if _BASES_RAISES:
        raise RuntimeError(_BASES_RAISES[0])
    _BASES_ARGS.append({
        "project_id": project_id,
        "repo_id": repo_id,
        "remote": remote,
        "wanted": list(wanted),
        "owner_id": owner_id,
        "provider": provider,
        "provider_repo_id": provider_repo_id,
    })
    return dict(_BASES)


@activity.defn(name="stand_up_review_checkout")
async def mock_stand_up_review_checkout(
    project_id: str, repo_id: str, sha: str, name: str, hold_seconds: float,
) -> dict[str, str]:
    _CALLED.append("stand_up_review_checkout")
    if _CHECKOUT_RAISES:
        raise RuntimeError(_CHECKOUT_RAISES[0])
    _CHECKOUT_ARGS.append({
        "project_id": project_id, "repo_id": repo_id, "sha": sha, "name": name,
        "hold_seconds": hold_seconds,
    })
    return dict(_CHECKOUT)


@activity.defn(name="mint_ingest_token")
async def mock_mint_ingest_token(
    owner_id: str, owner_role: str, company_id: str, ttl_seconds: int = 0,
) -> str:
    # The lifetime a wave's token is minted with is gated against its dispatch in
    # test_a_job_token_outlives_its_dispatch.py; here only whether a token was minted.
    del ttl_seconds
    _CALLED.append("mint_ingest_token")
    return _TOKEN[0] if _TOKEN else ""


@activity.defn(name="run_review_group")
async def mock_run_review_group(job: ReviewGroupInput) -> str:
    _DISPATCHED.append(job)
    return f"reply for {job.anchor}"


def _reset_state() -> None:
    """The healthy world, restored between cases.

    A plain function rather than only a fixture because one test below sweeps
    every cause in a single body and has to return to health between them.
    """
    _CALLED.clear()
    _BASES_ARGS.clear()
    _DISPATCHED.clear()
    _CHECKOUT.clear()
    _CHECKOUT.update({"reason": ""})
    _CHECKOUT_RAISES.clear()
    _CHECKOUT_ARGS.clear()
    _IDENTITY_RAISES.clear()
    _BASES_RAISES.clear()
    _IDENTITY.clear()
    _IDENTITY.update({
        "remote": "https://forge.example/acme/web.git",
        "remote_reason": "",
        "owner_id": "owner-1",
        "owner_role": "admin",
        "company_id": "co-1",
        "provider": "gitlab",
        "provider_repo_id": "42",
        "unknown_reason": "",
    })
    _BASES.clear()
    _BASES.update({
        "resolvable": ["base-sha", "head-sha"],
        "unresolved_reason": "",
        "unreadable_reason": "",
        "credential_reason": "",
        "deepened": False,
    })
    _TOKEN.clear()
    _TOKEN.append("a-minted-token")


@pytest.fixture(autouse=True)
def _reset() -> None:
    _reset_state()


def _group(anchor: str) -> ReviewGroupInput:
    return ReviewGroupInput(
        anchor=anchor,
        units=[ReviewUnitInput(
            path=f"{anchor}/a.py", operation="modified", hunks="@@ -1 +1 @@",
        )],
        rules=["a rule"],
    )


def _address(**overrides: str) -> ReviewMaterialAddress:
    fields: dict[str, str] = {
        "project_id": "pid",
        "repo_id": "rid",
        "base_sha": "base-sha",
        "head_sha": "head-sha",
    }
    fields.update(overrides)
    return ReviewMaterialAddress(**fields)


async def _run(
    address: ReviewMaterialAddress, *, groups: int = 2, case: str = "case",
) -> list[ReviewGroupOutcome]:
    async def _serve(w: Worker) -> None:
        with contextlib.suppress(asyncio.CancelledError):
            await w.run()

    async with await WorkflowEnvironment.start_time_skipping() as env:
        orchestrator = Worker(
            env.client,
            task_queue=QUEUE,
            workflows=[ReviewGroupsWorkflow],
            activities=[
                mock_resolve_review_identity,
                mock_resolve_review_bases,
                mock_stand_up_review_checkout,
                mock_mint_ingest_token,
            ],
        )
        host = Worker(
            env.client,
            task_queue=AGENT_JOB_QUEUE,
            activities=[mock_run_review_group],
        )
        tasks = [asyncio.create_task(_serve(w)) for w in (orchestrator, host)]
        try:
            return await env.client.execute_workflow(
                ReviewGroupsWorkflow.run,
                ReviewGroupsInput(
                    groups=[_group(f"d{i}") for i in range(groups)],
                    address=address,
                ),
                id=f"test-equip-{case}",
                task_queue=QUEUE,
            )
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)


# --- the equipped path --------------------------------------------------------


@pytest.mark.asyncio
async def test_every_group_carries_the_checkout_and_the_token() -> None:
    """The point of the whole block: the reviewer stands somewhere and can read.

    Asserted on what the HOST activity received, not on what the workflow
    computed — the segments and the token exist to cross that queue, and a
    workflow that equipped its local copies and dispatched the originals would
    pass any assertion made on this side of it.
    """
    outcomes = await _run(_address(), case="equipped")

    assert [o.reason for o in outcomes] == ["", ""]
    assert len(_DISPATCHED) == 2
    assert len(_CHECKOUT_ARGS) == 1, "one tree per RUN, shared by its groups"
    tree = _CHECKOUT_ARGS[0]["name"]
    assert tree, "the run's tree has no name"
    for job in _DISPATCHED:
        assert job.material_segments == ["pid", "rid"]
        assert job.checkout_segments == ["pid", "rid", tree], (
            "the reviewer was sent to a tree other than the one this run wrote"
        )
        # The worker refuses any other depth (`activities.review._checkout`), and reads
        # the number from the layout's own module — this pins the producer to it.
        assert len(job.checkout_segments) == CHECKOUT_DEPTH
        assert job.mcp_token == "a-minted-token"


@pytest.mark.asyncio
async def test_the_tree_is_the_head_held_for_the_whole_run() -> None:
    """At the head of the range, and held for as long as this run can still be
    reading it — the run's own ceiling, the same arithmetic the material sweep uses
    in place of a liveness oracle."""
    from ai_council_shared.agent_budgets import review_run_budget_seconds

    await _run(_address(), groups=3, case="tree-at-head")

    (asked,) = _CHECKOUT_ARGS
    assert (asked["project_id"], asked["repo_id"], asked["sha"]) == (
        "pid", "rid", "head-sha",
    )
    assert asked["hold_seconds"] == review_run_budget_seconds(3)
    assert _CALLED.index("stand_up_review_checkout") > _CALLED.index(
        "resolve_review_bases",
    ), "the tree was asked for before the clone it is written from was fetched"


@pytest.mark.asyncio
async def test_a_run_with_no_project_stays_blind_and_asks_for_nothing() -> None:
    """Source I4's posture, and it must cost no activity at all.

    A supplied diff has no line and no tree by construction. An empty address is
    therefore not a degraded address: nothing is resolved, nothing is minted, and
    the groups go out blind — which is the honest answer HERE and the wrong one
    on every other road.
    """
    outcomes = await _run(ReviewMaterialAddress(), case="blind")

    assert [o.reason for o in outcomes] == ["", ""]
    assert _CALLED == []
    assert [job.material_segments for job in _DISPATCHED] == [[], []]
    assert [job.mcp_token for job in _DISPATCHED] == ["", ""]


# --- one test per cause -------------------------------------------------------


async def _refusal(address: ReviewMaterialAddress, case: str) -> str:
    outcomes = await _run(address, case=case)
    reasons = {o.reason for o in outcomes}
    assert len(reasons) == 1, "one cause must produce one sentence for the run"
    reason = reasons.pop()
    assert reason, f"{case} produced no refusal"
    assert _DISPATCHED == [], (
        f"{case} refused and dispatched anyway — the model was paid for a run "
        "whose answer is already known to be unusable"
    )
    return reason


@pytest.mark.asyncio
async def test_one_end_unresolved_refuses_before_asking_anything() -> None:
    """The caller's own to fix, so it costs nothing to discover.

    Ordered first deliberately: it is decidable from the input alone, and a run
    that fetched a clone and minted a token before noticing would spend both on a
    comparison it cannot make.
    """
    reason = await _refusal(_address(head_sha=""), "one-end")
    assert _CALLED == []
    assert "both ends" in reason


@pytest.mark.asyncio
async def test_a_project_that_is_gone_is_not_an_outage() -> None:
    _IDENTITY["unknown_reason"] = "the project does not exist any more"
    reason = await _refusal(_address(), "gone")
    assert "does not exist any more" in reason
    assert "resolve_review_bases" not in _CALLED


@pytest.mark.asyncio
async def test_a_repository_with_no_clone_url_is_refused_not_guessed() -> None:
    _IDENTITY["remote"] = ""
    _IDENTITY["remote_reason"] = "repository rid carries no clone URL"
    reason = await _refusal(_address(), "no-remote")
    assert "carries no clone URL" in reason
    assert "resolve_review_bases" not in _CALLED


@pytest.mark.asyncio
async def test_an_unreadable_state_service_is_named_as_ours() -> None:
    """The cause this design CREATES, and the reason it is stated out loud.

    Resolving the project's facts inside the workflow is what makes the sighted
    posture reachable at all — and it adds a failure the caller-side version did
    not have. A run that could not read state-service must say so in our own
    words rather than reporting it as a missing owner or a missing remote, which
    would send an administrator to fix configuration that is perfectly fine.
    """
    _IDENTITY_RAISES.append("state-service is unreachable")
    reason = await _refusal(_address(), "state-down")
    assert "state-service is unreachable" in reason
    assert "resolve_review_bases" not in _CALLED


@pytest.mark.asyncio
async def test_a_checkout_that_could_not_be_built_is_named_as_ours() -> None:
    _BASES["unreadable_reason"] = "could not fetch https://forge.example: denied"
    reason = await _refusal(_address(), "unreadable")
    assert "could not fetch" in reason
    assert "mint_ingest_token" not in _CALLED


@pytest.mark.asyncio
async def test_a_checkout_missing_an_end_of_the_change_is_refused() -> None:
    _BASES["unresolved_reason"] = "head-sha is not in the clone at depth 50"
    reason = await _refusal(_address(), "unresolved")
    assert "depth 50" in reason
    assert "mint_ingest_token" not in _CALLED


@pytest.mark.asyncio
async def test_a_project_with_no_owner_has_nobody_to_read_the_graph_as() -> None:
    _IDENTITY["owner_id"] = ""
    reason = await _refusal(_address(), "no-owner")
    assert "owner" in reason
    assert "mint_ingest_token" not in _CALLED
    # Decidable from the identity answer alone, so it is decided before the
    # fetch it would have to pay for — the cost ordering this step's docstring
    # states. It is also load-bearing now that the fetch mints under this
    # owner: an empty owner would otherwise reach the mint as a machine-shaped
    # "missing identity" string and word the refusal for the wrong reader.
    assert "resolve_review_bases" not in _CALLED


@pytest.mark.asyncio
async def test_a_tree_that_could_not_be_laid_out_is_refused_with_its_reason() -> None:
    """Without the tree the reviewer would stand in nothing — which is what every
    sighted pass did until 2026-09-22 — so the run refuses rather than dispatching
    a reviewer whose prompt promises files that are not there."""
    _CHECKOUT["reason"] = "git could not write commit head-sha out for the reviewer: disk"
    reason = await _refusal(_address(), "no-tree")
    assert "git could not write commit head-sha" in reason
    assert "mint_ingest_token" not in _CALLED


@pytest.mark.asyncio
async def test_a_checkout_activity_that_died_is_refused_as_ours() -> None:
    _CHECKOUT_RAISES.append("the orchestrator lost its volume")
    reason = await _refusal(_address(), "tree-down")
    assert "the orchestrator lost its volume" in reason
    assert "mint_ingest_token" not in _CALLED


@pytest.mark.asyncio
async def test_a_token_that_was_not_minted_is_an_install_problem() -> None:
    _TOKEN.clear()
    _TOKEN.append("")
    reason = await _refusal(_address(), "no-token")
    assert "signing key" in reason


# --- the property the single-cause tests cannot see ---------------------------


@pytest.mark.asyncio
async def test_no_two_causes_share_a_sentence() -> None:
    """Ten causes, ten sentences — because different people fix them.

    Derived rather than restated: the cases are set up here and the sentences
    are read off the workflow, so collapsing any two into one message fails this
    without anyone maintaining a list of what the messages say.
    """
    cases: dict[str, tuple[ReviewMaterialAddress, dict[str, Any]]] = {
        "one-end": (_address(head_sha=""), {}),
        "gone": (_address(), {"identity": {"unknown_reason": "gone"}}),
        "no-remote": (_address(), {"identity": {"remote": ""}}),
        "state-down": (_address(), {"raises": "state-service is unreachable"}),
        "unreadable": (_address(), {"bases": {"unreadable_reason": "no fetch"}}),
        "unresolved": (_address(), {"bases": {"unresolved_reason": "no sha"}}),
        "no-owner": (_address(), {"identity": {"owner_id": ""}}),
        "no-token": (_address(), {"token": ""}),
        "no-tree": (_address(), {"checkout": "git could not write it"}),
        "tree-down": (_address(), {"checkout_raises": "volume gone"}),
    }
    seen: dict[str, str] = {}
    for name, (address, setup) in cases.items():
        _reset_state()
        _IDENTITY.update(setup.get("identity", {}))
        _BASES.update(setup.get("bases", {}))
        if "token" in setup:
            _TOKEN[:] = [setup["token"]]
        if "raises" in setup:
            _IDENTITY_RAISES.append(setup["raises"])
        if "checkout" in setup:
            _CHECKOUT["reason"] = setup["checkout"]
        if "checkout_raises" in setup:
            _CHECKOUT_RAISES.append(setup["checkout_raises"])
        seen[name] = await _refusal(address, f"distinct-{name}")

    collisions = {
        (a, b) for a in seen for b in seen if a < b and seen[a] == seen[b]
    }
    assert not collisions, (
        f"these causes came back with the SAME sentence: {sorted(collisions)}. "
        "They are fixed by different people, so a reader who cannot tell them "
        "apart is sent to the wrong system"
    )


# --- the credential the reviewer's checkout is fetched with -------------------


@pytest.mark.asyncio
async def test_the_workflow_supplies_the_identity_to_mint_with() -> None:
    """The project facts the mint needs, resolved once and passed on.

    `provider` and `provider_repo_id` come off the same `Repository` row that
    already gave `remote`, so no second read is added. Without them the activity
    cannot mint at all and every private forge repository stays refused.
    """
    await _run(_address(), case="supplies-identity")

    assert len(_BASES_ARGS) == 1
    handed = _BASES_ARGS[0]
    assert handed["owner_id"] == "owner-1"
    assert handed["provider"] == "gitlab"
    assert handed["provider_repo_id"] == "42"
    # The address the token is checked against (ADR-062 expected_host) travels
    # as the remote it already had.
    assert handed["remote"] == "https://forge.example/acme/web.git"


@pytest.mark.asyncio
async def test_no_credential_ever_crosses_the_temporal_boundary() -> None:
    """The property the rejected "mint in the workflow" design would fail.

    Every activity argument this workflow passes is written to workflow history
    as plain JSON — this deployment registers no payload codec — and the
    namespace keeps histories for 72 h. So the workflow may pass the identity to
    mint WITH, and never the secret that identity buys.

    Asserted over what was actually handed rather than over a reviewed diff: a
    later change that adds a `token` or `creds` argument fails here.
    """
    await _run(_address(), case="no-secret-crosses")

    handed = _BASES_ARGS[0]
    assert set(handed) == {
        "project_id", "repo_id", "remote", "wanted",
        "owner_id", "provider", "provider_repo_id",
    }
    for key in handed:
        assert "token" not in key
        assert "cred" not in key
        assert "secret" not in key


@pytest.mark.asyncio
async def test_a_checkout_refused_over_credentials_names_the_real_owner() -> None:
    """Cause 6, with the cause behind the cause.

    git's `could not read Username` is what a private remote says to an
    anonymous fetch, whatever actually broke. On its own it sends the reader to
    re-authorise a grant that may be perfectly healthy. The credential reason
    the activity remembered is what makes the refusal name forge-service
    instead — the analyze road's behaviour, reusing its helper rather than
    growing a second one.
    """
    _BASES["unreadable_reason"] = (
        "git fetch failed (exit=128): fatal: could not read Username"
    )
    _BASES["credential_reason"] = (
        "forge GetPushCredential failed: UNAVAILABLE: connection refused"
    )

    reason = await _refusal(_address(), "cred-named")

    assert "could not read Username" in reason
    assert "Root cause:" in reason
    assert "Next step:" in reason
    assert "forge-service" in reason
    # The verb is this road's own.
    assert "run the review again" in reason
    assert "run the analysis again" not in reason


@pytest.mark.asyncio
async def test_a_checkout_refused_with_no_credential_error_says_nothing_more() -> None:
    """The control: a root cause is added only when there IS one.

    Without this, the assertion above is satisfied by a workflow that staples
    "check forge-service" onto every checkout failure — including a repository
    that was simply deleted, whose owner then goes looking at a healthy service.
    """
    _BASES["unreadable_reason"] = "git is not installed in this image"

    reason = await _refusal(_address(), "no-cred-error")

    assert "git is not installed" in reason
    assert "Root cause:" not in reason
    assert "forge-service" not in reason


@pytest.mark.asyncio
async def test_an_exhausted_transient_failure_is_reported_verbatim() -> None:
    """The activity raised after Temporal spent its attempts.

    Only the activity knows which failure it met, and it composed the finished
    sentence before raising — the same VERBATIM treatment `unknown_reason`
    already gets, and for the same reason: completing a sentence here from a
    fragment would word someone else's cause.

    Without this branch the exhausted retry escapes `_equip_for_sight`
    altogether and fails the whole run with Temporal's own "Activity task
    failed", which names nothing and reaches no group.
    """
    _BASES_RAISES.append(
        "Council could not build the review checkout: forge-service did not "
        "answer. Nothing was reviewed\nNext step: check that it is healthy, "
        "then run the review again",
    )

    reason = await _refusal(_address(), "transient-exhausted")

    assert "forge-service did not answer" in reason
    assert "run the review again" in reason
    assert "Activity task failed" not in reason
