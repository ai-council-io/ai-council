"""One hour of host readings, one a minute — enforced on the write path.

The latest reading (migration 045) answers "is this VM in trouble now". It cannot
answer what an operator asks next: was this sudden, or has it been climbing? A
single value makes a full disk look like an event when it is usually a trend.

Two bounds keep the series from becoming a burden nobody asked for, and both ride
the WRITE rather than a cron — retention that runs on the same path as the insert
cannot silently stop running, and there is no second component to deploy:

* the heartbeat arrives every ~10 s (and must keep doing so — it is the liveness
  signal Council's silence timer resets on), but a sample lands at most once a
  minute;
* anything past the hour is deleted by the same call.

An INTEGRATION test on real Postgres, deliberately: the throttle IS a SQL
construct (a conditional ``INSERT ... WHERE NOT EXISTS``), so a mocked session
would assert my intent rather than the statement's behaviour.
"""
from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from state_service.models import Base, DeveloperVM, User, VMResourceSample
from state_service.repository import StateRepository
from state_service.vm_storage import VM_SAMPLE_MIN_INTERVAL_S, VM_SAMPLE_RETENTION_S

if TYPE_CHECKING:
    from collections.abc import Generator

    from testcontainers.community.postgres import PostgresContainer

_USER = "11111111-1111-4111-8111-111111111111"
_VM1 = "22222222-2222-4222-8222-222222222222"
_VM2 = "33333333-3333-4333-8333-333333333333"

_T0 = datetime(2026, 8, 10, 12, 0, 0, tzinfo=UTC)
_GIB = 1024**3


@pytest.fixture()
def event_loop() -> Generator[asyncio.AbstractEventLoop, None, None]:
    loop = asyncio.new_event_loop()
    yield loop
    loop.close()


@pytest.fixture()
def repo(
    postgres_container: PostgresContainer,
    event_loop: asyncio.AbstractEventLoop,
) -> Generator[StateRepository, None, None]:
    host = postgres_container.get_container_host_ip()
    port = postgres_container.get_exposed_port(5432)
    url = (
        f"postgresql+asyncpg://{postgres_container.username}:"
        f"{postgres_container.password}@{host}:{port}/{postgres_container.dbname}"
    )
    engine = create_async_engine(url, echo=False)

    async def _setup() -> async_sessionmaker[Any]:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)
            await conn.run_sync(Base.metadata.create_all)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        async with factory() as session:
            session.add(User(id=_USER, email="a@b.c", name="owner"))
            # Flushed before the VM: the FK is on developer_vm.user_id, and a
            # single batch lets SQLAlchemy order the child insert first.
            await session.flush()
            session.add(DeveloperVM(id=_VM1, user_id=_USER, name="laptop"))
            await session.commit()
        return factory

    session_factory = event_loop.run_until_complete(_setup())
    yield StateRepository(session_factory)

    async def _teardown() -> None:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)
        await engine.dispose()

    event_loop.run_until_complete(_teardown())


def _reading(disk_used_gib: int = 20, cpu: float = 12.5) -> dict[str, float]:
    return {
        "cpu_pct": cpu,
        "mem_used_bytes": 8 * _GIB,
        "mem_total_bytes": 16 * _GIB,
        "disk_used_bytes": disk_used_gib * _GIB,
        "disk_total_bytes": 39 * _GIB,
    }


def _sample_at(
    repo: StateRepository,
    loop: asyncio.AbstractEventLoop,
    when: datetime,
    *,
    vm_id: str = _VM1,
    disk_used_gib: int = 20,
) -> None:
    """Drive the real write path with a controlled clock."""

    async def _go() -> None:
        async with repo._session_factory() as session:  # noqa: SLF001
            await repo._append_resource_sample(  # noqa: SLF001
                session, vm_id, _reading(disk_used_gib=disk_used_gib), when,
            )
            await session.commit()

    loop.run_until_complete(_go())


def _series(
    repo: StateRepository, loop: asyncio.AbstractEventLoop, vm_id: str = _VM1,
) -> list[VMResourceSample]:
    return loop.run_until_complete(repo.list_vm_resource_samples(vm_id))


