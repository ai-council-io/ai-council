"""The identity the workflow reads is the identity the checkout mints against.

The sibling gate `test_every_road_to_the_review_checkout_carries_its_identity`
answers a DIFFERENT question: that the arguments are PRESENT at the call site.
It is a walk over the AST, so it cannot see whether anything real travels in
them — a workflow passing three empty strings satisfies it completely.

That distinction is not academic here. The defect this pair exists for was
exactly a shape where the plumbing looked right one layer up: the activity
accepts an identity, the sighted road supplies one, and the road
`review_local_changes` travels stopped at `wanted`. Declaring a key and
carrying a value are two questions, and they need two instruments.

So this file runs the workflow against a real Temporal test environment with
both activities doubled, and asserts what ARRIVED.

## The ADDRESS is the identity's too (2026-09-22)

Until then the check fetched the remote the CALLER sent. The identity it read was used
for three arguments and its own address was thrown away, so two roads to one clone
disagreed about where the repository lives: the sighted prologue fetched the address
Council recorded, this road fetched whatever the developer's checkout called its origin.
Measured live the same morning: a LOCAL project whose checkout's origin is a private
GitLab repository — the review asked GitLab, anonymously, for a commit sitting in the
mounted `/projects` tree, and the developer was told "could not read Username … this is
our side". And a repository the identity could not find at all was fetched anyway, with
the finding ("this project has no repository …") computed and then dropped.

So an identity that cannot address the repository now REFUSES, as data, before anything
is fetched — the same refusal the prologue gives, from the same function.
"""
from __future__ import annotations

import asyncio
import contextlib
from typing import Any

import pytest
from orchestrator_service.workflows.resolve_review_bases import (
    ResolveReviewBasesInput,
    ResolveReviewBasesWorkflow,
)
from temporalio import activity
from temporalio.exceptions import ApplicationError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker

QUEUE = "test-resolve-review-bases"

#: What the doubled identity activity answers.
_IDENTITY: dict[str, str] = {}
#: Activity names in call order — the control for the replay branch reads this.
_CALLED: list[str] = []
#: Everything `resolve_review_bases` was handed, positionally.
_BASES_ARGS: list[tuple[Any, ...]] = []
#: What each doubled activity does instead of answering, when set.
_RAISES: dict[str, str] = {}

#: The real activity's answer shape, every key it sets
#: (`activities/review_material.py::resolve_review_bases`), so a key this workflow reads
#: is one the producer emits rather than one this file invented.
_HEALTHY_MATERIAL: dict[str, Any] = {
    "resolvable": ["sha-1"], "unresolved_reason": "", "unreadable_reason": "",
    "credential_reason": "", "deepened": False,
}
_MATERIAL: dict[str, Any] = {}


@activity.defn(name="resolve_review_identity")
async def mock_resolve_review_identity(
    project_id: str, repo_id: str,
) -> dict[str, str]:
    _CALLED.append("resolve_review_identity")
    if "resolve_review_identity" in _RAISES:
        raise ApplicationError(_RAISES["resolve_review_identity"])
    return dict(_IDENTITY)


@activity.defn(name="resolve_review_bases")
async def mock_resolve_review_bases(*args: Any) -> dict[str, Any]:
    _CALLED.append("resolve_review_bases")
    _BASES_ARGS.append(args)
    if "resolve_review_bases" in _RAISES:
        raise ApplicationError(_RAISES["resolve_review_bases"])
    return {**_HEALTHY_MATERIAL, **_MATERIAL}


async def _run(inp: ResolveReviewBasesInput, *, case: str) -> dict[str, Any]:
    async def _serve(w: Worker) -> None:
        with contextlib.suppress(asyncio.CancelledError):
            await w.run()

    _CALLED.clear()
    _BASES_ARGS.clear()
    try:
        async with await WorkflowEnvironment.start_time_skipping() as env:
            worker = Worker(
                env.client,
                task_queue=QUEUE,
                workflows=[ResolveReviewBasesWorkflow],
                activities=[mock_resolve_review_identity, mock_resolve_review_bases],
            )
            task = asyncio.create_task(_serve(worker))
            try:
                return await env.client.execute_workflow(
                    ResolveReviewBasesWorkflow.run,
                    inp,
                    id=f"test-resolve-bases-{case}",
                    task_queue=QUEUE,
                )
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
    finally:
        # Scripted per test; a leftover raise would fail the next test's activity.
        _RAISES.clear()
        _MATERIAL.clear()


