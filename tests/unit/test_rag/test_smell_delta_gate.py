"""Tests for the pre-MR critical-smell gate (T-WD-011, ADR-034).

The gate is convention-only's sibling — same EnrichTaskDiff plumbing,
distinct vocabulary (smells use ``critical/high/medium/low`` instead
of ``must/should/note``), distinct override semantics (smells are
structural defects, no override).

Tests pin:

* Threshold semantics — only smells AT OR ABOVE the threshold block;
  default is ``critical``, configurable.
* Fail-open — degraded enrichment ⇒ empty decision (no spurious block).
* Wire-format translation — servicer emits the agreed gloss + JSON
  prefix the api-gateway parser will route on.
"""
from __future__ import annotations

import json
from unittest.mock import AsyncMock

import grpclib
import pytest
from ai_council_proto.ai_council.task_workspace.v1 import (
    EnrichTaskDiffResponse,
    SmellDelta,
)
from rag_service.smell_delta_gate import (
    SmellDeltaDecision,
    SmellDeltaViolation,
    SmellDeltaViolationError,
    evaluate_smell_delta,
)


def _resp(*deltas: SmellDelta) -> EnrichTaskDiffResponse:
    return EnrichTaskDiffResponse(
        file_to_fqn=[],
        applicable_conventions=[],
        head_sha="a" * 40,
        working_tree_hash="b" * 64,
        etag="e",
        not_modified=False,
        smells_delta=list(deltas),
    )


@pytest.mark.asyncio
async def test_critical_smell_blocks_at_default_threshold() -> None:
    stub = AsyncMock()
    stub.enrich_task_diff = AsyncMock(return_value=_resp(
        SmellDelta(
            smell_type="god_class", severity="critical",
            description="too big", file_path="src/foo.py",
            entity_fqn="proj::module/src.foo",
        ),
    ))

    decision = await evaluate_smell_delta(
        task_id="t-1",
        task_workspace_stub_factory=lambda: stub,
    )

    assert decision.blocks is True
    assert len(decision.violations) == 1
    v = decision.violations[0]
    assert isinstance(v, SmellDeltaViolation)
    assert v.smell_type == "god_class"
    assert v.severity == "critical"


@pytest.mark.asyncio
async def test_high_smell_does_not_block_at_default_threshold() -> None:
    """Default threshold is ``critical`` — anything below is informational."""
    stub = AsyncMock()
    stub.enrich_task_diff = AsyncMock(return_value=_resp(
        SmellDelta(
            smell_type="long_method", severity="high",
            description="too long",
        ),
    ))

    decision = await evaluate_smell_delta(
        task_id="t-1",
        task_workspace_stub_factory=lambda: stub,
    )
    assert decision.blocks is False
    assert decision.violations == ()


@pytest.mark.asyncio
async def test_threshold_high_blocks_high_and_critical() -> None:
    """Lower threshold widens the block set — useful for stricter
    project policies."""
    stub = AsyncMock()
    stub.enrich_task_diff = AsyncMock(return_value=_resp(
        SmellDelta(smell_type="a", severity="medium"),
        SmellDelta(smell_type="b", severity="high"),
        SmellDelta(smell_type="c", severity="critical"),
    ))

    decision = await evaluate_smell_delta(
        task_id="t-1",
        task_workspace_stub_factory=lambda: stub,
        threshold="high",
    )
    types = sorted(v.smell_type for v in decision.violations)
    assert types == ["b", "c"]


@pytest.mark.asyncio
async def test_unknown_severity_never_blocks() -> None:
    """Defensive: garbage severity values rank as 0 so legacy data
    can't accidentally flip the gate to blocking."""
    stub = AsyncMock()
    stub.enrich_task_diff = AsyncMock(return_value=_resp(
        SmellDelta(smell_type="bogus", severity="extremely-doomed"),
    ))

    decision = await evaluate_smell_delta(
        task_id="t-1",
        task_workspace_stub_factory=lambda: stub,
    )
    assert decision.blocks is False


@pytest.mark.asyncio
async def test_fail_open_on_grpc_error() -> None:
    """Enrichment unreachable ⇒ empty decision.  Push proceeds —
    branch protection + operator confirmations are the next defenses."""
    stub = AsyncMock()
    stub.enrich_task_diff = AsyncMock(side_effect=grpclib.GRPCError(
        grpclib.const.Status.UNAVAILABLE, "enrichment down",
    ))

    decision = await evaluate_smell_delta(
        task_id="t-1",
        task_workspace_stub_factory=lambda: stub,
    )
    assert decision.blocks is False
    assert decision.violations == ()


@pytest.mark.asyncio
async def test_invalid_threshold_raises_value_error() -> None:
    """Caller bug — typo in threshold ⇒ ValueError, not silent
    fail-open.  Loud is better than silently never blocking."""
    with pytest.raises(ValueError, match="unknown threshold"):
        await evaluate_smell_delta(
            task_id="t-1",
            task_workspace_stub_factory=lambda: AsyncMock(),
            threshold="extreme",
        )


@pytest.mark.asyncio
async def test_empty_task_id_raises() -> None:
    with pytest.raises(ValueError, match="task_id is required"):
        await evaluate_smell_delta(task_id="")


def test_violation_error_carries_violations_tuple() -> None:
    """Servicer translation depends on the exception carrying the
    structured tuple — UI renders one row per smell."""
    violations = (
        SmellDeltaViolation(
            smell_type="god_class", severity="critical",
            description="x", file_path="a.py", entity_fqn="A",
        ),
    )
    with pytest.raises(SmellDeltaViolationError) as exc_info:
        raise SmellDeltaViolationError(violations)
    assert exc_info.value.violations == violations
    assert "god_class" in str(exc_info.value)


def test_decision_is_immutable_dataclass() -> None:
    """Frozen dataclass ⇒ caller can't mutate the violations list and
    accidentally reshape the gate's output behind another caller."""
    decision = SmellDeltaDecision(violations=())
    with pytest.raises((AttributeError, TypeError)):
        decision.violations = (  # type: ignore[misc]
            SmellDeltaViolation(
                smell_type="x", severity="critical", description="",
                file_path="", entity_fqn="",
            ),
        )


def test_format_smell_delta_error_round_trip() -> None:
    """Servicer's wire format is the api-gateway's contract.  Pin the
    gloss prefix + JSON suffix shape so a refactor that breaks the
    parser fails this test before reaching the integration suite."""
    from rag_service.servicer import _format_smell_delta_error

    msg = _format_smell_delta_error((
        SmellDeltaViolation(
            smell_type="god_class", severity="critical",
            description="too big", file_path="src/foo.py",
            entity_fqn="proj::module/src.foo",
        ),
    ))
    assert msg.startswith("push blocked by critical smells: ")
    suffix = msg.removeprefix("push blocked by critical smells: ")
    decoded = json.loads(suffix)
    assert isinstance(decoded, list)
    assert decoded[0]["smell_type"] == "god_class"
    assert decoded[0]["severity"] == "critical"
    assert decoded[0]["file_path"] == "src/foo.py"
