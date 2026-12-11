"""Tests for ``record_push_audit`` (T8.3.4.c.1, ADR-023 / ADR-024).

The audit writer is best-effort: state-service outages must NEVER
block the push flow.  Tests pin:

* the AuditEntry shape (entity_type, entity_id, action, actor_id,
  project_id, payload_after_json, at);
* the canonical action vocabulary (``"pushed"`` / ``"policy_blocked"``
  / ``"confirmations_missing"`` / ``"dispatch_failed"``);
* JSON payload determinism (sort_keys=True so byte-identical inputs
  produce byte-identical rows — useful for DR drills);
* failure swallowing (state-service raise → logger.warning → return
  None, no exception bubbles up);
* payload_extra merging with reserved-key priority.
"""
from __future__ import annotations

import json
from typing import cast

import pytest
from ai_council_proto.ai_council.state.v1 import (
    RecordAuditRequest,
    RecordAuditResponse,
)
from rag_service.push_audit import (
    ENTITY_TYPE,
    StateStubFactory,
    record_push_audit,
)


class _StubStub:
    """Minimal stand-in for ``StateServiceStub.record_audit``."""

    def __init__(self, *, raises: BaseException | None = None) -> None:
        self._raises = raises
        self.last_request: RecordAuditRequest | None = None

    async def record_audit(
        self, request: RecordAuditRequest,
    ) -> RecordAuditResponse:
        self.last_request = request
        if self._raises is not None:
            raise self._raises
        return RecordAuditResponse(recorded=len(request.entries))


def _factory(stub: _StubStub) -> StateStubFactory:
    return cast(StateStubFactory, lambda: stub)


# ---------------------------------------------------------------------------
# AuditEntry shape — happy path
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_emits_audit_entry_with_correct_structural_fields() -> None:
    """Structural fields (entity_type / entity_id / action / actor_id /
    project_id / payload_before / at) match the writer's contract."""
    stub = _StubStub()

    await record_push_audit(
        user_id="u-1", project_id="proj-x", task_id="task-abc",
        branch="main", force_push=False, action="pushed",
        state_stub_factory=_factory(stub),
    )

    assert stub.last_request is not None
    assert len(stub.last_request.entries) == 1
    entry = stub.last_request.entries[0]
    assert entry.entity_type == ENTITY_TYPE  # "workspace.push"
    assert entry.entity_id == "task-abc"
    assert entry.action == "pushed"
    assert entry.actor_id == "u-1"
    assert entry.project_id == "proj-x"
    assert entry.payload_before_json == ""  # pushes have no before-state
    # at is set to wall-clock seconds — non-zero.
    assert entry.at.seconds > 0


@pytest.mark.asyncio
async def test_payload_after_carries_branch_and_force_push() -> None:
    stub = _StubStub()

    await record_push_audit(
        user_id="u-1", project_id="proj-x", task_id="task-abc",
        branch="release/2026.04", force_push=True, action="pushed",
        state_stub_factory=_factory(stub),
    )

    assert stub.last_request is not None
    payload = json.loads(stub.last_request.entries[0].payload_after_json)
    assert payload["branch"] == "release/2026.04"
    assert payload["force_push"] is True
    assert payload["action"] == "pushed"


@pytest.mark.asyncio
async def test_payload_extra_merged_into_payload_after() -> None:
    """Caller-supplied ``payload_extra`` (decision reasons / error
    text / etc.) merges into the JSON payload — that's how the
    T8.3.4.c.2 glue ships policy context per action."""
    stub = _StubStub()

    await record_push_audit(
        user_id="u-1", project_id="proj-x", task_id="task-abc",
        branch="main", force_push=False, action="policy_blocked",
        payload_extra={
            "blocks": ["force_push_disallowed"],
            "requires_confirmation": ["protected_branch"],
            "confirmed_reasons": [],
        },
        state_stub_factory=_factory(stub),
    )

    assert stub.last_request is not None
    payload = json.loads(stub.last_request.entries[0].payload_after_json)
    assert payload["blocks"] == ["force_push_disallowed"]
    assert payload["requires_confirmation"] == ["protected_branch"]
    assert payload["confirmed_reasons"] == []


