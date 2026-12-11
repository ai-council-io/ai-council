"""A project's data as a whole: delete and purge it, list and describe its scopes, purge
orphaned nodes, reconcile the edge versions of a line, export a subgraph and classify
import targets.
"""

from __future__ import annotations

import asyncio
import logging

from ai_council_proto.ai_council.graph.v1 import (
    ClassifyImportTargetsRequest,
    DeleteProjectDataRequest,
    DeleteProjectDataResponse,
    DescribeProjectScopeRequest,
    DescribeProjectScopeResponse,
    DomainJsonResponse,
    ExportSubgraphRequest,
    ListProjectScopesRequest,
    ListProjectScopesResponse,
    ProjectScopeSize,
    PurgeOrphanedNodesRequest,
    PurgeOrphanedNodesResponse,
    PurgeProjectDataBatchRequest,
    PurgeProjectDataBatchResponse,
    PurgeScope,
    ReconcileEdgeVersionsRequest,
)
from ai_council_shared.versioned_edges import VERSIONED_EDGE_KINDS
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus

from graph_service.config import settings
from graph_service.domain import (
    edge_versioning,
    export_subgraph,
    project_purge,
)
from graph_service.line_scope import _line_scope
from graph_service.repository import Neo4jRepository
from graph_service.rpc_replies import _json_resp

logger = logging.getLogger(__name__)


#: The purge scopes a caller may name (ADR-180). UNSPECIFIED is absent on purpose: it is refused.
_PURGE_SCOPES: dict[PurgeScope, project_purge.PurgeScope] = {
    PurgeScope.ALL: "all",
    PurgeScope.ANALYSIS: "analysis",
}


#: Wall-clock allowance for one line's edge reconciliation when the caller names none. A first
#: run versions a project's whole architecture; every run after it touches only what moved.
_RECONCILE_DEFAULT_BUDGET_S = 300


