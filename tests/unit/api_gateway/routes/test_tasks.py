"""Tests for Workspace task REST endpoints (T4.7.a, ADR-025).

Coverage: happy paths + auth + grpc-error translation for each of:
  POST /api/v1/tasks
  GET  /api/v1/tasks (with filters)
  GET  /api/v1/tasks/{id}
  POST /api/v1/tasks/{id}/abandon
  DELETE /api/v1/tasks/{id}

The tests stub state-service + orchestrator stubs on a faux gRPC pool.
The api-gateway code under test is a thin proxy — its job is REST ↔
gRPC translation, not domain logic.
"""
from __future__ import annotations

import dataclasses
import json
from dataclasses import dataclass, field
from unittest.mock import AsyncMock, MagicMock

import grpclib
import pytest
from ai_council_shared.agent_budgets import (
    COMMIT_BUDGET_SECONDS,
    PRECOMMIT_CHECK_BUDGET_SECONDS,
    PUSH_BUDGET_SECONDS,
    SUGGEST_BRANCH_NAME_BUDGET_SECONDS,
    SUGGEST_COMMIT_MESSAGE_BUDGET_SECONDS,
)
from ai_council_shared.grpc_client import deadline_for_budget
from api_gateway.authz_cache import EffectivePermissions, permission_cache
from api_gateway.routes.tasks import router
from fastapi import FastAPI, Request
from httpx import ASGITransport, AsyncClient


