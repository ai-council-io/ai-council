"""Temporal activities for the ticket-source poll sweep (ADR-056, ADR-173, ADR-174).

Sibling of ``document_source_poll`` (ADR-055): an external source whose sync
state is authoritative in state-service (Postgres) and whose graph side is a
denormalised ``:Ticket`` projection. Unlike docsource — which splits detection,
download and ingest into separate activities — one binding's whole sync runs in
a single ``sync_ticket_source`` activity: it pulls the changed listing, diffs it
against the per-ticket watermark, writes the ``:Ticket`` projection via
graph-service ``BatchUpsert``, advances the watermarks, and journals what it did.
Distillation (LLM / agent-job-worker) is deliberately NOT here — that is phase 4/phase 5; a
synced ticket is left ``distill_status="pending"``.

The diff is TWO-tier (ADR-056), comparing the two signals LIKE-FOR-LIKE: tier 1 is
the cheap list-time ``updated_on`` (a provider bumps it on any content-affecting
change) — an unchanged value skips the ticket without a detail fetch; tier 2 is the
authoritative ``ticket_content_hash`` computed from the detail fetch — a body that
hashes identically only advances the ``updated_on`` watermark, never re-projects or
re-distills. Keying tier 1 on ``updated_on`` (not the listing's provider marker) is
what stops a ticket sitting on the inclusive ``since`` cursor from being
re-distilled every sweep.

Order is detect → write graph → advance watermark (trigger-before-advance,
ADR-056 §3): the per-ticket ``ticket_record`` fingerprint advances only AFTER
its graph node is written, and the coarse source ``sync_cursor`` never crosses a
ticket that failed to process — so a transient graph/state blip re-lists and
idempotently re-processes on the next sweep instead of silently dropping a
ticket.

A reading that sees more of a tracker reaches the tickets synced before it (ADR-173):
ticketing-service names its ``reading_version``, every record keeps the one that wrote it, and a
record an older reading wrote counts as changed — the listed ones in tier 1, the rest read again
``_MAX_REREAD_PER_SWEEP`` at a time, oldest first. Without it an improved reading reached only
tickets that change after it shipped: a closed issue never changes again.

Bounded by construction (ADR-174): a sweep takes at most ``_MAX_TICKETS_PER_SWEEP`` tickets
from a source's listing and stops its per-ticket loop at ``_TICKET_LOOP_TIMEOUT_SECONDS``,
reads again at most ``_MAX_REREAD_PER_SWEEP`` inside the same allowance, hands at most
``_MAX_DISTILL_PER_SWEEP`` to distillation, and reads the per-ticket records by SLICE — the
ids of the listing it works on, the oldest pending, the recently distilled, what an older
reading wrote — never a whole source. keycloak/keycloak held 20 544 issues on 2026-09-28; a sweep whose work
grew with that number was a sweep that would not finish. What it does not bound: the time
distillation takes to drain a large import, which is the host worker's pace (see ADR-174).

Errors-as-data (mirrors ``analyze_project``'s "surface every failed step"): one
bad ticket appends to an ``errors`` list and moves on — it never aborts the
source. The binding's poll status ends ``OK`` / ``PARTIAL`` / ``UNREACHABLE`` — or, when
the listing itself was refused by the source, ``NOT_FOUND`` / ``UNAUTHORIZED`` /
``FORBIDDEN`` — and the ingest journal records each failed / stale ticket, so the UI
shows what broke.
"""
from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from time import monotonic
from typing import Any

from ai_council_proto.ai_council.common.v1 import Timestamp
from ai_council_proto.ai_council.graph.v1 import (
    GraphServiceStub,
    ProjectRequest,
    TicketCodeLinksRequest,
)
from ai_council_proto.ai_council.state.v1 import (
    GetProjectRequest,
    GetUserRequest,
    ListProjectTicketSourcesRequest,
    ListSharedDistillNotesRequest,
    ListTicketRecordsRequest,
    ListTicketSourcesForPollRequest,
    MarkTicketRecordsStaleRequest,
    ProjectTicketSource,
    RecordTicketIngestRunRequest,
    SetProjectTicketSourcePollStatusRequest,
    StateServiceStub,
    TicketIngestRun,
    TicketRecord,
    UpdateTicketSourceCursorRequest,
    UpsertTicketRecordRequest,
)
from ai_council_proto.ai_council.ticketing.v1 import (
    GetTicketRequest,
    ListChangedTicketsRequest,
    Ticket,
    TicketingServiceStub,
    TicketSummary,
)
from ai_council_shared.agent_job_contract import TICKET_DISTILL_JOB
from ai_council_shared.auth import mint_session_token
from ai_council_shared.graph_batch import upsert_rows
from ai_council_shared.grpc_client import (
    close_channel_safely,
    create_stub,
    deadline_for_budget,
)
from ai_council_shared.ticket_lifecycle import (
    classify_ticket_lifecycle,
    parse_status_mapping,
)
from grpclib import GRPCError
from grpclib.const import Status
from temporalio import activity
from temporalio.exceptions import ApplicationError

from orchestrator_service.config import settings
from orchestrator_service.ticket_graph import (
    PENDING_DISTILL_STATE,
    build_distilled_from_edge,
    build_ticket_distill_state_node,
    build_ticket_graph,
    retain_distillation,
    ticket_fqn,
)

logger = logging.getLogger(__name__)

#: How many per-ticket error lines to keep in the poll-status message. The full
#: list is journaled per ticket; this only bounds the summary sentence.
_MAX_STATUS_ERRORS = 5

#: The distill status a ticket carries once its knowledge has been written.
_DISTILLED_STATE = "distilled"

#: Poll status for a binding whose tickets distil fine and reach NO code at all (AF-148).
#: Deliberately not an error: the sync worked, the credential works, the tickets arrived.
#: What is wrong is the BINDING — this source's tickets describe code that is not in this
#: project's repositories — so it never overwrites a real failure status, only `OK`.
CODE_MISMATCH_STATUS = "CODE_MISMATCH"

#: How many of a source's distilled tickets the resolution check samples.
#:
#: Bounded because `diagnose=True` costs a regex scan over the project's entities, and it
#: pays that cost only for tickets that came back with NO links. On a healthy source almost
#: every ticket has links, so almost nothing is scanned; the expensive case is exactly the
#: one worth paying for. The scan is deduplicated across the sample by `diagnose_tickets` —
#: one count answers for every ticket naming the same subsystem word.
#:
#: Never a silent cap: the verdict carries `sampled` and the status message prints it beside
#: the counts, so a reader can tell "50 of 50 reach no code" from "the whole source does".
_MAX_RESOLUTION_SAMPLE = 50

#: The lifetime a distill token got before the workflow started sizing it (2026-09-17).
#:
#: Only a sweep recorded before ``job-token-per-dispatch`` still mints without saying how
#: long its dispatch can hold the token, and that sweep keeps the lifetime it was written
#: with. Everything else passes ``ttl_seconds`` DERIVED from the dispatch's own budget
#: (``out_of_band.job_token_ttl_seconds``): a fixed thirty minutes under twenty-minute
#: batches retried once, shared by every batch of a source, is what failed ~290 distills on
#: 2026-09-15.
LEGACY_DISTILL_TOKEN_TTL_SECONDS = 1800

#: How many still-``pending`` tickets (a prior distill that failed or timed out)
#: one sweep RE-ARMS for distillation, on top of the tickets that changed this
#: sweep. The sync stores a ticket's fingerprint BEFORE it is distilled, so once a
#: distill fails the fingerprint diff skips that ticket on every later sweep and it
#: would never retry. This bounds the extra body re-fetches per sweep so a large
#: stuck backlog drains over a few sweeps (distillation itself is batched by the
#: workflow) rather than re-pulling hundreds of bodies at once.
_MAX_PENDING_REDISTILL = 50

#: How many tickets one sweep takes from a source's listing (ADR-174) — the listing's own
#: ``limit``, so the tracker is not even asked for more. Sized against the sync's
#: ``TICKET_SYNC_BUDGET_S`` of 600 s: a changed ticket costs one detail fetch (two requests
#: on GitHub when it has comments), two graph writes and one record write — well under a
#: second each on the stand — and the loop has ``_TICKET_LOOP_TIMEOUT_SECONDS`` of it. A
#: larger import is simply more sweeps: the cursor moves to the last ticket taken.
_MAX_TICKETS_PER_SWEEP = 200

#: How long the per-ticket loop may run before it stops and commits what it did. The
#: count bound above holds on a healthy tracker; this one holds when a tracker is slow
#: (a self-hosted Redmine measured 18 s for a cold TLS handshake), so the cursor write,
#: which follows the loop, always happens inside the activity's allowance. NOT named
#: ``*_BUDGET_S`` — see ``_ADVISORY_TAIL_TIMEOUT_SECONDS`` for why that suffix is a contract.
_TICKET_LOOP_TIMEOUT_SECONDS = 300

#: How many tickets one sweep reads again because an older reading of their tracker wrote them
#: (ADR-173) — oldest first, inside what is left of ``_TICKET_LOOP_TIMEOUT_SECONDS`` after the
#: listing. A GitHub read is the issue, its comments and one GraphQL question (cost 1, measured
#: 2026-09-28), so a sweep of 200 listed and 100 re-read costs ~900 of the token's 5 000 REST
#: requests an hour at four sweeps an hour, and keycloak's 1 198 synced issues of one month are
#: read again in twelve sweeps. The changed ones go through the same distillation bound below.
_MAX_REREAD_PER_SWEEP = 100

#: How many tickets one sweep hands to distillation per source — five batches at the
#: default ``ticket_distill_batch_size``. The workflow distills them one batch at a time on
#: the single host worker, so this bounds how long one source holds the sweep; the rest
#: stay ``pending`` and the re-arm takes them, oldest first, on the sweeps after.
_MAX_DISTILL_PER_SWEEP = 25

#: How far back the graph ``distill_state`` reconcile looks. Every sweep used to re-assert
#: EVERY distilled record of a source — work proportional to the source's whole history.
#: What the reconcile heals is a forward write that failed, and a sweep runs every fifteen
#: minutes: a day of sweeps retries a missed write ~96 times. What it no longer heals: a
#: node whose record was distilled more than a day before the write went missing.
_RECONCILE_WINDOW = timedelta(hours=24)


