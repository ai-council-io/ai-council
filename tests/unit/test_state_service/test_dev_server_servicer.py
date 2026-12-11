"""Unit tests for the dev_server registry servicer (T10.4.b, P10)."""
from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import grpclib
import pytest
from ai_council_proto.ai_council.state.v1 import (
    GetDevServerRequest,
    ListDevServersRequest,
    RegisterDevServerRequest,
    UnregisterDevServerRequest,
    UpdateDevServerStatusRequest,
)
from state_service.models import DevServer
from state_service.servicer import StateServiceImpl

_NOW = datetime(2026, 5, 25, 12, 0, 0, tzinfo=UTC)


def _dev_server_row(
    *,
    task_id: str = "task-1",
    vm_id: str = "vm-1",
    port: int = 3000,
    pid: int = 1234,
    status: str = "starting",
    started_at: datetime | None = None,
    exit_code: int | None = None,
    error_message: str | None = None,
    container_host: str | None = None,
    entrypoints: str | None = None,
) -> DevServer:
    return DevServer(
        task_id=task_id,
        vm_id=vm_id,
        port=port,
        pid=pid,
        status=status,
        started_at=started_at or _NOW,
        exit_code=exit_code,
        error_message=error_message,
        container_host=container_host,
        entrypoints=entrypoints,
        created_at=_NOW,
        updated_at=_NOW,
    )


@pytest.fixture
def repo_mock() -> MagicMock:
    repo = MagicMock()
    repo.register_dev_server = AsyncMock(return_value=_dev_server_row())
    repo.update_dev_server_status = AsyncMock(
        return_value=_dev_server_row(status="running"),
    )
    repo.unregister_dev_server = AsyncMock(return_value=True)
    repo.get_dev_server = AsyncMock(return_value=_dev_server_row())
    repo.list_dev_servers_by_status = AsyncMock(return_value=[])
    return repo


@pytest.fixture
def servicer(repo_mock: MagicMock) -> StateServiceImpl:
    return StateServiceImpl(repo_mock)