@pytest.fixture(autouse=True)
def _visible_all(monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-045: create_task now gates on project visibility (via
    ``is_project_visible`` → ``permission_cache.get_effective``). Default the
    caller to a Company Manager (sees all projects) so the proxy/translation
    tests here are unaffected; the visibility policy itself is covered in
    test_projects.py::TestProjectVisibility.
    """

    async def _eff(_pool: object, _uid: str, _cid: str) -> EffectivePermissions:
        return EffectivePermissions(
            is_company_manager=True, grants=(), access_enabled=True,
        )

    monkeypatch.setattr(permission_cache, "get_effective", _eff)


# ---------------------------------------------------------------------------
# Test doubles for proto messages
# ---------------------------------------------------------------------------


@dataclass
class _ProtoTask:
    id: str = "task-1"
    user_id: str = "user-1"
    project_id: str = "project-1"
    vm_id: str = "vm-1"
    branch: str = "main"
    base_commit: str = ""
    stand_path: str = ""
    status: str = "created"
    backend_config_json: str = "{}"
    created_at: int = 1_700_000_000
    updated_at: int = 1_700_000_000
    # Migration 017 — user-editable optional name.  Wire convention is
    # empty string ↔ NULL, so the default mirrors an unnamed task.
    name: str = ""
    # Migration 018 — workflow-captured failure reason on terminal
    # abandon.  Default empty so happy-path tests don't need to set it.
    error_message: str = ""
    # MR tracking (T1.9.a + T8.4 + T8.5).  Defaults match a task that
    # has not yet been through ``CreateMRForTask`` — empty strings /
    # zero on the wire mean "no MR".
    mr_provider_id: str = ""
    mr_state: str = ""
    mr_web_url: str = ""
    mr_target_branch: str = ""
    mr_last_polled_at: int = 0
    repo_state_json: str = ""


@dataclass
class _ProtoProject:
    id: str = "project-1"
    canonical_url: str = "https://github.com/acme/alpha.git"
    name: str = "alpha"
    # Forge identity (T2.1+ + T8.3.5.a) — push endpoint reads
    # provider/provider_project_id off the project row.  Default
    # values are valid github forge identities so the existing
    # commit/abandon/etc. tests still pass through the new push
    # endpoint without changes.
    provider: str = "github"
    provider_project_id: str = "acme/alpha"
    # ADR-033: ``Project.path`` is the on-host filesystem path for
    # ``provider=local`` rows.  Empty for forge-backed projects.
    path: str = ""
    # Finding #1 (base_branch plumbing): tasks.py reads
    # ``project.default_branch`` to determine the base when the
    # operator's chosen branch differs.  Mock defaults to a sane
    # value so existing tests pass through unchanged.
    default_branch: str = "main"
    # The permission gate reads both off the real proto (ADR-041): the owner for
    # the owner bypass, the company to hide another tenant's project. Nobody owns
    # it here, and the company is unscoped, matching a caller with none.
    owner_id: str = ""
    company_id: str = ""


@dataclass
class _GetProjectResp:
    project: _ProtoProject = field(default_factory=_ProtoProject)


@dataclass
class _ProtoVM:
    """The fields of ``DeveloperVM`` that deciding who may use it reads (api_gateway.vm_access)."""

    id: str = "vm-1"
    user_id: str = "user-1"
    name: str = "laptop"
    enrollment_status: str = "online"
    company_id: str = ""
    # RN-D21: the companies whose members may run tasks on the machine.
    shared_company_ids: list[str] = field(default_factory=list)


@dataclass
class _GetVMResp:
    # The caller's own VM by default, so every test that is not about the VM passes its check.
    vm: _ProtoVM = field(default_factory=_ProtoVM)


@dataclass
class _CreateTaskResp:
    task: _ProtoTask = field(default_factory=_ProtoTask)


@dataclass
class _GetTaskResp:
    task: _ProtoTask = field(default_factory=_ProtoTask)


@dataclass
class _ListTasksResp:
    tasks: list[_ProtoTask] = field(default_factory=list)


@dataclass
class _DeleteTaskResp:
    deleted: bool = True


@dataclass
class _StartLifecycleResp:
    workflow_id: str = "task-lifecycle-task-1"


@dataclass
class _AbandonResp:
    workflow_id: str = "task-lifecycle-task-1"


@dataclass
class _SuggestCommitResp:
    """Mimics ``ai_council.rag.v1.SuggestCommitMessageForTaskResponse``."""

    commit_message: str = "feat(stub): generated"


@dataclass
class _SuggestBranchNameResp:
    """Mimics ``ai_council.orchestrator.v1.SuggestBranchNameResponse``."""

    branch_name: str = "feature/stub-generated-name"


@dataclass
class _CommitTaskResp:
    """Mimics ``ai_council.rag.v1.CommitForTaskResponse``."""

    commit_sha: str = "0123456789abcdef0123456789abcdef01234567"
    commit_subject: str = "feat(stub): committed"
    signed: bool = False


@dataclass
class _PreCommitResp:
    """Mimics ``ai_council.rag.v1.RunPreCommitCheckForTaskResponse``."""

    exit_code: int = 0
    output: str = ""


@dataclass
class _PushTaskResp:
    """Mimics ``ai_council.rag.v1.PushForTaskResponse``."""

    pushed_sha: str = "0123456789abcdef0123456789abcdef01234567"
    remote_ref: str = "refs/heads/main"
    protection_unreadable_because: str = ""


def test_the_push_response_double_speaks_the_real_message() -> None:
    """A field the double lacks is one the route could drop with every test green."""
    from ai_council_proto.ai_council.rag.v1 import PushForTaskResponse

    assert {f.name for f in dataclasses.fields(_PushTaskResp)} == {
        f.name for f in dataclasses.fields(PushForTaskResponse)
    }


@dataclass
class _CreateMrTaskResp:
    """Mimics ``ai_council.rag.v1.CreateMrForTaskResponse`` (T8.4)."""

    provider_mr_id: str = "42"
    number: int = 42
    web_url: str = "https://github.com/acme/alpha/pull/42"
    mr_state: str = "open"
    source_branch: str = "feat-foo"
    target_branch: str = "main"


# ---------------------------------------------------------------------------
# App-builder helper
# ---------------------------------------------------------------------------


def _make_app(
    *,
    get_project_return: _GetProjectResp | None = None,
    get_project_exc: BaseException | None = None,
    create_task_return: _CreateTaskResp | None = None,
    create_task_exc: BaseException | None = None,
    get_task_return: _GetTaskResp | None = None,
    get_task_exc: BaseException | None = None,
    list_tasks_return: _ListTasksResp | None = None,
    list_tasks_exc: BaseException | None = None,
    delete_task_return: _DeleteTaskResp | None = None,
    delete_task_exc: BaseException | None = None,
    start_lifecycle_return: _StartLifecycleResp | None = None,
    start_lifecycle_exc: BaseException | None = None,
    abandon_return: _AbandonResp | None = None,
    abandon_exc: BaseException | None = None,
    suggest_commit_return: _SuggestCommitResp | None = None,
    suggest_commit_exc: BaseException | None = None,
    suggest_branch_return: _SuggestBranchNameResp | None = None,
    suggest_branch_exc: BaseException | None = None,
    commit_task_return: _CommitTaskResp | None = None,
    commit_task_exc: BaseException | None = None,
    precommit_return: _PreCommitResp | None = None,
    precommit_exc: BaseException | None = None,
    push_task_return: _PushTaskResp | None = None,
    push_task_exc: BaseException | None = None,
    create_mr_return: _CreateMrTaskResp | None = None,
    create_mr_exc: BaseException | None = None,
    dispatch_to_agent_exc: BaseException | None = None,
    get_vm_return: _GetVMResp | None = None,
    get_vm_exc: BaseException | None = None,
    user_id: str | None = "user-1",
    user_role: str | None = None,
    # A live request ALWAYS carries an active company: the gateway resolves it
    # at authentication. Defaulting this to "" would point every test that does
    # not care about tenancy at the fail-closed path (ADR-065 refuses an
    # unscoped list), so the tests would assert the refusal while reading like
    # assertions about listing. Tests that mean "no active company" pass it
    # explicitly.
    company_id: str = "co-1",
) -> tuple[FastAPI, MagicMock]:
    app = FastAPI()
    pool = MagicMock()
    state = AsyncMock()
    state.get_project = AsyncMock(
        return_value=get_project_return or _GetProjectResp(),
        side_effect=get_project_exc,
    )
    state.create_task = AsyncMock(
        return_value=create_task_return or _CreateTaskResp(),
        side_effect=create_task_exc,
    )
    state.get_task = AsyncMock(
        return_value=get_task_return or _GetTaskResp(),
        side_effect=get_task_exc,
    )
    state.list_tasks = AsyncMock(
        return_value=list_tasks_return or _ListTasksResp(),
        side_effect=list_tasks_exc,
    )
    state.delete_task = AsyncMock(
        return_value=delete_task_return or _DeleteTaskResp(),
        side_effect=delete_task_exc,
    )
    state.get_developer_vm = AsyncMock(
        return_value=get_vm_return or _GetVMResp(),
        side_effect=get_vm_exc,
    )
    pool.state = state

    orch = AsyncMock()
    orch.start_task_lifecycle = AsyncMock(
        return_value=start_lifecycle_return or _StartLifecycleResp(),
        side_effect=start_lifecycle_exc,
    )
    orch.abandon_task = AsyncMock(
        return_value=abandon_return or _AbandonResp(),
        side_effect=abandon_exc,
    )
    orch.suggest_branch_name = AsyncMock(
        return_value=suggest_branch_return or _SuggestBranchNameResp(),
        side_effect=suggest_branch_exc,
    )
    pool.orchestrator = orch

    rag = AsyncMock()
    rag.suggest_commit_message_for_task = AsyncMock(
        return_value=suggest_commit_return or _SuggestCommitResp(),
        side_effect=suggest_commit_exc,
    )
    rag.commit_for_task = AsyncMock(
        return_value=commit_task_return or _CommitTaskResp(),
        side_effect=commit_task_exc,
    )
    rag.run_pre_commit_check_for_task = AsyncMock(
        return_value=precommit_return or _PreCommitResp(),
        side_effect=precommit_exc,
    )
    rag.push_for_task = AsyncMock(
        return_value=push_task_return or _PushTaskResp(),
        side_effect=push_task_exc,
    )
    rag.create_mr_for_task = AsyncMock(
        return_value=create_mr_return or _CreateMrTaskResp(),
        side_effect=create_mr_exc,
    )
    pool.rag = rag

    agent_gateway = AsyncMock()
    agent_gateway.dispatch_to_agent = AsyncMock(
        return_value=MagicMock(),
        side_effect=dispatch_to_agent_exc,
    )
    pool.agent_gateway = agent_gateway

    pool.record_success = MagicMock()
    pool.record_failure = MagicMock()
    app.state.grpc_pool = pool

    if user_id is not None:
        @app.middleware("http")
        async def _fake_auth(request: Request, call_next):  # type: ignore[no-untyped-def]
            request.state.user_id = user_id
            request.state.company_id = company_id
            if user_role is not None:
                request.state.user_role = user_role
            return await call_next(request)

    app.include_router(router)
    return app, pool


async def _client(app: FastAPI) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


# ---------------------------------------------------------------------------
# POST /api/v1/tasks
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestCreateTask:
    async def test_happy_path_chains_three_calls(self) -> None:
        app, pool = _make_app()
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks",
                json={
                    "project_id": "project-1",
                    "vm_id": "vm-1",
                    "branch": "feat/foo",
                    "backend_config": {"provider": "claude-code"},
                },
            )
        assert resp.status_code == 201
        body = resp.json()
        assert body["task"]["id"] == "task-1"
        assert body["task"]["status"] == "created"
        assert body["workflow_id"] == "task-lifecycle-task-1"

        # All three downstream calls were made in order.
        pool.state.get_project.assert_awaited_once()
        pool.state.create_task.assert_awaited_once()
        pool.orchestrator.start_task_lifecycle.assert_awaited_once()
        # Lifecycle start carries canonical_url + branch from the project.
        start_args = pool.orchestrator.start_task_lifecycle.await_args.args[0]
        assert start_args.canonical_url == "https://github.com/acme/alpha.git"
        assert start_args.branch == "feat/foo"
        # base_branch is now forwarded verbatim from the request body, NOT
        # guessed from the project default. This request omits it, so the
        # workflow keeps the legacy single-clone path (no ``checkout -b``).
        assert start_args.base_branch == ""

    async def test_base_branch_forwarded_from_body(self) -> None:
        """gitflow new-branch flow: the dialog sends an explicit base_branch
        (existing branch to start from) alongside the new ``branch`` name;
        the gateway forwards it so the workflow clones the base then
        ``checkout -b <branch>``."""
        app, pool = _make_app()
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks",
                json={
                    "project_id": "project-1",
                    "vm_id": "vm-1",
                    "branch": "feature/oauth",
                    "base_branch": "develop",
                    "backend_config": {"provider": "claude-code"},
                },
            )
        assert resp.status_code == 201
        start_args = pool.orchestrator.start_task_lifecycle.await_args.args[0]
        assert start_args.branch == "feature/oauth"
        assert start_args.base_branch == "develop"

    async def test_base_branch_empty_when_equal_to_branch(self) -> None:
        """A base_branch equal to ``branch`` is a no-op (nothing to branch
        off) — the gateway normalises it to empty so the workflow keeps the
        legacy single-clone path instead of a redundant ``checkout -b``."""
        app, pool = _make_app()
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks",
                json={
                    "project_id": "project-1",
                    "vm_id": "vm-1",
                    "branch": "main",
                    "base_branch": "main",
                    "backend_config": {"provider": "claude-code"},
                },
            )
        assert resp.status_code == 201
        start_args = pool.orchestrator.start_task_lifecycle.await_args.args[0]
        assert start_args.branch == "main"
        assert start_args.base_branch == ""

    async def test_base_branch_omitted_defaults_empty(self) -> None:
        """Omitting base_branch (working on an existing branch directly) —
        even a non-default one — forwards an empty base so the agent clones
        that branch directly rather than re-creating it off the default."""
        app, pool = _make_app()
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks",
                json={
                    "project_id": "project-1",
                    "vm_id": "vm-1",
                    "branch": "feature/existing",  # non-default, already on remote
                    "backend_config": {"provider": "claude-code"},
                },
            )
        assert resp.status_code == 201
        start_args = pool.orchestrator.start_task_lifecycle.await_args.args[0]
        assert start_args.branch == "feature/existing"
        assert start_args.base_branch == ""

    async def test_serialises_backend_config_to_json(self) -> None:
        app, pool = _make_app()
        async with await _client(app) as client:
            await client.post(
                "/api/v1/tasks",
                json={
                    "project_id": "project-1",
                    "vm_id": "vm-1",
                    "branch": "main",
                    "backend_config": {"a": 1, "b": "x"},
                },
            )
        create_args = pool.state.create_task.await_args.args[0]
        assert json.loads(create_args.backend_config_json) == {"a": 1, "b": "x"}

    async def test_unauthorized_when_no_user(self) -> None:
        app, _ = _make_app(user_id=None)
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks",
                json={
                    "project_id": "p", "vm_id": "v", "branch": "main",
                },
            )
        assert resp.status_code == 401

    async def test_project_missing_canonical_url_returns_400(self) -> None:
        app, _ = _make_app(
            get_project_return=_GetProjectResp(
                project=_ProtoProject(canonical_url=""),
            ),
        )
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks",
                json={
                    "project_id": "p", "vm_id": "v", "branch": "main",
                },
            )
        assert resp.status_code == 400
        assert "canonical_url" in resp.json()["detail"]

    async def test_state_invalid_argument_translates_to_400(self) -> None:
        exc = grpclib.GRPCError(
            grpclib.const.Status.INVALID_ARGUMENT, "vm_id is required",
        )
        app, _ = _make_app(create_task_exc=exc)
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks",
                json={
                    "project_id": "project-1", "vm_id": "vm-1", "branch": "main",
                },
            )
        assert resp.status_code == 400

    async def test_orchestrator_failure_after_create_propagates(self) -> None:
        # Row was created; lifecycle start failed → user sees 500-ish but
        # the row exists at status='created'. UI may surface "retry" later.
        exc = grpclib.GRPCError(
            grpclib.const.Status.UNAVAILABLE, "orchestrator down",
        )
        app, pool = _make_app(start_lifecycle_exc=exc)
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks",
                json={
                    "project_id": "project-1", "vm_id": "vm-1", "branch": "main",
                },
            )
        assert resp.status_code == 503
        # state.create_task DID run before the orchestrator failure.
        pool.state.create_task.assert_awaited_once()


# ---------------------------------------------------------------------------
# GET /api/v1/tasks
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestListTasks:
    async def test_list_returns_user_tasks(self) -> None:
        app, _ = _make_app(
            list_tasks_return=_ListTasksResp(
                tasks=[
                    _ProtoTask(id="t1", branch="a"),
                    _ProtoTask(id="t2", branch="b", status="active"),
                ],
            ),
        )
        async with await _client(app) as client:
            resp = await client.get("/api/v1/tasks")
        assert resp.status_code == 200
        body = resp.json()
        assert [t["id"] for t in body["tasks"]] == ["t1", "t2"]
        assert body["tasks"][1]["status"] == "active"

    async def test_filters_forwarded_to_state(self) -> None:
        app, pool = _make_app()
        async with await _client(app) as client:
            await client.get(
                "/api/v1/tasks?project_id=p1&status=active&status=submitted",
            )
        args = pool.state.list_tasks.await_args.args[0]
        assert args.user_id == "user-1"
        assert args.project_id == "p1"
        assert list(args.status_filter) == ["active", "submitted"]

    async def test_no_filters_passes_empty_strings(self) -> None:
        app, pool = _make_app()
        async with await _client(app) as client:
            await client.get("/api/v1/tasks")
        args = pool.state.list_tasks.await_args.args[0]
        assert args.user_id == "user-1"
        assert args.project_id == ""
        assert list(args.status_filter) == []

    async def test_unauthorized(self) -> None:
        app, _ = _make_app(user_id=None)
        async with await _client(app) as client:
            resp = await client.get("/api/v1/tasks")
        assert resp.status_code == 401


@pytest.mark.asyncio
class TestTheTaskListStatesItsCompany:
    """The hub lists the ACTIVE company's tasks, not every company's (ADR-065).

    Owning a task and being inside a company are different questions: the owner
    is a member of several, so a user-only listing put one company's tasks on
    another's Workspace hub — and because the hub resolves project names from
    the company-scoped ``GET /projects``, those rows rendered as raw UUIDs.
    """

    async def test_the_active_company_is_sent_as_the_lens(self) -> None:
        app, pool = _make_app(company_id="co-7")
        async with await _client(app) as client:
            resp = await client.get("/api/v1/tasks")
        assert resp.status_code == 200
        args = pool.state.list_tasks.await_args.args[0]
        assert args.scope.company_id == "co-7", (
            "the request reached state-service without the caller's company — "
            "state-service would refuse it, and before it refused anything this "
            "is what listed another tenant's tasks"
        )
        assert not args.scope.all_companies, (
            "the gateway asked for a cross-tenant pass; only a system sweep may"
        )

    async def test_no_active_company_answers_empty_without_calling(self) -> None:
        """Fail closed, and do not ask: an unscoped read is a bug on the wire.

        Answering empty is right for the screen; reaching state-service without
        a lens is not, and state-service refuses it. The assertion that matters
        is the call that did NOT happen.
        """
        app, pool = _make_app(company_id="")
        async with await _client(app) as client:
            resp = await client.get("/api/v1/tasks")
        assert resp.status_code == 200
        assert resp.json() == {"tasks": []}
        pool.state.list_tasks.assert_not_awaited()


# ---------------------------------------------------------------------------
# GET /api/v1/tasks/{id}
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestGetTask:
    async def test_happy_path_renders_task_dict(self) -> None:
        app, _ = _make_app(
            get_task_return=_GetTaskResp(
                task=_ProtoTask(
                    id="t-xyz", status="active", base_commit="abc",
                    stand_path="/var/lib/x", backend_config_json='{"k":"v"}',
                ),
            ),
        )
        async with await _client(app) as client:
            resp = await client.get("/api/v1/tasks/t-xyz")
        assert resp.status_code == 200
        body = resp.json()
        assert body["id"] == "t-xyz"
        assert body["status"] == "active"
        assert body["base_commit"] == "abc"
        assert body["stand_path"] == "/var/lib/x"
        assert body["backend_config"] == {"k": "v"}

    async def test_not_found_translates_to_404(self) -> None:
        exc = grpclib.GRPCError(
            grpclib.const.Status.NOT_FOUND, "Task not found: missing",
        )
        app, _ = _make_app(get_task_exc=exc)
        async with await _client(app) as client:
            resp = await client.get("/api/v1/tasks/missing")
        assert resp.status_code == 404

    async def test_unauthorized(self) -> None:
        app, _ = _make_app(user_id=None)
        async with await _client(app) as client:
            resp = await client.get("/api/v1/tasks/anything")
        assert resp.status_code == 401

    async def test_mr_fields_surface_when_present(self) -> None:
        """T8.5: ``mr_*`` columns surface verbatim so the sidebar can
        render the MR badge with the forge URL / state / target branch
        without an extra round-trip."""
        app, _ = _make_app(
            get_task_return=_GetTaskResp(
                task=_ProtoTask(
                    id="t-mr",
                    status="submitted",
                    mr_provider_id="42",
                    mr_state="open",
                    mr_web_url="https://gitlab.example.com/x/y/-/merge_requests/42",
                    mr_target_branch="main",
                    mr_last_polled_at=1_700_001_234,
                ),
            ),
        )
        async with await _client(app) as client:
            resp = await client.get("/api/v1/tasks/t-mr")
        assert resp.status_code == 200
        body = resp.json()
        assert body["mr_provider_id"] == "42"
        assert body["mr_state"] == "open"
        assert body["mr_web_url"].endswith("/merge_requests/42")
        assert body["mr_target_branch"] == "main"
        assert body["mr_last_polled_at"] == 1_700_001_234

    async def test_mr_fields_default_to_empty_no_mr(self) -> None:
        """T8.5: A task that has not been through ``CreateMRForTask``
        carries empty MR fields. UI uses ``mr_provider_id`` truthiness
        as the "render badge?" gate, so empty strings keep the row
        clean without a special-cased null shape."""
        app, _ = _make_app(get_task_return=_GetTaskResp(task=_ProtoTask(id="t-clean")))
        async with await _client(app) as client:
            resp = await client.get("/api/v1/tasks/t-clean")
        assert resp.status_code == 200
        body = resp.json()
        assert body["mr_provider_id"] == ""
        assert body["mr_state"] == ""
        assert body["mr_web_url"] == ""
        assert body["mr_target_branch"] == ""
        assert body["mr_last_polled_at"] == 0


# ---------------------------------------------------------------------------
# POST /api/v1/tasks/{id}/abandon
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestAbandonTask:
    async def test_happy_path_returns_workflow_id(self) -> None:
        app, _ = _make_app()
        async with await _client(app) as client:
            resp = await client.post("/api/v1/tasks/t1/abandon")
        assert resp.status_code == 200
        assert resp.json() == {"workflow_id": "task-lifecycle-task-1"}

    async def test_already_terminal_returns_empty_workflow_id(self) -> None:
        app, _ = _make_app(
            abandon_return=_AbandonResp(workflow_id=""),
        )
        async with await _client(app) as client:
            resp = await client.post("/api/v1/tasks/t1/abandon")
        assert resp.status_code == 200
        assert resp.json() == {"workflow_id": ""}

    async def test_unauthorized(self) -> None:
        app, _ = _make_app(user_id=None)
        async with await _client(app) as client:
            resp = await client.post("/api/v1/tasks/t1/abandon")
        assert resp.status_code == 401


# ---------------------------------------------------------------------------
# DELETE /api/v1/tasks/{id}
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestDeleteTask:
    async def test_happy_path_returns_204(self) -> None:
        app, pool = _make_app()
        async with await _client(app) as client:
            resp = await client.delete("/api/v1/tasks/t1")
        assert resp.status_code == 204
        # Ownership gate forwarded.
        args = pool.state.delete_task.await_args.args[0]
        assert args.task_id == "t1"
        assert args.user_id == "user-1"

    async def test_eager_worktree_cleanup_dispatched(self) -> None:
        # Delete must reclaim the on-VM worktree: it looks up the task's
        # vm_id (user-scoped GetTask) and fires a council-agent DeleteTask
        # for that vm before/around deleting the row.
        app, pool = _make_app(
            get_task_return=_GetTaskResp(task=_ProtoTask(id="t1", vm_id="vm-7")),
        )
        async with await _client(app) as client:
            resp = await client.delete("/api/v1/tasks/t1")
        assert resp.status_code == 204
        # GetTask resolves the vm (ownership verified gateway-side by
        # comparing task.user_id; the request carries task_id only).
        get_args = pool.state.get_task.await_args.args[0]
        assert get_args.task_id == "t1"
        # Row deleted AND the agent worktree-cleanup dispatched to the vm.
        assert pool.state.delete_task.await_count == 1
        dispatch_arg = pool.agent_gateway.dispatch_to_agent.await_args.args[0]
        assert dispatch_arg.vm_id == "vm-7"
        assert dispatch_arg.rpc_request.delete_task.task_id == "t1"

    async def test_cleanup_failure_does_not_block_delete(self) -> None:
        # The worktree cleanup is BEST-EFFORT: an offline agent / dispatch
        # error must never turn a successful row delete into a 5xx.
        app, pool = _make_app(
            get_task_return=_GetTaskResp(task=_ProtoTask(id="t1", vm_id="vm-7")),
            dispatch_to_agent_exc=RuntimeError("agent offline"),
        )
        async with await _client(app) as client:
            resp = await client.delete("/api/v1/tasks/t1")
        assert resp.status_code == 204
        assert pool.state.delete_task.await_count == 1

    async def test_no_dispatch_for_foreign_owned_task(self) -> None:
        # GetTask returns a task owned by someone else → vm_id is NOT used,
        # so no cleanup is dispatched (a non-owner can't trigger a cleanup
        # on another user's worktree). The user-scoped row delete still runs.
        app, pool = _make_app(
            get_task_return=_GetTaskResp(
                task=_ProtoTask(id="t1", user_id="other-user", vm_id="vm-7"),
            ),
        )
        async with await _client(app) as client:
            resp = await client.delete("/api/v1/tasks/t1")
        assert resp.status_code == 204
        assert pool.agent_gateway.dispatch_to_agent.await_count == 0
        assert pool.state.delete_task.await_count == 1

    async def test_no_dispatch_when_task_not_found(self) -> None:
        # GetTask NOT_FOUND (already gone / not owned) → no vm_id → no
        # cleanup dispatch, but the (idempotent) row delete still runs.
        not_found = grpclib.GRPCError(grpclib.const.Status.NOT_FOUND, "no such task")
        app, pool = _make_app(get_task_exc=not_found)
        async with await _client(app) as client:
            resp = await client.delete("/api/v1/tasks/missing")
        assert resp.status_code == 204
        assert pool.agent_gateway.dispatch_to_agent.await_count == 0
        assert pool.state.delete_task.await_count == 1

    async def test_absent_or_not_owned_still_returns_204(self) -> None:
        # state-service returns deleted=false for both cases; api-gateway
        # treats delete as idempotent → still 204.
        app, _ = _make_app(
            delete_task_return=_DeleteTaskResp(deleted=False),
        )
        async with await _client(app) as client:
            resp = await client.delete("/api/v1/tasks/missing")
        assert resp.status_code == 204

    async def test_unauthorized(self) -> None:
        app, _ = _make_app(user_id=None)
        async with await _client(app) as client:
            resp = await client.delete("/api/v1/tasks/t1")
        assert resp.status_code == 401


# ---------------------------------------------------------------------------
# POST /api/v1/tasks/{id}/suggest-commit-message  (T8.2.b.4.b)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestSuggestCommitMessage:
    """Thin proxy to rag-service. Tests cover REST↔gRPC translation,
    auth, ownership, and gRPC status mapping. The Council-side glue
    (graph fetch + diff fetch + LLM dispatch) is covered upstream.
    """

    async def test_happy_path_returns_200_with_commit_message(self) -> None:
        app, pool = _make_app(
            get_task_return=_GetTaskResp(
                task=_ProtoTask(
                    user_id="user-1",
                    backend_config_json='{"provider": "claude-code", "model": "sonnet"}',
                ),
            ),
            suggest_commit_return=_SuggestCommitResp(
                commit_message="feat(workspace): wire commit bar",
            ),
        )
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks/task-1/suggest-commit-message",
            )
        assert resp.status_code == 200
        assert resp.json() == {"commit_message": "feat(workspace): wire commit bar"}

    async def test_request_to_rag_threads_task_fields(self) -> None:
        """Provider + model from backend_config_json, vm_id + project_id
        from the task row, caller_user_id from auth — all forwarded."""
        app, pool = _make_app(
            get_task_return=_GetTaskResp(
                task=_ProtoTask(
                    id="task-q",
                    user_id="user-1",
                    project_id="proj-x",
                    vm_id="vm-7",
                    backend_config_json='{"provider": "codex", "model": "gpt-5"}',
                ),
            ),
        )
        async with await _client(app) as client:
            await client.post(
                "/api/v1/tasks/task-q/suggest-commit-message",
            )
        rag_args = pool.rag.suggest_commit_message_for_task.await_args.args[0]
        assert rag_args.task_id == "task-q"
        assert rag_args.project_id == "proj-x"
        assert rag_args.vm_id == "vm-7"
        assert rag_args.provider == "codex"
        assert rag_args.model == "gpt-5"
        assert rag_args.caller_user_id == "user-1"
        # Default include_untracked must be True per workspace-task model.
        assert rag_args.include_untracked is True

    async def test_rag_call_carries_derived_transport_deadline(self) -> None:
        """Incident 2026-08-06: the healing stub's 120s default was a
        SECOND, shorter deadline over an LLM draft whose shared budget
        is 300s. The per-call timeout must derive from that budget."""
        app, pool = _make_app()
        async with await _client(app) as client:
            await client.post("/api/v1/tasks/task-1/suggest-commit-message")
        kwargs = pool.rag.suggest_commit_message_for_task.await_args.kwargs
        assert kwargs["timeout"] == deadline_for_budget(
            SUGGEST_COMMIT_MESSAGE_BUDGET_SECONDS,
        )
        assert kwargs["timeout"] > SUGGEST_COMMIT_MESSAGE_BUDGET_SECONDS

    async def test_include_untracked_false_threads_through(self) -> None:
        app, pool = _make_app()
        async with await _client(app) as client:
            await client.post(
                "/api/v1/tasks/task-1/suggest-commit-message"
                "?include_untracked=false",
            )
        rag_args = pool.rag.suggest_commit_message_for_task.await_args.args[0]
        assert rag_args.include_untracked is False

    async def test_unauthorized(self) -> None:
        app, _ = _make_app(user_id=None)
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks/task-1/suggest-commit-message",
            )
        assert resp.status_code == 401

    async def test_forbidden_when_caller_does_not_own_task(self) -> None:
        app, pool = _make_app(
            get_task_return=_GetTaskResp(
                task=_ProtoTask(user_id="someone-else"),
            ),
        )
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks/task-1/suggest-commit-message",
            )
        assert resp.status_code == 404
        # rag-service must NOT have been called when ownership fails.
        pool.rag.suggest_commit_message_for_task.assert_not_awaited()

    async def test_conflict_when_task_has_no_vm(self) -> None:
        app, pool = _make_app(
            get_task_return=_GetTaskResp(
                task=_ProtoTask(user_id="user-1", vm_id=""),
            ),
        )
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks/task-1/suggest-commit-message",
            )
        assert resp.status_code == 409
        pool.rag.suggest_commit_message_for_task.assert_not_awaited()

    async def test_invalid_argument_maps_to_400(self) -> None:
        app, _ = _make_app(
            suggest_commit_exc=grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "diff must be non-empty (nothing to summarise)",
            ),
        )
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks/task-1/suggest-commit-message",
            )
        assert resp.status_code == 400
        # Original message must surface to the UI.
        assert "diff" in resp.json()["detail"]

    async def test_unavailable_maps_to_503(self) -> None:
        app, _ = _make_app(
            suggest_commit_exc=grpclib.GRPCError(
                grpclib.const.Status.UNAVAILABLE,
                "agent-gateway dispatch failed (UNAVAILABLE)",
            ),
        )
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks/task-1/suggest-commit-message",
            )
        assert resp.status_code == 503

    async def test_internal_maps_to_500(self) -> None:
        app, _ = _make_app(
            suggest_commit_exc=grpclib.GRPCError(
                grpclib.const.Status.INTERNAL, "unexpected glitch",
            ),
        )
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks/task-1/suggest-commit-message",
            )
        assert resp.status_code == 500  # INTERNAL is the server's own failure: 500, never a retried 502 (ADR-124)

    async def test_get_task_not_found_maps_to_404(self) -> None:
        app, _ = _make_app(
            get_task_exc=grpclib.GRPCError(
                grpclib.const.Status.NOT_FOUND, "no such task",
            ),
        )
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks/missing/suggest-commit-message",
            )
        assert resp.status_code == 404

    async def test_malformed_backend_config_treated_as_empty(self) -> None:
        """A corrupt backend_config_json must not 500 — empty
        provider/model surface to rag-service which validates them."""
        app, pool = _make_app(
            get_task_return=_GetTaskResp(
                task=_ProtoTask(
                    user_id="user-1",
                    backend_config_json="{not valid json",
                ),
            ),
        )
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks/task-1/suggest-commit-message",
            )
        # Whether rag-service then returns 400 (empty provider) is not
        # this layer's concern — happy path here means we didn't crash.
        assert resp.status_code in (200, 400)
        if resp.status_code == 200:
            rag_args = pool.rag.suggest_commit_message_for_task.await_args.args[0]
            assert rag_args.provider == ""
            assert rag_args.model == ""


# ---------------------------------------------------------------------------
# POST /api/v1/tasks/suggest-branch-name
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestSuggestBranchName:
    """Thin proxy to the orchestrator's SuggestBranchName RPC (New Task
    dialog «suggest» button). No task row, no VM, no ownership gate —
    just auth + title validation + REST↔gRPC translation. The LLM ferry
    (workflow → agent-job-worker) is covered upstream.
    """

    async def test_happy_path_returns_200_with_branch_name(self) -> None:
        app, _pool = _make_app(
            suggest_branch_return=_SuggestBranchNameResp(
                branch_name="feature/add-oauth-login",
            ),
        )
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks/suggest-branch-name",
                json={"task_title": "Add OAuth login"},
            )
        assert resp.status_code == 200
        assert resp.json() == {"branch_name": "feature/add-oauth-login"}

    async def test_request_threads_title_user_and_budget(self) -> None:
        app, pool = _make_app()
        async with await _client(app) as client:
            await client.post(
                "/api/v1/tasks/suggest-branch-name",
                json={"task_title": "  Add OAuth login  "},
            )
        rag_args = pool.orchestrator.suggest_branch_name.await_args.args[0]
        # Title stripped before it crosses the wire.
        assert rag_args.task_title == "Add OAuth login"
        assert rag_args.user_id == "user-1"
        assert rag_args.timeout_seconds == SUGGEST_BRANCH_NAME_BUDGET_SECONDS

    async def test_transport_deadline_derives_from_budget(self) -> None:
        """Budgeted RPC — the transport deadline MUST come from
        ``deadline_for_budget``, never the generic default."""
        app, pool = _make_app()
        async with await _client(app) as client:
            await client.post(
                "/api/v1/tasks/suggest-branch-name",
                json={"task_title": "Add OAuth login"},
            )
        kwargs = pool.orchestrator.suggest_branch_name.await_args.kwargs
        assert kwargs["timeout"] == deadline_for_budget(
            SUGGEST_BRANCH_NAME_BUDGET_SECONDS,
        )

    async def test_unauthorized(self) -> None:
        app, pool = _make_app(user_id=None)
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks/suggest-branch-name",
                json={"task_title": "Add OAuth login"},
            )
        assert resp.status_code == 401
        pool.orchestrator.suggest_branch_name.assert_not_awaited()

    async def test_empty_title_rejected_by_schema(self) -> None:
        app, pool = _make_app()
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks/suggest-branch-name",
                json={"task_title": ""},
            )
        assert resp.status_code == 422
        pool.orchestrator.suggest_branch_name.assert_not_awaited()

    async def test_overlong_title_rejected_by_schema(self) -> None:
        app, pool = _make_app()
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks/suggest-branch-name",
                json={"task_title": "x" * 201},
            )
        assert resp.status_code == 422
        pool.orchestrator.suggest_branch_name.assert_not_awaited()

    async def test_whitespace_only_title_maps_to_400(self) -> None:
        app, pool = _make_app()
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks/suggest-branch-name",
                json={"task_title": "   \n\t "},
            )
        assert resp.status_code == 400
        pool.orchestrator.suggest_branch_name.assert_not_awaited()

    async def test_invalid_argument_maps_to_400_with_detail(self) -> None:
        app, _pool = _make_app(
            suggest_branch_exc=grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "task_title must not be empty",
            ),
        )
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks/suggest-branch-name",
                json={"task_title": "Add OAuth login"},
            )
        assert resp.status_code == 400
        # The server's own sentence must survive to the UI.
        assert "task_title" in resp.json()["detail"]

    async def test_unavailable_maps_to_503_with_detail(self) -> None:
        app, _pool = _make_app(
            suggest_branch_exc=grpclib.GRPCError(
                grpclib.const.Status.UNAVAILABLE,
                "branch-name generation failed: agent run timed out",
            ),
        )
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks/suggest-branch-name",
                json={"task_title": "Add OAuth login"},
            )
        assert resp.status_code == 503
        assert "agent run timed out" in resp.json()["detail"]

    async def test_generic_orchestrator_failure_maps_to_500(self) -> None:
        app, _pool = _make_app(suggest_branch_exc=RuntimeError("boom"))
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks/suggest-branch-name",
                json={"task_title": "Add OAuth login"},
            )
        assert resp.status_code == 500


# ---------------------------------------------------------------------------
# POST /api/v1/tasks/{id}/commit  (T8.2.d.1.c)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestCommitTask:
    """Thin proxy to rag-service. Tests cover REST↔gRPC translation,
    auth, ownership, and gRPC status mapping per the canonical-phrase
    protocol established in council_agent.handlers.commit.
    """

    async def test_happy_path_returns_200_with_commit_metadata(self) -> None:
        app, _ = _make_app(
            commit_task_return=_CommitTaskResp(
                commit_sha="abcdef0123456789abcdef0123456789abcdef01",
                commit_subject="feat(workspace): wire commit",
                signed=True,
            ),
        )
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks/task-1/commit",
                json={"message": "feat(workspace): wire commit"},
            )
        assert resp.status_code == 200
        assert resp.json() == {
            "commit_sha": "abcdef0123456789abcdef0123456789abcdef01",
            "commit_subject": "feat(workspace): wire commit",
            "signed": True,
        }

    async def test_request_to_rag_threads_task_fields(self) -> None:
        """project_id + vm_id from the task row, task_id from URL,
        message from body — all forwarded."""
        app, pool = _make_app(
            get_task_return=_GetTaskResp(
                task=_ProtoTask(
                    id="task-q",
                    user_id="user-1",
                    project_id="proj-x",
                    vm_id="vm-7",
                ),
            ),
        )
        async with await _client(app) as client:
            await client.post(
                "/api/v1/tasks/task-q/commit",
                json={"message": "feat: bundle\n\nbody"},
            )
        rag_args = pool.rag.commit_for_task.await_args.args[0]
        assert rag_args.task_id == "task-q"
        assert rag_args.project_id == "proj-x"
        assert rag_args.vm_id == "vm-7"
        assert rag_args.message == "feat: bundle\n\nbody"

    async def test_rag_call_carries_derived_transport_deadline(self) -> None:
        app, pool = _make_app()
        async with await _client(app) as client:
            await client.post(
                "/api/v1/tasks/task-1/commit", json={"message": "feat: x"},
            )
        kwargs = pool.rag.commit_for_task.await_args.kwargs
        assert kwargs["timeout"] == deadline_for_budget(COMMIT_BUDGET_SECONDS)

    async def test_unauthorized(self) -> None:
        app, _ = _make_app(user_id=None)
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks/task-1/commit",
                json={"message": "feat: x"},
            )
        assert resp.status_code == 401

    async def test_forbidden_when_caller_does_not_own_task(self) -> None:
        app, pool = _make_app(
            get_task_return=_GetTaskResp(task=_ProtoTask(user_id="someone-else")),
        )
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks/task-1/commit",
                json={"message": "feat: x"},
            )
        assert resp.status_code == 404
        # rag-service must NOT have been called when ownership fails.
        pool.rag.commit_for_task.assert_not_awaited()

    async def test_conflict_when_task_has_no_vm(self) -> None:
        app, pool = _make_app(
            get_task_return=_GetTaskResp(
                task=_ProtoTask(user_id="user-1", vm_id=""),
            ),
        )
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks/task-1/commit",
                json={"message": "feat: x"},
            )
        assert resp.status_code == 409
        pool.rag.commit_for_task.assert_not_awaited()

    async def test_invalid_argument_maps_to_400_with_canonical_phrase(self) -> None:
        """`nothing to commit (working tree clean)` from the agent →
        rag-service → INVALID_ARGUMENT → api-gateway 400."""
        app, _ = _make_app(
            commit_task_exc=grpclib.GRPCError(
                grpclib.const.Status.INVALID_ARGUMENT,
                "nothing to commit (working tree clean): nothing added to commit",
            ),
        )
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks/task-1/commit",
                json={"message": "feat: x"},
            )
        assert resp.status_code == 400
        assert "nothing to commit" in resp.json()["detail"]

    async def test_unavailable_maps_to_503(self) -> None:
        """Generic git failure / GPG signing failure / agent transport
        failure → all UNAVAILABLE → 503."""
        app, _ = _make_app(
            commit_task_exc=grpclib.GRPCError(
                grpclib.const.Status.UNAVAILABLE,
                "git commit failed (exit 128): gpg: signing failed: no secret key",
            ),
        )
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks/task-1/commit",
                json={"message": "feat: x"},
            )
        assert resp.status_code == 503
        assert "gpg" in resp.json()["detail"].lower()

    async def test_internal_maps_to_500(self) -> None:
        app, _ = _make_app(
            commit_task_exc=grpclib.GRPCError(
                grpclib.const.Status.INTERNAL, "unexpected glitch",
            ),
        )
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks/task-1/commit",
                json={"message": "feat: x"},
            )
        assert resp.status_code == 500  # INTERNAL is the server's own failure: 500, never a retried 502 (ADR-124)

    async def test_get_task_not_found_maps_to_404(self) -> None:
        app, _ = _make_app(
            get_task_exc=grpclib.GRPCError(
                grpclib.const.Status.NOT_FOUND, "no such task",
            ),
        )
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks/missing/commit",
                json={"message": "feat: x"},
            )
        assert resp.status_code == 404

    async def test_missing_message_body_maps_to_422(self) -> None:
        """Pydantic enforces ``message`` non-empty (min_length=1)."""
        app, pool = _make_app()
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks/task-1/commit",
                json={"message": ""},
            )
        assert resp.status_code == 422
        # Validation happens before the task lookup — neither downstream
        # service should have been called.
        pool.state.get_task.assert_not_awaited()
        pool.rag.commit_for_task.assert_not_awaited()

    async def test_missing_message_field_maps_to_422(self) -> None:
        app, pool = _make_app()
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks/task-1/commit",
                json={},
            )
        assert resp.status_code == 422
        pool.state.get_task.assert_not_awaited()
        pool.rag.commit_for_task.assert_not_awaited()


# ---------------------------------------------------------------------------
# POST /api/v1/tasks/{task_id}/push (T8.3.5.a)
# ---------------------------------------------------------------------------


class TestPushTask:
    """Policy-aware push endpoint covering 200/4xx/5xx + the 412 wire
    format that drives the UI confirmation modal.
    """

    @pytest.mark.asyncio
    async def test_happy_path_returns_pushed_metadata(self) -> None:
        app, _ = _make_app()
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks/task-1/push",
                json={"branch": "main"},
            )
        assert resp.status_code == 200
        body = resp.json()
        assert body["pushed_sha"] == "0123456789abcdef0123456789abcdef01234567"
        assert body["remote_ref"] == "refs/heads/main"
        assert body["protection_unreadable_because"] == ""

    @pytest.mark.asyncio
    async def test_rules_the_forge_did_not_show_reach_the_screen(self) -> None:
        """ADR-213: the push landed and Council judged nothing — the person is told why."""
        blind = "Bitbucket did not show this connection the branch's restrictions"
        app, _ = _make_app(push_task_return=_PushTaskResp(protection_unreadable_because=blind))
        async with await _client(app) as client:
            resp = await client.post("/api/v1/tasks/task-1/push", json={"branch": "main"})

        assert resp.status_code == 200
        assert resp.json()["protection_unreadable_because"] == blind

    @pytest.mark.asyncio
    async def test_all_ten_fields_threaded_into_rag(self) -> None:
        """user_id (from session), project_id+vm_id (from task),
        provider+provider_repo_id (from project), branch+force_push+
        confirmed_reasons (from body), task_id (from URL), remote
        (defaulted to 'origin') — 10 fields total."""
        app, pool = _make_app()
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks/task-1/push",
                json={
                    "branch": "feat-foo",
                    "force_push": True,
                    "confirmed_reasons": ["protected_branch", "requires_approvals"],
                },
            )
        assert resp.status_code == 200
        pool.rag.push_for_task.assert_awaited_once()
        proto_arg = pool.rag.push_for_task.await_args.args[0]
        assert proto_arg.user_id == "user-1"
        assert proto_arg.project_id == "project-1"
        assert proto_arg.task_id == "task-1"
        assert proto_arg.vm_id == "vm-1"
        assert proto_arg.branch == "feat-foo"
        assert proto_arg.force_push is True
        assert proto_arg.confirmed_reasons == [
            "protected_branch", "requires_approvals",
        ]
        assert proto_arg.provider == "github"
        assert proto_arg.provider_repo_id == "acme/alpha"
        assert proto_arg.remote == "origin"

    @pytest.mark.asyncio
    async def test_rag_call_carries_derived_transport_deadline(self) -> None:
        app, pool = _make_app()
        async with await _client(app) as client:
            await client.post("/api/v1/tasks/task-1/push", json={"branch": "main"})
        kwargs = pool.rag.push_for_task.await_args.kwargs
        assert kwargs["timeout"] == deadline_for_budget(PUSH_BUDGET_SECONDS)

    @pytest.mark.asyncio
    async def test_default_force_push_is_false_and_no_confirmations(self) -> None:
        """Body fields ``force_push`` + ``confirmed_reasons`` have
        permissive defaults — operator's first click sends just
        ``{branch}``."""
        app, pool = _make_app()
        async with await _client(app) as client:
            await client.post(
                "/api/v1/tasks/task-1/push",
                json={"branch": "main"},
            )
        proto_arg = pool.rag.push_for_task.await_args.args[0]
        assert proto_arg.force_push is False
        assert proto_arg.confirmed_reasons == []

    @pytest.mark.asyncio
    async def test_unauthorized_returns_401(self) -> None:
        app, _ = _make_app(user_id=None)
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks/task-1/push",
                json={"branch": "main"},
            )
        assert resp.status_code == 401

    @pytest.mark.asyncio
    async def test_other_users_task_returns_403_rag_not_called(self) -> None:
        app, pool = _make_app(
            get_task_return=_GetTaskResp(
                task=_ProtoTask(user_id="someone-else"),
            ),
        )
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks/task-1/push",
                json={"branch": "main"},
            )
        assert resp.status_code == 404
        pool.rag.push_for_task.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_missing_vm_id_returns_409_rag_not_called(self) -> None:
        app, pool = _make_app(
            get_task_return=_GetTaskResp(task=_ProtoTask(vm_id="")),
        )
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks/task-1/push",
                json={"branch": "main"},
            )
        assert resp.status_code == 409
        pool.rag.push_for_task.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_local_provider_returns_409_rag_not_called(self) -> None:
        """Pushes only make sense for forge projects — `provider="local"`
        has nowhere to push to.  Surface as 409 BEFORE the rag-service
        call (which would raise its own error anyway)."""
        app, pool = _make_app(
            get_project_return=_GetProjectResp(
                project=_ProtoProject(provider="local"),
            ),
        )
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks/task-1/push",
                json={"branch": "main"},
            )
        assert resp.status_code == 409
        pool.rag.push_for_task.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_get_task_not_found_returns_404(self) -> None:
        exc = grpclib.GRPCError(grpclib.const.Status.NOT_FOUND, "task gone")
        app, pool = _make_app(get_task_exc=exc)
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks/task-1/push",
                json={"branch": "main"},
            )
        assert resp.status_code == 404
        pool.rag.push_for_task.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_invalid_argument_translates_to_400(self) -> None:
        exc = grpclib.GRPCError(
            grpclib.const.Status.INVALID_ARGUMENT, "vm_id is required",
        )
        app, _ = _make_app(push_task_exc=exc)
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks/task-1/push",
                json={"branch": "main"},
            )
        assert resp.status_code == 400
        assert "vm_id" in resp.json()["detail"]

    @pytest.mark.asyncio
    async def test_unavailable_translates_to_503(self) -> None:
        exc = grpclib.GRPCError(
            grpclib.const.Status.UNAVAILABLE,
            "git push failed (exit 1): rejected (non-fast-forward)",
        )
        app, _ = _make_app(push_task_exc=exc)
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks/task-1/push",
                json={"branch": "main"},
            )
        assert resp.status_code == 503
        assert "git push failed" in resp.json()["detail"]

    @pytest.mark.asyncio
    async def test_remote_transport_gloss_translates_to_409_not_412(self) -> None:
        """rag-service raises FAILED_PRECONDITION for an SSH host-key failure
        so it does NOT go out as a 503 the operator reads as "press retry".
        But it is not a policy refusal either: there is no checkbox to tick,
        so it must not become a 412 the UI renders as a confirmation modal.
        409, with the remedy intact — that message is the only thing telling
        the operator which machine to fix."""
        exc = grpclib.GRPCError(
            grpclib.const.Status.FAILED_PRECONDITION,
            "push blocked by remote transport: git push failed (exit 128) "
            "(non-retryable — SSH host-key/auth failure): Host key "
            "verification failed. Remove it: `git config --global "
            "--unset-all 'url.git@<host>:.insteadOf'` for that user.",
        )
        app, _ = _make_app(push_task_exc=exc)
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks/task-1/push",
                json={"branch": "main"},
            )
        assert resp.status_code == 409
        detail = resp.json()["detail"]
        assert isinstance(detail, str), (
            "a transport failure must not carry the structured policy body"
        )
        assert "Host key verification failed" in detail
        assert "--unset-all" in detail

    @pytest.mark.asyncio
    async def test_internal_translates_to_500(self) -> None:
        exc = grpclib.GRPCError(
            grpclib.const.Status.INTERNAL, "unexpected boom",
        )
        app, _ = _make_app(push_task_exc=exc)
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks/task-1/push",
                json={"branch": "main"},
            )
        assert resp.status_code == 500  # INTERNAL is the server's own failure: 500, never a retried 502 (ADR-124)

    @pytest.mark.asyncio
    async def test_failed_precondition_blocked_returns_412_with_structured_body(
        self,
    ) -> None:
        """Wire format: ``"push blocked by policy: reasons=<codes>"``
        → 412 with ``{type: "policy_blocked", reasons: [...], message}``.
        UI keys off ``type`` to render the BLOCK section (Push button
        disabled)."""
        exc = grpclib.GRPCError(
            grpclib.const.Status.FAILED_PRECONDITION,
            "push blocked by policy: reasons=force_push_disallowed,force_push_user_restricted",
        )
        app, _ = _make_app(push_task_exc=exc)
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks/task-1/push",
                json={"branch": "main", "force_push": True},
            )
        assert resp.status_code == 412
        detail = resp.json()["detail"]
        assert detail["type"] == "policy_blocked"
        assert detail["reasons"] == [
            "force_push_disallowed", "force_push_user_restricted",
        ]
        # ``message`` carries the original raw string for ops logs.
        assert "push blocked by policy" in detail["message"]

    @pytest.mark.asyncio
    async def test_failed_precondition_confirmations_missing_returns_412(
        self,
    ) -> None:
        """Distinct gloss prefix → distinct ``type`` → UI renders a
        checkbox modal so the operator can tick the missing reasons
        + retry."""
        exc = grpclib.GRPCError(
            grpclib.const.Status.FAILED_PRECONDITION,
            "push requires confirmations: reasons=protected_branch,requires_approvals",
        )
        app, _ = _make_app(push_task_exc=exc)
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks/task-1/push",
                json={"branch": "main"},
            )
        assert resp.status_code == 412
        detail = resp.json()["detail"]
        assert detail["type"] == "confirmations_missing"
        assert detail["reasons"] == ["protected_branch", "requires_approvals"]

    @pytest.mark.asyncio
    async def test_failed_precondition_with_empty_reasons_list(self) -> None:
        """Defensive: rag-service emits ``"(none)"`` sentinel for an
        empty reason set (shouldn't happen in practice).  Parser must
        handle it without crashing — yield empty list."""
        exc = grpclib.GRPCError(
            grpclib.const.Status.FAILED_PRECONDITION,
            "push blocked by policy: reasons=(none)",
        )
        app, _ = _make_app(push_task_exc=exc)
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks/task-1/push",
                json={"branch": "main"},
            )
        assert resp.status_code == 412
        detail = resp.json()["detail"]
        assert detail["type"] == "policy_blocked"
        assert detail["reasons"] == []

    @pytest.mark.asyncio
    async def test_failed_precondition_smell_delta_returns_412(self) -> None:
        """T-WD-011 — pre-MR critical-smell gate.  Wire format is the
        same shape as must-convention (gloss + ``: <json>``); api-gateway
        emits a structured 412 with type ``smell_delta_violation`` so
        the UI routes to SmellDeltaModal."""
        import json as _json

        smell_payload = [
            {
                "smell_type": "god_class",
                "severity": "critical",
                "description": "too big",
                "file_path": "src/foo.py",
                "entity_fqn": "proj::module/src.foo",
            },
        ]
        exc = grpclib.GRPCError(
            grpclib.const.Status.FAILED_PRECONDITION,
            f"push blocked by critical smells: {_json.dumps(smell_payload)}",
        )
        app, _ = _make_app(push_task_exc=exc)
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks/task-1/push",
                json={"branch": "main"},
            )
        assert resp.status_code == 412
        detail = resp.json()["detail"]
        assert detail["type"] == "smell_delta_violation"
        assert len(detail["violations"]) == 1
        assert detail["violations"][0]["smell_type"] == "god_class"
        assert detail["violations"][0]["severity"] == "critical"

    @pytest.mark.asyncio
    async def test_malformed_failed_precondition_falls_back_to_raw_message(
        self,
    ) -> None:
        """If rag-service ever ships a FAILED_PRECONDITION message
        that doesn't match the expected wire format, the api-gateway
        surfaces 412 with the raw message rather than swallowing it
        as 500.  Operator gets something to act on; we get a bug
        report (logged WARNING)."""
        exc = grpclib.GRPCError(
            grpclib.const.Status.FAILED_PRECONDITION,
            "some unexpected message format",
        )
        app, _ = _make_app(push_task_exc=exc)
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks/task-1/push",
                json={"branch": "main"},
            )
        assert resp.status_code == 412
        # Falls back to raw string detail (not the structured object).
        assert resp.json()["detail"] == "some unexpected message format"

    @pytest.mark.asyncio
    async def test_empty_branch_maps_to_422(self) -> None:
        app, pool = _make_app()
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks/task-1/push",
                json={"branch": ""},
            )
        assert resp.status_code == 422
        pool.state.get_task.assert_not_awaited()
        pool.rag.push_for_task.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_missing_branch_field_maps_to_422(self) -> None:
        app, pool = _make_app()
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks/task-1/push",
                json={},
            )
        assert resp.status_code == 422
        pool.state.get_task.assert_not_awaited()
        pool.rag.push_for_task.assert_not_awaited()

# ---------------------------------------------------------------------------
# POST /api/v1/tasks/{task_id}/create-mr (T8.4)
# ---------------------------------------------------------------------------


class TestCreateMRTask:
    """Create MR endpoint covering 200/4xx/5xx + the rag-service status
    mapping shared with the commit / push siblings.
    """

    @pytest.mark.asyncio
    async def test_happy_path_returns_mr_metadata(self) -> None:
        app, _ = _make_app()
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks/task-1/create-mr",
                json={"title": "feat: foo", "target_branch": "main"},
            )
        assert resp.status_code == 200
        body = resp.json()
        assert body["provider_mr_id"] == "42"
        assert body["number"] == 42
        assert body["web_url"] == "https://github.com/acme/alpha/pull/42"
        assert body["mr_state"] == "open"
        assert body["source_branch"] == "feat-foo"
        assert body["target_branch"] == "main"

    @pytest.mark.asyncio
    async def test_all_nine_fields_threaded_into_rag(self) -> None:
        """user_id (from session), project_id+task_id (from task),
        provider+provider_repo_id (from project), source_branch (from
        task.branch), target_branch+title+description (from body) — 9
        fields total.  source_branch comes from the task row, not the
        client body, so a stale UI cannot redirect the MR."""
        app, pool = _make_app(
            get_task_return=_GetTaskResp(
                task=_ProtoTask(branch="feat-foo"),
            ),
        )
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks/task-1/create-mr",
                json={
                    "title": "feat(scope): summary",
                    "description": "body explaining the change",
                    "target_branch": "develop",
                },
            )
        assert resp.status_code == 200
        pool.rag.create_mr_for_task.assert_awaited_once()
        proto_arg = pool.rag.create_mr_for_task.await_args.args[0]
        assert proto_arg.user_id == "user-1"
        assert proto_arg.project_id == "project-1"
        assert proto_arg.task_id == "task-1"
        assert proto_arg.provider == "github"
        assert proto_arg.provider_repo_id == "acme/alpha"
        assert proto_arg.source_branch == "feat-foo"
        assert proto_arg.target_branch == "develop"
        assert proto_arg.title == "feat(scope): summary"
        assert proto_arg.description == "body explaining the change"

    @pytest.mark.asyncio
    async def test_default_description_is_empty_string(self) -> None:
        """Body field ``description`` has a permissive empty-string
        default — operator's first click can send just title +
        target_branch."""
        app, pool = _make_app()
        async with await _client(app) as client:
            await client.post(
                "/api/v1/tasks/task-1/create-mr",
                json={"title": "feat: foo", "target_branch": "main"},
            )
        proto_arg = pool.rag.create_mr_for_task.await_args.args[0]
        assert proto_arg.description == ""

    @pytest.mark.asyncio
    async def test_unauthorized_returns_401(self) -> None:
        app, _ = _make_app(user_id=None)
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks/task-1/create-mr",
                json={"title": "feat: foo", "target_branch": "main"},
            )
        assert resp.status_code == 401

    @pytest.mark.asyncio
    async def test_other_users_task_returns_403_rag_not_called(self) -> None:
        app, pool = _make_app(
            get_task_return=_GetTaskResp(
                task=_ProtoTask(user_id="someone-else"),
            ),
        )
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks/task-1/create-mr",
                json={"title": "feat: foo", "target_branch": "main"},
            )
        assert resp.status_code == 404
        pool.rag.create_mr_for_task.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_local_provider_returns_409_rag_not_called(self) -> None:
        """Create MR only makes sense for forge projects — `provider="local"`
        has nowhere to open the MR.  Surface as 409 BEFORE the rag call."""
        app, pool = _make_app(
            get_project_return=_GetProjectResp(
                project=_ProtoProject(provider="local"),
            ),
        )
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks/task-1/create-mr",
                json={"title": "feat: foo", "target_branch": "main"},
            )
        assert resp.status_code == 409
        pool.rag.create_mr_for_task.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_get_task_not_found_returns_404(self) -> None:
        exc = grpclib.GRPCError(grpclib.const.Status.NOT_FOUND, "task gone")
        app, pool = _make_app(get_task_exc=exc)
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks/task-1/create-mr",
                json={"title": "feat: foo", "target_branch": "main"},
            )
        assert resp.status_code == 404
        pool.rag.create_mr_for_task.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_invalid_argument_translates_to_400(self) -> None:
        exc = grpclib.GRPCError(
            grpclib.const.Status.INVALID_ARGUMENT, "title is required",
        )
        app, _ = _make_app(create_mr_exc=exc)
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks/task-1/create-mr",
                json={"title": "feat: foo", "target_branch": "main"},
            )
        assert resp.status_code == 400
        assert "title" in resp.json()["detail"]

    @pytest.mark.asyncio
    async def test_unavailable_translates_to_503(self) -> None:
        exc = grpclib.GRPCError(
            grpclib.const.Status.UNAVAILABLE,
            "forge-service CreateMR failed (UNAVAILABLE): forge offline",
        )
        app, _ = _make_app(create_mr_exc=exc)
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks/task-1/create-mr",
                json={"title": "feat: foo", "target_branch": "main"},
            )
        assert resp.status_code == 503
        assert "forge offline" in resp.json()["detail"]

    @pytest.mark.asyncio
    async def test_internal_translates_to_500(self) -> None:
        exc = grpclib.GRPCError(
            grpclib.const.Status.INTERNAL, "unexpected boom",
        )
        app, _ = _make_app(create_mr_exc=exc)
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks/task-1/create-mr",
                json={"title": "feat: foo", "target_branch": "main"},
            )
        assert resp.status_code == 500  # INTERNAL is the server's own failure: 500, never a retried 502 (ADR-124)

    @pytest.mark.asyncio
    async def test_not_found_from_rag_step_zero_translates_to_404(self) -> None:
        """T8.5.followup-b: when rag-service's step-0 GetTask returns
        NOT_FOUND (task hard-deleted mid-flight), the api-gateway must
        surface 404 — not 500. Without the servicer's GRPCError
        pass-through this would collapse to 500."""
        exc = grpclib.GRPCError(
            grpclib.const.Status.NOT_FOUND, "task t-1 not found",
        )
        app, _ = _make_app(create_mr_exc=exc)
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks/task-1/create-mr",
                json={"title": "feat: foo", "target_branch": "main"},
            )
        assert resp.status_code == 404
        assert "not found" in resp.json()["detail"]

    @pytest.mark.asyncio
    async def test_already_exists_translates_to_409(self) -> None:
        """T8.5.followup-b: when rag-service surfaces ALREADY_EXISTS
        (step-0 dedup), the api-gateway maps it to HTTP 409 and the
        detail message embeds the existing MR identity verbatim so the
        UI can render a "view MR" link without an extra fetch."""
        exc = grpclib.GRPCError(
            grpclib.const.Status.ALREADY_EXISTS,
            "task t-1 already has MR !42 "
            "(https://gitlab.example.com/x/y/-/merge_requests/42)",
        )
        app, _ = _make_app(create_mr_exc=exc)
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks/task-1/create-mr",
                json={"title": "feat: foo", "target_branch": "main"},
            )
        assert resp.status_code == 409
        detail = resp.json()["detail"]
        assert "MR !42" in detail
        assert "/merge_requests/42" in detail

    @pytest.mark.asyncio
    async def test_empty_title_maps_to_422(self) -> None:
        app, pool = _make_app()
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks/task-1/create-mr",
                json={"title": "", "target_branch": "main"},
            )
        assert resp.status_code == 422
        pool.state.get_task.assert_not_awaited()
        pool.rag.create_mr_for_task.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_missing_target_branch_maps_to_422(self) -> None:
        app, pool = _make_app()
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks/task-1/create-mr",
                json={"title": "feat: foo"},
            )
        assert resp.status_code == 422
        pool.state.get_task.assert_not_awaited()
        pool.rag.create_mr_for_task.assert_not_awaited()


@pytest.mark.asyncio
class TestPreCommitCheck:
    """POST /tasks/{id}/precommit-check — thin proxy to rag-service
    (T8.2.d.2.d). Ownership-gated; a non-zero exit is a normal 200 result.
    """

    async def test_happy_path_returns_200_with_exit_and_output(self) -> None:
        app, _ = _make_app(
            precommit_return=_PreCommitResp(exit_code=0, output="all clean"),
        )
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks/task-1/precommit-check",
                json={"command": "make lint"},
            )
        assert resp.status_code == 200
        assert resp.json() == {"exit_code": 0, "output": "all clean"}

    async def test_nonzero_exit_is_still_200(self) -> None:
        # Lint found problems — a normal result, NOT an HTTP error.
        app, _ = _make_app(
            precommit_return=_PreCommitResp(exit_code=2, output="3 problems"),
        )
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks/task-1/precommit-check",
                json={"command": "make lint"},
            )
        assert resp.status_code == 200
        assert resp.json()["exit_code"] == 2

    async def test_threads_task_fields_to_rag(self) -> None:
        app, pool = _make_app(
            get_task_return=_GetTaskResp(
                task=_ProtoTask(
                    id="task-q", user_id="user-1",
                    project_id="proj-x", vm_id="vm-7",
                ),
            ),
        )
        async with await _client(app) as client:
            await client.post(
                "/api/v1/tasks/task-q/precommit-check",
                json={"command": "npm run lint"},
            )
        rag_args = pool.rag.run_pre_commit_check_for_task.await_args.args[0]
        assert rag_args.task_id == "task-q"
        assert rag_args.project_id == "proj-x"
        assert rag_args.vm_id == "vm-7"
        assert rag_args.command == "npm run lint"

    async def test_rag_call_carries_derived_transport_deadline(self) -> None:
        app, pool = _make_app()
        async with await _client(app) as client:
            await client.post(
                "/api/v1/tasks/task-1/precommit-check",
                json={"command": "make lint"},
            )
        kwargs = pool.rag.run_pre_commit_check_for_task.await_args.kwargs
        assert kwargs["timeout"] == deadline_for_budget(
            PRECOMMIT_CHECK_BUDGET_SECONDS,
        )

    async def test_unauthorized(self) -> None:
        app, _ = _make_app(user_id=None)
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks/task-1/precommit-check",
                json={"command": "make lint"},
            )
        assert resp.status_code == 401

    async def test_forbidden_when_caller_does_not_own_task(self) -> None:
        app, pool = _make_app(
            get_task_return=_GetTaskResp(task=_ProtoTask(user_id="someone-else")),
        )
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks/task-1/precommit-check",
                json={"command": "make lint"},
            )
        assert resp.status_code == 404
        pool.rag.run_pre_commit_check_for_task.assert_not_awaited()

    async def test_empty_command_is_422(self) -> None:
        app, pool = _make_app()
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks/task-1/precommit-check",
                json={"command": ""},
            )
        assert resp.status_code == 422
        pool.rag.run_pre_commit_check_for_task.assert_not_awaited()

    async def test_unavailable_maps_to_503(self) -> None:
        from grpclib import GRPCError
        from grpclib.const import Status as GRPCStatus

        app, _ = _make_app(
            precommit_exc=GRPCError(GRPCStatus.UNAVAILABLE, "agent offline"),
        )
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks/task-1/precommit-check",
                json={"command": "make lint"},
            )
        assert resp.status_code == 503


@pytest.mark.asyncio
class TestCreateTaskVisibility:
    """ADR-045: a task can only be started on a project the caller can see, so
    the task owner's vm_agent can later resolve that project via MCP."""

    async def test_hidden_project_blocks_creation_404(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # Plain member, no roles/grants → project not visible → 404, and no task
        # row is created.
        async def _eff(_pool: object, _uid: str, _cid: str) -> EffectivePermissions:
            return EffectivePermissions(
                is_company_manager=False, grants=(), access_enabled=True,
            )

        monkeypatch.setattr(permission_cache, "get_effective", _eff)
        app, pool = _make_app(user_role="user")
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks",
                json={
                    "project_id": "project-1",
                    "vm_id": "vm-1",
                    "branch": "feat/foo",
                    "backend_config": {"provider": "claude-code"},
                },
            )
        assert resp.status_code == 404
        pool.state.create_task.assert_not_awaited()

    async def test_project_role_allows_creation(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # A role tied to the project that may change its code → task creation proceeds.
        # (Seeing it is not enough since ADR-120 — see TestChangingCodeNeedsCodeEdit.)
        from ai_council_shared.authz_resolution import Grant

        async def _eff(_pool: object, _uid: str, _cid: str) -> EffectivePermissions:
            return EffectivePermissions(
                is_company_manager=False,
                grants=(Grant("project_feature", "project-1", "code", "edit", 1),),
                access_enabled=True,
            )

        monkeypatch.setattr(permission_cache, "get_effective", _eff)
        app, pool = _make_app(user_role="user")
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks",
                json={
                    "project_id": "project-1",
                    "vm_id": "vm-1",
                    "branch": "feat/foo",
                    "backend_config": {"provider": "claude-code"},
                },
            )
        assert resp.status_code == 201
        pool.state.create_task.assert_awaited_once()


@dataclass
class _ProtoRepo:
    """Repository row on the project proto (ADR-046)."""

    id: str = "r-1"
    name: str = "api"
    provider: str = "gitlab"
    provider_repo_id: str = "101"
    canonical_url: str = "https://gl/acme/api.git"
    local_path: str = ""
    default_branch: str = "main"
    description: str = ""


class TestMultiRepoPush:
    """ADR-046 (M5.4.a): push fans out over the project's forge repos."""

    @pytest.mark.asyncio
    async def test_fan_out_per_forge_repo(self) -> None:
        app, pool = _make_app()
        pool.state.get_project.return_value = _GetProjectResp(
            project=_ProtoProject(),
        )
        pool.state.get_project.return_value.project.repositories = [  # type: ignore[attr-defined]
            _ProtoRepo(id="r-1", name="api", provider="gitlab",
                       provider_repo_id="101"),
            _ProtoRepo(id="r-2", name="web", provider="gitlab",
                       provider_repo_id="102"),
        ]
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks/task-1/push",
                json={"branch": "feat-x"},
            )
        assert resp.status_code == 200
        body = resp.json()
        assert [r["repo"] for r in body["repos"]] == ["api", "web"]
        assert body["pushed_sha"] == body["repos"][0]["pushed_sha"]
        assert [r["protection_unreadable_because"] for r in body["repos"]] == ["", ""]
        assert pool.rag.push_for_task.await_count == 2
        first = pool.rag.push_for_task.await_args_list[0].args[0]
        second = pool.rag.push_for_task.await_args_list[1].args[0]
        assert (first.provider_repo_id, first.repo_name) == ("101", "api")
        assert (second.provider_repo_id, second.repo_name) == ("102", "web")

    @pytest.mark.asyncio
    @pytest.mark.parametrize("blind_repo", ["api", "web"])
    async def test_rules_the_forge_did_not_show_are_named_per_repository(self, blind_repo: str) -> None:
        """ADR-213: one repository's forge kept its branch rules from this connection, the other's
        did not. The sentence stays on its own repository, and the scalar mirrors the first."""
        blind = "Bitbucket did not show this connection the branch's restrictions"
        app, pool = _make_app()
        pool.state.get_project.return_value = _GetProjectResp(project=_ProtoProject())
        pool.state.get_project.return_value.project.repositories = [  # type: ignore[attr-defined]
            _ProtoRepo(id="r-1", name="api", provider_repo_id="101"),
            _ProtoRepo(id="r-2", name="web", provider_repo_id="102"),
        ]
        pool.rag.push_for_task.side_effect = [
            _PushTaskResp(protection_unreadable_because=blind if name == blind_repo else "")
            for name in ("api", "web")
        ]
        async with await _client(app) as client:
            resp = await client.post("/api/v1/tasks/task-1/push", json={"branch": "feat-x"})

        assert resp.status_code == 200
        body = resp.json()
        expected = {"api": "", "web": ""} | {blind_repo: blind}
        assert {r["repo"]: r["protection_unreadable_because"] for r in body["repos"]} == expected
        assert body["protection_unreadable_because"] == expected["api"]

    @pytest.mark.asyncio
    async def test_transport_failure_is_409_and_names_what_already_landed(
        self,
    ) -> None:
        """The fan-out turns every FAILED_PRECONDITION into a 412 — correct for
        a policy refusal, wrong for a machine whose git is misconfigured. The
        operator also has to be told which repos DID land before it stopped."""
        app, pool = _make_app()
        pool.state.get_project.return_value = _GetProjectResp(
            project=_ProtoProject(),
        )
        pool.state.get_project.return_value.project.repositories = [  # type: ignore[attr-defined]
            _ProtoRepo(id="r-1", name="api", provider="gitlab",
                       provider_repo_id="101"),
            _ProtoRepo(id="r-2", name="web", provider="gitlab",
                       provider_repo_id="102"),
        ]
        pool.rag.push_for_task.side_effect = [
            _PushTaskResp(),
            grpclib.GRPCError(
                grpclib.const.Status.FAILED_PRECONDITION,
                "push blocked by remote transport: Host key verification failed.",
            ),
        ]
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks/task-1/push",
                json={"branch": "feat-x"},
            )
        assert resp.status_code == 409
        detail = resp.json()["detail"]
        assert "repo web" in detail
        assert "Host key verification failed" in detail
        assert "already pushed: api" in detail

    @pytest.mark.asyncio
    async def test_local_repos_are_skipped(self) -> None:
        app, pool = _make_app()
        pool.state.get_project.return_value = _GetProjectResp(
            project=_ProtoProject(),
        )
        pool.state.get_project.return_value.project.repositories = [  # type: ignore[attr-defined]
            _ProtoRepo(id="r-1", name="api", provider="gitlab",
                       provider_repo_id="101"),
            _ProtoRepo(id="r-2", name="lib", provider="local",
                       provider_repo_id="", local_path="/projects/lib"),
        ]
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks/task-1/push",
                json={"branch": "feat-x"},
            )
        assert resp.status_code == 200
        assert [r["repo"] for r in resp.json()["repos"]] == ["api"]

    @pytest.mark.asyncio
    async def test_all_local_multi_repo_is_409(self) -> None:
        app, pool = _make_app()
        pool.state.get_project.return_value = _GetProjectResp(
            project=_ProtoProject(),
        )
        pool.state.get_project.return_value.project.repositories = [  # type: ignore[attr-defined]
            _ProtoRepo(id="r-1", name="a", provider="local",
                       provider_repo_id="", local_path="/p/a"),
            _ProtoRepo(id="r-2", name="b", provider="local",
                       provider_repo_id="", local_path="/p/b"),
        ]
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks/task-1/push",
                json={"branch": "feat-x"},
            )
        assert resp.status_code == 409


