"""TicketingService gRPC servicer (ADR-056).

Thin proto<->dataclass translator over the ticket-system adapters (Redmine,
GitHub issues — ADR-173, Jira). Per RPC it resolves the owner's per-user API key (via a
:class:`~ticketing_service.credential_resolver.CredentialResolver`), builds the
provider adapter, dispatches, and maps the vendor-neutral result to the wire
types. Holds no state of its own: the source bindings, the per-ticket
fingerprint watermark and the ingestion journal all live in state-service; the
``:Ticket`` graph projection is written via graph-service (poll wiring in phase 3b).
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import UTC, datetime

import grpclib
import grpclib.const
import httpx
from ai_council_proto.ai_council.common.v1 import Timestamp
from ai_council_proto.ai_council.state.v1 import StateServiceStub
from ai_council_proto.ai_council.ticketing.v1 import (
    GetTicketAttachmentRequest,
    GetTicketAttachmentResponse,
    GetTicketRequest,
    GetTicketResponse,
    ListChangedTicketsRequest,
    ListChangedTicketsResponse,
    ListProvidersRequest,
    ListProvidersResponse,
    ResolveProjectRequest,
    ResolveProjectResponse,
    TestConnectionRequest,
    TestConnectionResponse,
    TicketCount,
    TicketingServiceBase,
)
from ai_council_proto.ai_council.ticketing.v1 import Ticket as PbTicket
from ai_council_proto.ai_council.ticketing.v1 import TicketAttachment as PbAttachment
from ai_council_proto.ai_council.ticketing.v1 import TicketJournalEntry as PbJournal
from ai_council_proto.ai_council.ticketing.v1 import TicketRelation as PbRelation
from ai_council_proto.ai_council.ticketing.v1 import TicketSourceStatus as PbStatus
from ai_council_proto.ai_council.ticketing.v1 import TicketSummary as PbSummary
from ai_council_shared.outbound_url import (
    OutboundUrlRefusedError,
    OutboundUrlUnresolvedError,
)
from ai_council_shared.ticket_providers import TICKET_PROVIDERS

from ticketing_service.adapter import (
    STATUS_FORBIDDEN,
    STATUS_INVALID_LINK,
    STATUS_NO_CREDENTIAL,
    STATUS_NOT_FOUND,
    STATUS_OTHER_INSTANCE,
    STATUS_UNAUTHORIZED,
    STATUS_UNREACHABLE,
    Ticket,
    TicketAdapter,
    TicketAttachment,
    TicketJournalEntry,
    TicketRelation,
    TicketSourceError,
    TicketSourceStatus,
    TicketSummary,
)
from ticketing_service.config import Settings
from ticketing_service.credential_resolver import CredentialResolver
from ticketing_service.factory import OPEN_ADAPTERS, AdapterClass, build_adapter_of

logger = logging.getLogger(__name__)

def _no_credential_message(provider: str) -> str:
    """What is missing, named for the tracker — and in shared words: a Redmine key, a GitHub
    token and a Jira token are all "credentials", and "API key" was right for Redmine alone."""
    spec = TICKET_PROVIDERS.get(provider)
    if spec is None:
        return "No credentials are saved for this tracker — add them in Settings → Ticket Sources."
    name = spec.display_name
    return f"No {name} credentials are saved — add them in Settings → Ticket Sources → {name}."

# What a source said, as the gRPC status every caller already classifies. The
# orchestrator turns the first three back into the binding's badge, so a missing
# project reads "Project not found" rather than "Unreachable".
_SOURCE_STATUS_TO_GRPC: dict[str, grpclib.Status] = {
    STATUS_NOT_FOUND: grpclib.Status.NOT_FOUND,
    STATUS_UNAUTHORIZED: grpclib.Status.UNAUTHENTICATED,
    STATUS_FORBIDDEN: grpclib.Status.PERMISSION_DENIED,
    STATUS_UNREACHABLE: grpclib.Status.UNAVAILABLE,
    STATUS_INVALID_LINK: grpclib.Status.INVALID_ARGUMENT,
    STATUS_OTHER_INSTANCE: grpclib.Status.FAILED_PRECONDITION,
}


class TicketingServicer(TicketingServiceBase):
    """gRPC servicer for the ticketing domain."""

    def __init__(
        self,
        *,
        settings: Settings,
        state_client: StateServiceStub,
        resolver: CredentialResolver,
        http: httpx.AsyncClient,
        adapters: Mapping[str, AdapterClass] = OPEN_ADAPTERS,
    ) -> None:
        self._settings = settings
        self._state = state_client
        self._resolver = resolver
        self._http = http
        self._adapters = adapters

    async def close(self) -> None:
        """Drain the shared outbound HTTP pool on shutdown."""
        await self._http.aclose()

    async def test_connection(
        self,
        test_connection_request: TestConnectionRequest,
    ) -> TestConnectionResponse:
        req = test_connection_request
        adapter = await self._adapter_for(req.user_id, req.provider)
        if adapter is None:
            return TestConnectionResponse(
                status=PbStatus(
                    status=STATUS_NO_CREDENTIAL,
                    operational=False,
                    message=_no_credential_message(req.provider),
                )
            )
        status = await adapter.probe(req.project_identifier)
        return TestConnectionResponse(status=_status_to_pb(status))

    async def list_changed_tickets(
        self,
        list_changed_tickets_request: ListChangedTicketsRequest,
    ) -> ListChangedTicketsResponse:
        req = list_changed_tickets_request
        adapter = await self._adapter_for(req.user_id, req.provider)
        if adapter is None:
            raise self._no_credential_error(req.provider)
        since = _ts_to_dt(req.since)
        try:
            listing = await adapter.list_changed(
                req.project_identifier, since, limit=max(req.limit, 0),
            )
        except TicketSourceError as exc:
            raise _source_failure(exc, "list_changed_tickets", req.project_identifier) from exc
        resp = ListChangedTicketsResponse(
            tickets=[_summary_to_pb(s) for s in listing.tickets],
            reading_version=adapter.reading_version,
        )
        if listing.scanned_through is not None:
            resp.scanned_through = _ts(listing.scanned_through)
        return resp

    async def get_ticket(
        self,
        get_ticket_request: GetTicketRequest,
    ) -> GetTicketResponse:
        req = get_ticket_request
        adapter = await self._adapter_for(req.user_id, req.provider)
        if adapter is None:
            raise self._no_credential_error(req.provider)
        try:
            ticket = await adapter.get_ticket(req.external_id, req.project_identifier)
        except TicketSourceError as exc:
            raise _source_failure(exc, "get_ticket", req.external_id) from exc
        if ticket is None:
            return GetTicketResponse(found=False)
        return GetTicketResponse(
            found=True, ticket=_ticket_to_pb(ticket, reading_version=adapter.reading_version),
        )

    async def get_ticket_attachment(
        self,
        get_ticket_attachment_request: GetTicketAttachmentRequest,
    ) -> GetTicketAttachmentResponse:
        req = get_ticket_attachment_request
        adapter = await self._adapter_for(req.user_id, req.provider)
        if adapter is None:
            raise self._no_credential_error(req.provider)
        got = await adapter.fetch_attachment(req.content_url)
        if got is None:
            return GetTicketAttachmentResponse(found=False)
        return GetTicketAttachmentResponse(
            found=True,
            data=got.data,
            content_type=got.content_type,
            filename=got.filename,
        )

    async def resolve_project(
        self,
        resolve_project_request: ResolveProjectRequest,
    ) -> ResolveProjectResponse:
        req = resolve_project_request
        adapter = await self._adapter_for(req.user_id, req.provider)
        if adapter is None:
            raise self._no_credential_error(req.provider)
        try:
            resolved = await adapter.resolve_project(req.project_url)
        except TicketSourceError as exc:
            raise _source_failure(exc, "resolve_project", req.project_url) from exc
        # What each horizon the person is choosing between would bring (ADR-174) — asked
        # of the tracker only after the link resolved, so a count is never computed for
        # a project that will not be bound. A count the tracker could not give travels
        # as unknown, never as zero.
        counts = []
        for since_ts in req.count_since:
            since = _ts_to_dt(since_ts)
            tickets = await adapter.count_tickets(resolved.project_identifier, since)
            counts.append(TicketCount(
                since=_ts(since), tickets=tickets or 0, known=tickets is not None,
            ))
        return ResolveProjectResponse(
            base_url=resolved.base_url,
            project_identifier=resolved.project_identifier,
            counts=counts,
        )

    async def list_providers(
        self,
        list_providers_request: ListProvidersRequest,  # noqa: ARG002 — the request carries nothing
    ) -> ListProvidersResponse:
        """The trackers this build reads, in the shared list's order (ADR-230)."""
        return ListProvidersResponse(
            providers=[key for key in TICKET_PROVIDERS if key in self._adapters],
        )

    def _refuse_unless_carried(self, provider: str) -> None:
        """Refuse a tracker this build has no adapter for, before any credential is looked up.

        A tracker the shared list names is FAILED_PRECONDITION, not "no credentials": its name is
        shared vocabulary, so a saved key or a binding for it can exist on an installation whose
        build cannot read it (ADR-230 rule 5).
        """
        if provider in self._adapters:
            return
        carried = ", ".join(sorted(
            TICKET_PROVIDERS[key].display_name if key in TICKET_PROVIDERS else key
            for key in self._adapters
        ))
        listed = TICKET_PROVIDERS.get(provider)
        if listed is None:
            raise grpclib.GRPCError(
                grpclib.Status.INVALID_ARGUMENT,
                f"Unsupported ticket system {provider!r} — this build reads {carried}.",
            )
        raise grpclib.GRPCError(
            grpclib.Status.FAILED_PRECONDITION,
            f"{listed.display_name} is not part of this build of AI Council: it reads tickets "
            f"from {carried}.",
        )

    async def _adapter_for(
        self, user_id: str, provider: str
    ) -> TicketAdapter | None:
        self._refuse_unless_carried(provider)
        cred = await self._resolver.resolve(user_id, provider)
        if cred is None:
            return None
        try:
            return build_adapter_of(self._adapters[provider], http=self._http, credential=cred)
        except OutboundUrlUnresolvedError as exc:
            # Our resolver did not answer. Nothing is known about the address, so
            # this is an outage of ours and the only useful instruction is "retry" —
            # UNAVAILABLE says that in the one word every caller already classifies.
            logger.warning(
                "ticketing: name resolution failed for %s (%s): %s",
                provider, cred.base_url, exc.reason,
            )
            raise grpclib.GRPCError(grpclib.Status.UNAVAILABLE, exc.reason) from exc
        except OutboundUrlRefusedError as exc:
            # A decision about the ADDRESS, and the caller can act on it: the guard's
            # sentence names the host, what it resolved to, and the env var that would
            # permit it. Letting this escape uncaught turned all of that into
            # `Internal Server Error` on the operator's sweep — measured 2026-09-10.
            logger.warning(
                "ticketing: refused base_url for %s (%s): %s",
                provider, cred.base_url, exc.reason,
            )
            raise grpclib.GRPCError(
                grpclib.Status.FAILED_PRECONDITION, exc.reason,
            ) from exc

    @staticmethod
    def _no_credential_error(provider: str) -> grpclib.GRPCError:
        return grpclib.GRPCError(
            grpclib.const.Status.FAILED_PRECONDITION,
            _no_credential_message(provider),
        )


