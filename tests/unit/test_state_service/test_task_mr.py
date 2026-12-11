"""Unit tests for ``SetTaskMR`` RPC and Task MR-field surfacing (T1.9.a, ADR-024).

Covers:

* ``_task_to_proto`` surfaces ``mr_provider_id`` / ``mr_state`` /
  ``mr_web_url`` / ``mr_target_branch`` / ``mr_last_polled_at`` (NULL ↔
  empty/zero translation).
* ``StateServiceImpl.set_task_mr`` validation: empty task_id, junk
  mr_state, oversize strings, all-empty request body.
* Partial-update semantics — empty strings / zero timestamp mean "leave
  unchanged"; only the explicitly-set columns are forwarded to the
  repository as kwargs.
* ``set_task_mr`` returns ``updated=False`` when the row is missing
  (deletion race) instead of NOT_FOUND — matches ``set_project_last_polled_sha``.
"""
from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import grpclib
import pytest
from ai_council_proto.ai_council.state.v1 import (
    ListTasksForPollRequest,
    SetTaskMrRequest,
)
from state_service.models import Project, Repository, Task
from state_service.servicer import StateServiceImpl
from state_service.task_rpcs import _task_to_proto


def _task(
    *,
    id_: str = "task-1",
    mr_provider_id: str | None = None,
    mr_state: str | None = None,
    mr_web_url: str | None = None,
    mr_target_branch: str | None = None,
    mr_last_polled_at: datetime | None = None,
) -> Task:
    now = datetime.now(UTC)
    return Task(
        id=id_,
        user_id="user-1",
        project_id="proj-1",
        vm_id="vm-1",
        branch="feature/x",
        base_commit=None,
        stand_path=None,
        status="submitted",
        backend_config={},
        created_at=now,
        updated_at=now,
        mr_provider_id=mr_provider_id,
        mr_state=mr_state,
        mr_web_url=mr_web_url,
        mr_target_branch=mr_target_branch,
        mr_last_polled_at=mr_last_polled_at,
    )


class TestTaskToProtoSurfacesMRFields:
    def test_all_fields_set(self) -> None:
        polled_at = datetime(2026, 4, 24, 12, 30, 0, tzinfo=UTC)
        proto = _task_to_proto(
            _task(
                mr_provider_id="42",
                mr_state="open",
                mr_web_url="https://gitlab.com/acme/x/-/merge_requests/42",
                mr_target_branch="main",
                mr_last_polled_at=polled_at,
            ),
        )
        assert proto.mr_provider_id == "42"
        assert proto.mr_state == "open"
        assert proto.mr_web_url == "https://gitlab.com/acme/x/-/merge_requests/42"
        assert proto.mr_target_branch == "main"
        assert proto.mr_last_polled_at == int(polled_at.timestamp())

    def test_null_columns_become_empty_or_zero(self) -> None:
        # Pre-submission task: all MR columns are NULL at the DB layer.
        # Wire form translates to empty strings + 0 — same convention as the
        # rest of ``_task_to_proto`` (vm_id, base_commit, stand_path).
        proto = _task_to_proto(_task())
        assert proto.mr_provider_id == ""
        assert proto.mr_state == ""
        assert proto.mr_web_url == ""
        assert proto.mr_target_branch == ""
        assert proto.mr_last_polled_at == 0


@pytest.fixture
def repo_mock() -> MagicMock:
    repo = MagicMock()
    # Default happy path — repo confirms a row was updated.
    repo.set_task_mr = AsyncMock(return_value=True)
    return repo


@pytest.fixture
def servicer(repo_mock: MagicMock) -> StateServiceImpl:
    return StateServiceImpl(repo_mock)


