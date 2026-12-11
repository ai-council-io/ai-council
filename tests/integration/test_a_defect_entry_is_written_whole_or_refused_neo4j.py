"""A write leaving a ``defect`` entry without one status, severity and component tag, or with a status in its title,
is refused (ADR-234, decisions 8 and 4).

Through the real servicer on a real Neo4j, on every road that sets an entry's tags: a create, a store
by title (the upsert `store_knowledge` sends), an update, a merge. The check reads the tags the entry
will carry AFTER the write — the ones the call sends, or the stored ones when it sends none — which is
Cypher and stored state, so a double would answer whatever its author believed. A refused write leaves
nothing behind: no new node, a found entry not revived, a merge's sources not retired.

Import is deliberately not checked (the gate `test_every_write_that_sets_tags_asks_the_defect_check`
says why); its behaviour is pinned here so the exemption is a decision, not an accident.
"""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator
from typing import Any
from unittest.mock import patch

import pytest
import pytest_asyncio
from ai_council_proto.ai_council.graph.v1 import (
    CreateKnowledgeRequest,
    ImportKnowledgeRequest,
    MergeKnowledgeRequest,
    UpdateKnowledgeRequest,
)
from graph_service.domain import reachability_cache
from graph_service.repository import Neo4jRepository
from graph_service.servicer import GraphServiceImpl
from grpclib import GRPCError
from grpclib.const import Status
from neo4j import AsyncGraphDatabase
from testcontainers.community.neo4j import Neo4jContainer

PID = "22222222-2222-2222-2222-222222222222"
AUTHOR = "aaaaaaaa-0000-0000-0000-000000000002"
WHOLE = ["defect", "defect-status-open", "defect-severity-minor", "defect-component-graph-service"]
NO_STATUS = ["defect", "defect-severity-minor", "defect-component-graph-service"]


class _Audit:
    async def emit(self, **row: Any) -> None:  # noqa: ANN401 — the emitter's keyword surface
        """Nothing to keep: this file judges the write, not its row."""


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
def servicer(graph_repo: Neo4jRepository) -> GraphServiceImpl:
    return GraphServiceImpl(repository=graph_repo, audit=_Audit())  # type: ignore[arg-type]


async def _create(
    servicer: GraphServiceImpl, title: str, tags: list[str] | None, *, upsert: bool = False,
) -> dict[str, Any]:
    reply = await servicer.create_knowledge(CreateKnowledgeRequest(
        project_id=PID, type="note", title=title, content=f"symptom of {title}",
        tags=json.dumps(tags) if tags is not None else "", author_ids=json.dumps([AUTHOR]),
        upsert_by_title=upsert,
    ))
    return json.loads(reply.json_payload)


async def _plant_old_defect(servicer: GraphServiceImpl, repo: Neo4jRepository, title: str) -> str:
    """An entry written before the register: tagged ``defect`` with its status only in the title.

    Written without ``defect`` and given the tag by hand, as the check now refuses the old shape.
    """
    fqn = (await _create(servicer, title, ["graph-service"]))["fqn"]
    await repo.query(
        "MATCH (k:KnowledgeEntry {fqn: $fqn}) SET k.tags = $tags", fqn=fqn, tags=json.dumps(["defect", "fixed"]),
    )
    return fqn


async def _titled(repo: Neo4jRepository, title: str) -> list[dict[str, Any]]:
    return await repo.query(
        "MATCH (k:KnowledgeEntry {project_id: $pid, title: $title}) "
        "RETURN k.fqn AS fqn, k.deleted_at AS deleted_at, k.tags AS tags",
        pid=PID, title=title,
    )


async def _refused(call: Any) -> GRPCError:  # noqa: ANN401 — an awaitable RPC call
    with pytest.raises(GRPCError) as caught:
        await call
    assert caught.value.status is Status.INVALID_ARGUMENT, caught.value
    return caught.value