class TestMultiRepoCreateMr:
    """ADR-046 (M5.4.b): Create MR fans out over the forge repos."""

    @pytest.mark.asyncio
    async def test_mr_per_forge_repo(self) -> None:
        app, pool = _make_app()
        pool.state.get_project.return_value = _GetProjectResp(
            project=_ProtoProject(),
        )
        pool.state.get_project.return_value.project.repositories = [  # type: ignore[attr-defined]
            _ProtoRepo(id="r-1", name="api", provider="gitlab",
                       provider_repo_id="101"),
            _ProtoRepo(id="r-2", name="web", provider="gitlab",
                       provider_repo_id="102"),
        ]
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks/task-1/create-mr",
                json={"target_branch": "main", "title": "T", "description": ""},
            )
        assert resp.status_code == 200
        body = resp.json()
        assert [r["repo"] for r in body["repos"]] == ["api", "web"]
        assert pool.rag.create_mr_for_task.await_count == 2
        first = pool.rag.create_mr_for_task.await_args_list[0].args[0]
        assert (first.provider_repo_id, first.repo_name) == ("101", "api")

    @pytest.mark.asyncio
    async def test_already_exists_repo_is_skipped(self) -> None:
        from grpclib import GRPCError
        from grpclib.const import Status as GRPCStatus

        app, pool = _make_app()
        pool.state.get_project.return_value = _GetProjectResp(
            project=_ProtoProject(),
        )
        pool.state.get_project.return_value.project.repositories = [  # type: ignore[attr-defined]
            _ProtoRepo(id="r-1", name="api", provider="gitlab",
                       provider_repo_id="101"),
            _ProtoRepo(id="r-2", name="web", provider="gitlab",
                       provider_repo_id="102"),
        ]
        ok = pool.rag.create_mr_for_task.return_value
        pool.rag.create_mr_for_task.side_effect = [
            GRPCError(GRPCStatus.ALREADY_EXISTS, "task already has MR !7"),
            ok,
        ]
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks/task-1/create-mr",
                json={"target_branch": "main", "title": "T", "description": ""},
            )
        assert resp.status_code == 200
        assert [r["repo"] for r in resp.json()["repos"]] == ["web"]


