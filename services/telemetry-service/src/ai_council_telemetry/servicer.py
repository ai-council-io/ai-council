"""TelemetryService gRPC implementation.

Composes four handler classes (:mod:`grpc_handlers`) to fulfil the
``TelemetryServiceBase`` contract. All RPCs are now implemented:
ingest (0.B), outcomes (0.B), GDPR (0.B), live view (0.B),
analytics (0.E), and outcome orchestration (0.D).
"""
from __future__ import annotations

from ai_council_proto.ai_council.telemetry.v1 import (
    ArchiveOldPartitionsRequest,
    ArchiveOldPartitionsResponse,
    CloseStaleSessionsRequest,
    CloseStaleSessionsResponse,
    DeleteUserTelemetryRequest,
    DeleteUserTelemetryResponse,
    FindFileEditsAfterSessionRequest,
    FindFileEditsAfterSessionResponse,
    GetAbComparisonRequest,
    GetAbComparisonResponse,
    GetCheckpointOutcomesRequest,
    GetCheckpointOutcomesResponse,
    GetSessionTimelineRequest,
    GetSessionTimelineResponse,
    GetSlowestToolsRequest,
    GetSlowestToolsResponse,
    GetToolUsageRequest,
    GetToolUsageResponse,
    GetWorkflowFunnelRequest,
    GetWorkflowFunnelResponse,
    LinkClientSessionRequest,
    LinkClientSessionResponse,
    ListActiveSessionsRequest,
    ListActiveSessionsResponse,
    ListClosedSessionsWithoutOutcomeRequest,
    ListClosedSessionsWithoutOutcomeResponse,
    ListKnowledgeAccessRequest,
    ListKnowledgeAccessResponse,
    RecordClientHookEventRequest,
    RecordClientHookEventResponse,
    RecordMcpToolCallBatchRequest,
    RecordMcpToolCallBatchResponse,
    RecordSessionBoundaryRequest,
    RecordSessionBoundaryResponse,
    RollupKnowledgeAccessRequest,
    RollupKnowledgeAccessResponse,
    RollupSearchFollowupsRequest,
    RollupSearchFollowupsResponse,
    SelectSessionCitedFilesRequest,
    SelectSessionCitedFilesResponse,
    StoreSessionOutcomeRequest,
    StoreSessionOutcomeResponse,
    TelemetryServiceBase,
)

from ai_council_telemetry.grpc_handlers import (
    GdprHandler,
    IngestHandler,
    OutcomesHandler,
    ReadPathHandler,
)
from ai_council_telemetry.storage.repository import TelemetryRepository