def _source_failure(exc: TicketSourceError, rpc: str, subject: str) -> grpclib.GRPCError:
    """What the source answered, carried to the caller with its own sentence.

    Every data RPC ends here instead of letting the adapter's error escape: grpclib
    turns an uncaught exception into ``UNKNOWN / Internal Server Error``, which is what
    an operator read on 2026-09-18 for a project Redmine plainly reported as missing.
    """
    logger.warning("ticketing: %s(%s) refused by the source: %s", rpc, subject, exc.message)
    status = _SOURCE_STATUS_TO_GRPC.get(exc.status, grpclib.Status.UNAVAILABLE)
    return grpclib.GRPCError(status, exc.message)


# --- proto translation -----------------------------------------------------


def _ts(dt: datetime | None) -> Timestamp:
    return Timestamp(seconds=int(dt.timestamp())) if dt else Timestamp()


def _ts_to_dt(ts: Timestamp | None) -> datetime | None:
    if ts is None or ts.seconds == 0:
        return None
    return datetime.fromtimestamp(ts.seconds, tz=UTC)


def _status_to_pb(status: TicketSourceStatus) -> PbStatus:
    return PbStatus(
        status=status.status,
        operational=status.operational,
        message=status.message,
    )


def _summary_to_pb(summary: TicketSummary) -> PbSummary:
    return PbSummary(
        external_id=summary.external_id,
        subject=summary.subject,
        status=summary.status,
        tracker=summary.tracker,
        fingerprint=summary.fingerprint,
        updated_on=_ts(summary.updated_on),
        web_url=summary.web_url,
    )