@dataclass
class TicketSourceToPoll:
    """One enabled binding, resolved to the fields the sync needs.

    ``source_id`` is the ``project_ticket_source.id`` binding UUID (state-service's
    key). ``provider`` doubles as the graph ``source_id`` / FQN segment.
    """

    source_id: str
    project_id: str
    owner_id: str
    provider: str
    base_url: str
    project_identifier: str
    sync_cursor: str = ""
    #: What this installation's tracker statuses MEAN, as the JSON text state-service
    #: stores (ADR-112). Carried rather than re-fetched per ticket: the classification
    #: belongs to the BINDING, and one read per sweep is what the listing already costs.
    status_mapping_json: str = ""
    #: The oldest ``updated_on`` this binding imports, epoch seconds (ADR-174); 0 = the
    #: whole history. The listing starts from ``max(sync_cursor, import_since)``.
    import_since_seconds: int = 0


@dataclass
class TicketDistillItem:
    """One freshly-synced ticket handed to the distill agent this sweep.

    Carries only a REFERENCE (external_id + subject) — the agent fetches the FULL
    ticket itself via ``get_ticket`` — plus the watermark fields (fingerprint /
    updated_on / graph_fqn) the workflow must re-supply when it stamps the record
    ``distilled``: ``UpsertTicketRecord`` REPLACES the whole row, so advancing
    distill_status alone would wipe the fingerprint watermark and the graph FQN the
    sync just wrote. Only tickets newly written/changed this sweep (still
    ``pending``) are produced.
    """

    external_id: str
    subject: str = ""
    #: What the PREVIOUS distillation of this ticket did to its code links, in one
    #: sentence for the agent's prompt (AF-146). Empty when there is nothing to say —
    #: which includes the case that matters most, a ticket whose patterns already
    #: resolved. It is a JUDGEMENT about the last run rather than any part of the
    #: ticket, so it does not re-open the "no ticket body crosses Temporal" decision.
    pattern_hint: str = ""
    #: Where this ticket STANDS — "open" | "awaiting_acceptance" | "done" | "rejected",
    #: or "" when nothing could decide (ADR-112). A status NAME is not this: the tracker
    #: answers only `is_closed`, which reads a rejected ticket as done and one awaiting
    #: acceptance as open — the two cases that make a distilled note describe work that
    #: does not exist. Computed HERE, where both the ticket's status id and the binding's
    #: mapping are in hand, rather than stamped on the graph node: the operator edits the
    #: mapping and the next sweep must obey it, and a re-projection of every unchanged
    #: ticket is exactly what the two-tier change detection exists to avoid.
    lifecycle: str = ""
    #: "mapping" (this installation's own classification) | "tracker" (the is_closed bit,
    #: which cannot see rejection or acceptance) | "unknown". The prompt shows it, because
    #: a default and a decision must not read alike.
    lifecycle_decided_by: str = ""
    # Watermark re-supply fields (NOT sent to the agent). The distill payload is
    # only a REFERENCE (external_id + subject) — the agent reads the full ticket
    # itself via get_ticket, so no ticket body crosses the Temporal argument.
    fingerprint: str = ""
    updated_on_seconds: int = 0
    graph_fqn: str = ""
    #: Which reading of the tracker produced ``fingerprint`` (ADR-173) — re-supplied with it,
    #: or the stamp would send the ticket back to be read again.
    reading_version: int = 0

@dataclass
class TicketSyncResult:
    """Outcome of one binding's sync, aggregated by the sweep workflow."""

    source_id: str
    ok: bool = True
    status: str = "OK"
    tickets_seen: int = 0
    tickets_written: int = 0
    tickets_stale: int = 0
    tickets_skipped: int = 0
    tickets_failed: int = 0
    #: Records asked again because an older reading wrote them (ADR-173); a failed one is also
    #: in ``tickets_failed``, a changed one also in ``tickets_written``.
    tickets_reread: int = 0
    errors: list[str] = field(default_factory=list)
    # Tickets written/changed THIS sweep, to hand to the distill agent. The
    # workflow dispatches these to the host ``run_ticket_distill`` activity.
    distillable: list[TicketDistillItem] = field(default_factory=list)


def _iso_to_timestamp(cursor: str) -> Timestamp | None:
    """Parse an ISO-8601 sync cursor into a proto ``Timestamp``.

    Empty (no watermark yet) or unparseable → ``None`` = a full initial pull
    (``since`` unset). An unparseable cursor is logged rather than raised: a bad
    watermark degrades to re-listing everything, never to a stuck sweep.
    """
    if not cursor:
        return None
    try:
        parsed = datetime.fromisoformat(cursor)
    except ValueError:
        logger.warning("ticket sync: unparseable sync_cursor %r; full pull", cursor)
        return None
    return Timestamp(seconds=int(parsed.timestamp()))


def _epoch_to_iso(seconds: int) -> str:
    return datetime.fromtimestamp(seconds, tz=UTC).isoformat()


def _unchanged_since_sync(
    record: TicketRecord, listing_updated_on: int, reading_version: int,
) -> bool:
    """Tier-1 cheap change signal: has this ticket's ``updated_on`` moved since the
    last successful sync — and was it read by the reading the tracker is read with now?

    A record an older reading wrote is NOT unchanged: the tracker did not move, the reader
    did, and what the new reading sees (ADR-173) is what the sweep exists to bring.

    Redmine bumps ``updated_on`` on ANY content-affecting change, so a listing
    value equal to the stored watermark means no re-fetch and no re-distill are
    needed. Requires a real stored watermark (>0): a record with no ``updated_on``
    yet (or an unset listing timestamp) falls through to the detail fetch, where the
    content-hash (tier 2) is the authority. Keying on ``updated_on`` — not the
    listing's provider ``fingerprint`` marker — is what stops the ticket sitting on
    the inclusive ``since`` cursor from being re-distilled every sweep.
    """
    stored_secs = record.updated_on.seconds if record.updated_on else 0
    return (
        stored_secs != 0
        and record.distill_status != "stale"
        and stored_secs == listing_updated_on
        and record.reading_version >= reading_version
    )


def _next_cursor(
    current: str, seen: list[int], failed: list[int], scanned: int = 0,
) -> str | None:
    """High-water mark of contiguously-successful work as an ISO cursor.

    Advances to the max ``updated_on`` seen, but NEVER past the earliest ticket
    that failed to process: that ticket stays re-listable (``since`` inclusive)
    on the next sweep. ``scanned`` is how far the listing READ, tickets or not (a
    GitHub listing drops the pull requests it passes); with no failure the cursor may
    move there, past a run of pull requests that holds no ticket at all. The caller
    passes 0 when the sweep did not process everything it listed. Returns ``None``
    when the cursor must not move (nothing seen, or the earliest failure precedes
    everything successful).
    """
    if failed:
        barrier = min(failed)
        below = [s for s in seen if s < barrier]
        if not below:
            return None
        candidate = max(below)
    else:
        candidate = max([*seen, scanned])
    if candidate <= 0:
        return None
    iso = _epoch_to_iso(candidate)
    return iso if iso != current else None


def _listing_floor(source: TicketSourceToPoll) -> Timestamp | None:
    """Where this sweep's listing starts: the cursor, or the import horizon when that is
    later (a binding made with a horizon, or one whose horizon was moved forward).
    ``None`` = from the beginning of the source's history."""
    cursor = _iso_to_timestamp(source.sync_cursor)
    floor = max(cursor.seconds if cursor is not None else 0, source.import_since_seconds)
    return Timestamp(seconds=floor) if floor > 0 else None


@activity.defn
async def list_ticket_sources_for_poll() -> list[TicketSourceToPoll]:
    """Every enabled ticket-source binding across all projects, owner resolvable."""
    stub, channel = create_stub(
        StateServiceStub, settings.state_service_host,
        timeout=deadline_for_budget(TICKET_SYNC_BUDGET_S),
    )
    try:
        resp = await stub.list_ticket_sources_for_poll(
            ListTicketSourcesForPollRequest(limit=0),
        )
    finally:
        await close_channel_safely(channel)
    # Owner deactivated/deleted → no API key to poll under; skip until an owner is
    # reassigned. Not an error, just not pollable now.
    return [_to_poll(s) for s in resp.sources if s.owner_id]


@activity.defn
async def list_named_ticket_sources(
    project_id: str, source_ids: list[str],
) -> list[TicketSourceToPoll]:
    """Exactly these bindings of one project — enabled or not — for a sweep asked for them.

    A named binding is an explicit request, so a disabled one is read too: disabled is what keeps
    the SCHEDULE away from it (the smoke's GitHub leg binds a scripted tracker and switches the
    binding off, so only its own run syncs it). Read through ``ListProjectTicketSources``, the
    listing the binding UI uses — the poll's own listing carries enabled bindings only.

    Refuses, naming the binding, where the scheduled listing stays quiet: a name the project does
    not hold, and a binding with no owner to read the tracker as. Nobody asked the scheduled
    sweep for either, so skipping them is right there; somebody asked for these, and silence
    would read as "synced nothing".
    """
    stub, channel = create_stub(
        StateServiceStub, settings.state_service_host,
        timeout=deadline_for_budget(TICKET_SYNC_BUDGET_S),
    )
    try:
        resp = await stub.list_project_ticket_sources(
            ListProjectTicketSourcesRequest(project_id=project_id),
        )
    finally:
        await close_channel_safely(channel)
    held = {s.id: s for s in resp.sources}
    missing = [source_id for source_id in source_ids if source_id not in held]
    if missing:
        msg = f"project {project_id} holds no ticket-source binding {', '.join(missing)}"
        raise ApplicationError(msg, non_retryable=True)
    ownerless = [source_id for source_id in source_ids if not held[source_id].owner_id]
    if ownerless:
        msg = (
            f"ticket-source binding {', '.join(ownerless)} has no owner to read the tracker as "
            "— its owner was deactivated or deleted"
        )
        raise ApplicationError(msg, non_retryable=True)
    return [_to_poll(held[source_id]) for source_id in source_ids]


