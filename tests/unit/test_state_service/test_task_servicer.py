"""Unit tests for the Task CRUD servicer (T4.2.a, ADR-025)."""
from __future__ import annotations

import json
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import grpclib
import pytest
from ai_council_proto.ai_council.state.v1 import (
    CreateTaskRequest,
    DeleteTaskRequest,
    GetTaskRequest,
    ListTasksRequest,
    UpdateTaskRequest,
)
from ai_council_shared.tenant_scope import scope_every_company, scope_for_company
from state_service.models import Task
from state_service.servicer import StateServiceImpl
from state_service.vm_storage import VmNotFoundError, VmRevokedError


def _task_row(
    *,
    id_: str = "task-1",
    user_id: str = "user-1",
    project_id: str = "project-1",
    vm_id: str | None = "vm-1",
    branch: str = "feat/foo",
    base_commit: str | None = None,
    stand_path: str | None = None,
    status: str = "created",
    backend_config: dict | None = None,
) -> Task:
    now = datetime.now(UTC)
    return Task(
        id=id_,
        user_id=user_id,
        project_id=project_id,
        vm_id=vm_id,
        branch=branch,
        base_commit=base_commit,
        stand_path=stand_path,
        status=status,
        backend_config=backend_config if backend_config is not None else {},
        created_at=now,
        updated_at=now,
    )


@pytest.fixture
def repo_mock() -> MagicMock:
    repo = MagicMock()
    repo.create_task = AsyncMock(return_value=_task_row())
    repo.get_task = AsyncMock(return_value=_task_row())
    repo.update_task = AsyncMock(return_value=_task_row(status="active"))
    repo.list_tasks = AsyncMock(return_value=[])
    repo.delete_task = AsyncMock(return_value=True)
    return repo


@pytest.fixture
def servicer(repo_mock: MagicMock) -> StateServiceImpl:
    return StateServiceImpl(repo_mock)