@pytest.mark.integration
@pytest.mark.asyncio
class TestACreate:
    async def test_a_defect_without_a_status_is_refused_and_nothing_is_written(
        self, servicer: GraphServiceImpl, graph_repo: Neo4jRepository,
    ) -> None:
        error = await _refused(_create(servicer, "Defect: no status — graph-service", NO_STATUS))

        assert "no status tag" in str(error.message)
        assert "defect-status-open" in str(error.message), "the refusal names the tags to choose from"
        assert await _titled(graph_repo, "Defect: no status — graph-service") == []

    async def test_a_defect_with_two_statuses_is_refused(self, servicer: GraphServiceImpl) -> None:
        two = [*WHOLE, "defect-status-fixed"]
        error = await _refused(_create(servicer, "Defect: two statuses — graph-service", two))

        assert "2 status tags" in str(error.message)

    async def test_a_defect_with_a_status_of_the_old_vocabulary_is_refused(
        self, servicer: GraphServiceImpl, graph_repo: Neo4jRepository,
    ) -> None:
        title = "Defect: open and wont-fix at once — graph-service"
        error = await _refused(_create(servicer, title, [*WHOLE, "wont-fix-no-reader"]))

        assert "wont-fix-no-reader says a status outside the register's vocabulary" in str(error.message)
        assert await _titled(graph_repo, title) == []

    async def test_a_defect_that_is_also_a_program_item_keeps_its_program_status(
        self, servicer: GraphServiceImpl,
    ) -> None:
        written = await _create(servicer, "KC-0.8 · a program item that is a defect", [*WHOLE, "status-withdrawn"])

        assert "status-withdrawn" in written["tags"]

    async def test_a_defect_that_is_a_program_item_in_progress_keeps_the_title_its_program_gives_it(
        self, servicer: GraphServiceImpl,
    ) -> None:
        """ADR-236, RM-2.4: the title rule is the programs' until RM-6 moves their statuses into tags, and an item
        taken into work is a program item as much as an open one."""
        title = "KC-0.9 · a program item that is a defect [в работе]"
        written = await _create(servicer, title, [*WHOLE, "status-in-progress"])

        assert "status-in-progress" in written["tags"]

    async def test_a_whole_defect_is_written(self, servicer: GraphServiceImpl) -> None:
        written = await _create(servicer, "Defect: whole — graph-service", WHOLE)

        assert sorted(written["tags"]) == sorted(WHOLE)

    async def test_an_entry_without_defect_is_not_judged(self, servicer: GraphServiceImpl) -> None:
        written = await _create(servicer, "Incident: four defects at once", ["incident", "defect-status-open"])

        assert written["fqn"]


@pytest.mark.integration
@pytest.mark.asyncio
class TestAStoreByTitle:
    async def test_a_store_over_a_whole_defect_that_drops_its_status_is_refused(
        self, servicer: GraphServiceImpl, graph_repo: Neo4jRepository,
    ) -> None:
        title = "Defect: stored twice — graph-service"
        await _create(servicer, title, WHOLE, upsert=True)

        await _refused(_create(servicer, title, NO_STATUS, upsert=True))

        rows = await _titled(graph_repo, title)
        assert len(rows) == 1 and "defect-status-open" in rows[0]["tags"], "the refused store changed the entry"

    async def test_a_store_without_tags_over_a_deleted_old_defect_does_not_revive_it(
        self, servicer: GraphServiceImpl, graph_repo: Neo4jRepository,
    ) -> None:
        """The stored tags decide when the call sends none — and the refusal comes before the revival."""
        title = "Defect: old and deleted — graph-service"
        fqn = await _plant_old_defect(servicer, graph_repo, title)
        await graph_repo.query(
            "MATCH (k:KnowledgeEntry {fqn: $fqn}) SET k.deleted_at = '2026-12-01T00:00:00Z'", fqn=fqn,
        )

        await _refused(_create(servicer, title, None, upsert=True))

        rows = await _titled(graph_repo, title)
        assert [r["fqn"] for r in rows] == [fqn]
        assert rows[0]["deleted_at"] == "2026-12-01T00:00:00Z", "a refused store revived the entry it then refused"


