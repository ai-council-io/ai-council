"""Tests for ``dispatch_run_precommit_check`` (T8.2.d.2.d)."""
from __future__ import annotations

import pytest
from ai_council_proto.ai_council.agent_gateway.v1 import (
    DispatchToAgentRequest,
    DispatchToAgentResponse,
)
from ai_council_shared.agent_budgets import PRECOMMIT_CHECK_BUDGET_SECONDS
from ai_council_shared.grpc_client import deadline_for_budget
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus
from rag_service.dispatch_run_precommit_check import (
    PreCommitCheckDispatchError,
    PreCommitCheckResult,
    dispatch_run_precommit_check,
)


class _FakeStub:
    def __init__(self, response: DispatchToAgentResponse | None = None,
                 exc: BaseException | None = None) -> None:
        self._response = response
        self._exc = exc
        self.last_request: DispatchToAgentRequest | None = None
        self.last_timeout: float | None = None

    async def dispatch_to_agent(self, request: DispatchToAgentRequest, *,
                                timeout: float | None = None) -> DispatchToAgentResponse:
        self.last_request = request
        self.last_timeout = timeout
        if self._exc is not None:
            raise self._exc
        assert self._response is not None
        return self._response


def _resp(*, error: str = "", exit_code: int = 0, output: str = "") -> DispatchToAgentResponse:
    from ai_council_proto.ai_council.agent.v1 import (
        RpcResponse,
        RunPreCommitCheckResponse,
    )
    return DispatchToAgentResponse(
        rpc_response=RpcResponse(
            error=error,
            run_pre_commit_check=RunPreCommitCheckResponse(
                exit_code=exit_code, output=output,
            ),
        ),
    )


@pytest.mark.asyncio
class TestDispatchRunPreCommitCheck:
    async def test_happy_returns_result(self) -> None:
        stub = _FakeStub(_resp(exit_code=2, output="3 problems"))
        result = await dispatch_run_precommit_check(
            vm_id="vm-1", task_id="t-1", command="make lint",
            agent_stub_factory=lambda: stub,
        )
        assert isinstance(result, PreCommitCheckResult)
        assert result.exit_code == 2
        assert result.output == "3 problems"

    async def test_envelope_shape(self) -> None:
        stub = _FakeStub(_resp())
        await dispatch_run_precommit_check(
            vm_id="vm-9", task_id="t-9", command="pytest -q",
            agent_stub_factory=lambda: stub,
        )
        req = stub.last_request
        assert req is not None
        assert req.vm_id == "vm-9"
        assert len(req.rpc_request.request_id) >= 32  # uuid4 hex  # noqa: PLR2004
        payload = req.rpc_request.run_pre_commit_check
        assert payload is not None
        assert payload.command == "pytest -q"

    async def test_default_budget_and_derived_transport(self) -> None:
        """The check runs lint / test suites on the stand — the shared
        budget covers them, and the transport gets budget + margin so
        the gateway's wait_for fires first."""
        stub = _FakeStub(_resp())
        await dispatch_run_precommit_check(
            vm_id="vm-1", task_id="t-1", command="make test",
            agent_stub_factory=lambda: stub,
        )
        req = stub.last_request
        assert req is not None
        assert req.timeout_seconds == PRECOMMIT_CHECK_BUDGET_SECONDS
        assert stub.last_timeout == deadline_for_budget(
            PRECOMMIT_CHECK_BUDGET_SECONDS,
        )

    async def test_nonzero_exit_is_not_an_error(self) -> None:
        # Agent ran the command, it exited non-zero — result, not raise.
        stub = _FakeStub(_resp(exit_code=1, output="lint failed"))
        result = await dispatch_run_precommit_check(
            vm_id="v", task_id="t", command="c", agent_stub_factory=lambda: stub,
        )
        assert result.exit_code == 1

    async def test_agent_error_raises(self) -> None:
        stub = _FakeStub(_resp(error="failed to spawn pre-commit check: no /bin/sh"))
        with pytest.raises(PreCommitCheckDispatchError, match="spawn"):
            await dispatch_run_precommit_check(
                vm_id="v", task_id="t", command="c", agent_stub_factory=lambda: stub,
            )

    async def test_grpc_error_raises(self) -> None:
        stub = _FakeStub(exc=GRPCError(GRPCStatus.UNAVAILABLE, "agent offline"))
        with pytest.raises(PreCommitCheckDispatchError, match="UNAVAILABLE"):
            await dispatch_run_precommit_check(
                vm_id="v", task_id="t", command="c", agent_stub_factory=lambda: stub,
            )

    @pytest.mark.parametrize(
        ("vm_id", "task_id", "command"),
        [("", "t", "c"), ("v", "", "c"), ("v", "t", ""), ("v", "t", "   ")],
    )
    async def test_local_validation_rejects_empty(
        self, vm_id: str, task_id: str, command: str,
    ) -> None:
        called = {"n": 0}

        def factory() -> _FakeStub:
            called["n"] += 1
            return _FakeStub(_resp())

        with pytest.raises(PreCommitCheckDispatchError):
            await dispatch_run_precommit_check(
                vm_id=vm_id, task_id=task_id, command=command,
                agent_stub_factory=factory,
            )
        assert called["n"] == 0  # never bothered the agent
