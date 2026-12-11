"""The import asks the TARGET about the references its bundle cannot settle (ADR-215, amendment 2026-10-23).

A cited path, a path glob, a pattern that matched nothing in the source carry no evidence of which
reading — the source repository's name or the target's — their author meant. Before this, every
one of them travelled in both readings: on the keycloak bundle 18 patterns and 555 cited paths kept
a reading that names nothing, 330 with `org/keycloak-bench/` inside a Java path
(`knowledge/note/dbbbb6dd6a2d4f2f8c2c616130b88f25`). `bundle_for_target` now asks graph-service
(`CountPatternReach`) how far each reading reaches into the target's code, and keeps those that
reach something.

The graph double answers with the real response message, built the way the servicer builds it.
What a fake cannot show — that the count is the linker's own — is pinned on the server side by
`tests/unit/test_graph_service/test_a_pattern_s_reach_is_counted_or_named_uncounted.py`.
"""
from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_proto.ai_council.graph.v1 import (
    CountPatternReachRequest,
    CountPatternReachResponse,
    PatternReachCount,
)
from ai_council_proto.ai_council.state.v1 import GetProjectResponse, Project, Repository
from ai_council_shared.export import (
    TARGET_REACH_SLICE,
    ExportRepository,
    ExportSource,
    ParsedBundle,
    RawKnowledgeEntry,
    build_export_envelope,
    parse_bundle,
)
from ai_council_shared.grpc_client import deadline_for_budget
from grpclib import GRPCError
from grpclib.const import Status
from rag_service.import_project_knowledge import TARGET_REACH_BUDGET_S, bundle_for_target

_KEYCLOAK = (ExportRepository(name="keycloak", canonical_url="https://github.com/keycloak/keycloak.git"),)


def _entry(n: int, *, patterns: list[str] | None = None, provenance: list[str] | None = None) -> RawKnowledgeEntry:
    return RawKnowledgeEntry(
        fqn=f"src-pid::knowledge/note/n{n}",
        type="note",
        title=f"t{n}",
        content="c",
        format="markdown",
        tags="[]",
        affected_patterns=json.dumps(patterns or []),
        author_ids="[]",
        created_at="2026-10-23T10:00:00Z",
        updated_at="2026-10-23T10:00:00Z",
        provenance_files=json.dumps(provenance or []),
    )


def _bundle(*entries: RawKnowledgeEntry) -> ParsedBundle:
    return parse_bundle(build_export_envelope(
        source=ExportSource(project_id="src-pid", project_name="keycloak",
                            canonical_url="https://github.com/keycloak/keycloak.git", repositories=_KEYCLOAK),
        exporter_mode="user_export",
        exporter_version="0.1.0",
        exported_at=datetime(2026, 10, 23, 12, 0, 0, tzinfo=UTC),
        conventions=[],
        knowledge_entries=list(entries),
        author_resolver=lambda ids: dict.fromkeys(ids, ""),
    ))


def _state() -> Any:  # noqa: ANN401 — a stub factory
    stub = MagicMock()
    stub.get_project = AsyncMock(return_value=GetProjectResponse(project=Project(
        id="tgt-pid", repositories=[Repository(name="keycloak-bench")],
    )))
    return lambda: (stub, MagicMock())


def _graph(
    reach: dict[str, int] | None = None, *, holds_code: bool = True, error: Exception | None = None,
) -> tuple[Any, MagicMock]:
    """A graph double answering `CountPatternReach` as the servicer does: counted, uncounted, holds_code."""
    stub = MagicMock()

    async def _count(req: CountPatternReachRequest, *, timeout: float | None = None) -> CountPatternReachResponse:
        if error is not None:
            raise error
        known = reach or {}
        return CountPatternReachResponse(
            counted=[PatternReachCount(pattern=p, entities=known[p]) for p in req.patterns if p in known],
            uncounted=[p for p in req.patterns if p not in known],
            holds_code=holds_code,
        )

    stub.count_pattern_reach = AsyncMock(side_effect=_count)
    return lambda: (stub, MagicMock()), stub


