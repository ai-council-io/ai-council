"""Migration 065 gives old rows their owner's company, and only where an owner can say (ADR-121).

The database is seeded the way the old code left it: rows written through the repository and
then stamped with the DEFAULT company, which is what state-service did to every child row at
each start. The migration must

* move each row whose owner still exists to that owner's company (project or VM),
* strip the stamp from audit rows owned by no tenant,
* leave alone a row whose owner is gone — nothing can say what should replace the stamp there.

Each category holds at least one row whose correct answer differs from the stamp, so a
migration that did nothing would fail every assertion.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from state_service.repository import StateRepository

if TYPE_CHECKING:
    from testcontainers.community.postgres import PostgresContainer

COMPANY_X = "11111111-1111-4111-8111-111111111111"
COMPANY_Y = "22222222-2222-4222-8222-222222222222"
DEFAULT_COMPANY = "00000000-0000-0000-0000-000000000001"

_MIGRATIONS = (
    Path(__file__).resolve().parents[2]
    / "services" / "state-service" / "src" / "state_service" / "migrations"
)
# Every table the old startup stamp covered that has an owner (the stamp is what 065 undoes).
_STAMPED_CHILDREN = (
    "analysis_jobs", "task", "conversations", "chat_messages", "conversation_messages",
    "conversation_artifacts", "audit_log", "vm_agent_token",
)


def _url(container: PostgresContainer) -> str:
    return (
        f"postgresql+asyncpg://{container.username}:{container.password}"
        f"@{container.get_container_host_ip()}:{container.get_exposed_port(5432)}"
        f"/{container.dbname}"
    )


def _reset_public_schema(url: str) -> None:
    # A fresh engine per asyncio.run: alembic runs its own loop in between, and an asyncpg
    # connection must never outlive the loop that opened it.
    async def run() -> None:
        engine = create_async_engine(url, echo=False)
        try:
            async with engine.begin() as conn:
                await conn.execute(text("DROP SCHEMA public CASCADE"))
                await conn.execute(text("CREATE SCHEMA public"))
        finally:
            await engine.dispose()

    asyncio.run(run())


async def _seed(url: str) -> dict[str, str]:
    engine = create_async_engine(url, echo=False)
    try:
        repo = StateRepository(async_sessionmaker(engine, expire_on_commit=False))
        user = await repo.create_user(
            email=f"seed-{uuid.uuid4()}@test.local", name="Seed", password_hash="x", role="admin",
        )
        project = await repo.create_project(
            owner_id=user.id, name="repair-x", languages=["python"], company_id=COMPANY_X,
        )
        # A second project in ANOTHER company: with one project, a repair that joined every
        # row to every project would still land each row on the right company (seen: the
        # cartesian mutation stayed green until this project existed).
        other = await repo.create_project(
            owner_id=user.id, name="repair-y", languages=["python"], company_id=COMPANY_Y,
        )
        vm, _jti, _exp = await repo.create_developer_vm_with_token(
            user_id=user.id, name="vm-y", scopes=["agent"],
            expires_at=datetime.now(UTC) + timedelta(days=1), company_id=COMPANY_Y,
        )
        job = await repo.create_job(project_id=project.id)
        other_job = await repo.create_job(project_id=other.id)
        task = await repo.create_task(
            user_id=user.id, project_id=project.id, vm_id=None, branch="main", backend_config={},
        )
        await repo.append_chat_message(
            task_id=task.id, user_id=user.id, role="user", kind="user_message", content="hi",
            prompt_request_id="p-1",
        )
        conversation = await repo.create_conversation(user_id=user.id, project_id=project.id)
        await repo.append_conversation_message(
            conversation_id=conversation.id, user_id=user.id, role="user",
            kind="user_message", content="q", prompt_request_id="p-1",
        )
        await repo.create_conversation_artifact(
            conversation_id=conversation.id, filename="a.txt", content=b"a",
        )
        await repo.record_audit_entries([
            {"entity_type": "knowledge", "entity_id": "k-project", "action": "create",
             "project_id": project.id},
            {"entity_type": "knowledge", "entity_id": "k-other", "action": "create",
             "project_id": other.id},
            {"entity_type": "knowledge", "entity_id": "k-gone", "action": "create",
             "project_id": str(uuid.uuid4())},
        ])
        await repo.set_system_config(key="smtp.host", value_enc=b"x", actor_id=user.id)
        await repo.set_developer_vm_host(vm.id, "10.0.0.7", actor_id=user.id)

        # What the old startup stamp did to every one of these rows.
        async with engine.begin() as conn:
            for table in _STAMPED_CHILDREN:
                await conn.execute(
                    text(f"UPDATE {table} SET company_id = :d"),  # noqa: S608 — fixed identifiers
                    {"d": DEFAULT_COMPANY},
                )
        return {
            "project": project.id, "vm": vm.id, "job": job.id, "other_job": other_job.id,
            "task": task.id, "conversation": conversation.id,
        }
    finally:
        await engine.dispose()


async def _read(url: str, ids: dict[str, str]) -> dict[str, list[str | None]]:
    engine = create_async_engine(url, echo=False)
    queries = {
        "job": ("SELECT company_id FROM analysis_jobs WHERE id = :i", ids["job"]),
        "other_job": ("SELECT company_id FROM analysis_jobs WHERE id = :i", ids["other_job"]),
        "task": ("SELECT company_id FROM task WHERE id = :i", ids["task"]),
        "chat_messages": ("SELECT company_id FROM chat_messages WHERE task_id = :i", ids["task"]),
        "conversation": ("SELECT company_id FROM conversations WHERE id = :i", ids["conversation"]),
        "conversation_messages": (
            "SELECT company_id FROM conversation_messages WHERE conversation_id = :i",
            ids["conversation"],
        ),
        "artifact": (
            "SELECT company_id FROM conversation_artifacts WHERE conversation_id = :i",
            ids["conversation"],
        ),
        "token": ("SELECT company_id FROM vm_agent_token WHERE vm_id = :i", ids["vm"]),
        "vm_audit": ("SELECT company_id FROM audit_log WHERE entity_id = :i", ids["vm"]),
        "project_audit": ("SELECT company_id FROM audit_log WHERE entity_id = :i", "k-project"),
        "other_audit": ("SELECT company_id FROM audit_log WHERE entity_id = :i", "k-other"),
        "gone_audit": ("SELECT company_id FROM audit_log WHERE entity_id = :i", "k-gone"),
        "platform_audit": ("SELECT company_id FROM audit_log WHERE entity_id = :i", "smtp.host"),
    }
    try:
        out: dict[str, list[str | None]] = {}
        async with engine.connect() as conn:
            for name, (sql, value) in queries.items():
                rows = (await conn.execute(text(sql), {"i": value})).all()
                out[name] = [None if r[0] is None else str(r[0]) for r in rows]
        return out
    finally:
        await engine.dispose()


@pytest.mark.integration
def test_065_repairs_what_an_owner_can_vouch_for_and_nothing_else(
    postgres_container: PostgresContainer, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from alembic import command
    from alembic.config import Config
    from state_service import config as state_config

    url = _url(postgres_container)
    monkeypatch.setattr(state_config.settings, "database_url", url)
    cfg = Config()
    cfg.set_main_option("script_location", str(_MIGRATIONS))

    _reset_public_schema(url)
    try:
        # Seeded by today's repository on today's schema, then taken back to 064: today's
        # models read columns later migrations added (070's purge columns broke a seed made at
        # 064), and every downgrade on the way is schema-only.
        command.upgrade(cfg, "head")
        ids = asyncio.run(_seed(url))
        command.downgrade(cfg, "064")
        before = asyncio.run(_read(url, ids))
        # The seed really is the broken state: every row carries the stamp.
        assert all(v == [DEFAULT_COMPANY] * len(v) and v for v in before.values()), before

        command.upgrade(cfg, "065")
        after = asyncio.run(_read(url, ids))
    finally:
        _reset_public_schema(url)

    assert after == {
        "job": [COMPANY_X],
        "other_job": [COMPANY_Y],
        "task": [COMPANY_X],
        "chat_messages": [COMPANY_X],
        "conversation": [COMPANY_X],
        "conversation_messages": [COMPANY_X],
        "artifact": [COMPANY_X],
        "token": [COMPANY_Y],
        "vm_audit": [COMPANY_Y],
        "project_audit": [COMPANY_X],
        "other_audit": [COMPANY_Y],
        # No owner to resolve it from: the stamp stays, which does not make it right (see 065).
        "gone_audit": [DEFAULT_COMPANY],
        # Owned by no tenant: the stamp goes.
        "platform_audit": [None],
    }
