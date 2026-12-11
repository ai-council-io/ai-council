"""What a computer last told Council about its hooks install, on PostgreSQL (HK-7.4, HK-D11).

A computer reports under the key it was installed with; the row is keyed by the key's owner AND the
computer's own random id, so a report can only ever write its sender's row: an id copied from
someone else's computer makes a second row of the sender's, never an edit of theirs. A repeated
report replaces the facts and keeps when the computer was first heard from. What the WHERE clauses
match is only provable against the real table, so it is pinned here.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Generator
from typing import TYPE_CHECKING, Any

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from state_service.hook_machine_storage import MachineReport
from state_service.models import Base
from state_service.repository import StateRepository

if TYPE_CHECKING:
    from testcontainers.community.postgres import PostgresContainer


@pytest.fixture()
def event_loop() -> Generator[asyncio.AbstractEventLoop, None, None]:
    loop = asyncio.new_event_loop()
    yield loop
    loop.close()


@pytest.fixture()
def repo(
    postgres_container: PostgresContainer, event_loop: asyncio.AbstractEventLoop,
) -> Generator[StateRepository, None, None]:
    host = postgres_container.get_container_host_ip()
    port = postgres_container.get_exposed_port(5432)
    url = (
        f"postgresql+asyncpg://{postgres_container.username}:{postgres_container.password}"
        f"@{host}:{port}/{postgres_container.dbname}"
    )
    engine = create_async_engine(url, echo=False)

    async def _setup() -> async_sessionmaker[Any]:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        return async_sessionmaker(engine, expire_on_commit=False)

    yield StateRepository(event_loop.run_until_complete(_setup()))

    async def _teardown() -> None:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)
        await engine.dispose()

    event_loop.run_until_complete(_teardown())


def _run(loop: asyncio.AbstractEventLoop, coro: Any) -> Any:  # noqa: ANN401
    return loop.run_until_complete(coro)


def _user(repo: StateRepository, loop: asyncio.AbstractEventLoop, name: str = "U") -> str:
    return _run(loop, repo.create_user(
        email=f"{name.lower()}-{uuid.uuid4()}@test.local", name=name, password_hash="x", role="user",
    )).id


def _report(machine_id: str, **changes: Any) -> MachineReport:  # noqa: ANN401
    facts: dict[str, Any] = {
        "machine_id": machine_id, "platform": "Linux x86_64", "os_name": "Ubuntu 24.04.1 LTS",
        "program": "linux-x86_64", "self_update": "verdict=up-to-date version=abc",
        "problems": (), "agents": ({"id": "claude-code", "name": "Claude Code", "installed": ["hooks", "mcp"]},),
        "council_version": "a" * 64,
        "built_at": "2026-12-10T20:27:00Z", "working_copy": "abc1234", "program_stale": True,
    }
    facts.update(changes)
    return MachineReport(**facts)


def _mine(repo: StateRepository, loop: asyncio.AbstractEventLoop, user_id: str) -> dict[str, Any]:
    return {machine.machine_id: machine for machine, _owner in _run(loop, repo.list_hook_machines(user_id=user_id))}


class TestReport:
    def test_a_first_report_creates_the_row_and_a_repeat_replaces_its_facts(
        self, repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        owner, machine = _user(repo, event_loop), str(uuid.uuid4())

        first, created = _run(event_loop, repo.record_hook_machine(
            user_id=owner, company_id=None, report=_report(machine)))
        trouble = ("the hook program cannot run on this machine — there is no build for this platform",)
        again, created_again = _run(event_loop, repo.record_hook_machine(user_id=owner, company_id=None, report=_report(
            machine, program="unavailable: there is no build for this platform", problems=trouble,
            agents=())))

        assert (created, created_again) == (True, False)
        row = _mine(repo, event_loop, owner)[machine]
        assert row.program.startswith("unavailable") and list(row.problems) == list(trouble)
        assert row.agents == [], "a report replaces the facts, it does not merge them"
        assert row.first_seen_at == first.first_seen_at, "when the computer was first heard from stays"
        assert row.reported_at >= first.reported_at and again.reported_at == row.reported_at

    def test_the_same_computer_id_from_two_people_is_two_rows_and_neither_overwrites_the_other(
        self, repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        ivan, stranger, machine = _user(repo, event_loop, "Ivan"), _user(repo, event_loop), str(uuid.uuid4())
        _run(event_loop, repo.record_hook_machine(user_id=ivan, company_id=None, report=_report(machine)))

        _run(event_loop, repo.record_hook_machine(user_id=stranger, company_id=None, report=_report(
            machine, program="unavailable: forged")))

        assert _mine(repo, event_loop, ivan)[machine].program == "linux-x86_64"
        every = _run(event_loop, repo.list_hook_machines(user_id=None))
        assert sorted(owner.name for row, owner in every if row.machine_id == machine) == ["Ivan", "U"]


class TestDelete:
    def test_one_removes_only_ones_own_row(
        self, repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        me, other, machine = _user(repo, event_loop), _user(repo, event_loop), str(uuid.uuid4())
        for user_id in (me, other):
            _run(event_loop, repo.record_hook_machine(user_id=user_id, company_id=None, report=_report(machine)))

        assert _run(event_loop, repo.delete_hook_machine(user_id=me, machine_id=machine)) is True
        assert _run(event_loop, repo.delete_hook_machine(user_id=me, machine_id=machine)) is False
        assert machine not in _mine(repo, event_loop, me)
        assert machine in _mine(repo, event_loop, other), "another person's row of the same computer stays"


class TestRpcs:
    """The servicer over the real store: who a request acts for, and what it refuses."""

    @staticmethod
    def _servicer(repo: StateRepository) -> Any:  # noqa: ANN401
        from state_service.servicer import StateServiceImpl
        return StateServiceImpl(repo)

    @staticmethod
    def _proto_report(machine: str, **changes: Any) -> Any:  # noqa: ANN401
        from ai_council_proto.ai_council.state.v1 import HookMachineAgent, HookMachineReport
        facts: dict[str, Any] = {
            "machine_id": machine, "platform": "Linux riscv64", "os_name": "NixOS 24.05",
            "program": "unavailable: there is no build for this platform (Linux riscv64)",
            "self_update": "", "problems": ["the hook program cannot run on this machine"],
            "agents": [HookMachineAgent(id="codex", name="Codex CLI", installed=["mcp", "skill"],
                                        missing=["hooks: the hook program does not run here"])],
            "council_version": "b" * 64, "built_at": "2026-12-10T20:27:00Z",
            "working_copy": "", "program_stale": False,
        }
        facts.update(changes)
        return HookMachineReport(**facts)

    def test_a_report_comes_back_with_its_owner_and_its_problems(
        self, repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        from ai_council_proto.ai_council.state.v1 import ListHookMachinesRequest, ReportHookMachineRequest
        ivan, machine = _user(repo, event_loop, "Ivan"), str(uuid.uuid4())
        servicer = self._servicer(repo)

        answer = _run(event_loop, servicer.report_hook_machine(ReportHookMachineRequest(
            user_id=ivan, report=self._proto_report(machine))))
        listed = _run(event_loop, servicer.list_hook_machines(ListHookMachinesRequest(user_id=ivan)))

        assert answer.first_report is True and answer.machine.user_name == "Ivan"
        (row,) = listed.machines
        assert row.report.problems == ["the hook program cannot run on this machine"]
        assert row.report.agents[0].missing == ["hooks: the hook program does not run here"]
        assert row.report.agents[0].not_checked_live == []
        # The build that computed the report, and the checkout it may be older than (HK-7.50).
        assert (row.report.built_at, row.report.working_copy, row.report.program_stale) == (
            "2026-12-10T20:27:00Z", "", False)

    def test_a_level_not_checked_live_comes_back_apart_from_what_the_agent_lacks(
        self, repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """HK-D14: Cursor's hooks are installed and not checked live; that stays its own list."""
        from ai_council_proto.ai_council.state.v1 import (
            HookMachineAgent,
            ListHookMachinesRequest,
            ReportHookMachineRequest,
        )
        owner, machine, older = _user(repo, event_loop), str(uuid.uuid4()), str(uuid.uuid4())
        servicer = self._servicer(repo)
        cursor = HookMachineAgent(id="cursor", name="Cursor", installed=["hooks", "mcp"], missing=[],
                                  not_checked_live=["hooks: built from Cursor's documentation"])
        _run(event_loop, servicer.report_hook_machine(ReportHookMachineRequest(
            user_id=owner, report=self._proto_report(machine, agents=[cursor]))))
        # A row written before the list existed carries no such key, and reads as nothing unchecked.
        _run(event_loop, repo.record_hook_machine(user_id=owner, company_id=None, report=_report(older)))
        listed = _run(event_loop, servicer.list_hook_machines(ListHookMachinesRequest(user_id=owner)))

        agents = {row.report.machine_id: row.report.agents[0] for row in listed.machines}
        assert agents[machine].not_checked_live == ["hooks: built from Cursor's documentation"]
        assert agents[machine].installed == ["hooks", "mcp"] and agents[machine].missing == []
        assert agents[older].not_checked_live == []

    def test_the_functions_of_an_agent_come_back_and_an_older_row_has_none(
        self, repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """HK-7.11: what each of Council's functions does in an agent travels in the agent's record."""
        from ai_council_proto.ai_council.state.v1 import (
            HookMachineAgent,
            HookMachineFunction,
            ListHookMachinesRequest,
            ReportHookMachineRequest,
        )
        owner, machine, older = _user(repo, event_loop), str(uuid.uuid4()), str(uuid.uuid4())
        servicer = self._servicer(repo)
        files = HookMachineFunction(id="file-knowledge", name="Knowledge about files", what="It reaches the agent.",
                                    state="not-yet", why=["context hook: not measured yet"])
        grok = HookMachineAgent(id="grok-build", name="Grok Build", installed=["hooks"], functions=[files])
        _run(event_loop, servicer.report_hook_machine(ReportHookMachineRequest(
            user_id=owner, report=self._proto_report(machine, agents=[grok]))))
        _run(event_loop, repo.record_hook_machine(user_id=owner, company_id=None, report=_report(older)))
        listed = _run(event_loop, servicer.list_hook_machines(ListHookMachinesRequest(user_id=owner)))

        agents = {row.report.machine_id: row.report.agents[0] for row in listed.machines}
        assert agents[machine].functions == [files]
        assert agents[older].functions == []

    def test_a_computer_that_stopped_reporting_is_silent(
        self, repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """Defect 8018a9d4: a report older than the setting is not read as a working computer."""
        from datetime import UTC, datetime, timedelta

        from state_service.config import settings
        from state_service.hook_machine_rpcs import is_silent
        limit = timedelta(hours=settings.hook_machine_silent_after_hours)
        now = datetime(2026, 11, 27, 12, 0, tzinfo=UTC)
        assert is_silent(now - limit - timedelta(minutes=1), now) is True
        assert is_silent(now - limit + timedelta(minutes=1), now) is False

        from ai_council_proto.ai_council.state.v1 import ListHookMachinesRequest
        owner, machine = _user(repo, event_loop), str(uuid.uuid4())
        _run(event_loop, repo.record_hook_machine(user_id=owner, company_id=None, report=_report(machine)))
        (row,) = _run(event_loop, self._servicer(repo).list_hook_machines(
            ListHookMachinesRequest(user_id=owner))).machines
        assert row.silent is False, "a computer that just reported is not silent"
        assert row.silent_after_hours == settings.hook_machine_silent_after_hours

    def test_a_request_that_names_no_one_is_refused_before_the_store(
        self, repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        import grpclib
        from ai_council_proto.ai_council.state.v1 import (
            DeleteHookMachineRequest,
            ListHookMachinesRequest,
            ReportHookMachineRequest,
        )
        servicer, machine = self._servicer(repo), str(uuid.uuid4())
        for call in (
            servicer.report_hook_machine(ReportHookMachineRequest(report=self._proto_report(machine))),
            servicer.list_hook_machines(ListHookMachinesRequest()),
            servicer.delete_hook_machine(DeleteHookMachineRequest(machine_id=machine)),
            servicer.report_hook_machine(ReportHookMachineRequest(
                user_id=_user(repo, event_loop), report=self._proto_report("not-a-uuid"))),
        ):
            with pytest.raises(grpclib.GRPCError) as refused:
                _run(event_loop, call)
            assert refused.value.status is grpclib.const.Status.INVALID_ARGUMENT, refused.value.message

    def test_the_whole_lens_lists_everyones_and_another_persons_row_cannot_be_removed(
        self, repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        import grpclib
        from ai_council_proto.ai_council.state.v1 import (
            DeleteHookMachineRequest,
            ListHookMachinesRequest,
            ReportHookMachineRequest,
        )
        from ai_council_shared.tenant_scope import scope_every_company
        servicer = self._servicer(repo)
        ivan, olga, machine = _user(repo, event_loop, "Ivan"), _user(repo, event_loop, "Olga"), str(uuid.uuid4())
        for user_id in (ivan, olga):
            _run(event_loop, servicer.report_hook_machine(ReportHookMachineRequest(
                user_id=user_id, report=self._proto_report(machine))))

        everyone = _run(event_loop, servicer.list_hook_machines(ListHookMachinesRequest(scope=scope_every_company())))
        with pytest.raises(grpclib.GRPCError) as refused:
            _run(event_loop, servicer.delete_hook_machine(DeleteHookMachineRequest(
                user_id=_user(repo, event_loop), machine_id=machine)))

        assert sorted(m.user_name for m in everyone.machines) == ["Ivan", "Olga"]
        assert refused.value.status is grpclib.const.Status.NOT_FOUND
