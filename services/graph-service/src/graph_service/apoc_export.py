"""APOC on-mutation export trigger (ADR-023 layer 2 / P0.3.f).

Fires a signal-with-start against ``ApocExportDebouncerWorkflow`` after every
successful convention/knowledge mutation. The workflow collapses bursts of
signals into one export per 30 s of quiet (see
``orchestrator_service.workflows.apoc_export_debouncer``).

Design principles (parallel to ``graph_service.audit``):

* **Best-effort**: a Temporal outage MUST NOT block a mutation. The write
  has already landed in Neo4j by the time the trigger is called; worst
  case, the backup debouncer misses a signal and the next mutation picks
  up the burst 30 s later.
* **Pluggable**: :class:`ApocExportTrigger` can be swapped for a no-op in
  tests or when ``apoc_export_enabled`` is ``False``.
* **Lazy client**: ``Client.connect`` happens on first trigger and the
  client is reused — graph-service isn't Temporal-backed otherwise, so we
  pay the connection cost only when the feature is actually in use.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from typing import Protocol

from ai_council_shared.workflows import ApocExportDebouncerInput
from temporalio.client import Client
from temporalio.common import WorkflowIDConflictPolicy
from temporalio.contrib.opentelemetry import TracingInterceptor

logger = logging.getLogger(__name__)


# Name must match ``@workflow.defn(name=...)`` on the orchestrator side so
# this module never imports from ``orchestrator_service``.
_WORKFLOW_NAME = "ApocExportDebouncerWorkflow"
_WORKFLOW_ID_PREFIX = "apoc-export-debouncer-"
_SIGNAL_NAME = "mutation"

# Project ids come from state-service as UUIDs. Accept UUID-shaped strings
# plus alphanumeric with dash/underscore — rejects whitespace, slashes, and
# anything that would produce an awkward Temporal workflow id. Reject
# silently (same as empty project_id) rather than raising: this is the
# best-effort backup path.
_PROJECT_ID_RE = re.compile(r"^[A-Za-z0-9_\-]+$")

# After a connect failure, do not re-attempt for this window. Prevents
# thundering-herd logspam when Temporal is down under a burst of mutations.
_CONNECT_RETRY_BACKOFF_SECONDS = 10.0


class ApocExportTrigger(Protocol):
    """Contract for the APOC export trigger (real + no-op implementations)."""

    async def trigger(self, *, project_id: str) -> None:
        """Kick the debouncer for ``project_id``. Never raises."""


class NullApocExportTrigger:
    """No-op trigger used when the feature is disabled or in tests."""

    async def trigger(self, *, project_id: str) -> None:  # noqa: ARG002
        return


class TemporalApocExportTrigger:
    """Calls ``client.start_workflow(..., start_signal="mutation", id_conflict_policy=USE_EXISTING)``.

    That single call is signal-with-start: if a debouncer is already running
    for the project, the signal joins it; otherwise Temporal starts a fresh
    one and the signal arrives as the first event of the new workflow.
    """

    def __init__(
        self,
        *,
        host: str,
        namespace: str,
        task_queue: str,
        exporter_version: str,
    ) -> None:
        self._host = host
        self._namespace = namespace
        self._task_queue = task_queue
        self._exporter_version = exporter_version
        self._client: Client | None = None
        self._client_lock = asyncio.Lock()
        # Monotonic timestamp of the most recent failed connect attempt. While
        # still within ``_CONNECT_RETRY_BACKOFF_SECONDS`` of that timestamp,
        # ``_get_client`` short-circuits instead of queueing under the lock.
        self._last_connect_failure_monotonic: float | None = None

    async def _get_client(self) -> Client | None:
        if self._client is not None:
            return self._client
        # Negative cache: honour the backoff before we even try to grab the
        # lock. This is the path a burst of mutations takes when Temporal is
        # down — without this, 100 parallel triggers each serialise on the
        # lock and each do a full ``Client.connect`` timeout + exc_info
        # traceback.
        last_failure = self._last_connect_failure_monotonic
        if last_failure is not None and (
            time.monotonic() - last_failure < _CONNECT_RETRY_BACKOFF_SECONDS
        ):
            return None
        async with self._client_lock:
            if self._client is not None:
                return self._client
            # Re-check the backoff under the lock — another coroutine may
            # have recorded a fresh failure while we were queued.
            last_failure = self._last_connect_failure_monotonic
            if last_failure is not None and (
                time.monotonic() - last_failure < _CONNECT_RETRY_BACKOFF_SECONDS
            ):
                return None
            try:
                self._client = await Client.connect(
                    self._host, namespace=self._namespace,
                    interceptors=[TracingInterceptor()],
                )
            except Exception:
                self._last_connect_failure_monotonic = time.monotonic()
                # Best-effort — return None so ``trigger`` can log-and-drop.
                # Logged at WARNING once per backoff window instead of per
                # mutation.
                logger.warning(
                    "APOC export trigger: cannot connect to temporal at %s "
                    "(next retry in %.0fs)",
                    self._host,
                    _CONNECT_RETRY_BACKOFF_SECONDS,
                    exc_info=True,
                )
                return None
            # Connect succeeded — clear any stale failure timestamp so a
            # future code path that invalidates ``self._client`` (none
            # today, but defence in depth) doesn't get blocked by the
            # negative cache it no longer deserves.
            self._last_connect_failure_monotonic = None
        return self._client

    async def trigger(self, *, project_id: str) -> None:
        if not project_id:
            return
        if not _PROJECT_ID_RE.fullmatch(project_id):
            # Reject silently — malformed project_id is a caller bug, not
            # something this best-effort trigger can fix mid-mutation.
            logger.debug(
                "APOC export trigger: project_id rejected by validator: %r",
                project_id,
            )
            return
        client = await self._get_client()
        if client is None:
            return
        try:
            await client.start_workflow(
                _WORKFLOW_NAME,
                ApocExportDebouncerInput(
                    project_id=project_id,
                    exporter_version=self._exporter_version,
                ),
                id=f"{_WORKFLOW_ID_PREFIX}{project_id}",
                task_queue=self._task_queue,
                start_signal=_SIGNAL_NAME,
                id_conflict_policy=WorkflowIDConflictPolicy.USE_EXISTING,
            )
        except Exception:
            # Backup-path failure must never propagate — mirrors the
            # degrade-to-no-op semantics of ``AuditEmitter.emit``.
            logger.warning(
                "APOC export trigger failed for project=%s",
                project_id,
                exc_info=True,
            )
