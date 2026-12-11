"""Tests for the dev-server orchestrator activities (T10.4.c.2.a).

Each activity is driven directly with mocked state-service stubs +
mocked ``dispatch_to_agent`` (the agent gRPC fan-out wrapper) +
mocked ``register_preview_route`` / ``unregister_preview_route``
(Caddy admin API helpers from T10.4.c.1).  The activities mostly
orchestrate I/O across these three boundaries — the bulk of test
value is in pinning the orchestration order + the error-path
cleanup semantics described in C-1..C-4.
"""
from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock, patch

import grpclib
import grpclib.const
import pytest
from ai_council_proto.ai_council.agent.v1 import (
    DevServerStatus,
    GetDevServerStatusResponse,
    RpcResponse,
    StartDevServerResponse,
    StopDevServerResponse,
)
from ai_council_proto.ai_council.common.v1 import Timestamp
from ai_council_proto.ai_council.state.v1 import (
    DeveloperVm,
    DevServer,
    GetDeveloperVmResponse,
    GetDevServerResponse,
    ListDevServersResponse,
    RegisterDevServerResponse,
    UnregisterDevServerResponse,
    UpdateDevServerStatusResponse,
)
from ai_council_shared.caddy_admin import CaddyAdminError
from orchestrator_service.activities.dev_server import (
    DEV_SERVER_BIND_FAILED_ERROR_TYPE,
    DEV_SERVER_INVALID_ARG_ERROR_TYPE,
    DEV_SERVER_PORT_POOL_EXHAUSTED_ERROR_TYPE,
    DEV_SERVER_VM_HOST_MISSING_ERROR_TYPE,
    allocate_dev_server_port,
    build_get_dev_server_status_rpc_request,
    build_start_dev_server_rpc_request,
    build_stop_dev_server_rpc_request,
    get_dev_server_status,
    list_running_dev_servers,
    reconcile_dev_server,
    start_dev_server,
    stop_dev_server,
)
from orchestrator_service.activities.dispatch_agent import DispatchToAgentResult
from temporalio.exceptions import ApplicationError

from tests.unit.grpc_stub_seam import fake_create_stub

_MODULE = "orchestrator_service.activities.dev_server"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _state_stub(**methods) -> MagicMock:  # noqa: ANN003
    """Build a StateServiceStub MagicMock with given async methods.

    Each kw maps a stub method name to a return-value (or an exception
    instance to raise).  Methods not listed remain bare MagicMock —
    if the activity calls one, the test surfaces a clear ``not awaited``
    failure.
    """
    stub = MagicMock()
    for name, value in methods.items():
        if isinstance(value, BaseException):
            setattr(stub, name, AsyncMock(side_effect=value))
        else:
            setattr(stub, name, AsyncMock(return_value=value))
    return stub


def _patch_state(stub: MagicMock):  # noqa: ANN202
    """Patch the stub factory so the activity gets ``stub``.

    Tests use it as a contextmanager:
        with _patch_state(my_stub):
            await activity(...)
    """
    return patch(
        f"{_MODULE}.create_stub",
        side_effect=fake_create_stub(StateServiceStub=stub),
    )


def _patch_channel():  # noqa: ANN202
    """Neutralise the channel teardown.

    Opening the channel is no longer separable from building the stub — that is
    what stopped a stub from being built without a deadline (AF-152) — so the
    open half lives in `_patch_state` now and only the close half is left here.
    """
    return patch.multiple(
        _MODULE,
        close_channel_safely=AsyncMock(),
    )


def _patch_dispatch(*results):  # noqa: ANN002, ANN202
    """Patch ``dispatch_to_agent`` to return the given sequence of
    results.  Each call consumes one.
    """
    return patch(
        f"{_MODULE}.dispatch_to_agent",
        new=AsyncMock(side_effect=list(results)),
    )


def _patch_dispatch_single(result):  # noqa: ANN001, ANN202
    return patch(
        f"{_MODULE}.dispatch_to_agent",
        new=AsyncMock(return_value=result),
    )


def _agent_status_reply(
    status: DevServerStatus, pid: int = 1234,
) -> DispatchToAgentResult:
    """Build a DispatchToAgentResult carrying a GetDevServerStatusResponse."""
    return DispatchToAgentResult(
        rpc_response_json=RpcResponse(
            get_dev_server_status=GetDevServerStatusResponse(
                status=status, pid=pid,
            ),
        ).to_json(),
        error="",
    )


