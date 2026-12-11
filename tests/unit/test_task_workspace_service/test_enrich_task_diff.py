"""Integration tests for ``EnrichTaskDiff`` (T-WD-006, ADR-034).

Covers the full two-phase enrichment flow with all I/O seams mocked:

* known path → graph.MapPathsToFqn returns FQNs → graph.GetConventionsForPath
  surfaces bound conventions.
* unknown path → MapPathsToFqn returns empty → graph.GetConventions
  loaded once, in-process matcher applies binding_conditions to
  synthesised FQNs → conventions surface with ``provisional=true``.
* mixed bag — both phases active for one diff, dedup across them.
* convention dedup: same convention triggered by tracked + provisional
  binding aggregates files + sets ``any_provisional=true``.
* If-None-Match short-circuit on the enrichment cache.
* graph RPC failure → UNAVAILABLE bubble.
* missing task_id → INVALID_ARGUMENT.
"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock

import grpclib
import pytest
from ai_council_proto.ai_council.agent.v1 import (
    DiffFileEntry,
    GetDiffResponse,
)
from ai_council_proto.ai_council.common.v1 import DegradedSource
from ai_council_proto.ai_council.graph.v1 import (
    ConventionsForPathRequest,
    DomainJsonResponse,
    MapPathsToFqnResponse,
    PathFqnEntry,
    ProjectEntityRequest,
)
from ai_council_proto.ai_council.state.v1 import GetTaskResponse
from ai_council_proto.ai_council.state.v1 import Task as ProtoTask
from ai_council_proto.ai_council.task_workspace.v1 import (
    EnrichTaskDiffRequest,
    EnrichTaskDiffResponse,
    ImpactSummary,
    SmellDelta,
)
from grpclib.const import Status as GRPCStatus
from task_workspace_service.cache import enrichment_cache_key
from task_workspace_service.servicer import TaskWorkspaceServiceImpl

# ---------------------------------------------------------------------------
# Fixtures + helpers (parallel to test_get_task_diff.py for consistency)
# ---------------------------------------------------------------------------


def _task() -> ProtoTask:
    return ProtoTask(
        id="task-uuid",
        user_id="user-uuid",
        project_id="proj-uuid",
        vm_id="vm-uuid",
        branch="feature/x",
        base_commit="deadbeef",
        status="active",
    )


def _state_factory(get_task_resp: GetTaskResponse | Exception):
    stub = MagicMock()
    if isinstance(get_task_resp, BaseException):
        stub.get_task = AsyncMock(side_effect=get_task_resp)
    else:
        # ``get_task`` is invoked twice per ``EnrichTaskDiff`` (once
        # inside ``self.get_task_diff`` and once at the project_id
        # lookup).  ``return_value`` survives multiple awaits — same
        # response each call.
        stub.get_task = AsyncMock(return_value=get_task_resp)
    return lambda: stub


def _graph_factory(
    *,
    map_resp: MapPathsToFqnResponse | None = None,
    map_exc: Exception | None = None,
    conv_for_path: dict[str, list[dict]] | None = None,
    conv_for_path_exc: Exception | None = None,
    all_conventions: list[dict] | None = None,
    all_conventions_exc: Exception | None = None,
):
    stub = MagicMock()
    if map_exc is not None:
        stub.map_paths_to_fqn = AsyncMock(side_effect=map_exc)
    else:
        stub.map_paths_to_fqn = AsyncMock(
            return_value=map_resp or MapPathsToFqnResponse(entries=[]),
        )

    async def fake_path_conventions(
        req: ConventionsForPathRequest, **_kwargs: object,
    ) -> DomainJsonResponse:
        if conv_for_path_exc is not None:
            raise conv_for_path_exc
        body = (conv_for_path or {}).get(req.file_path, [])
        return DomainJsonResponse(json_payload=json.dumps(body))

    stub.get_conventions_for_path = AsyncMock(side_effect=fake_path_conventions)

    async def fake_all_conventions(_req: object, **_kwargs: object) -> DomainJsonResponse:
        if all_conventions_exc is not None:
            raise all_conventions_exc
        return DomainJsonResponse(json_payload=json.dumps(all_conventions or []))

    stub.get_conventions = AsyncMock(side_effect=fake_all_conventions)

    # T-WD-011 — EnrichTaskDiff v2 surface.  Default to empty payloads
    # so existing tests don't have to opt into the new RPCs; tests
    # exercising the v2 path attach their own AsyncMock side_effect
    # via ``stub.get_smells = ...`` after construction.
    stub.get_smells = AsyncMock(
        return_value=DomainJsonResponse(json_payload=json.dumps([])),
    )
    stub.get_impact = AsyncMock(
        return_value=DomainJsonResponse(json_payload=json.dumps({})),
    )
    return lambda: stub


def _agent_response(
    *,
    files: list[DiffFileEntry] | None = None,
    head_sha: str = "abc1234",
    working_tree_hash: str = "wt5678",
) -> GetDiffResponse:
    if files is None:
        files = [
            DiffFileEntry(
                path="src/foo.py",
                lines_added=3,
                lines_removed=1,
                is_untracked=False,
            ),
        ]
    return GetDiffResponse(
        diff="diff body",
        files_changed=len(files),
        lines_added=sum(f.lines_added for f in files),
        lines_removed=sum(f.lines_removed for f in files),
        head_sha=head_sha,
        working_tree_hash=working_tree_hash,
        files=files,
    )


def _make_servicer(
    *,
    cache: MagicMock,
    repo: MagicMock,
    state_factory,
    graph_factory,
    monkeypatch: pytest.MonkeyPatch,
    agent_response: GetDiffResponse | None = None,
) -> TaskWorkspaceServiceImpl:
    if agent_response is not None:
        async def fake_dispatch(**_kwargs: object) -> GetDiffResponse:
            return agent_response
        monkeypatch.setattr(
            "task_workspace_service.servicer.dispatch_get_diff_for_task",
            fake_dispatch,
        )
    return TaskWorkspaceServiceImpl(
        repository=repo,
        cache=cache,
        state_stub_factory=state_factory,
        graph_stub_factory=graph_factory,
    )


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestValidation:
    async def test_missing_task_id_invalid_argument(
        self, cache_mock, repo_mock,
    ) -> None:
        servicer = TaskWorkspaceServiceImpl(
            repository=repo_mock,
            cache=cache_mock,
            state_stub_factory=_state_factory(GetTaskResponse(task=_task())),
            graph_stub_factory=_graph_factory(),
        )
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.enrich_task_diff(EnrichTaskDiffRequest(task_id=""))
        assert exc_info.value.status == GRPCStatus.INVALID_ARGUMENT


# ---------------------------------------------------------------------------
# Phase 1 — known path
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestPhaseOneKnownPath:
    async def test_known_path_surfaces_bound_conventions(
        self, cache_mock, repo_mock, monkeypatch,
    ) -> None:
        agent_resp = _agent_response()  # changed file: src/foo.py
        graph_factory = _graph_factory(
            map_resp=MapPathsToFqnResponse(entries=[
                PathFqnEntry(path="src/foo.py", fqns=["proj-uuid::module/src.foo"]),
            ]),
            conv_for_path={
                "src/foo.py": [
                    {
                        "fqn": "proj-uuid::convention/no-smart-api-gateway",
                        "name": "no-smart-api-gateway",
                        "severity": "must",
                        "description": "thin proxy only",
                    },
                ],
            },
        )
        servicer = _make_servicer(
            cache=cache_mock,
            repo=repo_mock,
            state_factory=_state_factory(GetTaskResponse(task=_task())),
            graph_factory=graph_factory,
            monkeypatch=monkeypatch,
            agent_response=agent_resp,
        )

        resp = await servicer.enrich_task_diff(
            EnrichTaskDiffRequest(task_id="task-uuid"),
        )

        assert resp.not_modified is False
        assert resp.head_sha == "abc1234"
        assert resp.working_tree_hash == "wt5678"
        assert resp.etag == enrichment_cache_key(
            "task-uuid", "abc1234", "wt5678",
        )
        assert len(resp.file_to_fqn) == 1
        only = resp.file_to_fqn[0]
        assert only.path == "src/foo.py"
        assert list(only.fqns) == ["proj-uuid::module/src.foo"]
        assert only.provisional is False
        # Bound convention surfaces — NOT provisional.
        assert len(resp.applicable_conventions) == 1
        conv = resp.applicable_conventions[0]
        assert conv.convention_fqn == "proj-uuid::convention/no-smart-api-gateway"
        assert conv.name == "no-smart-api-gateway"
        assert conv.severity == "must"
        assert list(conv.files) == ["src/foo.py"]
        assert conv.any_provisional is False

    async def test_known_path_with_no_bound_conventions(
        self, cache_mock, repo_mock, monkeypatch,
    ) -> None:
        agent_resp = _agent_response()
        graph_factory = _graph_factory(
            map_resp=MapPathsToFqnResponse(entries=[
                PathFqnEntry(path="src/foo.py", fqns=["proj-uuid::module/src.foo"]),
            ]),
            conv_for_path={"src/foo.py": []},
        )
        servicer = _make_servicer(
            cache=cache_mock,
            repo=repo_mock,
            state_factory=_state_factory(GetTaskResponse(task=_task())),
            graph_factory=graph_factory,
            monkeypatch=monkeypatch,
            agent_response=agent_resp,
        )

        resp = await servicer.enrich_task_diff(
            EnrichTaskDiffRequest(task_id="task-uuid"),
        )

        assert resp.file_to_fqn[0].provisional is False
        assert list(resp.applicable_conventions) == []


# ---------------------------------------------------------------------------
# Phase 2 — unknown path
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestPhaseTwoUnknownPath:
    async def test_untracked_path_with_matching_convention_provisional(
        self, cache_mock, repo_mock, monkeypatch,
    ) -> None:
        agent_resp = _agent_response(files=[
            DiffFileEntry(
                path="src/brand_new.py",
                lines_added=10,
                lines_removed=0,
                is_untracked=True,
            ),
        ])
        # MapPathsToFqn returns empty — the file isn't in the graph yet.
        graph_factory = _graph_factory(
            map_resp=MapPathsToFqnResponse(entries=[
                PathFqnEntry(path="src/brand_new.py", fqns=[]),
            ]),
            all_conventions=[
                {
                    "fqn": "proj-uuid::convention/python-module-naming",
                    "name": "python-module-naming",
                    "severity": "should",
                    "description": "snake_case module names",
                    "enabled": True,
                    "binding_conditions": {
                        "operator": "AND",
                        "conditions": [
                            {"type": "fqn_match", "pattern": "module/src"},
                            {"type": "node_type_match", "labels": ["PythonModule"]},
                        ],
                    },
                },
            ],
        )
        servicer = _make_servicer(
            cache=cache_mock,
            repo=repo_mock,
            state_factory=_state_factory(GetTaskResponse(task=_task())),
            graph_factory=graph_factory,
            monkeypatch=monkeypatch,
            agent_response=agent_resp,
        )

        resp = await servicer.enrich_task_diff(
            EnrichTaskDiffRequest(task_id="task-uuid"),
        )

        assert resp.file_to_fqn[0].provisional is True
        # Synthesised FQNs surface so the UI has something to show.
        assert any(
            "brand_new" in fqn for fqn in resp.file_to_fqn[0].fqns
        )
        assert len(resp.applicable_conventions) == 1
        conv = resp.applicable_conventions[0]
        assert conv.name == "python-module-naming"
        assert conv.any_provisional is True

    async def test_untracked_path_with_no_matching_convention(
        self, cache_mock, repo_mock, monkeypatch,
    ) -> None:
        agent_resp = _agent_response(files=[
            DiffFileEntry(
                path="docs/notes.md",
                lines_added=5,
                lines_removed=0,
                is_untracked=True,
            ),
        ])
        graph_factory = _graph_factory(
            map_resp=MapPathsToFqnResponse(entries=[
                PathFqnEntry(path="docs/notes.md", fqns=[]),
            ]),
            all_conventions=[
                {
                    "fqn": "proj-uuid::convention/python-only",
                    "name": "python-only",
                    "severity": "should",
                    "description": "applies to Python files",
                    "enabled": True,
                    "binding_conditions": {
                        "operator": "AND",
                        "conditions": [
                            {"type": "node_type_match", "labels": ["PythonModule"]},
                        ],
                    },
                },
            ],
        )
        servicer = _make_servicer(
            cache=cache_mock,
            repo=repo_mock,
            state_factory=_state_factory(GetTaskResponse(task=_task())),
            graph_factory=graph_factory,
            monkeypatch=monkeypatch,
            agent_response=agent_resp,
        )

        resp = await servicer.enrich_task_diff(
            EnrichTaskDiffRequest(task_id="task-uuid"),
        )

        assert resp.file_to_fqn[0].provisional is True
        assert list(resp.applicable_conventions) == []


# ---------------------------------------------------------------------------
# Mixed-bag dedup
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestMixedBag:
    async def test_same_convention_via_known_and_unknown_dedupes(
        self, cache_mock, repo_mock, monkeypatch,
    ) -> None:
        # One known file (bound) + one unknown file (matches via
        # synthesised FQN).  Expect ONE convention entry covering both
        # files, with any_provisional=True because at least one binding
        # is provisional.
        agent_resp = _agent_response(files=[
            DiffFileEntry(
                path="src/foo.py", lines_added=1, lines_removed=0,
                is_untracked=False,
            ),
            DiffFileEntry(
                path="src/brand_new.py", lines_added=2, lines_removed=0,
                is_untracked=True,
            ),
        ])
        graph_factory = _graph_factory(
            map_resp=MapPathsToFqnResponse(entries=[
                PathFqnEntry(path="src/foo.py", fqns=["proj-uuid::module/src.foo"]),
                PathFqnEntry(path="src/brand_new.py", fqns=[]),
            ]),
            conv_for_path={
                "src/foo.py": [
                    {
                        "fqn": "proj-uuid::convention/python-module-naming",
                        "name": "python-module-naming",
                        "severity": "should",
                        "description": "snake_case",
                    },
                ],
            },
            all_conventions=[
                {
                    "fqn": "proj-uuid::convention/python-module-naming",
                    "name": "python-module-naming",
                    "severity": "should",
                    "description": "snake_case",
                    "enabled": True,
                    "binding_conditions": {
                        "operator": "AND",
                        "conditions": [
                            {"type": "fqn_match", "pattern": "module/src"},
                        ],
                    },
                },
            ],
        )
        servicer = _make_servicer(
            cache=cache_mock,
            repo=repo_mock,
            state_factory=_state_factory(GetTaskResponse(task=_task())),
            graph_factory=graph_factory,
            monkeypatch=monkeypatch,
            agent_response=agent_resp,
        )

        resp = await servicer.enrich_task_diff(
            EnrichTaskDiffRequest(task_id="task-uuid"),
        )

        assert len(resp.applicable_conventions) == 1
        conv = resp.applicable_conventions[0]
        assert sorted(conv.files) == ["src/brand_new.py", "src/foo.py"]
        assert conv.any_provisional is True


# ---------------------------------------------------------------------------
# Caching
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestEnrichmentCaching:
    async def test_etag_hit_returns_not_modified_without_dispatch(
        self, cache_mock, repo_mock,
    ) -> None:
        etag = enrichment_cache_key("task-uuid", "abc1234", "wt5678")
        # A cached body with every v2 field set, so the assertions below can tell
        # "suppressed" from "never had one".
        cached = EnrichTaskDiffResponse(
            head_sha="abc1234",
            working_tree_hash="wt5678",
            etag=etag,
            smells_delta=[SmellDelta(smell_type="long_method", severity="high")],
            impact_summary=ImpactSummary(affected_entities_count=7, total_dependent_count=1),
            degraded=[DegradedSource(kind="smells_delta", target="p", detail="x")],
        )
        cache_mock._enrich_store[etag] = cached  # noqa: SLF001
        # NEITHER state-service NOR graph-service should be called.
        servicer = TaskWorkspaceServiceImpl(
            repository=repo_mock,
            cache=cache_mock,
            state_stub_factory=_state_factory(
                RuntimeError("state should not be called"),
            ),
            graph_stub_factory=_graph_factory(),
        )

        resp = await servicer.enrich_task_diff(
            EnrichTaskDiffRequest(task_id="task-uuid", if_none_match=etag),
        )

        assert resp.not_modified is True
        assert list(resp.file_to_fqn) == []
        assert list(resp.applicable_conventions) == []
        assert resp.etag == etag
        # The etag-cache answer is identity only: no body and no degraded markers.
        # Who relies on that shape: knowledge/note/7edf9e3947784a98984ec5784a5278ff
        assert list(resp.smells_delta) == []
        assert resp.impact_summary.affected_entities_count == 0
        assert list(resp.degraded) == []

    async def test_cache_set_after_full_compute(
        self, cache_mock, repo_mock, monkeypatch,
    ) -> None:
        agent_resp = _agent_response()
        graph_factory = _graph_factory(
            map_resp=MapPathsToFqnResponse(entries=[
                PathFqnEntry(path="src/foo.py", fqns=["proj-uuid::module/src.foo"]),
            ]),
            conv_for_path={"src/foo.py": []},
        )
        servicer = _make_servicer(
            cache=cache_mock,
            repo=repo_mock,
            state_factory=_state_factory(GetTaskResponse(task=_task())),
            graph_factory=graph_factory,
            monkeypatch=monkeypatch,
            agent_response=agent_resp,
        )

        await servicer.enrich_task_diff(
            EnrichTaskDiffRequest(task_id="task-uuid"),
        )

        etag = enrichment_cache_key("task-uuid", "abc1234", "wt5678")
        assert etag in cache_mock._enrich_store  # noqa: SLF001
        cached = cache_mock._enrich_store[etag]  # noqa: SLF001
        # Cached payload carries the full body (not the suppressed shape).
        assert len(cached.file_to_fqn) == 1
        assert cached.not_modified is False


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestErrors:
    async def test_graph_map_paths_failure_yields_unavailable(
        self, cache_mock, repo_mock, monkeypatch,
    ) -> None:
        graph_factory = _graph_factory(
            map_exc=grpclib.GRPCError(GRPCStatus.UNAVAILABLE, "graph down"),
        )
        servicer = _make_servicer(
            cache=cache_mock,
            repo=repo_mock,
            state_factory=_state_factory(GetTaskResponse(task=_task())),
            graph_factory=graph_factory,
            monkeypatch=monkeypatch,
            agent_response=_agent_response(),
        )
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.enrich_task_diff(
                EnrichTaskDiffRequest(task_id="task-uuid"),
            )
        assert exc_info.value.status == GRPCStatus.UNAVAILABLE


# ---------------------------------------------------------------------------
# T-WD-011 — EnrichTaskDiff v2 (smells_delta + impact_summary)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestEnrichmentV2:
    """Verify smell-delta filtering by touched scope + impact aggregation.

    Scope semantics under test (MVP):
      * smell included iff its file_path ∈ changed_paths OR its
        entity_fqn ∈ affected_fqns (non-provisional only).
      * impact summary aggregates dependents across affected FQNs;
        max_transitive flags the worst single-entity blast radius.
      * graph failures on either RPC degrade gracefully — v2 fields
        come back empty, the v1 surface still renders.
    """

    async def test_smell_in_touched_file_surfaces_in_delta(
        self, cache_mock, repo_mock, monkeypatch,
    ) -> None:
        agent_resp = _agent_response()  # changed file: src/foo.py
        graph_factory = _graph_factory(
            map_resp=MapPathsToFqnResponse(entries=[
                PathFqnEntry(path="src/foo.py", fqns=["proj-uuid::module/src.foo"]),
            ]),
        )
        # Replace the no-op smells stub with a feed of two rows: one
        # in the touched scope (file_path match) + one outside.
        graph_stub = graph_factory()

        async def fake_smells(*_args: object, **_kwargs: object) -> DomainJsonResponse:
            return DomainJsonResponse(json_payload=json.dumps([
                {
                    "type": "god_class",
                    "severity": "high",
                    "description": "too big",
                    "file_path": "src/foo.py",
                    "entity_fqn": "proj-uuid::module/src.foo",
                },
                {
                    "type": "duplicated_code",
                    "severity": "medium",
                    "description": "dup",
                    "file_path": "src/other.py",
                    "entity_fqn": "proj-uuid::module/src.other",
                },
            ]))
        graph_stub.get_smells = AsyncMock(side_effect=fake_smells)

        servicer = _make_servicer(
            cache=cache_mock, repo=repo_mock,
            state_factory=_state_factory(GetTaskResponse(task=_task())),
            graph_factory=lambda: graph_stub,
            monkeypatch=monkeypatch,
            agent_response=agent_resp,
        )
        resp = await servicer.enrich_task_diff(
            EnrichTaskDiffRequest(task_id="task-uuid"),
        )

        assert len(resp.smells_delta) == 1
        out = resp.smells_delta[0]
        assert out.smell_type == "god_class"
        assert out.severity == "high"
        assert out.file_path == "src/foo.py"
        assert out.entity_fqn == "proj-uuid::module/src.foo"

    async def test_smell_matched_by_entity_fqn_when_path_differs(
        self, cache_mock, repo_mock, monkeypatch,
    ) -> None:
        """A smell whose ``file_path`` is empty / unrelated still
        surfaces when its ``entity_fqn`` is in the affected FQN set."""
        agent_resp = _agent_response()
        graph_factory = _graph_factory(
            map_resp=MapPathsToFqnResponse(entries=[
                PathFqnEntry(
                    path="src/foo.py", fqns=["proj-uuid::module/src.foo"],
                ),
            ]),
        )
        graph_stub = graph_factory()

        async def fake_smells(*_a: object, **_k: object) -> DomainJsonResponse:
            return DomainJsonResponse(json_payload=json.dumps([
                {
                    "type": "long_method",
                    "severity": "medium",
                    "description": "too long",
                    "file_path": "",
                    "entity_fqn": "proj-uuid::module/src.foo",
                },
            ]))
        graph_stub.get_smells = AsyncMock(side_effect=fake_smells)

        servicer = _make_servicer(
            cache=cache_mock, repo=repo_mock,
            state_factory=_state_factory(GetTaskResponse(task=_task())),
            graph_factory=lambda: graph_stub,
            monkeypatch=monkeypatch,
            agent_response=agent_resp,
        )
        resp = await servicer.enrich_task_diff(
            EnrichTaskDiffRequest(task_id="task-uuid"),
        )
        assert len(resp.smells_delta) == 1
        assert resp.smells_delta[0].entity_fqn == "proj-uuid::module/src.foo"

    async def test_impact_summary_aggregates_dependents(
        self, cache_mock, repo_mock, monkeypatch,
    ) -> None:
        agent_resp = _agent_response(files=[
            DiffFileEntry(path="src/foo.py", lines_added=1, lines_removed=0),
            DiffFileEntry(path="src/bar.py", lines_added=1, lines_removed=0),
        ])
        graph_factory = _graph_factory(
            map_resp=MapPathsToFqnResponse(entries=[
                PathFqnEntry(
                    path="src/foo.py", fqns=["proj::module/src.foo"],
                ),
                PathFqnEntry(
                    path="src/bar.py", fqns=["proj::module/src.bar"],
                ),
            ]),
        )
        graph_stub = graph_factory()

        # Per-FQN impact: foo has {a, b}, bar has {b, c}.  Dedup → 3.
        # transitive_dependents_count: foo=10, bar=5 → max=10.
        impact_by_fqn = {
            "proj::module/src.foo": {
                "dependents": [{"fqn": "a"}, {"fqn": "b"}],
                "transitive_dependents_count": 10,
            },
            "proj::module/src.bar": {
                "dependents": [{"fqn": "b"}, {"fqn": "c"}],
                "transitive_dependents_count": 5,
            },
        }

        async def fake_impact(
            req: ProjectEntityRequest, **_k: object,
        ) -> DomainJsonResponse:
            return DomainJsonResponse(
                json_payload=json.dumps(impact_by_fqn.get(req.fqn, {})),
            )
        graph_stub.get_impact = AsyncMock(side_effect=fake_impact)

        servicer = _make_servicer(
            cache=cache_mock, repo=repo_mock,
            state_factory=_state_factory(GetTaskResponse(task=_task())),
            graph_factory=lambda: graph_stub,
            monkeypatch=monkeypatch,
            agent_response=agent_resp,
        )
        resp = await servicer.enrich_task_diff(
            EnrichTaskDiffRequest(task_id="task-uuid"),
        )
        assert resp.impact_summary.affected_entities_count == 2
        assert resp.impact_summary.total_dependent_count == 3
        assert resp.impact_summary.max_transitive_dependents == 10

    async def test_provisional_bindings_excluded_from_impact(
        self, cache_mock, repo_mock, monkeypatch,
    ) -> None:
        """Provisional bindings (file is brand-new, not in graph) carry
        synthetic FQNs that wouldn't resolve in graph.GetImpact.  The
        v2 path filters them out so we don't waste RPCs and don't
        inflate the affected_entities_count with bogus rows."""
        agent_resp = _agent_response()  # only src/foo.py
        graph_factory = _graph_factory(
            # MapPathsToFqn returns NO entries → file is provisional.
            map_resp=MapPathsToFqnResponse(entries=[]),
        )
        graph_stub = graph_factory()
        # Sentinel: if get_impact gets called we know the filter broke.
        graph_stub.get_impact = AsyncMock(
            return_value=DomainJsonResponse(json_payload=json.dumps({})),
        )

        servicer = _make_servicer(
            cache=cache_mock, repo=repo_mock,
            state_factory=_state_factory(GetTaskResponse(task=_task())),
            graph_factory=lambda: graph_stub,
            monkeypatch=monkeypatch,
            agent_response=agent_resp,
        )
        resp = await servicer.enrich_task_diff(
            EnrichTaskDiffRequest(task_id="task-uuid"),
        )
        assert resp.impact_summary.affected_entities_count == 0
        graph_stub.get_impact.assert_not_awaited()

    async def test_smell_graph_failure_degrades_to_empty_delta(
        self, cache_mock, repo_mock, monkeypatch,
    ) -> None:
        """A transient graph failure on get_smells must NOT take the
        whole enrichment with it — the v1 surface (file_to_fqn +
        applicable_conventions) is the load-bearing one."""
        agent_resp = _agent_response()
        graph_factory = _graph_factory(
            map_resp=MapPathsToFqnResponse(entries=[
                PathFqnEntry(
                    path="src/foo.py", fqns=["proj::module/src.foo"],
                ),
            ]),
        )
        graph_stub = graph_factory()
        graph_stub.get_smells = AsyncMock(
            side_effect=grpclib.GRPCError(
                grpclib.const.Status.UNAVAILABLE, "graph down",
            ),
        )

        servicer = _make_servicer(
            cache=cache_mock, repo=repo_mock,
            state_factory=_state_factory(GetTaskResponse(task=_task())),
            graph_factory=lambda: graph_stub,
            monkeypatch=monkeypatch,
            agent_response=agent_resp,
        )
        resp = await servicer.enrich_task_diff(
            EnrichTaskDiffRequest(task_id="task-uuid"),
        )
        # v1 surface still rendered.
        assert len(resp.file_to_fqn) == 1
        # v2 surface degraded silently.
        assert resp.smells_delta == []

    async def test_v2_fields_round_trip_through_cache(
        self, cache_mock, repo_mock, monkeypatch,
    ) -> None:
        """A second enrichment call with matching If-None-Match
        short-circuits BEFORE recomputing.  v2 fields are returned as
        empty in the not-modified shape (the cache holds the full
        body), mirroring v1's `file_to_fqn=[]` behaviour."""
        agent_resp = _agent_response()
        graph_factory = _graph_factory(
            map_resp=MapPathsToFqnResponse(entries=[
                PathFqnEntry(
                    path="src/foo.py", fqns=["proj::module/src.foo"],
                ),
            ]),
        )
        graph_stub = graph_factory()

        async def fake_smells(*_a: object, **_k: object) -> DomainJsonResponse:
            return DomainJsonResponse(json_payload=json.dumps([
                {
                    "type": "god_class", "severity": "high",
                    "description": "x", "file_path": "src/foo.py",
                    "entity_fqn": "proj::module/src.foo",
                },
            ]))
        graph_stub.get_smells = AsyncMock(side_effect=fake_smells)

        servicer = _make_servicer(
            cache=cache_mock, repo=repo_mock,
            state_factory=_state_factory(GetTaskResponse(task=_task())),
            graph_factory=lambda: graph_stub,
            monkeypatch=monkeypatch,
            agent_response=agent_resp,
        )
        first = await servicer.enrich_task_diff(
            EnrichTaskDiffRequest(task_id="task-uuid"),
        )
        assert len(first.smells_delta) == 1

        # Second call with the matching etag short-circuits.
        second = await servicer.enrich_task_diff(
            EnrichTaskDiffRequest(
                task_id="task-uuid",
                if_none_match=first.etag,
            ),
        )
        assert second.not_modified is True
        # Suppressed shape — empty v2 fields, identity preserved.
        assert second.smells_delta == []
        assert second.head_sha == first.head_sha


