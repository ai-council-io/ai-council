"""The trusted scan worker keys on a real PostgreSQL (ADR-237): the table, its migration and its storage.

What only the real table can answer is pinned here:

* migration 085 goes up, down and up again;
* one LIVE row per fingerprint — two administrators pasting the same line at once get one row and one
  refusal, and a revoked key may be trusted again;
* every add and every revoke writes its audit row in the same transaction, a refused add and a second
  revoke write none;
* the table refuses a key of the wrong size;
* the listing names who added and who revoked, and hides revoked keys unless asked;
* a lookup by fingerprint finds the live key before a revoked one;
* the Council key (migration 086) is one row: two callers making it at once both end up with the one
  stored, one audit row says it was made, and the table refuses a second row.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Generator
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
import state_service
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from state_service.models import AuditLog, Base
from state_service.repository import StateRepository
from state_service.scan_worker_key_storage import ScanWorkerKeyExistsError

if TYPE_CHECKING:
    from testcontainers.community.postgres import PostgresContainer

pytestmark = pytest.mark.integration

_MIGRATIONS = Path(state_service.__file__).resolve().parent / "migrations"


def _url(container: PostgresContainer) -> str:
    return (
        f"postgresql+asyncpg://{container.username}:{container.password}"
        f"@{container.get_container_host_ip()}:{container.get_exposed_port(5432)}/{container.dbname}"
    )


@pytest.fixture()
def event_loop() -> Generator[asyncio.AbstractEventLoop, None, None]:
    loop = asyncio.new_event_loop()
    yield loop
    loop.close()


@pytest.fixture()
def repo(
    postgres_container: PostgresContainer, event_loop: asyncio.AbstractEventLoop,
) -> Generator[StateRepository, None, None]:
    engine = create_async_engine(_url(postgres_container), echo=False)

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


def _admin(repo: StateRepository, loop: asyncio.AbstractEventLoop, name: str = "Admin") -> str:
    return _run(loop, repo.create_user(
        email=f"{name.lower()}-{uuid.uuid4()}@test.local", name=name, password_hash="x", role="admin",
    )).id


def _add(repo: StateRepository, actor: str, seed: int = 1, label: str = "win") -> Any:  # noqa: ANN401
    return repo.add_scan_worker_key(
        fingerprint=f"SHA256:fp{seed}", signing_key=bytes([seed]) * 32, sealing_key=bytes([seed + 1]) * 32,
        label=label, actor_id=actor,
    )


def _audits(repo: StateRepository, loop: asyncio.AbstractEventLoop) -> list[tuple[str, str]]:
    async def read() -> list[tuple[str, str]]:
        async with repo._session_factory() as session:
            rows = await session.execute(
                select(AuditLog.action, AuditLog.actor_id)
                .where(AuditLog.entity_type == "scan_worker_key").order_by(AuditLog.id),
            )
            return [(action, actor) for action, actor in rows.all()]

    return _run(loop, read())


def test_a_key_is_added_listed_and_revoked_with_an_audit_row_each(
    repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
) -> None:
    adder, revoker = _admin(repo, event_loop), _admin(repo, event_loop, "Other")
    key = _run(event_loop, _add(repo, adder))

    (listed, added_by, revoked_by), = _run(event_loop, repo.list_scan_worker_keys(include_revoked=False))
    assert (listed.id, added_by.id, revoked_by) == (key.id, adder, None)

    revoked, now = _run(event_loop, repo.revoke_scan_worker_key(key_id=key.id, actor_id=revoker))
    again, now_again = _run(event_loop, repo.revoke_scan_worker_key(key_id=key.id, actor_id=adder))

    assert (now, now_again) == (True, False)
    assert revoked.revoked_by == revoker and again.revoked_by == revoker, "a second revoke changes nothing"
    assert _run(event_loop, repo.list_scan_worker_keys(include_revoked=False)) == []
    (_, _, by), = _run(event_loop, repo.list_scan_worker_keys(include_revoked=True))
    assert by.id == revoker
    assert _audits(repo, event_loop) == [("add", adder), ("revoke", revoker)]
    missing, none_now = _run(event_loop, repo.revoke_scan_worker_key(key_id=str(uuid.uuid4()), actor_id=adder))
    assert (missing, none_now) == (None, False)


def test_one_live_row_per_fingerprint_and_a_refused_add_leaves_nothing(
    repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
) -> None:
    actor = _admin(repo, event_loop)
    first = _run(event_loop, _add(repo, actor))

    with pytest.raises(ScanWorkerKeyExistsError):
        _run(event_loop, _add(repo, actor, label="another label"))
    assert len(_run(event_loop, repo.list_scan_worker_keys(include_revoked=True))) == 1
    assert _audits(repo, event_loop) == [("add", actor)]

    _run(event_loop, repo.revoke_scan_worker_key(key_id=first.id, actor_id=actor))
    second = _run(event_loop, _add(repo, actor))

    assert second.id != first.id
    assert [k.id for k, _, _ in _run(event_loop, repo.list_scan_worker_keys(include_revoked=True))] == [
        second.id, first.id,
    ]


def test_two_administrators_pasting_one_line_at_once_get_one_row_and_one_refusal(
    repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
) -> None:
    actor = _admin(repo, event_loop)

    async def both() -> list[object]:
        return await asyncio.gather(_add(repo, actor), _add(repo, actor), return_exceptions=True)

    results = _run(event_loop, both())

    assert sorted(type(r).__name__ for r in results) == ["ScanWorkerKey", "ScanWorkerKeyExistsError"]
    assert len(_run(event_loop, repo.list_scan_worker_keys(include_revoked=True))) == 1
    assert _audits(repo, event_loop) == [("add", actor)]


def test_the_table_refuses_a_key_of_the_wrong_size(
    repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
) -> None:
    actor = _admin(repo, event_loop)

    with pytest.raises(IntegrityError, match="ck_scan_worker_keys_signing_key_size"):
        _run(event_loop, repo.add_scan_worker_key(
            fingerprint="SHA256:short", signing_key=b"\x01" * 31, sealing_key=b"\x02" * 32, label="", actor_id=actor,
        ))
    assert _audits(repo, event_loop) == []


def test_a_lookup_by_fingerprint_finds_the_live_key_before_a_revoked_one(
    repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
) -> None:
    actor = _admin(repo, event_loop)
    first = _run(event_loop, _add(repo, actor))
    _run(event_loop, repo.revoke_scan_worker_key(key_id=first.id, actor_id=actor))

    assert _run(event_loop, repo.find_scan_worker_key("SHA256:fp1")).id == first.id
    second = _run(event_loop, _add(repo, actor))
    assert _run(event_loop, repo.find_scan_worker_key("SHA256:fp1")).id == second.id
    assert _run(event_loop, repo.find_scan_worker_key("SHA256:nobody")) is None


def _council_audits(repo: StateRepository, loop: asyncio.AbstractEventLoop) -> list[tuple[str, object]]:
    async def read() -> list[tuple[str, object]]:
        async with repo._session_factory() as session:
            rows = await session.execute(
                select(AuditLog.action, AuditLog.payload_after).where(AuditLog.entity_type == "scan_council_key"),
            )
            return [(action, payload) for action, payload in rows.all()]

    return _run(loop, read())


def test_two_callers_making_the_council_key_at_once_both_get_the_one_stored(
    repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
) -> None:
    async def both() -> tuple[tuple[Any, bool], tuple[Any, bool]]:
        return await asyncio.gather(
            repo.create_council_key(public_key=b"\x01" * 32, private_key_enc=b"enc-1", fingerprint="SHA256:one"),
            repo.create_council_key(public_key=b"\x02" * 32, private_key_enc=b"enc-2", fingerprint="SHA256:two"),
        )

    (one, made_one), (two, made_two) = _run(event_loop, both())

    assert sorted([made_one, made_two]) == [False, True]
    assert one.public_key == two.public_key, "the second caller answers with the key the first stored"
    stored = _run(event_loop, repo.get_council_key())
    assert (stored.public_key, stored.private_key_enc) == (one.public_key, one.private_key_enc)
    winner = "SHA256:one" if stored.public_key == b"\x01" * 32 else "SHA256:two"
    assert _council_audits(repo, event_loop) == [("create", {"fingerprint": winner})]


def test_the_council_key_table_holds_one_row_and_a_key_of_its_size(
    repo: StateRepository, event_loop: asyncio.AbstractEventLoop,
) -> None:
    async def insert(row_id: int, size: int) -> None:
        async with repo._session_factory() as session:
            await session.execute(
                text("INSERT INTO scan_council_key (id, public_key, private_key_enc) VALUES (:i, :k, 'x')"),
                {"i": row_id, "k": b"\x01" * size},
            )
            await session.commit()

    with pytest.raises(IntegrityError, match="ck_scan_council_key_single_row"):
        _run(event_loop, insert(2, 32))
    with pytest.raises(IntegrityError, match="ck_scan_council_key_public_key_size"):
        _run(event_loop, insert(1, 31))
    assert _run(event_loop, repo.get_council_key()) is None


def test_migrations_085_and_086_go_up_down_and_up(
    postgres_container: PostgresContainer, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from alembic import command
    from alembic.config import Config
    from state_service import config as state_config

    url = _url(postgres_container)
    monkeypatch.setattr(state_config.settings, "database_url", url)
    cfg = Config()
    cfg.set_main_option("script_location", str(_MIGRATIONS))

    async def council_table() -> bool:
        engine = create_async_engine(url, echo=False)
        try:
            async with engine.connect() as conn:
                return (await conn.execute(text("SELECT to_regclass('public.scan_council_key')"))).scalar() is not None
        finally:
            await engine.dispose()

    async def tables_and_indexes() -> tuple[bool, set[str]]:
        engine = create_async_engine(url, echo=False)
        try:
            async with engine.connect() as conn:
                present = (await conn.execute(text("SELECT to_regclass('public.scan_worker_keys')"))).scalar()
                indexes = (await conn.execute(text(
                    "SELECT indexname FROM pg_indexes WHERE tablename = 'scan_worker_keys'",
                ))).scalars().all()
                return present is not None, set(indexes)
        finally:
            await engine.dispose()

    async def reset() -> None:
        engine = create_async_engine(url, echo=False)
        try:
            async with engine.begin() as conn:
                await conn.execute(text("DROP SCHEMA public CASCADE"))
                await conn.execute(text("CREATE SCHEMA public"))
        finally:
            await engine.dispose()

    asyncio.run(reset())
    try:
        command.upgrade(cfg, "084")
        assert asyncio.run(tables_and_indexes()) == (False, set())
        command.upgrade(cfg, "085")
        present, indexes = asyncio.run(tables_and_indexes())
        assert present and "uq_scan_worker_keys_live_fingerprint" in indexes
        assert not asyncio.run(council_table())
        command.upgrade(cfg, "086")
        assert asyncio.run(council_table())
        command.downgrade(cfg, "085")
        assert not asyncio.run(council_table())
        command.downgrade(cfg, "084")
        assert asyncio.run(tables_and_indexes()) == (False, set())
        command.upgrade(cfg, "head")
        assert asyncio.run(tables_and_indexes())[0]
        assert asyncio.run(council_table())
    finally:
        asyncio.run(reset())


def test_the_model_and_the_migration_declare_the_same_live_index() -> None:
    """``create_all`` (the storage tests above) and the migration (production) build the same rule."""
    table = Base.metadata.tables["scan_worker_keys"]
    index = next(i for i in table.indexes if i.name == "uq_scan_worker_keys_live_fingerprint")

    assert index.unique
    assert [c.name for c in index.columns] == ["fingerprint"]
    assert str(index.dialect_options["postgresql"]["where"]) == "revoked_at IS NULL"
