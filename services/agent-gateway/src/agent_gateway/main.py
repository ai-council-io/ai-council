"""agent-gateway entrypoint (T3.6.a, ADR-025 Ingress topology).

Council-side BFF for VM agents. Three listeners:

* public gRPC — terminates ``CouncilAgentService.ControlChannel``
  from VM agents (JWT-gated, T3.6.b)
* internal gRPC — hosts ``AgentGatewayService`` (DispatchToAgent
  + StreamExecLogs) for orchestrator (T3.6.d; cluster-private)
* HTTP — health probes + Prometheus ``/metrics``

T3.6.a is the skeleton: FastAPI + two empty grpclib servers boot
side-by-side.  Servicer wiring lives in T3.6.b/d.  Having empty
gRPC servers fail loudly over returning UNIMPLEMENTED means ops
can verify ports bind correctly before auth code is even written.
"""
from __future__ import annotations

import asyncio
import logging

import nats
import uvicorn
from ai_council_proto.ai_council.forge.v1 import ForgeServiceStub
from ai_council_proto.ai_council.state.v1 import StateServiceStub
from ai_council_shared.grpc_client import close_channel_safely, create_stub
from ai_council_shared.grpc_server import serve_grpc
from ai_council_shared.metrics import metrics_route
from ai_council_shared.telemetry import instrument_fastapi, setup_tracing
from fastapi import FastAPI

from agent_gateway.agent_rpc_hub import AgentRpcHandlerHub
from agent_gateway.config import Settings
from agent_gateway.handlers.filter_live_tasks import (
    make_filter_live_tasks_handler,
)
from agent_gateway.handlers.request_push_credential import (
    make_request_push_credential_handler,
)
from agent_gateway.handlers.request_task_identity import (
    make_request_task_identity_handler,
)
from agent_gateway.handlers.task_diff_changed import (
    make_task_diff_changed_handler,
)
from agent_gateway.health import router as health_router
from agent_gateway.internal_servicer import AgentGatewayServicer
from agent_gateway.registry import InFlightRegistry
from agent_gateway.servicer import CouncilAgentServicer
from agent_gateway.watchdog import run_watchdog

logger = logging.getLogger(__name__)

settings = Settings()


def create_app() -> FastAPI:
    """Build the FastAPI application for health + metrics."""
    app = FastAPI(
        title="Agent Gateway",
        description=(
            "Council-side BFF for VM agents — terminates "
            "CouncilAgentService.ControlChannel (T3.6, ADR-025)."
        ),
        version="0.1.0",
    )
    app.include_router(health_router)
    app.routes.append(metrics_route())
    instrument_fastapi(app)
    return app


async def _serve_http() -> None:
    config = uvicorn.Config(
        create_app(),
        host="0.0.0.0",  # noqa: S104 — container needs to accept external probes
        port=settings.http_port,
        log_level=settings.log_level,
    )
    server = uvicorn.Server(config)
    await server.serve()


async def _serve_public_grpc(council_agent_servicer: CouncilAgentServicer) -> None:
    """Public port — VM agents reach this from the outside network.

    Hosts :class:`CouncilAgentServicer` (T3.6.b) which terminates the
    ``ControlChannel`` reverse-connect stream.  JWT gate lives inside
    the servicer, so every frame that reaches application code has
    passed the ``type=vm_agent`` + non-revoked-vm check.
    """
    await serve_grpc([council_agent_servicer], port=settings.public_grpc_port)


async def _serve_internal_grpc(agent_gateway_servicer: AgentGatewayServicer) -> None:
    """Internal port — orchestrator (cluster-private) reaches this.

    Hosts :class:`AgentGatewayServicer` (T3.6.d) which dispatches ops
    from Temporal activities onto agents' reverse-connect streams.
    The network boundary is the trust boundary — no JWT gate.
    """
    await serve_grpc([agent_gateway_servicer], port=settings.internal_grpc_port)


