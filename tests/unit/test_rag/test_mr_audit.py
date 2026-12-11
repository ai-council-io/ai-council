"""Tests for ``record_mr_audit`` (T8.4).

Mirror of ``test_push_audit.py`` for the workspace «Create MR» click.
Best-effort writer over state-service ``RecordAudit``; failures are
swallowed so a state-service outage cannot block MR creation.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import cast

import pytest
from ai_council_proto.ai_council.state.v1 import (
    RecordAuditRequest,
    RecordAuditResponse,
)
from rag_service.mr_audit import (
    ENTITY_TYPE,
    StateStubFactory,
    record_mr_audit,
)


@dataclass
class _Captured:
    last_request: RecordAuditRequest | None = None


class _StubStub:
    def __init__(self, *, raises: BaseException | None = None) -> None:
        self._raises = raises
        self.captured = _Captured()

    async def record_audit(self, request: RecordAuditRequest) -> RecordAuditResponse:
        self.captured.last_request = request
        if self._raises is not None:
            raise self._raises
        return RecordAuditResponse()


def _factory(stub: _StubStub) -> StateStubFactory:
    return cast(StateStubFactory, lambda: stub)


@pytest.mark.asyncio
async def test_emits_one_audit_row_with_canonical_envelope() -> None:
    stub = _StubStub()
    await record_mr_audit(
        user_id="u-1",
        project_id="p-1",
        task_id="t-1",
        action="created",
        payload_extra={
            "provider_mr_id": "42",
            "web_url": "https://gitlab.example.com/acme/alpha/-/merge_requests/42",
            "title": "feat: foo",
            "target_branch": "main",
        },
        state_stub_factory=_factory(stub),
    )
    req = stub.captured.last_request
    assert req is not None
    assert len(req.entries) == 1
    entry = req.entries[0]
    assert entry.entity_type == ENTITY_TYPE == "workspace.mr"
    assert entry.entity_id == "t-1"
    assert entry.action == "created"
    assert entry.actor_id == "u-1"
    assert entry.project_id == "p-1"
    assert entry.payload_before_json == ""
    payload = json.loads(entry.payload_after_json)
    assert payload["action"] == "created"
    assert payload["provider_mr_id"] == "42"
    assert payload["title"] == "feat: foo"


@pytest.mark.asyncio
async def test_state_failure_swallowed_silently() -> None:
    """Best-effort: state-service outage MUST NOT block MR creation."""
    stub = _StubStub(raises=RuntimeError("state offline"))
    # Must not raise.
    await record_mr_audit(
        user_id="u-1",
        project_id="p-1",
        task_id="t-1",
        action="created",
        payload_extra=None,
        state_stub_factory=_factory(stub),
    )


@pytest.mark.asyncio
async def test_payload_extra_none_yields_action_only_payload() -> None:
    stub = _StubStub()
    await record_mr_audit(
        user_id="u-1",
        project_id="p-1",
        task_id="t-1",
        action="created",
        payload_extra=None,
        state_stub_factory=_factory(stub),
    )
    req = stub.captured.last_request
    assert req is not None
    payload = json.loads(req.entries[0].payload_after_json)
    assert payload == {"action": "created"}


@pytest.mark.asyncio
async def test_reserved_action_key_takes_priority_over_extra() -> None:
    """Defensive: a caller bug that shadows the structural ``action``
    key must NOT overwrite the canonical value."""
    stub = _StubStub()
    await record_mr_audit(
        user_id="u-1",
        project_id="p-1",
        task_id="t-1",
        action="created",
        payload_extra={"action": "tampered"},
        state_stub_factory=_factory(stub),
    )
    req = stub.captured.last_request
    assert req is not None
    payload = json.loads(req.entries[0].payload_after_json)
    assert payload["action"] == "created"
