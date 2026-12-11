"""A journal row longer than its columns is kept, cut to fit and marked (state-service).

The journal refuses nothing: a complaint the store cannot take is a complaint lost, and the agent
least able to shape its report is the one whose report must land. Three of its columns are bounded
(`reported_by`, `project_id`, `subject`), and before this a value past the bound failed the write
with the database's own error — measured 2026-10-01 on the stand: a knowledge review run joined its
four entry titles into the subject, state-service answered INTERNAL "value too long for type
character varying(512)", and the reviewer's failed searches never reached System Health.

Pinned against a real Postgres: a value past its column is cut to the column's length, ending with
the mark that says so; a value within it is stored as written; the unbounded columns keep every
character. The bounds are read off the table, so a column added or resized later is covered too.

The same holds for the free text of the ingest journals — a ticket's subject, a document's file
name — which a tracker or a drive names, not this product. Identifiers are not fitted: a cut id
names something else, so a column holding one still refuses.
"""

from __future__ import annotations

import asyncio
from collections.abc import Generator
from typing import TYPE_CHECKING, Any

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from state_service.models import AgentImpedimentReport, Base, DocumentIngestRun, TicketIngestRun
from state_service.repository import StateRepository
from state_service.stored_text import CUT_MARK

if TYPE_CHECKING:
    from testcontainers.community.postgres import PostgresContainer

pytestmark = [pytest.mark.integration]


@pytest.fixture()
def event_loop() -> Generator[asyncio.AbstractEventLoop, None, None]:
    loop = asyncio.new_event_loop()
    yield loop
    loop.close()


@pytest.fixture()
def repo(
    postgres_container: PostgresContainer, event_loop: asyncio.AbstractEventLoop,
) -> Generator[tuple[StateRepository, async_sessionmaker[Any]], None, None]:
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

    factory = event_loop.run_until_complete(_setup())
    yield StateRepository(factory), factory

    async def _teardown() -> None:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)
        await engine.dispose()

    event_loop.run_until_complete(_teardown())


def _stored(
    repo: tuple[StateRepository, async_sessionmaker[Any]], loop: asyncio.AbstractEventLoop,
    **fields: str,
) -> AgentImpedimentReport:
    store, factory = repo
    row = {"reported_by": "knowledge_review job", "project_id": "", "subject": "", "could_not": "",
           "worked_around": "", "would_unblock": ""}
    row.update(fields)
    report_id = loop.run_until_complete(store.report_agent_impediment(**row))

    async def _read() -> AgentImpedimentReport:
        async with factory() as session:
            return (await session.execute(
                select(AgentImpedimentReport).where(AgentImpedimentReport.id == report_id),
            )).scalar_one()

    return loop.run_until_complete(_read())


def _limit(column: str) -> int:
    return int(AgentImpedimentReport.__table__.c[column].type.length)  # type: ignore[attr-defined]


def test_a_subject_past_its_column_is_kept_cut_and_marked(
    repo: tuple[StateRepository, async_sessionmaker[Any]], event_loop: asyncio.AbstractEventLoop,
) -> None:
    subject = "knowledge review of 4 entries on main: " + "a long entry title; " * 40

    stored = _stored(repo, event_loop, subject=subject, could_not="search_code(q): empty")

    assert len(stored.subject) == _limit("subject")
    assert stored.subject.endswith(CUT_MARK)
    assert subject.startswith(stored.subject[: -len(CUT_MARK)])
    assert stored.could_not == "search_code(q): empty"


def test_every_bounded_column_is_fitted_and_the_texts_keep_every_character(
    repo: tuple[StateRepository, async_sessionmaker[Any]], event_loop: asyncio.AbstractEventLoop,
) -> None:
    long_text = "x" * 20_000

    stored = _stored(
        repo, event_loop, reported_by="r" * 300, project_id="p" * 40, could_not=long_text,
        worked_around=long_text, would_unblock=long_text,
    )

    assert (len(stored.reported_by), len(stored.project_id)) == (
        _limit("reported_by"), _limit("project_id"),
    )
    assert stored.reported_by.endswith(CUT_MARK) and stored.project_id.endswith(CUT_MARK)
    assert (stored.could_not, stored.worked_around, stored.would_unblock) == (
        long_text, long_text, long_text,
    )


def test_a_value_within_its_column_is_stored_as_written(
    repo: tuple[StateRepository, async_sessionmaker[Any]], event_loop: asyncio.AbstractEventLoop,
) -> None:
    subject = "s" * _limit("subject")

    stored = _stored(repo, event_loop, subject=subject)

    assert stored.subject == subject


def _sources(
    repo: tuple[StateRepository, async_sessionmaker[Any]], loop: asyncio.AbstractEventLoop,
) -> tuple[str, str]:
    """A project with one ticket source and one document source: (ticket source, document source)."""
    store, factory = repo
    owner = loop.run_until_complete(
        store.create_user(email="journal-owner@example.test", name="Owner", password_hash="x"),
    ).id
    project_id = "8c6f2bd4-6a54-4e4f-9d43-0f6f3c5e2a11"

    async def _project() -> None:
        async with factory() as session:
            await session.execute(
                text("INSERT INTO projects (id, name, owner_id) VALUES (:id, 'journals', :owner)"),
                {"id": project_id, "owner": owner},
            )
            await session.commit()

    loop.run_until_complete(_project())
    tickets = loop.run_until_complete(store.add_project_ticket_source(
        project_id=project_id, provider="redmine", base_url="https://redmine.example.test",
        project_identifier="core", owner_id=owner,
    ))
    documents = loop.run_until_complete(store.add_project_document_source(
        project_id=project_id, provider="google_drive", folder_id="folder-1", folder_name="Specs",
        owner_id=owner,
    ))
    return tickets.id, documents.id


def test_a_ticket_subject_past_its_column_is_kept_cut_and_marked(
    repo: tuple[StateRepository, async_sessionmaker[Any]], event_loop: asyncio.AbstractEventLoop,
) -> None:
    ticket_source, _ = _sources(repo, event_loop)
    subject = "a tracker that allows long subjects " * 30

    row = event_loop.run_until_complete(repo[0].record_ticket_ingest_run(
        source_id=ticket_source, external_id="42", ticket_subject=subject, status="distilled",
        entries_written=1, error="", corrected=None, attempts=None, refused_tools=[],
        finished_at=None,
    ))

    limit = TicketIngestRun.__table__.c.ticket_subject.type.length  # type: ignore[attr-defined]
    assert len(row.ticket_subject) == limit and row.ticket_subject.endswith(CUT_MARK)
    assert subject.startswith(row.ticket_subject[: -len(CUT_MARK)])


def test_a_file_name_past_its_column_is_kept_cut_and_marked(
    repo: tuple[StateRepository, async_sessionmaker[Any]], event_loop: asyncio.AbstractEventLoop,
) -> None:
    _, document_source = _sources(repo, event_loop)
    name = "a drive file with a very long name " * 30 + ".pdf"

    row = event_loop.run_until_complete(repo[0].record_document_ingest_run(
        source_id=document_source, file_id="file-1", file_name=name, status="ingested",
        entries_written=1, error="", corrected=None, attempts=None, refused_tools=[],
        finished_at=None,
    ))

    limit = DocumentIngestRun.__table__.c.file_name.type.length  # type: ignore[attr-defined]
    assert len(row.file_name) == limit and row.file_name.endswith(CUT_MARK)
    assert name.startswith(row.file_name[: -len(CUT_MARK)])
