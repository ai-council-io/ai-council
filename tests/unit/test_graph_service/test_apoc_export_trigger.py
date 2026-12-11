"""Tests for ApocExportTrigger (P0.3.f).

The trigger fires a signal-with-start against ``ApocExportDebouncerWorkflow``
every time a convention/knowledge mutation succeeds in graph-service. Two
invariants are critical:

1. **Best-effort** — a Temporal outage MUST NOT propagate to the caller.
   The convention/knowledge write has already committed to Neo4j; the
   trigger is just a notification that kicks off the backup debouncer.
2. **signal-with-start** — the same workflow-id stays hot across mutation
   bursts; the second and subsequent triggers only send the signal, they
   don't start a duplicate workflow.
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from ai_council_proto.ai_council.graph.v1 import (
    ClearDraftsRequest,
    CreateConventionRequest,
    CreateKnowledgeRequest,
    DeleteConventionRequest,
    MergeKnowledgeRequest,
    ProjectEntityRequest,
    UpdateConventionRequest,
    UpdateKnowledgeRequest,
)
from ai_council_shared.workflows import ApocExportDebouncerInput
from graph_service.apoc_export import (
    NullApocExportTrigger,
    TemporalApocExportTrigger,
)
from graph_service.audit import NullAuditEmitter
from graph_service.servicer import GraphServiceImpl
from temporalio.common import WorkflowIDConflictPolicy


class _RecordingTrigger:
    """Captures every trigger invocation for servicer-integration assertions."""

    def __init__(self) -> None:
        self.project_ids: list[str] = []

    async def trigger(self, *, project_id: str) -> None:
        self.project_ids.append(project_id)


@pytest.mark.asyncio
class TestNullApocExportTrigger:
    async def test_trigger_is_noop(self) -> None:
        null = NullApocExportTrigger()
        # Should never raise and return cleanly.
        await null.trigger(project_id="proj-1")


@pytest.mark.asyncio
class TestTemporalApocExportTrigger:
    async def test_empty_project_id_short_circuits(self) -> None:
        """Don't start a workflow id "apoc-export-debouncer-" when we have
        no project — just return quietly.
        """
        client = AsyncMock()
        trigger = TemporalApocExportTrigger(
            host="temporal:7233",
            namespace="ai-council",
            task_queue="ai-council-orchestrator",
            exporter_version="0.1.0",
        )
        # Inject prebuilt client so the test never touches the network.
        trigger._client = client  # type: ignore[attr-defined]

        await trigger.trigger(project_id="")

        client.start_workflow.assert_not_called()

    async def test_signals_with_start_using_use_existing(self) -> None:
        """Happy path: signal-with-start against ``apoc-export-debouncer-<id>``."""
        client = AsyncMock()
        trigger = TemporalApocExportTrigger(
            host="temporal:7233",
            namespace="ai-council",
            task_queue="ai-council-orchestrator",
            exporter_version="0.1.0",
        )
        trigger._client = client  # type: ignore[attr-defined]

        await trigger.trigger(project_id="proj-1")

        client.start_workflow.assert_awaited_once()
        kwargs = client.start_workflow.call_args.kwargs
        assert kwargs["id"] == "apoc-export-debouncer-proj-1"
        assert kwargs["task_queue"] == "ai-council-orchestrator"
        assert kwargs["start_signal"] == "mutation"
        assert kwargs["id_conflict_policy"] == WorkflowIDConflictPolicy.USE_EXISTING
        # Workflow name passed positionally as the first argument — matches
        # the orchestrator-side ``@workflow.defn(name=...)`` so we don't need
        # to import the workflow class in graph-service.
        args = client.start_workflow.call_args.args
        assert args[0] == "ApocExportDebouncerWorkflow"
        # Input carries project_id + exporter_version.
        assert isinstance(args[1], ApocExportDebouncerInput)
        assert args[1].project_id == "proj-1"
        assert args[1].exporter_version == "0.1.0"

    async def test_transport_failure_is_swallowed(self) -> None:
        """Temporal outage must not propagate — the mutation already committed."""
        client = AsyncMock()
        client.start_workflow.side_effect = ConnectionError("temporal down")
        trigger = TemporalApocExportTrigger(
            host="temporal:7233",
            namespace="ai-council",
            task_queue="ai-council-orchestrator",
            exporter_version="0.1.0",
        )
        trigger._client = client  # type: ignore[attr-defined]

        # Must not raise.
        await trigger.trigger(project_id="proj-1")

    async def test_client_is_built_lazily_once(self) -> None:
        """First call connects; subsequent calls reuse the client."""
        fake_client = AsyncMock()
        with patch(
            "graph_service.apoc_export.Client.connect",
            new_callable=AsyncMock,
            return_value=fake_client,
        ) as mock_connect:
            trigger = TemporalApocExportTrigger(
                host="temporal:7233",
                namespace="ai-council",
                task_queue="ai-council-orchestrator",
                exporter_version="0.1.0",
            )
            await trigger.trigger(project_id="proj-1")
            await trigger.trigger(project_id="proj-1")

        assert mock_connect.await_count == 1
        assert fake_client.start_workflow.await_count == 2

    async def test_connect_failure_is_swallowed(self) -> None:
        with patch(
            "graph_service.apoc_export.Client.connect",
            new_callable=AsyncMock,
            side_effect=ConnectionError("cannot reach temporal"),
        ):
            trigger = TemporalApocExportTrigger(
                host="temporal:7233",
                namespace="ai-council",
                task_queue="ai-council-orchestrator",
                exporter_version="0.1.0",
            )
            # Must not raise — degrades to no-op for this mutation.
            await trigger.trigger(project_id="proj-1")

    async def test_connect_failure_negative_cache_suppresses_retry_burst(
        self,
    ) -> None:
        """After one connect failure, subsequent triggers inside the backoff
        window must NOT hit ``Client.connect`` again — prevents thundering
        herd log spam during Temporal outages.
        """
        connect_mock = AsyncMock(
            side_effect=ConnectionError("temporal down"),
        )
        with patch(
            "graph_service.apoc_export.Client.connect",
            connect_mock,
        ):
            trigger = TemporalApocExportTrigger(
                host="temporal:7233",
                namespace="ai-council",
                task_queue="ai-council-orchestrator",
                exporter_version="0.1.0",
            )
            # Burst of 10 mutations during the outage.
            for _ in range(10):
                await trigger.trigger(project_id="proj-1")

        # Only ONE connect attempt — the backoff window (10 s in production)
        # makes all 9 subsequent triggers short-circuit without touching the
        # Temporal client.
        assert connect_mock.await_count == 1

    async def test_malformed_project_id_rejected_silently(self) -> None:
        """Project id with slashes / whitespace / special chars is rejected
        without a Temporal round-trip. Guards against malformed Temporal
        workflow IDs from a buggy caller — belt-and-suspenders to the
        shape guarantee from state-service.
        """
        client = AsyncMock()
        trigger = TemporalApocExportTrigger(
            host="temporal:7233",
            namespace="ai-council",
            task_queue="ai-council-orchestrator",
            exporter_version="0.1.0",
        )
        trigger._client = client  # type: ignore[attr-defined]

        for bad in ["with space", "has/slash", "weird\nnewline", "semi;colon"]:
            await trigger.trigger(project_id=bad)

        client.start_workflow.assert_not_called()

    async def test_uuid_project_id_accepted(self) -> None:
        """UUID-shaped project_id passes the validator."""
        client = AsyncMock()
        trigger = TemporalApocExportTrigger(
            host="temporal:7233",
            namespace="ai-council",
            task_queue="ai-council-orchestrator",
            exporter_version="0.1.0",
        )
        trigger._client = client  # type: ignore[attr-defined]

        await trigger.trigger(
            project_id="2f8a3e1b-6d2c-4f7a-9b1e-5c8d2a0f4e71",
        )
        client.start_workflow.assert_awaited_once()

    async def test_deterministic_workflow_id_per_project(self) -> None:
        client = AsyncMock()
        trigger = TemporalApocExportTrigger(
            host="temporal:7233",
            namespace="ai-council",
            task_queue="ai-council-orchestrator",
            exporter_version="0.1.0",
        )
        trigger._client = client  # type: ignore[attr-defined]

        await trigger.trigger(project_id="p-alpha")
        await trigger.trigger(project_id="p-beta")

        ids = [call.kwargs["id"] for call in client.start_workflow.call_args_list]
        assert ids == [
            "apoc-export-debouncer-p-alpha",
            "apoc-export-debouncer-p-beta",
        ]


def _build_servicer(
    trigger: _RecordingTrigger,
) -> tuple[GraphServiceImpl, MagicMock]:
    repo = MagicMock()
    repo.upsert_node = AsyncMock()
    repo.query = AsyncMock(return_value=[])
    servicer = GraphServiceImpl(
        repository=repo,
        audit=NullAuditEmitter(),
        apoc_export_trigger=trigger,
    )
    return servicer, repo


@pytest.mark.asyncio
class TestServicerFiresTriggerAlongsideAudit:
    async def test_create_convention_fires_trigger(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        trigger = _RecordingTrigger()
        servicer, _ = _build_servicer(trigger)

        async def fake_create(*args: Any, **kwargs: Any) -> dict[str, Any]:
            return {"fqn": "proj-1::convention/x", "name": "x", "severity": "must"}

        monkeypatch.setattr(
            "graph_service.convention_rpcs.conventions.create_convention", fake_create,
        )

        await servicer.create_convention(CreateConventionRequest(
            project_id="proj-1",
            name="x",
            description="d",
            severity="must",
            author_ids=json.dumps(["u1"]),
        ))

        assert trigger.project_ids == ["proj-1"]

    async def test_create_convention_with_error_does_not_fire(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Mirrors the audit `does_not_emit` invariant — failed mutations
        must not signal the debouncer.
        """
        trigger = _RecordingTrigger()
        servicer, _ = _build_servicer(trigger)

        async def fake_create(*args: Any, **kwargs: Any) -> dict[str, Any]:
            return {"error": "boom"}

        monkeypatch.setattr(
            "graph_service.convention_rpcs.conventions.create_convention", fake_create,
        )

        await servicer.create_convention(CreateConventionRequest(
            project_id="proj-1", name="x", description="d",
        ))

        assert trigger.project_ids == []

    async def test_create_knowledge_fires_trigger(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        trigger = _RecordingTrigger()
        servicer, _ = _build_servicer(trigger)

        async def fake_create(*args: Any, **kwargs: Any) -> dict[str, Any]:
            return {"fqn": "proj-2::knowledge/note/x", "title": "t"}

        monkeypatch.setattr(
            "graph_service.domain.knowledge.entries.create_knowledge", fake_create,
        )

        await servicer.create_knowledge(CreateKnowledgeRequest(
            project_id="proj-2",
            type="note",
            title="t",
            content="c",
        ))

        assert trigger.project_ids == ["proj-2"]

    async def test_clear_drafts_fires_trigger_when_something_deleted(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        trigger = _RecordingTrigger()
        servicer, _ = _build_servicer(trigger)

        async def fake_clear_k(*args: Any, **kwargs: Any) -> dict[str, Any]:
            return {"deleted_count": 1, "deleted_fqns": ["p::k"]}

        async def fake_clear_c(*args: Any, **kwargs: Any) -> dict[str, Any]:
            return {"deleted_count": 0, "deleted_fqns": []}

        monkeypatch.setattr(
            "graph_service.domain.knowledge.draft_entries.clear_all_draft_knowledge",
            fake_clear_k,
        )
        monkeypatch.setattr(
            "graph_service.knowledge_write_rpcs.conventions.clear_all_draft_conventions",
            fake_clear_c,
        )

        await servicer.clear_all_drafts(ClearDraftsRequest(
            project_id="proj-3", user_id="u1",
        ))

        assert trigger.project_ids == ["proj-3"]

    async def test_clear_drafts_noop_does_not_fire(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        trigger = _RecordingTrigger()
        servicer, _ = _build_servicer(trigger)

        async def fake_clear_nothing(*args: Any, **kwargs: Any) -> dict[str, Any]:
            return {"deleted_count": 0, "deleted_fqns": []}

        monkeypatch.setattr(
            "graph_service.domain.knowledge.draft_entries.clear_all_draft_knowledge",
            fake_clear_nothing,
        )
        monkeypatch.setattr(
            "graph_service.knowledge_write_rpcs.conventions.clear_all_draft_conventions",
            fake_clear_nothing,
        )

        await servicer.clear_all_drafts(ClearDraftsRequest(
            project_id="proj-3", user_id="u1",
        ))

        assert trigger.project_ids == []

    # --- Remaining 8 servicer sites — one test per method ---------------
    # The existing three above + these eight = all 11 `_audit.emit` sites
    # are covered. A missing ``await self._apoc_export.trigger(...)`` call
    # on any of them would now fail a test, not go unnoticed.

    async def test_update_convention_fires_trigger(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        trigger = _RecordingTrigger()
        servicer, _ = _build_servicer(trigger)

        async def fake_get(*a: Any, **k: Any) -> dict[str, Any]:
            return {"fqn": "proj-1::convention/x"}

        async def fake_update(*a: Any, **k: Any) -> dict[str, Any]:
            return {"fqn": "proj-1::convention/x", "name": "updated"}

        monkeypatch.setattr(
            "graph_service.convention_rpcs.conventions.get_convention", fake_get,
        )
        monkeypatch.setattr(
            "graph_service.convention_rpcs.conventions.update_convention", fake_update,
        )
        await servicer.update_convention(UpdateConventionRequest(
            project_id="proj-1",
            fqn="proj-1::convention/x",
            name="updated",
        ))
        assert trigger.project_ids == ["proj-1"]

    async def test_delete_convention_fires_trigger(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        trigger = _RecordingTrigger()
        servicer, _ = _build_servicer(trigger)

        async def fake_get(*a: Any, **k: Any) -> dict[str, Any]:
            return {"fqn": "proj-1::convention/x"}

        async def fake_delete(*a: Any, **k: Any) -> dict[str, Any]:
            return {"deleted": True, "fqn": "proj-1::convention/x"}

        monkeypatch.setattr(
            "graph_service.convention_rpcs.conventions.get_convention", fake_get,
        )
        monkeypatch.setattr(
            "graph_service.convention_rpcs.conventions.delete_convention", fake_delete,
        )
        await servicer.delete_convention(DeleteConventionRequest(
            project_id="proj-1", fqn="proj-1::convention/x",
        ))
        assert trigger.project_ids == ["proj-1"]

    async def test_update_knowledge_fires_trigger(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        trigger = _RecordingTrigger()
        servicer, _ = _build_servicer(trigger)

        async def fake_get(*a: Any, **k: Any) -> dict[str, Any]:
            return {"fqn": "proj-2::knowledge/note/x"}

        async def fake_update(*a: Any, **k: Any) -> dict[str, Any]:
            return {"fqn": "proj-2::knowledge/note/x", "title": "new"}

        monkeypatch.setattr(
            "graph_service.domain.knowledge.reads.get_knowledge", fake_get,
        )
        monkeypatch.setattr(
            "graph_service.domain.knowledge.entries.update_knowledge", fake_update,
        )
        await servicer.update_knowledge(UpdateKnowledgeRequest(
            project_id="proj-2",
            fqn="proj-2::knowledge/note/x",
            title="new",
        ))
        assert trigger.project_ids == ["proj-2"]

    async def test_delete_knowledge_fires_trigger(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        trigger = _RecordingTrigger()
        servicer, _ = _build_servicer(trigger)

        async def fake_get(*a: Any, **k: Any) -> dict[str, Any]:
            return {"fqn": "proj-2::knowledge/note/x"}

        async def fake_delete(*a: Any, **k: Any) -> dict[str, Any]:
            return {"deleted": True, "fqn": "proj-2::knowledge/note/x"}

        monkeypatch.setattr(
            "graph_service.domain.knowledge.reads.get_knowledge", fake_get,
        )
        monkeypatch.setattr(
            "graph_service.domain.knowledge.lifecycle.delete_knowledge", fake_delete,
        )
        await servicer.delete_knowledge(DeleteConventionRequest(
            project_id="proj-2", fqn="proj-2::knowledge/note/x",
        ))
        assert trigger.project_ids == ["proj-2"]

    async def test_restore_knowledge_fires_trigger(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        trigger = _RecordingTrigger()
        servicer, _ = _build_servicer(trigger)

        async def fake_restore(*a: Any, **k: Any) -> dict[str, Any]:
            return {"restored": True, "fqn": "proj-2::knowledge/note/x"}

        monkeypatch.setattr(
            "graph_service.domain.knowledge.lifecycle.restore_knowledge", fake_restore,
        )
        await servicer.restore_knowledge(DeleteConventionRequest(
            project_id="proj-2", fqn="proj-2::knowledge/note/x",
        ))
        assert trigger.project_ids == ["proj-2"]

    async def test_merge_knowledge_fires_trigger(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        trigger = _RecordingTrigger()
        servicer, _ = _build_servicer(trigger)

        async def fake_merge(*a: Any, **k: Any) -> dict[str, Any]:
            return {"fqn": "proj-2::knowledge/note/target", "title": "merged"}

        monkeypatch.setattr(
            "graph_service.domain.knowledge.merge.merge_knowledge", fake_merge,
        )
        await servicer.merge_knowledge(MergeKnowledgeRequest(
            project_id="proj-2",
            target_fqn="proj-2::knowledge/note/target",
            source_fqns=["proj-2::knowledge/note/a"],
            merged_content="body",
        ))
        assert trigger.project_ids == ["proj-2"]

    async def test_approve_knowledge_fires_trigger(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        trigger = _RecordingTrigger()
        servicer, _ = _build_servicer(trigger)

        async def fake_approve(*a: Any, **k: Any) -> dict[str, Any]:
            return {"approved": True, "title": "t"}

        monkeypatch.setattr(
            "graph_service.domain.knowledge.draft_entries.approve_knowledge", fake_approve,
        )
        await servicer.approve_knowledge(ProjectEntityRequest(
            project_id="proj-2", fqn="proj-2::knowledge/note/x",
        ))
        assert trigger.project_ids == ["proj-2"]

    async def test_approve_convention_fires_trigger(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        trigger = _RecordingTrigger()
        servicer, _ = _build_servicer(trigger)

        async def fake_approve(*a: Any, **k: Any) -> dict[str, Any]:
            return {"approved": True, "name": "n"}

        monkeypatch.setattr(
            "graph_service.convention_rpcs.conventions.approve_convention", fake_approve,
        )
        await servicer.approve_convention(ProjectEntityRequest(
            project_id="proj-1", fqn="proj-1::convention/x",
        ))
        assert trigger.project_ids == ["proj-1"]