# ---------------------------------------------------------------------------
# RegisterDevServer
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestRegisterDevServer:
    async def test_happy_path_returns_starting_row(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        resp = await servicer.register_dev_server(
            RegisterDevServerRequest(
                task_id="task-1",
                vm_id="vm-1",
                port=3000,
                pid=1234,
                started_at=int(_NOW.timestamp()),
            ),
        )
        assert resp.dev_server.task_id == "task-1"
        assert resp.dev_server.status == "starting"
        assert resp.dev_server.port == 3000
        assert resp.dev_server.pid == 1234
        # Started-at threaded straight through (caller passes agent's
        # value so durable + in-memory views agree).
        assert resp.dev_server.started_at == int(_NOW.timestamp())
        repo_mock.register_dev_server.assert_awaited_once()

    async def test_container_fields_forwarded_and_mapped(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        # Model B preview: container_host + entrypoints_json are forwarded to
        # the repo and echoed back through the proto mapper.
        entrypoints = '[{"service": "web", "port": 5173, "primary": true}]'
        repo_mock.register_dev_server = AsyncMock(
            return_value=_dev_server_row(
                container_host="172.20.0.5", entrypoints=entrypoints,
            ),
        )
        resp = await servicer.register_dev_server(
            RegisterDevServerRequest(
                task_id="task-1", vm_id="vm-1", port=30000, pid=1234,
                started_at=int(_NOW.timestamp()),
                container_host="172.20.0.5", entrypoints_json=entrypoints,
            ),
        )
        assert resp.dev_server.container_host == "172.20.0.5"
        assert resp.dev_server.entrypoints_json == entrypoints
        kwargs = repo_mock.register_dev_server.await_args.kwargs
        assert kwargs["container_host"] == "172.20.0.5"
        assert kwargs["entrypoints_json"] == entrypoints

    async def test_host_mode_register_maps_empty_container_fields(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        # Host mode: NULL columns map to empty-string proto sentinels.
        resp = await servicer.register_dev_server(
            RegisterDevServerRequest(
                task_id="task-1", vm_id="vm-1", port=3000, pid=1234,
                started_at=int(_NOW.timestamp()),
            ),
        )
        assert resp.dev_server.container_host == ""
        assert resp.dev_server.entrypoints_json == ""

    @pytest.mark.parametrize(
        ("field", "value", "expected_substring"),
        [
            ("task_id", "", "task_id is required"),
            ("vm_id", "", "vm_id is required"),
            ("port", 80, "out of range"),
            ("port", 1023, "out of range"),
            ("port", 65536, "out of range"),
            ("port", 0, "out of range"),
            ("pid", 0, "pid must be positive"),
            ("pid", -1, "pid must be positive"),
            ("started_at", 0, "started_at must be a positive"),
            ("started_at", -1, "started_at must be a positive"),
        ],
    )
    async def test_validation_rejected(
        self,
        servicer: StateServiceImpl,
        repo_mock: MagicMock,
        field: str,
        value: int | str,
        expected_substring: str,
    ) -> None:
        kwargs = {
            "task_id": "task-1",
            "vm_id": "vm-1",
            "port": 3000,
            "pid": 1234,
            "started_at": int(_NOW.timestamp()),
        }
        kwargs[field] = value
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.register_dev_server(RegisterDevServerRequest(**kwargs))
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT
        assert expected_substring in (exc_info.value.message or "")
        # Fail-fast — never touched repo.
        repo_mock.register_dev_server.assert_not_awaited()

    async def test_active_row_rejected_as_already_exists(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        """T10.4.followup-e L1: repo returns ``None`` when an active
        ``starting``/``running`` row holds the slot (ON CONFLICT WHERE
        rejected the in-place transition).  Servicer maps to
        ALREADY_EXISTS so the orchestrator activity can branch cleanly.
        """
        repo_mock.register_dev_server = AsyncMock(return_value=None)
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.register_dev_server(
                RegisterDevServerRequest(
                    task_id="task-1",
                    vm_id="vm-1",
                    port=3000,
                    pid=1234,
                    started_at=int(_NOW.timestamp()),
                ),
            )
        assert exc_info.value.status == grpclib.const.Status.ALREADY_EXISTS
        assert "active row" in (exc_info.value.message or "")

    async def test_repo_exception_propagates(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        """Unexpected repo exceptions (FK violation, transport error,
        etc.) must NOT be misclassified — propagate so the caller sees
        the real failure shape (no string-matching on error messages)."""
        repo_mock.register_dev_server = AsyncMock(
            side_effect=Exception(
                'insert or update on table "dev_server" violates foreign key '
                'constraint "dev_server_vm_id_fkey"',
            ),
        )
        with pytest.raises(Exception, match="foreign key"):
            await servicer.register_dev_server(
                RegisterDevServerRequest(
                    task_id="task-1",
                    vm_id="vm-missing",
                    port=3000,
                    pid=1234,
                    started_at=int(_NOW.timestamp()),
                ),
            )


# ---------------------------------------------------------------------------
# UpdateDevServerStatus
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestUpdateDevServerStatus:
    async def test_happy_path_returns_updated_row(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        """For non-terminal status (``running``), the servicer forces
        exit_code/error_message to None at the repo boundary regardless
        of proto defaults (semantic invariant: those columns are only
        meaningful when status is terminal)."""
        resp = await servicer.update_dev_server_status(
            UpdateDevServerStatusRequest(task_id="task-1", status="running"),
        )
        assert resp.dev_server.status == "running"
        repo_mock.update_dev_server_status.assert_awaited_once_with(
            task_id="task-1",
            status="running",
            exit_code=None,
            error_message=None,
            expected_from_statuses=None,
        )

    async def test_crashed_with_exit_code_and_error_message(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        repo_mock.update_dev_server_status = AsyncMock(
            return_value=_dev_server_row(
                status="crashed", exit_code=137, error_message="OOM kill",
            ),
        )
        resp = await servicer.update_dev_server_status(
            UpdateDevServerStatusRequest(
                task_id="task-1",
                status="crashed",
                exit_code=137,
                error_message="OOM kill",
            ),
        )
        assert resp.dev_server.status == "crashed"
        assert resp.dev_server.exit_code == 137
        assert resp.dev_server.error_message == "OOM kill"
        # Empty-string error_message → None at repo boundary (DB NULL).
        repo_mock.update_dev_server_status.assert_awaited_once_with(
            task_id="task-1",
            status="crashed",
            exit_code=137,
            error_message="OOM kill",
            expected_from_statuses=None,
        )

    async def test_empty_error_message_passed_as_none(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        """For terminal status, empty error_message normalises to None
        (DB NULL) — single "no error" sentinel at the column level."""
        await servicer.update_dev_server_status(
            UpdateDevServerStatusRequest(
                task_id="task-1", status="stopped",
            ),
        )
        # Default empty string → None for the repo / DB NULL.
        kwargs = repo_mock.update_dev_server_status.await_args.kwargs
        assert kwargs["error_message"] is None

    async def test_running_update_ignores_caller_exit_code(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        """Pin the semantic invariant fix (post-review): a caller doing
        ``UpdateDevServerStatus(status="running", exit_code=137)``
        — accidentally or via a buggy state-transition order — must
        NOT have the 137 land in the DB.  exit_code is meaningful
        only when status is terminal; for non-terminal status the
        servicer forces NULL at the repo boundary.

        Without this guard, the proto's "no NULL for int32" default-0
        semantics would silently overwrite a meaningful exit_code from
        a previous crashed-state flow."""
        await servicer.update_dev_server_status(
            UpdateDevServerStatusRequest(
                task_id="task-1", status="running",
                # Caller passes exit_code=137 by mistake / via a buggy
                # invalid transition.  The servicer must ignore it.
                exit_code=137, error_message="stale error from old crash",
            ),
        )
        kwargs = repo_mock.update_dev_server_status.await_args.kwargs
        assert kwargs["exit_code"] is None
        assert kwargs["error_message"] is None

    async def test_starting_update_ignores_caller_exit_code(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        """Symmetric to test_running_update_ignores_caller_exit_code —
        ``starting`` is the other non-terminal status; same invariant
        applies."""
        await servicer.update_dev_server_status(
            UpdateDevServerStatusRequest(
                task_id="task-1", status="starting",
                exit_code=42, error_message="should be dropped",
            ),
        )
        kwargs = repo_mock.update_dev_server_status.await_args.kwargs
        assert kwargs["exit_code"] is None
        assert kwargs["error_message"] is None

    async def test_stopped_with_clean_exit_passes_zero_through(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        """For terminal status, exit_code=0 IS meaningful (clean exit)
        and must be passed through to the DB.  Pin the distinction
        between "exit_code=0 because terminal+clean" (write 0) and
        "exit_code=0 because proto default for non-terminal" (write
        NULL — handled by test_running_update_ignores_caller_exit_code).
        """
        await servicer.update_dev_server_status(
            UpdateDevServerStatusRequest(
                task_id="task-1", status="stopped",
                # Default exit_code=0 — but for "stopped" this is the
                # legitimate clean-exit signal, NOT a default sentinel.
            ),
        )
        kwargs = repo_mock.update_dev_server_status.await_args.kwargs
        assert kwargs["exit_code"] == 0  # Clean exit, written through.

    async def test_missing_task_id_rejected(
        self, servicer: StateServiceImpl,
    ) -> None:
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.update_dev_server_status(
                UpdateDevServerStatusRequest(status="running"),
            )
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT

    @pytest.mark.parametrize("bad_status", ["", "RUNNING", "unknown", "deleted"])
    async def test_invalid_status_rejected(
        self, servicer: StateServiceImpl, bad_status: str,
    ) -> None:
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.update_dev_server_status(
                UpdateDevServerStatusRequest(task_id="task-1", status=bad_status),
            )
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT
        assert "status must be one of" in (exc_info.value.message or "")

    async def test_not_found_when_row_missing(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        """Repo returns None AND get_dev_server confirms the row really is
        absent — surface NOT_FOUND (legitimate "task never had a dev
        server" case)."""
        repo_mock.update_dev_server_status = AsyncMock(return_value=None)
        repo_mock.get_dev_server = AsyncMock(return_value=None)
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.update_dev_server_status(
                UpdateDevServerStatusRequest(task_id="task-missing", status="running"),
            )
        assert exc_info.value.status == grpclib.const.Status.NOT_FOUND

    async def test_not_in_expected_state_flag_when_repo_rejects(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        """T10.4.followup-e L1: when ``expected_from_statuses`` filter
        rejects the update but the row still exists, surface the soft
        ``not_in_expected_state`` flag — caller (orchestrator activity)
        can distinguish "row vanished mid-flight" from "row changed
        state mid-flight" and decide retry vs. cleanup."""
        repo_mock.update_dev_server_status = AsyncMock(return_value=None)
        # Row still exists but is e.g. in ``crashed`` while caller
        # expected ``starting`` — Stop racing into the cleanup.
        repo_mock.get_dev_server = AsyncMock(
            return_value=_dev_server_row(status="crashed"),
        )
        resp = await servicer.update_dev_server_status(
            UpdateDevServerStatusRequest(
                task_id="task-1",
                status="running",
                expected_from_statuses=["starting"],
            ),
        )
        assert resp.not_in_expected_state is True
        # No dev_server payload when the gate fires.
        assert resp.dev_server.task_id == ""
        # Repo received the filter verbatim.
        kwargs = repo_mock.update_dev_server_status.await_args.kwargs
        assert kwargs["expected_from_statuses"] == ("starting",)

    async def test_expected_from_statuses_forwarded_when_provided(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        """Happy path with non-empty filter — repo receives tuple form
        (not list), matching the pre-existing async-repo signature."""
        await servicer.update_dev_server_status(
            UpdateDevServerStatusRequest(
                task_id="task-1",
                status="running",
                expected_from_statuses=["starting"],
            ),
        )
        kwargs = repo_mock.update_dev_server_status.await_args.kwargs
        assert kwargs["expected_from_statuses"] == ("starting",)

    async def test_same_status_write_is_allowed(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        """T10.4.followup-e review pin: reconciliation sweep flips a
        row to ``crashed`` based on agent state.  When the row was
        already ``crashed`` (sweep ran twice without intervening agent
        recovery), the write must still land — to refresh
        ``error_message`` with the latest agent reason.  An earlier
        revision of the repo gated transitions through ALLOWED_TRANSITIONS
        which silently rejected ``crashed → crashed``; this pin
        guarantees we never reintroduce that regression."""
        repo_mock.update_dev_server_status = AsyncMock(
            return_value=_dev_server_row(
                status="crashed", exit_code=1,
                error_message="agent reconnected NOT_FOUND",
            ),
        )
        resp = await servicer.update_dev_server_status(
            UpdateDevServerStatusRequest(
                task_id="task-1",
                status="crashed",
                exit_code=1,
                error_message="agent reconnected NOT_FOUND",
            ),
        )
        assert resp.not_in_expected_state is False
        assert resp.dev_server.status == "crashed"


# ---------------------------------------------------------------------------
# UnregisterDevServer
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestUnregisterDevServer:
    async def test_happy_path_returns_deleted_true(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        resp = await servicer.unregister_dev_server(
            UnregisterDevServerRequest(task_id="task-1"),
        )
        assert resp.deleted is True
        repo_mock.unregister_dev_server.assert_awaited_once_with(
            "task-1", expected_statuses=None,
        )

    async def test_idempotent_returns_deleted_false(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        repo_mock.unregister_dev_server = AsyncMock(return_value=False)
        resp = await servicer.unregister_dev_server(
            UnregisterDevServerRequest(task_id="task-gone"),
        )
        assert resp.deleted is False

    async def test_expected_statuses_forwarded_when_provided(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        """T10.4.followup-e L1: caller-supplied filter for
        delete-only-if-in-status (Start activity failure cleanup uses
        ``("crashed",)`` to avoid racing a parallel Stop into wrong
        delete)."""
        await servicer.unregister_dev_server(
            UnregisterDevServerRequest(
                task_id="task-1",
                expected_statuses=["crashed"],
            ),
        )
        repo_mock.unregister_dev_server.assert_awaited_once_with(
            "task-1", expected_statuses=("crashed",),
        )

    async def test_missing_task_id_rejected(
        self, servicer: StateServiceImpl,
    ) -> None:
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.unregister_dev_server(UnregisterDevServerRequest())
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT


# ---------------------------------------------------------------------------
# GetDevServer
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestGetDevServer:
    async def test_happy_path(
        self, servicer: StateServiceImpl,
    ) -> None:
        resp = await servicer.get_dev_server(GetDevServerRequest(task_id="task-1"))
        assert resp.dev_server.task_id == "task-1"
        assert resp.dev_server.status == "starting"

    async def test_not_found(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        repo_mock.get_dev_server = AsyncMock(return_value=None)
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.get_dev_server(GetDevServerRequest(task_id="task-gone"))
        assert exc_info.value.status == grpclib.const.Status.NOT_FOUND

    async def test_missing_task_id_rejected(
        self, servicer: StateServiceImpl,
    ) -> None:
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.get_dev_server(GetDevServerRequest())
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT


# ---------------------------------------------------------------------------
# ListDevServers
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestListDevServers:
    async def test_happy_path_with_status_filter(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        repo_mock.list_dev_servers_by_status = AsyncMock(
            return_value=[
                _dev_server_row(task_id="t-1", status="starting"),
                _dev_server_row(task_id="t-2", status="running"),
            ],
        )
        resp = await servicer.list_dev_servers(
            ListDevServersRequest(status_filter=["starting", "running"]),
        )
        assert len(resp.dev_servers) == 2
        assert resp.dev_servers[0].task_id == "t-1"
        assert resp.dev_servers[1].task_id == "t-2"
        repo_mock.list_dev_servers_by_status.assert_awaited_once_with(
            ["starting", "running"],
        )

    async def test_empty_filter_rejected(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.list_dev_servers(ListDevServersRequest())
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT
        assert "at least one" in (exc_info.value.message or "")
        repo_mock.list_dev_servers_by_status.assert_not_awaited()

    async def test_whitespace_only_filter_rejected(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        """Defence: a caller passing `["", "   "]` should not bypass the
        empty-filter guard."""
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.list_dev_servers(
                ListDevServersRequest(status_filter=["", "   "]),
            )
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT
        repo_mock.list_dev_servers_by_status.assert_not_awaited()

    async def test_unknown_status_in_filter_rejected(
        self, servicer: StateServiceImpl, repo_mock: MagicMock,
    ) -> None:
        with pytest.raises(grpclib.GRPCError) as exc_info:
            await servicer.list_dev_servers(
                ListDevServersRequest(status_filter=["running", "GHOST"]),
            )
        assert exc_info.value.status == grpclib.const.Status.INVALID_ARGUMENT
        assert "unknown status" in (exc_info.value.message or "")
        repo_mock.list_dev_servers_by_status.assert_not_awaited()
