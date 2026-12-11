"""Dispatching review groups to the host worker — and refusing to lose one.

The caller side of ``run_review_group``. The activity judges ONE group; this
workflow is what turns a run's worth of groups into a bounded, resumable,
per-group-accountable set of model calls on the host ``agent-job-worker``.

## The load-bearing property: a failed group is an OUTCOME, not a dead run

Every other decision here follows from one requirement upstream.
``review_service.domain.reconcile`` splits a run into five buckets — selected,
reused, checked, failed, waived — and asserts that the last four sum to the
first. A group that raises out of this workflow would take the whole run with
it, and the units of every OTHER group would end up swept into ``failed`` by
:meth:`Ledger.finalise` with no reason of their own. Coverage would then report
a number that is true about the run and false about every unit in it.

So this workflow never raises for a group. It returns one
:class:`ReviewGroupOutcome` per input group, in input order, and a group that
failed carries the sentence saying why. That is what lets the ledger record
"these four units were not checked, and here is the cause" instead of "the run
died".

The order and the one-per-group count are asserted, not incidental: the caller
maps outcomes back onto its groups positionally, so a dropped entry would shift
every reply onto the wrong units — findings against files nobody reviewed.

## Two failures that must not share a sentence

``UNREACHED`` and everything else say opposite things about the installation:

    nobody picked it up   the host worker is not running. NOTHING was reviewed,
                          and no amount of re-running helps until someone starts
                          it. This is the named boundary of the whole feature —
                          review needs a worker outside the compose stack.
    the group failed      a worker took it and the pass did not produce a usable
                          answer. Re-running is exactly the right response.

They are distinguished here because this is the only layer that can see the
difference: Temporal reports the first as a SCHEDULE_TO_START timeout, and by the
time a reason reaches review-service it is a string.

## Why there is no retry, and why that is not a gap

``maximum_attempts=1``, unlike most background dispatches in this package.

A retry inside the activity already exists where it belongs: ``run_review_group``
passes ``correct=REGENERATE``, so a refused or unreadable answer is re-asked once
against the same budget. A Temporal retry ON TOP of that spends a second full
model pass on a group that has already declined twice.

And the run does not need one, because the RUN is the retry. A group that failed
leaves its units without a stored result, so the next run's ``plan_run`` selects
them again and re-checks them — while every group that DID succeed is reused for
free. That is a durable, cross-process resume rather than a within-attempt one,
and it is the mechanism the whole design rests on.

## What bounds the fan-out, and what this workflow does NOT solve

Groups are dispatched in waves of ``REVIEW_CALLS_IN_FLIGHT`` (`agent_budgets`,
where the whole-run ceiling counts the same waves). Temporal caps
both the number of pending activities on one workflow and the size of its
history, so an unbounded ``gather`` over a large change would not be "slow" — it
would fail the workflow. Where exactly those server limits sit on this install
was NOT measured here; the wave size is chosen far below any plausible one, and
the bound is deliberately a construction detail rather than a promise.

**And it cannot become a deployment setting, which is worth stating because the
plan asks for exactly that.** The wave size slices the dispatch loop, so it decides
how many activities are scheduled before each await — it IS the command sequence.
A config-driven wave size therefore changes that sequence the moment an operator
edits it, and every execution recorded under the old value stops replaying. This
workflow declares ``failure_exception_types=[workflow.NondeterminismError]``, so
those runs fail fast instead of retrying forever (ADR-047 rule 4, and the safe
choice here because a review run is resumable) — but failing is still what they do.

So the honest shape of "the parallelism ceiling belongs to the deployment" is a
CALLER-side slice: hand this workflow fewer groups. That is already how a change
too large for one execution is handled, it costs no determinism, and it puts the
choice where the deployment actually lives.

The ceiling it does not remove: one activity is at least a couple of history
events plus its payloads, so a change large enough to need thousands of groups
outgrows a single workflow execution regardless of the wave size. The answer to
that is the caller's, and it is the same mechanism as above — hand this workflow
a slice, store what came back, and let the next run reuse it. A run is not
obliged to finish; it is obliged not to lose what it did.
"""
from __future__ import annotations

import asyncio
from datetime import timedelta
from typing import Any

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError

with workflow.unsafe.imports_passed_through():
    from ai_council_shared.agent_budgets import (
        REVIEW_CALLS_IN_FLIGHT,
        REVIEW_GROUP_TOTAL_SECONDS,
        review_run_budget_seconds,
    )
    from ai_council_shared.agent_job_contract import (
        AGENT_JOB_QUEUE,
        ReviewGroupInput,
    )
    from ai_council_shared.workflows.review_groups import (
        ReviewGroupOutcome,
        ReviewGroupsInput,
        ReviewMaterialAddress,
        restore_shared_rules,
    )

    from orchestrator_service.activities.review_material import (
        REVIEW_CHECKOUT_START_TO_CLOSE_SECONDS,
    )
    from orchestrator_service.activities.review_rules import (
        STAGE_REVIEW_RULES_START_TO_CLOSE_SECONDS,
    )
    from orchestrator_service.failure_messages import activity_reason
    from orchestrator_service.workflows.out_of_band import (
        JOB_TOKEN_PER_DISPATCH_PATCH,
        execute_out_of_band_activity,
        is_unreached,
        job_token_ttl_seconds,
    )
    from orchestrator_service.workflows.review_prologue import (
        MATERIAL_RETRY,
        stand_up_material,
    )


#: Temporal's allowance for one group. DERIVED from the op's shared budget rather
#: than written as its own number, so the clocks cannot drift: the activity's own
#: ``run_agent`` cap IS the budget, and this sits a margin above it so Temporal
#: never kills a pass that is about to finish.
#:
#: This used to end "There is no third layer — no RPC carries this op — so no
#: transport deadline derives from it." That expired on 2026-09-02, hours after it
#: was written: ``ReviewService.RunReview`` carried the op and its caller derived a
#: transport deadline from ``review_run_budget_seconds``. That layer expired in turn
#: on 2026-09-10, when every review road stopped waiting on its connection and the
#: MCP poll took its place. The layers are four, and each one still derives:
#:
#:     activity run cap        = REVIEW_GROUP_BUDGET_SECONDS, after the material read
#:     this start_to_close     = REVIEW_GROUP_TOTAL_SECONDS + 30
#:     whole-run ceiling       = review_run_budget_seconds(calls), counted in waves
#:     the MCP poll            = review_poll_ceiling_seconds(calls)
#:
#: The correction is kept rather than overwritten because the sentence was read as
#: current state while it was already false, which is the failure it now documents.
#:
#: The activity's clock stopped being the model budget alone on 2026-09-08: it reads
#: the group's material out of its checkout BEFORE spending a model, and the two are
#: consecutive. `REVIEW_GROUP_TOTAL_SECONDS` is that sum, so this line keeps deriving
#: and nobody has to notice the change — which is the property, not the number.
_GROUP_TIMEOUT = timedelta(seconds=REVIEW_GROUP_TOTAL_SECONDS + 30)

#: See the module docstring: the activity self-corrects once inside its own
#: budget, and the RUN is the durable retry. A Temporal retry here would buy a
#: third model pass over a group that already refused twice.
_GROUP_RETRY = RetryPolicy(maximum_attempts=1)

#: Minting is a signature over data already in hand — no network, no store. Short
#: on purpose: a mint that hangs is broken rather than slow.
_MINT_TIMEOUT_SECONDS = 30

#: The patch that gave the sighted reviewer a TREE to stand in (2026-09-22). Before it
#: the cwd was the review clone — `.git` and nothing else — so a history recorded
#: without this marker replays with no checkout step, exactly as it ran.
REVIEWER_CHECKOUT_PATCH = "review-groups-reviewer-checkout"

#: The checkout is local disk and reports its failures as data, so a retry buys only
#: one thing: surviving an orchestrator restart in the middle of writing. One more
#: attempt covers that; a third would only lengthen a refusal.
_CHECKOUT_RETRY = RetryPolicy(maximum_attempts=2)

#: How long the reviewer token handed to ONE wave must live, DERIVED from the dispatch
#: every group of that wave is scheduled with — the same two objects `_one_group` passes.
#: The groups of a wave start together, so one token covers the wave; the NEXT wave gets
#: its own, because a run's number of waves is unbounded and a token minted once for the
#: whole run is outlived by any run large enough (2026-09-17).
_WAVE_TOKEN_TTL_S = job_token_ttl_seconds(
    start_to_close=_GROUP_TIMEOUT, retry_policy=_GROUP_RETRY,
)

