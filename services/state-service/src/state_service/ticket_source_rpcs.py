"""The ticket-source RPCs: a person's tracker credential and a project's ticket-source bindings."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import grpclib
from ai_council_proto.ai_council.common.v1 import Timestamp
from ai_council_proto.ai_council.state.v1 import (
    AddProjectTicketSourceRequest,
    AddProjectTicketSourceResponse,
    DeleteProjectTicketSourceRequest,
    DeleteProjectTicketSourceResponse,
    DeleteTicketCredentialRequest,
    DeleteTicketCredentialResponse,
    GetTicketCredentialRequest,
    GetTicketCredentialResponse,
    ListProjectTicketSourcesRequest,
    ListProjectTicketSourcesResponse,
    ListTicketSourcesForPollRequest,
    ListTicketSourcesForPollResponse,
    SetProjectTicketSourceEnabledRequest,
    SetProjectTicketSourceEnabledResponse,
    SetProjectTicketSourceImportSinceRequest,
    SetProjectTicketSourceImportSinceResponse,
    SetProjectTicketSourcePollStatusRequest,
    SetProjectTicketSourcePollStatusResponse,
    SetProjectTicketSourceStatusMappingRequest,
    SetProjectTicketSourceStatusMappingResponse,
    TicketCredentialEntry,
    UpdateTicketSourceCursorRequest,
    UpdateTicketSourceCursorResponse,
    UpsertTicketCredentialRequest,
    UpsertTicketCredentialResponse,
)
from ai_council_proto.ai_council.state.v1 import (
    ProjectTicketSource as ProtoProjectTicketSource,
)
from ai_council_shared.ticket_lifecycle import parse_status_mapping
from ai_council_shared.ticket_providers import TICKET_PROVIDER_KEYS, TICKET_PROVIDERS, IdScope

from state_service.crypto import SystemConfigCipher
from state_service.models import (
    ProjectTicketSource,
    TicketCredential,
)
from state_service.ticket_record_storage import TicketRecordCounts
from state_service.ticket_source_storage import TicketBindingConflictError
from state_service.wire_time import _dt_from_ts, _ts_or_empty

if TYPE_CHECKING:
    from state_service.repository import StateRepository


# The shared list itself, not a copy of it (ADR-173) — see
# tests/unit/test_shared/test_ticket_providers_are_one_list.py.
_TICKET_CREDENTIAL_PROVIDERS = TICKET_PROVIDER_KEYS


def _require_ticket_credential_key(user_id: str, provider: str) -> None:
    """Validate the ``(user_id, provider)`` key for a ticket-credential RPC."""
    if not user_id:
        raise grpclib.GRPCError(
            grpclib.const.Status.INVALID_ARGUMENT,
            "user_id is required",
        )
    if provider not in _TICKET_CREDENTIAL_PROVIDERS:
        raise grpclib.GRPCError(
            grpclib.const.Status.INVALID_ARGUMENT,
            f"unsupported ticketing provider: {provider!r}",
        )


def _ticket_credential_to_proto(
    row: TicketCredential,
) -> TicketCredentialEntry:
    """Project a ``TicketCredential`` row to the wire shape — api_key omitted."""
    return TicketCredentialEntry(
        user_id=row.user_id,
        provider=row.provider,
        base_url=row.base_url,
        has_key=bool(row.api_key_enc),
        updated_at=Timestamp(seconds=int(row.updated_at.timestamp())),
        account=row.account,
    )


def _project_ticket_source_to_proto(
    row: ProjectTicketSource, counts: TicketRecordCounts | None = None,
) -> ProtoProjectTicketSource:
    """Project a ``ProjectTicketSource`` row to the wire shape.

    ``counts`` only where they were counted (``ListProjectTicketSources``); every other
    read leaves the three fields UNSET, which the wire keeps apart from a counted zero.
    """
    return ProtoProjectTicketSource(
        id=row.id,
        project_id=row.project_id,
        provider=row.provider,
        base_url=row.base_url,
        project_identifier=row.project_identifier,
        owner_id=row.owner_id or "",
        enabled=row.enabled,
        sync_cursor=row.sync_cursor,
        last_polled_at=_ts_or_empty(row.last_polled_at),
        last_poll_status=row.last_poll_status,
        last_poll_error=row.last_poll_error,
        created_at=_ts_or_empty(row.created_at),
        updated_at=_ts_or_empty(row.updated_at),
        # The wire carries JSON text rather than a map field: every reader of this
        # binding (the poll sweep, the gateway, the editor) already speaks the same
        # JSON, and a proto map would make the empty mapping and the absent one the
        # same bytes on a field whose emptiness is meaningful (ADR-112).
        status_mapping=json.dumps(row.status_mapping or {}, sort_keys=True),
        import_since=_ts_or_empty(row.import_since),
        records_total=counts.total if counts is not None else None,
        records_distilled=counts.distilled if counts is not None else None,
        records_pending=counts.pending if counts is not None else None,
        records_to_reread=counts.to_reread if counts is not None else None,
    )


def _ticket_binding_refusal(
    exc: TicketBindingConflictError, provider: str, project_identifier: str,
) -> str:
    """The sentence a person reads when a binding is refused (ADR-173)."""
    existing = exc.existing
    have = TICKET_PROVIDERS[existing.provider].display_name
    want = TICKET_PROVIDERS[provider].display_name
    if exc.duplicate:
        return (
            f"this project already reads {have} {existing.project_identifier!r} "
            f"({existing.base_url}) — binding it twice would import and distill every "
            f"ticket twice"
        )
    if existing.provider != provider:
        return (
            f"this project already reads {have} tickets ({existing.project_identifier!r} "
            f"at {existing.base_url}), and a project finds its tickets by number: {want} "
            f"#1 and {have} #1 would be one ticket here — bind {project_identifier!r} to "
            f"its own Council project"
        )
    if TICKET_PROVIDERS[provider].id_scope is IdScope.PROJECT:
        return (
            f"this project already reads the {have} tickets of "
            f"{existing.project_identifier!r}, and {have} numbers tickets per repository: "
            f"#1 of {project_identifier!r} and #1 of {existing.project_identifier!r} would "
            f"be one ticket here — bind {project_identifier!r} to its own Council project"
        )
    return (
        f"this project already reads {have} tickets from {existing.base_url}, and {have} "
        f"ticket ids are unique only on their own server: another server's tickets would "
        f"collide with them here — bind that server's project to its own Council project"
    )


class TicketSourceRpcs:
    """The ticket credential and ticket-source binding RPCs."""

    _repo: StateRepository
    _system_config_cipher: SystemConfigCipher | None

    async def get_ticket_credential(
        self, get_ticket_credential_request: GetTicketCredentialRequest,
    ) -> GetTicketCredentialResponse:
        req = get_ticket_credential_request
        _require_ticket_credential_key(req.user_id, req.provider)

        row = await self._repo.get_ticket_credential(req.user_id, req.provider)
        if row is None:
            return GetTicketCredentialResponse(found=False)

        if self._system_config_cipher is None:
            raise grpclib.GRPCError(
                grpclib.const.Status.FAILED_PRECONDITION,
                (
                    "ticketing credential encryption keys are not configured "
                    "(set AI_COUNCIL_TOKEN_ENCRYPTION_KEYS)"
                ),
            )

        try:
            api_key = self._system_config_cipher.decrypt(row.api_key_enc)
        except ValueError as exc:
            raise grpclib.GRPCError(
                grpclib.const.Status.FAILED_PRECONDITION,
                (
                    f"ticket_credential[{req.user_id}/{req.provider}] "
                    f"decryption failed: {exc}"
                ),
            ) from exc

        return GetTicketCredentialResponse(
            found=True,
            entry=_ticket_credential_to_proto(row),
            api_key=api_key,
        )

    async def upsert_ticket_credential(
        self, upsert_ticket_credential_request: UpsertTicketCredentialRequest,
    ) -> UpsertTicketCredentialResponse:
        req = upsert_ticket_credential_request
        _require_ticket_credential_key(req.user_id, req.provider)
        for name, value in (("base_url", req.base_url), ("api_key", req.api_key)):
            if not value:
                raise grpclib.GRPCError(grpclib.const.Status.INVALID_ARGUMENT, f"{name} is required")
        if self._system_config_cipher is None:
            raise grpclib.GRPCError(
                grpclib.const.Status.FAILED_PRECONDITION,
                (
                    "ticketing credential encryption keys are not configured "
                    "(set AI_COUNCIL_TOKEN_ENCRYPTION_KEYS)"
                ),
            )

        ciphertext = self._system_config_cipher.encrypt(req.api_key)
        row = await self._repo.upsert_ticket_credential(
            user_id=req.user_id,
            provider=req.provider,
            base_url=req.base_url,
            api_key_enc=ciphertext,
            account=req.account.strip(),
        )
        return UpsertTicketCredentialResponse(
            entry=_ticket_credential_to_proto(row),
        )

    async def delete_ticket_credential(
        self, delete_ticket_credential_request: DeleteTicketCredentialRequest,
    ) -> DeleteTicketCredentialResponse:
        req = delete_ticket_credential_request
        _require_ticket_credential_key(req.user_id, req.provider)
        deleted = await self._repo.delete_ticket_credential(
            req.user_id, req.provider,
        )
        return DeleteTicketCredentialResponse(deleted=deleted)

    async def add_project_ticket_source(
        self, add_project_ticket_source_request: AddProjectTicketSourceRequest,
    ) -> AddProjectTicketSourceResponse:
        req = add_project_ticket_source_request
        if req.provider not in _TICKET_CREDENTIAL_PROVIDERS:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                f"unsupported ticketing provider: {req.provider!r}",
            )
        if (
            not req.project_id
            or not req.base_url
            or not req.project_identifier
            or not req.owner_id
        ):
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "project_id, base_url, project_identifier and owner_id are required",
            )
        try:
            row = await self._repo.add_project_ticket_source(
                project_id=req.project_id,
                provider=req.provider,
                base_url=req.base_url,
                project_identifier=req.project_identifier,
                owner_id=req.owner_id,
                import_since=_dt_from_ts(req.import_since),
            )
        except TicketBindingConflictError as exc:
            raise grpclib.GRPCError(
                grpclib.const.Status.FAILED_PRECONDITION,
                _ticket_binding_refusal(exc, req.provider, req.project_identifier),
            ) from exc
        return AddProjectTicketSourceResponse(
            source=_project_ticket_source_to_proto(row),
        )

    async def list_project_ticket_sources(
        self, list_project_ticket_sources_request: ListProjectTicketSourcesRequest,
    ) -> ListProjectTicketSourcesResponse:
        req = list_project_ticket_sources_request
        rows = await self._repo.list_project_ticket_sources(req.project_id)
        counts = await self._repo.count_ticket_records([r.id for r in rows])
        return ListProjectTicketSourcesResponse(
            sources=[_project_ticket_source_to_proto(r, counts[r.id]) for r in rows],
        )

    async def delete_project_ticket_source(
        self, delete_project_ticket_source_request: DeleteProjectTicketSourceRequest,
    ) -> DeleteProjectTicketSourceResponse:
        req = delete_project_ticket_source_request
        deleted = await self._repo.delete_project_ticket_source(req.id)
        return DeleteProjectTicketSourceResponse(deleted=deleted)

    async def set_project_ticket_source_enabled(
        self,
        set_project_ticket_source_enabled_request: SetProjectTicketSourceEnabledRequest,
    ) -> SetProjectTicketSourceEnabledResponse:
        req = set_project_ticket_source_enabled_request
        updated = await self._repo.set_project_ticket_source_enabled(
            req.id, req.enabled,
        )
        return SetProjectTicketSourceEnabledResponse(updated=updated)

    async def set_project_ticket_source_status_mapping(
        self,
        set_project_ticket_source_status_mapping_request: SetProjectTicketSourceStatusMappingRequest,
    ) -> SetProjectTicketSourceStatusMappingResponse:
        """Store what this binding's tracker statuses MEAN (ADR-112).

        Validated HERE rather than trusted from the caller: this is the last hop before
        the column, and a mapping that arrives over the wire never passed through the
        editor. An unusable entry is refused by name — an entry silently dropped would
        leave the operator with a classification they believe they set and that governs
        nothing, which is the failure this whole field exists to remove.
        """
        req = set_project_ticket_source_status_mapping_request
        raw = req.status_mapping.strip()
        try:
            decoded = json.loads(raw) if raw else {}
        except json.JSONDecodeError as exc:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                f"status_mapping is not valid JSON: {exc}",
            ) from exc
        mapping, rejected = parse_status_mapping(decoded)
        if rejected:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "; ".join(rejected),
            )
        updated = await self._repo.set_project_ticket_source_status_mapping(
            req.id, mapping,
        )
        return SetProjectTicketSourceStatusMappingResponse(updated=updated)

    async def set_project_ticket_source_import_since(
        self,
        set_project_ticket_source_import_since_request: SetProjectTicketSourceImportSinceRequest,
    ) -> SetProjectTicketSourceImportSinceResponse:
        """Move a binding's import horizon (ADR-174).

        An earlier horizon rewinds the cursor so the next sweep fetches the history it
        uncovers; a later one removes nothing — the rule lives in
        ``StateRepository.set_project_ticket_source_import_since``. The binding travels
        back as stored, so the caller sees whether the cursor moved.
        """
        req = set_project_ticket_source_import_since_request
        if not req.id:
            raise grpclib.GRPCError(grpclib.const.Status.INVALID_ARGUMENT, "id is required")
        row = await self._repo.set_project_ticket_source_import_since(
            req.id, _dt_from_ts(req.import_since),
        )
        if row is None:
            return SetProjectTicketSourceImportSinceResponse(updated=False)
        return SetProjectTicketSourceImportSinceResponse(
            updated=True, source=_project_ticket_source_to_proto(row),
        )

    async def set_project_ticket_source_poll_status(
        self,
        set_project_ticket_source_poll_status_request: SetProjectTicketSourcePollStatusRequest,
    ) -> SetProjectTicketSourcePollStatusResponse:
        req = set_project_ticket_source_poll_status_request
        updated = await self._repo.set_project_ticket_source_poll_status(
            req.id, req.status, req.error, req.reading_version,
        )
        return SetProjectTicketSourcePollStatusResponse(updated=updated)

    async def list_ticket_sources_for_poll(
        self, list_ticket_sources_for_poll_request: ListTicketSourcesForPollRequest,
    ) -> ListTicketSourcesForPollResponse:
        req = list_ticket_sources_for_poll_request
        rows = await self._repo.list_ticket_sources_for_poll(req.limit)
        return ListTicketSourcesForPollResponse(
            sources=[_project_ticket_source_to_proto(r) for r in rows],
        )

    async def update_ticket_source_cursor(
        self, update_ticket_source_cursor_request: UpdateTicketSourceCursorRequest,
    ) -> UpdateTicketSourceCursorResponse:
        req = update_ticket_source_cursor_request
        updated = await self._repo.update_ticket_source_cursor(
            req.source_id, req.cursor,
        )
        return UpdateTicketSourceCursorResponse(updated=updated)