@pytest.mark.asyncio
async def test_payload_extra_cannot_overwrite_reserved_keys() -> None:
    """A buggy caller that puts ``"branch"`` or ``"action"`` into
    ``payload_extra`` MUST NOT shadow the structural fields the
    writer set.  Defence against accidental data corruption."""
    stub = _StubStub()

    await record_push_audit(
        user_id="u-1", project_id="proj-x", task_id="task-abc",
        branch="main", force_push=False, action="pushed",
        payload_extra={
            "branch": "ATTACKER_BRANCH",   # ignored
            "action": "ATTACKER_ACTION",   # ignored
            "force_push": "STRING_NOT_BOOL",  # ignored
            "extra_data": "kept",          # kept (not reserved)
        },
        state_stub_factory=_factory(stub),
    )

    assert stub.last_request is not None
    payload = json.loads(stub.last_request.entries[0].payload_after_json)
    assert payload["branch"] == "main"
    assert payload["action"] == "pushed"
    assert payload["force_push"] is False
    assert payload["extra_data"] == "kept"


# ---------------------------------------------------------------------------
# Action vocabulary — all four canonical values
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "action",
    ["pushed", "policy_blocked", "confirmations_missing", "dispatch_failed"],
)
async def test_action_vocabulary_round_trips(action: str) -> None:
    """Every canonical action lands in the audit entry verbatim.
    Pinned so a future writer can't silently swap action codes
    (would invalidate ops dashboards / DR runbooks that key off them)."""
    stub = _StubStub()

    await record_push_audit(
        user_id="u-1", project_id="proj-x", task_id="task-abc",
        branch="main", force_push=False,
        action=action,  # type: ignore[arg-type] — Literal narrowing in test
        state_stub_factory=_factory(stub),
    )

    assert stub.last_request is not None
    assert stub.last_request.entries[0].action == action
    payload = json.loads(stub.last_request.entries[0].payload_after_json)
    assert payload["action"] == action


# ---------------------------------------------------------------------------
# Determinism — sort_keys=True for diffable rows
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_payload_json_is_deterministic_across_calls() -> None:
    """Two byte-identical input sets MUST produce byte-identical
    payload JSON.  Critical for DR drills: a replay should produce
    identical audit_log bytes."""
    stub_a = _StubStub()
    stub_b = _StubStub()

    extra = {
        "blocks": ["force_push_disallowed"],
        "requires_confirmation": ["protected_branch"],
        "confirmed_reasons": [],
    }
    for stub in (stub_a, stub_b):
        await record_push_audit(
            user_id="u-1", project_id="proj-x", task_id="task-abc",
            branch="main", force_push=False, action="policy_blocked",
            payload_extra=extra,
            state_stub_factory=_factory(stub),
        )

    assert stub_a.last_request is not None
    assert stub_b.last_request is not None
    assert (
        stub_a.last_request.entries[0].payload_after_json
        == stub_b.last_request.entries[0].payload_after_json
    )


# ---------------------------------------------------------------------------
# Best-effort — failures are silently swallowed
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_state_service_failure_is_swallowed_no_exception_bubbles() -> None:
    """state-service blip MUST NOT block the push flow.  The writer
    catches everything and returns None.  The push glue never branches
    on whether the audit succeeded."""
    from grpclib import GRPCError, Status

    stub = _StubStub(raises=GRPCError(Status.UNAVAILABLE, "state down"))

    # Must NOT raise — return None silently.
    result = await record_push_audit(
        user_id="u-1", project_id="proj-x", task_id="task-abc",
        branch="main", force_push=False, action="pushed",
        state_stub_factory=_factory(stub),
    )
    assert result is None


@pytest.mark.asyncio
async def test_generic_exception_also_swallowed() -> None:
    """RuntimeError / ConnectionError / asyncio internals — anything
    that isn't a GRPCError still gets swallowed.  Audit subsystem is
    the consumer's nice-to-have, never a hard dependency."""
    stub = _StubStub(raises=RuntimeError("kaboom"))

    result = await record_push_audit(
        user_id="u-1", project_id="proj-x", task_id="task-abc",
        branch="main", force_push=False, action="pushed",
        state_stub_factory=_factory(stub),
    )
    assert result is None


@pytest.mark.asyncio
async def test_default_factory_used_when_none_supplied() -> None:
    """When no ``state_stub_factory`` is injected, the writer
    constructs a one-shot channel via
    :func:`_default_state_stub_factory`.  We can't easily invoke
    against a real state-service in a unit test, but we can verify
    the import wiring works end-to-end (the call would attempt a
    real connect; on failure we expect the swallow path).

    Test smokes the default code path by passing no factory and
    expecting silent return — the connect itself fails (no real
    state-service in unit test), exception swallowed.
    """
    # No factory passed → default fires → connect fails → swallowed.
    result = await record_push_audit(
        user_id="u-1", project_id="proj-x", task_id="task-abc",
        branch="main", force_push=False, action="pushed",
    )
    assert result is None