# ---------------------------------------------------------------------------
# AF-370 — the reader's branch reaches the convention lookup
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestTheTaskBranchReachesTheConventionLookup:
    """A workspace task is on a branch BY CONSTRUCTION, and this servicer
    already holds the task record at the exact line that fetches its
    conventions — ``enrich_task_diff`` calls ``_fetch_task`` for
    ``project_id`` and then walks the paths.

    ``ConventionsForPathRequest`` has carried ``branch``/``repo_id`` since
    ADR-061 B2, graph-service reads them (``servicer.get_conventions_for_path``
    consults ``branch_scoped_reads`` and resolves the read layers), and the
    domain's ``_candidate_fqns`` accepts the resulting ``scopes`` — its
    docstring says outright that layer-aware delivery "arrives with the
    callers that know the reader's branch". This is such a caller, and it
    was dropping the value it already had.

    The failure is silent in the way this project has now recorded four
    times: conventions still arrive, just not the ones bound to entities in
    the branch overlay, and the answer reads as "no rule applies".
    """

    async def test_the_branch_is_sent_on_every_path(
        self, cache_mock, repo_mock, monkeypatch,
    ) -> None:
        """Several paths are walked in one enrichment, so threading the
        branch into the first alone would be invisible to a single-file
        test — the same trap the rag-service plumbing tests named.
        """
        agent_resp = _agent_response(files=[
            DiffFileEntry(path="src/foo.py", lines_added=3, lines_removed=1,
                          is_untracked=False),
            DiffFileEntry(path="src/bar.py", lines_added=2, lines_removed=0,
                          is_untracked=False),
        ])
        graph_factory = _graph_factory(
            map_resp=MapPathsToFqnResponse(entries=[
                PathFqnEntry(path="src/foo.py", fqns=["proj-uuid::module/src.foo"]),
                PathFqnEntry(path="src/bar.py", fqns=["proj-uuid::module/src.bar"]),
            ]),
            conv_for_path={"src/foo.py": [], "src/bar.py": []},
        )
        stub = graph_factory()
        servicer = _make_servicer(
            cache=cache_mock,
            repo=repo_mock,
            state_factory=_state_factory(GetTaskResponse(task=_task())),
            graph_factory=lambda: stub,
            monkeypatch=monkeypatch,
            agent_response=agent_resp,
        )

        await servicer.enrich_task_diff(EnrichTaskDiffRequest(task_id="task-uuid"))

        sent = [call.args[0] for call in stub.get_conventions_for_path.await_args_list]
        assert len(sent) == 2, "control: both known paths asked for conventions"
        assert {req.file_path for req in sent} == {"src/foo.py", "src/bar.py"}
        assert [req.branch for req in sent] == ["feature/x", "feature/x"]

    async def test_a_task_with_no_branch_sends_no_branch(
        self, cache_mock, repo_mock, monkeypatch,
    ) -> None:
        """``Task.branch`` is empty until CloneRepo resolves the tip on the
        VM (state.proto says so at the field). Empty must travel as empty:
        the base view is what a reader without a branch is owed, and
        substituting anything here would be a guess about where the work
        lives — the defect AF-345 closed on the write side.
        """
        task = _task()
        task.branch = ""
        agent_resp = _agent_response()
        graph_factory = _graph_factory(
            map_resp=MapPathsToFqnResponse(entries=[
                PathFqnEntry(path="src/foo.py", fqns=["proj-uuid::module/src.foo"]),
            ]),
            conv_for_path={"src/foo.py": []},
        )
        stub = graph_factory()
        servicer = _make_servicer(
            cache=cache_mock,
            repo=repo_mock,
            state_factory=_state_factory(GetTaskResponse(task=task)),
            graph_factory=lambda: stub,
            monkeypatch=monkeypatch,
            agent_response=agent_resp,
        )

        await servicer.enrich_task_diff(EnrichTaskDiffRequest(task_id="task-uuid"))

        sent = [call.args[0] for call in stub.get_conventions_for_path.await_args_list]
        assert len(sent) == 1, "control: the known path still asked for conventions"
        assert sent[0].branch == ""
