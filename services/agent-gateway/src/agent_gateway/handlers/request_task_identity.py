"""Council-side handler for the agent-initiated ``request_task_identity`` op (RN-3.1, RN-D20).

What a task acts as. On an agent several people share, a task's claude talks to Council (MCP,
hooks) and writes commits, and all of it must be the task OWNER's: before RN-3.1 the task's MCP
config carried the machine's token, so the task of person B on a machine person A owns saw A's
projects. The agent asks here when it starts the task's claude — one process serves every turn
of a task and reads its MCP config once, so the identity is fetched then, not per turn.

What it does not do:

* Answer for a task on another machine. A machine's token is the only thing the asking agent
  holds, and the task's ``vm_id`` must name that machine — otherwise any agent could act as
  anyone by naming their task.
* Answer for a finished task (``ai_council_shared.task_status``).
* End the token it mints. ``TASK_TOKEN_TTL_SECONDS`` is a backstop; the api-gateway refuses a
  token whose task is no longer open, which is what ends it.
* Decide what the owner may see. The token carries the owner's login claims and the task's
  project's company, and the gateway's RBAC answers from there.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Protocol

import structlog
from ai_council_proto.ai_council.agent.v1 import (
    RequestTaskIdentityRequest,
    RequestTaskIdentityResponse,
)
from ai_council_proto.ai_council.common.v1 import Timestamp
from ai_council_proto.ai_council.state.v1 import (
    GetProjectRequest,
    GetProjectResponse,
    GetTaskRequest,
    GetTaskResponse,
    GetUserRequest,
    GetUserResponse,
    Task,
)
from ai_council_shared.auth import TokenSubject, mint_task_token
from ai_council_shared.task_status import task_is_finished

logger = structlog.get_logger(__name__)

#: A backstop, not the end of the token: the api-gateway ends it when its task closes. Long,
#: because one claude process serves a task for as long as the task lives, and its MCP config
#: is read once.
TASK_TOKEN_TTL_SECONDS = 30 * 24 * 3600


class _StateClientLike(Protocol):
    async def get_task(self, request: GetTaskRequest, /) -> GetTaskResponse: ...
    async def get_user(self, request: GetUserRequest, /) -> GetUserResponse: ...
    async def get_project(self, request: GetProjectRequest, /) -> GetProjectResponse: ...


async def task_on_this_machine(state_client: _StateClientLike, task_id: str, vm_id: str) -> Task:
    """The task, once it is shown to run on the asking machine and to be open.

    Raises ``PermissionError`` naming what is wrong — the hub carries the sentence to the agent.
    Shared with the push credential, which acts for the same owner by the same rule.
    """
    task = (await state_client.get_task(GetTaskRequest(task_id=task_id))).task
    if task.vm_id != vm_id:
        msg = f"task {task_id} runs on machine {task.vm_id or '(none)'}, not on the asking machine {vm_id}"
        raise PermissionError(msg)
    if task_is_finished(task.status):
        msg = f"task {task_id} is {task.status}: nothing acts for a finished task"
        raise PermissionError(msg)
    return task


async def _identity_of(state_client: _StateClientLike, task: Task, jwt_secret: str) -> RequestTaskIdentityResponse:
    owner = (await state_client.get_user(GetUserRequest(id=task.user_id))).user
    project = (await state_client.get_project(GetProjectRequest(id=task.project_id))).project
    subject = TokenSubject(
        user_id=task.user_id, email=owner.email, role=owner.role or "user", company_id=project.company_id,
    )
    expires = datetime.now(UTC) + timedelta(seconds=TASK_TOKEN_TTL_SECONDS)
    return RequestTaskIdentityResponse(
        token=mint_task_token(subject, jwt_secret, task_id=task.id, ttl_seconds=TASK_TOKEN_TTL_SECONDS),
        expires_at=Timestamp(seconds=int(expires.timestamp())),
        git_author_name=owner.name or owner.email,
        git_author_email=owner.email,
    )


def make_request_task_identity_handler(
    *, state_client: _StateClientLike, jwt_secret: str,
) -> Callable[[RequestTaskIdentityRequest, str], Awaitable[RequestTaskIdentityResponse]]:
    """Build the handler bound to a state-service client and the deployment's signing secret."""

    async def handle(payload: RequestTaskIdentityRequest, vm_id: str) -> RequestTaskIdentityResponse:
        # ``(payload, vm_id)`` positionally — the shape the hub calls every agent-initiated handler with.
        if not payload.task_id:
            msg = "task_id is required: the identity is the task owner's"
            raise ValueError(msg)
        task = await task_on_this_machine(state_client, payload.task_id, vm_id)
        response = await _identity_of(state_client, task, jwt_secret)
        logger.info("request_task_identity: minted", task_id=task.id, vm_id=vm_id, owner=task.user_id)
        return response

    return handle