def _provenance(target: Any) -> list[str]:  # noqa: ANN401
    return list(target.bundle.knowledge_entries[0].provenance_files)


async def test_a_cited_path_takes_the_reading_the_target_s_code_holds() -> None:
    factory, stub = _graph({
        "keycloak/services/A.java": 0, "keycloak-bench/services/A.java": 1,
        "services/src/main/java/org/keycloak/B.java": 1, "services/src/main/java/org/keycloak-bench/B.java": 0,
    })
    target = await bundle_for_target(
        _bundle(_entry(1, provenance=["keycloak/services/A.java", "services/src/main/java/org/keycloak/B.java"])),
        "tgt-pid", _state(), factory,
    )
    assert _provenance(target) == ["keycloak-bench/services/A.java", "services/src/main/java/org/keycloak/B.java"]
    assert (target.report.rewritten, target.report.kept_both) == (1, 0)
    req = stub.count_pattern_reach.await_args.args[0]
    assert req.project_id == "tgt-pid"
    assert sorted(req.patterns) == sorted([
        "keycloak/services/A.java", "keycloak-bench/services/A.java",
        "services/src/main/java/org/keycloak/B.java", "services/src/main/java/org/keycloak-bench/B.java",
    ])


async def test_the_request_carries_its_allowance_and_the_deadline_is_derived_from_it() -> None:
    factory, stub = _graph({})
    await bundle_for_target(_bundle(_entry(1, patterns=["keycloak/x"])), "tgt-pid", _state(), factory)
    call = stub.count_pattern_reach.await_args
    assert call.args[0].timeout_seconds == TARGET_REACH_BUDGET_S
    assert call.kwargs["timeout"] == deadline_for_budget(TARGET_REACH_BUDGET_S)
    assert call.kwargs["timeout"] > TARGET_REACH_BUDGET_S


async def test_readings_go_in_slices_the_server_accepts() -> None:
    count = TARGET_REACH_SLICE + 7  # two readings each: a slice and a remainder of more than one request
    factory, stub = _graph({})
    await bundle_for_target(
        _bundle(*(_entry(i, patterns=[f"keycloak/m{i}.java"]) for i in range(count))), "tgt-pid", _state(), factory,
    )
    sizes = [len(c.args[0].patterns) for c in stub.count_pattern_reach.await_args_list]
    assert sum(sizes) == 2 * count
    assert max(sizes) <= TARGET_REACH_SLICE
    assert len(sizes) == 3


@pytest.mark.parametrize("error", [
    GRPCError(Status.UNAVAILABLE, "graph-service is restarting"),
    GRPCError(Status.UNIMPLEMENTED, "an older graph-service"),
    OSError("connection refused"),
    TimeoutError(),
])
async def test_a_target_that_does_not_answer_leaves_both_readings_and_the_import_goes_on(error: Exception) -> None:
    factory, _ = _graph(error=error)
    target = await bundle_for_target(
        _bundle(_entry(1, provenance=["keycloak/services/A.java"])), "tgt-pid", _state(), factory,
    )
    assert _provenance(target) == ["keycloak/services/A.java", "keycloak-bench/services/A.java"]


async def test_values_the_bundle_s_own_evidence_settles_ask_the_target_nothing() -> None:
    factory, stub = _graph({})
    entry = replace(
        _entry(1, patterns=["file/keycloak/A.java", "services/x"]),
        documents=["src-pid::file/keycloak/A.java"],
    )
    target = await bundle_for_target(_bundle(entry), "tgt-pid", _state(), factory)
    assert stub.count_pattern_reach.await_count == 0
    assert list(target.bundle.knowledge_entries[0].affected_patterns) == ["file/keycloak-bench/A.java", "services/x"]
