"""Unit tests for the audit emitter and servicer integration (ADR-023, P0.1)."""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_proto.ai_council.common.v1 import Fqn
from ai_council_proto.ai_council.graph.v1 import (
    ClearDraftsRequest,
    CreateConventionRequest,
    CreateKnowledgeRequest,
    DeleteConventionRequest,
    MergeKnowledgeRequest,
    ProjectEntityRequest,
    SeedDefaultConventionsRequest,
    UpdateConventionRequest,
    UpdateKnowledgeRequest,
)
from ai_council_shared.default_conventions import DEFAULT_CONVENTION_MARKER
from graph_service.audit import NullAuditEmitter, _encode_payload, emit_retirements
from graph_service.domain import conventions as conventions_domain
from graph_service.servicer import GraphServiceImpl


class RecordingEmitter:
    """Test double that captures every emission."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def emit(
        self, *, entity_type: str, entity_id: str, action: str,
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
            "payload_before": payload_before,
            "payload_after": payload_after,
        })


class TestEncodePayload:
    def test_none_returns_empty(self) -> None:
        assert _encode_payload(None) == ""

    def test_dict_is_sorted_json(self) -> None:
        encoded = _encode_payload({"b": 1, "a": 2})
        assert json.loads(encoded) == {"a": 2, "b": 1}
        assert encoded.index('"a"') < encoded.index('"b"')

    def test_non_serialisable_falls_back(self) -> None:
        class Unserialisable:
            def __repr__(self) -> str:
                return "<weird>"

        encoded = _encode_payload({"x": Unserialisable()})
        # default=str should handle it
        assert "weird" in encoded


class TestNullEmitter:
    @pytest.mark.asyncio
    async def test_noop(self) -> None:
        await NullAuditEmitter().emit(
            entity_type="convention",
            entity_id="x",
            action="create",
        )


@pytest.mark.asyncio
class TestEmitRetirements:
    """Seeding is bootstrap and unaudited; retirement mutates a node a human
    authored, so ADR-023 durability applies to it."""

    async def test_one_entry_per_switched_off_convention(self) -> None:
        rec = RecordingEmitter()
        await emit_retirements(rec, "proj-1", [
            {
                "fqn": "proj-1::convention/old",
                "name": "Old rule",
                "superseded_by_fqn": "proj-1::convention/new",
            },
        ])

        assert len(rec.calls) == 1
        call = rec.calls[0]
        assert call["entity_type"] == "convention"
        assert call["entity_id"] == "proj-1::convention/old"
        assert call["action"] == "retire"
        assert call["project_id"] == "proj-1"
        assert call["payload_before"] == {"enabled": True}
        assert call["payload_after"] == {
            "enabled": False,
            "retired_by": DEFAULT_CONVENTION_MARKER,
            "superseded_by_fqn": "proj-1::convention/new",
        }

    async def test_nothing_switched_off_emits_nothing(self) -> None:
        rec = RecordingEmitter()
        await emit_retirements(rec, "proj-1", [])
        assert rec.calls == []


@pytest.fixture
def audit() -> RecordingEmitter:
    return RecordingEmitter()


def _build_servicer(
    audit: RecordingEmitter,
    *,
    existing: dict[str, Any] | None = None,
) -> tuple[GraphServiceImpl, MagicMock]:
    """Build a servicer with mocked domain calls.

    The monkeypatched domain functions are applied via module-level patching
    in each test. Here we only produce the fixture scaffolding.
    """
    repo = MagicMock()
    repo.upsert_node = AsyncMock()
    repo.query = AsyncMock(return_value=[existing] if existing else [])
    servicer = GraphServiceImpl(repository=repo, audit=audit)
    return servicer, repo


@pytest.mark.asyncio
class TestSeedRpcAuditEmissions:
    async def test_seeding_alone_stays_unaudited(
        self, audit: RecordingEmitter, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # Creating the defaults is a system bootstrap on every startup — auditing
        # it would bury real mutations under noise.
        servicer, _ = _build_servicer(audit)

        async def fake_seed(*args: Any, **kwargs: Any) -> dict[str, Any]:
            return {
                "created": 1, "updated": [], "skipped": 9, "user_edited": 0,
                "total": 10, "retired": [],
            }

        monkeypatch.setattr(conventions_domain, "seed_default_conventions", fake_seed)
        await servicer.seed_default_conventions(
            SeedDefaultConventionsRequest(project_id="proj-1"),
        )
        assert audit.calls == []

    async def test_retirement_is_audited(
        self, audit: RecordingEmitter, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        servicer, _ = _build_servicer(audit)

        async def fake_seed(*args: Any, **kwargs: Any) -> dict[str, Any]:
            return {
                "created": 1, "updated": [], "skipped": 9, "user_edited": 0,
                "total": 10,
                "retired": [{
                    "fqn": "proj-1::convention/old",
                    "name": "Old rule",
                    "superseded_by_fqn": "proj-1::convention/new",
                }],
            }

        monkeypatch.setattr(conventions_domain, "seed_default_conventions", fake_seed)
        await servicer.seed_default_conventions(
            SeedDefaultConventionsRequest(project_id="proj-1"),
        )

        assert [c["action"] for c in audit.calls] == ["retire"]
        assert audit.calls[0]["entity_id"] == "proj-1::convention/old"

    async def test_text_refresh_of_an_existing_default_is_audited(
        self, audit: RecordingEmitter, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Creating a default is bootstrap and stays silent, but REWRITING the
        text of a convention operators have been reading is a real mutation —
        without an audit entry the rule would appear to change wording by itself.
        """
        servicer, _ = _build_servicer(audit)

        async def fake_seed(*args: Any, **kwargs: Any) -> dict[str, Any]:
            return {
                "created": 0,
                "updated": [
                    {"fqn": "proj-1::convention/thin-gateway", "name": "Thin gateway"},
                ],
                "skipped": 9, "user_edited": 0, "total": 10, "retired": [],
            }

        monkeypatch.setattr(conventions_domain, "seed_default_conventions", fake_seed)
        await servicer.seed_default_conventions(
            SeedDefaultConventionsRequest(project_id="proj-1"),
        )

        assert [c["action"] for c in audit.calls] == ["seed_update"]
        assert audit.calls[0]["entity_id"] == "proj-1::convention/thin-gateway"