@pytest.mark.asyncio
class TestSetTaskMRValidation:
    async def test_rejects_empty_task_id(
        self, servicer: StateServiceImpl,
    ) -> None:
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.set_task_mr(
                SetTaskMrRequest(task_id="", mr_state="open"),
            )
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT

    @pytest.mark.parametrize(
        "bad_state",
        [
            "OPEN",        # case-sensitive — vocabulary is lowercase
            "draft",       # GitLab "draft" is presented as title prefix, not a separate state
            "closed_lol",
            "deleted",     # task statuses ≠ MR states
            "abandoned",
        ],
    )
    async def test_rejects_unknown_mr_state(
        self, servicer: StateServiceImpl, bad_state: str,
    ) -> None:
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.set_task_mr(
                SetTaskMrRequest(task_id="task-1", mr_state=bad_state),
            )
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT

    @pytest.mark.parametrize(
        "ok_state",
        ["open", "merged", "closed", "locked"],
    )
    async def test_accepts_canonical_mr_states(
        self, servicer: StateServiceImpl, repo_mock: MagicMock, ok_state: str,
    ) -> None:
        await servicer.set_task_mr(
            SetTaskMrRequest(task_id="task-1", mr_state=ok_state),
        )
        repo_mock.set_task_mr.assert_awaited_once()
        assert repo_mock.set_task_mr.await_args.kwargs["mr_state"] == ok_state

    async def test_rejects_empty_request_body(
        self, servicer: StateServiceImpl,
    ) -> None:
        # All fields empty / zero — the call has no effect; treat it as a
        # caller bug rather than silently forwarding a no-op write.
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.set_task_mr(
                SetTaskMrRequest(task_id="task-1"),
            )
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_rejects_oversize_provider_id(
        self, servicer: StateServiceImpl,
    ) -> None:
        # VARCHAR(255) at the column. Reject before the DB so the
        # user-facing error is a clean validation failure, not an
        # IntegrityError wrapped as UNKNOWN.
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.set_task_mr(
                SetTaskMrRequest(task_id="task-1", mr_provider_id="x" * 256),
            )
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_rejects_oversize_web_url(
        self, servicer: StateServiceImpl,
    ) -> None:
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.set_task_mr(
                SetTaskMrRequest(task_id="task-1", mr_web_url="https://" + "a" * 1024),
            )
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_rejects_oversize_target_branch(
        self, servicer: StateServiceImpl,
    ) -> None:
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.set_task_mr(
                SetTaskMrRequest(task_id="task-1", mr_target_branch="b" * 256),
            )
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT


@pytest.mark.asyncio
class TestSetTaskMRPartialUpdateSemantics:
    async def test_only_explicit_fields_forwarded_to_repo(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        # P8.5 path — UI knows mr_provider_id + mr_web_url + mr_state +
        # mr_target_branch but does not stamp last_polled_at (the sweep
        # owns that timestamp).
        await servicer.set_task_mr(
            SetTaskMrRequest(
                task_id="task-1",
                mr_provider_id="42",
                mr_state="open",
                mr_web_url="https://gitlab.com/acme/x/-/merge_requests/42",
                mr_target_branch="main",
            ),
        )
        kwargs = repo_mock.set_task_mr.await_args.kwargs
        assert kwargs == {
            "mr_provider_id": "42",
            "mr_state": "open",
            "mr_web_url": "https://gitlab.com/acme/x/-/merge_requests/42",
            "mr_target_branch": "main",
        }

    async def test_sweep_path_only_state_and_polled_at(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        # T1.9.b sweep path — refreshes mr_state and stamps last_polled_at.
        # Other fields stay empty so the repo never receives stale ghost
        # writes.
        await servicer.set_task_mr(
            SetTaskMrRequest(
                task_id="task-1",
                mr_state="merged",
                mr_last_polled_at=1700000000,
            ),
        )
        kwargs = repo_mock.set_task_mr.await_args.kwargs
        assert "mr_provider_id" not in kwargs
        assert "mr_web_url" not in kwargs
        assert "mr_target_branch" not in kwargs
        assert kwargs["mr_state"] == "merged"
        assert kwargs["mr_last_polled_at"] == datetime.fromtimestamp(
            1700000000, tz=UTC,
        )

    async def test_negative_timestamp_rejected(
        self, servicer: StateServiceImpl,
    ) -> None:
        # 0 means "leave unchanged"; negative is unambiguously a bug.
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.set_task_mr(
                SetTaskMrRequest(task_id="task-1", mr_last_polled_at=-5),
            )
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT


@pytest.mark.asyncio
class TestSetTaskMRReturnSemantics:
    async def test_returns_updated_true_on_success(
        self, servicer: StateServiceImpl,
    ) -> None:
        resp = await servicer.set_task_mr(
            SetTaskMrRequest(task_id="task-1", mr_state="open"),
        )
        assert resp.updated is True

    async def test_returns_updated_false_on_deletion_race(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        # Sweep listed the task at status=submitted; user deleted it
        # before the watermark write landed. Surface as "no row touched"
        # so the sweep treats it as a benign skip.
        repo_mock.set_task_mr.return_value = False
        resp = await servicer.set_task_mr(
            SetTaskMrRequest(task_id="task-1", mr_state="merged"),
        )
        assert resp.updated is False


def _project(
    *,
    id_: str = "proj-1",
    provider: str = "github",
    provider_project_id: str = "acme/alpha",
    canonical_url: str = "https://github.com/acme/alpha",
) -> Project:
    now = datetime.now(UTC)
    project = Project(
        id=id_,
        name="demo",
        languages=[],
        created_at=now,
        updated_at=now,
    )
    # M8.1.b: the poll sweep derives forge identity from the first forge
    # repository of the project.
    project.repositories = [Repository(
        id=f"r-{id_}",
        project_id=id_,
        name="repo",
        provider=provider,
        canonical_url=canonical_url,
        provider_repo_id=provider_project_id,
        created_at=now,
    )]
    return project


@pytest.mark.asyncio
class TestListTasksForPoll:
    async def test_rejects_empty_status_filter(self) -> None:
        repo = MagicMock()
        repo.list_tasks_for_poll = AsyncMock(return_value=[])
        svc = StateServiceImpl(repo)
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await svc.list_tasks_for_poll(
                ListTasksForPollRequest(status_filter=[]),
            )
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT
        # Empty-only status strings are also stripped and rejected — this
        # prevents the sweep from accidentally hitting the whole table if
        # someone passes [""].
        repo.list_tasks_for_poll.assert_not_called()

    async def test_rejects_blank_only_status_filter(self) -> None:
        repo = MagicMock()
        repo.list_tasks_for_poll = AsyncMock(return_value=[])
        svc = StateServiceImpl(repo)
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await svc.list_tasks_for_poll(
                ListTasksForPollRequest(status_filter=[""]),
            )
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT

    async def test_projects_rows_onto_submitted_task_for_poll_shape(self) -> None:
        task = _task(
            id_="task-1",
            mr_provider_id="42",
            mr_state="open",
        )
        project = _project(
            id_="proj-1",
            provider="gitlab",
            provider_project_id="acme/alpha",
        )
        repo = MagicMock()
        repo.list_tasks_for_poll = AsyncMock(return_value=[(task, project)])
        svc = StateServiceImpl(repo)

        resp = await svc.list_tasks_for_poll(
            ListTasksForPollRequest(status_filter=["submitted"]),
        )
        assert len(resp.tasks) == 1
        t = resp.tasks[0]
        assert t.task_id == "task-1"
        assert t.user_id == "user-1"
        assert t.provider == "gitlab"
        assert t.provider_repo_id == "acme/alpha"
        assert t.mr_provider_id == "42"
        assert t.mr_state == "open"
        # Repo was called with the cleaned status_filter tuple (non-empty
        # strings only).
        call = repo.list_tasks_for_poll.await_args
        assert call.kwargs["status_filter"] == ("submitted",)


@pytest.mark.asyncio
class TestSetTaskRepoMr:
    """ADR-046 (M5.4.b): repo_name routes MR fields into repo_state."""

    async def test_repo_name_routes_to_repo_merge(
        self, servicer, repo_mock,
    ) -> None:
        repo_mock.set_task_repo_mr = AsyncMock(return_value=True)
        resp = await servicer.set_task_mr(SetTaskMrRequest(
            task_id="t-1", repo_name="api",
            mr_provider_id="42", mr_state="open",
            mr_web_url="https://gl/mr/42", mr_last_polled_at=123,
        ))
        assert resp.updated is True
        repo_mock.set_task_repo_mr.assert_awaited_once_with(
            "t-1", "api",
            {"mr_provider_id": "42", "mr_state": "open",
             "mr_web_url": "https://gl/mr/42"},
            mr_last_polled_at=123,
        )
        repo_mock.set_task_mr.assert_not_awaited()

    async def test_legacy_path_untouched_without_repo_name(
        self, servicer, repo_mock,
    ) -> None:
        await servicer.set_task_mr(SetTaskMrRequest(
            task_id="t-1", mr_state="merged",
        ))
        repo_mock.set_task_mr.assert_awaited_once()