#: What every group left without a token is told. One sentence for both roads that can
#: produce it — the run's single mint of old, and a wave's mint now.
NO_TOKEN_REASON = (
    "Council could not mint the owner's token, so the reviewer had no "
    "access to the project graph. Nothing was reviewed. Next step: check "
    "that this deployment has a signing key configured"
)

#: What a group nobody took means for THIS run, appended to the shared sentence that says
#: whose worker is missing (`out_of_band.unreached_reason`). Kept apart from every other
#: reason because it is the only one that re-running cannot fix — see the module
#: docstring.
UNREACHED_CONSEQUENCE = "so nothing was reviewed"


def unreached_group_reason(failure: BaseException) -> str:
    """The reason recorded for a group no worker took: whose worker, then what it cost."""
    return f"{activity_reason(failure)}, {UNREACHED_CONSEQUENCE}"

#: An answer that arrived and said nothing.
#:
#: ``validate_review_reply`` already refuses this inside the activity, so on a
#: healthy path it cannot happen. It is checked again HERE because of what the
#: two readings cost: an empty reply parses into an empty finding list, and an
#: empty finding list is the strongest claim this system makes — "reviewed, no
#: concerns" — asserted over material nobody judged. A silence and a clean bill
#: must never be the same bytes, and the hop that can produce one is the hop that
#: refuses it.
EMPTY_REPLY_REASON = (
    "the review pass returned an empty answer, which is not a clean review — "
    "these files were not judged"
)


#: The input and the outcome live in `ai_council_shared.workflows.review_groups`,
#: not here. They are the contract between TWO services — this one declares the
#: workflow, review-service starts it by name and decodes its result — and the
#: placement rule for exactly that shape is already written down (the same reason
#: `ApocExportDebouncerInput` is shared: graph-service may not import the
#: orchestrator). A copy on each side would be two dataclasses obliged to agree,
#: and Temporal decodes by FIELD NAME: the day they diverge the workflow does not
#: raise, it fails to ACTIVATE and retries the task forever.


@workflow.defn(failure_exception_types=[workflow.NondeterminismError])
class ReviewGroupsWorkflow:
    """Fail-fast on nondeterminism, deliberately (ADR-047 rule 4).

    This execution holds no durable state that a worker rollback could resume:
    everything it produced is either already returned to the caller or lost, and
    the next run re-selects the same units for free. A zombie retrying its task
    once a minute forever would be strictly worse than a loud failure.
    """

    @workflow.run
    async def run(self, inp: ReviewGroupsInput) -> list[ReviewGroupOutcome]:
        # FIRST, before the refusal branch and before any dispatch, because every
        # road carries rules — the blind one included — and a group must reach the
        # model with the whole set its units were fingerprinted against.
        #
        # No Temporal command here and none below it that was not there before:
        # this is a pure rewrite of the input's own fields, so ADR-047 rule 5
        # applies (args, not commands) and no history can disagree with it.
        restored = restore_shared_rules(inp)

        outcomes = await _judge_every_group(inp)

        # The echo, stamped at ONE place so no return path can forget it — the
        # refusal above returns outcomes too, and a refusal that read as "the
        # orchestrator could not restore" would send the reader after the wrong
        # fault. What it is for is written on the field itself.
        for outcome in outcomes:
            outcome.rules_restored = restored
        return outcomes


