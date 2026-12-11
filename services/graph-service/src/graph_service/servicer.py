from __future__ import annotations

import asyncio
from typing import Any

from ai_council_proto.ai_council.graph.v1 import GraphServiceBase

from graph_service.apoc_export import ApocExportTrigger, NullApocExportTrigger
from graph_service.audit import (
    AuditEmitter,
    NullAuditEmitter,
)
from graph_service.branch_overlay_rpcs import BranchOverlayRpcs
from graph_service.branch_sync_rpcs import BranchSyncRpcs
from graph_service.claim_carry_rpcs import ClaimCarryRpcs
from graph_service.claim_confirm_rpcs import ClaimConfirmRpcs
from graph_service.claim_measure_rpcs import ClaimMeasureRpcs
from graph_service.claim_review_rpcs import ClaimReviewRpcs
from graph_service.convention_rpcs import ConventionRpcs
from graph_service.delivery_rpcs import DeliveryRpcs
from graph_service.described_commit_rpcs import DescribedCommitRpcs
from graph_service.diagram_validation import (
    DiagramValidator,
    NullDiagramValidator,
)
from graph_service.graph_primitive_rpcs import GraphPrimitiveRpcs
from graph_service.knowledge_lifecycle_rpcs import KnowledgeLifecycleRpcs
from graph_service.knowledge_read_rpcs import KnowledgeReadRpcs
from graph_service.knowledge_write_rpcs import KnowledgeWriteRpcs
from graph_service.navigation_rpcs import NavigationRpcs
from graph_service.pattern_reach_rpcs import PatternReachRpcs
from graph_service.project_copy_rpcs import ProjectCopyRpcs
from graph_service.project_data_rpcs import ProjectDataRpcs
from graph_service.project_summary_rpcs import ProjectSummaryRpcs
from graph_service.quality_rpcs import QualityRpcs
from graph_service.repository import Neo4jRepository
from graph_service.ticket_rpcs import TicketRpcs


class GraphServiceImpl(
    ClaimCarryRpcs, ClaimMeasureRpcs, ClaimConfirmRpcs, ClaimReviewRpcs, DescribedCommitRpcs,
    PatternReachRpcs, ProjectCopyRpcs, ProjectSummaryRpcs,
    ConventionRpcs,
    KnowledgeReadRpcs,
    KnowledgeWriteRpcs,
    KnowledgeLifecycleRpcs,
    DeliveryRpcs,
    TicketRpcs,
    GraphPrimitiveRpcs,
    ProjectDataRpcs,
    BranchSyncRpcs,
    BranchOverlayRpcs,
    NavigationRpcs,
    QualityRpcs,
    GraphServiceBase,
):
    """gRPC implementation of GraphService (betterproto/grpclib)."""

    def __init__(
        self,
        repository: Neo4jRepository,
        audit: AuditEmitter | None = None,
        apoc_export_trigger: ApocExportTrigger | None = None,
        diagram_validator: DiagramValidator | None = None,
    ) -> None:
        self._repo = repository
        self._audit: AuditEmitter = audit or NullAuditEmitter()
        self._apoc_export: ApocExportTrigger = (
            apoc_export_trigger or NullApocExportTrigger()
        )
        self._validator: DiagramValidator = diagram_validator or NullDiagramValidator()
        # (project, repository, branch) -> when a path read last checked that overlay, and the
        # checks still running. Python drops a task nobody holds, so the set holds them.
        self._reader_demand_checked: dict[tuple[str, str, str], float] = {}
        self._reader_demand_tasks: set[asyncio.Task[Any]] = set()

