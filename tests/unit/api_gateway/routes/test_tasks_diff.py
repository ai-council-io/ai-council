"""Tests for ``GET /tasks/{id}/diff`` + ``GET /tasks/{id}/diff/enrichment``
thin proxies (T-WD-007, ADR-034).

Mirrors the testing pattern of ``/commit`` / ``/suggest-commit-message`` —
state-service is mocked for the owner gate, ``pool.task_workspace`` for
the actual backend call.  No business logic asserted here; that lives
in task-workspace-service tests.  The gateway's contract is purely:

* auth (401), ownership (403), VM attachment (409), task lookup (404).
* If-None-Match header threads through to the proto request.
* gRPC status → HTTP status mapping (NOT_FOUND, UNAVAILABLE, etc.).
* Response field passthrough (no body shape mutations).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from unittest.mock import AsyncMock, MagicMock

import grpclib
import pytest
from api_gateway.main import GLOBAL_DEPENDENCIES
from api_gateway.routes.tasks import router
from fastapi import FastAPI, Request
from grpclib.const import Status as GRPCStatus
from httpx import ASGITransport, AsyncClient

# ---------------------------------------------------------------------------
# Test doubles — match the betterproto attribute surface the route reads.
# ---------------------------------------------------------------------------


@dataclass
class _ProtoTask:
    id: str = "11111111-1111-4111-8111-111111111111"
    user_id: str = "user-1"
    project_id: str = "project-1"
    vm_id: str = "vm-1"
    branch: str = "main"
    base_commit: str = "deadbeef"
    stand_path: str = ""
    status: str = "active"
    backend_config_json: str = "{}"
    created_at: int = 1_700_000_000
    updated_at: int = 1_700_000_000
    name: str = ""


@dataclass
class _GetTaskResp:
    task: _ProtoTask = field(default_factory=_ProtoTask)


@dataclass
class _ProtoDiffFile:
    path: str = "src/foo.py"
    old_path: str = ""
    change_type: str = "MODIFIED"
    lines_added: int = 3
    lines_removed: int = 1
    is_untracked: bool = False
    # Non-zero only for an untracked directory the agent listed but did not
    # expand; the gateway passes it straight through so the UI can keep that
    # row out of the commit.
    collapsed_file_count: int = 0
    # Mirrors DiffFile.in_working_tree (proto field 8) — True means the file
    # differs from HEAD right now. Default True keeps the legacy fixtures
    # meaning what they always meant: uncommitted working-tree work.
    in_working_tree: bool = True


@dataclass
class _ProtoTaskCommit:
    """Mirrors ``TaskCommit`` — one local commit with the files it touched."""

    sha: str = "c0ffee1234567890"
    subject: str = "feat: land the thing"
    author_name: str = "Ada"
    committed_at_unix: int = 1_780_000_000
    lines_added: int = 3
    lines_removed: int = 1
    pushed: bool = False
    repo: str = ""
    files: list[_ProtoDiffFile] = field(
        default_factory=lambda: [_ProtoDiffFile()],
    )
    files_omitted: int = 0


@dataclass
class _ProtoGetTaskDiffResp:
    raw_diff: str = "diff --git a/src/foo.py b/src/foo.py\n+x\n"
    files: list[_ProtoDiffFile] = field(
        default_factory=lambda: [_ProtoDiffFile()],
    )
    files_changed: int = 1
    lines_added: int = 3
    lines_removed: int = 1
    head_sha: str = "abc1234"
    working_tree_hash: str = "wt5678"
    base_commit: str = "deadbeef"
    etag: str = "task_workspace:11111111-1111-4111-8111-111111111111:abc1234:wt5678"
    not_modified: bool = False
    # Mirrors GetTaskDiffResponse.commits_ahead (proto field 11) — -1
    # is the "no upstream / unknown" sentinel surfaced when the task
    # branch isn't tracking a remote, so the default keeps every
    # legacy assertion stable.
    commits_ahead: int = -1
    # Mirrors GetTaskDiffResponse.untracked_omitted (proto field 12) — 0
    # means "the diff is whole", which is the normal case every existing
    # assertion assumes.
    untracked_omitted: int = 0
    # Mirrors GetTaskDiffResponse.commits_ahead_basis (proto field 13) —
    # "unknown" is the honest default beside a ``commits_ahead`` of -1: the
    # count could not be taken, which is NOT the same as zero.
    commits_ahead_basis: str = "unknown"
    commits: list[_ProtoTaskCommit] = field(default_factory=list)
    commits_omitted: int = 0


@dataclass
class _ProtoFileFqnBinding:
    path: str = "src/foo.py"
    fqns: list[str] = field(
        default_factory=lambda: ["project-1::module/src.foo"],
    )
    provisional: bool = False


@dataclass
class _ProtoApplicableConvention:
    convention_fqn: str = "project-1::convention/no-smart-api-gateway"
    name: str = "no-smart-api-gateway"
    severity: str = "must"
    description: str = "thin proxy only"
    files: list[str] = field(default_factory=lambda: ["src/foo.py"])
    any_provisional: bool = False


@dataclass
class _ProtoSmellDelta:
    smell_type: str = "god_class"
    severity: str = "high"
    description: str = "too many responsibilities"
    file_path: str = "src/foo.py"
    entity_fqn: str = "project-1::python_class/src.foo.Foo"


@dataclass
class _ProtoImpactSummary:
    affected_entities_count: int = 2
    total_dependent_count: int = 7
    max_transitive_dependents: int = 5


@dataclass
class _ProtoDegradedSource:
    kind: str = "smells_delta"
    target: str = "project-1"
    detail: str = "connection refused"


@dataclass
class _ProtoEnrichTaskDiffResp:
    file_to_fqn: list[_ProtoFileFqnBinding] = field(
        default_factory=lambda: [_ProtoFileFqnBinding()],
    )
    applicable_conventions: list[_ProtoApplicableConvention] = field(
        default_factory=lambda: [_ProtoApplicableConvention()],
    )
    head_sha: str = "abc1234"
    working_tree_hash: str = "wt5678"
    etag: str = "task_workspace:11111111-1111-4111-8111-111111111111:abc1234:wt5678:enrichment"
    not_modified: bool = False
    # EnrichTaskDiff v2 + declared degradation. This stand-in is a BELIEF about the
    # proto; `test_enrichment_survives_the_gateway.py` is what checks the belief against
    # the real message, field by field.
    smells_delta: list[_ProtoSmellDelta] = field(
        default_factory=lambda: [_ProtoSmellDelta()],
    )
    impact_summary: _ProtoImpactSummary = field(default_factory=_ProtoImpactSummary)
    degraded: list[_ProtoDegradedSource] = field(default_factory=list)


# ---------------------------------------------------------------------------
# App-builder
# ---------------------------------------------------------------------------


def _make_app(
    *,
    get_task_return: _GetTaskResp | None = None,
    get_task_exc: BaseException | None = None,
    diff_return: _ProtoGetTaskDiffResp | None = None,
    diff_exc: BaseException | None = None,
    enrichment_return: _ProtoEnrichTaskDiffResp | None = None,
    enrichment_exc: BaseException | None = None,
    user_id: str | None = "user-1",
) -> tuple[FastAPI, MagicMock]:
    # Mirror prod app construction (global dependencies) so the tests
    # exercise the same dependency chain requests hit in production.
    app = FastAPI(dependencies=GLOBAL_DEPENDENCIES)
    pool = MagicMock()

    state = AsyncMock()
    state.get_task = AsyncMock(
        return_value=get_task_return or _GetTaskResp(),
        side_effect=get_task_exc,
    )
    pool.state = state

    task_ws = AsyncMock()
    task_ws.get_task_diff = AsyncMock(
        return_value=diff_return or _ProtoGetTaskDiffResp(),
        side_effect=diff_exc,
    )
    task_ws.enrich_task_diff = AsyncMock(
        return_value=enrichment_return or _ProtoEnrichTaskDiffResp(),
        side_effect=enrichment_exc,
    )
    pool.task_workspace = task_ws

    pool.record_success = MagicMock()
    pool.record_failure = MagicMock()
    app.state.grpc_pool = pool

    if user_id is not None:
        @app.middleware("http")
        async def _fake_auth(request: Request, call_next):  # type: ignore[no-untyped-def]
            request.state.user_id = user_id
            return await call_next(request)

    app.include_router(router)
    return app, pool


async def _client(app: FastAPI) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


# ---------------------------------------------------------------------------
# GET /tasks/{id}/diff
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestGetTaskDiff:
    async def test_happy_path_passes_fields_through(self) -> None:
        app, pool = _make_app()
        async with await _client(app) as client:
            resp = await client.get("/api/v1/tasks/11111111-1111-4111-8111-111111111111/diff")
        assert resp.status_code == 200
        body = resp.json()
        assert body["raw_diff"].startswith("diff --git")
        assert body["files_changed"] == 1
        assert body["head_sha"] == "abc1234"
        assert body["working_tree_hash"] == "wt5678"
        assert body["etag"] == "task_workspace:11111111-1111-4111-8111-111111111111:abc1234:wt5678"
        assert body["not_modified"] is False
        assert len(body["files"]) == 1
        assert body["files"][0]["path"] == "src/foo.py"
        assert body["files"][0]["change_type"] == "MODIFIED"
        # Backend was called exactly once.
        pool.task_workspace.get_task_diff.assert_awaited_once()

    async def test_default_query_params_are_sent(self) -> None:
        app, pool = _make_app()
        async with await _client(app) as client:
            await client.get("/api/v1/tasks/11111111-1111-4111-8111-111111111111/diff")
        sent = pool.task_workspace.get_task_diff.await_args.args[0]
        assert sent.task_id == "11111111-1111-4111-8111-111111111111"
        assert sent.include_untracked is True
        assert sent.base_commit == ""
        assert sent.if_none_match == ""

    async def test_caller_query_params_thread_through(self) -> None:
        app, pool = _make_app()
        async with await _client(app) as client:
            await client.get(
                "/api/v1/tasks/11111111-1111-4111-8111-111111111111/diff",
                params={
                    "include_untracked": "false",
                    "base_commit": "anchor-sha",
                },
            )
        sent = pool.task_workspace.get_task_diff.await_args.args[0]
        assert sent.include_untracked is False
        assert sent.base_commit == "anchor-sha"

    async def test_if_none_match_header_threads_through(self) -> None:
        app, pool = _make_app(
            diff_return=_ProtoGetTaskDiffResp(
                raw_diff="",
                files=[],
                head_sha="abc1234",
                working_tree_hash="wt5678",
                etag="task_workspace:11111111-1111-4111-8111-111111111111:abc1234:wt5678",
                not_modified=True,
            ),
        )
        async with await _client(app) as client:
            resp = await client.get(
                "/api/v1/tasks/11111111-1111-4111-8111-111111111111/diff",
                headers={"If-None-Match": "task_workspace:11111111-1111-4111-8111-111111111111:abc1234:wt5678"},
            )
        sent = pool.task_workspace.get_task_diff.await_args.args[0]
        assert sent.if_none_match == "task_workspace:11111111-1111-4111-8111-111111111111:abc1234:wt5678"
        # not_modified bubbles back as JSON.
        body = resp.json()
        assert body["not_modified"] is True
        assert body["raw_diff"] == ""
        assert body["files"] == []

    async def test_missing_auth_yields_401(self) -> None:
        app, _ = _make_app(user_id=None)
        async with await _client(app) as client:
            resp = await client.get("/api/v1/tasks/11111111-1111-4111-8111-111111111111/diff")
        assert resp.status_code == 401

    async def test_wrong_owner_yields_404(self) -> None:
        app, pool = _make_app(
            get_task_return=_GetTaskResp(task=_ProtoTask(user_id="other-user")),
        )
        async with await _client(app) as client:
            resp = await client.get("/api/v1/tasks/11111111-1111-4111-8111-111111111111/diff")
        assert resp.status_code == 404
        # Backend MUST NOT be called when ownership fails.
        pool.task_workspace.get_task_diff.assert_not_awaited()

    async def test_no_vm_yields_409(self) -> None:
        app, pool = _make_app(
            get_task_return=_GetTaskResp(task=_ProtoTask(vm_id="")),
        )
        async with await _client(app) as client:
            resp = await client.get("/api/v1/tasks/11111111-1111-4111-8111-111111111111/diff")
        assert resp.status_code == 409
        pool.task_workspace.get_task_diff.assert_not_awaited()

    async def test_task_not_found_yields_404(self) -> None:
        app, pool = _make_app(
            get_task_exc=grpclib.GRPCError(GRPCStatus.NOT_FOUND, "task missing"),
        )
        async with await _client(app) as client:
            resp = await client.get("/api/v1/tasks/11111111-1111-4111-8111-111111111111/diff")
        assert resp.status_code == 404
        pool.task_workspace.get_task_diff.assert_not_awaited()

    async def test_backend_unavailable_yields_503(self) -> None:
        app, _ = _make_app(
            diff_exc=grpclib.GRPCError(GRPCStatus.UNAVAILABLE, "agent down"),
        )
        async with await _client(app) as client:
            resp = await client.get("/api/v1/tasks/11111111-1111-4111-8111-111111111111/diff")
        assert resp.status_code == 503
        assert "agent down" in resp.json()["detail"]


# ---------------------------------------------------------------------------
# GET /tasks/{id}/diff/enrichment
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestGetTaskDiffEnrichment:
    async def test_happy_path_passes_fields_through(self) -> None:
        app, pool = _make_app()
        async with await _client(app) as client:
            resp = await client.get("/api/v1/tasks/11111111-1111-4111-8111-111111111111/diff/enrichment")
        assert resp.status_code == 200
        body = resp.json()
        assert body["head_sha"] == "abc1234"
        assert body["etag"] == "task_workspace:11111111-1111-4111-8111-111111111111:abc1234:wt5678:enrichment"
        assert len(body["file_to_fqn"]) == 1
        assert body["file_to_fqn"][0]["path"] == "src/foo.py"
        assert body["file_to_fqn"][0]["fqns"] == ["project-1::module/src.foo"]
        assert body["file_to_fqn"][0]["provisional"] is False
        assert len(body["applicable_conventions"]) == 1
        conv = body["applicable_conventions"][0]
        assert conv["name"] == "no-smart-api-gateway"
        assert conv["severity"] == "must"
        assert conv["files"] == ["src/foo.py"]
        assert conv["any_provisional"] is False
        pool.task_workspace.enrich_task_diff.assert_awaited_once()

    async def test_provisional_binding_passes_through(self) -> None:
        # A file with provisional bindings exercises the «unknown
        # path» path in the backend; the gateway just relays the
        # flag.  Verifies no field collapse on the boundary.
        app, _ = _make_app(
            enrichment_return=_ProtoEnrichTaskDiffResp(
                file_to_fqn=[
                    _ProtoFileFqnBinding(
                        path="src/brand_new.py",
                        fqns=["project-1::module/src.brand_new"],
                        provisional=True,
                    ),
                ],
                applicable_conventions=[
                    _ProtoApplicableConvention(
                        convention_fqn="project-1::convention/python-naming",
                        name="python-naming",
                        severity="should",
                        description="snake_case",
                        files=["src/brand_new.py"],
                        any_provisional=True,
                    ),
                ],
            ),
        )
        async with await _client(app) as client:
            resp = await client.get("/api/v1/tasks/11111111-1111-4111-8111-111111111111/diff/enrichment")
        body = resp.json()
        assert body["file_to_fqn"][0]["provisional"] is True
        assert body["applicable_conventions"][0]["any_provisional"] is True

    async def test_if_none_match_header_threads_through(self) -> None:
        app, pool = _make_app(
            # The servicer's etag-cache answer: identity only.
            enrichment_return=_ProtoEnrichTaskDiffResp(
                file_to_fqn=[],
                applicable_conventions=[],
                etag="task_workspace:11111111-1111-4111-8111-111111111111:abc1234:wt5678:enrichment",
                not_modified=True,
                smells_delta=[],
                impact_summary=_ProtoImpactSummary(
                    affected_entities_count=0,
                    total_dependent_count=0,
                    max_transitive_dependents=0,
                ),
            ),
        )
        async with await _client(app) as client:
            resp = await client.get(
                "/api/v1/tasks/11111111-1111-4111-8111-111111111111/diff/enrichment",
                headers={
                    "If-None-Match": "task_workspace:11111111-1111-4111-8111-111111111111:abc1234:wt5678:enrichment",
                },
            )
        sent = pool.task_workspace.enrich_task_diff.await_args.args[0]
        assert sent.if_none_match == "task_workspace:11111111-1111-4111-8111-111111111111:abc1234:wt5678:enrichment"
        body = resp.json()
        assert body["not_modified"] is True
        # Every body key crosses, present and empty.
        # Who relies on that shape: knowledge/note/7edf9e3947784a98984ec5784a5278ff
        assert body["smells_delta"] == []
        assert body["impact_summary"]["affected_entities_count"] == 0
        assert body["degraded"] == []

    async def test_missing_auth_yields_401(self) -> None:
        app, _ = _make_app(user_id=None)
        async with await _client(app) as client:
            resp = await client.get("/api/v1/tasks/11111111-1111-4111-8111-111111111111/diff/enrichment")
        assert resp.status_code == 401

    async def test_wrong_owner_yields_404(self) -> None:
        app, pool = _make_app(
            get_task_return=_GetTaskResp(task=_ProtoTask(user_id="other-user")),
        )
        async with await _client(app) as client:
            resp = await client.get("/api/v1/tasks/11111111-1111-4111-8111-111111111111/diff/enrichment")
        assert resp.status_code == 404
        pool.task_workspace.enrich_task_diff.assert_not_awaited()

    async def test_no_vm_yields_409(self) -> None:
        app, pool = _make_app(
            get_task_return=_GetTaskResp(task=_ProtoTask(vm_id="")),
        )
        async with await _client(app) as client:
            resp = await client.get("/api/v1/tasks/11111111-1111-4111-8111-111111111111/diff/enrichment")
        assert resp.status_code == 409
        pool.task_workspace.enrich_task_diff.assert_not_awaited()

    async def test_task_not_found_yields_404(self) -> None:
        app, _ = _make_app(
            get_task_exc=grpclib.GRPCError(GRPCStatus.NOT_FOUND, "missing"),
        )
        async with await _client(app) as client:
            resp = await client.get("/api/v1/tasks/11111111-1111-4111-8111-111111111111/diff/enrichment")
        assert resp.status_code == 404

    async def test_backend_unavailable_yields_503(self) -> None:
        app, _ = _make_app(
            enrichment_exc=grpclib.GRPCError(
                GRPCStatus.UNAVAILABLE, "graph down",
            ),
        )
        async with await _client(app) as client:
            resp = await client.get("/api/v1/tasks/11111111-1111-4111-8111-111111111111/diff/enrichment")
        assert resp.status_code == 503
        assert "graph down" in resp.json()["detail"]


_TASK = "11111111-1111-4111-8111-111111111111"


@pytest.mark.asyncio
class TestPartialDiffIsReported:
    """A partial diff must never reach the UI looking whole.

    The agent bounds untracked expansion (a working tree can hold tens of
    thousands of build artefacts); whatever it leaves out is counted, and that
    count has to survive every hop to the browser or the bound becomes a silent
    truncation.
    """

    async def test_untracked_omitted_reaches_the_client(self) -> None:
        app, _pool = _make_app(
            diff_return=_ProtoGetTaskDiffResp(untracked_omitted=24_055),
        )
        async with await _client(app) as client:
            resp = await client.get(f"/api/v1/tasks/{_TASK}/diff")
        assert resp.status_code == 200
        assert resp.json()["untracked_omitted"] == 24_055

    async def test_a_whole_diff_reports_zero(self) -> None:
        app, _pool = _make_app()
        async with await _client(app) as client:
            resp = await client.get(f"/api/v1/tasks/{_TASK}/diff")
        assert resp.status_code == 200
        assert resp.json()["untracked_omitted"] == 0


class TestCommitTimelineSurvivesTheGateway:
    """The gateway's ``response_model`` is a FILTER, not a pipe.

    Four fields have been eaten by exactly this hop before (``deleted_at``,
    ``deleted``, ``branches``, ``has_more``) — silently, with no error and no
    failing test. These assert the producer's keys reach the client.
    """

    @pytest.mark.asyncio
    async def test_commits_and_basis_reach_the_client(self) -> None:
        app, pool = _make_app()
        pool.task_workspace.get_task_diff.return_value = _ProtoGetTaskDiffResp(
            commits_ahead=2,
            commits_ahead_basis="branch_absent",
            commits=[
                _ProtoTaskCommit(sha="aaa1111", subject="feat: one", pushed=False),
                _ProtoTaskCommit(sha="bbb2222", subject="feat: two", pushed=True),
            ],
            commits_omitted=7,
        )
        async with await _client(app) as client:
            resp = await client.get(f"/api/v1/tasks/{_TASK}/diff")

        assert resp.status_code == 200
        body = resp.json()
        assert body["commits_ahead"] == 2
        assert body["commits_ahead_basis"] == "branch_absent"
        assert body["commits_omitted"] == 7
        assert [c["sha"] for c in body["commits"]] == ["aaa1111", "bbb2222"]
        # `pushed` is what tells the operator which commits Push would send.
        assert [c["pushed"] for c in body["commits"]] == [False, True]
        assert body["commits"][0]["files"][0]["path"] == "src/foo.py"

    @pytest.mark.asyncio
    async def test_in_working_tree_reaches_the_client(self) -> None:
        """The flag that decides the commit-staging default.

        Dropped here, every file in the cumulative diff would look
        uncommitted and the next commit would re-stage work already landed.
        """
        app, pool = _make_app()
        pool.task_workspace.get_task_diff.return_value = _ProtoGetTaskDiffResp(
            files=[
                _ProtoDiffFile(path="dirty.py", in_working_tree=True),
                _ProtoDiffFile(path="already_committed.py", in_working_tree=False),
            ],
        )
        async with await _client(app) as client:
            resp = await client.get(f"/api/v1/tasks/{_TASK}/diff")

        assert resp.status_code == 200
        by_path = {f["path"]: f["in_working_tree"] for f in resp.json()["files"]}
        assert by_path == {"dirty.py": True, "already_committed.py": False}

    @pytest.mark.asyncio
    async def test_commit_sha_query_threads_to_the_backend(self) -> None:
        app, pool = _make_app()
        async with await _client(app) as client:
            resp = await client.get(
                f"/api/v1/tasks/{_TASK}/diff?commit_sha=deadbeef",
            )

        assert resp.status_code == 200
        sent = pool.task_workspace.get_task_diff.await_args.args[0]
        assert sent.commit_sha == "deadbeef"