async def _judge_every_group(inp: ReviewGroupsInput) -> list[ReviewGroupOutcome]:
    """Equip the run if it asked to see, then judge its groups wave by wave."""
    groups = inp.groups
    # ADR-047 rule 1, and the gate is the INPUT rather than a patch marker.
    # `_equip_for_sight` gained `resolve_review_identity` AHEAD of
    # `resolve_review_bases` on 2026-09-08 — a command-sequence change, so
    # what decides the gate is which histories can reach this branch's true
    # side.
    #
    # NOT "no caller sets an address". That is a claim about one deployment
    # and this stack is two: review-service `depends_on` names graph-service
    # alone, so a new review-service talks to an old orchestrator for the
    # length of a `compose up`. Same skew shape as
    # `knowledge/note/d690dcd21b8e4232be7e5d1a019a6dcd` §2, which is where
    # the scan degradation's version of this comment was wrong.
    #
    # Measured 2026-09-08 against release-2026-09-07-2352-x86-64-v2, both
    # directions:
    #
    #   git show origin/release-2026-09-07-2352-x86-64-v2:services/\
    #     review-service/src/review_service/group_judge.py
    #     -> ReviewGroupsInput(groups=list(groups))   # no address, ever
    #
    # so every history the DEPLOYED pair recorded is blind and takes the
    # false branch. The other direction was decoded rather than reasoned
    # about — HEAD's four-field address into the deployed six-field
    # dataclass, through Temporal's own converter:
    #
    #   wants_a_checkout -> True ; remote -> '' ; owner_id -> ''
    #
    # and the deployed `_equip_for_sight` refuses on `if not address.remote`
    # BEFORE its first `execute_activity`.
    #
    # So the conclusion holds, on the SECOND measurement rather than the
    # first: a skew history reaches this branch and still records no
    # prologue command for the new sequence to disagree with, and the run
    # that wrote it completed in milliseconds — there is nothing in flight
    # across the orchestrator's own restart for a replay to fail on. What
    # the window costs instead is a review refused with "the run must carry
    # the repository's clone URL", a sentence about a contract this change
    # removed. Loud, keeping nothing, and the next run once the orchestrator
    # is up judges every unit afresh — so it is accepted rather than patched.
    refusal, identity, unstaged = await _prologue(inp)
    if refusal:
        # REFUSED, not degraded, and the whole run at once. Design fork 16:
        # "when rights are missing the run MUST refuse with a named
        # cause rather than deliver a review on empty context" (knowledge
        # base `knowledge/decision/1084ee839cc145b897ca2ee427b16d25`). A reviewer that silently
        # loses its tree, its graph or its rules produces an ordinary-looking
        # success over material it could not read, and nothing downstream can
        # tell that from a real one.
        #
        # No dispatch happens, so this costs no model call. The reason
        # reaches the person through machinery that already exists: each
        # unit lands in `failed` carrying this sentence, and the panel's
        # `emptyFeedReason` prints "every one selected failed or was
        # skipped, so this is not a clean bill. The reasons are listed
        # below." No new field crosses the wire.
        return [
            ReviewGroupOutcome(anchor=g.anchor, reason=refusal) for g in groups
        ]

    # A group naming a rule whose body could not be staged — edited or deleted after the
    # review was planned — is refused ALONE, here, before the host worker is asked: it would
    # refuse the same group by name, one round trip later. Empty for every history recorded
    # before rules travelled by name, so those judge exactly the groups they always did.
    refused_for_rules = {
        index: _unstaged_rules_reason(group, unstaged)
        for index, group in enumerate(groups)
        if unstaged.intersection(group.rule_refs)
    }
    ready = [g for index, g in enumerate(groups) if index not in refused_for_rules]
    judged = await _judge_in_waves(ready, identity)
    answers = iter(judged)
    return [
        ReviewGroupOutcome(anchor=group.anchor, reason=refused_for_rules[index])
        if index in refused_for_rules else next(answers)
        for index, group in enumerate(groups)
    ]


async def _judge_in_waves(
    groups: list[ReviewGroupInput], identity: dict[str, str] | None,
) -> list[ReviewGroupOutcome]:
    """Judge *groups* wave by wave, minting the reviewer's token per wave when *identity* asks."""
    outcomes: list[ReviewGroupOutcome] = []
    # REVIEW_CALLS_IN_FLIGHT at a time. A bound is not optional — Temporal caps the
    # pending activities per workflow — and the exact server limit was not measured
    # here, so it sits far below any plausible one: a construction detail, not the
    # deployment's parallelism ceiling.
    for start in range(0, len(groups), REVIEW_CALLS_IN_FLIGHT):
        wave = groups[start:start + REVIEW_CALLS_IN_FLIGHT]
        if identity is not None:
            # A token per WAVE, minted right before the wave starts (2026-09-17). A run
            # recorded before that minted once in `_equip_for_sight` and handed back no
            # identity, so it never reaches this line.
            token = await _mint_reviewer_token(identity, ttl_seconds=_WAVE_TOKEN_TTL_S)
            if not token:
                # Nothing of this wave or any later one is dispatched: the mint fails for
                # a property of the deployment, not of the wave, and a later wave would
                # only fail the same way. Waves already judged keep their answers.
                outcomes.extend(
                    ReviewGroupOutcome(anchor=g.anchor, reason=NO_TOKEN_REASON)
                    for g in groups[start:]
                )
                break
            for group in wave:
                group.mcp_token = token
        outcomes.extend(await _run_wave(wave))
    return outcomes


