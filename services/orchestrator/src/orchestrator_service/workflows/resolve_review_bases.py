"""Ferrying one base-resolution to the orchestrator's own queue and back.

Exists for the same reason `SuggestBranchNameWorkflow` does: a caller is waiting
inline for an ANSWER, and the orchestrator's RPC surface can only reach an
activity through Temporal. There is no durable state and nothing to poll — the
`ResolveReviewBases` RPC awaits this workflow's result and hands it on.

## Why this is not a signal, and why that is the whole design

The value of the call IS the answer. A developer's pre-commit hook is blocked
learning whether the base it named exists in Council's review clone, so a
one-way transport would discard exactly the thing that was asked for. The
project's own rule names this shape: a verdict produced downstream of a one-way
hop has nowhere to go.

## The queue is IN-STACK, so the dispatch is deliberately raw

`resolve_review_bases` runs on the orchestrator's own queue — the container that
owns `/clones` and has git. That is the one case where a bare
`workflow.execute_activity` is correct rather than an oversight: an in-stack
worker being down means the install is down, and a run that waits through a
ten-second restart beats one that fails over it. `execute_out_of_band_activity`
and its `schedule_to_start` bound exist for queues served by workers WE DO NOT
DEPLOY (the host agent-jobs worker, the Windows scan boxes), where absence is
ordinary and unbounded waiting cost an analysis four hours.

The AST gate in `test_out_of_band_dispatch.py` encodes that distinction, so this
module is not an exemption from it — it is the branch the gate allows.

## Failure mode, chosen rather than inherited

`failure_exception_types=[workflow.NondeterminismError]` — fail fast. This
workflow is disposable and per-call: nothing is lost by failing one, and the
alternative (Temporal's default infinite retry) would leave a caller's id
zombied with nobody watching. Long-lived workflows holding days of state choose
the opposite, and for the opposite reason.

## Replay: three generations of history

    resolve_identity False          before 2026-09-10   the fetch alone, as nobody
    resolve_identity, no marker     2026-09-10..22      identity, then the CALLER's remote
    the `_ADDRESS_FROM_IDENTITY`    since 2026-09-22    identity, then Council's own address
    marker

The third generation also refuses BEFORE any fetch when the identity cannot address the
repository, and catches the fetch's raised failure as data — both new command sequences,
so both sit behind the marker, and the two older generations replay exactly the commands
they were recorded with (`test_workflow_replay.py`, one fixture per generation).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError

with workflow.unsafe.imports_passed_through():
    from orchestrator_service.activities.review_identity import (
        REVIEW_IDENTITY_BUDGET_S,
    )
    from orchestrator_service.activities.review_material import (
        RESOLVE_REVIEW_BASES_START_TO_CLOSE_SECONDS,
        resolve_review_bases,
    )
    from orchestrator_service.failure_messages import activity_reason
    from orchestrator_service.workflows.review_prologue import (
        identity_outage_refusal,
        identity_refusal,
        unreadable_material_refusal,
    )


#: Temporal's allowance for the attempt, DERIVED from the activity module's own
#: constant rather than written here. The fetch is bounded by its network budget
#: and this sits a margin above it, so the inner clock fires first and the caller
#: gets the reason the activity produced instead of a bare cancellation.
_RESOLVE_TIMEOUT = timedelta(seconds=RESOLVE_REVIEW_BASES_START_TO_CLOSE_SECONDS)

#: One attempt. The activity NEVER RAISES — both failures come back as reasons on
#: the result — so a Temporal retry could only fire on an infrastructure fault,
#: and the caller is a human's hook that will simply ask again. A second deepen
#: would also pay for the history twice.
_RESOLVE_RETRY = RetryPolicy(maximum_attempts=1)

#: The replay marker of the third generation (see the module docstring).
_ADDRESS_FROM_IDENTITY = "review-bases-address-from-identity"


@dataclass
class ResolveReviewBasesInput:
    """Which commits, in which repository's review clone.

    `project_id` and `repo_id` are SEGMENTS the activity composes into a path
    under the review area. Nothing here can name a directory, which is what makes
    "materialise inside the analysis clone" unexpressible rather than forbidden.
    """

    project_id: str
    repo_id: str
    #: The CALLER's remote, and it is not read by any run started since 2026-09-22:
    #: where a repository lives is the row Council keeps, read by the identity activity.
    #: It survives only so histories recorded before then decode and replay the fetch
    #: they were written with.
    remote: str = ""
    wanted: list[str] = field(default_factory=list)
    #: Whether to read the line's identity before fetching. Set by every caller
    #: since 2026-09-10; ABSENT from every history recorded before that, which
    #: is what makes it the replay gate rather than a feature flag — an old
    #: history decodes it as False and deterministically replays the
    #: single-command sequence it was recorded with (ADR-047 rule 1, the
    #: ADR-046 pattern). It is not a switch anybody is meant to turn off: a run
    #: without an identity cannot mint, and cannot read a private repository.
    resolve_identity: bool = False


@workflow.defn(failure_exception_types=[workflow.NondeterminismError])
class ResolveReviewBasesWorkflow:
    """One activity, its answer returned whole."""

    @workflow.run
    async def run(self, inp: ResolveReviewBasesInput) -> dict[str, Any]:
        """The activity's answer, or the refusal that made asking it pointless.

        `dict[str, Any]` rather than a dataclass, deliberately: a result type
        whose defining module the workflow does not IMPORT fails to resolve
        inside Temporal's sandbox, and that failure is silent — the workflow task
        retries about once a minute forever. A plain dict has nothing to resolve.
        The activity's own docstring makes the same choice for the same reason.

        ## The identity, and why it is read HERE

        `resolve_review_bases` mints the forge credential it spends, and it can
        only do so when told who to mint as. Its own reading is::

            if (provider or "local") == "local":
                return None

        so an unset provider is indistinguishable from a local repository and
        the fetch goes out anonymously. That is what this road did until
        2026-09-10: it passed four arguments where the sighted prologue passes
        seven, and on a private forge repository the checkout could therefore
        never be built — measured on the first live `review_local_changes` run,
        with the project's GitLab grant present and unexpired and forge-service
        never receiving a mint request at all.

        The read cannot move into the activity that spends it: the identity
        lives on the repository row, `resolve_review_identity` holds the
        state-service channel, and a second read of that row would be a second
        place for it to go stale (its docstring says so). So the workflow reads
        it, exactly as `review_prologue` does.

        ## The ADDRESS is the identity's too (2026-09-22)

        The second generation read the identity for three arguments and threw its
        address away, fetching the remote the CALLER sent. Measured live that morning:
        a LOCAL project whose checkout's origin is a private GitLab repository — the
        check asked GitLab, anonymously, for a commit sitting in the mounted `/projects`
        tree, and the developer was told "could not read Username … this is our side";
        a repository the identity could not find at all was fetched anyway, with the
        finding ("this project has no repository …") computed and then dropped.

        So the refusals are the prologue's own (`identity_refusal`,
        `identity_outage_refusal`, `unreadable_material_refusal`) — one function per
        cause for both roads, because two copies of these branches is how the two roads
        came to disagree. Every one comes back as DATA under the key that names its
        owner, and every one is a finished sentence ending in the review's verdict: this
        check exists only to gate a review, so what it cannot answer is a review that
        does not happen.

            unaddressable_reason   the project's configuration: no such repository,
                                   no path, no clone URL, no owner, project gone
            unreadable_reason      OURS: the identity could not be read, or git could
                                   not be asked (with the credential cause first)
            unresolved_reason      git answered: dug to the limit, commit not there
        """
        if not inp.resolve_identity:
            # First generation: one command, the caller's remote, nobody's identity.
            return await self._fetch(inp, remote=inp.remote, identity={})
        try:
            identity: dict[str, Any] = await workflow.execute_activity(
                "resolve_review_identity",
                args=[inp.project_id, inp.repo_id],
                start_to_close_timeout=timedelta(seconds=REVIEW_IDENTITY_BUDGET_S),
                retry_policy=_RESOLVE_RETRY,
            )
        except ActivityError as exc:
            if not workflow.patched(_ADDRESS_FROM_IDENTITY):
                raise
            return _answer(unreadable_reason=identity_outage_refusal(exc))
        if not workflow.patched(_ADDRESS_FROM_IDENTITY):
            # Second generation: the identity's owner with the caller's address.
            return await self._fetch(inp, remote=inp.remote, identity=identity)

        refusal = identity_refusal(identity)
        if refusal:
            return _answer(unaddressable_reason=refusal)
        try:
            material = await self._fetch(
                inp, remote=str(identity["remote"]), identity=identity,
            )
        except ActivityError as exc:
            # A transient failure the activity composed into the finished sentence
            # before raising — returned VERBATIM, as the prologue does, because only
            # the activity knows which failure it met.
            return _answer(unreadable_reason=activity_reason(exc))
        return _answer(
            resolvable=list(material.get("resolvable", [])),
            unresolved_reason=str(material.get("unresolved_reason", "")),
            unreadable_reason=unreadable_material_refusal(material),
            deepened=bool(material.get("deepened", False)),
        )

    async def _fetch(
        self,
        inp: ResolveReviewBasesInput,
        *,
        remote: str,
        identity: dict[str, Any],
    ) -> dict[str, Any]:
        return await workflow.execute_activity(
            resolve_review_bases,
            args=[
                inp.project_id,
                inp.repo_id,
                remote,
                inp.wanted,
                # What the credential is minted against. The SECRET never
                # travels: the activity mints and spends it in one process,
                # because every argument here is written to workflow history in
                # the clear and kept for the namespace's retention.
                str(identity.get("owner_id", "")),
                str(identity.get("provider", "")),
                str(identity.get("provider_repo_id", "")),
            ],
            start_to_close_timeout=_RESOLVE_TIMEOUT,
            retry_policy=_RESOLVE_RETRY,
        )


def _answer(
    *,
    resolvable: list[str] | None = None,
    unresolved_reason: str = "",
    unreadable_reason: str = "",
    unaddressable_reason: str = "",
    deepened: bool = False,
) -> dict[str, Any]:
    """Every answer of the third generation, in one shape.

    `credential_reason` is not a key of its own here: when the fetch failed it is
    already inside `unreadable_reason` (`unreadable_material_refusal` puts it first),
    and when the fetch succeeded it describes an anonymous fetch that WORKED, which
    gates nothing this caller decides.
    """
    return {
        "resolvable": list(resolvable or []),
        "unresolved_reason": unresolved_reason,
        "unreadable_reason": unreadable_reason,
        "unaddressable_reason": unaddressable_reason,
        "deepened": deepened,
    }
