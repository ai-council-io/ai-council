"""The user RPCs: create (the one place seats are counted), log in, read, list, update, passwords, audit."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import grpclib
from ai_council_proto.ai_council.common.v1 import PaginatedResponse
from ai_council_proto.ai_council.state.v1 import (
    AdminSetPasswordRequest,
    AdminSetPasswordResponse,
    AuthenticateUserRequest,
    AuthenticateUserResponse,
    BatchGetUsersRequest,
    BatchGetUsersResponse,
    ChangePasswordRequest,
    ChangePasswordResponse,
    CreateUserRequest,
    CreateUserResponse,
    GetUserByEmailRequest,
    GetUserByEmailResponse,
    GetUserRequest,
    GetUserResponse,
    HasAnyUsersRequest,
    HasAnyUsersResponse,
    ListUsersRequest,
    ListUsersResponse,
    RecordAuditRequest,
    RecordAuditResponse,
    UpdateUserRequest,
    UpdateUserResponse,
)

from state_service.extension import StateExtension
from state_service.login import log_in
from state_service.password import hash_password, in_a_hashing_thread, verify_password
from state_service.user_wire import _user_to_proto

if TYPE_CHECKING:
    from state_service.repository import StateRepository


def _parse_payload(raw: str) -> dict[str, Any] | None:
    """Decode a JSON payload string from an AuditEntry; empty → None."""
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
    except (json.JSONDecodeError, TypeError) as exc:
        raise grpclib.GRPCError(
            grpclib.const.Status.INVALID_ARGUMENT,
            f"Invalid audit payload JSON: {exc}",
        ) from exc
    if not isinstance(parsed, dict):
        # Store non-dict payloads under a wrapper so JSONB schema stays stable.
        return {"value": parsed}
    return parsed


MIN_PASSWORD_LENGTH = 8
_PASSWORD_CHANGED_MEANWHILE = "The password was changed while this request was being handled; nothing was replaced"


class UserRpcs:
    """The user RPCs and ``RecordAudit``."""

    _repo: StateRepository
    _extension: StateExtension

    async def create_user(
        self, create_user_request: CreateUserRequest
    ) -> CreateUserResponse:
        req = create_user_request
        if len(req.password) < MIN_PASSWORD_LENGTH:
            raise grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                f"Password must be at least {MIN_PASSWORD_LENGTH} characters",
            )
        existing = await self._repo.get_user_by_email(req.email)
        if existing is not None:
            raise grpclib.GRPCError(
                grpclib.const.Status.ALREADY_EXISTS,
                f"Email already registered: {req.email}",
            )
        await self._extension.admit_user(users=self._repo.count_users)
        pw_hash = await in_a_hashing_thread(hash_password, req.password)
        role = req.role if req.role else "user"
        user = await self._repo.create_user(
            email=req.email, name=req.name, password_hash=pw_hash, role=role,
        )
        return CreateUserResponse(user=_user_to_proto(user))

    async def authenticate_user(
        self, authenticate_user_request: AuthenticateUserRequest
    ) -> AuthenticateUserResponse:
        req = authenticate_user_request
        result = await log_in(self._repo, req.email, req.password)
        if result.user is None:
            return AuthenticateUserResponse(authenticated=False, error_detail=result.refusal)
        return AuthenticateUserResponse(authenticated=True, user=_user_to_proto(result.user))

    async def get_user_by_email(
        self, get_user_by_email_request: GetUserByEmailRequest
    ) -> GetUserByEmailResponse:
        user = await self._repo.get_user_by_email(get_user_by_email_request.email)
        if user is None:
            return GetUserByEmailResponse(found=False)
        return GetUserByEmailResponse(found=True, user=_user_to_proto(user))

    async def has_any_users(
        self, has_any_users_request: HasAnyUsersRequest
    ) -> HasAnyUsersResponse:
        has = await self._repo.has_any_users()
        return HasAnyUsersResponse(has_users=has)

    async def get_user(
        self, get_user_request: GetUserRequest
    ) -> GetUserResponse:
        user = await self._repo.get_user(get_user_request.id)
        if user is None:
            raise grpclib.GRPCError(
                grpclib.const.Status.NOT_FOUND,
                f"User not found: {get_user_request.id}",
            )
        return GetUserResponse(user=_user_to_proto(user))

    async def batch_get_users(
        self, batch_get_users_request: BatchGetUsersRequest
    ) -> BatchGetUsersResponse:
        # Deduplicate while preserving order so the DB roundtrip is tight and
        # tests can assert the exact forwarded list.
        seen: set[str] = set()
        unique_ids: list[str] = []
        for uid in batch_get_users_request.ids:
            if uid and uid not in seen:
                seen.add(uid)
                unique_ids.append(uid)
        if not unique_ids:
            return BatchGetUsersResponse(users=[])
        users = await self._repo.batch_get_users(unique_ids)
        return BatchGetUsersResponse(users=[_user_to_proto(u) for u in users])

    async def list_users(
        self, list_users_request: ListUsersRequest
    ) -> ListUsersResponse:
        page = list_users_request.pagination.page if list_users_request.pagination else 1
        page_size = list_users_request.pagination.page_size if list_users_request.pagination else 50
        if page_size <= 0:
            page_size = 50
        offset = (max(page, 1) - 1) * page_size

        users, total = await self._repo.list_users(offset=offset, limit=page_size)
        return ListUsersResponse(
            users=[_user_to_proto(u) for u in users],
            pagination=PaginatedResponse(
                total=total,
                page=page,
                page_size=page_size,
            ),
        )

    async def update_user(
        self, update_user_request: UpdateUserRequest
    ) -> UpdateUserResponse:
        req = update_user_request
        kwargs: dict[str, object] = {}
        if req.name:
            kwargs["name"] = req.name
        if req.role:
            if req.role not in ("admin", "user"):
                raise grpclib.GRPCError(
                    grpclib.const.Status.INVALID_ARGUMENT,
                    f"Invalid role: {req.role}. Must be 'admin' or 'user'.",
                )
            kwargs["role"] = req.role
        if req.is_active is not None:
            kwargs["is_active"] = req.is_active
        if req.settings_json is not None:
            try:
                patch = json.loads(req.settings_json)
            except json.JSONDecodeError as exc:
                raise grpclib.GRPCError(
                    grpclib.const.Status.INVALID_ARGUMENT,
                    f"settings_json is not valid JSON: {exc}",
                ) from exc
            # Merge patch into existing settings so callers can update
            # individual keys without overwriting the entire object.
            current_user = await self._repo.get_user(req.id)
            if current_user is not None:
                merged = {**(current_user.settings or {}), **patch}
                kwargs["settings"] = merged

        user = await self._repo.update_user(req.id, **kwargs)
        if user is None:
            raise grpclib.GRPCError(
                grpclib.const.Status.NOT_FOUND,
                f"User not found: {req.id}",
            )
        return UpdateUserResponse(user=_user_to_proto(user))

    async def change_password(
        self, change_password_request: ChangePasswordRequest
    ) -> ChangePasswordResponse:
        req = change_password_request
        if len(req.new_password) < MIN_PASSWORD_LENGTH:
            return ChangePasswordResponse(
                success=False,
                error_detail=f"New password must be at least {MIN_PASSWORD_LENGTH} characters",
            )
        user = await self._repo.get_user(req.user_id)
        if user is None:
            return ChangePasswordResponse(
                success=False,
                error_detail="User not found",
            )
        if not await in_a_hashing_thread(verify_password, req.old_password, user.password_hash):
            return ChangePasswordResponse(
                success=False,
                error_detail="Current password is incorrect",
            )
        new_hash = await in_a_hashing_thread(hash_password, req.new_password)
        taken = await self._repo.change_password(req.user_id, new_hash, only_if_current=user.password_hash)
        return ChangePasswordResponse(success=taken, error_detail="" if taken else _PASSWORD_CHANGED_MEANWHILE)

    async def admin_set_password(
        self, admin_set_password_request: AdminSetPasswordRequest
    ) -> AdminSetPasswordResponse:
        """Reset another user's password without the old-password check.

        Authorization (platform admin / Company Manager of the target) is
        enforced at the gateway; this RPC only validates the new secret and the
        target's existence, then rehashes.
        """
        req = admin_set_password_request
        if len(req.new_password) < MIN_PASSWORD_LENGTH:
            return AdminSetPasswordResponse(
                success=False,
                error_detail=f"New password must be at least {MIN_PASSWORD_LENGTH} characters",
            )
        user = await self._repo.get_user(req.user_id)
        if user is None:
            return AdminSetPasswordResponse(success=False, error_detail="User not found")
        new_hash = await in_a_hashing_thread(hash_password, req.new_password)
        taken = await self._repo.change_password(req.user_id, new_hash)
        return AdminSetPasswordResponse(success=taken, error_detail="" if taken else "User not found")

    async def record_audit(
        self, record_audit_request: RecordAuditRequest,
    ) -> RecordAuditResponse:
        """Persist audit entries for convention/knowledge/draft mutations."""
        rows: list[dict[str, Any]] = []
        for entry in record_audit_request.entries:
            if not entry.entity_type or not entry.entity_id or not entry.action:
                raise grpclib.GRPCError(
                    grpclib.const.Status.INVALID_ARGUMENT,
                    "entity_type, entity_id, and action are required",
                )

            row: dict[str, Any] = {
                "entity_type": entry.entity_type,
                "entity_id": entry.entity_id,
                "action": entry.action,
                "actor_id": entry.actor_id or None,
                "project_id": entry.project_id or None,
                "payload_before": _parse_payload(entry.payload_before_json),
                "payload_after": _parse_payload(entry.payload_after_json),
            }
            if entry.at and entry.at.seconds > 0:
                row["at"] = datetime.fromtimestamp(entry.at.seconds, tz=UTC)
            rows.append(row)

        recorded = await self._repo.record_audit_entries(rows)
        return RecordAuditResponse(recorded=recorded)
