"""The open state-service refuses no user and no project, and counts neither (ADR-230).

What a build adds before a user or a project is created is a subclass of
`state_service.extension.StateExtension`; the contract's own methods are the open behaviour.
`main.build_servicer` hands the servicer whatever `load_extension` found. The tests that judge
that wiring stand an extension of their own in for `load_extension`, so they judge it without
depending on which build the test runs in.
"""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import grpclib
import pytest
from ai_council_proto.ai_council.state.v1 import CreateProjectRequest, CreateUserRequest
from cryptography.fernet import Fernet
from grpclib.const import Status
from state_service import main
from state_service.crypto import SystemConfigCipher
from state_service.extension import Count, StateExtension
from state_service.models import Project, User
from state_service.servicer import StateServiceImpl

_MANY = 1_000_000


def _repo() -> MagicMock:
    repo = MagicMock()
    repo.get_user_by_email = AsyncMock(return_value=None)
    repo.create_user = AsyncMock(
        return_value=User(
            id="u1", email="new@example.com", name="new", password_hash="x", role="user",
            is_active=True, settings={}, last_login_at=datetime(2026, 1, 1, tzinfo=UTC),
        )
    )
    repo.create_project = AsyncMock(
        return_value=Project(
            id="p1", name="P", languages=[], company_id="co-1", created_at=datetime(2026, 1, 1, tzinfo=UTC),
        )
    )
    repo.count_users = AsyncMock(return_value=_MANY)
    repo.count_projects = AsyncMock(return_value=_MANY)
    return repo


def _user_request() -> CreateUserRequest:
    return CreateUserRequest(email="new@example.com", name="new", password="password123", role="user")


def _project_request() -> CreateProjectRequest:
    return CreateProjectRequest(name="P", path="/p", company_id="co-1", owner_id="u1")


@pytest.mark.asyncio
async def test_a_user_is_created_and_no_user_is_counted() -> None:
    repo = _repo()

    response = await StateServiceImpl(repo).create_user(_user_request())

    assert response.user.email == "new@example.com"
    repo.count_users.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_project_is_created_and_no_project_is_counted() -> None:
    repo = _repo()

    response = await StateServiceImpl(repo).create_project(_project_request())

    assert response.project.id == "p1"
    repo.count_projects.assert_not_awaited()


class _Refuses(StateExtension):
    async def admit_user(self, *, users: Count) -> None:
        raise grpclib.GRPCError(Status.RESOURCE_EXHAUSTED, "this build refuses users")


@pytest.mark.asyncio
async def test_the_servicer_main_builds_carries_the_extension_the_build_has(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[tuple[str, type]] = []

    def load(package: str, contract: type) -> StateExtension:
        asked.append((package, contract))
        return _Refuses()

    monkeypatch.setattr(main, "load_extension", load)
    repo = _repo()

    with pytest.raises(grpclib.GRPCError) as refused:
        await main.build_servicer(repo, None).create_user(_user_request())

    assert refused.value.status == Status.RESOURCE_EXHAUSTED
    assert asked == [("state_service", StateExtension)]
    repo.create_user.assert_not_awaited()


class _Records(StateExtension):
    def __init__(self) -> None:
        self.seen: dict[str, object] = {}

    async def admit_user(self, *, users: Count) -> None:
        self.seen["users"] = await users()

    async def admit_project(self, company_id: str, *, projects: Count) -> None:
        self.seen["company"] = company_id
        self.seen["projects"] = await projects()


@pytest.mark.asyncio
async def test_the_extension_is_handed_the_real_counts() -> None:
    repo = _repo()
    extension = _Records()
    servicer = StateServiceImpl(repo, extension=extension)

    await servicer.create_user(_user_request())
    await servicer.create_project(_project_request())

    assert extension.seen == {"users": _MANY, "company": "co-1", "projects": _MANY}
    repo.count_projects.assert_awaited_once_with("co-1")


class _Serves(StateExtension):
    """A build that serves one service of its own, and refuses users so its checks are seen too."""

    def __init__(self) -> None:
        self.handler = object()
        self.given: list[object] = []

    async def admit_user(self, *, users: Count) -> None:
        raise grpclib.GRPCError(Status.RESOURCE_EXHAUSTED, "this build refuses users")

    def grpc_handlers(self, repository: object, cipher: object) -> tuple[object, ...]:  # type: ignore[override]
        self.given.append((repository, cipher))
        return (self.handler,)


def test_the_open_build_serves_its_servicer_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(main, "load_extension", lambda _package, contract: contract())
    repo = _repo()

    services = main.grpc_services(repo, None)

    assert len(services) == 1
    assert isinstance(services[0], StateServiceImpl)


@pytest.mark.asyncio
async def test_the_build_s_services_are_served_beside_the_open_one_from_the_same_extension(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    extension = _Serves()
    loads: list[str] = []

    def load(package: str, contract: type) -> StateExtension:
        loads.append(package)
        return extension

    monkeypatch.setattr(main, "load_extension", load)
    repo = _repo()
    cipher = SystemConfigCipher([Fernet.generate_key()])

    servicer, handler = main.grpc_services(repo, cipher)

    assert handler is extension.handler
    assert extension.given == [(repo, cipher)], "the build's services store their secrets under the same cipher"
    assert loads == ["state_service"], "the servicer's checks and the build's services are one extension"
    with pytest.raises(grpclib.GRPCError):
        await servicer.create_user(_user_request())  # type: ignore[attr-defined]
