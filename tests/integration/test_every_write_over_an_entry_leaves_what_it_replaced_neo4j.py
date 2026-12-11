"""Every write over an existing knowledge entry leaves one audit row that says what it replaced (BR-1.6).

Until a branch's edit becomes a revision of its own (BR-4), an edit lands in place: the body a
store by title, a merge or an import overwrites exists afterwards only in the audit row
(ADR-023). Before BR-1.6 the commonest of those roads — `store_knowledge` writing over the
same-titled entry — logged `action="create"` with no `payload_before`, so the text it replaced
was gone; `declare_supersession` and `record_knowledge_provenance` left no row at all; archive,
unarchive and restore left a row that did not say which mark moved.

Everything runs through the real servicer on a real Neo4j: which entry a store by title finds,
and what it held a moment before, is Cypher, and a double would answer whatever its author
believed.
"""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
import pytest_asyncio
from ai_council_proto.ai_council.graph.v1 import (
    ArchiveKnowledgeRequest,
    CreateKnowledgeRequest,
    DeclareSupersessionRequest,
    DeleteConventionRequest,
    ImportKnowledgeRequest,
    MergeKnowledgeRequest,
    ProjectEntityRequest,
    RecordKnowledgeProvenanceRequest,
    UpdateKnowledgeRequest,
)
from graph_service.domain import reachability_cache
from graph_service.repository import Neo4jRepository
from graph_service.servicer import GraphServiceImpl
from neo4j import AsyncGraphDatabase
from testcontainers.community.neo4j import Neo4jContainer

PID = "11111111-1111-1111-1111-111111111111"
AUTHOR = "aaaaaaaa-0000-0000-0000-000000000001"
TITLE = "Retry budget of the dispatch call"
FIRST = "the body the first store wrote — 120 s, measured on the stand"
SECOND = "the body the second store wrote — 600 s"


class _RecordingAudit:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    async def emit(self, **row: Any) -> None:  # noqa: ANN401 — the emitter's keyword surface
        """Keeps the protocol's defaults, so a payload nobody passed reads as the None it is stored as."""
        self.rows.append({"actor_id": "", "payload_before": None, "payload_after": None, **row})

    def last(self, action: str) -> dict[str, Any]:
        found = [r for r in self.rows if r["action"] == action]
        assert found, f"no {action!r} row; rows: {[r['action'] for r in self.rows]}"
        return found[-1]


@pytest_asyncio.fixture
async def graph_repo(neo4j_container: Neo4jContainer) -> AsyncGenerator[Neo4jRepository, None]:
    driver = AsyncGraphDatabase.driver(neo4j_container.get_connection_url(), auth=("neo4j", "password"))
    repo = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await repo.query("MATCH (n) DETACH DELETE n")
        reachability_cache.clear()
        try:
            yield repo
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            reachability_cache.clear()
            await repo.close()


@pytest.fixture
def audit() -> _RecordingAudit:
    return _RecordingAudit()


@pytest.fixture
def servicer(graph_repo: Neo4jRepository, audit: _RecordingAudit) -> GraphServiceImpl:
    return GraphServiceImpl(repository=graph_repo, audit=audit)  # type: ignore[arg-type]


def _payload(reply: Any) -> dict[str, Any]:  # noqa: ANN401 — a DomainJsonResponse of any RPC
    return json.loads(reply.json_payload)


async def _store(servicer: GraphServiceImpl, content: str, title: str = TITLE) -> dict[str, Any]:
    """What `store_knowledge` sends: an upsert by (title, type)."""
    return _payload(await servicer.create_knowledge(CreateKnowledgeRequest(
        project_id=PID, type="note", title=title, content=content,
        author_ids=json.dumps([AUTHOR]), upsert_by_title=True,
    )))