def _input(**overrides: Any) -> ResolveReviewBasesInput:
    fields: dict[str, Any] = {
        "project_id": "p-1",
        "repo_id": "r-1",
        # What the servicer sends since 2026-09-22: nothing. The field survives only so
        # histories recorded before then still decode.
        "remote": "",
        "wanted": ["sha-1"],
        "resolve_identity": True,
    }
    fields.update(overrides)
    return ResolveReviewBasesInput(**fields)


#: An identity that can address its repository: a forge one, with an owner to mint as.
_ADDRESSABLE = {
    "remote": "https://forge.test/acme/api.git",
    "remote_reason": "",
    "remote_next_step": "",
    "owner_id": "owner-42",
    "owner_role": "admin",
    "company_id": "co-1",
    "provider": "gitlab",
    "provider_repo_id": "acme/api",
    "unknown_reason": "",
}


@pytest.mark.asyncio
async def test_what_the_identity_answered_is_what_the_checkout_receives() -> None:
    """The subject. Four DISTINCT values, so a positional slip cannot pass."""
    _IDENTITY.clear()
    _IDENTITY.update(_ADDRESSABLE)

    await _run(_input(remote="git@elsewhere.test:someone/fork.git"), case="carried")

    assert _CALLED == ["resolve_review_identity", "resolve_review_bases"], (
        f"the identity must be read BEFORE the fetch it pays for: {_CALLED}"
    )
    args = _BASES_ARGS[0]
    assert args[2] == "https://forge.test/acme/api.git", (
        "the checkout fetched an address other than the one Council recorded for "
        f"this repository — the caller's, which may be a fork or a local mirror: {args!r}"
    )
    assert args[4:7] == ("owner-42", "gitlab", "acme/api"), (
        "the checkout was handed something other than what the identity "
        f"answered, so the credential is minted against nothing: {args!r}"
    )


@pytest.mark.asyncio
async def test_a_local_repository_is_read_from_its_own_path() -> None:
    """The live failure's input, with the identity it SHOULD have met.

    A local project's checkout names a forge as its origin, and that forge is private:
    fetching it anonymously can only fail. The repository Council knows is the mounted
    tree, which holds the developer's base commit already.
    """
    _IDENTITY.clear()
    _IDENTITY.update({
        **_ADDRESSABLE,
        "remote": "/projects/northwind-dwh",
        "provider": "local",
        "provider_repo_id": "",
    })

    out = await _run(
        _input(remote="https://gl.example/dwh/northwind/airflow.git"), case="local",
    )

    assert _BASES_ARGS[0][2] == "/projects/northwind-dwh", (
        f"a local repository was fetched from the caller's forge: {_BASES_ARGS[0]!r}"
    )
    assert _BASES_ARGS[0][5] == "local"
    assert out["resolvable"] == ["sha-1"]
    assert out["unaddressable_reason"] == ""


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("case", "identity", "cause"),
    [
        (
            "no-such-repository",
            {"remote": "", "remote_reason": "this project has no repository with id "
             "northwind-dwh (its repositories: northwind-dwh (r-9))",
             "remote_next_step": "address one of the repositories listed"},
            "no repository with id northwind-dwh",
        ),
        (
            "project-gone",
            {"unknown_reason": "this review's project (p-1) cannot be read on this "
             "installation: NOT_FOUND. Nothing was reviewed."},
            "cannot be read on this installation",
        ),
        (
            "no-owner",
            {"owner_id": "", "owner_role": ""},
            "has no owner",
        ),
    ],
)
async def test_an_unaddressable_repository_is_refused_before_any_fetch(
    case: str, identity: dict[str, str], cause: str,
) -> None:
    """Three answers the identity can give, each of which no fetch can improve on.

    Each used to reach the fetch anyway: an unknown repository with the caller's remote,
    a vanished project with nothing, an ownerless one anonymously — and the reader was
    handed git's symptom instead of the answer already in hand.
    """
    _IDENTITY.clear()
    _IDENTITY.update({**_ADDRESSABLE, **identity})

    out = await _run(_input(remote="https://gl.example/x.git"), case=case)

    assert _CALLED == ["resolve_review_identity"], (
        f"an unaddressable repository was fetched anyway: {_CALLED}"
    )
    assert cause in out["unaddressable_reason"], out
    assert out["resolvable"] == []
    # Its OWN key: "we could not look" (unreadable) sends a developer to us, while an
    # address the project does not have sends them to the project's configuration.
    assert out["unreadable_reason"] == ""