async def _prologue(
    inp: ReviewGroupsInput,
) -> tuple[str, dict[str, str] | None, frozenset[str]]:
    """Everything one dispatch does before its first group: its rules, then its tree and graph.

    Returns ``(refusal, identity, unstaged)`` — an EMPTY refusal means equipped, and
    ``unstaged`` names the rules whose bodies could not be staged, for the caller to refuse the
    groups naming them. The rules come first because every road needs them (the blind one too)
    and because they are the cheapest thing to find missing. Both steps are gated by the INPUT:
    a dispatch composed before rules travelled by name has no ``rules_project_id`` and records
    no staging command, and a blind one wants no tree (ADR-047 rule 1).
    """
    unstaged: frozenset[str] = frozenset()
    names = sorted({name for group in inp.groups for name in group.rule_refs})
    if inp.rules_project_id and names:
        refusal, unstaged = await _stage_rules(inp.rules_project_id, names)
        if refusal:
            return refusal, None, unstaged
    if inp.address.wants_a_checkout:
        refusal, identity = await _equip_for_sight(
            inp.groups, inp.address, checkout_name=inp.checkout_name,
        )
        return refusal, identity, unstaged
    return "", None, unstaged


async def _stage_rules(project_id: str, names: list[str]) -> tuple[str, frozenset[str]]:
    """Stage the bodies *names* ask for; say why it could not, or which names it could not stage.

    The activity is handed the names rather than the project's whole rulebook: what is already
    staged costs it no read, so only the first dispatch of a run reads the graph. The names are
    bounded by the dispatch that carries them, so the command is too.
    """
    try:
        answer = await workflow.execute_activity(
            "stage_review_rules",
            args=[project_id, names],
            start_to_close_timeout=timedelta(seconds=STAGE_REVIEW_RULES_START_TO_CLOSE_SECONDS),
            retry_policy=MATERIAL_RETRY,
            result_type=dict,
        )
    except ActivityError as exc:
        return (
            f"Council could not stage the bodies of this project's rules where the reviewer "
            f"reads them, so no group could be judged against the rules it is signed with: "
            f"{activity_reason(exc)}. Nothing was reviewed. Next step: run the review again "
            f"once graph-service answers; the orchestrator's log names the failed read"
        ), frozenset()
    missing = answer.get("missing") if isinstance(answer, dict) else None
    return "", frozenset(str(name) for name in missing or ())


def _unstaged_rules_reason(group: ReviewGroupInput, unstaged: frozenset[str]) -> str:
    """Why one group is refused: a rule it is signed with has no body to read any more."""
    count = len(unstaged.intersection(group.rule_refs))
    return (
        f"{count} of the {len(group.rule_refs)} rule(s) this part of the review is signed with "
        f"changed or was deleted after this review was planned, so its files cannot be judged "
        f"against the rules their verdicts would carry. Nothing was reviewed for "
        f"{group.anchor or 'the repository root'}. Next step: run the review again — it plans "
        f"against the rules as they are now"
    )