def _register_agent_questions(
    hub: AgentRpcHandlerHub, state_stub: StateServiceStub, forge_stub: ForgeServiceStub, jwt_secret: str,
) -> None:
    """Wire the agent-initiated ops that answer from state-service (and the forge).

    The hub catches every handler's exception and surfaces it as ``AgentRpcResponse(error=…)``
    (T8.3.0.c), so none of these can tear down the agent's stream.
    """
    # The agent's orphan sweep — see the handler for why the reply is the LIVE subset, never the dead one.
    hub.register_filter_live_tasks(make_filter_live_tasks_handler(state_client=state_stub))
    # A push credential (T8.3.1.a): the task owner's forge connection once the agent names its task (RN-3.1).
    hub.register_request_push_credential(
        make_request_push_credential_handler(state_client=state_stub, forge_client=forge_stub),
    )
    # What a task acts as — its owner, never the machine (RN-3.1, RN-D20).
    hub.register_request_task_identity(
        make_request_task_identity_handler(state_client=state_stub, jwt_secret=jwt_secret),
    )


async def _run_watchdog(state_stub: StateServiceStub) -> None:
    """Periodic sweep flipping silent-online VMs to offline (T3.6.e).

    Runs forever until cancelled by the outer ``asyncio.gather`` on
    shutdown.  Errors against state-service are logged and swallowed
    inside ``run_watchdog`` — this wrapper exists to match the
    gather-ready signature of the other ``_serve_*`` coroutines.
    """
    await run_watchdog(
        state_stub,
        interval_seconds=settings.watchdog_interval_seconds,
        max_silence_seconds=settings.vm_offline_timeout_seconds,
    )


async def main() -> None:
    setup_tracing(settings)
    logger.info(
        "Starting %s: public-gRPC=%d, internal-gRPC=%d, HTTP=%d",
        settings.service_name,
        settings.public_grpc_port,
        settings.internal_grpc_port,
        settings.http_port,
    )

    # timeout=None: this stub also drives ``record_prompt_events`` — a
    # client-streaming RPC that stays open for the whole duration of a task's
    # prompt run (potentially many minutes). A stub-level deadline would abort
    # the live event stream. The handful of low-frequency unary calls on this
    # stub (watchdog expiry, get_developer_vm) accept the lack of a default
    # deadline; they are not on any hot/hang-prone path.
    state_stub, state_channel = create_stub(
        StateServiceStub,
        f"{settings.state_service_host}:{settings.state_service_port}",
        timeout=None,
    )
    forge_stub, forge_channel = create_stub(
        ForgeServiceStub,
        f"{settings.forge_service_host}:{settings.forge_service_port}",
    )
    council_agent_servicer = CouncilAgentServicer(
        state_client=state_stub,
        jwt_secret=settings.jwt_secret,
        jwt_algorithm=settings.jwt_algorithm,
        registry=InFlightRegistry(
            agent_grace_seconds=settings.agent_reconnect_grace_seconds,
        ),
    )
    _register_agent_questions(
        council_agent_servicer.agent_rpc_hub, state_stub, forge_stub, settings.jwt_secret,
    )
    # T-WD-010 — wire the agent-initiated `task_diff_changed` op into
    # the hub.  Long-lived NATS connection is opened once at startup;
    # NATS unavailability at boot doesn't block the gateway because
    # the handler treats publish failure as fire-and-forget.
    nats_conn = None
    try:
        nats_conn = await nats.connect(settings.nats_url)
    except Exception as exc:  # noqa: BLE001 — best-effort startup
        logger.warning(
            "task_diff_changed: NATS not reachable at startup, "
            "publishes will fail silently until reconnect: %s",
            exc,
        )
    if nats_conn is not None:
        council_agent_servicer.agent_rpc_hub.register_task_diff_changed(
            # nats.aio.client.Client implements the ``publish`` method
            # the handler's narrow Protocol describes; pyright sees
            # them as nominally distinct, so silence at the seam.
            make_task_diff_changed_handler(nats_conn=nats_conn),  # type: ignore[arg-type]
        )
    # Share the registry so the internal Dispatch/StreamExecLogs RPCs
    # see the same live sessions the public ControlChannel handler
    # registers.
    agent_gateway_servicer = AgentGatewayServicer(
        registry=council_agent_servicer.registry, state_client=state_stub,
    )

    try:
        await asyncio.gather(
            _serve_public_grpc(council_agent_servicer),
            _serve_internal_grpc(agent_gateway_servicer),
            _serve_http(),
            _run_watchdog(state_stub),
        )
    finally:
        await close_channel_safely(state_channel)
        await close_channel_safely(forge_channel)
        if nats_conn is not None and nats_conn.is_connected:
            await nats_conn.drain()
            await nats_conn.close()


if __name__ == "__main__":  # pragma: no cover — delegated to __main__.py
    logging.basicConfig(level=logging.INFO)
    asyncio.run(main())
