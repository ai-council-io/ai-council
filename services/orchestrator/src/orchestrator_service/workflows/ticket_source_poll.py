"""Temporal workflow for the ticket-source (Redmine) poll sweep (ADR-056).

One sweep iterates every enabled ticket-source binding and drives its whole sync
through a single ``sync_ticket_source`` activity (pull → diff → write the
``:Ticket`` graph projection → advance the Postgres watermarks → journal). Change
detection and the graph write both live in that activity, so this workflow is a
thin fan-out with per-binding error isolation: one binding that raises after all
retries is logged, stamped FAILED, and the sweep moves on to the next.

For every ticket the sync wrote/changed this sweep (phase 5, ADR-056) the workflow
then DISTILLS it into the knowledge base on the host ``agent-job-worker``: it
mints an owner-scoped Council token in-stack, dispatches ``run_ticket_distill``
BY NAME onto the dedicated ``ai-council-agent-jobs`` queue (mirroring the
document-ingest dispatch), and advances each ticket's ``distill_status`` to
``distilled`` only on the returned outcome — a failed distill stays ``pending``
so a later sweep retries (trigger-before-advance). Distillation is the ONLY
knowledge-writing step; the sync itself never writes knowledge.

Mirrors ``DocumentSourcePollSweepWorkflow`` (ADR-055): one schedule entry, a
fixed workflow id, Postgres-backed watermark, and fail-fast on nondeterministic
replay.

Determinism (ADR-047, rule 4 — failure mode chosen deliberately): this sweep is
DISPOSABLE and IDEMPOTENT (it re-runs on the next schedule fire, and each sync is
fingerprint-guarded) and it uses a FIXED workflow id, so a nondeterministic edit
must FAIL FAST rather than zombie — a stuck fixed-id sweep silently blocks every
later fire under the SKIP overlap policy. Hence
``failure_exception_types=[workflow.NondeterminismError]``, exactly like the
docsource / analyze / fixed-id sweeps.

Fail-fast is what a nondeterministic deploy COSTS here, not a licence to have one: a
sweep that fails fast still loses the batches it was in the middle of. So the first
command-sequence change this workflow carried — a token minted before each distill batch
instead of once per source (2026-09-17) — is gated by ``workflow.patched`` like any other,
and ``ticket_source_poll_legacy.json`` / ``ticket_source_poll_per_dispatch.json`` replay
both sides of it.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError

with workflow.unsafe.imports_passed_through():
    from ai_council_shared.agent_job_contract import (
        AGENT_JOB_QUEUE,
        TicketDistillInput,
        TicketDistillResult,
    )

    from orchestrator_service.activities.ticket_distill_controls import (
        TICKET_DISTILL_CONTROLS_TIMEOUT_S,
        TicketDistillControls,
        distill_allowance,
        ticket_distill_controls,
    )
    from orchestrator_service.activities.ticket_source_poll import (
        TICKET_SYNC_BUDGET_S,
        TicketDistillItem,
        TicketSourceToPoll,
        TicketSyncResult,
        advance_ticket_distill,
        list_named_ticket_sources,
        list_ticket_sources_for_poll,
        mint_ticket_distill_token,
        record_ticket_distill_run,
        set_ticket_source_poll_status,
        sync_ticket_source,
    )
    from orchestrator_service.config import settings
    from orchestrator_service.failure_messages import activity_reason, human_reason
    from orchestrator_service.workflows.out_of_band import (
        JOB_TOKEN_PER_DISPATCH_PATCH,
        execute_out_of_band_activity,
        job_token_ttl_seconds,
    )

_STATE_RETRY = RetryPolicy(
    initial_interval=timedelta(seconds=2),
    maximum_interval=timedelta(seconds=30),
    backoff_coefficient=2.0,
    maximum_attempts=4,
)
# The per-source sync makes one GetTicket call per changed ticket, so it can run
# for a while; it is fully idempotent (fingerprint-guarded upserts, cursor never
# crosses a failure), so a couple of retries with a generous timeout is safe.
_SYNC_RETRY = RetryPolicy(maximum_attempts=3)
_SYNC_TIMEOUT = timedelta(seconds=TICKET_SYNC_BUDGET_S)

# The host distill runs ``claude -p`` over ONE batch of changed tickets (see
# ``ticket_distill_batch_size``) — minutes, not seconds, and re-runnable (a failed
# ticket stays ``pending``), so a small retry count with a long timeout, exactly
# like the document-ingest dispatch. The timeout now bounds a single batch, so it
# is comfortably above a few-ticket turn rather than a whole-source turn.
_DISTILL_RETRY = RetryPolicy(maximum_attempts=2)
_DISTILL_TIMEOUT = timedelta(minutes=20)

#: How long the owner token for ONE distill batch must live, DERIVED from the dispatch the
#: token rides on — the same two objects the dispatch below is scheduled with. A lifetime
#: of its own would be a second cap on the batch, and the shorter one wins silently.
_DISTILL_TOKEN_TTL_S = job_token_ttl_seconds(
    start_to_close=_DISTILL_TIMEOUT, retry_policy=_DISTILL_RETRY,
)

#: One signature over identity the activity resolves from state-service — seconds.
_MINT_TIMEOUT = timedelta(seconds=30)

# The distill activity runs on the host ``agent-job-worker``, which has ONLY the
# host-job activities registered — so it MUST be dispatched on its OWN task
# queue, not the shared orchestrator queue (a host worker polling the shared
# queue would steal and fail sibling activities it lacks — proven live, ADR-055).
# Imported from the CONTRACT, not from a sibling workflow: the old comment here was
# right that cross-workflow coupling is the wrong answer, and wrong that spelling the
# literal out was the only alternative — `agent_job_contract` did not exist when it was
# written (AF-250).

# The distill outcome that advances a ticket's record watermark. Any other
# status ("failed" / missing) leaves it ``pending`` for a later sweep.
_DISTILLED_STATE = "distilled"

#: KC-2.18: before a project's tickets go to the agent, the sweep reads how the project distills —
#: switched off, none go; the daily budget cuts the batch; the model rides in the job. A sweep
#: recorded before asked nothing and handed every changed ticket to the host's own model; it
#: replays down that road.
TICKET_DISTILL_CONTROLS_PATCH = "ticket-distill-project-controls"
_CONTROLS_TIMEOUT = timedelta(seconds=TICKET_DISTILL_CONTROLS_TIMEOUT_S)


@dataclass
class TicketSourcePollSweepInput:
    """What one sweep covers. The defaults are the scheduled sweep: every enabled binding, distilled.

    * ``source_ids`` (with their ``project_id``) — sweep exactly these bindings, enabled or not
      (``list_named_ticket_sources``). A run started by hand for one binding does not wait for
      every other binding's sync and distillation; the smoke's GitHub leg (17g) is that run.
    * ``distill`` — ``False`` syncs and writes the graph and dispatches nothing to the host worker:
      the tickets stay ``pending`` for a sweep that distils.

    Replay (ADR-047): the new commands exist only on inputs no recorded history carries, so every
    history takes the path it was recorded on. ``ticket_source_poll_named_no_distill.json`` pins
    the new one.
    """

    project_id: str = ""
    source_ids: list[str] = field(default_factory=list)
    distill: bool = True


@dataclass
class TicketSourcePollSweepOutput:
    sources_considered: int = 0
    sources_with_changes: int = 0
    tickets_written: int = 0
    tickets_distilled: int = 0
    tickets_marked_stale: int = 0
    tickets_failed: int = 0
    failed_source_ids: list[str] = field(default_factory=list)
    #: Changed tickets kept pending rather than handed to the agent (KC-2.18): the project's
    #: distillation is switched off, its budget is spent, or its settings could not be read.
    tickets_held_back: int = 0
    #: ``<source_id>: <why>`` for each binding whose tickets were held back.
    distill_held_back: list[str] = field(default_factory=list)


def distill_payloads(items: list[TicketDistillItem]) -> list[dict[str, str]]:
    """The work queue handed to the host distill agent: a REFERENCE per ticket.

    `pattern_hint` is OMITTED when empty rather than sent as "", so a healthy ticket's
    payload is identical to what it was before AF-146 and an older HOST worker — which
    reads `external_id`/`subject` by name — sees nothing new at all. Adding a key to an
    existing `list[dict]` field is an ARGUMENT change, not a command change, so it needs
    no replay patch (ADR-047 rule 5) and no `contract_version` bump; a bump would make
    the out-of-stack worker refuse every task on this queue until somebody restarted it
    by hand (AF-257).

    Module-level on purpose. The first version of this lived inline in the workflow and
    its test re-implemented the comprehension, so the test survived a mutation that
    broke the real one — a rule with two definitions is a rule nothing checks.
    """
    return [
        {"external_id": item.external_id, "subject": item.subject}
        | ({"pattern_hint": item.pattern_hint} if item.pattern_hint else {})
        for item in items
    ]


@workflow.defn(failure_exception_types=[workflow.NondeterminismError])
class TicketSourcePollSweepWorkflow:
    """Once-per-schedule sweep across every enabled ticket-source binding."""

    @workflow.run
    async def run(
        self, inp: TicketSourcePollSweepInput,
    ) -> TicketSourcePollSweepOutput:
        output = TicketSourcePollSweepOutput()
        if inp.source_ids:
            sources: list[TicketSourceToPoll] = await workflow.execute_activity(
                list_named_ticket_sources,
                args=[inp.project_id, inp.source_ids],
                start_to_close_timeout=timedelta(seconds=30),
                retry_policy=_STATE_RETRY,
            )
        else:
            sources = await workflow.execute_activity(
                list_ticket_sources_for_poll,
                start_to_close_timeout=timedelta(seconds=30),
                retry_policy=_STATE_RETRY,
            )
        output.sources_considered = len(sources)
        for source in sources:
            try:
                await self._sweep_one(source, output, distill=inp.distill)
            except Exception as exc:  # noqa: BLE001 — per-binding isolation
                workflow.logger.error(
                    "Ticket-source sweep: %s aborted with %r", source.source_id, exc,
                )
                output.failed_source_ids.append(source.source_id)
                # The sync activity stamps its own poll status at the end; if it
                # raised, that write never happened, so mark the binding FAILED
                # for the UI. Best-effort — a failure here just logs.
                try:
                    await workflow.execute_activity(
                        set_ticket_source_poll_status,
                        args=[source.source_id, "FAILED", human_reason(exc)],
                        start_to_close_timeout=timedelta(seconds=30),
                        retry_policy=_STATE_RETRY,
                    )
                except Exception as status_exc:  # noqa: BLE001
                    workflow.logger.error(
                        "Ticket-source sweep: could not mark %s FAILED: %r",
                        source.source_id, status_exc,
                    )
        return output

    async def _sweep_one(
        self, source: TicketSourceToPoll, output: TicketSourcePollSweepOutput, *, distill: bool,
    ) -> None:
        result: TicketSyncResult = await workflow.execute_activity(
            sync_ticket_source,
            source,
            start_to_close_timeout=_SYNC_TIMEOUT,
            retry_policy=_SYNC_RETRY,
        )
        output.tickets_written += result.tickets_written
        output.tickets_marked_stale += result.tickets_stale
        output.tickets_failed += result.tickets_failed
        if result.tickets_written or result.tickets_stale:
            output.sources_with_changes += 1
        # Distill the tickets that changed this sweep on the host agent-job-worker
        # (its own queue). A degraded sync (ok=False) can still have written some
        # tickets before it degraded — distill whatever it managed to sync.
        if result.distillable and distill:
            items, model = list(result.distillable), ""
            if workflow.patched(TICKET_DISTILL_CONTROLS_PATCH):
                items, model = await self._allowed(source, items, output)
            if items:
                await self._distill(source, items, output, model=model)
        if not result.ok:
            output.failed_source_ids.append(source.source_id)

    async def _allowed(
        self,
        source: TicketSourceToPoll,
        items: list[TicketDistillItem],
        output: TicketSourcePollSweepOutput,
    ) -> tuple[list[TicketDistillItem], str]:
        """The tickets the project allows to go to the agent now, and the model they go with.

        Read per binding rather than once per sweep: a project's bindings are swept one after
        another, and the spending of the first is in the journal by the time the second asks.
        Unknown hands out nothing — the tickets stay pending, and the next sweep asks again.
        """
        controls: TicketDistillControls | None = None
        try:
            controls = await workflow.execute_activity(
                ticket_distill_controls, args=[source.project_id],
                start_to_close_timeout=_CONTROLS_TIMEOUT, retry_policy=_STATE_RETRY,
            )
        except ActivityError as exc:
            allowed, why = 0, (
                f"the project's ticket distillation settings could not be read: {activity_reason(exc)}"
            )
        else:
            allowed, why = distill_allowance(controls, len(items))
        if why:
            output.tickets_held_back += len(items) - allowed
            output.distill_held_back.append(f"{source.source_id}: {why}")
            workflow.logger.info(
                "Ticket-source sweep: %d of %d changed tickets of %s wait: %s",
                len(items) - allowed, len(items), source.source_id, why,
            )
        return items[:allowed], controls.model if controls is not None else ""

    async def _distill(
        self,
        source: TicketSourceToPoll,
        items: list[TicketDistillItem],
        output: TicketSourcePollSweepOutput,
        *,
        model: str = "",
    ) -> None:
        # The distill token is minted AS the binding owner IN-STACK: the orchestrator
        # holds the deployment jwt_secret and the host worker never sees it. An empty
        # token makes the host job fail every ticket closed — they stay ``pending`` and
        # a later sweep retries.
        #
        # One token PER BATCH, sized to that batch's dispatch (2026-09-17). The sweep
        # used to mint once per source and hand the same token to every batch; a source
        # with more than one batch outlived it part-way through, and ~290 distills on
        # 2026-09-15 ran with no Council tools at all ("MCP tools not authenticated").
        # How many batches a source brings is unbounded, so no single lifetime could
        # cover them — the token has to follow the dispatch, not the source.
        #
        # A sweep recorded before that minted ONCE here, before the loop, and has to
        # replay that way (ADR-047 rule 1).
        per_dispatch = workflow.patched(JOB_TOKEN_PER_DISPATCH_PATCH)
        shared_token = ""
        if not per_dispatch:
            shared_token = await workflow.execute_activity(
                mint_ticket_distill_token,
                args=[source.owner_id, source.project_id],
                start_to_close_timeout=_MINT_TIMEOUT,
                retry_policy=_STATE_RETRY,
            )
        # Distill in small SEQUENTIAL batches, advancing each batch's watermarks
        # (and journalling it) the moment it returns. Handing ALL changed tickets
        # to ONE ``claude -p`` turn made the agent over-research the KB and write
        # nothing visible until the very end — and risked the 20-min distill
        # timeout, which leaves EVERY ticket ``pending`` (observed live: a
        # 95-ticket initial backfill sat at 0 distilled while the single turn ran).
        # Bounded turns keep the agent focused enough to reach ``store_knowledge``
        # per ticket and surface knowledge in steady, visible increments. Batches
        # run one-at-a-time so a single host worker is never asked to run several
        # ``claude -p`` processes at once.
        batch_size = max(1, settings.ticket_distill_batch_size)
        for start in range(0, len(items), batch_size):
            mcp_token = shared_token
            if per_dispatch:
                mcp_token = await workflow.execute_activity(
                    mint_ticket_distill_token,
                    args=[source.owner_id, source.project_id, _DISTILL_TOKEN_TTL_S],
                    start_to_close_timeout=_MINT_TIMEOUT,
                    retry_policy=_STATE_RETRY,
                )
            await self._distill_batch(
                source, items[start:start + batch_size], mcp_token, output, model=model,
            )

    async def _distill_batch(
        self,
        source: TicketSourceToPoll,
        items: list[TicketDistillItem],
        mcp_token: str,
        output: TicketSourcePollSweepOutput,
        *,
        model: str = "",
    ) -> None:
        # Only a REFERENCE crosses to the host (external_id + subject) — the agent
        # reads each ticket IN FULL itself via get_ticket, so no ticket body goes
        # through the Temporal argument. Watermark fields stay here for the advance.
        payloads = distill_payloads(items)
        # Dispatch BY NAME onto the dedicated agent-jobs queue (never the shared
        # orchestrator queue). That worker runs on the HOST rather than in the
        # stack, so it can be absent — and an absent worker fails nothing, so the
        # helper's pickup bound is what keeps this poll from queueing until the
        # workflow expires.
        results: list[TicketDistillResult] = await execute_out_of_band_activity(
            "run_ticket_distill",
            TicketDistillInput(
                project_id=source.project_id,
                source_id=source.source_id,
                provider=source.provider,
                mcp_token=mcp_token,
                tickets=payloads,
                # The project's model (KC-2.18); "" on a sweep recorded before the setting, and
                # the host's own model answers.
                model=model,
            ),
            task_queue=AGENT_JOB_QUEUE,
            start_to_close_timeout=_DISTILL_TIMEOUT,
            retry_policy=_DISTILL_RETRY,
            result_type=list[TicketDistillResult],
        )
        by_id = {r.external_id: r for r in results}

        for item in items:
            res = by_id.get(item.external_id)
            status = res.status if res else "failed"
            error = res.error if res else "no distill result returned"
            entries = res.entries_written if res else 0
            knowledge_fqn = res.knowledge_fqn if res else ""
            # The self-correction facts are per-RUN and ride on every row the run produced.
            # ``None`` when no result came back at all — not measured, which is not "no
            # correction was needed".
            corrected = res.corrected if res else None
            attempts = res.attempts if res else 0
            # Same shape: a property of the RUN. Empty when no result came back, which
            # is honest — nothing was observed, and nothing is claimed.
            refused = list(res.refused_tools) if res else []
            # Advance distill state ONLY on a "distilled" outcome — re-supplying
            # the watermark fields so the record's fingerprint/graph_fqn survive.
            # A failed distill is left ``pending`` (not stamped) so a later sweep
            # can retry — the document-ingest watermark discipline.
            if status == _DISTILLED_STATE:
                await workflow.execute_activity(
                    advance_ticket_distill,
                    # Extending an activity's ARGS is replay-safe (ADR-047 rule 5):
                    # the nondeterminism check compares command types and order.
                    args=[source.source_id, item.external_id, item.fingerprint,
                          item.subject, item.updated_on_seconds, item.graph_fqn,
                          knowledge_fqn, item.reading_version],
                    start_to_close_timeout=timedelta(seconds=30),
                    retry_policy=_STATE_RETRY,
                )
                output.tickets_distilled += 1
            # Journal every distill attempt (distilled or failed) for the UI.
            await workflow.execute_activity(
                record_ticket_distill_run,
                # Extending an activity's ARGS is replay-safe: the nondeterminism check
                # compares command types and order, not arguments.
                args=[source.source_id, item.external_id, item.subject, status,
                      entries, error, corrected, attempts, refused],
                start_to_close_timeout=timedelta(seconds=30),
                retry_policy=_STATE_RETRY,
            )