def _agent_start_reply(
    port: int = 3000, pid: int = 1234, started_at_seconds: int = 1_700_000_000,
) -> DispatchToAgentResult:
    return DispatchToAgentResult(
        rpc_response_json=RpcResponse(
            start_dev_server=StartDevServerResponse(
                port=port, pid=pid,
                started_at=Timestamp(seconds=started_at_seconds, nanos=0),
            ),
        ).to_json(),
        error="",
    )


def _agent_stop_reply(
    was_running: bool = True, exit_code: int = 143,
) -> DispatchToAgentResult:
    return DispatchToAgentResult(
        rpc_response_json=RpcResponse(
            stop_dev_server=StopDevServerResponse(
                was_running=was_running, exit_code=exit_code,
            ),
        ).to_json(),
        error="",
    )


def _dev_server_row(
    *, task_id: str = "t1", vm_id: str = "vm-1", port: int = 3000,
    status: str = "starting", pid: int = 0,
    started_at: int = 1_700_000_000,
) -> DevServer:
    return DevServer(
        task_id=task_id, vm_id=vm_id, port=port, pid=pid,
        status=status, started_at=started_at, updated_at=started_at,
    )


# ---------------------------------------------------------------------------
# Builders (pure functions)
# ---------------------------------------------------------------------------


class TestRpcRequestBuilders:
    def test_start_builder_carries_oneof_branch(self) -> None:
        request_json = build_start_dev_server_rpc_request(
            request_id="req-1", task_id="t-1",
            command="npm run dev", port=3000,
            env={"NODE_ENV": "development"},
        )
        payload = json.loads(request_json)
        assert payload["requestId"] == "req-1"
        assert "startDevServer" in payload
        assert payload["startDevServer"]["taskId"] == "t-1"
        assert payload["startDevServer"]["command"] == "npm run dev"
        assert payload["startDevServer"]["port"] == 3000
        assert payload["startDevServer"]["env"]["NODE_ENV"] == "development"

    def test_stop_builder_carries_oneof_branch(self) -> None:
        request_json = build_stop_dev_server_rpc_request(
            request_id="req-2", task_id="t-2",
        )
        payload = json.loads(request_json)
        assert payload["requestId"] == "req-2"
        assert "stopDevServer" in payload
        assert payload["stopDevServer"]["taskId"] == "t-2"

    def test_get_status_builder_carries_oneof_branch(self) -> None:
        request_json = build_get_dev_server_status_rpc_request(
            request_id="req-3", task_id="t-3",
        )
        payload = json.loads(request_json)
        assert payload["requestId"] == "req-3"
        assert "getDevServerStatus" in payload
        assert payload["getDevServerStatus"]["taskId"] == "t-3"


# ---------------------------------------------------------------------------
# list_running_dev_servers (C-4 sweep foundation)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestListRunningDevServers:
    async def test_returns_task_vm_pairs(self) -> None:
        """Surface only ``task_id`` + ``vm_id`` — the narrow shape that
        keeps Temporal history compact when the sweep workflow iterates."""
        stub = _state_stub(
            list_dev_servers=ListDevServersResponse(dev_servers=[
                _dev_server_row(task_id="t-a", vm_id="vm-1", port=30000),
                _dev_server_row(task_id="t-b", vm_id="vm-2", port=30001),
            ]),
        )
        with _patch_state(stub), _patch_channel():
            rows = await list_running_dev_servers()
        assert [(r.task_id, r.vm_id) for r in rows] == [
            ("t-a", "vm-1"), ("t-b", "vm-2"),
        ]
        # Verify the filter list passed to state-service is exactly
        # ["running"] — historical bugs in this codebase have been
        # caused by accidentally adding "starting" here, which makes
        # the sweep prematurely reconcile dev servers still in the
        # C-3 bind-verification window.
        assert stub.list_dev_servers.await_args is not None
        req = stub.list_dev_servers.await_args.args[0]
        assert list(req.status_filter) == ["running"]

    async def test_empty_response_returns_empty_list(self) -> None:
        stub = _state_stub(
            list_dev_servers=ListDevServersResponse(dev_servers=[]),
        )
        with _patch_state(stub), _patch_channel():
            rows = await list_running_dev_servers()
        assert rows == []

    async def test_state_service_failure_propagates(self) -> None:
        """Transport failure propagates so Temporal retry decides — the
        workflow skips a tick if state-service is briefly down."""
        stub = _state_stub(
            list_dev_servers=grpclib.GRPCError(
                grpclib.const.Status.UNAVAILABLE, "down",
            ),
        )
        with _patch_state(stub), _patch_channel(), \
                pytest.raises(grpclib.GRPCError) as exc_info:
            await list_running_dev_servers()
        assert exc_info.value.status == grpclib.const.Status.UNAVAILABLE