class TelemetryServicer(TelemetryServiceBase):
    """gRPC servicer wiring handler classes to the ``TelemetryService`` API."""

    def __init__(self, repository: TelemetryRepository | None = None) -> None:
        self._repository = repository
        if repository is not None:
            self._ingest = IngestHandler(repository)
            self._outcomes = OutcomesHandler(repository)
            self._gdpr = GdprHandler(repository)
            self._read = ReadPathHandler(repository)
        else:
            # Allow instantiation without a repository for bootstrap /
            # health-check scenarios; RPCs fall through to UNIMPLEMENTED.
            self._ingest = None  # type: ignore[assignment]
            self._outcomes = None  # type: ignore[assignment]
            self._gdpr = None  # type: ignore[assignment]
            self._read = None  # type: ignore[assignment]

    # ------------------------------------------------------------------
    # Ingest path
    # ------------------------------------------------------------------

    async def record_mcp_tool_call_batch(
        self,
        record_mcp_tool_call_batch_request: RecordMcpToolCallBatchRequest,
    ) -> RecordMcpToolCallBatchResponse:
        if self._ingest is None:
            return await super().record_mcp_tool_call_batch(
                record_mcp_tool_call_batch_request,
            )
        return await self._ingest.record_mcp_tool_call_batch(
            record_mcp_tool_call_batch_request,
        )

    async def record_session_boundary(
        self,
        record_session_boundary_request: RecordSessionBoundaryRequest,
    ) -> RecordSessionBoundaryResponse:
        if self._ingest is None:
            return await super().record_session_boundary(
                record_session_boundary_request,
            )
        return await self._ingest.record_session_boundary(
            record_session_boundary_request,
        )

    async def record_client_hook_event(
        self,
        record_client_hook_event_request: RecordClientHookEventRequest,
    ) -> RecordClientHookEventResponse:
        if self._ingest is None:
            return await super().record_client_hook_event(
                record_client_hook_event_request,
            )
        return await self._ingest.record_client_hook_event(
            record_client_hook_event_request,
        )

    # ------------------------------------------------------------------
    # Outcome / GDPR
    # ------------------------------------------------------------------

    async def store_session_outcome(
        self,
        store_session_outcome_request: StoreSessionOutcomeRequest,
    ) -> StoreSessionOutcomeResponse:
        if self._outcomes is None:
            return await super().store_session_outcome(
                store_session_outcome_request,
            )
        return await self._outcomes.store_session_outcome(
            store_session_outcome_request,
        )

    async def delete_user_telemetry(
        self,
        delete_user_telemetry_request: DeleteUserTelemetryRequest,
    ) -> DeleteUserTelemetryResponse:
        if self._gdpr is None:
            return await super().delete_user_telemetry(
                delete_user_telemetry_request,
            )
        return await self._gdpr.delete_user_telemetry(
            delete_user_telemetry_request,
        )

    # ------------------------------------------------------------------
    # Read path
    # ------------------------------------------------------------------

    async def list_active_sessions(
        self,
        list_active_sessions_request: ListActiveSessionsRequest,
    ) -> ListActiveSessionsResponse:
        if self._read is None:
            return await super().list_active_sessions(
                list_active_sessions_request,
            )
        return await self._read.list_active_sessions(
            list_active_sessions_request,
        )

    async def get_session_timeline(
        self,
        get_session_timeline_request: GetSessionTimelineRequest,
    ) -> GetSessionTimelineResponse:
        if self._read is None:
            return await super().get_session_timeline(
                get_session_timeline_request,
            )
        return await self._read.get_session_timeline(
            get_session_timeline_request,
        )

    # ------------------------------------------------------------------
    # Analytics (phase 0.E)
    # ------------------------------------------------------------------

    async def get_workflow_funnel(
        self,
        get_workflow_funnel_request: GetWorkflowFunnelRequest,
    ) -> GetWorkflowFunnelResponse:
        if self._read is None:
            return await super().get_workflow_funnel(
                get_workflow_funnel_request,
            )
        return await self._read.get_workflow_funnel(
            get_workflow_funnel_request,
        )

    async def get_ab_comparison(
        self,
        get_ab_comparison_request: GetAbComparisonRequest,
    ) -> GetAbComparisonResponse:
        if self._read is None:
            return await super().get_ab_comparison(
                get_ab_comparison_request,
            )
        return await self._read.get_ab_comparison(
            get_ab_comparison_request,
        )

    async def get_slowest_tools(
        self,
        get_slowest_tools_request: GetSlowestToolsRequest,
    ) -> GetSlowestToolsResponse:
        if self._read is None:
            return await super().get_slowest_tools(
                get_slowest_tools_request,
            )
        return await self._read.get_slowest_tools(
            get_slowest_tools_request,
        )

    async def get_tool_usage(
        self,
        get_tool_usage_request: GetToolUsageRequest,
    ) -> GetToolUsageResponse:
        if self._read is None:
            return await super().get_tool_usage(
                get_tool_usage_request,
            )
        return await self._read.get_tool_usage(
            get_tool_usage_request,
        )

    async def get_checkpoint_outcomes(
        self,
        get_checkpoint_outcomes_request: GetCheckpointOutcomesRequest,
    ) -> GetCheckpointOutcomesResponse:
        if self._read is None:
            return await super().get_checkpoint_outcomes(
                get_checkpoint_outcomes_request,
            )
        return await self._read.get_checkpoint_outcomes(
            get_checkpoint_outcomes_request,
        )

    async def close_stale_sessions(
        self,
        close_stale_sessions_request: CloseStaleSessionsRequest,
    ) -> CloseStaleSessionsResponse:
        if self._read is None:
            return await super().close_stale_sessions(
                close_stale_sessions_request,
            )
        return await self._read.close_stale_sessions(
            close_stale_sessions_request,
        )

    async def list_knowledge_access(
        self,
        list_knowledge_access_request: ListKnowledgeAccessRequest,
    ) -> ListKnowledgeAccessResponse:
        if self._read is None:
            return await super().list_knowledge_access(
                list_knowledge_access_request,
            )
        return await self._read.list_knowledge_access(
            list_knowledge_access_request,
        )

    async def rollup_knowledge_access(
        self,
        rollup_knowledge_access_request: RollupKnowledgeAccessRequest,
    ) -> RollupKnowledgeAccessResponse:
        if self._read is None:
            return await super().rollup_knowledge_access(
                rollup_knowledge_access_request,
            )
        return await self._read.rollup_knowledge_access(
            rollup_knowledge_access_request,
        )

    async def rollup_search_followups(
        self,
        rollup_search_followups_request: RollupSearchFollowupsRequest,
    ) -> RollupSearchFollowupsResponse:
        if self._read is None:
            return await super().rollup_search_followups(
                rollup_search_followups_request,
            )
        return await self._read.rollup_search_followups(
            rollup_search_followups_request,
        )

    async def archive_old_partitions(
        self,
        archive_old_partitions_request: ArchiveOldPartitionsRequest,
    ) -> ArchiveOldPartitionsResponse:
        if self._read is None:
            return await super().archive_old_partitions(
                archive_old_partitions_request,
            )
        return await self._read.archive_old_partitions(
            archive_old_partitions_request,
        )

    # ------------------------------------------------------------------
    # Outcome orchestration (phase 0.D)
    # ------------------------------------------------------------------

    async def list_closed_sessions_without_outcome(
        self,
        list_closed_sessions_without_outcome_request: ListClosedSessionsWithoutOutcomeRequest,
    ) -> ListClosedSessionsWithoutOutcomeResponse:
        if self._read is None:
            return await super().list_closed_sessions_without_outcome(
                list_closed_sessions_without_outcome_request,
            )
        return await self._read.list_closed_sessions_without_outcome(
            list_closed_sessions_without_outcome_request,
        )

    async def find_file_edits_after_session(
        self,
        find_file_edits_after_session_request: FindFileEditsAfterSessionRequest,
    ) -> FindFileEditsAfterSessionResponse:
        if self._read is None:
            return await super().find_file_edits_after_session(
                find_file_edits_after_session_request,
            )
        return await self._read.find_file_edits_after_session(
            find_file_edits_after_session_request,
        )

    async def select_session_cited_files(
        self,
        select_session_cited_files_request: SelectSessionCitedFilesRequest,
    ) -> SelectSessionCitedFilesResponse:
        if self._read is None:
            return await super().select_session_cited_files(
                select_session_cited_files_request,
            )
        return await self._read.select_session_cited_files(
            select_session_cited_files_request,
        )

    async def link_client_session(
        self,
        link_client_session_request: LinkClientSessionRequest,
    ) -> LinkClientSessionResponse:
        if self._read is None:
            return await super().link_client_session(link_client_session_request)
        return await self._read.link_client_session(link_client_session_request)