class ProjectDataRpcs:
    """A project's data as a whole, over the servicer's repository."""

    _repo: Neo4jRepository

    async def delete_project_data(
        self, delete_project_data_request: DeleteProjectDataRequest,
    ) -> DeleteProjectDataResponse:
        req = delete_project_data_request
        logger.info("delete_project_data: project_id=%s", req.project_id)
        # The repository counts every node it removes across every batch. Carry
        # that number out: this RPC matches its scope by EXACT equality, so a
        # caller addressing a scope that never existed deletes nothing, and
        # without the count its answer is byte-identical to a teardown that
        # emptied the project. Discarding it here is what made the task-overlay
        # misaddressing (D3) unobservable for months.
        try:
            deleted = await self._repo.delete_project_data(req.project_id)
        except ValueError as exc:
            # A base id, or no id: the caller addressed something this RPC does not tear down.
            raise GRPCError(GRPCStatus.INVALID_ARGUMENT, str(exc)) from exc
        logger.info(
            "delete_project_data: project_id=%s removed %d node(s)",
            req.project_id, deleted,
        )
        return DeleteProjectDataResponse(deleted_count=deleted)

    async def purge_project_data_batch(
        self, purge_project_data_batch_request: PurgeProjectDataBatchRequest,
    ) -> PurgeProjectDataBatchResponse:
        """One bounded batch of a project purge (ADR-180); the caller loops until ``done``.

        No default scope: a purge that does not say whether it takes everything or only the
        analysis's output could only guess, and the wrong guess deletes a knowledge base.
        """
        req = purge_project_data_batch_request
        scope = _PURGE_SCOPES.get(req.scope)
        if scope is None:
            raise GRPCError(
                GRPCStatus.INVALID_ARGUMENT,
                "purge_project_data_batch: the scope must be ALL or ANALYSIS; a purge that "
                "does not say what it takes is not run",
            )
        try:
            batch = await project_purge.purge_batch(
                self._repo, req.project_id, scope, req.batch_size,
            )
        except ValueError as exc:
            raise GRPCError(GRPCStatus.INVALID_ARGUMENT, str(exc)) from exc
        if batch.deleted or batch.edges_deleted or batch.done:
            logger.info(
                "purge_project_data_batch: project_id=%s scope=%s phase=%s deleted=%d "
                "edges_deleted=%d done=%s kept=%d kept_authored=%d",
                req.project_id, scope, batch.phase or "-", batch.deleted, batch.edges_deleted,
                batch.done, batch.kept, batch.kept_authored,
            )
        return PurgeProjectDataBatchResponse(
            deleted_count=batch.deleted, phase=batch.phase, done=batch.done,
            kept_count=batch.kept, kept_authored_count=batch.kept_authored,
            edges_deleted_count=batch.edges_deleted,
        )

    async def list_project_scopes(
        self, list_project_scopes_request: ListProjectScopesRequest,
    ) -> ListProjectScopesResponse:
        del list_project_scopes_request  # nothing to narrow: the answer is the whole store
        scopes = await project_purge.list_project_scopes(self._repo)
        return ListProjectScopesResponse(
            scopes=[ProjectScopeSize(project_id=pid, nodes=nodes) for pid, nodes in scopes],
        )

    async def describe_project_scope(
        self, describe_project_scope_request: DescribeProjectScopeRequest,
    ) -> DescribeProjectScopeResponse:
        req = describe_project_scope_request
        try:
            described = await project_purge.describe_project_scope(self._repo, req.project_id)
        except ValueError as exc:
            raise GRPCError(GRPCStatus.INVALID_ARGUMENT, str(exc)) from exc
        return DescribeProjectScopeResponse(
            project_id=described.project_id,
            nodes=described.nodes,
            overlay_nodes=described.overlay_nodes,
            analysis_nodes=described.analysis_nodes,
            authored_nodes=described.authored_nodes,
            last_write=described.last_write,
            nodes_by_kind=described.nodes_by_kind,
        )

    async def purge_orphaned_nodes(
        self, purge_orphaned_nodes_request: PurgeOrphanedNodesRequest,
    ) -> PurgeOrphanedNodesResponse:
        req = purge_orphaned_nodes_request
        logger.info(
            "purge_orphaned_nodes: project_id=%s, files=%d, dirs=%d",
            req.project_id, len(req.existing_file_paths),
            len(req.existing_dir_paths),
        )
        stats = await self._repo.purge_orphaned_nodes(
            req.project_id,
            list(req.existing_file_paths),
            list(req.existing_dir_paths),
        )
        return PurgeOrphanedNodesResponse(
            files_deleted=stats.files_deleted,
            modules_deleted=stats.modules_deleted,
            classes_deleted=stats.classes_deleted,
            functions_deleted=stats.functions_deleted,
            smells_deleted=stats.smells_deleted,
            packages_deleted=stats.packages_deleted,
            arch_groups_deleted=stats.arch_groups_deleted,
            deleted_fqns=stats.deleted_fqns,
            deleted_labels=stats.deleted_labels,
            directories_deleted=stats.directories_deleted,
        )

    async def reconcile_edge_versions(
        self, reconcile_edge_versions_request: ReconcileEdgeVersionsRequest,
    ) -> DomainJsonResponse:
        """Bring one line's edge history up to date (AM-9.2, ADR-064).

        The branch-to-scope mapping lives here rather than in the caller: an overlay id is a
        format string, and a second place building it is the drift `overlays.py` was written to
        prevent.
        """
        req = reconcile_edge_versions_request
        scope = _line_scope(req.project_id, branch=req.branch, repo_id=req.repo_id)
        kinds = list(req.kinds) or list(VERSIONED_EDGE_KINDS)
        try:
            at = edge_versioning.normalise_instant(req.at, default_now=True)
        except edge_versioning.InstantError as exc:
            raise GRPCError(GRPCStatus.INVALID_ARGUMENT, str(exc)) from exc

        budget = req.timeout_seconds or _RECONCILE_DEFAULT_BUDGET_S
        try:
            result = await asyncio.wait_for(
                edge_versioning.reconcile_edges(
                    self._repo, scope,
                    kinds=kinds,
                    at=at,
                    full_scope=req.full_scope,
                    examined_fqns=list(req.scope_fqns),
                    retention_days=settings.edge_history_retention_days,
                ),
                timeout=budget,
            )
        except TimeoutError as exc:
            # The server's own bound fires first by design, so the caller gets this sentence
            # rather than a bare transport DEADLINE_EXCEEDED naming nothing.
            raise GRPCError(
                GRPCStatus.DEADLINE_EXCEEDED,
                f"reconciling edge versions for {scope} exceeded {budget}s",
            ) from exc
        return _json_resp({**result, "branch": req.branch})

    async def export_subgraph(
        self, export_subgraph_request: ExportSubgraphRequest,
    ) -> DomainJsonResponse:
        """The whole convention + knowledge subgraph, for a canonical bundle.

        The counterpart to ImportConvention / ImportKnowledge. Before it existed
        the export ran its own Cypher from `packages/shared` through the generic
        `Query` RPC — so the knowledge graph's schema lived outside this service,
        and the read never applied the draft rule every other read applies.
        """
        req = export_subgraph_request
        return _json_resp(await export_subgraph.fetch_subgraph(
            self._repo,
            req.project_id,
            req.caller_user_id,
            all_drafts=req.all_drafts,
        ))

    async def classify_import_targets(
        self, classify_import_targets_request: ClassifyImportTargetsRequest,
    ) -> DomainJsonResponse:
        """What a cross-project copy would land on, before it lands."""
        req = classify_import_targets_request
        # Zipped here rather than sent as one list of objects: two parallel
        # `repeated string` fields cannot fall out of step on the wire in a way
        # this side would not notice, and the pairing is the caller's claim.
        pairs = [
            {"target_fqn": target, "source_fqn": source}
            for target, source in zip(
                req.target_fqns, req.source_fqns, strict=False,
            )
        ]
        return _json_resp(await export_subgraph.classify_import_targets(
            self._repo, req.project_id, pairs,
        ))