# ---------------------------------------------------------------------------
# allocate_dev_server_port (C-1)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestAllocateDevServerPort:
    async def test_empty_vm_id_rejected(self) -> None:
        with pytest.raises(ApplicationError) as exc_info:
            await allocate_dev_server_port("")
        assert exc_info.value.type == DEV_SERVER_INVALID_ARG_ERROR_TYPE
        assert exc_info.value.non_retryable is True

    async def test_empty_pool_returns_first_port(self) -> None:
        """No existing dev servers → first port in range."""
        stub = _state_stub(
            list_dev_servers=ListDevServersResponse(dev_servers=[]),
        )
        with _patch_state(stub), _patch_channel():
            port = await allocate_dev_server_port("vm-1")
        assert port == 30000

    async def test_skips_used_ports_for_same_vm(self) -> None:
        """Used ports on this VM are skipped; gaps filled lowest-first."""
        stub = _state_stub(
            list_dev_servers=ListDevServersResponse(dev_servers=[
                _dev_server_row(task_id="t-a", vm_id="vm-1", port=30000),
                _dev_server_row(task_id="t-b", vm_id="vm-1", port=30001),
                _dev_server_row(task_id="t-d", vm_id="vm-1", port=30003),
            ]),
        )
        with _patch_state(stub), _patch_channel():
            port = await allocate_dev_server_port("vm-1")
        # 30002 is the lowest gap.
        assert port == 30002

    async def test_ignores_other_vms_ports(self) -> None:
        """Ports used on a DIFFERENT VM don't constrain this VM."""
        stub = _state_stub(
            list_dev_servers=ListDevServersResponse(dev_servers=[
                _dev_server_row(task_id="t-a", vm_id="vm-other", port=30000),
                _dev_server_row(task_id="t-b", vm_id="vm-other", port=30001),
            ]),
        )
        with _patch_state(stub), _patch_channel():
            port = await allocate_dev_server_port("vm-1")
        # vm-1 has no in-use ports.
        assert port == 30000

    async def test_pool_exhausted_raises(self) -> None:
        """Every port in the configured range is in use → non-retryable
        ApplicationError."""
        with patch(f"{_MODULE}.settings") as fake_settings:
            fake_settings.state_service_host = "state-service:50054"
            fake_settings.dev_server_port_range_start = 30000
            # Tiny range so we can exhaust it.
            fake_settings.dev_server_port_range_end = 30002
            stub = _state_stub(
                list_dev_servers=ListDevServersResponse(dev_servers=[
                    _dev_server_row(task_id="a", vm_id="vm-1", port=30000),
                    _dev_server_row(task_id="b", vm_id="vm-1", port=30001),
                    _dev_server_row(task_id="c", vm_id="vm-1", port=30002),
                ]),
            )
            with _patch_state(stub), _patch_channel(), pytest.raises(ApplicationError) as exc_info:
                await allocate_dev_server_port("vm-1")
        assert exc_info.value.type == DEV_SERVER_PORT_POOL_EXHAUSTED_ERROR_TYPE
        assert exc_info.value.non_retryable is True

    async def test_state_service_propagates_transport_error(self) -> None:
        """Transport-level state-service errors propagate so Temporal
        retry can decide."""
        stub = _state_stub(
            list_dev_servers=grpclib.GRPCError(
                grpclib.const.Status.UNAVAILABLE, "down",
            ),
        )
        with _patch_state(stub), _patch_channel(), pytest.raises(grpclib.GRPCError) as exc_info:
            await allocate_dev_server_port("vm-1")
        assert exc_info.value.status == grpclib.const.Status.UNAVAILABLE


# ---------------------------------------------------------------------------
# start_dev_server (C-1 + C-2 + C-3)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestStartDevServerInputGuards:
    async def test_empty_task_id_rejected(self) -> None:
        with pytest.raises(ApplicationError) as exc_info:
            await start_dev_server("", "vm-1", "npm run dev", 30000)
        assert exc_info.value.type == DEV_SERVER_INVALID_ARG_ERROR_TYPE
        assert exc_info.value.non_retryable is True

    async def test_empty_vm_id_rejected(self) -> None:
        with pytest.raises(ApplicationError) as exc_info:
            await start_dev_server("t-1", "", "npm run dev", 30000)
        assert exc_info.value.type == DEV_SERVER_INVALID_ARG_ERROR_TYPE

    async def test_empty_command_rejected(self) -> None:
        with pytest.raises(ApplicationError) as exc_info:
            await start_dev_server("t-1", "vm-1", "", 30000)
        assert exc_info.value.type == DEV_SERVER_INVALID_ARG_ERROR_TYPE

    async def test_port_zero_rejected_per_c1(self) -> None:
        """C-1 guard: Council owns allocation; passing port=0 would tell
        agent to pick an ephemeral port → Caddy route mismatch."""
        with pytest.raises(ApplicationError) as exc_info:
            await start_dev_server("t-1", "vm-1", "npm run dev", 0)
        assert exc_info.value.type == DEV_SERVER_INVALID_ARG_ERROR_TYPE
        assert "C-1" in str(exc_info.value)