class TestTaskRepoStateExposure:
    """ADR-046 (M6.4): repo_state rides on the task REST shape."""

    @pytest.mark.asyncio
    async def test_repo_state_json_decodes_onto_response(self) -> None:
        state = {"api": {"base_commit": "sha-a", "mr_provider_id": "1"}}
        app, pool = _make_app()
        pool.state.get_task.return_value = _GetTaskResp(
            task=_ProtoTask(repo_state_json=json.dumps(state)),
        )
        async with await _client(app) as client:
            resp = await client.get('/api/v1/tasks/task-1')
        assert resp.status_code == 200
        assert resp.json()["repo_state"] == state

    @pytest.mark.asyncio
    async def test_legacy_task_renders_null_repo_state(self) -> None:
        app, _pool = _make_app()
        async with await _client(app) as client:
            resp = await client.get('/api/v1/tasks/task-1')
        assert resp.status_code == 200
        assert resp.json()["repo_state"] is None


# ---------------------------------------------------------------------------
# code:edit — the grant for changing a project's code through an agent (ADR-120)
# ---------------------------------------------------------------------------


def _member_with(monkeypatch: pytest.MonkeyPatch, *grants: object) -> None:
    async def _eff(_pool: object, _uid: str, _cid: str) -> EffectivePermissions:
        return EffectivePermissions(
            is_company_manager=False, grants=tuple(grants), access_enabled=True,  # type: ignore[arg-type]
        )

    monkeypatch.setattr(permission_cache, "get_effective", _eff)