def _to_poll(source: ProjectTicketSource) -> TicketSourceToPoll:
    """One binding as a sweep carries it — the ONE conversion both listings use."""
    return TicketSourceToPoll(
        source_id=source.id,
        project_id=source.project_id,
        owner_id=source.owner_id,
        provider=source.provider,
        base_url=source.base_url,
        project_identifier=source.project_identifier,
        sync_cursor=source.sync_cursor,
        status_mapping_json=source.status_mapping,
        import_since_seconds=source.import_since.seconds if source.import_since else 0,
    )


async def _record_run(
    state_stub: StateServiceStub,
    source_id: str,
    external_id: str,
    subject: str,
    status: str,
    error: str,
    entries_written: int = 0,
    corrected: bool | None = None,
    attempts: int = 0,
    refused_tools: list[str] | None = None,
) -> None:
    """Append one distill-journal row (UI observability). Best-effort: a journal
    write failure must not sink the ticket that succeeded, so it is swallowed.

    ``corrected`` defaults to ``None`` — "not measured" — so a caller with no measurement
    records the absence rather than asserting that no correction was needed."""
    now = Timestamp(seconds=int(datetime.now(UTC).timestamp()))
    try:
        await state_stub.record_ticket_ingest_run(
            RecordTicketIngestRunRequest(
                run=TicketIngestRun(
                    source_id=source_id,
                    external_id=external_id,
                    ticket_subject=subject,
                    status=status,
                    entries_written=entries_written,
                    error=error,
                    refused_tools=list(refused_tools or []),
                    corrected=corrected,
                    attempts=attempts or None,
                    started_at=now,
                    finished_at=now,
                ),
            ),
        )
    except GRPCError as exc:
        logger.warning(
            "ticket sync: journal write failed for %s/%s: %s",
            source_id, external_id, exc.message,
        )


#: What the source answered, as the binding's badge. ticketing-service raises these three
#: only for a verdict the SOURCE gave (Redmine's 404 / 401 / 403); everything else — the
#: source failing, ticketing-service or the transport failing, no key, a refused address —
#: stays UNREACHABLE, with the cause in the message beside it. FAILED_PRECONDITION is
#: deliberately NOT read as NO_CREDENTIAL: it also carries a refused address, and telling
#: the two apart would mean parsing the sentence.
_LISTING_FAILURE_STATUS: dict[Status, str] = {
    Status.NOT_FOUND: "NOT_FOUND",
    Status.UNAUTHENTICATED: "UNAUTHORIZED",
    Status.PERMISSION_DENIED: "FORBIDDEN",
}


def _poll_status_for_listing_failure(grpc_status: Status) -> str:
    return _LISTING_FAILURE_STATUS.get(grpc_status, "UNREACHABLE")


async def _set_status(
    state_stub: StateServiceStub, source_id: str, status: str, error: str,
    *, reading_version: int | None = None,
) -> None:
    """The poll's outcome, and — when it could read — the reading it read with (ADR-173):
    the binding's count of records to read again is taken against it. A poll whose listing
    failed names none, and the binding keeps the one it had."""
    await state_stub.set_project_ticket_source_poll_status(
        SetProjectTicketSourcePollStatusRequest(
            id=source_id, status=status, error=error, reading_version=reading_version,
        ),
    )


#: The longest allowance any activity in this module runs under — the per-source sync,
#: spent by Temporal as its `start_to_close` — and the source of the transport deadline for
#: EVERY stub the module opens. One constant, both caps: two literals are two caps and they
#: drift (incident b2d6b03a). The workflow imports THIS object rather than restating the
#: number; the gate in `tests/unit/test_orchestrator/test_activity_budget_deadlines.py`
#: compares them with `is`.
#:
#: The module's shorter activities (a status write, a journal row) share it deliberately.
#: `deadline_for_budget` only ever RELAXES a deadline, so a generous transport bound on a
#: quick call costs nothing and keeps Temporal the bound that fires — which is the ordering
#: the convention is after. One number per module also means a new activity here cannot
#: quietly inherit the 120 s default the sync outlives.
TICKET_SYNC_BUDGET_S = 600

#: How long the ADVISORY tail of a sync may take before it is abandoned.
#:
#: NOT named ``*_BUDGET_S``, deliberately. In this package that suffix is a CONTRACT read by
#: ``tests/unit/test_orchestrator/test_activity_budget_deadlines.py``, which requires three
#: things of anything wearing it: the value exceeds the generic transport default, a workflow
#: spends it as ``start_to_close_timeout``, and an activity derives its stub deadline from it.
#: This is none of those — it is a wall-clock bound INSIDE one activity — so the suffix would
#: assert three falsehoods. ``*_TIMEOUT_SECONDS`` is the spelling the identical shape already
#: uses (``PROVISION_TIMEOUT_SECONDS``); see knowledge/note/a7d80614bd0340fdb232c4e307c107ff.
#:
#: Everything after the cursor write is advisory: graph reconciles that re-assert a
#: denormalised fact, a code-resolution verdict for the poll status, per-ticket hints for the
#: next distillation. None of it decides whether a ticket was synced.
#:
#: It needs a bound because one of those reads is unbounded BY CONSTRUCTION.
#: ``GetTicketCodeLinks(diagnose=True)`` counts entity matches per pattern, and a pattern with
#: no required literal cannot use the TEXT index — a full label scan, measured at 27.11 s for
#: ONE pattern on this corpus (knowledge/decision/a9e00c1efc4d4a769bce948dc65a9078), with one
#: count per distinct pattern of every link-less ticket in the sample.
#:
#: Measured live 2026-09-10 → 2026-09-15, one Redmine source: the per-ticket work finished in
#: twelve seconds and the activity then sat 588 s inside that read until Temporal cancelled it
#: at ``TICKET_SYNC_BUDGET_S``. The cursor write was AFTER it, so nothing was ever committed:
#: the same 50 tickets were re-fetched 24 times in six hours and ``sync_cursor`` did not move
#: for five days.
#:
#: Well under ``TICKET_SYNC_BUDGET_S`` so THIS bound fires first and the sweep reports the
#: degradation itself, instead of the activity dying with a bare cancellation.
_ADVISORY_TAIL_TIMEOUT_SECONDS = 120