def _disk_gib(samples: list[VMResourceSample]) -> list[int]:
    """Disk figures as whole GiB. The column is nullable on the model (a
    reporting VM can fail one metric), so narrow it here rather than at three
    call sites."""
    return [(s.disk_used_bytes or 0) // _GIB for s in samples]


class TestOneSampleAMinute:
    def test_the_first_reading_lands(
        self, repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        _sample_at(repo, event_loop, _T0)

        samples = _series(repo, event_loop)
        assert len(samples) == 1
        assert samples[0].disk_used_bytes == 20 * _GIB

    def test_a_second_reading_in_the_same_minute_is_dropped(
        self, repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """Six heartbeats land in every minute. Storing them all is how a series
        nobody asked for becomes 8640 rows a day per VM."""
        for offset in (0, 10, 20, 30, 40, 50):
            _sample_at(repo, event_loop, _T0 + timedelta(seconds=offset))

        assert len(_series(repo, event_loop)) == 1

    def test_a_reading_past_the_interval_lands(
        self, repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        _sample_at(repo, event_loop, _T0)
        _sample_at(
            repo,
            event_loop,
            _T0 + timedelta(seconds=VM_SAMPLE_MIN_INTERVAL_S + 1),
            disk_used_gib=30,
        )

        assert _disk_gib(_series(repo, event_loop)) == [20, 30]

    def test_an_hour_of_heartbeats_yields_about_sixty_rows(
        self, repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """The end-to-end claim as a number: a ~10 s heartbeat for an hour is 360
        arrivals and must leave ~60 rows, not 360."""
        for beat in range(360):
            _sample_at(repo, event_loop, _T0 + timedelta(seconds=10 * beat))

        count = len(_series(repo, event_loop))
        assert 58 <= count <= 61, count


class TestOneHourRetained:
    def test_a_sample_past_the_window_is_pruned(
        self, repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        _sample_at(repo, event_loop, _T0, disk_used_gib=10)
        # An hour and a minute on: the first sample is now outside the window.
        _sample_at(
            repo,
            event_loop,
            _T0 + timedelta(seconds=VM_SAMPLE_RETENTION_S + 60),
            disk_used_gib=35,
        )

        assert _disk_gib(_series(repo, event_loop)) == [35]

    def test_pruning_never_reaches_another_vm(
        self, repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """The delete is scoped by vm_id. A shared prune would let a busy VM's
        clock decide when a quiet VM's history disappears."""

        async def _seed_second_vm() -> None:
            async with repo._session_factory() as session:  # noqa: SLF001
                session.add(DeveloperVM(id=_VM2, user_id=_USER, name="other"))
                await session.commit()

        event_loop.run_until_complete(_seed_second_vm())
        _sample_at(repo, event_loop, _T0, vm_id=_VM2)

        _sample_at(
            repo, event_loop, _T0 + timedelta(seconds=VM_SAMPLE_RETENTION_S + 60),
        )

        assert len(_series(repo, event_loop, _VM2)) == 1


class TestTheSeriesIsOrderedAndScoped:
    def test_samples_come_back_oldest_first(
        self, repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """A chart plots them in order; sorting at the read means no consumer has
        to remember to."""
        for minute in (0, 2, 4):
            _sample_at(
                repo, event_loop, _T0 + timedelta(minutes=minute),
                disk_used_gib=10 + minute,
            )

        samples = _series(repo, event_loop)
        assert samples == sorted(samples, key=lambda s: s.sampled_at)
        assert _disk_gib(samples) == [10, 12, 14]

    def test_an_unknown_vm_has_an_empty_series(
        self, repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        assert _series(repo, event_loop, "00000000-0000-0000-0000-0000000000ff") == []

    def test_a_heartbeat_without_a_reading_writes_no_sample(
        self, repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """An agent predating the telemetry must not punch holes of zeros into
        the series."""
        event_loop.run_until_complete(
            repo.update_developer_vm_last_seen(_VM1, None),
        )

        assert _series(repo, event_loop) == []

    def test_a_heartbeat_with_a_reading_writes_one(
        self, repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """The whole path, through the public method the gateway actually calls."""
        event_loop.run_until_complete(
            repo.update_developer_vm_last_seen(_VM1, _reading()),
        )

        samples = _series(repo, event_loop)
        assert len(samples) == 1
        assert samples[0].cpu_pct == 12.5