@pytest.mark.asyncio
class TestConventionAuditEmissions:
    async def test_create_emits_after(
        self, audit: RecordingEmitter, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        servicer, _ = _build_servicer(audit)
        created = {
            "fqn": "proj-1::convention/no-gateway",
            "name": "No gateway", "severity": "must",
        }

        async def fake_create(*args: Any, **kwargs: Any) -> dict[str, Any]:
            return created

        monkeypatch.setattr("graph_service.convention_rpcs.conventions.create_convention", fake_create)

        req = CreateConventionRequest(
            project_id="proj-1",
            name="No gateway",
            description="Avoid smart gateway",
            severity="must",
            author_ids=json.dumps(["user-42"]),
        )
        await servicer.create_convention(req)

        assert len(audit.calls) == 1
        call = audit.calls[0]
        assert call["entity_type"] == "convention"
        assert call["action"] == "create"
        assert call["actor_id"] == "user-42"
        assert call["project_id"] == "proj-1"
        assert call["payload_after"] == created
        assert call["payload_before"] is None

    async def test_create_with_error_does_not_emit(
        self, audit: RecordingEmitter, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        servicer, _ = _build_servicer(audit)

        async def fake_create(*args: Any, **kwargs: Any) -> dict[str, Any]:
            return {"error": "boom", "fqn": "x"}

        monkeypatch.setattr("graph_service.convention_rpcs.conventions.create_convention", fake_create)
        await servicer.create_convention(
            CreateConventionRequest(project_id="p", name="x", description="d"),
        )
        assert audit.calls == []

    async def test_update_emits_before_and_after(
        self, audit: RecordingEmitter, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        servicer, _ = _build_servicer(audit)
        before = {"fqn": "proj-1::convention/x", "severity": "should"}
        after = {"fqn": "proj-1::convention/x", "severity": "must"}

        async def fake_get(*a: Any, **kw: Any) -> dict[str, Any]:
            return before

        async def fake_update(*a: Any, **kw: Any) -> dict[str, Any]:
            return after

        monkeypatch.setattr("graph_service.convention_rpcs.conventions.get_convention", fake_get)
        monkeypatch.setattr("graph_service.convention_rpcs.conventions.update_convention", fake_update)

        req = UpdateConventionRequest(
            project_id="proj-1",
            fqn="proj-1::convention/x",
            severity="must",
            author_ids=json.dumps(["user-1"]),
        )
        await servicer.update_convention(req)

        assert len(audit.calls) == 1
        call = audit.calls[0]
        assert call["action"] == "update"
        assert call["payload_before"] == before
        assert call["payload_after"] == after
        assert call["actor_id"] == "user-1"

    async def test_delete_emits_with_before(
        self, audit: RecordingEmitter, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        servicer, _ = _build_servicer(audit)
        before = {"fqn": "proj-1::convention/z", "severity": "note"}

        async def fake_get(*a: Any, **kw: Any) -> dict[str, Any]:
            return before

        async def fake_delete(*a: Any, **kw: Any) -> dict[str, Any]:
            return {"fqn": "proj-1::convention/z", "deleted": True}

        monkeypatch.setattr("graph_service.convention_rpcs.conventions.get_convention", fake_get)
        monkeypatch.setattr("graph_service.convention_rpcs.conventions.delete_convention", fake_delete)

        req = DeleteConventionRequest(
            project_id="proj-1",
            fqn="proj-1::convention/z",
            caller_user_id="user-9",
        )
        await servicer.delete_convention(req)

        assert len(audit.calls) == 1
        call = audit.calls[0]
        assert call["action"] == "delete"
        assert call["payload_before"] == before
        assert call["payload_after"] is None

    async def test_delete_failure_does_not_emit(
        self, audit: RecordingEmitter, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        servicer, _ = _build_servicer(audit)

        async def fake_get(*a: Any, **kw: Any) -> dict[str, Any]:
            return {"error": "not found"}

        async def fake_delete(*a: Any, **kw: Any) -> dict[str, Any]:
            return {"fqn": "x", "deleted": False}

        monkeypatch.setattr("graph_service.convention_rpcs.conventions.get_convention", fake_get)
        monkeypatch.setattr("graph_service.convention_rpcs.conventions.delete_convention", fake_delete)

        await servicer.delete_convention(
            DeleteConventionRequest(project_id="p", fqn="x"),
        )
        assert audit.calls == []

    async def test_approve_emits(
        self, audit: RecordingEmitter, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        servicer, _ = _build_servicer(audit)

        async def fake_approve(*a: Any, **kw: Any) -> dict[str, Any]:
            return {"fqn": "proj/c", "approved": True, "name": "ok"}

        monkeypatch.setattr("graph_service.convention_rpcs.conventions.approve_convention", fake_approve)

        await servicer.approve_convention(
            ProjectEntityRequest(project_id="proj", fqn="proj/c", caller_user_id="u1"),
        )
        assert len(audit.calls) == 1
        assert audit.calls[0]["action"] == "approve"


@pytest.mark.asyncio
class TestKnowledgeAuditEmissions:
    async def test_create_emits(
        self, audit: RecordingEmitter, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        servicer, _ = _build_servicer(audit)
        created = {"fqn": "proj/knowledge/note/x", "title": "x"}

        async def fake_create(*a: Any, **kw: Any) -> dict[str, Any]:
            return created

        monkeypatch.setattr("graph_service.domain.knowledge.entries.create_knowledge", fake_create)

        req = CreateKnowledgeRequest(
            project_id="proj", type="note", title="x", content="c",
            author_ids=json.dumps(["u1"]),
        )
        await servicer.create_knowledge(req)
        assert len(audit.calls) == 1
        assert audit.calls[0]["entity_type"] == "knowledge"
        assert audit.calls[0]["payload_after"] == created

    async def test_update_emits(
        self, audit: RecordingEmitter, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        servicer, _ = _build_servicer(audit)
        before = {"fqn": "k/x", "title": "old"}
        after = {"fqn": "k/x", "title": "new", "updated": True}

        async def fake_get(*a: Any, **kw: Any) -> dict[str, Any]:
            return before

        async def fake_update(*a: Any, **kw: Any) -> dict[str, Any]:
            return after

        monkeypatch.setattr("graph_service.domain.knowledge.reads.get_knowledge", fake_get)
        monkeypatch.setattr("graph_service.domain.knowledge.entries.update_knowledge", fake_update)

        await servicer.update_knowledge(UpdateKnowledgeRequest(
            project_id="p", fqn="k/x", title="new",
            author_ids=json.dumps(["u1"]),
        ))
        assert len(audit.calls) == 1
        assert audit.calls[0]["payload_before"] == before
        assert audit.calls[0]["payload_after"] == after

    async def test_delete_emits(
        self, audit: RecordingEmitter, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        servicer, _ = _build_servicer(audit)

        async def fake_get(*a: Any, **kw: Any) -> dict[str, Any]:
            return {"fqn": "k/x", "title": "t"}

        async def fake_delete(*a: Any, **kw: Any) -> dict[str, Any]:
            return {"fqn": "k/x", "deleted": True, "deleted_at": "now"}

        monkeypatch.setattr("graph_service.domain.knowledge.reads.get_knowledge", fake_get)
        monkeypatch.setattr("graph_service.domain.knowledge.lifecycle.delete_knowledge", fake_delete)

        await servicer.delete_knowledge(DeleteConventionRequest(
            project_id="p", fqn="k/x", caller_user_id="u1",
        ))
        assert len(audit.calls) == 1
        assert audit.calls[0]["action"] == "delete"

    async def test_restore_emits(
        self, audit: RecordingEmitter, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        servicer, _ = _build_servicer(audit)

        async def fake_restore(*a: Any, **kw: Any) -> dict[str, Any]:
            return {"fqn": "k/x", "restored": True}

        monkeypatch.setattr("graph_service.domain.knowledge.lifecycle.restore_knowledge", fake_restore)
        await servicer.restore_knowledge(DeleteConventionRequest(
            project_id="p", fqn="k/x", caller_user_id="u1",
        ))
        assert len(audit.calls) == 1
        assert audit.calls[0]["action"] == "restore"

    async def test_merge_emits(
        self, audit: RecordingEmitter, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        servicer, _ = _build_servicer(audit)
        merged = {"fqn": "k/t", "linked_count": 1, "deleted_count": 2}

        async def fake_merge(*a: Any, **kw: Any) -> dict[str, Any]:
            return merged

        monkeypatch.setattr("graph_service.domain.knowledge.merge.merge_knowledge", fake_merge)
        await servicer.merge_knowledge(MergeKnowledgeRequest(
            project_id="p", target_fqn="k/t", source_fqns=["k/a", "k/b"],
            merged_content="c",
            author_ids=json.dumps(["u1"]),
        ))
        assert len(audit.calls) == 1
        assert audit.calls[0]["action"] == "merge"
        assert audit.calls[0]["payload_after"]["sources"] == ["k/a", "k/b"]

    async def test_approve_emits(
        self, audit: RecordingEmitter, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        servicer, _ = _build_servicer(audit)

        async def fake_approve(*a: Any, **kw: Any) -> dict[str, Any]:
            return {"fqn": "k/x", "approved": True, "title": "ok"}

        monkeypatch.setattr("graph_service.domain.knowledge.draft_entries.approve_knowledge", fake_approve)
        await servicer.approve_knowledge(ProjectEntityRequest(
            project_id="p", fqn="k/x", caller_user_id="u1",
        ))
        assert len(audit.calls) == 1
        assert audit.calls[0]["action"] == "approve"


@pytest.mark.asyncio
class TestDraftAuditEmissions:
    async def test_clear_drafts_emits_with_payload(
        self, audit: RecordingEmitter, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        servicer, _ = _build_servicer(audit)

        async def fake_k(*a: Any, **kw: Any) -> dict[str, Any]:
            return {"deleted_count": 2, "deleted_fqns": ["k1", "k2"]}

        async def fake_c(*a: Any, **kw: Any) -> dict[str, Any]:
            return {"deleted_count": 1, "deleted_fqns": ["c1"]}

        monkeypatch.setattr("graph_service.domain.knowledge.draft_entries.clear_all_draft_knowledge", fake_k)
        monkeypatch.setattr("graph_service.knowledge_write_rpcs.conventions.clear_all_draft_conventions", fake_c)

        await servicer.clear_all_drafts(
            ClearDraftsRequest(project_id="proj", user_id="user-1"),
        )
        assert len(audit.calls) == 1
        call = audit.calls[0]
        assert call["entity_type"] == "draft"
        assert call["entity_id"] == "proj::user/user-1"
        assert call["action"] == "clear_drafts"
        assert call["payload_before"]["knowledge_fqns"] == ["k1", "k2"]
        assert call["payload_before"]["conventions_fqns"] == ["c1"]

    async def test_clear_drafts_noop_does_not_emit(
        self, audit: RecordingEmitter, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        servicer, _ = _build_servicer(audit)

        async def fake(*a: Any, **kw: Any) -> dict[str, Any]:
            return {"deleted_count": 0, "deleted_fqns": []}

        monkeypatch.setattr("graph_service.domain.knowledge.draft_entries.clear_all_draft_knowledge", fake)
        monkeypatch.setattr("graph_service.knowledge_write_rpcs.conventions.clear_all_draft_conventions", fake)

        await servicer.clear_all_drafts(
            ClearDraftsRequest(project_id="proj", user_id="user-1"),
        )
        assert audit.calls == []


# Silence unused-import warnings for proto Fqn (kept for future tests).
_ = Fqn
