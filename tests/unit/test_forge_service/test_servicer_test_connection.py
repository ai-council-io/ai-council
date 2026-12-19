"""Tests for ForgeService.TestProviderConnection (T1.11.c.iii, ADR-024)."""
from __future__ import annotations

from typing import Any

import pytest
from ai_council_proto.ai_council.forge.v1 import (
    TestProviderConnectionRequest as ConnectionRequest,  # aliased: avoid pytest "Test*" collection
)
from forge_service.connection_test import ConnectionTestResult
from forge_service.servicer import ForgeServicer
from grpclib import GRPCError
from grpclib.const import Status

from tests.unit.test_forge_service.token_connector_doubles import NoTokenConnector
from tests.unit.test_forge_service.user_scoped_stand_in import STAND_IN_TABLE

_USER_ID = "00000000-0000-0000-0000-00000000044a"

class _FakeFlowProvider:
    """Records the delegated (user_id, provider) + returns a canned result."""

    def requested_scopes(self, provider: str, instance_url: str) -> str:  # noqa: ARG002
        raise AssertionError("not expected")

    def __init__(self, result: ConnectionTestResult) -> None:
        self._result = result
        self.calls: list[tuple[str, str]] = []

    async def get_code_flow(self, provider: str, user_id: str) -> Any:  # noqa: ARG002 — pragma: no cover
        return None

    async def get_code_completion_flow(self, provider: str) -> Any:  # pragma: no cover - unused here
        return None

    def token_connector(self) -> NoTokenConnector:
        return NoTokenConnector()

    async def get_github_flow(self) -> Any:  # pragma: no cover - unused here
        return None

    async def test_connection(
        self, user_id: str, provider: str,
    ) -> ConnectionTestResult:
        self.calls.append((user_id, provider))
        return self._result


class _FakeResolver:
    async def resolve(self, **_: Any) -> Any:  # pragma: no cover
        raise AssertionError("TestProviderConnection must not touch the resolver")


def _servicer(result: ConnectionTestResult) -> tuple[ForgeServicer, _FakeFlowProvider]:
    flow = _FakeFlowProvider(result)
    return ForgeServicer(
        adapter_resolver=_FakeResolver(), flow_provider=flow, forges=STAND_IN_TABLE,
    ), flow


@pytest.mark.asyncio
class TestTestProviderConnection:
    async def test_user_scoped_provider_rejects_malformed_user_id(self) -> None:
        servicer, flow = _servicer(ConnectionTestResult(ok=True))
        with pytest.raises(GRPCError) as exc:
            await servicer.test_provider_connection(
                ConnectionRequest(provider="gitlab", user_id="oc44-probe"),
            )
        assert exc.value.status is Status.INVALID_ARGUMENT
        assert exc.value.message == "user_id must be a UUID"
        assert flow.calls == []

    async def test_ok_passes_through(self) -> None:
        servicer, flow = _servicer(ConnectionTestResult(ok=True))
        resp = await servicer.test_provider_connection(
            ConnectionRequest(provider="gitlab", user_id=_USER_ID),
        )
        assert resp.ok is True
        assert resp.error_message == ""
        assert flow.calls == [(_USER_ID, "gitlab")]

    async def test_failure_message_passes_through(self) -> None:
        servicer, _ = _servicer(
            ConnectionTestResult(ok=False, error_message="GitHub is not configured"),
        )
        resp = await servicer.test_provider_connection(
            ConnectionRequest(provider="github"),
        )
        assert resp.ok is False
        assert resp.error_message == "GitHub is not configured"

    async def test_unknown_provider_is_invalid_argument_and_skips_delegation(self) -> None:
        servicer, flow = _servicer(ConnectionTestResult(ok=True))
        with pytest.raises(GRPCError) as exc_info:
            await servicer.test_provider_connection(
                ConnectionRequest(provider="no-such-forge"),
            )
        assert exc_info.value.status == Status.INVALID_ARGUMENT
        assert flow.calls == []  # rejected before delegating to the flow provider
