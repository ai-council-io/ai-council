"""Tests for build_export_bundle activity (P0.3.e debouncer step 'serialize').

The activity sits between the subgraph snapshot (T0.3.b) + author resolution
(T0.3.c) and the object-storage upload (T0.3.d). It fetches project
metadata from state-service and hands a canonical v1.0 JSON bundle
(bytes) back to the workflow so T0.3.d can upload it verbatim.

Determinism matters: the same subgraph + authors must produce byte-equal
bundles — the envelope builder handles that, these tests just check the
plumbing.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock, patch

import grpclib
import pytest
from ai_council_shared.export import (
    FORMAT_VERSION,
    RawConvention,
    RawKnowledgeEntry,
)
from orchestrator_service.activities.build_export_bundle import (
    build_export_bundle,
)


def _conv() -> RawConvention:
    return RawConvention(
        fqn="proj-1::convention/example",
        name="Example",
        description="desc",
        severity="must",
        category="architecture",
        binding_conditions="",
        scope="entity",
        enabled="true",
        author_ids='["u1", "u2"]',
        created_at="2026-04-20T00:00:00+00:00",
        updated_at="2026-04-20T00:00:00+00:00",
    )


def _ke() -> RawKnowledgeEntry:
    return RawKnowledgeEntry(
        fqn="proj-1::knowledge/note/x",
        type="note",
        title="t",
        content="c",
        format="markdown",
        tags='["x"]',
        affected_patterns='["*"]',
        author_ids='["u3"]',
        created_at="2026-04-20T00:00:00+00:00",
        updated_at="2026-04-20T00:00:00+00:00",
    )


def _patch_get_project(response_or_exc: object):
    mock_stub = AsyncMock()
    if isinstance(response_or_exc, BaseException):
        mock_stub.get_project = AsyncMock(side_effect=response_or_exc)
    else:
        mock_stub.get_project = AsyncMock(return_value=response_or_exc)
    mock_channel = MagicMock()
    return (
        patch(
            "orchestrator_service.activities.build_export_bundle.create_stub",
            return_value=(mock_stub, mock_channel),
        ),
        mock_stub,
        mock_channel,
    )


class _FakeRepository:
    def __init__(self, name: str, canonical_url: str) -> None:
        self.name = name
        self.canonical_url = canonical_url


class _FakeProject:
    def __init__(self, name: str, path: str) -> None:
        self.name = name
        self.path = path
        self.repositories = [_FakeRepository(name, f"local://{path}")]


class _FakeResp:
    def __init__(self, project: _FakeProject) -> None:
        self.project = project


EXPORTED_AT = datetime(2026, 4, 20, 13, 45, 12, tzinfo=UTC)


@pytest.mark.asyncio
class TestBuildExportBundle:
    async def test_happy_path_produces_valid_envelope(self) -> None:
        resp = _FakeResp(_FakeProject("ai-council", "/projects/ai-council"))
        patcher, _stub, ch = _patch_get_project(resp)
        with patcher:
            bundle = await build_export_bundle(
                project_id="proj-1",
                exported_at=EXPORTED_AT,
                conventions=[_conv()],
                knowledge_entries=[_ke()],
                authors_map={
                    "u1": "a@example.com",
                    "u2": "b@example.com",
                    "u3": "c@example.com",
                },
                exporter_version="0.1.0",
            )

        data = json.loads(bundle.decode("utf-8"))
        assert data["format_version"] == FORMAT_VERSION
        assert data["exporter"]["mode"] == "apoc_on_mutation"
        assert data["source"]["project_id"] == "proj-1"
        assert data["source"]["project_name"] == "ai-council"
        # Canonical URL is placeholder until P2 lands.
        assert data["source"]["canonical_url"] == "local:///projects/ai-council"
        # The backup names the repositories its FQNs are spelled in (format 1.3), so a
        # restore into a project whose repository is named differently can rewrite them.
        assert data["source"]["repositories"] == [
            {"name": "ai-council", "canonical_url": "local:///projects/ai-council"},
        ]
        assert data["source"]["exported_count"]["conventions"] == 1
        assert data["source"]["exported_count"]["knowledge_entries"] == 1
        assert {a["email"] for a in data["authors"]} == {
            "a@example.com", "b@example.com", "c@example.com",
        }
        ch.close.assert_called_once()

    async def test_empty_authors_map_renders_empty_emails(self) -> None:
        """Resolver degradation (T0.3.c) → emails come out as "".

        The bundle itself stays well-formed — downstream DR tooling can
        recover authorship from the source-project audit_log if needed.
        """
        resp = _FakeResp(_FakeProject("p", "/tmp/p"))
        patcher, *_ = _patch_get_project(resp)
        with patcher:
            bundle = await build_export_bundle(
                project_id="proj-1",
                exported_at=EXPORTED_AT,
                conventions=[_conv()],
                knowledge_entries=[],
                authors_map={},
                exporter_version="0.1.0",
            )

        data = json.loads(bundle.decode("utf-8"))
        assert all(a["email"] == "" for a in data["authors"])

    async def test_missing_project_raises(self) -> None:
        """GetProject NOT_FOUND means orchestrator state drift — propagate."""
        err = grpclib.GRPCError(
            grpclib.const.Status.NOT_FOUND, "Project not found: proj-X",
        )
        patcher, *_ = _patch_get_project(err)
        with patcher, pytest.raises(grpclib.GRPCError):
            await build_export_bundle(
                project_id="proj-X",
                exported_at=EXPORTED_AT,
                conventions=[],
                knowledge_entries=[],
                authors_map={},
                exporter_version="0.1.0",
            )

    async def test_bundle_deterministic_for_identical_input(self) -> None:
        resp = _FakeResp(_FakeProject("p", "/tmp/p"))
        patcher1, *_ = _patch_get_project(resp)
        patcher2, *_ = _patch_get_project(resp)
        with patcher1:
            b1 = await build_export_bundle(
                project_id="p",
                exported_at=EXPORTED_AT,
                conventions=[_conv()],
                knowledge_entries=[_ke()],
                authors_map={"u1": "a@x", "u2": "b@x", "u3": "c@x"},
                exporter_version="0.1.0",
            )
        with patcher2:
            b2 = await build_export_bundle(
                project_id="p",
                exported_at=EXPORTED_AT,
                conventions=[_conv()],
                knowledge_entries=[_ke()],
                authors_map={"u1": "a@x", "u2": "b@x", "u3": "c@x"},
                exporter_version="0.1.0",
            )
        assert b1 == b2