@activity.defn
async def sync_ticket_source(source: TicketSourceToPoll) -> TicketSyncResult:
    """Pull → diff → write ``:Ticket`` projection → advance watermarks for one binding.

    Fatal boundary: listing the local watermark (state-service) propagates and
    lets Temporal retry the whole activity (idempotent). Everything else is
    errors-as-data — a ticketing-service listing failure DEGRADES the binding
    (``ok=False``) and a per-ticket failure is collected, never raised.
    """
    result = TicketSyncResult(source_id=source.source_id)
    # Case 4 of the deadline convention: the CALLER carries the budget. This activity runs
    # under `TICKET_SYNC_BUDGET_S`, which is longer than the generic 120 s transport
    # default — so without deriving the deadline from the same constant, the transport
    # would be the shorter cap and a slow sync would die as a bare DEADLINE_EXCEEDED
    # naming nothing. The graph stub in particular now also carries the mention reconcile,
    # which walks a project's whole distillation evidence.
    ticket_stub, ticket_channel = create_stub(
        TicketingServiceStub, settings.ticketing_service_host,
        timeout=deadline_for_budget(TICKET_SYNC_BUDGET_S),
    )
    state_stub, state_channel = create_stub(
        StateServiceStub, settings.state_service_host,
        timeout=deadline_for_budget(TICKET_SYNC_BUDGET_S),
    )
    graph_stub, graph_channel = create_stub(
        GraphServiceStub, settings.graph_service_host,
        timeout=deadline_for_budget(TICKET_SYNC_BUDGET_S),
    )
    try:
        # Cheap incremental listing (updated_on >= cursor). A ticketing-service
        # failure (instance down, revoked key) degrades this binding only.
        # ``since`` is LEFT UNSET (not None) when there is no watermark yet — a
        # betterproto message field rejects an explicit None, and unset already
        # means "full initial pull".
        list_req = ListChangedTicketsRequest(
            user_id=source.owner_id,
            provider=source.provider,
            project_identifier=source.project_identifier,
            limit=_MAX_TICKETS_PER_SWEEP,
        )
        since_ts = _listing_floor(source)
        if since_ts is not None:
            list_req.since = since_ts
        try:
            listing = await ticket_stub.list_changed_tickets(list_req)
        except GRPCError as exc:
            logger.warning(
                "ticket sync: list_changed_tickets failed for %s: %s",
                source.source_id, exc.message, exc_info=True,
            )
            poll_status = _poll_status_for_listing_failure(exc.status)
            result.ok = False
            result.status = poll_status
            result.errors.append(str(exc.message))
            await _set_status(
                state_stub, source.source_id, poll_status, str(exc.message),
            )
            return result

        # Per-ticket watermark (state-service is authoritative) — for the tickets of THIS
        # listing only, never the whole source (ADR-174). A failure here is FATAL —
        # propagate so Temporal retries from the same, un-advanced cursor. An empty listing
        # asks nothing: an empty id list on the wire means "no filter".
        listed_ids = [summary.external_id for summary in listing.tickets]
        records = (
            await state_stub.list_ticket_records(
                ListTicketRecordsRequest(source_id=source.source_id, external_ids=listed_ids),
            )
            if listed_ids else None
        )
        # ADR-056 change detection is TWO-tier, and the two signals must be
        # compared LIKE-FOR-LIKE:
        #   * updated_on — the CHEAP list-time signal (Redmine bumps it on ANY
        #     content-affecting change). Tier 1, here: same updated_on as our last
        #     successful sync ⟹ nothing changed upstream ⟹ no detail fetch, no
        #     re-distill.
        #   * fingerprint (ticket_content_hash) — the AUTHORITATIVE body signal,
        #     available only after the detail fetch. Tier 2, in _sync_one_ticket.
        # The listing's ``TicketSummary.fingerprint`` is a PROVIDER cheap marker
        # (Redmine: ``rev:<updated_on>``), NOT the content hash — so diffing the
        # stored content hash against it NEVER matched, and a ticket sitting on the
        # inclusive ``since`` cursor was re-fetched and re-distilled on EVERY sweep.
        # Tier 1 keys on updated_on precisely to break that loop.
        stored = {r.external_id: r for r in records.records} if records is not None else {}
        reading = listing.reading_version

        seen: list[int] = []
        failed: list[int] = []
        attempted: set[str] = set()
        # The loop stops on the clock as well as on the listing's own limit: a slow
        # tracker must not push the cursor write below out of the activity's allowance.
        # What it did not reach stays behind the cursor and is listed again next sweep.
        deadline = monotonic() + _TICKET_LOOP_TIMEOUT_SECONDS
        complete = True
        for summary in listing.tickets:
            if monotonic() >= deadline:
                complete = False
                logger.warning(
                    "ticket sync: %s stopped after %d of %d listed tickets — the loop "
                    "spent its %ss; the rest are listed again next sweep",
                    source.source_id, result.tickets_seen, len(listing.tickets),
                    _TICKET_LOOP_TIMEOUT_SECONDS,
                )
                break
            result.tickets_seen += 1
            up_secs = summary.updated_on.seconds if summary.updated_on else 0
            seen.append(up_secs)
            prev = stored.get(summary.external_id)
            if prev is not None and _unchanged_since_sync(prev, up_secs, reading):
                # updated_on unchanged since the last successful sync — already
                # processed, nothing to write, and the cursor may cross it.
                result.tickets_skipped += 1
                continue
            attempted.add(summary.external_id)
            if not await _sync_one_ticket(
                source, summary, prev, ticket_stub, state_stub, graph_stub, result,
            ):
                failed.append(up_secs)

        # ── the cursor, FIRST, because the primary work is now done ────────────
        #
        # Advance the coarse source cursor up to the contiguously-successful
        # high-water mark (never past a failed ticket).
        #
        # Written HERE and not at the end of the activity, and that placement is the whole
        # repair of the 2026-09-10 outage: everything below is ADVISORY, and while the cursor
        # write sat after it an unbounded advisory read could — and did — take the sync down
        # with it, leaving the cursor frozen and the same tickets re-fetched forever.
        #
        # "Trigger-before-advance" is not weakened. The distillation is dispatched by the
        # WORKFLOW from `result.distillable` after this activity returns, so the cursor was
        # always committed before the trigger; what protects a ticket whose distill was never
        # dispatched is `_collect_pending_redistill` below, which re-arms anything still
        # `pending` on a later sweep regardless of where the cursor stands.
        scanned = (
            listing.scanned_through.seconds
            if complete and listing.scanned_through is not None else 0
        )
        next_cursor = _next_cursor(source.sync_cursor, seen, failed, scanned)
        if next_cursor is not None:
            await state_stub.update_ticket_source_cursor(
                UpdateTicketSourceCursorRequest(
                    source_id=source.source_id, cursor=next_cursor,
                ),
            )

        # ── what an older reading wrote, read again in what is left of the loop's time ──
        #
        # After the cursor, because it is not the listing's work and must never hold the
        # cursor back; before the distillation bound, because a re-read that changed a body
        # joins the tickets to distil and is bounded with them.
        await _reread_older_readings(
            source, reading, attempted, deadline,
            ticket_stub, state_stub, graph_stub, result,
        )

        # ── the ADVISORY tail, under ONE wall-clock bound ───────────────────────
        #
        # One budget over the whole tail rather than one timeout per call, so an advisory
        # step added later inherits the bound instead of depending on its author to
        # remember it. See `_ADVISORY_TAIL_TIMEOUT_SECONDS` for what made the bound necessary.
        # What this sweep hands to distillation is bounded (ADR-174); every ticket it
        # wrote is `pending` in its record either way, and the ones beyond the bound are
        # re-armed, oldest first, by the sweeps after — the same road a failed distill
        # already takes.
        if len(result.distillable) > _MAX_DISTILL_PER_SWEEP:
            logger.info(
                "ticket sync: %s wrote %d tickets; %d go to distillation this sweep, the "
                "rest wait as pending",
                source.source_id, len(result.distillable), _MAX_DISTILL_PER_SWEEP,
            )
            del result.distillable[_MAX_DISTILL_PER_SWEEP:]

        resolution: _ResolutionVerdict | None = None
        advisory_abandoned = ""
        try:
            async with asyncio.timeout(_ADVISORY_TAIL_TIMEOUT_SECONDS):
                await _advisory_tail(
                    source, result, ticket_stub, state_stub, graph_stub,
                )
                resolution = await _check_code_resolution(
                    source, state_stub, graph_stub,
                )
                # Tell the distill agent what its LAST patterns did for each ticket it is
                # about to re-distill (AF-146). Read AFTER the reconcile for the same reason
                # the verdict is: the link set has just been made true, so a ticket repaired
                # by this very sweep is not handed a complaint it no longer deserves.
                hints = await _pattern_hints(
                    source.project_id, result.distillable, graph_stub,
                )
                for item in result.distillable:
                    item.pattern_hint = hints.get(item.external_id, "")
        except TimeoutError:
            # NOT a failure of the sync: the tickets are stored and the cursor has moved. But
            # the status must not read as a clean bill either — `resolution` is None, and a
            # bare `OK` with an empty message says "the sync worked AND the code links are
            # fine" when the second half was never asked. So the abandonment travels into the
            # message a person reads; the SYNC's own verdict (OK / PARTIAL / UNREACHABLE) is
            # untouched, because that part did happen.
            advisory_abandoned = (
                "the code-resolution verdict was not re-derived this sweep: the advisory "
                f"reads were abandoned after {_ADVISORY_TAIL_TIMEOUT_SECONDS}s"
            )
            logger.warning(
                "ticket sync: advisory tail for %s abandoned after %ss — the graph "
                "reconciles and the code-resolution verdict did not complete; the tickets "
                "are synced and the cursor has advanced",
                source.source_id, _ADVISORY_TAIL_TIMEOUT_SECONDS,
            )

        if result.tickets_failed:
            result.ok = False
            result.status = "PARTIAL"
        summary_error = "; ".join(
            [*result.errors[:_MAX_STATUS_ERRORS], *([advisory_abandoned] if advisory_abandoned else [])],
        )
        # A wrong BINDING is reported only over a clean sync. A source that failed to
        # reach its provider has a louder problem, and overwriting `PARTIAL` with a
        # warning about code links would hide the failure behind its own consequence —
        # tickets that never arrived cannot resolve to anything either.
        if result.status == "OK" and resolution is not None and resolution.mismatched:
            result.status = CODE_MISMATCH_STATUS
            summary_error = resolution.message()
        await _set_status(
            state_stub, source.source_id, result.status, summary_error, reading_version=reading,
        )
        return result
    finally:
        await close_channel_safely(ticket_channel)
        await close_channel_safely(state_channel)
        await close_channel_safely(graph_channel)


async def _advisory_tail(
    source: TicketSourceToPoll,
    result: TicketSyncResult,
    ticket_stub: TicketingServiceStub,
    state_stub: StateServiceStub,
    graph_stub: GraphServiceStub,
) -> None:
    """The three graph statements and the re-arm, in the order their reasons require.

    Extracted so the caller's ONE budget reads as one statement. Nothing here decides whether
    a ticket was synced — the cursor is already committed when this runs — and the order
    inside it is load-bearing, which is why it is a function rather than four inline calls
    somebody may later reorder.
    """
    # Re-arm distillation for tickets still ``pending`` that did NOT change this sweep (a
    # prior distill failed or timed out — their fingerprint was already stored by the sync,
    # so the diff skips them and they would otherwise never retry). Re-fetch a bounded slice
    # of their bodies and add them to the distillable set so the batched distill picks them
    # up on this and later sweeps until they succeed. Each re-fetched body is written to its
    # node first — the record is no proof the node exists (2026-09-30: 816 records without
    # one) — and no counter moves: a re-arm is not a change.
    already = {item.external_id for item in result.distillable}
    room = min(_MAX_PENDING_REDISTILL, _MAX_DISTILL_PER_SWEEP - len(result.distillable))
    if room > 0:
        result.distillable.extend(
            await _collect_pending_redistill(
                source, already, room, ticket_stub, state_stub, graph_stub,
            ),
        )

    # AF-147, BEFORE the reconcile, because the reconcile is what re-asserts the edge: two
    # records pointing at ONE note means one ticket's distillation overwrote another's, and
    # re-asserting that edge every sweep is how the contradiction survived. Re-arming both is
    # the only honest repair — which of them owns the surviving body cannot be told from here.
    await _rearm_shared_distill_notes(source, state_stub)

    # Reconcile the graph's denormalised ``distill_state`` with Postgres truth. The
    # ``:Ticket`` node is what the UI reads, but only ``advance_ticket_distill`` writes the
    # state forward — so a node created ``pending`` before its distill completes (or a
    # missed/failed forward write) would otherwise show ``pending`` in the UI forever even
    # though the record is ``distilled``. One idempotent batch heals it every sweep.
    await _reconcile_graph_distill_state(source, state_stub, graph_stub)

    # Make `(Ticket)-[:MENTIONS]->(code)` equal what the distillation evidence implies
    # (AF-69), and restamp the distilled notes' provenance (AF-68). Placed next to the
    # `distill_state` reconcile because it is the same kind of statement about the same
    # nodes: the graph holds a denormalised fact, and the sweep makes it true again rather
    # than trusting every writer to have got it right.
    #
    # The code-resolution verdict is asked by the CALLER right after this returns, because
    # this reconcile is what makes the `MENTIONS` set true — the verdict must read settled
    # evidence rather than race it.
    await _reconcile_ticket_mentions(source.project_id, graph_stub)


async def _mark_stale(
    source_id: str, external_id: str, record: TicketRecord | None,
    state_stub: StateServiceStub, graph_stub: GraphServiceStub,
) -> None:
    marked = await state_stub.mark_ticket_records_stale(
        MarkTicketRecordsStaleRequest(source_id=source_id, external_ids=[external_id]),
    )
    if not marked.marked or not record or not record.graph_fqn:
        return
    stamp = build_ticket_distill_state_node(record.graph_fqn, "stale", record.knowledge_fqn)
    try:
        written = await upsert_rows(graph_stub, nodes=[stamp])
        if not written.nodes:
            logger.warning("ticket sync: no ticket node to mark stale for %s", record.graph_fqn)
    except (GRPCError, OSError, TimeoutError):
        logger.warning("ticket sync: stale graph stamp failed for %s", record.graph_fqn, exc_info=True)