def _journal_to_pb(journal: TicketJournalEntry) -> PbJournal:
    return PbJournal(
        author=journal.author,
        notes=journal.notes,
        changes=list(journal.changes),
        created_on=_ts(journal.created_on),
    )


def _relation_to_pb(relation: TicketRelation) -> PbRelation:
    return PbRelation(kind=relation.kind, target_external_id=relation.target_external_id)


def _attachment_to_pb(attachment: TicketAttachment) -> PbAttachment:
    return PbAttachment(
        filename=attachment.filename,
        filesize=attachment.filesize,
        content_url=attachment.content_url,
        description=attachment.description,
        author=attachment.author,
        created_on=_ts(attachment.created_on),
    )


def _ticket_to_pb(ticket: Ticket, *, reading_version: int) -> PbTicket:
    return PbTicket(
        external_id=ticket.external_id,
        tracker=ticket.tracker,
        subject=ticket.subject,
        description=ticket.description,
        status=ticket.status,
        priority=ticket.priority,
        assignee=ticket.assignee,
        author=ticket.author,
        web_url=ticket.web_url,
        created_on=_ts(ticket.created_on),
        updated_on=_ts(ticket.updated_on),
        journals=[_journal_to_pb(j) for j in ticket.journals],
        relations=[_relation_to_pb(r) for r in ticket.relations],
        attachments=[_attachment_to_pb(a) for a in ticket.attachments],
        category=ticket.category,
        done_ratio=ticket.done_ratio,
        status_id=ticket.status_id,
        status_is_closed=ticket.status_is_closed,
        tracker_lifecycle=ticket.tracker_lifecycle,
        estimated_hours=ticket.estimated_hours,
        spent_hours=ticket.spent_hours,
        start_date=ticket.start_date,
        due_date=ticket.due_date,
        fingerprint=ticket.fingerprint,
        reading_version=reading_version,
    )
