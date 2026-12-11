"""A project's settings, read and written for the review (ADR-165).

State-service owns the settings blob (ADR-035); review-service owns the meaning of ONE
section of it, ``review``. So this adapter reads the whole blob and writes only its own
section through `UpdateProjectSettings`, whose top-level merge replaces that section and
leaves every other feature's untouched — sending the whole blob back would overwrite
whatever another feature saved since it was read.

**What this does NOT do.** It does not interpret the section: `domain.review_settings`
does, and it is the one reader. It does not cache: a run reads the setting as it stands
when the run starts, so a choice saved a second ago applies to the very next run.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Protocol

from ai_council_proto.ai_council.state.v1 import (
    GetProjectRequest,
    Project,
    StateServiceStub,
    UpdateProjectSettingsRequest,
)
from ai_council_shared.grpc_client import is_upstream_fault_or_connection_error
from ai_council_shared.resilience import circuit_breaker, retry_with_backoff
from grpclib import GRPCError
from grpclib.const import Status


class ProjectNotFoundError(LookupError):
    """State-service knows no project by this id."""


class ProjectSettingsStore(Protocol):
    """Where review-service reads a project's settings and writes its own section."""

    async def read(self, project_id: str) -> Mapping[str, object]: ...

    async def write_section(
        self, project_id: str, section: str, value: Mapping[str, object],
    ) -> Mapping[str, object]: ...


class StateProjectSettings:
    """`ProjectSettingsStore` over state-service's project RPCs."""

    def __init__(self, stub: StateServiceStub) -> None:
        self._stub = stub

    async def read(self, project_id: str) -> Mapping[str, object]:
        """The project's whole settings blob; `ProjectNotFoundError` for an unknown id."""
        try:
            project = await self._get(project_id)
        except GRPCError as exc:
            raise _not_found(exc, project_id) from exc
        return _blob(project.settings_json)

    async def write_section(
        self, project_id: str, section: str, value: Mapping[str, object],
    ) -> Mapping[str, object]:
        """Replace one section; answer the blob as it stands after the write."""
        try:
            project = await self._update(project_id, json.dumps({section: dict(value)}))
        except GRPCError as exc:
            raise _not_found(exc, project_id) from exc
        return _blob(project.settings_json)

    # --- the two state-service calls, the only places a breaker sees -------------
    #
    # A NOT_FOUND leaves these as the GRPCError it is: the breaker excludes a client
    # fault only while it IS one, so converting it to `ProjectNotFoundError` in here would
    # count a mistyped id against state-service. The conversion happens above.

    @circuit_breaker("review.state", fail_max=5, reset_timeout=30.0)
    @retry_with_backoff(max_attempts=3, retry_if=is_upstream_fault_or_connection_error)
    async def _get(self, project_id: str) -> Project:
        # A plain unary read with no budget anywhere in its path: the generic
        # transport deadline is the liveness guard (case 1 of the budgeted-RPC rule).
        response = await self._stub.get_project(GetProjectRequest(id=project_id))
        return response.project or Project()

    @circuit_breaker("review.state", fail_max=5, reset_timeout=30.0)
    @retry_with_backoff(max_attempts=3, retry_if=is_upstream_fault_or_connection_error)
    async def _update(self, project_id: str, settings_json: str) -> Project:
        # Retried although it writes: the merge REPLACES one section, so an attempt
        # that landed and lost its reply is repeated into the same state — the
        # naturally idempotent answer of the retry rule, not a second write.
        response = await self._stub.update_project_settings(
            UpdateProjectSettingsRequest(project_id=project_id, settings_json=settings_json),
        )
        return response.project or Project()


def _not_found(exc: GRPCError, project_id: str) -> Exception:
    if exc.status is Status.NOT_FOUND:
        return ProjectNotFoundError(exc.message or f"project not found: {project_id}")
    return exc


def _blob(settings_json: str) -> Mapping[str, object]:
    """The decoded blob. ``""`` is a project that never saved a setting."""
    if not settings_json:
        return {}
    loaded = json.loads(settings_json)
    if not isinstance(loaded, dict):
        msg = f"the project's settings are not a JSON object: {settings_json[:80]!r}"
        raise ValueError(msg)
    return loaded