async def _sync_one_ticket(
    source: TicketSourceToPoll,
    summary: TicketSummary,
    stored: TicketRecord | None,
    ticket_stub: TicketingServiceStub,
    state_stub: StateServiceStub,
    graph_stub: GraphServiceStub,
    result: TicketSyncResult,
) -> bool:
    """Fetch, project, and record one changed ticket. Returns ``True`` on success
    (or handled-stale / body-unchanged), ``False`` on a collected failure. Never
    raises for a single ticket — that is the errors-as-data contract.

    ``stored`` is this ticket's existing ``ticket_record`` (``None`` for a
    brand-new ticket). It carries the authoritative content-hash watermark used for
    the tier-2 body diff below.
    """
    external_id = summary.external_id
    subject = summary.subject

    try:
        got = await ticket_stub.get_ticket(
            GetTicketRequest(
                user_id=source.owner_id,
                provider=source.provider,
                external_id=external_id,
                project_identifier=source.project_identifier,
            ),
        )
    except GRPCError as exc:
        result.tickets_failed += 1
        result.errors.append(f"{external_id}: get_ticket: {exc.message}")
        await _record_run(
            state_stub, source.source_id, external_id, subject,
            "failed", str(exc.message),
        )
        return False

    if not got.found:
        # Deleted / access revoked: mark the local record stale (knowledge kept,
        # NOT deleted — a human/curator decides), never treat as an error.
        await _mark_stale(source.source_id, external_id, stored, state_stub, graph_stub)
        result.tickets_stale += 1
        await _record_run(
            state_stub, source.source_id, external_id, subject,
            "skipped", "ticket not found in source (marked stale)",
        )
        return True

    ticket = got.ticket

    # Tier-2 authoritative body diff. updated_on moved (tier 1 let it through), but
    # if the substantive body (subject/description/status/journals) hashes
    # identically to our stored watermark there is nothing to re-distill: write the
    # node from the body just read (`_write_ticket_node` says why the record is no
    # proof it exists), then advance only the updated_on watermark so tier 1 skips it
    # next sweep. This keeps the content-hash — not updated_on — the final re-distill
    # authority (ADR-056), and guards providers whose updated_on drifts more coarsely
    # than the body. A brand-new ticket (``stored is None``) always falls through.
    try:
        if (
            stored is not None and stored.distill_status != "stale"
            and stored.fingerprint and stored.fingerprint == ticket.fingerprint
        ):
            await _write_ticket_node(source, ticket, graph_stub, unchanged=stored)
            await _advance_updated_on_watermark(stored, ticket, state_stub)
            result.tickets_skipped += 1
            return True
        graph_fqn = await _project(source, ticket, state_stub, graph_stub)
    except _ProjectionFailed as exc:
        result.tickets_failed += 1
        result.errors.append(f"{external_id}: {exc.step}: {exc.message}")
        await _record_run(
            state_stub, source.source_id, external_id, subject, "failed", exc.message,
        )
        return False

    # Successful projection. NOT journaled here: distillation (phase 5) owns the
    # ingest journal and will write a "distilled" row when the agent runs. The
    # ticket stands as distill_status="pending" in ticket_record meanwhile.
    # Emit it as distillable so the sweep workflow dispatches the distill agent
    # over exactly the tickets that changed this sweep (the body was already
    # fetched above — no re-fetch).
    result.distillable.append(
        _build_distill_item(ticket, graph_fqn, _status_mapping_of(source)),
    )
    result.tickets_written += 1
    return True


class _ProjectionFailed(Exception):  # noqa: N818 — named for what the caller reads
    """A ticket could not be written: ``step`` says which write, ``message`` what it answered."""

    def __init__(self, step: str, message: str) -> None:
        super().__init__(f"{step}: {message}")
        self.step = step
        self.message = message


async def _write_ticket_node(
    source: TicketSourceToPoll, ticket: Ticket, graph_stub: GraphServiceStub,
    *, unchanged: TicketRecord | None = None,
) -> str:
    """Write one ticket's ``:Ticket`` node and its edges from the body just read; its FQN.

    Every read of a ticket's body ends here, changed or not. The record's fingerprint is not
    evidence that the node exists: on 2026-09-30 a graph-service that did not read the batch
    answered "0 written", 816 records were stored without their nodes, and each path that
    trusted the fingerprint (the tier-2 hit, the pending re-arm) kept them invisible to the UI
    and to the distiller, which reads the node. A MERGE of what the tracker just said is cheap
    and idempotent; whether to DISTIL is the fingerprint's question, not this one's.

    Raises :class:`_ProjectionFailed` naming the write that failed — a graph-service that
    answers without applying the batch included (``graph_batch.BatchNotAppliedError``).
    """
    nodes, edges = build_ticket_graph(source.project_id, source.provider, source.provider, source.base_url, ticket)
    if unchanged is not None and unchanged.distill_status == _DISTILLED_STATE:
        retain_distillation(nodes, edges, unchanged)
    try:
        await upsert_rows(graph_stub, nodes=nodes, edges=edges)
    except GRPCError as exc:
        raise _ProjectionFailed("graph write", str(exc.message)) from exc
    return ticket_fqn(source.project_id, source.provider, ticket.external_id)


async def _project(
    source: TicketSourceToPoll,
    ticket: Ticket,
    state_stub: StateServiceStub,
    graph_stub: GraphServiceStub,
) -> str:
    """Write one ticket's ``:Ticket`` node, then its record as ``pending`` — the order the
    watermark discipline needs (ADR-056 §3). Returns the node's FQN.

    The record carries the reading that produced the fingerprint (ADR-173). Raises
    :class:`_ProjectionFailed` naming the write that failed; nothing is written after it.
    """
    graph_fqn = await _write_ticket_node(source, ticket, graph_stub)
    # Advance the per-ticket watermark ONLY after the graph node is written.
    # ``updated_on`` is set post-construction so an unset ticket timestamp stays
    # unset (a betterproto message field rejects an explicit None).
    record = TicketRecord(
        source_id=source.source_id,
        external_id=ticket.external_id,
        fingerprint=ticket.fingerprint,
        subject=ticket.subject,
        distill_status=PENDING_DISTILL_STATE,
        graph_fqn=graph_fqn,
        reading_version=ticket.reading_version,
    )
    if ticket.updated_on is not None:
        record.updated_on = ticket.updated_on
    try:
        await state_stub.upsert_ticket_record(UpsertTicketRecordRequest(record=record))
    except GRPCError as exc:
        raise _ProjectionFailed("upsert_record", str(exc.message)) from exc
    return graph_fqn


async def _reread_older_readings(
    source: TicketSourceToPoll,
    reading_version: int,
    already: set[str],
    deadline: float,
    ticket_stub: TicketingServiceStub,
    state_stub: StateServiceStub,
    graph_stub: GraphServiceStub,
    result: TicketSyncResult,
) -> None:
    """Read again the oldest ``_MAX_REREAD_PER_SWEEP`` records an older reading of the
    tracker wrote (ADR-173), each through the sync of one ticket: a body the new reading
    reads differently is re-projected and goes to distillation; one it reads the same keeps
    its distillation and records the reading.

    What it does not do: move the cursor (these tickets are behind it and did not change in
    the tracker), or read past the listing loop's ``deadline``. A record whose ticket is
    gone upstream is marked stale by the sync and drops out of the slice; one that fails is
    named with its cause and stays in the slice for the next sweep.
    """
    if reading_version <= 0 or monotonic() >= deadline:
        return
    try:
        slice_ = await state_stub.list_ticket_records(
            ListTicketRecordsRequest(
                source_id=source.source_id,
                read_before_version=reading_version,
                limit=_MAX_REREAD_PER_SWEEP,
            ),
        )
    except GRPCError as exc:
        logger.warning(
            "ticket sync: %s could not read which records an older reading wrote: %s",
            source.source_id, exc.message, exc_info=True,
        )
        return
    for record in slice_.records:
        if monotonic() >= deadline:
            logger.warning(
                "ticket sync: %s re-read %d records an older reading wrote before the loop's "
                "%ss ran out; the rest are read again next sweep",
                source.source_id, result.tickets_reread, _TICKET_LOOP_TIMEOUT_SECONDS,
            )
            return
        if record.external_id in already:
            continue
        result.tickets_reread += 1
        await _sync_one_ticket(
            source,
            TicketSummary(external_id=record.external_id, subject=record.subject),
            record, ticket_stub, state_stub, graph_stub, result,
        )


def _status_mapping_of(source: TicketSourceToPoll) -> dict[str, str]:
    """The binding's status classification, decoded from the text state-service stores.

    Decoded per ticket rather than once per sweep, deliberately: it is a `json.loads` of
    a handful of pairs next to a Redmine fetch and a graph write, and a cache on the
    dataclass would be a second place where a stale mapping could live. An unusable
    stored entry is dropped here and the tracker answers for that status (the write hop
    refuses such an entry outright — this is the older-row path).
    """
    raw = (source.status_mapping_json or "").strip()
    if not raw:
        return {}
    try:
        decoded = json.loads(raw)
    except json.JSONDecodeError:
        logger.warning(
            "ticket sync: source %s carries an unreadable status_mapping; every ticket "
            "of this binding falls back to the tracker's own is_closed bit",
            source.source_id,
        )
        return {}
    mapping, _rejected = parse_status_mapping(decoded)
    return mapping