@pytest.mark.integration
@pytest.mark.asyncio
class TestAnUpdate:
    async def test_the_first_edit_of_an_old_defect_asks_for_its_tags(
        self, servicer: GraphServiceImpl, graph_repo: Neo4jRepository,
    ) -> None:
        fqn = await _plant_old_defect(servicer, graph_repo, "Defect: edited old — graph-service")

        error = await _refused(servicer.update_knowledge(UpdateKnowledgeRequest(
            project_id=PID, fqn=fqn, content="a body edit that sends no tags", author_ids=json.dumps([AUTHOR]),
        )))

        assert "no status tag" in str(error.message) and "no severity tag" in str(error.message)
        assert fqn in str(error.message)

    async def test_an_edit_that_brings_the_tags_passes(
        self, servicer: GraphServiceImpl, graph_repo: Neo4jRepository,
    ) -> None:
        fqn = await _plant_old_defect(servicer, graph_repo, "Defect: brought in order — graph-service")

        reply = await servicer.update_knowledge(UpdateKnowledgeRequest(
            project_id=PID, fqn=fqn, tags=json.dumps(WHOLE), author_ids=json.dumps([AUTHOR]),
        ))

        assert sorted(json.loads(reply.json_payload)["tags"]) == sorted(WHOLE)

    async def test_an_edit_that_adds_a_status_of_the_old_vocabulary_is_refused(
        self, servicer: GraphServiceImpl, graph_repo: Neo4jRepository,
    ) -> None:
        title = "Defect: tagged fixed-defect later — graph-service"
        fqn = (await _create(servicer, title, WHOLE))["fqn"]

        await _refused(servicer.update_knowledge(UpdateKnowledgeRequest(
            project_id=PID, fqn=fqn, tags=json.dumps([*WHOLE, "fixed-defect"]), author_ids=json.dumps([AUTHOR]),
        )))

        assert "fixed-defect" not in (await _titled(graph_repo, title))[0]["tags"], "the refused edit changed the tags"

    async def test_an_edit_of_a_whole_defect_that_sends_no_tags_passes(
        self, servicer: GraphServiceImpl,
    ) -> None:
        fqn = (await _create(servicer, "Defect: body edited — graph-service", WHOLE))["fqn"]

        reply = await servicer.update_knowledge(UpdateKnowledgeRequest(
            project_id=PID, fqn=fqn, content="the body, edited", author_ids=json.dumps([AUTHOR]),
        ))

        assert json.loads(reply.json_payload)["fqn"] == fqn


@pytest.mark.integration
@pytest.mark.asyncio
class TestAMerge:
    async def test_merging_two_defects_of_different_status_is_refused_and_retires_nothing(
        self, servicer: GraphServiceImpl, graph_repo: Neo4jRepository,
    ) -> None:
        target = (await _create(servicer, "Defect: merge target — graph-service", WHOLE))["fqn"]
        fixed = ["defect", "defect-status-fixed", "defect-severity-minor", "defect-component-graph-service"]
        source = (await _create(servicer, "Defect: merge source — graph-service", fixed))["fqn"]

        error = await _refused(servicer.merge_knowledge(MergeKnowledgeRequest(
            project_id=PID, target_fqn=target, source_fqns=[source], merged_content="both, merged",
            author_ids=json.dumps([AUTHOR]),
        )))

        assert "2 status tags" in str(error.message)
        assert (await _titled(graph_repo, "Defect: merge source — graph-service"))[0]["deleted_at"] is None

    async def test_a_merge_that_names_one_status_passes(self, servicer: GraphServiceImpl) -> None:
        target = (await _create(servicer, "Defect: merge target 2 — graph-service", WHOLE))["fqn"]
        source = (await _create(servicer, "Defect: merge source 2 — graph-service", WHOLE))["fqn"]

        reply = await servicer.merge_knowledge(MergeKnowledgeRequest(
            project_id=PID, target_fqn=target, source_fqns=[source], merged_content="both, merged",
            merged_tags=json.dumps(WHOLE), author_ids=json.dumps([AUTHOR]),
        ))

        assert json.loads(reply.json_payload)["merged_tags"] == WHOLE


STATUS_TITLE = "Defect: the export drops a field [fixed 2026-12-04] — graph-service"
SYMPTOM_TITLE = "Defect: a fixed-width column is cut, and it is not fixed in name only — graph-service"


async def _title_of(repo: Neo4jRepository, fqn: str) -> str:
    rows = await repo.query("MATCH (k:KnowledgeEntry {fqn: $fqn}) RETURN k.title AS title", fqn=fqn)
    return str(rows[0]["title"])