@pytest.mark.asyncio
async def test_a_fetch_that_went_out_as_nobody_is_blamed_on_the_credential() -> None:
    """A SETTLED failure, and the key the RPC used to drop.

    The activity returns git's symptom and the credential's cause side by side. The
    sighted road composes them (the credential first); this road forwarded only git's
    `could not read Username`, so a developer whose project owner's grant had lapsed was
    told the check failed on "our side" with nothing naming the grant.
    """
    _IDENTITY.clear()
    _IDENTITY.update(_ADDRESSABLE)
    _MATERIAL.update({
        "resolvable": [],
        "unreadable_reason": "could not fetch https://forge.test/acme/api.git: "
                             "fatal: could not read Username",
        "credential_reason": "no GitLab connection for this project's owner",
    })

    out = await _run(_input(), case="settled-unreadable")

    reason = out["unreadable_reason"]
    assert "could not read Username" in reason
    assert "no GitLab connection" in reason, (
        f"the cause was in hand and did not reach the answer: {reason!r}"
    )
    assert out["unaddressable_reason"] == ""


@pytest.mark.asyncio
async def test_a_fetch_that_kept_failing_is_an_answer_not_a_failed_run() -> None:
    """A TRANSIENT failure the activity raised after composing its sentence.

    It used to fail the workflow, and the servicer wrapped what survived in "the review
    clone could not be asked: …" — a frame around a frame. Now it is the answer, word
    for word as the activity wrote it.
    """
    _IDENTITY.clear()
    _IDENTITY.update(_ADDRESSABLE)
    sentence = (
        "Council could not build the review checkout: could not fetch "
        "https://forge.test/acme/api.git: connection reset. Nothing was reviewed"
    )
    _RAISES["resolve_review_bases"] = sentence

    out = await _run(_input(), case="raised-unreadable")

    assert out["unreadable_reason"] == sentence
    assert out["resolvable"] == []


@pytest.mark.asyncio
async def test_an_identity_that_could_not_be_read_is_ours_and_nothing_is_fetched() -> None:
    """State-service down is OUR outage — not the project's configuration."""
    _RAISES["resolve_review_identity"] = "state-service unreachable"

    out = await _run(_input(), case="identity-outage")

    assert _CALLED == ["resolve_review_identity"]
    assert "state-service" in out["unreadable_reason"]
    assert out["unaddressable_reason"] == "", (
        "an outage of ours was filed under the project's configuration"
    )


@pytest.mark.asyncio
async def test_the_replay_branch_asks_nobody_for_an_identity() -> None:
    """The control, and it is what makes the replay gate real.

    A history recorded before 2026-09-10 decodes `resolve_identity` as False
    and must produce the single-command sequence it was written with. If this
    branch ever executed the identity activity, every such history would
    replay against a command it does not contain — and this workflow's
    fail-fast mode would surface that as a failed run rather than a zombie,
    which is visible but still a break.
    """
    _IDENTITY.clear()
    _IDENTITY.update({"owner_id": "owner-42", "provider": "gitlab",
                      "provider_repo_id": "acme/api"})

    await _run(_input(resolve_identity=False), case="replay")

    assert _CALLED == ["resolve_review_bases"], (
        f"the pre-2026-09-10 branch issued a command it never recorded: {_CALLED}"
    )
    assert _BASES_ARGS[0][4:7] == ("", "", "")
