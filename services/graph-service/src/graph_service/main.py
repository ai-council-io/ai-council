from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any

import uvicorn
from ai_council_shared.datastore_probe import start_datastore_probe
from ai_council_shared.grpc_server import serve_grpc
from ai_council_shared.metrics import metrics_route
from ai_council_shared.telemetry import instrument_fastapi, setup_tracing
from fastapi import FastAPI

from graph_service.apoc_export import (
    ApocExportTrigger,
    NullApocExportTrigger,
    TemporalApocExportTrigger,
)
from graph_service.audit import (
    AuditEmitter,
    NullAuditEmitter,
    StateServiceAuditEmitter,
    emit_binding_reconciliations,
    emit_knowledge_repairs,
    emit_rekeys,
    emit_retirements,
    emit_seed_updates,
)
from graph_service.config import settings
from graph_service.diagram_validation import (
    DiagramValidator,
    HttpDiagramValidator,
    NullDiagramValidator,
)
from graph_service.errors import neo4j_to_grpc
from graph_service.extension import build_extension
from graph_service.health import router as health_router
from graph_service.health import set_repository
from graph_service.repository import Neo4jRepository
from graph_service.review_health_metrics import watch_knowledge_review_health
from graph_service.servicer import GraphServiceImpl

if TYPE_CHECKING:
    from graph_service.domain.call_markup_repair import MarkupRepairOutcome
    from graph_service.domain.conventions import BindingReconciliationOutcome

logger = logging.getLogger(__name__)

_repository: Neo4jRepository | None = None
# The HTTP lifespan and the gRPC server are started by one `asyncio.gather`, so they race
# for this global. `if _repository is None` reads and writes across an await and does not
# hold: both coroutines saw None, both built a repository, both connected, and both ran
# `_ensure_indexes` CONCURRENTLY. `CREATE INDEX IF NOT EXISTS` is not idempotent under
# competition — the loser gets `EquivalentSchemaRuleAlreadyExists`, and the label DDL can
# deadlock outright, so a first boot on an empty database left indexes half-created and
# six stack traces in the log. One bootstrap, behind a lock.
_repository_lock = asyncio.Lock()
# Holds a strong reference to the background backfill task so it is not
# garbage-collected mid-flight (asyncio keeps only a weak ref to tasks).
_backfill_task: asyncio.Task[None] | None = None
# The same, for the reader that puts the knowledge review queue's numbers on /metrics (KC-2.9).
_review_health_task: asyncio.Task[None] | None = None
# The same, for the probe that asks Neo4j whether it answers (DatastoreUnreachable).
_datastore_probe_task: asyncio.Task[None] | None = None
# The same, for the BaseEntity pass a start runs behind its gRPC server (KR-63).


async def _connected_repository() -> Neo4jRepository:
    """The one connected repository, built at most once per process."""
    global _repository
    async with _repository_lock:
        if _repository is None:
            repository = Neo4jRepository()
            await repository.connect()
            # Published only after `connect()` returns: a half-connected repository visible
            # to the other coroutine is the same race one layer down.
            _repository = repository
        return _repository


