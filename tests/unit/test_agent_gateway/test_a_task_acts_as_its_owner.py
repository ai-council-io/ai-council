"""A task acts as its OWNER, never as the machine it runs on (RN-3.1, RN-D3, RN-D20).

On an agent several people share, a task's claude talks to Council and pushes commits. Before
RN-3.1 each of those acts carried the machine's identity: the task's MCP config held the
machine's token, and the push credential was the machine owner's forge connection — so the task
of person B, on a machine person A owns, saw A's projects and pushed as A.

Council now answers the agent for the task's owner, and only for a task that runs on the asking
machine and is still open. The token is checked with the real validator, not read back from a
fixture: what the gateway will accept is what is asserted.
"""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock

import pytest
from agent_gateway.agent_rpc_hub import AgentRpcHandlerHub
from agent_gateway.handlers.request_push_credential import (
    make_request_push_credential_handler,
)
from agent_gateway.handlers.request_task_identity import (
    make_request_task_identity_handler,
)
from ai_council_proto.ai_council.agent.v1 import (
    AgentRpcRequest,
    RequestPushCredentialRequest,
    RequestTaskIdentityRequest,
)
from ai_council_proto.ai_council.common.v1 import Timestamp
from ai_council_proto.ai_council.forge.v1 import (
    ForgePushCredential,
)
from ai_council_proto.ai_council.forge.v1 import (
    GetPushCredentialResponse as ForgeGetPushCredentialResponse,
)
from ai_council_proto.ai_council.state.v1 import (
    DeveloperVm,
    GetDeveloperVmRequest,
    GetDeveloperVmResponse,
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
from ai_council_shared.auth import validate_jwt
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus

_SECRET = "test-secret-at-least-32-bytes-long-xxxxx"
_MACHINE = "vm-a"
_MACHINE_OWNER = "user-a"
_TASK_OWNER = "user-b"


class _State:
    """state-service as the handlers read it: one task, its owner, its project, the machine.

    It answers only the question asked the way the real service reads it — a request that names
    the task, user or project in a field the real service does not read gets NOT_FOUND, as it
    would live. A fixture that answered any request let ``GetTaskRequest(id=…)`` (an unknown
    field betterproto accepts silently) pass these tests on 2026-10-30.
    """

    def __init__(self, *, status: str = "active", task_vm: str = _MACHINE, name: str = "Bea") -> None:
        self.task = Task(id="task-1", user_id=_TASK_OWNER, project_id="proj-1", vm_id=task_vm, status=status)
        self.user = UserInfo(id=_TASK_OWNER, email="bea@example.test", name=name, role="user")
        self.project = Project(id="proj-1", company_id="company-1")

    async def get_task(self, request: GetTaskRequest, /) -> GetTaskResponse:
        _found(request.task_id == self.task.id, "task")
        return GetTaskResponse(task=self.task)

    async def get_user(self, request: GetUserRequest, /) -> GetUserResponse:
        _found(request.id == self.user.id, "user")
        return GetUserResponse(user=self.user)

    async def get_project(self, request: GetProjectRequest, /) -> GetProjectResponse:
        _found(request.id == self.project.id, "project")
        return GetProjectResponse(project=self.project)

    async def get_developer_vm(self, request: GetDeveloperVmRequest, /) -> GetDeveloperVmResponse:
        _found(request.vm_id == _MACHINE, "vm")
        return GetDeveloperVmResponse(vm=DeveloperVm(id=_MACHINE, user_id=_MACHINE_OWNER, name="shared"))


def _found(asked_right: bool, what: str) -> None:  # noqa: FBT001 — a predicate, read at the call
    if not asked_right:
        raise GRPCError(GRPCStatus.NOT_FOUND, f"{what} not found")


def _identity(state: _State):  # noqa: ANN202 — the factory's own return type
    return make_request_task_identity_handler(state_client=state, jwt_secret=_SECRET)


@pytest.mark.asyncio
async def test_an_open_task_is_answered_for_its_owner_not_the_machine() -> None:
    response = await _identity(_State())(RequestTaskIdentityRequest(task_id="task-1"), _MACHINE)

    auth = validate_jwt(response.token, _SECRET)
    assert auth.user_id == _TASK_OWNER, "the token speaks for the task's owner, not the machine's"
    assert auth.jwt_type == "session"
    assert auth.task_id == "task-1", "the gateway ends the token when this task closes"
    assert auth.company_id == "company-1", "the task's project's company scopes what it sees"
    assert auth.email == "bea@example.test"
    assert auth.role == "user"
    assert (response.git_author_name, response.git_author_email) == ("Bea", "bea@example.test")
    assert response.expires_at.seconds > datetime.now(UTC).timestamp()


@pytest.mark.asyncio
async def test_an_owner_who_set_no_name_signs_commits_with_the_email() -> None:
    response = await _identity(_State(name=""))(RequestTaskIdentityRequest(task_id="task-1"), _MACHINE)

    assert response.git_author_name == "bea@example.test"


@pytest.mark.asyncio
async def test_a_task_on_another_machine_is_refused() -> None:
    with pytest.raises(PermissionError, match="vm-other"):
        await _identity(_State(task_vm="vm-other"))(RequestTaskIdentityRequest(task_id="task-1"), _MACHINE)


@pytest.mark.parametrize("status", ["completed", "abandoned", "archived", "deleted"])
@pytest.mark.asyncio
async def test_a_finished_task_gets_no_identity(status: str) -> None:
    with pytest.raises(PermissionError, match=status):
        await _identity(_State(status=status))(RequestTaskIdentityRequest(task_id="task-1"), _MACHINE)


@pytest.mark.asyncio
async def test_a_request_without_a_task_is_refused_before_asking_anyone() -> None:
    state = AsyncMock()

    with pytest.raises(ValueError, match="task_id"):
        await _identity(state)(RequestTaskIdentityRequest(task_id=""), _MACHINE)

    state.get_task.assert_not_awaited()


@pytest.mark.asyncio
async def test_the_hub_routes_the_request_to_its_handler() -> None:
    hub = AgentRpcHandlerHub()
    hub.register_request_task_identity(_identity(_State()))
    session = AsyncMock()

    await hub.dispatch(
        AgentRpcRequest(request_id="r1", request_task_identity=RequestTaskIdentityRequest(task_id="task-1")),
        vm_id=_MACHINE, session=session,
    )

    sent = session.outbound.put.await_args.args[0].agent_rpc_response
    assert sent.error == ""
    assert validate_jwt(sent.request_task_identity.token, _SECRET).user_id == _TASK_OWNER


def _forge() -> AsyncMock:
    forge = AsyncMock()
    forge.get_push_credential = AsyncMock(return_value=ForgeGetPushCredentialResponse(
        credential=ForgePushCredential(username="oauth2", token="tok", expires_at=Timestamp(seconds=1)),
    ))
    return forge


@pytest.mark.asyncio
async def test_a_push_for_a_task_uses_the_task_owner_s_forge_connection() -> None:
    forge = _forge()
    handler = make_request_push_credential_handler(state_client=_State(), forge_client=forge)

    await handler(RequestPushCredentialRequest(provider="github", provider_repo_id="o/r", task_id="task-1"), _MACHINE)

    assert forge.get_push_credential.await_args.args[0].user_id == _TASK_OWNER


@pytest.mark.asyncio
async def test_a_push_for_a_task_on_another_machine_is_refused() -> None:
    forge = _forge()
    handler = make_request_push_credential_handler(state_client=_State(task_vm="vm-other"), forge_client=forge)

    with pytest.raises(PermissionError, match="vm-other"):
        await handler(
            RequestPushCredentialRequest(provider="github", provider_repo_id="o/r", task_id="task-1"), _MACHINE,
        )

    forge.get_push_credential.assert_not_awaited()


@pytest.mark.asyncio
async def test_control_an_agent_that_names_no_task_still_pushes_as_the_machine_owner() -> None:
    forge = _forge()
    handler = make_request_push_credential_handler(state_client=_State(), forge_client=forge)

    await handler(RequestPushCredentialRequest(provider="github", provider_repo_id="o/r"), _MACHINE)

    assert forge.get_push_credential.await_args.args[0].user_id == _MACHINE_OWNER