def _build_distill_item(
    ticket: Ticket, graph_fqn: str, status_mapping: Mapping[str, str] | None = None,
) -> TicketDistillItem:
    """A REFERENCE to one synced ticket (external_id + subject) + the watermark
    fields the workflow re-supplies when stamping it done. The agent reads the full
    body itself via ``get_ticket`` (the graph node written by the sync holds the
    whole ticket), so no ticket text crosses the Temporal activity argument.

    The lifecycle verdict travels beside the reference because it is a JUDGEMENT about
    where the ticket stands, not a piece of its text — the same reasoning that lets
    ``pattern_hint`` ride here."""
    updated_seconds = (
        ticket.updated_on.seconds if ticket.updated_on is not None else 0
    )
    verdict = classify_ticket_lifecycle(
        status_id=ticket.status_id,
        is_closed=ticket.status_is_closed,
        mapping=status_mapping,
        tracker_lifecycle=ticket.tracker_lifecycle,
    )
    return TicketDistillItem(
        external_id=ticket.external_id,
        subject=ticket.subject,
        fingerprint=ticket.fingerprint,
        updated_on_seconds=updated_seconds,
        graph_fqn=graph_fqn,
        lifecycle=verdict.state,
        lifecycle_decided_by=verdict.decided_by,
        reading_version=ticket.reading_version,
    )


async def _advance_updated_on_watermark(
    stored: TicketRecord,
    ticket: Ticket,
    state_stub: StateServiceStub,
) -> None:
    """Bump ONLY the ``updated_on`` watermark of an already-synced ticket whose body
    is unchanged (a tier-2 hit).

    Copies every other field forward — fingerprint, subject, distill_status,
    knowledge_fqn, graph_fqn, last_distilled_at — because ``UpsertTicketRecord``
    REPLACES the whole row; the point is to move the cheap watermark WITHOUT
    resetting ``distill_status`` to ``pending`` (which would re-arm the LLM) or
    dropping the distilled knowledge link. The reading is the ticket's: a body a newer
    reading reads the same way is now that reading's (ADR-173). Best-effort: a failed bump just leaves the
    old watermark, so tier 1 re-fetches next sweep and tier 2 skips again —
    self-correcting, never fatal to the source sync.
    """
    record = TicketRecord(
        source_id=stored.source_id,
        external_id=stored.external_id,
        fingerprint=stored.fingerprint,
        subject=stored.subject or ticket.subject,
        distill_status=stored.distill_status,
        distill_error=stored.distill_error,
        knowledge_fqn=stored.knowledge_fqn,
        graph_fqn=stored.graph_fqn,
        reading_version=ticket.reading_version,
    )
    if ticket.updated_on is not None:
        record.updated_on = ticket.updated_on
    if stored.last_distilled_at is not None:
        record.last_distilled_at = stored.last_distilled_at
    try:
        await state_stub.upsert_ticket_record(
            UpsertTicketRecordRequest(record=record),
        )
    except GRPCError as exc:
        logger.warning(
            "ticket sync: updated_on watermark bump failed for %s/%s: %s",
            stored.source_id, stored.external_id, exc.message,
        )


async def _collect_pending_redistill(
    source: TicketSourceToPoll,
    already: set[str],
    room: int,
    ticket_stub: TicketingServiceStub,
    state_stub: StateServiceStub,
    graph_stub: GraphServiceStub,
) -> list[TicketDistillItem]:
    """Re-fetch bodies for tickets still ``pending`` that did NOT change this
    sweep, so a distill that earlier failed or timed out gets retried — and so the
    tickets a large import wrote beyond one sweep's distillation bound get their turn.

    At most ``room`` per sweep, the OLDEST first (state-service orders the slice by
    ``updated_on``), read as that slice rather than filtered out of the whole source.
    Best-effort per ticket: a re-fetch that errors is skipped (a later sweep retries);
    one that 404s is marked stale (it was deleted upstream) so it drops out of the
    pending set instead of being re-fetched every sweep forever. Never raises — a gone
    pending body must not sink the whole source sync.

    The distiller reads the ticket from its GRAPH node, not from this fetch, so the node is
    written from this fetch before the ticket is handed on — always, because a pending record
    is no proof its node exists (on 2026-09-30 816 records were stored for nodes a
    graph-service never wrote, and the distiller got 404 on every one). A body that reads
    differently now — a newer reading of the tracker (ADR-173), or a change that did not move
    ``updated_on`` — rewrites the record too; otherwise the note would be distilled from the
    old text and stamped with the new fingerprint, and nothing would ever read the ticket
    again. A body that reads the same leaves the record as it is.
    """
    try:
        slice_ = await state_stub.list_ticket_records(
            ListTicketRecordsRequest(
                source_id=source.source_id,
                distill_status=PENDING_DISTILL_STATE,
                limit=room + len(already),
            ),
        )
    except GRPCError as exc:
        logger.warning(
            "ticket sync: pending re-arm for %s could not read its slice: %s",
            source.source_id, exc.message,
        )
        return []
    pending = [r for r in slice_.records if r.external_id not in already][:room]
    out: list[TicketDistillItem] = []
    for record in pending:
        try:
            got = await ticket_stub.get_ticket(
                GetTicketRequest(
                    user_id=source.owner_id,
                    provider=source.provider,
                    external_id=record.external_id,
                    project_identifier=source.project_identifier,
                ),
            )
        except GRPCError as exc:
            logger.warning(
                "ticket sync: pending re-fetch failed for %s/%s: %s",
                source.source_id, record.external_id, exc.message,
            )
            continue
        if not got.found:
            # Deleted upstream while pending — mark stale (knowledge kept, never
            # auto-deleted) so it stops being re-fetched every sweep.
            try:
                await _mark_stale(source.source_id, record.external_id, record, state_stub, graph_stub)
            except GRPCError as exc:
                logger.warning(
                    "ticket sync: could not mark stale %s/%s: %s",
                    source.source_id, record.external_id, exc.message,
                )
            continue
        try:
            if got.ticket.fingerprint != record.fingerprint:
                graph_fqn = await _project(source, got.ticket, state_stub, graph_stub)
            else:
                graph_fqn = await _write_ticket_node(source, got.ticket, graph_stub)
        except _ProjectionFailed as exc:
            logger.warning(
                "ticket sync: pending %s/%s could not be written to the graph (%s) — not "
                "distilled this sweep",
                source.source_id, record.external_id, exc,
            )
            continue
        out.append(
            _build_distill_item(got.ticket, graph_fqn, _status_mapping_of(source)),
        )
    return out


async def _rearm_shared_distill_notes(
    source: TicketSourceToPoll,
    state_stub: StateServiceStub,
) -> list[str]:
    """Re-arm every ticket whose note is also another ticket's note (AF-147).

    ``upsert_by_title`` matches on the title, so a distillation that titled its note
    with somebody else's ticket number overwrote that ticket's note and reported the
    survivor's FQN for itself. Both records then point at one entry, and one ticket's
    knowledge is gone. Live: tickets 10599 and 10622.

    Both sides are re-armed, not one. Which of them owns the surviving body is exactly
    what cannot be told from here — the title says one ticket, the tags say another,
    and both were written by the same model in the same pass. Re-distilling both costs
    two agent runs and is correct; picking a winner is a guess that destroys the other
    half a second time. The write path now keeps them in separate slots
    (``source_key``), so the retry cannot repeat the collision.

    ``knowledge_fqn`` is cleared with the status, otherwise the reconcile below
    re-asserts the very ``DISTILLED_FROM`` edge this is undoing — that re-assertion is
    why the pair survived every sweep since it was created. The reconcile reads its
    records AFTER this runs, so it sees them ``pending``.

    The pairs are found by state-service (``ListSharedDistillNotes``, a ``GROUP BY``),
    not by reading every record of the source into this sweep (ADR-174).
    """
    try:
        found = await state_stub.list_shared_distill_notes(
            ListSharedDistillNotesRequest(source_id=source.source_id),
        )
    except GRPCError as exc:
        logger.warning(
            "ticket sync: shared-note check for %s could not read: %s",
            source.source_id, exc.message,
        )
        return []
    shared: dict[str, list[TicketRecord]] = {}
    for record in found.records:
        shared.setdefault(record.knowledge_fqn, []).append(record)

    rearmed: list[str] = []
    for knowledge_fqn, owners in shared.items():
        if len(owners) < 2:
            continue
        logger.warning(
            "ticket sync: %s is the note of %d tickets (%s) — one distillation "
            "overwrote another's; re-arming all of them",
            knowledge_fqn, len(owners),
            ", ".join(r.external_id for r in owners),
        )
        for record in owners:
            # UpsertTicketRecord REPLACES the row, so the whole watermark travels back
            # (same reason `advance_ticket_distill` re-supplies it).
            repaired = TicketRecord(
                source_id=record.source_id,
                external_id=record.external_id,
                fingerprint=record.fingerprint,
                subject=record.subject,
                distill_status="pending",
                distill_error=(
                    f"note {knowledge_fqn} was shared with ticket(s) "
                    f"{', '.join(r.external_id for r in owners if r is not record)} — "
                    f"re-distilling into this ticket's own entry"
                ),
                graph_fqn=record.graph_fqn,
                reading_version=record.reading_version,
            )
            if record.updated_on:
                repaired.updated_on = record.updated_on
            await state_stub.upsert_ticket_record(
                UpsertTicketRecordRequest(record=repaired),
            )
            rearmed.append(record.external_id)
    if rearmed:
        logger.info(
            "ticket sync: re-armed %d ticket(s) sharing a distilled note in %s",
            len(rearmed), source.project_id,
        )
    return rearmed