@pytest.mark.asyncio
class TestCreateTask:
    async def test_happy_path_returns_task_proto(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        resp = await servicer.create_task(
            CreateTaskRequest(
                user_id="user-1",
                project_id="project-1",
                vm_id="vm-1",
                branch="feat/foo",
                backend_config_json=json.dumps({"provider": "claude-code"}),
            ),
        )
        assert resp.task.id == "task-1"
        assert resp.task.status == "created"
        assert json.loads(resp.task.backend_config_json) == {}  # from row fixture
        kwargs = repo_mock.create_task.await_args.kwargs
        assert kwargs["backend_config"] == {"provider": "claude-code"}
        assert kwargs["branch"] == "feat/foo"

    async def test_strips_branch_whitespace(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        await servicer.create_task(
            CreateTaskRequest(
                user_id="user-1", project_id="p", vm_id="vm",
                branch="  main  ",
            ),
        )
        assert repo_mock.create_task.await_args.kwargs["branch"] == "main"

    async def test_empty_backend_config_json_becomes_dict(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        await servicer.create_task(
            CreateTaskRequest(
                user_id="user-1", project_id="p", vm_id="vm",
                branch="main", backend_config_json="",
            ),
        )
        assert repo_mock.create_task.await_args.kwargs["backend_config"] == {}

    @pytest.mark.parametrize(
        ("field", "value"),
        [("user_id", ""), ("project_id", ""), ("vm_id", ""), ("branch", "")],
    )
    async def test_rejects_missing_required_field(
        self, servicer: StateServiceImpl, field: str, value: str,
    ) -> None:
        kwargs = dict(
            user_id="user-1", project_id="p", vm_id="vm", branch="main",
        )
        kwargs[field] = value
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.create_task(CreateTaskRequest(**kwargs))
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_rejects_whitespace_branch(
        self, servicer: StateServiceImpl,
    ) -> None:
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.create_task(
                CreateTaskRequest(
                    user_id="u", project_id="p", vm_id="vm", branch="   ",
                ),
            )
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_rejects_invalid_backend_config_json(
        self, servicer: StateServiceImpl,
    ) -> None:
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.create_task(
                CreateTaskRequest(
                    user_id="u", project_id="p", vm_id="vm",
                    branch="main",
                    backend_config_json="not-json",
                ),
            )
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_rejects_non_object_backend_config_json(
        self, servicer: StateServiceImpl,
    ) -> None:
        # JSON array decodes but is not a JSON object — reject.
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.create_task(
                CreateTaskRequest(
                    user_id="u", project_id="p", vm_id="vm",
                    branch="main",
                    backend_config_json="[1, 2]",
                ),
            )
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_a_revoked_vm_is_refused_by_name(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        """The refusal names the VM, so the person knows which machine to replace.

        FAILED_PRECONDITION rather than INVALID_ARGUMENT: the request is well-formed, the VM's
        state is what refuses it — and the gateway turns this status into a 409 with this text.
        """
        repo_mock.create_task.side_effect = VmRevokedError("dev-laptop")
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.create_task(
                CreateTaskRequest(user_id="u", project_id="p", vm_id="vm", branch="main"),
            )
        assert exc_info.value.status == grpclib.const.Status.FAILED_PRECONDITION
        assert "'dev-laptop' was revoked" in (exc_info.value.message or "")

    async def test_an_unknown_vm_is_not_found_rather_than_a_foreign_key_crash(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        """Before, a vm_id no row carried reached the INSERT and came back as a bare UNKNOWN."""
        repo_mock.create_task.side_effect = VmNotFoundError("vm-gone")
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.create_task(
                CreateTaskRequest(user_id="u", project_id="p", vm_id="vm-gone", branch="main"),
            )
        assert exc_info.value.status == grpclib.const.Status.NOT_FOUND
        assert exc_info.value.message == "VM not found"


@pytest.mark.asyncio
class TestGetTask:
    async def test_happy_path(
        self, servicer: StateServiceImpl,
    ) -> None:
        resp = await servicer.get_task(GetTaskRequest(task_id="task-1"))
        assert resp.task.id == "task-1"

    async def test_rejects_missing_task_id(
        self, servicer: StateServiceImpl,
    ) -> None:
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.get_task(GetTaskRequest(task_id=""))
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_not_found_surfaces_as_grpc_not_found(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        repo_mock.get_task.return_value = None
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.get_task(GetTaskRequest(task_id="missing"))
        assert exc_info.value.status == grpclib.const.Status.NOT_FOUND

    async def test_maps_null_columns_to_empty_strings(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        # vm_id / base_commit / stand_path all start as NULL for fresh tasks.
        repo_mock.get_task.return_value = _task_row(
            vm_id=None, base_commit=None, stand_path=None,
        )
        resp = await servicer.get_task(GetTaskRequest(task_id="t"))
        assert resp.task.vm_id == ""
        assert resp.task.base_commit == ""
        assert resp.task.stand_path == ""


@pytest.mark.asyncio
class TestUpdateTask:
    async def test_happy_path_forwards_non_empty_fields(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        resp = await servicer.update_task(
            UpdateTaskRequest(
                task_id="task-1",
                status="active",
                base_commit="abc123",
                stand_path="/path",
            ),
        )
        assert resp.task.status == "active"
        repo_mock.update_task.assert_awaited_once_with(
            "task-1",
            status="active",
            base_commit="abc123",
            stand_path="/path",
            name=None,
            error_message=None,
            repo_state=None,
        )

    async def test_empty_strings_become_none_at_repo_boundary(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        await servicer.update_task(
            UpdateTaskRequest(task_id="task-1", status="active"),
        )
        # base_commit / stand_path / name / error_message left empty → None.
        repo_mock.update_task.assert_awaited_once_with(
            "task-1",
            status="active",
            base_commit=None,
            stand_path=None,
            name=None,
            error_message=None,
            repo_state=None,
        )

    async def test_rejects_missing_task_id(
        self, servicer: StateServiceImpl,
    ) -> None:
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.update_task(
                UpdateTaskRequest(task_id="", status="active"),
            )
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_not_found_surfaces_as_grpc_not_found(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        repo_mock.update_task.return_value = None
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.update_task(
                UpdateTaskRequest(task_id="missing", status="active"),
            )
        assert exc_info.value.status == grpclib.const.Status.NOT_FOUND


@pytest.mark.asyncio
class TestListTasks:
    async def test_filters_by_user_id(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        repo_mock.list_tasks.return_value = [
            _task_row(id_="t1"),
            _task_row(id_="t2"),
        ]
        resp = await servicer.list_tasks(
            ListTasksRequest(user_id="user-1", scope=scope_for_company("co-1")),
        )
        assert [t.id for t in resp.tasks] == ["t1", "t2"]
        repo_mock.list_tasks.assert_awaited_once_with(
            user_id="user-1",
            project_id=None,
            company_id="co-1",
            status_filter=(),
        )

    async def test_drops_empty_status_filter_entries(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        await servicer.list_tasks(
            ListTasksRequest(
                user_id="u",
                status_filter=["active", "", "submitted", ""],
                scope=scope_for_company("co-1"),
            ),
        )
        kwargs = repo_mock.list_tasks.await_args.kwargs
        assert kwargs["status_filter"] == ("active", "submitted")

    async def test_rejects_when_neither_user_nor_project_set(
        self, servicer: StateServiceImpl,
    ) -> None:
        """A lens is given, so the ONLY thing left to refuse is the filter.

        Without the scope this test would pass on the tenant refusal instead and
        stop saying anything about user/project — green for the wrong reason.
        """
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.list_tasks(
                ListTasksRequest(scope=scope_for_company("co-1")),
            )
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT
        assert "user_id / project_id" in (exc_info.value.message or "")

    async def test_project_id_alone_is_sufficient(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        await servicer.list_tasks(
            ListTasksRequest(project_id="p", scope=scope_for_company("co-1")),
        )
        kwargs = repo_mock.list_tasks.await_args.kwargs
        assert kwargs["project_id"] == "p"
        assert kwargs["user_id"] is None

    async def test_a_cross_tenant_pass_applies_no_company_filter(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        """The wide lens the branch sweep uses reaches the repository as None.

        ``None`` means "no WHERE clause" and must stay reachable ONLY through an
        explicit ``all_companies`` — that is what the type buys.
        """
        await servicer.list_tasks(
            ListTasksRequest(project_id="p", scope=scope_every_company()),
        )
        assert repo_mock.list_tasks.await_args.kwargs["company_id"] is None


@pytest.mark.asyncio
class TestDeleteTask:
    async def test_happy_path_returns_true(
        self, servicer: StateServiceImpl,
    ) -> None:
        resp = await servicer.delete_task(
            DeleteTaskRequest(task_id="t", user_id="u"),
        )
        assert resp.deleted is True

    async def test_missing_or_not_owned_returns_false(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        repo_mock.delete_task.return_value = False
        resp = await servicer.delete_task(
            DeleteTaskRequest(task_id="t", user_id="other-user"),
        )
        assert resp.deleted is False

    @pytest.mark.parametrize(("field", "value"), [("task_id", ""), ("user_id", "")])
    async def test_rejects_missing_required_field(
        self, servicer: StateServiceImpl, field: str, value: str,
    ) -> None:
        kwargs = dict(task_id="t", user_id="u")
        kwargs[field] = value
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.delete_task(DeleteTaskRequest(**kwargs))
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT


class TestUpdateTaskRepoState:
    """ADR-046 (M5.1): per-repo working-state snapshot on the task row."""

    async def test_repo_state_json_parsed_and_forwarded(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        state = {"api": {"base_commit": "abc", "base_branch": "main"}}
        await servicer.update_task(
            UpdateTaskRequest(
                task_id="task-1", status="analyzing",
                repo_state_json=json.dumps(state),
            ),
        )
        kwargs = repo_mock.update_task.await_args.kwargs
        assert kwargs["repo_state"] == state

    async def test_invalid_repo_state_json_ignored(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        await servicer.update_task(
            UpdateTaskRequest(
                task_id="task-1", status="analyzing",
                repo_state_json="{broken",
            ),
        )
        assert repo_mock.update_task.await_args.kwargs["repo_state"] is None

    async def test_task_proto_carries_repo_state_json(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        row = repo_mock.update_task.return_value
        row.repo_state = {"api": {"base_commit": "abc"}}
        resp = await servicer.update_task(
            UpdateTaskRequest(task_id="task-1", status="active"),
        )
        assert json.loads(resp.task.repo_state_json) == row.repo_state