async def _equip_for_sight(
    groups: list[ReviewGroupInput], address: ReviewMaterialAddress, *,
    checkout_name: str = "",
) -> tuple[str, dict[str, str] | None]:
    """Give every group a checkout and a graph, or return WHY it could not.

    An EMPTY reason means equipped — the same load-bearing emptiness
    `MaterialClone.unreadable_reason` and `ChangedFiles.unreadable_reason` already
    carry in this codebase, and for the same reason: the caller must be able to
    tell "done" from "could not be asked" without a second field.

    The material and the project facts come from `stand_up_material`, shared with
    `ReviewChangeWorkflow`. What stays here is the half only a REVIEW needs: the
    graph token. A measurement stands in the same tree and opens no graph, so
    minting for it would put a credential in a history that has no use for one.

    The IDENTITY comes back when the token is still to be minted — once per wave by
    the caller, sized to that wave's dispatch (``job-token-per-dispatch``). A run
    recorded before that change minted ONE token here for every wave, which a run
    with enough waves outlived; it keeps doing exactly that on replay, and gets
    ``None`` back because its groups already carry their token.
    """
    refusal, identity = await stand_up_material(address)
    if refusal:
        return refusal, None

    # SEGMENTS, never a path: `/clones` is a bind mount, so the stack addresses
    # this checkout as `/clones/...` and the host worker as
    # `~/.ai-council/clones/...`. Each side joins these onto its own root.
    segments = [address.project_id, address.repo_id]
    for group in groups:
        group.material_segments = list(segments)

    if workflow.patched(REVIEWER_CHECKOUT_PATCH):
        # The tree the reviewer READS, beside the clone the worker reads the diff out
        # of. Named by the RUN when the run names it — every dispatch of one review
        # stands in one tree (ADR-169) — and after this execution otherwise, so no other
        # run can reclaim it; held for this dispatch's ceiling, and each dispatch of the
        # run lengthens the hold again.
        name = checkout_name or workflow.info().run_id
        refusal = await _stand_up_checkout(address, name=name, groups=len(groups))
        if refusal:
            return refusal, None
        for group in groups:
            group.checkout_segments = [*segments, name]

    if workflow.patched(JOB_TOKEN_PER_DISPATCH_PATCH):
        return "", {key: str(value) for key, value in identity.items()}

    token = await _mint_reviewer_token(identity, ttl_seconds=None)
    if not token:
        return NO_TOKEN_REASON, None
    for group in groups:
        group.mcp_token = token
    return "", None


async def _stand_up_checkout(
    address: ReviewMaterialAddress, *, name: str, groups: int,
) -> str:
    """Write the reviewed commit out for this run's reviewer, or say why it could not.

    At ``head_sha``: the head of the range on the branch road, and the commit a
    caller's diff applies to on the pre-commit road, where the address carries it as
    both ends. The worker tells the model which of the two it is standing in.

    The hold is the run's WHOLE ceiling rather than what is left of it — this runs
    after the identity and the material, so it over-covers by the time they took,
    which is the safe direction for the one thing standing between a reclaim and a
    reviewer mid-read.
    """
    try:
        answer = await workflow.execute_activity(
            "stand_up_review_checkout",
            args=[
                address.project_id, address.repo_id, address.head_sha, name,
                review_run_budget_seconds(groups),
            ],
            start_to_close_timeout=timedelta(
                seconds=REVIEW_CHECKOUT_START_TO_CLOSE_SECONDS,
            ),
            retry_policy=_CHECKOUT_RETRY,
        )
    except ActivityError as exc:
        return (
            f"Council could not write out the commit this review stands at, so the "
            f"reviewer would have had no files to read: {activity_reason(exc)}. Nothing "
            f"was reviewed. Next step: run the review again; if it fails the same way, "
            f"the orchestrator's log names the git command that failed"
        )
    reason = str(answer.get("reason", ""))
    if not reason:
        return ""
    return (
        f"Council fetched this change but could not lay its commit out for the "
        f"reviewer to read: {reason}. Nothing was reviewed. Next step: run the review "
        f"again; if it fails the same way, the orchestrator's log names the git "
        f"command that failed"
    )


async def _mint_reviewer_token(
    identity: dict[str, Any], *, ttl_seconds: int | None,
) -> str:
    """The owner's graph token for the reviewer, as the host worker will render it.

    ``ttl_seconds=None`` is the run recorded before tokens were sized per wave: it minted
    with three arguments, and a replay must schedule exactly that.
    """
    args: list[Any] = [
        str(identity.get("owner_id", "")),
        str(identity.get("owner_role", "")),
        str(identity.get("company_id", "")),
    ]
    if ttl_seconds is not None:
        args.append(ttl_seconds)
    return await workflow.execute_activity(
        "mint_ingest_token",
        args=args,
        start_to_close_timeout=timedelta(seconds=_MINT_TIMEOUT_SECONDS),
        retry_policy=MATERIAL_RETRY,
        result_type=str,
    )


