"""Pre-MR gate: critical smell-delta blocks push (T-WD-011, ADR-034).

Consumes the ``smells_delta`` field of ``EnrichTaskDiffResponse``
added in T-WD-011.  Calls ``task-workspace-service.EnrichTaskDiff``,
filters the smells by severity threshold (default ``critical``), and
raises :class:`SmellDeltaViolationError` when at least one smell at
or above the threshold fires inside the diff's touched scope.

Smells are structural defects derived from analysis (god-class,
long-method, ...).  They use the ``critical``/``high``/``medium``/``low``
vocabulary and have NO override semantics — "override" on a structural
defect is meaningless, the fix is in the code.

Default threshold: ``critical`` only
------------------------------------

Anything lower would over-fire on legacy code: a freshly-cloned
project's analysis surfaces hundreds of medium/high smells, and
turning every push into a friction event would be the wrong UX.
Critical is rare and structurally serious; blocking on it has the
right signal-to-noise ratio.

Fail-open on enrichment failure — degraded enrichment must not lock
operators out, branch protection + operator confirmations are the
next defenses in the chain.
"""
from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Protocol

from ai_council_proto.ai_council.task_workspace.v1 import (
    EnrichTaskDiffRequest,
    EnrichTaskDiffResponse,
    TaskWorkspaceServiceStub,
)
from ai_council_shared.grpc_client import (
    one_shot_call,
)
from grpclib import GRPCError

from rag_service.config import settings

logger = logging.getLogger(__name__)


# Severity rank — higher number = more severe.  Used for threshold
# comparison so callers can pass any severity by name and we evaluate
# "this smell or worse" without per-call enumeration.
_SEVERITY_RANK = {
    "low": 1,
    "medium": 2,
    "high": 3,
    "critical": 4,
}


@dataclass(frozen=True)
class SmellDeltaViolation:
    """One smell at or above the gate's threshold."""

    smell_type: str
    severity: str
    description: str
    file_path: str
    entity_fqn: str
    files: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class SmellDeltaDecision:
    """Gate outcome — caller may inspect for UI surfacing.

    ``violations`` non-empty ⇒ raise :class:`SmellDeltaViolationError`.
    """

    violations: tuple[SmellDeltaViolation, ...]

    @property
    def blocks(self) -> bool:
        return bool(self.violations)


class SmellDeltaViolationError(RuntimeError):
    """Raised when at least one smell at or above the threshold fires.

    Carries the structured violation tuple so the api-gateway
    translation layer can serialise it into the structured-412 wire
    format.
    """

    def __init__(self, violations: tuple[SmellDeltaViolation, ...]) -> None:
        types = ", ".join(v.smell_type for v in violations) or "(none)"
        super().__init__(f"push blocked by critical smells: {types}")
        self.violations = violations


class _SupportsEnrichTaskDiff(Protocol):
    async def enrich_task_diff(
        self,
        enrich_task_diff_request: EnrichTaskDiffRequest,
        *,
        timeout: float | None,
    ) -> EnrichTaskDiffResponse: ...


TaskWorkspaceStubFactory = Callable[[], _SupportsEnrichTaskDiff]


_DEFAULT_TIMEOUT_SECONDS = 30.0
_DEFAULT_THRESHOLD = "critical"