@pytest.mark.integration
@pytest.mark.asyncio
class TestATitle:
    """ADR-234, decision 4: the title names the symptom, never the status — judged when the write makes the entry
    a defect or changes its title, so a status change never trips over an old title.
    """

    async def test_a_new_defect_with_a_status_in_its_title_is_refused_and_nothing_is_written(
        self, servicer: GraphServiceImpl, graph_repo: Neo4jRepository,
    ) -> None:
        error = await _refused(_create(servicer, STATUS_TITLE, WHOLE))

        assert "the title says a status ([fixed 2026-12-04])" in str(error.message)
        assert await _titled(graph_repo, STATUS_TITLE) == []

    async def test_the_same_title_on_an_entry_that_is_no_defect_is_written(self, servicer: GraphServiceImpl) -> None:
        assert (await _create(servicer, STATUS_TITLE, ["note", "graph-service"]))["fqn"]

    async def test_a_symptom_that_says_fixed_is_written(self, servicer: GraphServiceImpl) -> None:
        assert (await _create(servicer, SYMPTOM_TITLE, WHOLE))["fqn"]

    async def test_a_store_that_makes_an_entry_with_a_status_title_a_defect_is_refused(
        self, servicer: GraphServiceImpl, graph_repo: Neo4jRepository,
    ) -> None:
        fqn = (await _create(servicer, STATUS_TITLE, ["note"], upsert=True))["fqn"]

        await _refused(_create(servicer, STATUS_TITLE, WHOLE, upsert=True))

        assert (await _titled(graph_repo, STATUS_TITLE))[0]["tags"] == json.dumps(["note"]), fqn

    async def test_an_edit_that_writes_a_status_into_a_defect_s_title_is_refused(
        self, servicer: GraphServiceImpl, graph_repo: Neo4jRepository,
    ) -> None:
        fqn = (await _create(servicer, "Defect: the export drops a field — graph-service", WHOLE))["fqn"]

        await _refused(servicer.update_knowledge(UpdateKnowledgeRequest(
            project_id=PID, fqn=fqn, title=STATUS_TITLE, author_ids=json.dumps([AUTHOR]),
        )))

        assert await _title_of(graph_repo, fqn) == "Defect: the export drops a field — graph-service"

    async def test_an_edit_that_makes_an_entry_with_a_status_title_a_defect_is_refused(
        self, servicer: GraphServiceImpl,
    ) -> None:
        fqn = (await _create(servicer, STATUS_TITLE, ["note"]))["fqn"]

        await _refused(servicer.update_knowledge(UpdateKnowledgeRequest(
            project_id=PID, fqn=fqn, tags=json.dumps(WHOLE), author_ids=json.dumps([AUTHOR]),
        )))

    async def test_a_status_change_of_an_old_defect_does_not_trip_over_its_title(
        self, servicer: GraphServiceImpl, graph_repo: Neo4jRepository,
    ) -> None:
        fqn = await _plant_old_defect(servicer, graph_repo, STATUS_TITLE)
        await graph_repo.query(
            "MATCH (k:KnowledgeEntry {fqn: $fqn}) SET k.tags = $tags", fqn=fqn, tags=json.dumps(WHOLE),
        )
        fixed = ["defect", "defect-status-fixed", "defect-severity-minor", "defect-component-graph-service"]

        reply = await servicer.update_knowledge(UpdateKnowledgeRequest(
            project_id=PID, fqn=fqn, tags=json.dumps(fixed), author_ids=json.dumps([AUTHOR]),
        ))

        assert sorted(json.loads(reply.json_payload)["tags"]) == sorted(fixed)

    async def test_a_merge_that_titles_the_defect_with_a_status_is_refused_and_retires_nothing(
        self, servicer: GraphServiceImpl, graph_repo: Neo4jRepository,
    ) -> None:
        target = (await _create(servicer, "Defect: merge target 3 — graph-service", WHOLE))["fqn"]
        source = (await _create(servicer, "Defect: merge source 3 — graph-service", WHOLE))["fqn"]

        error = await _refused(servicer.merge_knowledge(MergeKnowledgeRequest(
            project_id=PID, target_fqn=target, source_fqns=[source], merged_content="both, merged",
            merged_title=STATUS_TITLE, merged_tags=json.dumps(WHOLE), author_ids=json.dumps([AUTHOR]),
        )))

        assert "the title says a status" in str(error.message)
        assert (await _titled(graph_repo, "Defect: merge source 3 — graph-service"))[0]["deleted_at"] is None


@pytest.mark.integration
@pytest.mark.asyncio
class TestAnImport:
    async def test_an_old_defect_is_imported_as_it_stood(
        self, servicer: GraphServiceImpl, graph_repo: Neo4jRepository,
    ) -> None:
        await servicer.import_knowledge(ImportKnowledgeRequest(
            project_id=PID, target_fqn=f"{PID}::knowledge/note/imported-old-defect",
            source_fqn="99999999-9999-9999-9999-999999999999::knowledge/note/old",
            title="Defect: imported old", content="as the source had it", entry_type="note",
            tags=json.dumps(["defect", "fixed"]), exported_at="2026-12-04T00:00:00Z",
        ))

        assert len(await _titled(graph_repo, "Defect: imported old")) == 1
