"""Tests for TaskWorkspaceService.StoreTaskAnalysisReport (T11.5.c.2.b).

Covers delta-vs-main computation, Redis caching, graph fail-open, and input
validation. Graph + cache are in-memory fakes (no Neo4j/Redis stood up).
"""

from __future__ import annotations

import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import grpclib
import pytest
from ai_council_proto.ai_council.graph.v1 import DomainJsonResponse
from ai_council_proto.ai_council.task_workspace.v1 import (
    GetTaskAnalysisReportRequest,
    StoreTaskAnalysisReportRequest,
    TaskAnalysisDelta,
    TaskAnalysisReport,
    TaskSmell,
)
from grpclib import GRPCError
from task_workspace_service.cache import (
    DiffCache,
    analysis_cache_key,
    analysis_latest_cache_key,
)
from task_workspace_service.servicer import TaskWorkspaceServiceImpl


def _smell(smell_type: str, entity_fqn: str, severity: str = "high") -> dict[str, str]:
    return {
        "smell_type": smell_type, "severity": severity, "category": "design",
        "description": "x", "entity_fqn": entity_fqn, "file_path": "",
    }


def _report_json(smells: list[dict[str, str]]) -> str:
    return json.dumps({
        "format_version": "1.1", "project_id": "p", "smells": smells,
        "summary": {"smells": len(smells)},
    })


def _make_cache() -> MagicMock:
    store: dict[str, TaskAnalysisReport] = {}

    async def set_analysis(key: str, report: TaskAnalysisReport, ttl_seconds=None):
        store[key] = report

    async def get_analysis(key: str):
        return store.get(key)

    cache = MagicMock(spec=DiffCache)
    cache.set_analysis = AsyncMock(side_effect=set_analysis)
    cache.get_analysis = AsyncMock(side_effect=get_analysis)
    cache._store = store  # noqa: SLF001 — assertion escape hatch
    return cache


def _graph_factory_with_smells(main_smells: list[dict[str, Any]]):
    stub = MagicMock()
    stub.get_smells = AsyncMock(
        return_value=DomainJsonResponse(json_payload=json.dumps({"smells": main_smells})),
    )
    return lambda: stub


def _make_servicer(cache: MagicMock, graph_factory) -> TaskWorkspaceServiceImpl:
    return TaskWorkspaceServiceImpl(
        repository=MagicMock(),
        cache=cache,
        graph_stub_factory=graph_factory,
    )


