"""Tests for GraphServiceImpl.import_convention + import_knowledge (T12.2.c.0).

Pin the servicer-level contract:
  * Domain function called with parsed proto fields.
  * Audit fires with action="import" (not "create") + traceability
    payload (source_fqn + source exported_at + final_fqn + renamed flag).
  * APOC export trigger fires — imported entries land in near-realtime
    backup same as a regular create.
  * Response surfaces final_fqn + was_renamed + suffix_hash so the
    rag-service handler can drive binding refresh against the actual
    target FQN.
"""
from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_proto.ai_council.graph.v1 import (
    ImportConventionRequest,
    ImportKnowledgeRequest,
)
from graph_service.audit import NullAuditEmitter
from graph_service.servicer import GraphServiceImpl
from grpclib import GRPCError
from grpclib import Status as GRPCStatus


class _RecordingAudit:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def emit(  # noqa: PLR0913 — mirrors AuditEmitter protocol
        self, *,
        entity_type: str, entity_id: str, action: str,
        actor_id: str = "", project_id: str = "",
        payload_before: dict[str, Any] | None = None,
        payload_after: dict[str, Any] | None = None,
    ) -> None:
        self.calls.append({
            "entity_type": entity_type,
            "entity_id": entity_id,
            "action": action,
            "actor_id": actor_id,
            "project_id": project_id,
            "payload_after": payload_after,
        })


class _RecordingTrigger:
    def __init__(self) -> None:
        self.project_ids: list[str] = []

    async def trigger(self, *, project_id: str) -> None:
        self.project_ids.append(project_id)


def _build_servicer(
    *,
    audit: Any | None = None,
    trigger: _RecordingTrigger | None = None,
) -> GraphServiceImpl:
    repo = MagicMock()
    repo.upsert_node = AsyncMock()
    repo.query = AsyncMock(return_value=[])
    return GraphServiceImpl(
        repository=repo,
        audit=audit or NullAuditEmitter(),
        apoc_export_trigger=trigger,
    )