@pytest.mark.integration
@pytest.mark.asyncio
class TestAStoreByTitle:
    async def test_a_first_store_is_a_create_with_nothing_before_it(
        self, servicer: GraphServiceImpl, audit: _RecordingAudit,
    ) -> None:
        written = await _store(servicer, FIRST)

        row = audit.last("create")
        assert row["entity_id"] == written["fqn"]
        assert row["payload_before"] is None
        assert [r["action"] for r in audit.rows] == ["create"]

    async def test_a_second_store_is_an_update_that_keeps_the_body_it_replaced(
        self, servicer: GraphServiceImpl, audit: _RecordingAudit,
    ) -> None:
        first = await _store(servicer, FIRST)
        second = await _store(servicer, SECOND)

        assert second["fqn"] == first["fqn"] and second["upserted"] is True
        row = audit.rows[-1]
        assert row["action"] == "update", "a store that wrote over an entry is logged as a create"
        assert row["entity_id"] == first["fqn"]
        assert row["actor_id"] == AUTHOR
        assert (row["payload_before"] or {}).get("content") == FIRST, "the body this store replaced is lost"
        assert row["payload_after"]["content"] == SECOND

    async def test_the_reply_carries_no_copy_of_the_replaced_body(self, servicer: GraphServiceImpl) -> None:
        """The prior state is for the audit row only: an agent's answer is not a second history."""
        await _store(servicer, FIRST)
        second = await _store(servicer, SECOND)

        assert FIRST not in json.dumps(second)


@pytest.mark.integration
@pytest.mark.asyncio
class TestTheOtherBodyRoads:
    async def test_an_update_keeps_the_body_it_replaced(
        self, servicer: GraphServiceImpl, audit: _RecordingAudit,
    ) -> None:
        fqn = (await _store(servicer, FIRST))["fqn"]

        await servicer.update_knowledge(UpdateKnowledgeRequest(
            project_id=PID, fqn=fqn, content=SECOND, author_ids=json.dumps([AUTHOR]),
        ))

        row = audit.last("update")
        assert row["payload_before"]["content"] == FIRST
        assert row["payload_after"]["content"] == SECOND

    async def test_a_merge_keeps_the_target_body_it_replaced(
        self, servicer: GraphServiceImpl, audit: _RecordingAudit,
    ) -> None:
        target = (await _store(servicer, FIRST))["fqn"]
        source = (await _store(servicer, "a second entry on the same budget", title="Dispatch budget, again"))["fqn"]

        await servicer.merge_knowledge(MergeKnowledgeRequest(
            project_id=PID, target_fqn=target, source_fqns=[source], merged_content=SECOND,
            author_ids=json.dumps([AUTHOR]),
        ))

        row = audit.last("merge")
        assert (row["payload_before"] or {}).get("content") == FIRST, "the target body a merge replaced is lost"
        assert row["payload_after"]["sources"] == [source]

    async def test_an_import_over_an_existing_entry_keeps_the_body_it_replaced(
        self, servicer: GraphServiceImpl, audit: _RecordingAudit,
    ) -> None:
        target = (await _store(servicer, FIRST))["fqn"]

        await servicer.import_knowledge(ImportKnowledgeRequest(
            project_id=PID, target_fqn=target, source_fqn="99999999-9999-9999-9999-999999999999::knowledge/note/x",
            title=TITLE, content=SECOND, entry_type="note", on_conflict="overwrite",
            exported_at="2026-12-02T00:00:00Z",
        ))

        row = audit.last("import")
        assert row["payload_after"]["was_overwritten"] is True
        assert (row["payload_before"] or {}).get("content") == FIRST, "the body an import overwrote is lost"

    async def test_an_import_of_a_new_entry_has_nothing_before_it(
        self, servicer: GraphServiceImpl, audit: _RecordingAudit,
    ) -> None:
        await servicer.import_knowledge(ImportKnowledgeRequest(
            project_id=PID, target_fqn=f"{PID}::knowledge/note/brand-new",
            source_fqn="99999999-9999-9999-9999-999999999999::knowledge/note/y",
            title="Brand new", content=SECOND, entry_type="note", exported_at="2026-12-02T00:00:00Z",
        ))

        assert audit.last("import")["payload_before"] is None