@pytest.mark.asyncio
class TestStoreTaskAnalysisReport:
    async def test_computes_delta_and_caches(self) -> None:
        cache = _make_cache()
        # Main has god_class@Keep + long_method@Gone.
        graph = _graph_factory_with_smells([
            {"type": "god_class", "entity_fqn": "p::class/Keep", "severity": "high"},
            {"type": "long_method", "entity_fqn": "p::fn/Gone", "severity": "medium"},
        ])
        servicer = _make_servicer(cache, graph)

        # Task has god_class@Keep (unchanged) + dup_code@New (added).
        report_json = _report_json([
            _smell("god_class", "p::class/Keep"),
            _smell("dup_code", "p::class/New"),
        ])
        resp = await servicer.store_task_analysis_report(
            StoreTaskAnalysisReportRequest(
                task_id="t1", project_id="p", head_sha="abc123",
                base_commit="base0", generated_at="2026-05-28T00:00:00+00:00",
                report_json=report_json,
            ),
        )

        delta = resp.report.delta
        assert delta.delta_available is True
        assert [s.smell_type for s in delta.added] == ["dup_code"]
        assert [s.smell_type for s in delta.resolved] == ["long_method"]
        assert delta.unchanged_count == 1
        assert delta.main_smell_count == 2
        assert delta.task_smell_count == 2
        # Partition invariants hold (counts over distinct identities).
        assert len(delta.added) + delta.unchanged_count == delta.task_smell_count
        assert len(delta.resolved) + delta.unchanged_count == delta.main_smell_count
        # Envelope threaded + computed_at stamped.
        assert resp.report.head_sha == "abc123"
        assert resp.report.base_commit == "base0"
        assert resp.report.generated_at == "2026-05-28T00:00:00+00:00"
        assert resp.report.computed_at  # ISO now, non-empty
        assert resp.report.report_json == report_json
        # Cached under the head_sha-keyed analysis key.
        key = analysis_cache_key("t1", "abc123")
        assert key in cache._store
        assert cache._store[key].delta.unchanged_count == 1
        # AND under the per-task "latest" pointer so the read RPC can serve it
        # without knowing the HEAD (T11.5.c.2.c).
        latest_key = analysis_latest_cache_key("t1")
        assert latest_key in cache._store
        assert cache._store[latest_key].delta.unchanged_count == 1

    async def test_graph_failure_marks_delta_unavailable(self) -> None:
        cache = _make_cache()
        stub = MagicMock()
        stub.get_smells = AsyncMock(
            side_effect=GRPCError(grpclib.const.Status.UNAVAILABLE, "graph down"),
        )
        servicer = _make_servicer(cache, lambda: stub)

        resp = await servicer.store_task_analysis_report(
            StoreTaskAnalysisReportRequest(
                task_id="t1", project_id="p", head_sha="h",
                report_json=_report_json([_smell("god_class", "p::class/X")]),
            ),
        )
        delta = resp.report.delta
        # Fail-open does NOT mask as "all added" — the delta is marked
        # unavailable with empty lists so the UI shows "couldn't compare".
        assert delta.delta_available is False
        assert list(delta.added) == []
        assert list(delta.resolved) == []
        assert delta.main_smell_count == 0
        # The task's own smell count is still reported for context.
        assert delta.task_smell_count == 1
        # The report is still cached despite the degraded delta.
        assert analysis_cache_key("t1", "h") in cache._store

    async def test_invalid_report_json_rejected(self) -> None:
        servicer = _make_servicer(_make_cache(), _graph_factory_with_smells([]))
        with pytest.raises(GRPCError) as exc:
            await servicer.store_task_analysis_report(
                StoreTaskAnalysisReportRequest(
                    task_id="t1", project_id="p", head_sha="h",
                    report_json="not json{",
                ),
            )
        assert exc.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_empty_task_id_rejected(self) -> None:
        servicer = _make_servicer(_make_cache(), _graph_factory_with_smells([]))
        with pytest.raises(GRPCError) as exc:
            await servicer.store_task_analysis_report(
                StoreTaskAnalysisReportRequest(
                    task_id="", project_id="p", head_sha="h", report_json="{}",
                ),
            )
        assert exc.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_empty_project_id_rejected(self) -> None:
        servicer = _make_servicer(_make_cache(), _graph_factory_with_smells([]))
        with pytest.raises(GRPCError) as exc:
            await servicer.store_task_analysis_report(
                StoreTaskAnalysisReportRequest(
                    task_id="t1", project_id="", head_sha="h", report_json="{}",
                ),
            )
        assert exc.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_empty_report_smells_no_main_is_empty_delta(self) -> None:
        cache = _make_cache()
        servicer = _make_servicer(cache, _graph_factory_with_smells([]))
        resp = await servicer.store_task_analysis_report(
            StoreTaskAnalysisReportRequest(
                task_id="t1", project_id="p", head_sha="h", report_json="{}",
            ),
        )
        # Graph succeeded (returned []) — genuine empty, NOT "unavailable".
        assert resp.report.delta.delta_available is True
        assert list(resp.report.delta.added) == []
        assert list(resp.report.delta.resolved) == []
        assert resp.report.delta.unchanged_count == 0


