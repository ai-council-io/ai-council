"""What one backup fire does inside `export_project_bundle`: the parts the four-step chain did, in one place.

The graph, state-service and storage are stood in for at the helpers the activity calls; the envelope is the
real builder, so the bundle written is the bundle a restore would read.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

import pytest
from ai_council_shared.export import ExportSource, RawConvention, RawKnowledgeEntry
from ai_council_shared.export.queries import SubgraphExportResult
from orchestrator_service.activities import export_bundle
from orchestrator_service.activities.export_bundle import EXPORT_BUNDLE_BUDGET_S, export_project_bundle
from orchestrator_service.activities.upload_export import UploadResult

_PID = "p1"
_AT = datetime(2026, 12, 3, 18, 0, 0, tzinfo=UTC)


def _convention() -> RawConvention:
    return RawConvention(
        fqn=f"{_PID}::convention/x", name="n", description="d", severity="must", category="architecture",
        binding_conditions="", scope="entity", enabled="true", author_ids='["u1"]',
        created_at="2026-12-01T00:00:00+00:00", updated_at="2026-12-01T00:00:00+00:00",
    )


def _entry() -> RawKnowledgeEntry:
    return RawKnowledgeEntry(
        fqn=f"{_PID}::knowledge/note/k", type="note", title="t", content="c", format="markdown", tags="[]",
        affected_patterns="[]", author_ids='["u2"]',
        created_at="2026-12-01T00:00:00+00:00", updated_at="2026-12-01T00:00:00+00:00",
    )


class _World:
    def __init__(self, subgraph: SubgraphExportResult) -> None:
        self.subgraph = subgraph
        self.budget: float | None = None
        self.asked_authors: list[str] | None = None
        self.put: tuple[str, bytes, str] | None = None


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> _World:
    w = _World(SubgraphExportResult(conventions=[_convention()], knowledge_entries=[_entry()]))

    async def read(_project_id: str, *, budget_s: float) -> SubgraphExportResult:
        w.budget = budget_s
        return w.subgraph

    async def emails(ids: list[str]) -> dict[str, str]:
        w.asked_authors = list(ids)
        return {"u1": "one@example.com"}

    async def source(project_id: str) -> ExportSource:
        return ExportSource(project_id=project_id, project_name="n", canonical_url="local://n", repositories=())

    async def put(project_id: str, bundle: bytes, at_iso: str) -> UploadResult:
        w.put = (project_id, bundle, at_iso)
        return UploadResult(object_key=f"k/{at_iso}", bucket="b", etag="", version_id="", size_bytes=len(bundle))

    monkeypatch.setattr(export_bundle, "read_export_subgraph", read)
    monkeypatch.setattr(export_bundle, "emails_of", emails)
    monkeypatch.setattr(export_bundle, "project_source", source)
    monkeypatch.setattr(export_bundle, "put_bundle", put)
    return w


async def test_a_fire_reads_under_its_own_budget_and_writes_one_bundle(world: _World) -> None:
    exported = await export_project_bundle(_PID, _AT, "1.2.3")

    assert world.budget == EXPORT_BUNDLE_BUDGET_S
    assert world.asked_authors is not None and set(world.asked_authors) == {"u1", "u2"}
    assert world.put is not None
    project_id, bundle, at_iso = world.put
    assert (project_id, at_iso) == (_PID, "2026-12-03T18:00:00Z")
    envelope: dict[str, Any] = json.loads(bundle)
    assert envelope["exporter"]["mode"] == "apoc_on_mutation"
    assert envelope["exporter"]["version"] == "1.2.3"
    assert {a["email"] for a in envelope["authors"]} == {"one@example.com", ""}
    assert (exported.conventions, exported.knowledge_entries) == (1, 1)
    assert exported.upload is not None and exported.upload.size_bytes == len(bundle)


async def test_an_empty_project_writes_nothing(world: _World) -> None:
    world.subgraph = SubgraphExportResult(conventions=[], knowledge_entries=[])

    exported = await export_project_bundle(_PID, _AT, "1.2.3")

    assert exported.upload is None
    assert world.put is None and world.asked_authors is None