async def _reconcile_graph_distill_state(
    source: TicketSourceToPoll,
    state_stub: StateServiceStub,
    graph_stub: GraphServiceStub,
) -> None:
    """Assert the graph ``:Ticket.distill_state`` from the authoritative Postgres
    records, in one idempotent batch — for the records distilled within
    ``_RECONCILE_WINDOW``, not the source's whole history (ADR-174; the window's
    limit is named at the constant).

    Best-effort: the graph is a denormalised projection, so a reconcile failure is
    logged and the next sweep retries — it must not fail the sync. The stamp sets only
    these keys and only on a node that exists (``existing_only``): every other property
    stays intact, and a missing node is reported rather than created. Also (re)asserts the
    ``(KnowledgeEntry)-[:DISTILLED_FROM]->(Ticket)`` link for records that carry a
    ``knowledge_fqn``, so the ticket↔knowledge edge backfills for tickets distilled
    before this edge existed — same idempotent MERGE, no duplicates.
    """
    try:
        window = await state_stub.list_ticket_records(
            ListTicketRecordsRequest(
                source_id=source.source_id,
                distill_status=_DISTILLED_STATE,
                distilled_since=Timestamp(
                    seconds=int((datetime.now(UTC) - _RECONCILE_WINDOW).timestamp()),
                ),
            ),
        )
    except GRPCError as exc:
        logger.warning(
            "ticket sync: distill_state reconcile for %s could not read its window: %s",
            source.source_id, exc.message,
        )
        return
    distilled = [r for r in window.records if r.graph_fqn]
    if not distilled:
        return
    nodes = [
        build_ticket_distill_state_node(r.graph_fqn, _DISTILLED_STATE, r.knowledge_fqn)
        for r in distilled
    ]
    edges = [
        build_distilled_from_edge(r.knowledge_fqn, r.graph_fqn)
        for r in distilled
        if r.knowledge_fqn
    ]
    try:
        written = await upsert_rows(graph_stub, nodes=nodes, edges=edges)
    except GRPCError as exc:
        logger.warning(
            "ticket sync: graph distill_state reconcile failed: %s", exc.message,
        )
        return
    # The stamps are `existing_only`: a ticket whose node is missing is not created as a husk,
    # it is simply not counted. Said here, because nothing else will — the record still says
    # distilled, and the node comes back only when the sweep next reads that ticket's body.
    if written.nodes < len(nodes):
        logger.warning(
            "ticket sync: %d of %d distilled tickets of source %s have no :Ticket node — "
            "their distill_state stamp found nothing to mark (a stamp never creates a ticket); "
            "each returns when the sweep next reads its body",
            len(nodes) - written.nodes, len(nodes), source.source_id,
        )


async def _reconcile_ticket_mentions(
    project_id: str, graph_stub: GraphServiceStub,
) -> None:
    """Bring the ticket→code links level with their evidence (AF-69, AF-68).

    Best-effort for the same reason the ``distill_state`` reconcile above is: these are
    derived facts, and a sweep that fails to refresh them must not fail the sync that
    produced the tickets. The next sweep repeats the whole reconcile, so nothing is lost
    by skipping one — which is only true because the reconcile is a set assertion rather
    than an increment.
    """
    try:
        await graph_stub.reconcile_ticket_mentions(
            ProjectRequest(project_id=project_id),
        )
    except GRPCError as exc:
        logger.warning(
            "ticket sync: ticket mention reconcile failed for %s: %s",
            project_id, exc.message,
        )


@dataclass
class _ResolutionVerdict:
    """How much of a source's distilled knowledge actually reaches THIS project's code.

    Every count here is a `reason` from `GetTicketCodeLinks(diagnose=True)`, which is the
    same counter that decides which patterns become links — the diagnosis and the decision
    run one code path or it is not a diagnosis (AF-69). Nothing is recomputed here.
    """

    sampled: int = 0
    #: The ticket resolved to at least one code entity. The only positive evidence.
    linked: int = 0
    #: Patterns were named and matched NOTHING in this project — the shape that means the
    #: tickets describe code living somewhere else.
    no_match: int = 0
    #: Patterns matched MORE than the precision guard allows. The code IS here; the pattern
    #: is a subsystem word rather than a reference.
    topic_word: int = 0
    #: The note named no code at all. A ticket may legitimately not be about code.
    no_patterns: int = 0
    #: No live distilled note yet. Absence of evidence, not evidence of a wrong binding.
    not_distilled: int = 0

    @property
    def mismatched(self) -> bool:
        """Does the evidence say this binding points at the wrong repositories?

        `linked == 0 AND no_match > 0`, and BOTH halves are load-bearing. The obvious
        predicate — "warn whenever a ticket resolves to nothing" — fires on a correctly
        bound source, measured on the live stand 2026-08-24:

            project a9000000, source bound to foreign repos   102 of 102 unlinked
            project a5000000, correctly bound                  65 linked,
                                                               38 unlinked, 18 of them no_match

        A healthy source HAS `no_match` tickets — patterns that are ClickHouse tables, host
        names, domain words. What it never has is zero linked ones. So `linked` is the half
        that discriminates, and `no_match` is the half that says the cause is a missing
        repository rather than tickets that simply are not about code.

        `topic_word` and `no_patterns` are deliberately NOT evidence: the first proves the
        code IS present (the pattern matched too much), and the second is a ticket nobody
        wrote code for. `not_distilled` is not evidence either — it is a sweep that has not
        finished, and warning on it would fire on every newly bound source before its first
        distillation, which is precisely the false alarm that gets a warning switched off.
        """
        return self.linked == 0 and self.no_match > 0

    def message(self) -> str:
        """What the operator reads. Names the count, the sample and the one action."""
        return (
            f"{self.no_match} of {self.sampled} sampled tickets distilled fine and matched "
            f"no code in this project, and none matched any. The binding most likely points "
            f"at a project whose repositories do not contain the code these tickets describe "
            f"— check the repositories on this project, or bind the source to another one."
        )


def _tally_reasons(diagnosis: dict[str, Any]) -> _ResolutionVerdict:
    """Fold per-ticket reasons into one verdict. Pure, so the predicate is testable alone."""
    verdict = _ResolutionVerdict()
    for entry in diagnosis.values():
        if not isinstance(entry, dict):
            continue
        verdict.sampled += 1
        reason = str(entry.get("reason") or "")
        if reason == "linked":
            verdict.linked += 1
        elif reason == "no_match":
            verdict.no_match += 1
        elif reason == "topic_word":
            verdict.topic_word += 1
        elif reason == "no_patterns":
            verdict.no_patterns += 1
        elif reason == "not_distilled":
            verdict.not_distilled += 1
    return verdict


#: How many about-to-be-distilled tickets get their previous outcome looked up.
#: Generous enough to cover a full pending re-arm (`_MAX_PENDING_REDISTILL`) plus a
#: batch, and bounded for the same reason the resolution sample is.
_MAX_HINT_LOOKUP = 60


def _hint_for_reason(reason: str, patterns: list[str], matches: dict[str, int]) -> str:
    """One sentence telling the distill agent what its LAST patterns did (AF-146).

    Returns "" wherever there is nothing useful to say, and the most important of those
    is `linked`: a ticket whose patterns already reached code must be left completely
    alone. Saying "you did fine" would still change the prompt, and a prompt that
    changes has to be assumed to change the output — so the control the audit item asks
    for is enforced by producing NO TEXT, not by producing reassuring text.

    `not_distilled` is silent for a different reason: there is no previous run to report
    on, so any sentence would be about nothing.
    """
    named = ", ".join(f"`{p}`" for p in patterns[:5])
    if reason == "no_match":
        return (
            f"Last time this ticket was distilled its affected_patterns matched NOTHING "
            f"in this project ({named}). Do not reuse them: find the real modules, "
            f"classes or files with search_code / grep_code first, and name those."
        )
    if reason == "topic_word":
        widest = max(patterns, key=lambda p: matches.get(p, 0), default="")
        count = matches.get(widest, 0)
        return (
            f"Last time this ticket was distilled its affected_patterns matched too "
            f"broadly to be references (`{widest}` alone matched {count} entities), so "
            f"they were dropped and the ticket linked to no code. Name the specific "
            f"modules or classes the ticket touched, not the subsystem word."
        )
    if reason == "no_patterns":
        return (
            "Last time this ticket was distilled the note named no code at all. If the "
            "ticket really is not about code that is the right answer — but if it is, "
            "find the modules it touched with search_code and set affected_patterns."
        )
    return ""


async def _pattern_hints(
    project_id: str,
    items: list[TicketDistillItem],
    graph_stub: GraphServiceStub,
) -> dict[str, str]:
    """Per-ticket feedback on the PREVIOUS distillation, keyed by external id (AF-146).

    The loop this closes was open by construction: `linked_count=0` and the pattern
    warning are returned to a MACHINE writer that does not read its own return value,
    and the precision guard's rejection is logged inside graph-service where nobody
    looks. The signal existed and had no path back into the next prompt, so every
    re-distillation repeated the same mistake.

    Reuses `GetTicketCodeLinks(diagnose=True)` rather than deriving anything new — the
    counter that decides which patterns become links must be the one that explains why
    they did not (AF-69). Best-effort: a hint is an improvement and never a
    precondition, so an unreachable graph-service costs this sweep its hints and
    nothing else.
    """
    ids = [item.external_id for item in items if item.external_id][:_MAX_HINT_LOOKUP]
    if not ids:
        return {}
    try:
        resp = await graph_stub.get_ticket_code_links(
            TicketCodeLinksRequest(
                project_id=project_id, external_ids=ids, diagnose=True,
            ),
        )
    except GRPCError as exc:
        logger.warning(
            "ticket sync: pattern-hint lookup failed for %s: %s", project_id, exc.message,
        )
        return {}
    try:
        diagnosis = json.loads(resp.json_payload or "{}").get("diagnosis") or {}
    except json.JSONDecodeError:
        return {}
    if not isinstance(diagnosis, dict):
        return {}
    hints: dict[str, str] = {}
    for external_id, entry in diagnosis.items():
        if not isinstance(entry, dict):
            continue
        hint = _hint_for_reason(
            str(entry.get("reason") or ""),
            [str(p) for p in (entry.get("patterns") or [])],
            {str(k): int(v) for k, v in (entry.get("pattern_matches") or {}).items()},
        )
        if hint:
            hints[str(external_id)] = hint
    return hints