async def _run_wave(wave: list[ReviewGroupInput]) -> list[ReviewGroupOutcome]:
    """One wave of groups, each ending in an outcome rather than an exception.

    ``gather`` rather than a sequential loop: the units are independent by
    construction, and that independence is the property which makes a large
    change affordable at all.

    ``return_exceptions=True`` is the load-bearing argument. Without it the first
    group to raise cancels every sibling still in flight — including ones whose
    model pass had already finished — so a single refusal would throw away the
    answers this run had already paid for.

    **Measured on the live stack, 2026-09-02.** A supplied diff touching two
    directories yields two groups in one wave, and the workflow history says they
    ran together rather than in turn::

        ActivityTaskScheduled  07:35:41.503518 / 07:35:41.503574
        ActivityTaskStarted    07:35:41.512458 / 07:35:41.509693
        ActivityTaskCompleted  07:35:45.733592 / 07:35:46.458193

    The discriminating fact is neither the 4.221 s of overlap nor the 56
    microseconds between the two scheduled events. It is that both carry
    ``workflowTaskCompletedEventId: 4`` — a CAUSAL reference, so it depends on no
    clock at all, neither the timer's resolution nor any skew between hosts. Two
    activities scheduled out of one completed workflow task is something a
    sequential ``await`` cannot produce: the second schedule would need a later
    task, four seconds along on this very run. The timings are the consequence;
    the shared reference is the reason.

    **Reading this history top-to-bottom as a time series pairs the wrong
    start with the wrong end.** Event ids are NOT chronological — Temporal writes
    ``ActivityTaskStarted`` lazily, on completion, so event 12 here is stamped
    ``.509693`` and event 7 ``.512458``. Pair by
    ``activityTaskStartedEventAttributes.scheduledEventId``, never by order.

    The probe, so a later reader can refute this rather than trust it::

        docker exec ai-council-temporal-1 temporal workflow show \
          --address temporal:7233 --namespace ai-council \
          --workflow-id <id> -o json

    ``--address`` is not optional. Inside the container the client otherwise
    dials ``[::1]:7233`` and ``127.0.0.1:7233``, is refused on both, and a dead
    INSTRUMENT then reads exactly like a dead subject.

    **What this does NOT establish.** The wave BOUNDARY has never been
    exercised: the largest execution AMONG THE RETAINED ONES carries two
    activities, so ``REVIEW_CALLS_IN_FLIGHT`` groups in flight — and the
    deliberately sequential seam between one wave and the next — remain a
    construction detail nobody has watched run. "Retained" is the honest scope
    and not a hedge: this namespace keeps 72 hours
    (``Config.WorkflowExecutionRetentionTtl``), so the evidence is 11 executions
    since 2026-08-30, not a reading of every run there has ever been. A larger
    one three days old would have expired unseen. What carries the observation
    from two groups to any wave is structural rather than statistical: this
    ``gather`` has no branch on ``len(wave)``, so a wave of two and a wave of
    twelve take the same path. The number 16 itself is unmeasured.
    """
    settled = await asyncio.gather(
        *(_one_group(group) for group in wave), return_exceptions=True,
    )
    out: list[ReviewGroupOutcome] = []
    for group, result in zip(wave, settled, strict=True):
        if isinstance(result, BaseException):
            out.append(ReviewGroupOutcome(
                anchor=group.anchor,
                reason=(
                    unreached_group_reason(result) if is_unreached(result)
                    # The activity's own sentence, never Temporal's wrapper:
                    # `str(ActivityError)` reads "Activity task failed", which
                    # tells whoever opens the coverage report nothing at all.
                    else activity_reason(result)
                ),
            ))
            continue
        reply = str(result)
        if not reply.strip():
            out.append(ReviewGroupOutcome(
                anchor=group.anchor, reason=EMPTY_REPLY_REASON,
            ))
            continue
        out.append(ReviewGroupOutcome(anchor=group.anchor, reply=reply))
    return out


async def _one_group(group: ReviewGroupInput) -> str:
    """Dispatch one group BY NAME onto the host queue.

    By name because the orchestrator does not import the host worker's package —
    no compile-time coupling in either direction — and through
    ``execute_out_of_band_activity`` because the worker runs on the HOST, not in
    the compose stack: "nobody is polling" is a routine state there, an absent
    worker fails nothing on its own, and ``start_to_close`` does not start
    counting until somebody takes the task.
    """
    return await execute_out_of_band_activity(
        "run_review_group",
        args=[group],
        task_queue=AGENT_JOB_QUEUE,
        start_to_close_timeout=_GROUP_TIMEOUT,
        retry_policy=_GROUP_RETRY,
        result_type=str,
    )
