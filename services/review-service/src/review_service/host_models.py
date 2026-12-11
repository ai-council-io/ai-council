"""The installation's review models, read from the host CLI through the host worker.

ADR-166 put the list of models a project may choose its reviewer from on the
INSTALLATION. On an installation whose ``claude`` CLI talks to its own gateway that
list is the CLI's own configuration (``~/.claude/settings.json``), which lives on the
HOST and nowhere in the stack. This module asks the host worker for it through the
channel the worker already speaks — Temporal — and keeps the answer, so a project
settings page never waits on the host and a container restart is not how a changed
model reaches the dropdown.

**What it does not do — read before trusting it.**

* The list is what the operator NAMED in the CLI's ``env`` block, not the gateway's
  catalogue: an id the gateway serves but the file never mentions is not offered.
* A failed ask keeps the list already in hand; the first ask failing leaves the
  built-in Claude list (or the explicit ``AI_COUNCIL_REVIEW_MODELS``). The reason is
  logged once per change, never per refresh.
* It does not poll faster than ``AI_COUNCIL_CLAUDE_MODELS_REFRESH_SECONDS`` (default
  60 s): a change in the settings file reaches the dropdown within that window, not
  instantly.
* ``AI_COUNCIL_REVIEW_MODELS`` set explicitly turns the whole mechanism off: an
  operator who pinned the list meant it.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Awaitable, Callable

from ai_council_shared.agent_budgets import READ_CLAUDE_MODELS_BUDGET_SECONDS
from ai_council_shared.workflows.claude_models import ClaudeModels
from temporalio.client import Client
from temporalio.contrib.opentelemetry import TracingInterceptor

from review_service.domain.review_settings import ReviewerOffer
from review_service.temporal_walls import result_refused, start_refused_at

logger = logging.getLogger(__name__)

#: Started by NAME — the same discipline as every cross-service Temporal call here:
#: review-service does not import the orchestrator and the orchestrator does not
#: import this service.
WORKFLOW_NAME = "ReadClaudeModelsWorkflow"

#: The workflow's activity budget plus start/round-trip margin. It bounds the
#: BACKGROUND refresh, never a request path; a slow ask leaves the previous list in
#: place and tries again on the next tick.
_WAIT_SECONDS = READ_CLAUDE_MODELS_BUDGET_SECONDS + 5

#: What a person reads when an ask failed. The next refresh may fix it, so this is
#: not fatal; it says what is still being shown.
_KEEPING_LAST = (
    "the host worker could not name the models its Claude CLI runs — "
    "the review settings keep the last list they had"
)


class HostModelsUnavailableError(RuntimeError):
    """The ask produced no list: nobody answered, or the file could not be read.

    NOT the same as an empty answer. A host that read its configuration and names
    no model is answering ("this CLI has no gateway of its own"), and the fallback
    is the honest list then. This one means we do not know what the host names, and
    the list already in hand is the only truthful one.
    """


class TemporalModelCatalog:
    """Ask the host worker for its CLI's models, and keep the last usable answer.

    ``fallback`` is the offer to serve before the first answer and whenever the host
    names no model at all (an installation on Anthropic's own CLI has nothing to add
    to the built-in list).
    """

    def __init__(
        self,
        *,
        host: str,
        namespace: str,
        task_queue: str,
        fallback: ReviewerOffer,
        refresh_seconds: int = 60,
        enabled: bool = True,
        read: Callable[[], Awaitable[ClaudeModels]] | None = None,
    ) -> None:
        self._host = host
        self._namespace = namespace
        self._task_queue = task_queue
        self._fallback = fallback
        self._interval = max(1, refresh_seconds)
        self._enabled = enabled
        #: The test seam: production reads through Temporal; a unit test supplies the
        #: answer (or the failure) without a server.
        self._read = read or self._read_from_temporal
        self._client: Client | None = None
        self._lock = asyncio.Lock()
        self._said = ""
        #: The sentence of the last FAILED ask — "" after a successful one. Public so a
        #: test can read what a person's log would get without capturing the logger.
        self.last_failure = ""

    @property
    def enabled(self) -> bool:
        return self._enabled

    async def _get_client(self) -> Client:
        if self._client is not None:
            return self._client
        async with self._lock:
            if self._client is None:
                self._client = await Client.connect(
                    self._host, namespace=self._namespace,
                    # The refresh starts a workflow; without this it begins a new trace
                    # instead of joining the request's (the service-wide tracing gate).
                    interceptors=[TracingInterceptor()],
                )
        return self._client

    async def _read_from_temporal(self) -> ClaudeModels:
        client = await self._get_client()
        handle = await client.start_workflow(
            WORKFLOW_NAME,
            id=f"read-claude-models-{uuid.uuid4()}",
            task_queue=self._task_queue,
            result_type=ClaudeModels,
        )
        return await asyncio.wait_for(handle.result(), timeout=_WAIT_SECONDS)

    async def refresh_once(self) -> ReviewerOffer:
        """One ask, converted to an offer. Raises when the ask or its answer is unusable.

        ``reason`` is how the workflow reports that the ask did NOT happen (nobody
        took the activity, the file could not be read, a size wall). It is not a
        catalogue: adopting the fallback on it would revert a project's stored
        reviewer to the built-in Claude list for the duration of an outage.

        An empty catalogue WITHOUT a reason is NOT a failure: it is the host saying
        "my CLI names no model", and the fallback is the honest list then (the
        operator may have just removed the gateway from the file).
        """
        catalog = await self._read()
        if catalog.reason:
            raise HostModelsUnavailableError(catalog.reason)
        if not catalog.models:
            return self._fallback
        return ReviewerOffer.from_pairs(
            [(model.id, model.label) for model in catalog.models],
            source="the host worker's model list",
        )

    async def refresh_and_apply(
        self, apply: Callable[[ReviewerOffer], None],
    ) -> bool:
        """Ask once and adopt the answer. False when the ask failed (nothing changed)."""
        if not self._enabled:
            return False
        try:
            offer = await self.refresh_once()
        except Exception as exc:  # noqa: BLE001 — a failed ask is one answer
            self.last_failure = self._failure_sentence(exc)
            self._say(f"{_KEEPING_LAST}: {self.last_failure}")
            return False
        self.last_failure = ""
        apply(offer)
        self._say("")
        return True

    async def run(self, apply: Callable[[ReviewerOffer], None]) -> None:
        """Refresh on a timer for the process's lifetime. Cancelled at shutdown."""
        if not self._enabled:
            return
        while True:
            await self.refresh_and_apply(apply)
            await asyncio.sleep(self._interval)

    def _failure_sentence(self, exc: BaseException) -> str:
        """Name a size wall as the wall it is; anything else by its own words."""
        wall = start_refused_at(exc)
        if wall is not None:
            return (
                f"the read was never started: Temporal refused the start at its {wall.size} "
                f"wall ({wall.knob}) — the queue, the worker and the vendor CLI are not "
                "implicated"
            )
        if result_refused(exc):
            return (
                "the host worker's answer could not be returned: Temporal refused the "
                "result at a size limit, so it was destroyed on the way back"
            )
        return str(exc)

    def _say(self, reason: str) -> None:
        """Say a changed condition once — a failure repeating every minute is noise."""
        if reason == self._said:
            return
        if reason:
            logger.warning("review models: %s", reason)
        elif self._said:
            logger.info("review models: the host worker answered again")
        self._said = reason


__all__ = ["HostModelsUnavailableError", "TemporalModelCatalog", "WORKFLOW_NAME"]