async def _check_code_resolution(
    source: TicketSourceToPoll,
    state_stub: StateServiceStub,
    graph_stub: GraphServiceStub,
) -> _ResolutionVerdict | None:
    """Does this source's distilled knowledge reach this project's code at all (AF-148)?

    Runs EVERY sweep rather than only after the first distillation, and that is the whole
    reason it works as a poll status. The audit item asked for a check "after the first
    distillation"; a one-shot check would answer once and then be a stale claim forever,
    while the poll status is overwritten on every sweep. Re-deciding it each time makes the
    warning both fire and SELF-HEAL: rebind the source correctly and the next sweep clears
    it with nobody remembering to.

    Returns `None` when the question could not be asked — an unreachable graph-service, or
    no distilled records yet. `None` is not "fine": the caller must leave the status alone
    rather than stamp `OK` over a warning it failed to re-derive.
    """
    project_id = source.project_id
    try:
        sampled = await state_stub.list_ticket_records(
            ListTicketRecordsRequest(
                source_id=source.source_id,
                distill_status=_DISTILLED_STATE,
                limit=_MAX_RESOLUTION_SAMPLE,
            ),
        )
    except GRPCError as exc:
        logger.warning(
            "ticket sync: code-resolution sample for %s could not be read: %s",
            source.source_id, exc.message,
        )
        return None
    sample = [record.external_id for record in sampled.records if record.external_id]
    if not sample:
        return None
    try:
        resp = await graph_stub.get_ticket_code_links(
            TicketCodeLinksRequest(
                project_id=project_id, external_ids=sample, diagnose=True,
            ),
        )
    except GRPCError as exc:
        logger.warning(
            "ticket sync: code-resolution check failed for %s: %s",
            project_id, exc.message,
        )
        return None
    try:
        payload = json.loads(resp.json_payload or "{}")
    except json.JSONDecodeError as exc:
        # A malformed body from a real server. Deliberately narrow: a `TypeError` here
        # would be a programming error on our side and must stay loud rather than be
        # swallowed into a `None` that reads as "nothing to report".
        logger.warning(
            "ticket sync: code-resolution payload unreadable for %s: %s", project_id, exc,
        )
        return None
    diagnosis = payload.get("diagnosis") or {}
    if not isinstance(diagnosis, dict) or not diagnosis:
        return None
    return _tally_reasons(diagnosis)


@activity.defn
async def set_ticket_source_poll_status(
    source_id: str, status: str, error: str,
) -> None:
    """Record a poll outcome for UI observability. Used by the sweep workflow to
    stamp a binding FAILED when the whole ``sync_ticket_source`` activity raises
    (its own end-of-run status write never reached)."""
    stub, channel = create_stub(
        StateServiceStub, settings.state_service_host,
        timeout=deadline_for_budget(TICKET_SYNC_BUDGET_S),
    )
    try:
        await _set_status(stub, source_id, status, error)
    finally:
        await close_channel_safely(channel)


@activity.defn
async def mint_ticket_distill_token(
    owner_id: str,
    project_id: str,
    ttl_seconds: int = LEGACY_DISTILL_TOKEN_TTL_SECONDS,
) -> str:
    """Mint a short-lived Council session token AS the binding owner (whose
    Redmine key it is), for the host distill agent's ``store_knowledge`` calls.

    ``ttl_seconds`` is chosen by the WORKFLOW, from the budget of the one dispatch the token
    rides on — this activity cannot know how long the job it feeds may run. The default is
    only for a sweep recorded before that (see ``LEGACY_DISTILL_TOKEN_TTL_SECONDS``).

    Runs IN-STACK (the orchestrator holds the deployment ``jwt_secret``), so the
    host ``agent-job-worker`` never sees the secret — it receives this ready
    token and renders its MCP config from it (mirrors ``mint_ingest_token``). The
    token needs the owner's platform ``role`` + the project's ``company_id`` to
    pass the gateway RBAC (owner/admin bypass + cross-company 404); those are
    resolved here via ``GetUser`` / ``GetProject`` rather than threaded through
    the poll listing (state-service is untouched, ADR-056 phase 5). Returns "" when
    the secret or owner is missing, or the identity cannot be resolved → the host
    job fails every ticket closed.
    """
    if not settings.jwt_secret or not owner_id:
        logger.error(
            "mint_ticket_distill_token: missing jwt_secret or owner_id (owner=%s)",
            owner_id,
        )
        return ""
    if ttl_seconds <= 0:
        # A token that is already dead would fail every ticket as "not authenticated",
        # which reads as a credential problem; the defect is the caller's arithmetic.
        raise ValueError(
            f"mint_ticket_distill_token: a token lifetime must be positive, got {ttl_seconds}",
        )
    stub, channel = create_stub(
        StateServiceStub, settings.state_service_host,
        timeout=deadline_for_budget(TICKET_SYNC_BUDGET_S),
    )
    try:
        user = await stub.get_user(GetUserRequest(id=owner_id))
        project = await stub.get_project(GetProjectRequest(id=project_id))
    except GRPCError as exc:
        logger.warning(
            "mint_ticket_distill_token: identity resolve failed (owner=%s "
            "project=%s): %s",
            owner_id, project_id, exc.message,
        )
        return ""
    finally:
        await close_channel_safely(channel)
    owner_role = user.user.role or "user"
    company_id = project.project.company_id
    return mint_session_token(
        owner_id,
        settings.jwt_secret,
        role=owner_role,
        company_id=company_id,
        ttl_seconds=ttl_seconds,
        # Who is speaking when the agent writes: this job, for this owner. Without the
        # two, an impediment report the job filed was signed with the owner's bare user
        # id, and the operator read a person where a machine had written.
        email=user.user.email,
        job=TICKET_DISTILL_JOB,
        # The distill agent runs on the host in a fresh `mkdtemp` with
        # `--setting-sources ""`: no checkout, and no context hook to measure a
        # branch even if there were one. Without this claim every
        # `store_knowledge` it makes is refused with advice it cannot follow
        # ("edit a file and the hook will report the branch"), and agents were
        # measured following it into whatever real repository they could find.
        # With it, the ticket's knowledge binds to the project's default
        # branches — where a ticket belongs, and where all 110 anchored distill
        # notes already sit.
        treeless=True,
    )


@activity.defn
async def advance_ticket_distill(
    source_id: str,
    external_id: str,
    fingerprint: str,
    subject: str,
    updated_on_seconds: int,
    graph_fqn: str,
    knowledge_fqn: str,
    reading_version: int = 0,
) -> None:
    """Stamp one ticket ``distilled`` after the agent wrote its knowledge.

    ``reading_version`` is the reading that produced ``fingerprint`` (ADR-173), re-supplied
    with it. Defaulted for an activity a workflow scheduled before the argument existed: that
    ticket is read once more by the re-read slice, which is cheap and self-correcting.

    Re-supplies the watermark fields (fingerprint / subject / updated_on /
    graph_fqn) the sync wrote, because ``UpsertTicketRecord`` REPLACES the whole
    row — advancing distill_status alone would wipe the fingerprint watermark and
    the graph FQN. Called ONLY for a ``distilled`` outcome; a failed distill is
    left ``pending`` (never stamped here) so a later sweep can retry — the same
    trigger-before-advance discipline as the document-ingest watermark.

    Also stamps the graph ``:Ticket`` node ``distill_state='distilled'`` (+ the
    knowledge FQN), because the UI reads that denormalised node, not Postgres — a
    Postgres-only advance leaves the ticket showing ``pending`` in the UI. The
    graph write is best-effort: Postgres is authoritative and the sweep's
    ``_reconcile_graph_distill_state`` heals any missed/failed write next run, so a
    transient graph blip must not fail the advance and re-run a good distill.
    """
    state_stub, state_channel = create_stub(
        StateServiceStub, settings.state_service_host,
        timeout=deadline_for_budget(TICKET_SYNC_BUDGET_S),
    )
    graph_stub, graph_channel = create_stub(
        GraphServiceStub, settings.graph_service_host,
        timeout=deadline_for_budget(TICKET_SYNC_BUDGET_S),
    )
    try:
        record = TicketRecord(
            source_id=source_id,
            external_id=external_id,
            fingerprint=fingerprint,
            subject=subject,
            distill_status=_DISTILLED_STATE,
            knowledge_fqn=knowledge_fqn,
            graph_fqn=graph_fqn,
            last_distilled_at=Timestamp(
                seconds=int(datetime.now(UTC).timestamp()),
            ),
            reading_version=reading_version,
        )
        if updated_on_seconds:
            record.updated_on = Timestamp(seconds=updated_on_seconds)
        await state_stub.upsert_ticket_record(UpsertTicketRecordRequest(record=record))
        if graph_fqn:
            # Stamp the node distilled AND link the distilled note back to the
            # ticket (KnowledgeEntry)-[:DISTILLED_FROM]->(Ticket). Both endpoints
            # already exist (ticket from the sync, knowledge from the agent's
            # store_knowledge), so the edge just connects them.
            edges = (
                [build_distilled_from_edge(knowledge_fqn, graph_fqn)]
                if knowledge_fqn
                else []
            )
            try:
                written = await upsert_rows(
                    graph_stub,
                    nodes=[
                        build_ticket_distill_state_node(
                            graph_fqn, _DISTILLED_STATE, knowledge_fqn,
                        ),
                    ],
                    edges=edges,
                )
            except GRPCError as exc:
                logger.warning(
                    "advance_ticket_distill: graph distill_state write failed for "
                    "%s: %s (Postgres advanced; sweep reconcile will heal it)",
                    graph_fqn, exc.message,
                )
            else:
                if written.nodes < 1:
                    logger.warning(
                        "advance_ticket_distill: %s has no :Ticket node — the distillation is "
                        "recorded, but its stamp found nothing to mark (a stamp never creates "
                        "a ticket); the node returns when the sweep next reads the ticket",
                        graph_fqn,
                    )
    finally:
        await close_channel_safely(state_channel)
        await close_channel_safely(graph_channel)


@activity.defn
async def record_ticket_distill_run(
    source_id: str,
    external_id: str,
    subject: str,
    status: str,
    entries_written: int,
    error: str,
    corrected: bool | None = None,
    attempts: int = 0,
    refused_tools: list[str] | None = None,
) -> None:
    """Append one distill-journal row for a distill outcome (UI observability).

    Best-effort (the underlying journal write is swallowed on failure): the
    journal is observability, not the watermark — a lost row must not fail the
    step and re-run a distill that already succeeded."""
    stub, channel = create_stub(
        StateServiceStub, settings.state_service_host,
        timeout=deadline_for_budget(TICKET_SYNC_BUDGET_S),
    )
    try:
        await _record_run(
            stub, source_id, external_id, subject, status, error, entries_written,
            corrected, attempts, refused_tools,
        )
    finally:
        await close_channel_safely(channel)