@pytest.mark.asyncio
class TestStartDevServerC2EnvGuard:
    async def test_env_port_matching_allocated_accepted(self) -> None:
        """When caller passes ``env['PORT']`` and it matches the
        allocated port, Start proceeds."""
        stub = _state_stub(
            get_developer_vm=GetDeveloperVmResponse(
                vm=DeveloperVm(id="vm-1", vm_host="1.2.3.4"),
            ),
            register_dev_server=RegisterDevServerResponse(
                dev_server=_dev_server_row(),
            ),
            update_dev_server_status=UpdateDevServerStatusResponse(
                dev_server=_dev_server_row(status="running"),
            ),
        )
        with _patch_state(stub), _patch_channel(), \
                _patch_dispatch(
                    _agent_start_reply(),
                    _agent_status_reply(DevServerStatus.RUNNING),
                ), \
                patch(f"{_MODULE}.register_preview_route", new=AsyncMock()):
            result = await start_dev_server(
                "t-1", "vm-1", "npm run dev", 30000,
                env={"PORT": "30000", "NODE_ENV": "dev"},
            )
        assert result.port == 30000

    async def test_env_port_mismatch_rejected(self) -> None:
        """C-2 guard: ``env['PORT']`` disagreeing with allocated port
        → non-retryable ApplicationError."""
        with pytest.raises(ApplicationError) as exc_info:
            await start_dev_server(
                "t-1", "vm-1", "npm run dev", 30000,
                env={"PORT": "3000"},
            )
        assert exc_info.value.type == DEV_SERVER_INVALID_ARG_ERROR_TYPE
        assert "C-2" in str(exc_info.value)

    async def test_env_port_non_integer_rejected(self) -> None:
        """C-2 guard: non-integer ``env['PORT']`` is a misconfiguration
        even before allocation comparison."""
        with pytest.raises(ApplicationError) as exc_info:
            await start_dev_server(
                "t-1", "vm-1", "npm run dev", 30000,
                env={"PORT": "not-a-number"},
            )
        assert exc_info.value.type == DEV_SERVER_INVALID_ARG_ERROR_TYPE


@pytest.mark.asyncio
class TestStartDevServerVMHostGate:
    async def test_missing_vm_host_fails_fast(self) -> None:
        """Operator hasn't registered VM's network address (T10.4.c.0
        NULL → empty-string sentinel) → non-retryable fail-fast so the
        UI can surface "set the address in Settings → VMs"."""
        stub = _state_stub(
            get_developer_vm=GetDeveloperVmResponse(
                vm=DeveloperVm(id="vm-1", vm_host=""),
            ),
        )
        with _patch_state(stub), _patch_channel(), pytest.raises(ApplicationError) as exc_info:
            await start_dev_server("t-1", "vm-1", "npm run dev", 30000)
        assert exc_info.value.type == DEV_SERVER_VM_HOST_MISSING_ERROR_TYPE
        assert exc_info.value.non_retryable is True

    async def test_vm_not_found_fails_fast(self) -> None:
        """NOT_FOUND on the VM lookup → non-retryable."""
        stub = _state_stub(
            get_developer_vm=grpclib.GRPCError(
                grpclib.const.Status.NOT_FOUND, "unknown vm",
            ),
        )
        with _patch_state(stub), _patch_channel(), pytest.raises(ApplicationError) as exc_info:
            await start_dev_server("t-1", "vm-unknown", "npm run dev", 30000)
        assert exc_info.value.type == DEV_SERVER_INVALID_ARG_ERROR_TYPE


