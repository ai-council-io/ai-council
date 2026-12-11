"""The API key RPCs: create, validate, list, regenerate, revoke, and delete the revoked ones.

A class of its own, mixed into ``servicer.StateServiceImpl``, which only assembles the areas. ``RevokeApiKey`` and
``DeleteRevokedApiKeys`` act for the caller the gateway authenticated; an owner-less request of
either is refused before the store, so neither can reach a key without naming whose it is.
"""

from __future__ import annotations

import hashlib
import secrets
from typing import TYPE_CHECKING
from uuid import UUID

import grpclib
from ai_council_proto.ai_council.common.v1 import Timestamp
from ai_council_proto.ai_council.state.v1 import (
    ApiKeyInfo,
    CreateApiKeyRequest,
    CreateApiKeyResponse,
    DeleteRevokedApiKeysRequest,
    DeleteRevokedApiKeysResponse,
    ListApiKeysRequest,
    ListApiKeysResponse,
    RegenerateApiKeyRequest,
    RegenerateApiKeyResponse,
    RevokeApiKeyRequest,
    RevokeApiKeyResponse,
    ValidateApiKeyRequest,
    ValidateApiKeyResponse,
)

from state_service.api_key_storage import KeyRevocation
from state_service.models import (
    APIKey,
)
from state_service.request_checks import require_uuid
from state_service.user_wire import _user_to_proto

if TYPE_CHECKING:
    from state_service.repository import StateRepository


def _not_found(key_id: str) -> grpclib.GRPCError:
    return grpclib.GRPCError(grpclib.const.Status.NOT_FOUND, f"API key not found: {key_id}")


def _api_key_to_proto(k: APIKey) -> ApiKeyInfo:
    created = Timestamp(seconds=int(k.created_at.timestamp())) if k.created_at else Timestamp()
    last_used = Timestamp(seconds=int(k.last_used_at.timestamp())) if k.last_used_at else Timestamp()
    expires = Timestamp(seconds=int(k.expires_at.timestamp())) if k.expires_at else Timestamp()
    return ApiKeyInfo(
        id=k.id,
        name=k.name,
        key_prefix=k.key_prefix,
        is_active=k.is_active,
        created_at=created,
        last_used_at=last_used,
        expires_at=expires,
        company_id=k.company_id or "",
    )


def _generate_api_key() -> tuple[str, str, str]:
    """Generate an API key. Returns (raw_key, key_hash, key_prefix)."""
    raw = "aic_" + secrets.token_urlsafe(40)
    key_hash = hashlib.sha256(raw.encode()).hexdigest()
    key_prefix = raw[:8]
    return raw, key_hash, key_prefix


class ApiKeyRpcs:
    """``CreateApiKey``, ``ValidateApiKey``, ``ListApiKeys``, ``RegenerateApiKey``, ``RevokeApiKey``,
    ``DeleteRevokedApiKeys``."""

    _repo: StateRepository

    async def revoke_api_key(
        self, revoke_api_key_request: RevokeApiKeyRequest,
    ) -> RevokeApiKeyResponse:
        req = revoke_api_key_request
        user_id = require_uuid(req.user_id, "user_id")
        try:
            key_id = str(UUID(req.key_id))
        except ValueError as exc:
            # An id that is no UUID names no key: the same answer as someone else's key.
            raise _not_found(req.key_id) from exc
        outcome = await self._repo.revoke_api_key(key_id, user_id=user_id)
        if outcome is KeyRevocation.NOT_FOUND:
            raise _not_found(req.key_id)
        return RevokeApiKeyResponse(already_revoked=outcome is KeyRevocation.ALREADY_REVOKED)

    async def delete_revoked_api_keys(
        self, delete_revoked_api_keys_request: DeleteRevokedApiKeysRequest,
    ) -> DeleteRevokedApiKeysResponse:
        user_id = require_uuid(delete_revoked_api_keys_request.user_id, "user_id")
        return DeleteRevokedApiKeysResponse(deleted=await self._repo.delete_revoked_api_keys(user_id))

    async def create_api_key(
        self, create_api_key_request: CreateApiKeyRequest
    ) -> CreateApiKeyResponse:
        req = create_api_key_request
        user = await self._repo.get_user(req.user_id)
        if user is None:
            raise grpclib.GRPCError(
                grpclib.const.Status.NOT_FOUND,
                f"User not found: {req.user_id}",
            )
        raw_key, key_hash, key_prefix = _generate_api_key()
        name = req.name if req.name else "default"
        api_key = await self._repo.create_api_key(
            user_id=req.user_id,
            name=name,
            key_hash=key_hash,
            key_prefix=key_prefix,
            company_id=req.company_id or None,
        )
        return CreateApiKeyResponse(
            key=_api_key_to_proto(api_key),
            raw_key=raw_key,
        )

    async def validate_api_key(
        self, validate_api_key_request: ValidateApiKeyRequest
    ) -> ValidateApiKeyResponse:
        raw_key = validate_api_key_request.raw_key
        if not raw_key or not raw_key.startswith("aic_"):
            return ValidateApiKeyResponse(
                valid=False,
                error_detail="Invalid API key format",
            )
        key_hash = hashlib.sha256(raw_key.encode()).hexdigest()
        api_key, user = await self._repo.validate_api_key(key_hash)
        if api_key is None or user is None:
            return ValidateApiKeyResponse(
                valid=False,
                error_detail="Invalid or expired API key",
            )
        return ValidateApiKeyResponse(
            valid=True,
            user=_user_to_proto(user),
            # ADR-041 phase 4.3: surface the key's company so the gateway stamps the
            # tenant context. Empty for legacy keys minted before binding.
            company_id=api_key.company_id or "",
        )

    async def list_api_keys(
        self, list_api_keys_request: ListApiKeysRequest
    ) -> ListApiKeysResponse:
        keys = await self._repo.list_api_keys(list_api_keys_request.user_id)
        return ListApiKeysResponse(
            keys=[_api_key_to_proto(k) for k in keys],
        )

    async def regenerate_api_key(
        self, regenerate_api_key_request: RegenerateApiKeyRequest
    ) -> RegenerateApiKeyResponse:
        req = regenerate_api_key_request
        user = await self._repo.get_user(req.user_id)
        if user is None:
            raise grpclib.GRPCError(
                grpclib.const.Status.NOT_FOUND,
                f"User not found: {req.user_id}",
            )
        # Revoke all existing keys
        await self._repo.revoke_all_api_keys(req.user_id)
        # Create a new one
        raw_key, key_hash, key_prefix = _generate_api_key()
        name = req.name if req.name else "default"
        api_key = await self._repo.create_api_key(
            user_id=req.user_id,
            name=name,
            key_hash=key_hash,
            key_prefix=key_prefix,
            company_id=req.company_id or None,
        )
        return RegenerateApiKeyResponse(
            key=_api_key_to_proto(api_key),
            raw_key=raw_key,
        )
