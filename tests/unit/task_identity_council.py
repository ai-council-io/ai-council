"""Council as an agent meets it when it asks whom a task acts as (RN-3.1, RN-D20).

The agent's real ``AgentRpcDispatcher`` sends its frame; agent-gateway's real hub and real
``request_task_identity`` handler answer it from a state-service double, and the answer travels
back into the same dispatcher. Nothing but the transport between the two is stood in for: the
token the agent receives is minted by the real code, so what a test asserts about it is what
Council would send.

The state double answers only the question asked the way the real service reads it (a request
naming the task, user or project in a field state-service does not read gets NOT_FOUND).
"""

from __future__ import annotations

from agent_gateway.agent_rpc_hub import AgentRpcHandlerHub
from agent_gateway.handlers.request_task_identity import make_request_task_identity_handler
from ai_council_proto.ai_council.agent.v1 import (
    AgentMessage,
    AgentRpcRequest,
    CouncilMessage,
)
from ai_council_proto.ai_council.state.v1 import (
    GetProjectRequest,
    GetProjectResponse,
    GetTaskRequest,
    GetTaskResponse,
    GetUserRequest,
    GetUserResponse,
    Project,
    Task,
    UserInfo,
)
from council_agent.agent_rpc_dispatcher import AgentRpcDispatcher
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus

SECRET = "test-secret-at-least-32-bytes-long-xxxxx"
MACHINE = "vm-a"
#: What the agent's own mcp.json carries: the machine's credential, which no task may act as.
MACHINE_TOKEN = "machine-vm-agent-jwt-must-never-reach-a-task"
OWNER = "user-b"
OWNER_NAME = "Bea Owner"
OWNER_EMAIL = "bea@example.test"


class StateDouble:
    """One task of ``OWNER`` on ``MACHINE`` (or another machine), its owner and its project."""

    def __init__(self, *, task_vm: str = MACHINE, status: str = "active") -> None:
        self.task_vm = task_vm
        self.status = status

    def _task(self, task_id: str) -> Task:
        return Task(id=task_id, user_id=OWNER, project_id="proj-b", vm_id=self.task_vm, status=self.status)

    async def get_task(self, request: GetTaskRequest, /) -> GetTaskResponse:
        _found(bool(request.task_id), "task")
        return GetTaskResponse(task=self._task(request.task_id))

    async def get_user(self, request: GetUserRequest, /) -> GetUserResponse:
        _found(request.id == OWNER, "user")
        return GetUserResponse(user=UserInfo(id=OWNER, email=OWNER_EMAIL, name=OWNER_NAME, role="user"))

    async def get_project(self, request: GetProjectRequest, /) -> GetProjectResponse:
        _found(request.id == "proj-b", "project")
        return GetProjectResponse(project=Project(id="proj-b", company_id="company-1"))


def _found(asked_right: bool, what: str) -> None:  # noqa: FBT001 — a predicate, read at the call
    if not asked_right:
        raise GRPCError(GRPCStatus.NOT_FOUND, f"{what} not found")


class _Outbound:
    def __init__(self, dispatcher: AgentRpcDispatcher) -> None:
        self._dispatcher = dispatcher

    async def put(self, message: CouncilMessage) -> None:
        assert message.agent_rpc_response is not None, "the hub answers with a response frame"
        self._dispatcher.handle_response(message.agent_rpc_response)


class _Session:
    def __init__(self, dispatcher: AgentRpcDispatcher) -> None:
        self.outbound = _Outbound(dispatcher)


class Council:
    """agent-gateway answering one agent's questions; ``silent`` never answers at all."""

    def __init__(self, *, task_vm: str = MACHINE, status: str = "active", silent: bool = False) -> None:
        self.hub = AgentRpcHandlerHub()
        self.hub.register_request_task_identity(
            make_request_task_identity_handler(
                state_client=StateDouble(task_vm=task_vm, status=status), jwt_secret=SECRET,
            ),
        )
        self.silent = silent
        self.asked: list[AgentRpcRequest] = []
        self.dispatcher = AgentRpcDispatcher(send=self._send, default_timeout_seconds=0.5)

    async def _send(self, message: AgentMessage) -> None:
        request = message.agent_rpc_request
        assert request is not None, "the agent sends a request frame"
        self.asked.append(request)
        if not self.silent:
            await self.hub.dispatch(request, vm_id=MACHINE, session=_Session(self.dispatcher))  # type: ignore[arg-type]
