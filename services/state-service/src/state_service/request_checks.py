"""Checks on what a request carries, shared by `servicer.StateServiceImpl` and the RPC classes
mixed into it — which cannot import the servicer module that imports them."""
from __future__ import annotations

import json
from uuid import UUID

import grpclib


def require_uuid(value: str, field: str) -> str:
    """Parse a request field as a UUID, returning its canonical lowercase form.

    Guards the repository layer from ids Postgres would choke on, and gives the
    ``project_a_id < project_b_id`` friendship ordering a normalised input.
    """
    if not value:
        raise grpclib.GRPCError(
            grpclib.const.Status.INVALID_ARGUMENT, f"{field} is required",
        )
    try:
        return str(UUID(value))
    except ValueError as exc:
        raise grpclib.GRPCError(
            grpclib.const.Status.INVALID_ARGUMENT, f"{field} must be a UUID",
        ) from exc


def _decode_optional_json(raw: str, field_name: str) -> object:
    """Decode a JSON string field where empty means "no value"."""
    if not raw:
        return None
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, TypeError) as exc:
        raise grpclib.GRPCError(
            grpclib.const.Status.INVALID_ARGUMENT,
            f"Invalid {field_name}: {exc}",
        ) from exc
