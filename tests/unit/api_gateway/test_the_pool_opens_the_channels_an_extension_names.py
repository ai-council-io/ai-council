"""The gateway's pool opens the channels its extension names, beside its own (ADR-230).

A paid build's routes reach a paid service through the same pool the open routes use: a
self-healing channel per peer, a breaker named ``gateway.<name>``, a row in ``/health/ready``.
The open gateway names no paid peer; the extension names its own with
`GatewayExtension.grpc_services`, and `main.lifespan` hands them to the pool.
"""

from __future__ import annotations

import asyncio

import pytest
from ai_council_proto.ai_council.state.v1 import StateServiceStub
from ai_council_shared.extensions import ExtensionContractError
from ai_council_shared.resilience import get_circuit_breaker
from api_gateway import authz_subscriber, main, vm_toolkit_health
from api_gateway.extension import GatewayExtension
from api_gateway.grpc_clients import GRPCClientPool, reset_pool_breakers
from api_gateway.main import create_app


@pytest.fixture(autouse=True)
def _reset_breakers() -> None:
    reset_pool_breakers()


def test_the_open_pool_names_no_paid_peer() -> None:
    names = set(GRPCClientPool().get_status())

    assert "state" in names, "the control: the pool's own peers are listed"
    assert "docsource" not in names


def test_a_channel_the_extension_names_joins_the_pool() -> None:
    pool = GRPCClientPool({"paid_peer": "paid-peer:50999"})

    status = pool.get_status()
    assert status["paid_peer"] == {"host": "paid-peer:50999", "circuit_state": "closed", "failure_count": 0}
    assert "state" in status, "the extension's channels are added to the open ones, never instead of them"


def test_an_extension_may_not_take_an_open_peers_name() -> None:
    with pytest.raises(ExtensionContractError, match="state"):
        GRPCClientPool({"state": "elsewhere:1"})


def test_a_stub_is_reached_by_the_peers_name() -> None:
    pool = GRPCClientPool({"paid_peer": "paid-peer:50999"})

    assert callable(pool.stub("paid_peer", StateServiceStub).list_projects)
    with pytest.raises(KeyError, match="Unknown service"):
        pool.stub("nobody", StateServiceStub)


def test_the_breakers_of_an_extensions_channels_are_reset_too() -> None:
    breaker = get_circuit_breaker("gateway.paid_peer")
    breaker.open()

    reset_pool_breakers()

    assert breaker.current_state == "closed"


class _NamesAPeer(GatewayExtension):
    def grpc_services(self) -> dict[str, str]:
        return {"paid_peer": "paid-peer:50999"}


@pytest.mark.asyncio
async def test_the_gateway_starts_its_pool_with_the_extensions_channels(monkeypatch: pytest.MonkeyPatch) -> None:
    """The real `lifespan` of the app `create_app` built — without NATS and the fleet pass."""

    async def _no_nats(_url: str) -> None:
        return None

    async def _idle(_app: object) -> None:
        await asyncio.Event().wait()

    monkeypatch.setattr(authz_subscriber, "start_authz_subscriber", _no_nats)
    monkeypatch.setattr(vm_toolkit_health, "run_forever", _idle)
    app = create_app(_NamesAPeer())

    async with main.lifespan(app):
        status = app.state.grpc_pool.get_status()

    assert status["paid_peer"]["host"] == "paid-peer:50999"