@pytest.mark.asyncio
class TestGetTaskAnalysisReport:
    """Read surface (T11.5.c.2.c) — serves the latest report via the pointer."""

    async def test_returns_latest_stored_report(self) -> None:
        cache = _make_cache()
        servicer = _make_servicer(cache, _graph_factory_with_smells([]))
        await servicer.store_task_analysis_report(
            StoreTaskAnalysisReportRequest(
                task_id="t1", project_id="p", head_sha="abc123",
                base_commit="base0", generated_at="2026-05-28T00:00:00+00:00",
                report_json=_report_json([_smell("dup_code", "p::class/New")]),
            ),
        )
        resp = await servicer.get_task_analysis_report(
            GetTaskAnalysisReportRequest(task_id="t1"),
        )
        assert resp.report.task_id == "t1"
        assert resp.report.head_sha == "abc123"
        assert [s.smell_type for s in resp.report.delta.added] == ["dup_code"]

    async def test_serves_most_recent_after_retrigger(self) -> None:
        """A second analysis at a new HEAD overwrites the latest pointer, so the
        read returns the newer report even though the older head_sha entry
        still lives under its own key."""
        cache = _make_cache()
        servicer = _make_servicer(cache, _graph_factory_with_smells([]))
        for head, smell in (("head-old", "god_class"), ("head-new", "dup_code")):
            await servicer.store_task_analysis_report(
                StoreTaskAnalysisReportRequest(
                    task_id="t1", project_id="p", head_sha=head,
                    report_json=_report_json([_smell(smell, "p::class/X")]),
                ),
            )
        resp = await servicer.get_task_analysis_report(
            GetTaskAnalysisReportRequest(task_id="t1"),
        )
        assert resp.report.head_sha == "head-new"
        assert [s.smell_type for s in resp.report.delta.added] == ["dup_code"]

    async def test_not_found_when_never_analysed(self) -> None:
        cache = _make_cache()
        servicer = _make_servicer(cache, _graph_factory_with_smells([]))
        with pytest.raises(GRPCError) as exc:
            await servicer.get_task_analysis_report(
                GetTaskAnalysisReportRequest(task_id="never"),
            )
        assert exc.value.status == grpclib.const.Status.NOT_FOUND

    async def test_empty_task_id_rejected(self) -> None:
        cache = _make_cache()
        servicer = _make_servicer(cache, _graph_factory_with_smells([]))
        with pytest.raises(GRPCError) as exc:
            await servicer.get_task_analysis_report(
                GetTaskAnalysisReportRequest(task_id=""),
            )
        assert exc.value.status == grpclib.const.Status.INVALID_ARGUMENT


class _FakeRedis:
    """Minimal async Redis stand-in storing raw bytes (no server)."""

    def __init__(self) -> None:
        self.store: dict[str, bytes] = {}

    async def get(self, key: str) -> bytes | None:
        return self.store.get(key)

    async def set(self, key: str, value: bytes, ex: int | None = None) -> None:
        self.store[key] = value


@pytest.mark.asyncio
class TestAnalysisCacheRoundtrip:
    """Exercise the real ``DiffCache`` betterproto serialise/parse path for the
    nested ``TaskAnalysisReport`` blob (the servicer tests use a mock cache)."""

    async def test_set_then_get_roundtrips_nested_delta(self) -> None:
        cache = DiffCache(_FakeRedis())  # type: ignore[arg-type]
        report = TaskAnalysisReport(
            task_id="t1", project_id="p", head_sha="abc", base_commit="base0",
            generated_at="2026-05-28T00:00:00+00:00", computed_at="2026-05-28T00:01:00+00:00",
            report_json='{"smells": []}',
            delta=TaskAnalysisDelta(
                added=[TaskSmell(smell_type="god_class", entity_fqn="p::class/X")],
                resolved=[],
                unchanged_count=2,
                main_smell_count=3,
                task_smell_count=3,
                delta_available=True,
            ),
        )
        key = analysis_cache_key("t1", "abc")

        await cache.set_analysis(key, report)
        loaded = await cache.get_analysis(key)

        assert loaded is not None
        assert loaded.head_sha == "abc"
        assert loaded.report_json == '{"smells": []}'
        # Nested message survives the bytes roundtrip.
        assert loaded.delta.delta_available is True
        assert loaded.delta.unchanged_count == 2
        assert [s.smell_type for s in loaded.delta.added] == ["god_class"]
        assert loaded.delta.added[0].entity_fqn == "p::class/X"

    async def test_get_miss_returns_none(self) -> None:
        cache = DiffCache(_FakeRedis())  # type: ignore[arg-type]
        assert await cache.get_analysis(analysis_cache_key("t1", "nope")) is None
