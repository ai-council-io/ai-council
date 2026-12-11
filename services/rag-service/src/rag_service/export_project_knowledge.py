"""User-facing project knowledge export (T12.1).

Synchronous counterpart to the orchestrator's APOC on-mutation export
pipeline (P0.3).  Same shared envelope builder, same Cypher queries
(via ``ai_council_shared.export.fetch_export_subgraph``), but driven
inline from one gRPC RPC so api-gateway and mcp-server can return the
bundle to the caller without waiting for a Temporal workflow.

Pipeline
--------

  1. ``state-service.GetProject`` — project metadata + ownership.  A
     NOT_FOUND from this step surfaces as :class:`ProjectNotFoundError`
     so the api-gateway can render a 404 without disclosing whether
     the id existed.
  2. ``graph-service.Query`` (via shared ``fetch_export_subgraph``) —
     fetch the ``:Convention`` + ``:KnowledgeEntry`` subgraph plus
     ``APPLIES_TO`` / ``DOCUMENTS`` target FQNs.
  3. ``apply_export_policy`` — which of those rows THIS kind of export
     may hand over (see ``export_policy``); whatever it withholds is
     counted per reason rather than dropped silently.
  4. ``state-service.BatchGetUsers`` — resolve author UUIDs to emails.
     Skipped entirely when the subgraph is empty (no chatty calls).
  5. ``build_export_envelope`` — pure Python serialiser, produces the
     canonical-JSON byte payload with ``exporter.mode = "user_export"``.

Channel lifecycle: factories return ``(stub, channel)``; the handler
always closes via ``close_channel_safely`` in ``finally`` blocks so a
transport failure never leaks a half-open channel.  State-service is
opened twice (once for GetProject, once for BatchGetUsers) rather than
held across the slow graph-service call — keeps the no-chatty-IPC
convention honest (two RPCs to one service is one transactional step,
not a fan-out) while not blocking state-service threads during the
graph-service round-trip.

Canonical-URL derivation
------------------------

Forge-backed projects export their actual ``canonical_url`` (e.g.
``https://gitlab.com/team/repo``); local projects fall back to
``local://<path>``.  The orchestrator's APOC pipeline currently always
falls back to ``local://`` regardless of provider — a known limitation
documented at the call-site in ``build_export_bundle``.  The
user-facing path here gets it right so importing a forge-project
bundle into a fresh Council instance preserves the URL identity.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Protocol

from ai_council_proto.ai_council.graph.v1 import GraphServiceStub
from ai_council_proto.ai_council.state.v1 import (
    BatchGetUsersRequest,
    GetProjectRequest,
    Project,
    StateServiceStub,
)
from ai_council_shared.export import (
    SubgraphExportResult,
    build_export_envelope,
    collect_author_ids,
    fetch_export_subgraph,
    source_of_project,
)
from ai_council_shared.grpc_client import close_channel_safely, create_stub
from grpclib import GRPCError
from grpclib import Status as GRPCStatus

from rag_service.audit_emit import emit_audit_row
from rag_service.config import settings
from rag_service.export_policy import ExportPolicy, apply_export_policy

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from grpclib.client import Channel


# Pinned constants — the format-version spec lives in the shared envelope
# module; the mode string is fixed for this caller (orchestrator uses
# ``apoc_on_mutation``).  Version bumps on schema-breaking changes.
_EXPORTER_MODE = "user_export"
_EXPORTER_VERSION = "0.1.0"

# Audit vocabulary for the one export that carries other people's drafts. Stable
# strings — old rows must keep deserialising, so never repurpose a value.
_AUDIT_ENTITY_TYPE = "knowledge.export"
_AUDIT_ACTION_ALL_DRAFTS = "export_all_drafts"


class ProjectNotFoundError(Exception):
    """The requested project does not exist in state-service.

    Caller (servicer) maps to gRPC NOT_FOUND → HTTP 404.  Existence
    hiding for non-owner callers happens at the api-gateway layer
    (same 404).
    """


class ExportFailedError(Exception):
    """Downstream service (graph-service or state-service) failed.

    Caller (servicer) maps to gRPC UNAVAILABLE → HTTP 503.  The original
    failure is chained via ``raise ... from ...`` so structured logs
    keep the root cause.
    """


@dataclass(frozen=True)
class ExportResult:
    """Bundle bytes + counts for the response message + observability."""

    bundle: bytes
    convention_count: int
    knowledge_entry_count: int
    #: Rows the export policy withheld, counted per reason. Empty when the
    #: policy discarded nothing. Reported rather than swallowed: a bundle that
    #: says "42 conventions" after discarding eight is how an export gets
    #: trusted for something it did not do.
    dropped: dict[str, int] = field(default_factory=dict)


# Type aliases for the injection points — keep the function signature
# readable and let tests substitute stubs/factories without monkey-
# patching the module-level defaults.
StateStubFactory = Callable[[], tuple[StateServiceStub, "Channel | Any"]]
GraphStubFactory = Callable[[], tuple[GraphServiceStub, "Channel | Any"]]
class SubgraphFetcher(Protocol):
    """How the handler asks graph-service for the snapshot.

    A Protocol rather than a ``Callable`` alias because the call carries the
    caller's identity and the backup's all-drafts override, and a positional
    alias would let a test double silently accept them in the wrong order.
    """

    def __call__(
        self,
        project_id: str,
        graph_stub: GraphServiceStub,
        caller_user_id: str = "",
        *,
        all_drafts: bool = False,
    ) -> Awaitable[SubgraphExportResult]: ...


class AuditRecorder(Protocol):
    """How this handler records that an all-drafts export happened."""

    def __call__(
        self,
        *,
        entity_type: str,
        entity_id: str,
        action: str,
        actor_id: str,
        project_id: str,
        payload: dict[str, Any],
    ) -> Awaitable[None]: ...


def _default_state_stub() -> tuple[StateServiceStub, Channel | Any]:
    return create_stub(StateServiceStub, settings.state_service_host)


def _default_graph_stub() -> tuple[GraphServiceStub, Channel | Any]:
    return create_stub(GraphServiceStub, settings.graph_service_host)


async def export_project_knowledge(
    project_id: str,
    *,
    convention_fqns: set[str] | None = None,
    knowledge_fqns: set[str] | None = None,
    policy: ExportPolicy = ExportPolicy.USER_EXPORT,
    caller_user_id: str = "",
    all_drafts: bool = False,
    state_stub_factory: StateStubFactory | None = None,
    graph_stub_factory: GraphStubFactory | None = None,
    fetch_subgraph: SubgraphFetcher | None = None,
    record_audit: AuditRecorder | None = None,
    now: Callable[[], datetime] | None = None,
) -> ExportResult:
    """Build a canonical bundle for ``project_id`` synchronously.

    ``convention_fqns`` / ``knowledge_fqns`` restrict the bundle to a
    SUBSET of the project's entries (selective export, used by the
    cross-project copy path). ``None`` for either axis means "all of that
    kind" — the whole-project export callers pass neither and are
    unaffected.

    ``policy`` decides which rows this kind of export may hand over, and the
    default is the strict one on purpose: a caller that has not thought about it
    gets the portable-bundle rules rather than a raw snapshot of tombstones and
    in-flight branch work.  Whatever it discards is counted in
    ``ExportResult.dropped``, never dropped silently.

    ``caller_user_id`` is who is exporting. Drafts belong to their author, so the
    domain hands over the caller's own and withholds everybody else's — the same
    rule every other read applies, and the one the export used to be the sole
    exception to (AF-123). ``all_drafts`` overrides it, and is for the two cases
    where withholding would do the damage instead: the backup, and an admin
    migrating a whole project.
    """
    if not project_id:
        raise ValueError("project_id is required")

    state_factory = state_stub_factory or _default_state_stub
    graph_factory = graph_stub_factory or _default_graph_stub
    subgraph_fetcher = fetch_subgraph or fetch_export_subgraph
    now_fn = now or (lambda: datetime.now(UTC))

    # Step 1: project metadata + ownership boundary.
    project = await _fetch_project(state_factory, project_id)

    # Step 2: subgraph snapshot via the shared helper.
    subgraph = await _fetch_subgraph(
        graph_factory, subgraph_fetcher, project_id, caller_user_id,
        all_drafts=all_drafts,
    )
    # What the DOMAIN withheld, reported alongside what the policy drops — but
    # only for a whole-project export. A selection was picked from a listing
    # that already hid other people's drafts, so "12 drafts withheld" there
    # would describe rows the user never asked for and could not have seen.
    withheld = (
        dict(subgraph.withheld)
        if convention_fqns is None and knowledge_fqns is None
        else {}
    )

    # Step 2.4: selective filter — keep only the requested FQNs when a
    # subset was asked for.  Runs before the policy filter + author
    # resolution so counts, authors[] and the bundle all agree on the
    # subset.
    subgraph = _filter_subgraph(subgraph, convention_fqns, knowledge_fqns)

    # Step 2.5: apply the caller's export policy — which rows this KIND of
    # export may hand over.  Not a fixed step: the orchestrator's APOC snapshot
    # keeps everything for replay parity, a portable user export drops
    # tombstones and unlanded-branch knowledge, and an explicit selection drops
    # only tombstones.  See ``export_policy``.
    outcome = apply_export_policy(subgraph, policy)
    subgraph = outcome.subgraph
    withheld.update(outcome.dropped)

    # Step 3: author resolution — skip when there's nothing to resolve.
    authors_map = await _resolve_authors(state_factory, subgraph, project_id)

    # Step 4: envelope.
    canonical_url = _derive_canonical_url(project)
    bundle = build_export_envelope(
        source=source_of_project(project_id, project, canonical_url=canonical_url),
        exporter_mode=_EXPORTER_MODE,
        exporter_version=_EXPORTER_VERSION,
        exported_at=now_fn(),
        conventions=subgraph.conventions,
        knowledge_entries=subgraph.knowledge_entries,
        author_resolver=lambda _ids: authors_map,
    )
    # Handing over other people's private drafts leaves a trace. Best-effort and
    # AFTER the bundle is built: refusing an export the operator is entitled to
    # because the record of it could not be written would trade the real action
    # for the paper trail. The backup path never reaches this function, so an
    # all-drafts export here is always the declared human override.
    if all_drafts:
        await (record_audit or emit_audit_row)(
            entity_type=_AUDIT_ENTITY_TYPE,
            entity_id=project_id,
            action=_AUDIT_ACTION_ALL_DRAFTS,
            actor_id=caller_user_id,
            project_id=project_id,
            payload={
                "action": _AUDIT_ACTION_ALL_DRAFTS,
                "conventions": len(subgraph.conventions),
                "knowledge_entries": len(subgraph.knowledge_entries),
            },
        )

    return ExportResult(
        bundle=bundle,
        convention_count=len(subgraph.conventions),
        knowledge_entry_count=len(subgraph.knowledge_entries),
        dropped=withheld,
    )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _filter_subgraph(
    subgraph: SubgraphExportResult,
    convention_fqns: set[str] | None,
    knowledge_fqns: set[str] | None,
) -> SubgraphExportResult:
    """Keep only the requested FQNs; ``None`` on an axis means "all".

    Used by the selective cross-project copy path to export a subset of
    the project's conventions/knowledge.  Unknown FQNs in the request
    simply don't match anything (the caller validates the selection
    against the live project separately); this function never raises on
    a stray FQN so a race (entry deleted between selection and copy)
    degrades to "that entry isn't in the bundle" rather than a hard
    failure.
    """
    conventions = subgraph.conventions
    if convention_fqns is not None:
        conventions = [c for c in conventions if c.fqn in convention_fqns]
    knowledge_entries = subgraph.knowledge_entries
    if knowledge_fqns is not None:
        knowledge_entries = [
            k for k in knowledge_entries if k.fqn in knowledge_fqns
        ]
    return SubgraphExportResult(
        conventions=conventions,
        knowledge_entries=knowledge_entries,
        withheld=subgraph.withheld,
    )


async def _fetch_project(
    state_factory: StateStubFactory, project_id: str,
) -> Project:
    stub, channel = state_factory()
    try:
        try:
            resp = await stub.get_project(GetProjectRequest(id=project_id))
        except GRPCError as exc:
            if exc.status == GRPCStatus.NOT_FOUND:
                raise ProjectNotFoundError(
                    f"project {project_id!r} not found",
                ) from exc
            raise ExportFailedError(
                f"state-service get_project failed: {exc.message or exc.status}",
            ) from exc
        except Exception as exc:
            raise ExportFailedError(
                f"state-service get_project failed: {exc}",
            ) from exc
        return resp.project
    finally:
        await close_channel_safely(channel)


async def _fetch_subgraph(
    graph_factory: GraphStubFactory,
    fetcher: SubgraphFetcher,
    project_id: str,
    caller_user_id: str = "",
    *,
    all_drafts: bool = False,
) -> SubgraphExportResult:
    stub, channel = graph_factory()
    try:
        try:
            return await fetcher(
                project_id, stub, caller_user_id, all_drafts=all_drafts,
            )
        except Exception as exc:
            raise ExportFailedError(
                f"graph-service subgraph fetch failed: {exc}",
            ) from exc
    finally:
        await close_channel_safely(channel)


async def _resolve_authors(
    state_factory: StateStubFactory, subgraph: SubgraphExportResult, project_id: str,
) -> dict[str, str]:
    author_ids = collect_author_ids(
        subgraph.conventions, subgraph.knowledge_entries,
    )
    if not author_ids:
        return {}
    stub, channel = state_factory()
    try:
        try:
            resp = await stub.batch_get_users(
                BatchGetUsersRequest(ids=list(author_ids)),
            )
        except Exception:
            # Deliberate degrade (T0.3.c): an author lookup that fails does not block the
            # export — every author renders with an empty e-mail. The cause goes to the log,
            # because the bundle alone cannot say why its e-mails are empty.
            logger.warning(
                "Export of project %s: BatchGetUsers call to state-service failed for %d "
                "author ids; every author is exported with an empty e-mail",
                project_id, len(author_ids), exc_info=True,
            )
            return {}
        return {u.id: u.email for u in resp.users}
    finally:
        await close_channel_safely(channel)


def _derive_canonical_url(project: Project) -> str:
    """Return the project's real canonical_url or a ``local://`` fallback.

    Format spec §3 requires ``canonical_url`` to be non-empty.  Forge
    projects always carry the real URL; local-only projects fall back
    to ``local://<path>`` (and to bare ``local://`` if even path is
    empty — legacy rows).
    """
    if project.canonical_url:
        return project.canonical_url
    if project.path:
        return f"local://{project.path}"
    return "local://"


__all__ = [
    "ExportFailedError",
    "ExportResult",
    "ProjectNotFoundError",
    "export_project_knowledge",
]