# Startup backfill readiness gate: state-service may still be booting when
# graph-service starts, so retry enumeration a bounded number of times.
_BACKFILL_ENUM_MAX_ATTEMPTS = 10
_BACKFILL_ENUM_RETRY_DELAY_S = 3.0
_BACKFILL_PAGE_SIZE = 100
# Per-call timeout so a hung state-service never wedges the enumeration
# (resilience-at-boundaries); a timeout is retried like any other failure.
_BACKFILL_LIST_TIMEOUT_S = 30.0


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Lifecycle management: connect/disconnect Neo4j, and probe it for /metrics."""
    global _datastore_probe_task
    repository = await _connected_repository()
    set_repository(repository)
    # Readiness's own query every 30 s, so a Neo4j that stops answering shows on /metrics while
    # graph-service stays up — `DatastoreUnreachable`; on 2026-10-06 nothing did.
    _datastore_probe_task = start_datastore_probe("neo4j", repository.ping)
    yield
    _datastore_probe_task.cancel()
    await repository.close()


def create_app() -> FastAPI:
    """Create FastAPI application for health endpoints."""
    app = FastAPI(
        title="Graph Service",
        description="Knowledge graph management service (Neo4j)",
        version="0.1.0",
        lifespan=lifespan,
    )
    app.include_router(health_router)
    app.routes.append(metrics_route())
    instrument_fastapi(app)
    return app


def _build_audit_emitter() -> AuditEmitter:
    """Pick the audit emitter implementation based on configuration."""
    if not settings.audit_log_enabled:
        logger.info("Audit log disabled (AI_COUNCIL_AUDIT_LOG_ENABLED=false)")
        return NullAuditEmitter()
    return StateServiceAuditEmitter(settings.state_service_host)


def _build_diagram_validator() -> DiagramValidator:
    """Pick the knowledge-body validator implementation based on configuration."""
    if not settings.diagram_validator_url:
        logger.info(
            "Diagram validation disabled (AI_COUNCIL_DIAGRAM_VALIDATOR_URL unset) — "
            "knowledge bodies will be stored stamped 'unvalidated'",
        )
        return NullDiagramValidator()
    return HttpDiagramValidator(
        settings.diagram_validator_url,
        timeout=settings.diagram_validator_timeout,
    )


def _build_apoc_export_trigger() -> ApocExportTrigger:
    """Pick the APOC on-mutation trigger implementation based on configuration."""
    if not settings.apoc_export_enabled:
        logger.info(
            "APOC export trigger disabled (AI_COUNCIL_APOC_EXPORT_ENABLED=false)",
        )
        return NullApocExportTrigger()
    return TemporalApocExportTrigger(
        host=settings.temporal_host,
        namespace=settings.temporal_namespace,
        task_queue=settings.apoc_export_task_queue,
        exporter_version=settings.apoc_export_exporter_version,
    )


async def _list_all_project_ids() -> list[str]:
    """Enumerate every project id from state-service (all tenants, paginated).

    Retries the first query to ride out the startup race where state-service
    is not yet accepting connections. Raises if enumeration never succeeds.
    """
    from ai_council_proto.ai_council.common.v1 import Pagination
    from ai_council_proto.ai_council.state.v1 import (
        ListProjectsRequest,
        StateServiceStub,
    )
    from ai_council_shared.grpc_client import close_channel_safely, create_stub
    from ai_council_shared.tenant_scope import scope_every_company

    project_ids: list[str] = []
    stub, channel = create_stub(StateServiceStub, settings.state_service_host)
    try:
        page = 1
        while True:
            resp = None
            for attempt in range(1, _BACKFILL_ENUM_MAX_ATTEMPTS + 1):
                try:
                    resp = await stub.list_projects(
                        ListProjectsRequest(
                            pagination=Pagination(
                                page=page, page_size=_BACKFILL_PAGE_SIZE,
                            ),
                            # A backfill has no tenant of its own: it seeds the
                            # graph for every project that exists (ADR-065).
                            scope=scope_every_company(),
                        ),
                        timeout=_BACKFILL_LIST_TIMEOUT_S,
                    )
                    break
                except Exception:
                    # Bounded retry on every page (not just the first) — seeding
                    # is idempotent, so a transient blip mid-pagination should
                    # not abandon the whole backfill; ride it out and continue.
                    if attempt == _BACKFILL_ENUM_MAX_ATTEMPTS:
                        raise
                    logger.info(
                        "Convention backfill: list_projects failed "
                        "(page %d, attempt %d/%d), retrying in %.0fs",
                        page, attempt, _BACKFILL_ENUM_MAX_ATTEMPTS,
                        _BACKFILL_ENUM_RETRY_DELAY_S,
                    )
                    await asyncio.sleep(_BACKFILL_ENUM_RETRY_DELAY_S)
            projects = list(resp.projects) if resp is not None else []
            project_ids.extend(p.id for p in projects)
            if len(projects) < _BACKFILL_PAGE_SIZE:
                break
            page += 1
    finally:
        await close_channel_safely(channel)
    return project_ids


async def _retire_curation_records(repo: Neo4jRepository) -> None:
    """The nightly curator and the contradiction judge are removed (KC-2.21): their journal, their
    verdict cache and their delivered links are cleared, and the judge's confident acquittals are
    kept as the review calibration's known negatives. One transaction, idempotent: a steady start
    matches nothing and says nothing. A failure leaves the graph as it was until the next start;
    nothing reads those records any more."""
    from graph_service.domain import curation_retirement

    try:
        retired = await curation_retirement.retire_curation_records(repo)
        if retired.changed:
            logger.info(
                "Retired the curator and the contradiction judge (KC-2.21): kept %d confident "
                "acquittal(s) as known-negative pairs for the review calibration; deleted %d "
                "verdict(s), %d curator action(s), %d undeclared contradiction link(s); removed "
                "the freshness stamp from %d entr(ies)",
                retired.acquittals_kept, retired.verdicts_deleted,
                retired.curator_actions_deleted, retired.links_deleted,
                retired.freshness_stamps_removed,
            )
    except Exception:
        logger.warning("retiring the curator's graph records (KC-2.21) failed", exc_info=True)


async def _complete_supersession_wording(repo: Neo4jRepository) -> None:
    """Review's supersession edges written before KR-41 get the words of the verdict that made them
    (`supersession_wording`); it says what it did and what it could not. A failure costs the reader
    those words until the next start, never data."""
    from graph_service.domain.supersession_wording import complete_supersession_wording

    try:
        await complete_supersession_wording(repo)
    except Exception:
        logger.warning("giving review's supersession edges their words (KR-41) failed", exc_info=True)


async def _complete_unstated_answers(repo: Neo4jRepository) -> None:
    """Review answers recorded before KR-45 without a state get the "" of one not judged yet
    (`claim_application.complete_unstated_answers`), so the applier and the health read find them by
    their index. A failure leaves them unfound until the next start, never changes one."""
    from graph_service.domain.claim_application import complete_unstated_answers

    try:
        await complete_unstated_answers(repo)
    except Exception:
        logger.warning("giving review answers without a state the one not judged yet (KR-45) failed", exc_info=True)


async def _complete_content_chars(repo: Neo4jRepository) -> None:
    """Knowledge entries written before KR-49 get the stored length of their body (`entry_length`), which the
    review sweep reads instead of the body. A failure leaves them read as short until the next start, as before."""
    from graph_service.domain.entry_length import complete_content_chars

    try:
        await complete_content_chars(repo)
    except Exception:
        logger.warning("giving knowledge entries the stored length of their body (KR-49) failed", exc_info=True)


async def _complete_review_records(repo: Neo4jRepository) -> None:
    """What knowledge review's stored records lack since a later change, completed once per start — each on its
    own, a failure of one not stopping the other."""
    await _complete_supersession_wording(repo)
    await _complete_unstated_answers(repo)
    await _complete_content_chars(repo)


async def _complete_requirements_named(repo: Neo4jRepository) -> None:
    """Knowledge entries written before KR-51, or read by another rule of the notation, get the requirement numbers
    their body names (`entry_requirements`), which the coverage report reads instead of the body. A failure leaves
    them unread until the next start: the report then reads their bodies, as before."""
    from graph_service.domain.entry_requirements import complete_requirements_named

    try:
        await complete_requirements_named(repo)
    except Exception:
        logger.warning(
            "giving knowledge entries the requirement numbers their body names (KR-51) failed", exc_info=True,
        )


async def _complete_stored_records(repo: Neo4jRepository) -> None:
    """What stored records lack since a later change, completed once per start, each on its own."""
    await _complete_review_records(repo)
    await _complete_requirements_named(repo)


async def _normalise_stored_tags(repo: Neo4jRepository) -> None:
    """Knowledge tags written before `knowledge.rows.tags_json` hold every non-ASCII tag escaped, and the tag filter
    reads the stored text, so those tags exist and cannot be found by it; they are respelled, losslessly
    (`knowledge.rows.normalise_stored_tags`). On every start, because a restored backup brings the old spelling
    back. A failure costs findability, not data: exact tag matches ask for both spellings anyway."""
    from graph_service.domain.knowledge import rows as knowledge_rows

    try:
        respelled = await knowledge_rows.normalise_stored_tags(repo)
        if respelled:
            logger.info("Respelled the stored tags of %d knowledge entries", respelled)
    except Exception:
        logger.warning("knowledge tag normalisation failed", exc_info=True)


def _say_markup_repair(outcome: MarkupRepairOutcome) -> None:
    """Say what the call-markup repair decided. A WARNING names only what no decision can keep: a body with
    nothing but markup in it, or one edited while the pass ran."""
    if outcome.repaired:
        logger.info(
            "Removed the tool-call markup from %d knowledge entries", len(outcome.repaired),
        )
    for repair in outcome.repaired:
        if repair.discarded:
            logger.info(
                "Knowledge entry %s kept its own %s over the value written inside its body; "
                "the value is in the audit row", repair.fqn,
                ", ".join(dict.fromkeys(name for name, _ in repair.discarded)),
            )
    for left in outcome.left:
        logger.warning(
            "Knowledge entry %s still carries the markup of a tool call: %s", left.fqn, left.reason,
        )


async def _repair_call_markup(repo: Neo4jRepository) -> None:
    """Knowledge bodies still carrying the markup of the call that wrote them (`…</content>`, parameters
    written inside the body) are repaired, on installs nobody can log in to (ADR-144); the write path has
    refused such bodies since ADR-135. Every entry the pass can read is decided: where a value written
    inside disagrees with the entry's own field, the field wins and the value goes to the audit row with
    the body as it was."""
    from graph_service.domain import call_markup_repair

    try:
        outcome = await call_markup_repair.repair_knowledge_call_markup(repo)
        await emit_knowledge_repairs(_build_audit_emitter(), outcome.repaired)
        _say_markup_repair(outcome)
    except Exception:
        logger.warning("knowledge call-markup repair failed", exc_info=True)


async def _backfill_convention_audience(repo: Neo4jRepository) -> None:
    """Conventions written before the `audience` axis existed get it stamped
    (`conventions.backfill_convention_audience`). Order against the seeding does not matter — its ON CREATE
    SET never touches an existing node either way — and delivery coalesces a missing value, so a failure
    here costs tidiness, not correctness."""
    from graph_service.domain import conventions

    try:
        await conventions.backfill_convention_audience(repo)
    except Exception:
        logger.warning("convention audience backfill failed", exc_info=True)


async def _rekey_unaddressable_conventions(repo: Neo4jRepository) -> None:
    """Conventions stored under `<project>::convention/` — the identity the pre-ADR-141 slug gave every name
    with no Latin letter or digit — cannot be addressed behind a proxy that merges `//`, and the next
    create of such a name would have landed on them. They are moved to identities of their own, audited
    under both. Idempotent: a steady-state start reads one empty scan and writes nothing. A failure costs
    addressability until the next start, never data."""
    from graph_service.domain import conventions

    try:
        moved = await conventions.rekey_unaddressable_conventions(repo)
        await emit_rekeys(_build_audit_emitter(), moved)
        if moved:
            logger.info("Moved %d convention(s) off the empty-slug identity", len(moved))
    except Exception:
        logger.warning("convention re-key (ADR-141) failed", exc_info=True)


def _say_binding_reconciliation(reconciliation: BindingReconciliationOutcome) -> None:
    """Say what the binding reconciliation changed. A WARNING names a rule it could not decide for, and why."""
    for rule in reconciliation.reconciled:
        logger.info(
            "Convention %s no longer stores the %s its scope %r never reads (ADR-148)",
            rule.fqn,
            " and ".join(
                half for half, dropped in (
                    ("conditions", rule.drops_conditions), ("globs", rule.drops_globs),
                ) if dropped
            ),
            rule.scope,
        )
    if reconciliation.edges_dropped:
        logger.info(
            "Dropped %d APPLIES_TO edges of conventions outside entity scope (ADR-148)",
            reconciliation.edges_dropped,
        )
    for fqn, why in reconciliation.left_for_author:
        logger.warning(
            "Convention %s keeps a binding half its scope never reads, because without it the "
            "rule would reach no one — its author decides: %s", fqn, why,
        )


async def _reconcile_convention_bindings(repo: Neo4jRepository) -> None:
    """A stored binding carries only the half its scope reads (ADR-148): conditions only on an entity rule,
    globs only on a path rule, APPLIES_TO edges only from an entity rule. Rules written before the contract
    are reconciled here, on installs nobody can log in to, each with an audit row carrying what was taken.
    A rule the removal would leave inert is not decided here — it is named, and flagged on every read for
    its author. Idempotent: a steady-state start writes nothing and logs nothing — and then nothing
    observable, the graph included, tells that the pass ran at all. That it is called is held by
    test_the_start_runs_the_pass_and_hands_its_changes_to_the_audit; the graph and the audit rows show only
    that the state is right. A failure costs tidiness until the next start, never data."""
    from graph_service.domain import conventions

    try:
        reconciliation = await conventions.reconcile_convention_bindings(repo)
        await emit_binding_reconciliations(_build_audit_emitter(), reconciliation.reconciled)
        _say_binding_reconciliation(reconciliation)
    except Exception:
        logger.warning("convention binding reconciliation (ADR-148) failed", exc_info=True)


async def _clear_obsolete_review_waiting_marks(repo: Neo4jRepository) -> None:
    """Repair waiting marks left on obsolete review work before b897f72a."""
    from graph_service.domain.claim_review_queue import PROBE_LABEL
    from graph_service.domain.claim_reviews import REQUEST_LABEL, REQUEST_OBSOLETE

    for label in (REQUEST_LABEL, PROBE_LABEL):
        try:
            await repo.query(f"""
                // store-wide: graph-service background startup repair
                MATCH (r:{label} {{status: $obsolete}})
                USING INDEX SEEK r:{label}(status)
                WHERE r.waiting_for IS NOT NULL
                CALL (r) {{ REMOVE r.waiting_for }} IN TRANSACTIONS OF 1000 ROWS
            """, obsolete=REQUEST_OBSOLETE)
        except Exception:
            logger.warning("Failed to clear waiting marks on obsolete %s nodes", label, exc_info=True)


async def _repair_stored_records(repo: Neo4jRepository) -> None:
    """Stored records an earlier version wrote in a form the current code does not read are repaired, once
    per start, each pass on its own: a failure of one stops neither the next nor the start.

    None of them seeds anything, so none stands under ``settings.seed_default_conventions_on_startup``.
    Three record what they changed through the audit emitter — one call to state-service per changed record
    under ``settings.audit_log_enabled``, none on a start with nothing to repair.

    What is NOT here: the stamping of content hashes (`hash_backfill`). One statement of it stamps both
    what any stored rule lacks and what only a shipped default carries, so it stays with the seeding it
    prepares, in `_backfill_default_conventions`.
    """
    await _normalise_stored_tags(repo)
    await _repair_call_markup(repo)
    await _backfill_convention_audience(repo)
    await _rekey_unaddressable_conventions(repo)
    await _reconcile_convention_bindings(repo)
    await _retire_curation_records(repo)
    await _clear_obsolete_review_waiting_marks(repo)


async def _backfill_default_conventions(repo: Neo4jRepository) -> None:
    """Seed default conventions into every existing project (ADR-048).

    Runs in the background at startup so it never delays gRPC readiness.
    Idempotent, so it also acts as a safety net for any project the api-gateway
    create-trigger missed. Best-effort throughout: per-project failures and an
    unreachable state-service are logged, never fatal — new projects still get
    conventions via the create-trigger.

    This pass is how a change to the shared default set reaches prod at all:
    a NEW default is created, and a re-worded one is refreshed in every project
    whose copy the operator has not edited (proven by the body hash — see
    ``conventions.seed_default_conventions``). It is also how a superseded
    convention reaches prod as disabled. Both mutations are audited here
    explicitly — the backfill calls the domain directly, so it does not inherit
    the servicer's emitter.

    Switched on and off with the reconcile pass after it, by
    ``settings.seed_default_conventions_on_startup`` in `_seed_default_conventions`. What the start
    completes and repairs in stored records (`_complete_stored_records`, `_repair_stored_records`) is
    neither here nor under that switch.
    """
    from graph_service.domain.hash_backfill import backfill_content_hashes

    # Strictly BEFORE the seed loop: the seed decides what it may refresh by
    # comparing a node's ``content_hash`` against the ``seeded_content_hash`` it
    # left behind.  A node that has neither stamp yet reads as "not ours", so
    # seeding ahead of the backfill would leave every pre-existing default frozen
    # for one more release.  Best-effort like the rest of this pass.
    try:
        await backfill_content_hashes(repo)
    except Exception:
        logger.warning("content_hash backfill failed", exc_info=True)

    try:
        project_ids = await _list_all_project_ids()
    except Exception:
        logger.warning(
            "Default-convention backfill skipped: could not enumerate projects "
            "from state-service (create-trigger still covers new projects)",
            exc_info=True,
        )
        return

    audit = _build_audit_emitter()
    created = 0
    updated = 0
    user_edited = 0
    retired = 0
    for project_id in project_ids:
        try:
            result = await _seed_and_audit(repo, audit, project_id)
            created += int(result.get("created", 0))
            user_edited += int(result.get("user_edited", 0))
            updated += len(result.get("updated", []))
            retired += len(result.get("retired", []))
        except Exception:
            logger.warning(
                "Default-convention backfill failed for project %s", project_id,
                exc_info=True,
            )
    # ``user_edited`` is the count of defaults this pass deliberately left alone
    # because an operator had reworded them (or a same-named convention was
    # hand-authored).  Logged because it is the one outcome that looks like a
    # bug from the outside: the YAML changed, yet those projects still show the
    # old text — by design.
    logger.info(
        "Default-convention backfill complete: projects=%d newly_created=%d "
        "text_refreshed=%d user_edited_left_alone=%d retired=%d",
        len(project_ids), created, updated, user_edited, retired,
    )


async def _seed_and_audit(
    repo: Neo4jRepository, audit: AuditEmitter, project_id: str,
) -> dict[str, Any]:
    """Seed one project's default conventions and audit what that changed in a node someone had.

    Both passes of this module call the domain directly, so neither inherits the servicer's emitter.
    """
    from graph_service.domain import conventions

    result = await conventions.seed_default_conventions(repo, project_id)
    await emit_seed_updates(audit, project_id, result.get("updated", []))
    await emit_retirements(audit, project_id, result.get("retired", []))
    return result


# How often graph-service looks for a project whose create-time seed never arrived (ADR-048,
# amendment 2026-10-15). A minute bounds how long a new project can go without its rules after
# graph-service was out of reach of its create; a pass that finds nothing costs one listing from
# state-service and one read of the graph.
_SEED_RECONCILE_INTERVAL_S = 60.0


async def _reconcile_default_conventions(repo: Neo4jRepository) -> list[str]:
    """Seed every live project that lacks a default convention; return the projects seeded.

    What it does NOT do, first:

    * It does not refresh a default's text or retire a superseded rule in a project that has all
      its defaults: both follow a change of the set, which only a deploy brings, and the start pass
      seeds every project whole (`_backfill_default_conventions`). A project it does seed is seeded
      whole, by the same domain call.
    * A project whose deletion is asked for between the listing and the seed is seeded anyway. The
      purge deletes its graph after it has archived it, so what this wrote goes with the rest.
    * It cannot seed while graph-service cannot reach state-service: the listing fails, the pass
      says so in the log, and the next pass asks again.

    Why it exists: the gateway seeds a project at its create best-effort. When graph-service was
    restarting, or the gateway's breaker for it was open, that call never arrived and the project
    stayed without a single rule until graph-service next started — the release gate met it on
    2026-10-15, a project created 49 s after a graph-service restart with 0 rules.

    One statement reads which of the listed projects lack a default
    (`conventions.projects_missing_defaults`); only those are seeded, so a pass over an installation
    where nothing is missing writes nothing and logs nothing.
    """
    from graph_service.domain import conventions

    project_ids = await _list_all_project_ids()
    missing = await conventions.projects_missing_defaults(repo, project_ids)
    if not missing:
        return []
    audit = _build_audit_emitter()
    seeded: list[str] = []
    for project_id in missing:
        try:
            result = await _seed_and_audit(repo, audit, project_id)
        except Exception:
            logger.warning(
                "Seeding the default conventions of project %s, which lacks some, failed; the next "
                "pass tries again", project_id, exc_info=True,
            )
            continue
        seeded.append(project_id)
        logger.info(
            "Seeded %d default convention(s) into project %s, which lacked them — its create-time "
            "seed never reached graph-service",
            int(result.get("created", 0)), project_id,
        )
    return seeded


async def _keep_default_conventions_seeded(
    repo: Neo4jRepository, *, interval_s: float = _SEED_RECONCILE_INTERVAL_S,
) -> None:
    """Run `_reconcile_default_conventions` every ``interval_s`` for as long as graph-service runs.

    A failed pass is logged with its cause and the next one runs anyway.
    """
    while True:
        await asyncio.sleep(interval_s)
        try:
            await _reconcile_default_conventions(repo)
        except Exception:
            logger.warning(
                "Looking for projects without their default conventions failed; the next pass in "
                "%.0f s tries again", interval_s, exc_info=True,
            )


async def _seed_default_conventions(repo: Neo4jRepository) -> None:
    """graph-service's own seeding: every project whole at start, then the missed ones every minute.

    Both are off when ``settings.seed_default_conventions_on_startup`` is false — the switch for
    tests and installs that must not touch state-service from graph-service. Then the gateway's
    create-time seed is the only one. The switch stops this seeding and nothing before it: what the
    start completes and repairs in stored records has already run (`_background_start_work`).
    """
    if not settings.seed_default_conventions_on_startup:
        logger.info("Default-convention seeding by graph-service disabled")
        return
    await _backfill_default_conventions(repo)
    await _keep_default_conventions_seeded(repo)


async def _background_start_work(repo: Neo4jRepository) -> None:
    """What graph-service does once per start behind its gRPC server: stored records get what they
    lack since a later change and are repaired, then graph-service's own seeding of default conventions
    begins.

    The completion and the repairs come first: the seeding, switched on, runs for as long as the service
    does. ``settings.seed_default_conventions_on_startup`` switches the seeding only — neither the
    completion nor a repair asks state-service for anything; a repair that changed a record hands the
    change to the audit emitter, which has a switch of its own.
    """
    await _complete_stored_records(repo)
    await _repair_stored_records(repo)
    await _seed_default_conventions(repo)


async def _serve_grpc() -> None:
    """Start gRPC server with Neo4j initialization."""
    global _backfill_task, _review_health_task
    repository = await _connected_repository()
    servicer = GraphServiceImpl(
        repository,
        audit=_build_audit_emitter(),
        apoc_export_trigger=_build_apoc_export_trigger(),
        diagram_validator=_build_diagram_validator(),
    )
    # In the background, so that it never delays gRPC readiness: stored records are completed and
    # repaired, then ADR-048 seeds default conventions into every existing project (idempotent,
    # best-effort) and, every minute, into a project whose create-time seed never arrived (amendment
    # 2026-10-15).
    _backfill_task = asyncio.create_task(_background_start_work(repository))
    # KC-2.9, R-KR-35: the review queue's numbers for the 3 h alarm. A reader that never starts
    # exports no read time, and `KnowledgeReviewNotWatched` fires on that absence.
    _review_health_task = asyncio.create_task(watch_knowledge_review_health(repository))
    # Every RPC here ends in Cypher, so the Neo4j cause is mapped once at the
    # boundary rather than in each handler — see :mod:`graph_service.errors`.
    await serve_grpc(
        grpc_services(servicer, repository), port=settings.grpc_port, exception_mapper=neo4j_to_grpc,
    )


def grpc_services(servicer: GraphServiceImpl, repository: Neo4jRepository) -> list[object]:
    """The open servicer and the build's own, served on one port under the same wrappers (ADR-230)."""
    return [servicer, *build_extension().grpc_handlers(repository)]


async def serve_http() -> None:
    """Start HTTP server for health endpoints."""
    app = create_app()
    config = uvicorn.Config(
        app,
        host="0.0.0.0",
        port=settings.http_port,
        log_level="info",
    )
    server = uvicorn.Server(config)
    await server.serve()


async def main() -> None:
    """Start both servers in parallel."""
    logging.basicConfig(level=logging.INFO)
    setup_tracing(settings)
    logger.info(
        "Starting %s: gRPC=%d, HTTP=%d",
        settings.service_name,
        settings.grpc_port,
        settings.http_port,
    )
    await asyncio.gather(
        _serve_grpc(),
        serve_http(),
    )


if __name__ == "__main__":
    asyncio.run(main())
