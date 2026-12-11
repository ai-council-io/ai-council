"""Unit tests for the RecordAudit servicer handler (ADR-023, P0.1)."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock

import grpclib
import pytest
from ai_council_proto.ai_council.common.v1 import Timestamp
from ai_council_proto.ai_council.state.v1 import (
    AuditEntry,
    RecordAuditRequest,
)
from state_service.servicer import StateServiceImpl
from state_service.user_rpcs import _parse_payload


class TestParsePayload:
    def test_empty_returns_none(self) -> None:
        assert _parse_payload("") is None

    def test_valid_dict(self) -> None:
        assert _parse_payload('{"a": 1}') == {"a": 1}

    def test_non_dict_wrapped(self) -> None:
        assert _parse_payload('[1, 2]') == {"value": [1, 2]}
        assert _parse_payload('"str"') == {"value": "str"}

    def test_invalid_json_raises(self) -> None:
        with pytest.raises(grpclib.GRPCError) as exc_info:
            _parse_payload("not json {")
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT


@pytest.fixture
def repo_mock() -> MagicMock:
    repo = MagicMock()
    repo.record_audit_entries = AsyncMock(side_effect=lambda rows: len(rows))
    return repo


@pytest.fixture
def servicer(repo_mock: MagicMock) -> StateServiceImpl:
    return StateServiceImpl(repo_mock)


@pytest.mark.asyncio
class TestRecordAudit:
    async def test_records_minimal_entry(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        req = RecordAuditRequest(entries=[AuditEntry(
            entity_type="convention",
            entity_id="proj-1::convention/foo",
            action="create",
        )])
        resp = await servicer.record_audit(req)
        assert resp.recorded == 1
        rows: list[dict[str, Any]] = repo_mock.record_audit_entries.call_args[0][0]
        assert rows[0]["entity_type"] == "convention"
        assert rows[0]["payload_before"] is None
        assert rows[0]["payload_after"] is None
        assert rows[0]["actor_id"] is None
        assert "at" not in rows[0]

    async def test_records_full_entry(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        req = RecordAuditRequest(entries=[AuditEntry(
            entity_type="knowledge",
            entity_id="proj-1::knowledge/decision/use-adr",
            action="update",
            actor_id="user-42",
            project_id="proj-1",
            payload_before_json='{"title": "old"}',
            payload_after_json='{"title": "new"}',
            at=Timestamp(seconds=1_700_000_000),
        )])
        resp = await servicer.record_audit(req)
        assert resp.recorded == 1
        rows = repo_mock.record_audit_entries.call_args[0][0]
        row = rows[0]
        assert row["actor_id"] == "user-42"
        assert row["project_id"] == "proj-1"
        assert row["payload_before"] == {"title": "old"}
        assert row["payload_after"] == {"title": "new"}
        assert row["at"] is not None

    async def test_batch(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        req = RecordAuditRequest(entries=[
            AuditEntry(entity_type="convention", entity_id="a", action="create"),
            AuditEntry(entity_type="knowledge", entity_id="b", action="delete"),
        ])
        resp = await servicer.record_audit(req)
        assert resp.recorded == 2
        rows = repo_mock.record_audit_entries.call_args[0][0]
        assert [r["action"] for r in rows] == ["create", "delete"]

    async def test_missing_required_raises(
        self, servicer: StateServiceImpl,
    ) -> None:
        req = RecordAuditRequest(entries=[AuditEntry(
            entity_type="",
            entity_id="x",
            action="create",
        )])
        with pytest.raises(grpclib.GRPCError) as exc:
            await servicer.record_audit(req)
        assert exc.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_empty_batch(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        resp = await servicer.record_audit(RecordAuditRequest(entries=[]))
        assert resp.recorded == 0
        # Repository still called, but with empty list
        repo_mock.record_audit_entries.assert_awaited_once()