@pytest.mark.asyncio
class TestStartDevServerC3BindVerification:
    async def test_running_within_window_succeeds(self) -> None:
        """Agent reports RUNNING on first poll → Caddy registered, state
        flipped to running, success result."""
        stub = _state_stub(
            get_developer_vm=GetDeveloperVmResponse(
                vm=DeveloperVm(id="vm-1", vm_host="vm.example"),
            ),
            register_dev_server=RegisterDevServerResponse(
                dev_server=_dev_server_row(),
            ),
            update_dev_server_status=UpdateDevServerStatusResponse(
                dev_server=_dev_server_row(status="running"),
            ),
        )
        register_caddy = AsyncMock()
        with _patch_state(stub), _patch_channel(), \
                _patch_dispatch(
                    _agent_start_reply(pid=4242),
                    _agent_status_reply(DevServerStatus.RUNNING, pid=4242),
                ), \
                patch(f"{_MODULE}.register_preview_route", new=register_caddy):
            result = await start_dev_server(
                "t-1", "vm-1", "npm run dev", 30000,
            )
        assert result.task_id == "t-1"
        assert result.port == 30000
        assert result.pid == 4242
        assert result.preview_url == "http://t-1.preview.localhost"
        # Caddy was registered with vm_host + port.
        register_caddy.assert_awaited_once()
        assert register_caddy.await_args is not None
        kwargs = register_caddy.await_args.kwargs
        assert kwargs["task_id"] == "t-1"
        assert kwargs["vm_host"] == "vm.example"
        assert kwargs["port"] == 30000
        # T10.3: default settings.preview_auth_upstream is "" →
        # auth_upstream passed as None (foundation-only mode, no
        # forward_auth handler installed).
        assert kwargs["auth_upstream"] is None
        # state flipped to running.
        stub.update_dev_server_status.assert_awaited_once()
        assert stub.update_dev_server_status.await_args is not None
        req = stub.update_dev_server_status.await_args.args[0]
        assert req.status == "running"

    async def test_auth_upstream_setting_passes_through_to_caddy(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """T10.3 self-review pin: when settings.preview_auth_upstream is
        configured (production with multi-tenant gate enabled), the
        orchestrator activity MUST pass the value through to
        register_preview_route — otherwise the forward_auth handler
        never gets installed in real production routes and T10.3's
        gate is dead code regardless of how thoroughly the endpoint
        validates cookies."""
        monkeypatch.setattr(
            f"{_MODULE}.settings.preview_auth_upstream",
            "api-gateway:8000",
        )
        stub = _state_stub(
            get_developer_vm=GetDeveloperVmResponse(
                vm=DeveloperVm(id="vm-1", vm_host="vm.example"),
            ),
            register_dev_server=RegisterDevServerResponse(
                dev_server=_dev_server_row(),
            ),
            update_dev_server_status=UpdateDevServerStatusResponse(
                dev_server=_dev_server_row(status="running"),
            ),
        )
        register_caddy = AsyncMock()
        with _patch_state(stub), _patch_channel(), \
                _patch_dispatch(
                    _agent_start_reply(pid=4242),
                    _agent_status_reply(DevServerStatus.RUNNING, pid=4242),
                ), \
                patch(f"{_MODULE}.register_preview_route", new=register_caddy):
            await start_dev_server("t-1", "vm-1", "npm run dev", 30000)
        # The activity wired preview_auth_upstream into the Caddy
        # registration call; downstream _build_route_json (covered by
        # caddy_admin tests) handles the forward_auth handler insertion.
        assert register_caddy.await_args is not None
        kwargs = register_caddy.await_args.kwargs
        assert kwargs["auth_upstream"] == "api-gateway:8000"

    async def test_crashed_within_window_tears_down(self) -> None:
        """Agent reports CRASHED during the bind-verification poll →
        non-retryable ApplicationError(BIND_FAILED) + state row + Caddy
        cleaned up (best-effort)."""
        stub = _state_stub(
            get_developer_vm=GetDeveloperVmResponse(
                vm=DeveloperVm(id="vm-1", vm_host="vm.example"),
            ),
            register_dev_server=RegisterDevServerResponse(
                dev_server=_dev_server_row(),
            ),
            unregister_dev_server=UnregisterDevServerResponse(deleted=True),
        )
        unregister_caddy = AsyncMock()
        with _patch_state(stub), _patch_channel(), \
                _patch_dispatch(
                    _agent_start_reply(),
                    _agent_status_reply(DevServerStatus.CRASHED),
                ), \
                patch(f"{_MODULE}.register_preview_route", new=AsyncMock()), \
                patch(
                    f"{_MODULE}.unregister_preview_route",
                    new=unregister_caddy,
                ), pytest.raises(ApplicationError) as exc_info:
            await start_dev_server(
                "t-1", "vm-1", "npm run dev", 30000,
            )
        assert exc_info.value.type == DEV_SERVER_BIND_FAILED_ERROR_TYPE
        assert exc_info.value.non_retryable is True
        # Cleanup: Caddy unregister + state unregister.
        unregister_caddy.assert_awaited()
        stub.unregister_dev_server.assert_awaited_once()

    async def test_preview_url_uses_configured_scheme(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """T10.2 deferred wildcard cert will flip ``preview_scheme`` to
        ``https`` — verify the result URL respects the setting so the
        switch is a config flip, not a code change."""
        monkeypatch.setattr(f"{_MODULE}.settings.preview_scheme", "https")
        stub = _state_stub(
            get_developer_vm=GetDeveloperVmResponse(
                vm=DeveloperVm(id="vm-1", vm_host="vm.example"),
            ),
            register_dev_server=RegisterDevServerResponse(
                dev_server=_dev_server_row(),
            ),
            update_dev_server_status=UpdateDevServerStatusResponse(
                dev_server=_dev_server_row(status="running"),
            ),
        )
        with _patch_state(stub), _patch_channel(), \
                _patch_dispatch(
                    _agent_start_reply(),
                    _agent_status_reply(DevServerStatus.RUNNING),
                ), \
                patch(f"{_MODULE}.register_preview_route", new=AsyncMock()):
            result = await start_dev_server(
                "t-1", "vm-1", "npm run dev", 30000,
            )
        assert result.preview_url == "https://t-1.preview.localhost"

    async def test_starting_then_running_multi_poll(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Agent reports STARTING for two polls then RUNNING on the
        third → C-3 loop should iterate through all three before
        registering Caddy.  Verifies the polling actually polls instead
        of returning on the first GetDevServerStatus reply.

        Patches ``asyncio.sleep`` to a no-op so the test runs in
        milliseconds — the real-world cadence is 500 ms between polls
        which would make the suite slow."""
        stub = _state_stub(
            get_developer_vm=GetDeveloperVmResponse(
                vm=DeveloperVm(id="vm-1", vm_host="vm.example"),
            ),
            register_dev_server=RegisterDevServerResponse(
                dev_server=_dev_server_row(),
            ),
            update_dev_server_status=UpdateDevServerStatusResponse(
                dev_server=_dev_server_row(status="running"),
            ),
        )
        # Monkeypatch asyncio.sleep inside the module's namespace so the
        # poll loop iterates instantly.  Only this module's import of
        # asyncio is patched — the rest of the test suite keeps real sleep.
        async def _instant_sleep(_seconds: float) -> None:
            return None

        monkeypatch.setattr(f"{_MODULE}.asyncio.sleep", _instant_sleep)

        dispatch_mock = AsyncMock(side_effect=[
            _agent_start_reply(),
            _agent_status_reply(DevServerStatus.UNSPECIFIED),  # first poll
            _agent_status_reply(DevServerStatus.UNSPECIFIED),  # second poll
            _agent_status_reply(DevServerStatus.RUNNING, pid=4242),  # third
        ])
        with _patch_state(stub), _patch_channel(), \
                patch(f"{_MODULE}.dispatch_to_agent", new=dispatch_mock), \
                patch(f"{_MODULE}.register_preview_route", new=AsyncMock()):
            result = await start_dev_server(
                "t-1", "vm-1", "npm run dev", 30000,
            )
        assert result.pid == 4242
        # 1 Start dispatch + 3 status polls = 4 agent calls.
        assert dispatch_mock.await_count == 4  # noqa: PLR2004


@pytest.mark.asyncio
class TestStartDevServerCaddyFailure:
    async def test_caddy_4xx_is_non_retryable(self) -> None:
        """Caddy admin returning 400 (bad route shape) → non-retryable
        ApplicationError (caller's input is wrong)."""
        stub = _state_stub(
            get_developer_vm=GetDeveloperVmResponse(
                vm=DeveloperVm(id="vm-1", vm_host="vm.example"),
            ),
            register_dev_server=RegisterDevServerResponse(
                dev_server=_dev_server_row(),
            ),
            unregister_dev_server=UnregisterDevServerResponse(deleted=True),
        )
        with (
            _patch_state(stub),
            _patch_channel(),
            _patch_dispatch(
                _agent_start_reply(),
                _agent_status_reply(DevServerStatus.RUNNING),
            ),
            patch(
                f"{_MODULE}.register_preview_route",
                new=AsyncMock(side_effect=CaddyAdminError(
                    "bad route", status_code=400,
                )),
            ),
            patch(f"{_MODULE}.unregister_preview_route", new=AsyncMock()),
            pytest.raises(ApplicationError) as exc_info,
        ):
            await start_dev_server(
                "t-1", "vm-1", "npm run dev", 30000,
            )
        assert exc_info.value.type == DEV_SERVER_INVALID_ARG_ERROR_TYPE

    async def test_caddy_5xx_propagates_for_temporal_retry(self) -> None:
        """Caddy 5xx → propagate the raw CaddyAdminError so Temporal's
        retry policy can re-run the whole activity."""
        stub = _state_stub(
            get_developer_vm=GetDeveloperVmResponse(
                vm=DeveloperVm(id="vm-1", vm_host="vm.example"),
            ),
            register_dev_server=RegisterDevServerResponse(
                dev_server=_dev_server_row(),
            ),
            unregister_dev_server=UnregisterDevServerResponse(deleted=True),
        )
        with (
            _patch_state(stub),
            _patch_channel(),
            _patch_dispatch(
                _agent_start_reply(),
                _agent_status_reply(DevServerStatus.RUNNING),
            ),
            patch(
                f"{_MODULE}.register_preview_route",
                new=AsyncMock(side_effect=CaddyAdminError(
                    "overloaded", status_code=503,
                )),
            ),
            patch(f"{_MODULE}.unregister_preview_route", new=AsyncMock()),
            pytest.raises(CaddyAdminError) as exc_info,
        ):
            await start_dev_server(
                "t-1", "vm-1", "npm run dev", 30000,
            )
        assert exc_info.value.status_code == 503


# ---------------------------------------------------------------------------
# stop_dev_server
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestStopDevServer:
    async def test_empty_task_id_rejected(self) -> None:
        with pytest.raises(ApplicationError) as exc_info:
            await stop_dev_server("", "vm-1")
        assert exc_info.value.type == DEV_SERVER_INVALID_ARG_ERROR_TYPE

    async def test_happy_path_caddy_then_agent_then_state(self) -> None:
        """Order pin: Caddy unregister → agent Stop → state Unregister.
        A partial failure between steps 1 and 2 must leave no stale
        route pointing at a dying subprocess."""
        stub = _state_stub(
            unregister_dev_server=UnregisterDevServerResponse(deleted=True),
        )
        unregister_caddy = AsyncMock()
        with _patch_state(stub), _patch_channel(), \
                _patch_dispatch_single(_agent_stop_reply()), \
                patch(
                    f"{_MODULE}.unregister_preview_route",
                    new=unregister_caddy,
                ):
            result = await stop_dev_server("t-1", "vm-1")
        assert result.task_id == "t-1"
        assert result.was_running is True
        assert result.exit_code == 143
        unregister_caddy.assert_awaited_once()
        stub.unregister_dev_server.assert_awaited_once()

    async def test_idempotent_when_agent_has_no_record(self) -> None:
        """Agent ``was_running=False`` → still success (idempotent)."""
        stub = _state_stub(
            unregister_dev_server=UnregisterDevServerResponse(deleted=False),
        )
        with _patch_state(stub), _patch_channel(), \
                _patch_dispatch_single(_agent_stop_reply(
                    was_running=False, exit_code=0,
                )), \
                patch(
                    f"{_MODULE}.unregister_preview_route", new=AsyncMock(),
                ):
            result = await stop_dev_server("t-1", "vm-1")
        assert result.was_running is False

    async def test_agent_op_error_surfaces_non_retryable(self) -> None:
        """Agent reporting an op-level error (RpcResponse.error
        non-empty) → non-retryable ApplicationError; durable state row
        is left as-is for the operator to inspect."""
        with _patch_channel(), \
                patch(
                    f"{_MODULE}.unregister_preview_route", new=AsyncMock(),
                ), \
                patch(
                    f"{_MODULE}.dispatch_to_agent",
                    new=AsyncMock(return_value=DispatchToAgentResult(
                        rpc_response_json=RpcResponse().to_json(),
                        error="handler exploded",
                    )),
                ), pytest.raises(ApplicationError) as exc_info:
            await stop_dev_server("t-1", "vm-1")
        assert exc_info.value.type == DEV_SERVER_INVALID_ARG_ERROR_TYPE
        assert "handler exploded" in str(exc_info.value)


# ---------------------------------------------------------------------------
# get_dev_server_status
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestGetDevServerStatus:
    async def test_running_passthrough(self) -> None:
        with _patch_dispatch_single(
            _agent_status_reply(DevServerStatus.RUNNING, pid=4242),
        ):
            result = await get_dev_server_status("t-1", "vm-1")
        assert result.status == "RUNNING"
        assert result.pid == 4242

    async def test_not_found_passthrough(self) -> None:
        """NOT_FOUND surfaces with pid=0 — agent had no record."""
        with _patch_dispatch_single(
            _agent_status_reply(DevServerStatus.NOT_FOUND, pid=0),
        ):
            result = await get_dev_server_status("t-1", "vm-1")
        assert result.status == "NOT_FOUND"
        assert result.pid == 0


# ---------------------------------------------------------------------------
# reconcile_dev_server (C-4)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestReconcileDevServer:
    async def test_no_state_row_noop(self) -> None:
        """Reconcile on a task with no durable row → no-op result,
        no agent call, no Caddy call."""
        stub = _state_stub(
            get_dev_server=grpclib.GRPCError(
                grpclib.const.Status.NOT_FOUND, "no row",
            ),
        )
        with _patch_state(stub), _patch_channel():
            # No dispatch / Caddy patches needed — they should not be called.
            result = await reconcile_dev_server("t-1", "vm-1")
        assert result.state_changed is False
        assert result.state_status_before == "(no row)"
        assert result.state_status_after == "(no row)"

    async def test_running_state_running_agent_noop(self) -> None:
        """Both sides say RUNNING → no-op, state unchanged."""
        stub = _state_stub(
            get_dev_server=GetDevServerResponse(
                dev_server=_dev_server_row(status="running"),
            ),
        )
        with _patch_state(stub), _patch_channel(), \
                _patch_dispatch_single(
                    _agent_status_reply(DevServerStatus.RUNNING),
                ):
            result = await reconcile_dev_server("t-1", "vm-1")
        assert result.state_changed is False
        assert result.state_status_after == "running"

    async def test_agent_not_found_flips_state_to_crashed(self) -> None:
        """Agent restarted → durable row flips to crashed, Caddy
        unregistered (the C-4 critical path)."""
        stub = _state_stub(
            get_dev_server=GetDevServerResponse(
                dev_server=_dev_server_row(status="running"),
            ),
            update_dev_server_status=UpdateDevServerStatusResponse(
                dev_server=_dev_server_row(status="crashed"),
            ),
        )
        unregister_caddy = AsyncMock()
        with _patch_state(stub), _patch_channel(), \
                _patch_dispatch_single(
                    _agent_status_reply(DevServerStatus.NOT_FOUND, pid=0),
                ), \
                patch(
                    f"{_MODULE}.unregister_preview_route",
                    new=unregister_caddy,
                ):
            result = await reconcile_dev_server("t-1", "vm-1")
        assert result.state_changed is True
        assert result.agent_status == "NOT_FOUND"
        assert result.state_status_after == "crashed"
        unregister_caddy.assert_awaited_once()
        # Update call carried the agent-restart explanation.
        assert stub.update_dev_server_status.await_args is not None
        req = stub.update_dev_server_status.await_args.args[0]
        assert "agent restart" in req.error_message
        assert req.status == "crashed"

    async def test_agent_stopped_flips_state_to_stopped(self) -> None:
        """Clean exit → state flips to stopped (not crashed)."""
        stub = _state_stub(
            get_dev_server=GetDevServerResponse(
                dev_server=_dev_server_row(status="running"),
            ),
            update_dev_server_status=UpdateDevServerStatusResponse(
                dev_server=_dev_server_row(status="stopped"),
            ),
        )
        with _patch_state(stub), _patch_channel(), \
                _patch_dispatch_single(
                    _agent_status_reply(DevServerStatus.STOPPED),
                ), \
                patch(
                    f"{_MODULE}.unregister_preview_route", new=AsyncMock(),
                ):
            result = await reconcile_dev_server("t-1", "vm-1")
        assert result.state_changed is True
        assert result.agent_status == "STOPPED"
        assert result.state_status_after == "stopped"
        assert stub.update_dev_server_status.await_args is not None
        req = stub.update_dev_server_status.await_args.args[0]
        assert req.status == "stopped"
        # No error message for clean exit.
        assert req.error_message == ""

    async def test_agent_crashed_flips_state_to_crashed(self) -> None:
        """Agent CRASHED → state.crashed with the right error_message."""
        stub = _state_stub(
            get_dev_server=GetDevServerResponse(
                dev_server=_dev_server_row(status="running"),
            ),
            update_dev_server_status=UpdateDevServerStatusResponse(
                dev_server=_dev_server_row(status="crashed"),
            ),
        )
        with _patch_state(stub), _patch_channel(), \
                _patch_dispatch_single(
                    _agent_status_reply(DevServerStatus.CRASHED),
                ), \
                patch(
                    f"{_MODULE}.unregister_preview_route", new=AsyncMock(),
                ):
            result = await reconcile_dev_server("t-1", "vm-1")
        assert result.agent_status == "CRASHED"
        assert result.state_status_after == "crashed"
        assert stub.update_dev_server_status.await_args is not None
        req = stub.update_dev_server_status.await_args.args[0]
        assert "CRASHED" in req.error_message
