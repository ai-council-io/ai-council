"""A person's context-delivery limits, read from and written to their user settings (ADR-149).

The limits live under one key of ``users.settings`` in state-service, beside the other personal
preferences (draft mode, the active company). This module is the gateway's only reader and
writer of that key, so the self-service route and the administrator's route cannot disagree
about its shape.

What it does NOT do: enforce anything. mcp-server applies the limits to what the hooks deliver
(`mcp_server/hook_delivery/person_limits.py`, HK-1.2), reading them through
`GET /profile/context-delivery` with the hook's own token; the gateway only stores them and answers
who may change them.
"""

from __future__ import annotations

import json
import logging

from ai_council_proto.ai_council.state.v1 import GetUserRequest, UpdateUserRequest
from fastapi import HTTPException, status
from grpclib import GRPCError
from pydantic import ValidationError

from api_gateway.grpc_clients import GRPCClientPool
from api_gateway.grpc_errors import grpc_error_to_http_text
from api_gateway.schemas.users import ContextDeliveryLimits, SetContextDeliveryLimits

logger = logging.getLogger(__name__)

SETTINGS_KEY = "context_delivery"

_STATE_UNAVAILABLE = "State service unavailable"


def limits_from_settings(settings_json: str) -> ContextDeliveryLimits:
    """The stored limits, or no limits when nothing readable is stored.

    A value this version cannot read can only come from a hand-edited row. It is answered as "no
    limits" rather than an error on purpose: an unanswered read already means exactly that to the
    hooks, so a 500 would change nothing for the person except hiding the cause — which is logged
    here instead.
    """
    try:
        stored = json.loads(settings_json or "{}").get(SETTINGS_KEY)
    except (ValueError, AttributeError):
        logger.warning("user settings are not a JSON object; no context_delivery limits read",
                       exc_info=True)
        return ContextDeliveryLimits()
    if stored is None:
        return ContextDeliveryLimits()
    # Read back through the WRITE rules: a stored value no hook could honour is not a limit.
    try:
        valid = SetContextDeliveryLimits.model_validate(stored)
    except ValidationError:
        logger.warning("stored context_delivery limits are unreadable; answering no limits",
                       exc_info=True)
        return ContextDeliveryLimits()
    return ContextDeliveryLimits(**valid.model_dump())


async def load_user(grpc_pool: GRPCClientPool, user_id: str) -> object:
    """The user row, with gRPC failures answered through the gateway's one status table."""
    try:
        return (await grpc_pool.state.get_user(GetUserRequest(id=user_id))).user
    except GRPCError as exc:
        raise grpc_error_to_http_text(exc) from exc
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=_STATE_UNAVAILABLE,
        ) from exc


async def read_limits(grpc_pool: GRPCClientPool, user_id: str) -> ContextDeliveryLimits:
    user = await load_user(grpc_pool, user_id)
    return limits_from_settings(str(getattr(user, "settings_json", "") or ""))


async def write_limits(
    grpc_pool: GRPCClientPool, user_id: str, limits: SetContextDeliveryLimits,
) -> ContextDeliveryLimits:
    """Replace the person's limits. Only this key is sent: state-service merges settings at the
    top level, so every other preference stays exactly as it was."""
    patch = json.dumps({SETTINGS_KEY: limits.model_dump()})
    try:
        await grpc_pool.state.update_user(UpdateUserRequest(id=user_id, settings_json=patch))
    except GRPCError as exc:
        raise grpc_error_to_http_text(exc) from exc
    except RuntimeError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=_STATE_UNAVAILABLE,
        ) from exc
    return ContextDeliveryLimits(**limits.model_dump())