def _code(action: str, scope: str = "project-1") -> object:
    from ai_council_shared.authz_resolution import Grant

    return Grant("project_feature", scope, "code", action, 1)


_NEW_TASK = {
    "project_id": "project-1",
    "vm_id": "vm-1",
    "branch": "feat/foo",
    "backend_config": {"provider": "claude-code"},
}


@pytest.mark.asyncio
class TestChangingCodeNeedsCodeEdit:
    """Starting an agent task, pushing its branch and opening its merge request are the three
    moments an agent's work reaches the repository — `code:edit` (ADR-120). Before, starting a
    task needed only project visibility and the other two only task ownership, so the grant
    could be ticked or not and nothing changed. Seeing a project (`code:view`) is not enough,
    and a project the caller cannot see at all still answers 404, not a 403 that confirms it."""

    async def test_seeing_the_project_is_not_enough_to_start_a_task(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _member_with(monkeypatch, _code("view"))
        app, pool = _make_app(user_role="user")
        async with await _client(app) as client:
            resp = await client.post("/api/v1/tasks", json=_NEW_TASK)
        assert resp.status_code == 403
        assert "Code · Edit" in resp.json()["detail"]
        pool.state.create_task.assert_not_awaited()
        pool.orchestrator.start_task_lifecycle.assert_not_awaited()

    async def test_code_edit_starts_a_task(self, monkeypatch: pytest.MonkeyPatch) -> None:
        _member_with(monkeypatch, _code("edit"))
        app, pool = _make_app(user_role="user")
        async with await _client(app) as client:
            resp = await client.post("/api/v1/tasks", json=_NEW_TASK)
        assert resp.status_code == 201
        pool.state.create_task.assert_awaited_once()

    async def test_an_invisible_project_is_still_not_found(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _member_with(monkeypatch, _code("edit", scope="project-2"))
        app, pool = _make_app(user_role="user")
        async with await _client(app) as client:
            resp = await client.post("/api/v1/tasks", json=_NEW_TASK)
        assert resp.status_code == 404
        pool.state.create_task.assert_not_awaited()

    async def test_the_project_owner_needs_no_grant(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _member_with(monkeypatch)
        app, pool = _make_app(
            user_role="user",
            get_project_return=_GetProjectResp(_ProtoProject(owner_id="user-1")),
        )
        async with await _client(app) as client:
            resp = await client.post("/api/v1/tasks", json=_NEW_TASK)
        assert resp.status_code == 201

    async def test_a_push_without_code_edit_never_reaches_the_forge(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _member_with(monkeypatch, _code("view"))
        app, pool = _make_app(user_role="user")
        async with await _client(app) as client:
            resp = await client.post("/api/v1/tasks/task-1/push", json={"branch": "main"})
        assert resp.status_code == 403
        pool.rag.push_for_task.assert_not_awaited()

    async def test_a_push_with_code_edit_goes_through(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _member_with(monkeypatch, _code("edit"))
        app, pool = _make_app(user_role="user")
        async with await _client(app) as client:
            resp = await client.post("/api/v1/tasks/task-1/push", json={"branch": "main"})
        assert resp.status_code == 200
        pool.rag.push_for_task.assert_awaited_once()

    async def test_a_merge_request_without_code_edit_is_never_opened(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _member_with(monkeypatch, _code("view"))
        app, pool = _make_app(user_role="user")
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks/task-1/create-mr", json={"title": "t", "target_branch": "main"},
            )
        assert resp.status_code == 403
        pool.rag.create_mr_for_task.assert_not_awaited()

    async def test_a_merge_request_with_code_edit_is_opened(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _member_with(monkeypatch, _code("edit"))
        app, pool = _make_app(user_role="user")
        async with await _client(app) as client:
            resp = await client.post(
                "/api/v1/tasks/task-1/create-mr", json={"title": "t", "target_branch": "main"},
            )
        assert resp.status_code == 200, resp.text
        pool.rag.create_mr_for_task.assert_awaited_once()


# ---------------------------------------------------------------------------
# The VM a task runs on — only on a VM the caller may use (api_gateway.vm_access)
# ---------------------------------------------------------------------------


def _vm(**kw: object) -> _GetVMResp:
    fields: dict[str, object] = {"id": "vm-1", "user_id": "someone-else", "name": "build-box"}
    fields.update(kw)
    return _GetVMResp(vm=_ProtoVM(**fields))  # type: ignore[arg-type]


def _grant(resource_type: str, scope: str, feature: str, action: str) -> object:
    from ai_council_shared.authz_resolution import Grant

    return Grant(resource_type, scope, feature, action, 1)


@pytest.mark.asyncio
class TestATaskRunsOnlyOnAVmTheCallerMayUse:
    """Starting a task asked nothing about its VM: any `vm_id` was written into the row and the
    lifecycle dispatched the agent there — someone else's machine, spending their vendor
    subscription, another company's included. A VM that does not exist reached the database as a
    foreign-key violation and came back as a bare 500. The VM is now asked the same rule the VM
    page uses: a VM the caller cannot see is not found, one they only see is refused by name."""

    async def test_someone_elses_vm_without_a_grant_is_not_found(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _member_with(monkeypatch, _code("edit"))
        app, pool = _make_app(user_role="user", get_vm_return=_vm())
        async with await _client(app) as client:
            resp = await client.post("/api/v1/tasks", json=_NEW_TASK)
        assert resp.status_code == 404
        assert resp.json()["detail"] == "VM not found"
        pool.state.create_task.assert_not_awaited()
        pool.orchestrator.start_task_lifecycle.assert_not_awaited()

    async def test_a_vm_the_caller_only_sees_is_refused_by_name(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _member_with(monkeypatch, _code("edit"), _grant("settings", "", "vms", "view"))
        app, pool = _make_app(user_role="user", get_vm_return=_vm())
        async with await _client(app) as client:
            resp = await client.post("/api/v1/tasks", json=_NEW_TASK)
        assert resp.status_code == 403
        assert "build-box" in resp.json()["detail"]
        pool.state.create_task.assert_not_awaited()
        pool.orchestrator.start_task_lifecycle.assert_not_awaited()

    async def test_a_view_grant_on_the_vm_does_not_run_tasks_on_it(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _member_with(monkeypatch, _code("edit"), _grant("vm", "vm-1", "", "view"))
        app, pool = _make_app(user_role="user", get_vm_return=_vm())
        async with await _client(app) as client:
            resp = await client.post("/api/v1/tasks", json=_NEW_TASK)
        assert resp.status_code == 403
        pool.state.create_task.assert_not_awaited()

    async def test_an_edit_grant_on_the_vm_runs_the_task_there(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _member_with(monkeypatch, _code("edit"), _grant("vm", "vm-1", "", "edit"))
        app, pool = _make_app(user_role="user", get_vm_return=_vm())
        async with await _client(app) as client:
            resp = await client.post("/api/v1/tasks", json=_NEW_TASK)
        assert resp.status_code == 201
        pool.state.create_task.assert_awaited_once()

    async def test_the_owner_runs_tasks_on_their_own_vm(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _member_with(monkeypatch, _code("edit"))
        app, pool = _make_app(user_role="user", get_vm_return=_vm(user_id="user-1"))
        async with await _client(app) as client:
            resp = await client.post("/api/v1/tasks", json=_NEW_TASK)
        assert resp.status_code == 201

    async def test_another_companys_vm_is_not_found_even_to_its_owner(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _member_with(monkeypatch, _code("edit"))
        app, pool = _make_app(
            user_role="user",
            company_id="co-1",
            get_vm_return=_vm(user_id="user-1", company_id="co-2"),
        )
        async with await _client(app) as client:
            resp = await client.post("/api/v1/tasks", json=_NEW_TASK)
        assert resp.status_code == 404
        pool.state.create_task.assert_not_awaited()

    async def test_a_machine_open_to_the_callers_company_runs_their_task(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # RN-D21: the local agent is open to the default company right after install, and its
        # members run tasks there with no grant on the machine — whatever company enrolled it.
        _member_with(monkeypatch, _code("edit"))
        app, pool = _make_app(
            user_role="user", company_id="co-1",
            get_vm_return=_vm(company_id="co-2", shared_company_ids=["co-1"]),
        )
        async with await _client(app) as client:
            resp = await client.post("/api/v1/tasks", json=_NEW_TASK)
        assert resp.status_code == 201, resp.text
        pool.state.create_task.assert_awaited_once()

    async def test_a_machine_open_to_another_company_is_not_found(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        _member_with(monkeypatch, _code("edit"))
        app, pool = _make_app(
            user_role="user", company_id="co-1",
            get_vm_return=_vm(company_id="co-2", shared_company_ids=["co-3"]),
        )
        async with await _client(app) as client:
            resp = await client.post("/api/v1/tasks", json=_NEW_TASK)
        assert resp.status_code == 404
        pool.state.create_task.assert_not_awaited()

    async def test_a_vm_that_does_not_exist_is_not_found_instead_of_a_500(self) -> None:
        # The live probe's case: the id reached CreateTask, the FK violation came back as
        # UNKNOWN and the gateway answered 500 with nothing in its log.
        app, pool = _make_app(
            get_vm_exc=grpclib.GRPCError(grpclib.const.Status.NOT_FOUND, "vm not found"),
        )
        async with await _client(app) as client:
            resp = await client.post("/api/v1/tasks", json=_NEW_TASK)
        assert resp.status_code == 404
        pool.state.create_task.assert_not_awaited()

    async def test_a_platform_admin_runs_a_task_on_any_vm(self) -> None:
        app, pool = _make_app(
            user_role="admin", company_id="co-1", get_vm_return=_vm(company_id="co-2"),
        )
        async with await _client(app) as client:
            resp = await client.post("/api/v1/tasks", json=_NEW_TASK)
        assert resp.status_code == 201
        pool.state.create_task.assert_awaited_once()

    async def test_an_invisible_project_answers_before_the_vm_is_asked(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # The project decides first: a caller who cannot see it learns nothing about the VM.
        _member_with(monkeypatch)
        app, pool = _make_app(user_role="user", get_vm_return=_vm())
        async with await _client(app) as client:
            resp = await client.post("/api/v1/tasks", json=_NEW_TASK)
        assert resp.status_code == 404
        assert resp.json()["detail"] != "VM not found"
        pool.state.get_developer_vm.assert_not_awaited()

    async def test_a_revoked_vm_reaches_the_caller_as_the_servers_sentence(self) -> None:
        # A revoked VM is refused by state-service together with the insert, where a revoke
        # racing the check cannot slip past it. This hop only has to carry the refusal: a 409 in
        # the server's words, and no lifecycle started for a row that was never written.
        sentence = "VM 'laptop' was revoked: its agent can no longer connect."
        app, pool = _make_app(
            create_task_exc=grpclib.GRPCError(
                grpclib.const.Status.FAILED_PRECONDITION, sentence,
            ),
        )
        async with await _client(app) as client:
            resp = await client.post("/api/v1/tasks", json=_NEW_TASK)
        assert resp.status_code == 409
        assert resp.json()["detail"] == sentence
        pool.orchestrator.start_task_lifecycle.assert_not_awaited()