@pytest.mark.integration
@pytest.mark.asyncio
class TestTheMarkRoads:
    async def test_a_supersession_leaves_a_row(self, servicer: GraphServiceImpl, audit: _RecordingAudit) -> None:
        old = (await _store(servicer, FIRST))["fqn"]
        new = (await _store(servicer, SECOND, title="Retry budget, measured again"))["fqn"]

        await servicer.declare_supersession(DeclareSupersessionRequest(
            project_id=PID, superseded_fqn=old, superseded_by_fqn=new, reason="measured again",
            declared_at="2026-12-02T00:00:00Z",
        ))

        row = audit.last("supersede")
        assert row["entity_id"] == old
        assert row["payload_after"]["superseded_by_fqn"] == new
        assert row["payload_after"]["reason"] == "measured again"

    async def test_a_recorded_provenance_leaves_a_row(
        self, servicer: GraphServiceImpl, audit: _RecordingAudit,
    ) -> None:
        fqn = (await _store(servicer, FIRST))["fqn"]

        with patch("graph_service.knowledge_write_rpcs.repository_roots.repo_roots", AsyncMock(return_value=())):
            await servicer.record_knowledge_provenance(RecordKnowledgeProvenanceRequest(
                project_id=PID, fqn=fqn, cited_files=json.dumps(["services/dispatch.py"]),
            ))

        row = audit.last("provenance")
        assert row["entity_id"] == fqn
        assert row["payload_after"]["cited_files"] == ["services/dispatch.py"]

    async def test_a_provenance_that_recorded_nothing_leaves_no_row(
        self, servicer: GraphServiceImpl, audit: _RecordingAudit,
    ) -> None:
        fqn = (await _store(servicer, FIRST))["fqn"]

        await servicer.record_knowledge_provenance(RecordKnowledgeProvenanceRequest(
            project_id=PID, fqn=fqn, cited_files="[]",
        ))

        assert "provenance" not in [r["action"] for r in audit.rows]

    async def test_archive_and_unarchive_say_which_mark_moved(
        self, servicer: GraphServiceImpl, audit: _RecordingAudit,
    ) -> None:
        fqn = (await _store(servicer, FIRST))["fqn"]

        await servicer.archive_knowledge(ArchiveKnowledgeRequest(
            project_id=PID, fqn=fqn, caller_user_id=AUTHOR, reason="the stand moved on",
        ))
        await servicer.unarchive_knowledge(DeleteConventionRequest(project_id=PID, fqn=fqn, caller_user_id=AUTHOR))

        archived, unarchived = audit.last("archive"), audit.last("unarchive")
        assert (archived["payload_before"], archived["payload_after"]["archived"]) == ({"archived": False}, True)
        assert archived["payload_after"]["reason"] == "the stand moved on"
        assert (unarchived["payload_before"], unarchived["payload_after"]) == ({"archived": True}, {"archived": False})

    async def test_a_restore_says_the_entry_was_deleted(
        self, servicer: GraphServiceImpl, audit: _RecordingAudit,
    ) -> None:
        fqn = (await _store(servicer, FIRST))["fqn"]
        await servicer.delete_knowledge(DeleteConventionRequest(project_id=PID, fqn=fqn, caller_user_id=AUTHOR))

        await servicer.restore_knowledge(DeleteConventionRequest(project_id=PID, fqn=fqn, caller_user_id=AUTHOR))

        deleted, restored = audit.last("delete"), audit.last("restore")
        assert deleted["payload_before"]["content"] == FIRST
        assert (restored["payload_before"], restored["payload_after"]["deleted"]) == ({"deleted": True}, False)

    async def test_an_approval_says_the_entry_was_a_draft(
        self, servicer: GraphServiceImpl, audit: _RecordingAudit,
    ) -> None:
        draft = _payload(await servicer.create_knowledge(CreateKnowledgeRequest(
            project_id=PID, type="note", title="A draft", content=FIRST,
            author_ids=json.dumps([AUTHOR]), is_draft="true", draft_owner_id=AUTHOR,
        )))

        await servicer.approve_knowledge(ProjectEntityRequest(
            project_id=PID, fqn=draft["fqn"], caller_user_id=AUTHOR,
        ))

        row = audit.last("approve")
        assert (row["payload_before"], row["payload_after"]["draft"]) == ({"draft": True}, False)
