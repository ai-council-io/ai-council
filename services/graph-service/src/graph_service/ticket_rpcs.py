"""Ticket RPCs: a project's tracker tickets as the graph holds them — listing, statuses, detail,
attachments and resolution — and the links between tickets and the code they mention.
"""

from __future__ import annotations

from ai_council_proto.ai_council.graph.v1 import (
    DomainJsonResponse,
    ListTicketsRequest,
    ListTicketStatusesRequest,
    ProjectRequest,
    ResolveTicketsRequest,
    TicketCodeLinksRequest,
    TicketDetailRequest,
)

from graph_service.config import settings
from graph_service.domain import (
    ticket_links,
    tickets,
    visibility,
)
from graph_service.domain.knowledge import counting as knowledge_counting
from graph_service.repository import Neo4jRepository
from graph_service.rpc_replies import _json_resp


class TicketRpcs:
    """A project's tickets over the servicer's repository."""

    _repo: Neo4jRepository

    async def reconcile_ticket_mentions(
        self, project_request: ProjectRequest,
    ) -> DomainJsonResponse:
        """Make `(Ticket)-[:MENTIONS]->(code)` equal what its evidence implies (AF-69).

        Reconcile rather than append, and the reconcile is the argument: a materialised
        copy of a derivable relation is only honest while something proves the copy still
        equals its source. Called from the ticket sweep, which already reconciles the
        other denormalised ticket fact (`distill_state`) the same way.
        """
        return _json_resp(await ticket_links.reconcile_ticket_mentions(
            self._repo, project_request.project_id,
        ))

    async def get_ticket_code_links(
        self, ticket_code_links_request: TicketCodeLinksRequest,
    ) -> DomainJsonResponse:
        """Ticket→code, code→tickets, and why a ticket has neither."""
        req = ticket_code_links_request
        result = await ticket_links.get_ticket_code_links(
            self._repo,
            req.project_id,
            external_ids=list(req.external_ids),
            entity_fqns=list(req.entity_fqns),
        )
        if req.diagnose and req.external_ids:
            result["diagnosis"] = await ticket_links.diagnose_tickets(
                self._repo,
                req.project_id,
                list(req.external_ids),
                count_matches=knowledge_counting.count_pattern_matches,
            )
        return _json_resp(result)

    async def list_tickets(self, request: ListTicketsRequest) -> DomainJsonResponse:
        return _json_resp(await tickets.list_tickets(
            self._repo, request.project_id,
            source_id=request.source_id,
            limit=request.limit or 200,
            offset=request.offset,
            query=request.query,
            status=request.status,
        ))

    async def list_ticket_statuses(
        self, request: ListTicketStatusesRequest,
    ) -> DomainJsonResponse:
        return _json_resp(await tickets.list_ticket_statuses(
            self._repo, request.project_id, request.source_id,
        ))

    async def get_ticket_detail(
        self, request: TicketDetailRequest,
    ) -> DomainJsonResponse:
        return _json_resp(await tickets.get_ticket_detail(
            self._repo, request.project_id, request.external_id,
            caller_user_id=request.caller_user_id,
            line=visibility.ReaderLine(
                branch=request.branch, repo_id=request.repo_id, task_id=request.task_id, base=request.base,
            ),
            apply_branch_scope=settings.branch_scoped_reads,
        ))

    async def get_ticket_attachments(
        self, request: TicketDetailRequest,
    ) -> DomainJsonResponse:
        return _json_resp(await tickets.get_ticket_attachments(
            self._repo, request.project_id, request.external_id,
        ))

    async def resolve_tickets(
        self, request: ResolveTicketsRequest,
    ) -> DomainJsonResponse:
        return _json_resp(await tickets.resolve_tickets(
            self._repo, request.project_id, list(request.external_ids),
        ))