async def evaluate_smell_delta(
    *,
    task_id: str,
    task_workspace_stub_factory: TaskWorkspaceStubFactory | None = None,
    threshold: str = _DEFAULT_THRESHOLD,
    timeout_seconds: float = _DEFAULT_TIMEOUT_SECONDS,
) -> SmellDeltaDecision:
    """Run the gate; return the decision.

    Caller is responsible for raising
    :class:`SmellDeltaViolationError` if ``decision.blocks`` is True
    — separation lets the gate also be invoked as a UI banner without
    throwing.

    ``threshold`` accepts any of ``low`` / ``medium`` / ``high`` /
    ``critical``; smells whose severity is at or above the threshold
    are violations.  Unknown severity values rank as 0 (never block)
    so legacy data doesn't accidentally trigger.
    """
    if not task_id:
        msg = "task_id is required"
        raise ValueError(msg)

    threshold_rank = _SEVERITY_RANK.get(threshold.lower())
    if threshold_rank is None:
        msg = (
            f"unknown threshold: {threshold!r}; expected one of "
            f"{sorted(_SEVERITY_RANK)}"
        )
        raise ValueError(msg)

    factory = task_workspace_stub_factory or _default_stub_factory

    stub = factory()
    try:
        response = await stub.enrich_task_diff(
            EnrichTaskDiffRequest(task_id=task_id),
            timeout=timeout_seconds,
        )
    except GRPCError as exc:
        # Fail-open: degraded enrichment must not lock operators out.
        # Branch protection + operator confirmations are the next
        # defenses in the chain.
        logger.warning(
            "smell_delta_gate: EnrichTaskDiff failed (fail-open) "
            "task_id=%s status=%s msg=%s",
            task_id,
            exc.status.name if exc.status is not None else "UNKNOWN",
            exc.message or exc,
        )
        return SmellDeltaDecision(violations=())
    except Exception as exc:  # noqa: BLE001 — fail-open by design
        logger.warning(
            "smell_delta_gate: EnrichTaskDiff raised (fail-open) "
            "task_id=%s exc=%s",
            task_id, exc,
        )
        return SmellDeltaDecision(violations=())

    return decide_smell_delta(response, threshold=threshold)


def decide_smell_delta(
    response: EnrichTaskDiffResponse,
    *,
    threshold: str = _DEFAULT_THRESHOLD,
) -> SmellDeltaDecision:
    """Pure decider over an already-fetched EnrichTaskDiffResponse.

    Split out from :func:`evaluate_smell_delta` so callers that already
    have the response (e.g. a hypothetical preview UI) don't pay for a
    second RPC.
    """
    threshold_rank = _SEVERITY_RANK.get(threshold.lower())
    if threshold_rank is None:
        msg = (
            f"unknown threshold: {threshold!r}; expected one of "
            f"{sorted(_SEVERITY_RANK)}"
        )
        raise ValueError(msg)

    violations: list[SmellDeltaViolation] = []
    for smell in response.smells_delta:
        rank = _SEVERITY_RANK.get((smell.severity or "").lower(), 0)
        if rank < threshold_rank:
            continue
        violations.append(SmellDeltaViolation(
            smell_type=smell.smell_type,
            severity=smell.severity,
            description=smell.description,
            file_path=smell.file_path,
            entity_fqn=smell.entity_fqn,
        ))
    return SmellDeltaDecision(violations=tuple(violations))


__all__ = [
    "SmellDeltaDecision",
    "SmellDeltaViolation",
    "SmellDeltaViolationError",
    "decide_smell_delta",
    "evaluate_smell_delta",
]


def _default_stub_factory() -> _SupportsEnrichTaskDiff:
    """Production stub source — short-lived channel per single RPC.

    Same one-shot pattern :mod:`dispatch_get_diff_via_workspace` uses;
    a future channel-pool retrofit (ADR-032) lands behind the Protocol
    without changing call sites.
    """
    return _OneShotTaskWorkspaceStub()


class _OneShotTaskWorkspaceStub:
    """T31 locals-only pattern — channel + stub never on self."""

    async def enrich_task_diff(
        self,
        enrich_task_diff_request: EnrichTaskDiffRequest,
        *,
        timeout: float | None,
    ) -> EnrichTaskDiffResponse:
        # No default: the caller decides the deadline, and a default here would
        # answer that question for whoever forgets. The value goes on the STUB,
        # not on the call — betterproto reads a per-call `timeout=None` as
        # "inherit the stub's default" (post-mortem 836b87d2 / b3e3e78c).
        return await one_shot_call(
            TaskWorkspaceServiceStub,
            settings.task_workspace_service_host,
            lambda stub: stub.enrich_task_diff(enrich_task_diff_request),
            timeout=timeout,
        )
