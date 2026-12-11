"""Council-side handler for the agent-initiated `request_push_credential` op.

T8.3.1.a — wires `forge.GetPushCredential` into the agent-initiated
RPC infrastructure (T8.3.0.a/b/c). Agent sends
``RequestPushCredentialRequest{provider, provider_repo_id}`` via
``AgentRpcDispatcher.call`` (T8.3.0.b); this handler:

  1. Resolves vm_id (from stream JWT, supplied by the hub) → user_id
     via ``state.GetDeveloperVm``.
  2. Calls ``forge.GetPushCredential(user_id, provider, provider_repo_id)``.
  3. Maps ``ForgePushCredential`` → ``RequestPushCredentialResponse``.

Failures (state unreachable, vm_id unknown, forge unreachable, user
not connected to forge) bubble as exceptions — the hub
(``AgentRpcHandlerHub``, T8.3.0.c) catches them and surfaces as
``AgentRpcResponse(error=…)`` with the exception's str() in the
error field. The agent's ``AgentRpcDispatcher`` raises
``AgentRpcError`` to the caller of ``fetch_push_credential`` (T8.3.1.b).

Dependency injection — the handler is built as a factory closure
over state + forge stubs so production wiring (main.py) and tests
inject real / mock clients via the same seam. No global state.
"""
from __future__ import annotations

from collections.abc import Awaitable, Callable

import structlog
from ai_council_proto.ai_council.agent.v1 import (
    RequestPushCredentialRequest,
    RequestPushCredentialResponse,
)
from ai_council_proto.ai_council.forge.v1 import (
    GetPushCredentialRequest as ForgeGetPushCredentialRequest,
)
from ai_council_proto.ai_council.state.v1 import (
    GetDeveloperVmRequest,
)
from ai_council_shared.forge_providers import forge_names

from agent_gateway.handlers.request_task_identity import task_on_this_machine

logger = structlog.get_logger(__name__)


# Narrow Protocol-style aliases for state + forge clients — same shape
# as betterproto-generated stubs for the methods we actually call.
# Tests inject AsyncMock instances; production wires real stubs in
# main.py. Kept loose (Any) to dodge the betterproto generic dance.
_RequestPushCredentialHandler = Callable[
    [RequestPushCredentialRequest, str],
    Awaitable[RequestPushCredentialResponse],
]


async def _pusher(state_client: object, payload: RequestPushCredentialRequest, vm_id: str) -> str:
    """Whose forge connection the push uses (RN-3.1).

    A request that names its task pushes as the task's OWNER — after the same check the task
    identity makes (the task runs on this machine and is open). One that names none comes from an
    agent older than RN-3.1 and pushes as the machine owner, as it always did; on a machine one
    person owns and uses, those are the same person.
    """
    if payload.task_id:
        task = await task_on_this_machine(state_client, payload.task_id, vm_id)  # type: ignore[arg-type]
        logger.info("request_push_credential: as the task owner", task_id=task.id, vm_id=vm_id)
        return task.user_id
    vm_resp = await state_client.get_developer_vm(  # type: ignore[attr-defined]
        GetDeveloperVmRequest(vm_id=vm_id),
    )
    user_id = vm_resp.vm.user_id
    if not user_id:
        msg = f"developer_vm {vm_id} has empty user_id (revoked?)"
        raise RuntimeError(msg)
    logger.info("request_push_credential: as the machine owner (no task named)", vm_id=vm_id)
    return user_id


def make_request_push_credential_handler(
    *,
    state_client: object,
    forge_client: object,
) -> _RequestPushCredentialHandler:
    """Build the handler closure with injected state + forge clients.

    Returned callable matches the
    ``AgentRpcHandlerHub.register_request_push_credential`` signature:
    ``async def(payload, vm_id) -> RequestPushCredentialResponse``.
    """

    async def _handler(
        payload: RequestPushCredentialRequest, vm_id: str,
    ) -> RequestPushCredentialResponse:
        # Defensive validation — these should be enforced upstream
        # (vm_id by stream auth; payload fields by the agent), but
        # raising loud locally protects against bugs in either layer.
        if not vm_id:
            msg = "vm_id is required (should be set from stream JWT)"
            raise ValueError(msg)
        if not payload.provider:
            msg = f"provider is required ({forge_names()})"
            raise ValueError(msg)
        if not payload.provider_repo_id:
            msg = "provider_repo_id is required"
            raise ValueError(msg)

        # Step 1: whose forge connection pushes — the task owner's, or (an agent that names
        # no task) the machine owner's. Failure propagates; the hub turns it into an error reply.
        user_id = await _pusher(state_client, payload, vm_id)

        # Step 2: mint short-lived push credential via forge-service.
        # Failure (forge unreachable, user not connected, repo not
        # in installation scope) propagates per T8.3.0.c contract.
        forge_resp = await forge_client.get_push_credential(  # type: ignore[attr-defined]
            ForgeGetPushCredentialRequest(
                user_id=user_id,
                provider=payload.provider,
                provider_repo_id=payload.provider_repo_id,
            ),
        )

        credential = forge_resp.credential
        logger.info(
            "request_push_credential: minted",
            vm_id=vm_id, provider=payload.provider, user_id=user_id,
            expires_at_seconds=credential.expires_at.seconds,
        )

        # Step 3: map ForgePushCredential → RequestPushCredentialResponse.
        return RequestPushCredentialResponse(
            username=credential.username,
            token=credential.token,
            expires_at=credential.expires_at,
        )

    return _handler