# ---------------------------------------------------------------------------
# import_convention RPC
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestImportConventionRpc:
    async def test_returns_final_fqn_and_renamed_flag(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        servicer = _build_servicer()

        async def fake_import(*args: Any, **kwargs: Any) -> dict[str, Any]:
            return {
                "final_fqn": "tgt::convention/x-imported-deadbeef",
                "was_renamed": True,
                "suffix_hash": "deadbeef",
            }

        monkeypatch.setattr(
            "graph_service.convention_rpcs.conventions.import_convention", fake_import,
        )
        resp = await servicer.import_convention(ImportConventionRequest(
            project_id="tgt",
            target_fqn="tgt::convention/x",
            source_fqn="src::convention/x",
            exported_at="2026-04-20T12:00:00Z",
            name="x",
            description="d",
            severity="must",
            category="architecture",
            author_ids=json.dumps(["uid-1"]),
        ))
        assert resp.final_fqn == "tgt::convention/x-imported-deadbeef"
        assert resp.was_renamed is True
        assert resp.suffix_hash == "deadbeef"

    async def test_audit_action_is_import_not_create(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        audit = _RecordingAudit()
        servicer = _build_servicer(audit=audit)

        async def fake_import(*args: Any, **kwargs: Any) -> dict[str, Any]:
            return {
                "final_fqn": "tgt::convention/x",
                "was_renamed": False,
                "suffix_hash": "",
            }

        monkeypatch.setattr(
            "graph_service.convention_rpcs.conventions.import_convention", fake_import,
        )
        await servicer.import_convention(ImportConventionRequest(
            project_id="tgt",
            target_fqn="tgt::convention/x",
            source_fqn="src::convention/x",
            exported_at="2026-04-20T12:00:00Z",
            name="x", description="", severity="must",
            author_ids=json.dumps(["uid-1"]),
        ))
        assert len(audit.calls) == 1
        call = audit.calls[0]
        assert call["action"] == "import"
        assert call["entity_type"] == "convention"
        assert call["entity_id"] == "tgt::convention/x"
        # Traceability payload — source identity + outcome flags.
        payload = call["payload_after"]
        assert payload["source_fqn"] == "src::convention/x"
        assert payload["source_exported_at"] == "2026-04-20T12:00:00Z"
        assert payload["final_fqn"] == "tgt::convention/x"
        assert payload["was_renamed"] is False

    async def test_apoc_export_trigger_fires(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        trigger = _RecordingTrigger()
        servicer = _build_servicer(trigger=trigger)

        async def fake_import(*args: Any, **kwargs: Any) -> dict[str, Any]:
            return {
                "final_fqn": "tgt::convention/x",
                "was_renamed": False,
                "suffix_hash": "",
            }

        monkeypatch.setattr(
            "graph_service.convention_rpcs.conventions.import_convention", fake_import,
        )
        await servicer.import_convention(ImportConventionRequest(
            project_id="tgt",
            target_fqn="tgt::convention/x",
            source_fqn="src::convention/x",
            exported_at="2026-04-20T12:00:00Z",
            name="x", description="", severity="must",
        ))
        assert trigger.project_ids == ["tgt"]

    async def test_binding_conditions_parsed_from_json(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        captured: dict[str, Any] = {}

        async def fake_import(*args: Any, **kwargs: Any) -> dict[str, Any]:
            captured.update(kwargs)
            return {
                "final_fqn": "tgt::convention/x",
                "was_renamed": False,
                "suffix_hash": "",
            }

        monkeypatch.setattr(
            "graph_service.convention_rpcs.conventions.import_convention", fake_import,
        )
        servicer = _build_servicer()
        bc = {"operator": "AND", "conditions": []}
        await servicer.import_convention(ImportConventionRequest(
            project_id="tgt",
            target_fqn="tgt::convention/x",
            source_fqn="src::convention/x",
            exported_at="2026-04-20T12:00:00Z",
            name="x", description="", severity="must",
            binding_conditions=json.dumps(bc),
        ))
        assert captured["binding_conditions"] == bc


# ---------------------------------------------------------------------------
# import_knowledge RPC
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestImportKnowledgeRpc:
    async def test_returns_final_fqn(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        async def fake_import(*args: Any, **kwargs: Any) -> dict[str, Any]:
            return {
                "final_fqn": "tgt::knowledge/note/x",
                "was_renamed": False,
                "suffix_hash": "",
            }

        monkeypatch.setattr(
            "graph_service.domain.knowledge.imports.import_knowledge", fake_import,
        )
        servicer = _build_servicer()
        resp = await servicer.import_knowledge(ImportKnowledgeRequest(
            project_id="tgt",
            target_fqn="tgt::knowledge/note/x",
            source_fqn="src::knowledge/note/x",
            exported_at="2026-04-20T12:00:00Z",
            entry_type="note",
            title="x",
            content="hello",
        ))
        assert resp.final_fqn == "tgt::knowledge/note/x"

    async def test_audit_includes_source_identity(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        audit = _RecordingAudit()
        servicer = _build_servicer(audit=audit)

        async def fake_import(*args: Any, **kwargs: Any) -> dict[str, Any]:
            return {
                "final_fqn": "tgt::knowledge/note/x-imported-cafef00d",
                "was_renamed": True,
                "suffix_hash": "cafef00d",
            }

        monkeypatch.setattr(
            "graph_service.domain.knowledge.imports.import_knowledge", fake_import,
        )
        await servicer.import_knowledge(ImportKnowledgeRequest(
            project_id="tgt",
            target_fqn="tgt::knowledge/note/x",
            source_fqn="src::knowledge/note/x",
            exported_at="2026-04-20T12:00:00Z",
            entry_type="note", title="x", content="",
        ))
        assert len(audit.calls) == 1
        call = audit.calls[0]
        assert call["action"] == "import"
        assert call["payload_after"]["source_fqn"] == "src::knowledge/note/x"
        assert call["payload_after"]["was_renamed"] is True
        assert call["payload_after"]["suffix_hash"] == "cafef00d"

    async def test_deleted_at_passed_through(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        captured: dict[str, Any] = {}

        async def fake_import(*args: Any, **kwargs: Any) -> dict[str, Any]:
            captured.update(kwargs)
            return {
                "final_fqn": "tgt::knowledge/note/x",
                "was_renamed": False,
                "suffix_hash": "",
            }

        monkeypatch.setattr(
            "graph_service.domain.knowledge.imports.import_knowledge", fake_import,
        )
        servicer = _build_servicer()
        await servicer.import_knowledge(ImportKnowledgeRequest(
            project_id="tgt",
            target_fqn="tgt::knowledge/note/x",
            source_fqn="src::knowledge/note/x",
            exported_at="2026-04-20T12:00:00Z",
            entry_type="note", title="x", content="",
            carried_state={"deleted_at": "2026-04-21T10:00:00Z"},
        ))
        assert captured["carried_state"] == {
            "deleted_at": "2026-04-21T10:00:00Z",
        }

    async def test_absent_state_reaches_the_domain_as_an_empty_map(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A bundle that says nothing about standing says it with an empty map.

        The distinction the domain needs is "this state is not set", and an empty
        map is how the whole axis says it — one rule instead of one sentinel per
        property.
        """
        captured: dict[str, Any] = {}

        async def fake_import(*args: Any, **kwargs: Any) -> dict[str, Any]:
            captured.update(kwargs)
            return {
                "final_fqn": "tgt::knowledge/note/x",
                "was_renamed": False,
                "suffix_hash": "",
            }

        monkeypatch.setattr(
            "graph_service.domain.knowledge.imports.import_knowledge", fake_import,
        )
        servicer = _build_servicer()
        await servicer.import_knowledge(ImportKnowledgeRequest(
            project_id="tgt",
            target_fqn="tgt::knowledge/note/x",
            source_fqn="src::knowledge/note/x",
            exported_at="2026-04-20T12:00:00Z",
            entry_type="note", title="x", content="",
            # carried_state omitted → proto default {}
        ))
        assert captured["carried_state"] == {}
        assert captured["branches"] == []


@pytest.mark.asyncio
class TestUndeclaredCarriedStateIsACallerFault:
    """An unrecognised `carried_state` key is something the caller can fix.

    The domain refuses it rather than dropping it silently — dropping would be
    the same field-loss defect one level down. But a refusal that reaches the
    generic 500 branch tells the caller nothing and reads as "the server is
    broken", which invites a retry of a request that can never succeed.
    """

    async def test_convention_import_refuses_with_invalid_argument(self) -> None:
        servicer = _build_servicer()
        with pytest.raises(GRPCError) as excinfo:
            await servicer.import_convention(ImportConventionRequest(
                project_id="tgt",
                target_fqn="tgt::convention/x",
                source_fqn="src::convention/x",
                exported_at="2026-04-20T12:00:00Z",
                name="x", description="", severity="must",
                category="architecture", scope="project",
                carried_state={"retird_by": "typo"},
            ))
        assert excinfo.value.status == GRPCStatus.INVALID_ARGUMENT
        # The message names the key, so the caller can act without guessing.
        assert "retird_by" in str(excinfo.value.message)

    async def test_knowledge_import_refuses_with_invalid_argument(self) -> None:
        servicer = _build_servicer()
        with pytest.raises(GRPCError) as excinfo:
            await servicer.import_knowledge(ImportKnowledgeRequest(
                project_id="tgt",
                target_fqn="tgt::knowledge/note/x",
                source_fqn="src::knowledge/note/x",
                exported_at="2026-04-20T12:00:00Z",
                entry_type="note", title="x", content="",
                carried_state={"provisonal_until": "2026-03-01T00:00:00Z"},
            ))
        assert excinfo.value.status == GRPCStatus.INVALID_ARGUMENT
        assert "provisonal_until" in str(excinfo.value.message)
