"""A project copied through CopyProjectDataBatch holds what its source holds, on a real Neo4j (2026-10-28).

The benchmark's exact copy of a frozen project is made by `graph_service.domain.project_copy` and judged by
the digest read off both projects. The unit tests hold the module's logic against recorded rows; what only
a real database can answer is held here: that a date read back and written again is the same date, that a
list stays a list, that labels and relationship types passed as parameters land, that a node the target
already held (a default convention seeded before the copy reached it) ends with the source's values — and
that the digest, the instrument the copy is judged by, goes red when one value differs.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import AsyncGenerator
from typing import Any
from unittest.mock import patch

import pytest
import pytest_asyncio
from ai_council_proto.ai_council.graph.v1 import (
    CopyPhase,
    CopyProjectDataBatchRequest,
    DigestProjectDataBatchRequest,
)
from graph_service.repository import Neo4jRepository
from graph_service.servicer import GraphServiceImpl
from grpclib import GRPCError
from grpclib.const import Status
from neo4j import AsyncGraphDatabase
from testcontainers.community.neo4j import Neo4jContainer

pytestmark = pytest.mark.integration

SRC = "11111111-1111-4111-8111-111111111111"
DST = "22222222-2222-4222-8222-222222222222"
SRC_REPO = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
DST_REPO = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
#: Two nodes a page: every phase of the copy and of the digest crosses several pages.
PAGE = 2

_SEED = """
CREATE (f:Entity:File:BaseEntity {fqn: $p + '::file/svc/A.java', project_id: $p, path: 'svc/A.java',
        updated_at: datetime('2026-10-28T06:48:01.123456789Z'), loc: 120, ratio: 0.25})
CREATE (c:Entity:Class:BaseEntity {fqn: $p + '::java_class/a.A', project_id: $p, name: 'A',
        updated_at: datetime('2026-10-27T10:00:00+03:00'), entity_fqn: $p + '::java_class/a.A'})
CREATE (b:Entity:Branch:BaseEntity {fqn: $p + '::branch/' + $repo + '/main', project_id: $p, repo_id: $repo,
        name: 'main'})
CREATE (k:Entity:KnowledgeEntry:BaseEntity {fqn: $p + '::knowledge/note/n1', project_id: $p,
        content: 'see project ' + $p, validation_state: 'verified',
        updated_at: datetime('2026-10-20T08:00:00Z')})
CREATE (d:Entity:Convention:BaseEntity {fqn: $p + '::convention/no-print', project_id: $p, name: 'No print',
        deleted: 'true', seeded_default: 'true'})
CREATE (:Entity:TSPackage:BaseEntity {fqn: $p + '::ts_package/' + replace($p, '-', '_'), project_id: $p,
        qualified_name: replace($p, '-', '_'), metadata_json: '{"package_name": "' + replace($p, '-', '_') + '"}'})
CREATE (f)-[:DEFINES {written_by: 'analysis'}]->(c)
CREATE (c)-[:CALLS {count: 2}]->(c)
CREATE (k)-[:DOCUMENTS {patterns: ['svc/*.java', $p + '::java_class/a.A'],
        bound_at: datetime('2026-10-21T00:00:00Z')}]->(c)
CREATE (k)-[:TOUCHED {recorded_at: datetime('2026-10-22T12:30:00Z')}]->(f)
CREATE (d)-[:APPLIES_TO]->(f)
"""

#: What the conventions reconciler would have written into a fresh project before the copy reached it.
_SEEDED_DEFAULT = """
CREATE (:Entity:Convention:BaseEntity {fqn: $p + '::convention/no-print', project_id: $p, name: 'No print',
        deleted: 'false', seeded_default: 'true', created_at: datetime()})
"""


@pytest_asyncio.fixture
async def repo(neo4j_container: Neo4jContainer) -> AsyncGenerator[Neo4jRepository, None]:
    driver = AsyncGraphDatabase.driver(neo4j_container.get_connection_url(), auth=("neo4j", "password"))
    repository = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await repository.query("MATCH (n) DETACH DELETE n")
        try:
            await repository.query(_SEED, p=SRC, repo=SRC_REPO)
            await repository.query(_SEEDED_DEFAULT, p=DST)
            yield repository
        finally:
            await repository.query("MATCH (n) DETACH DELETE n")
            await repository.close()


async def _copy(servicer: GraphServiceImpl) -> dict[str, int]:
    moved: dict[str, int] = {}
    for phase, name in ((CopyPhase.NODES, "nodes"), (CopyPhase.EDGES, "edges")):
        after, total = "", 0
        while True:
            reply = await servicer.copy_project_data_batch(CopyProjectDataBatchRequest(
                source_project_id=SRC, target_project_id=DST, phase=phase, after_fqn=after,
                batch_size=PAGE, rewrites={SRC_REPO: DST_REPO},
            ))
            assert reply.written_count == reply.read_count
            total += reply.written_count
            after = reply.next_after_fqn
            if reply.done:
                break
        moved[name] = total
    return moved


async def _digest(servicer: GraphServiceImpl, pid: str, repo_id: str) -> tuple[int, Counter[str], Counter[str]]:
    total, labels, types, _ = await _digest_traced(servicer, pid, repo_id)
    return total, labels, types


async def _digest_traced(servicer: GraphServiceImpl, pid: str, repo_id: str, traces: tuple[str, ...] = (),
                         ) -> tuple[int, Counter[str], Counter[str], int]:
    total, labels, types, traced, after = 0, Counter[str](), Counter[str](), 0, ""
    while True:
        page = await servicer.digest_project_data_batch(DigestProjectDataBatchRequest(
            project_id=pid, after_fqn=after, batch_size=PAGE, placeholders={pid: "<project>", repo_id: "<repo>"},
            traces=list(traces),
        ))
        total = (total + int(page.digest_sum, 16)) % (1 << 256)
        traced += page.traced_count
        labels.update(page.nodes_by_label)
        types.update(page.edges_by_type)
        after = page.next_after_fqn
        if page.done:
            return total, labels, types, traced


async def test_the_copy_holds_what_the_source_holds_value_for_value(repo: Neo4jRepository) -> None:
    servicer = GraphServiceImpl(repository=repo)
    assert await _copy(servicer) == {"nodes": 6, "edges": 5}

    source = await _digest(servicer, SRC, SRC_REPO)
    copy = await _digest(servicer, DST, DST_REPO)
    assert copy[1] == source[1] and copy[2] == source[2], "the same labels and relationship types, counted"
    assert copy[0] == source[0], "the same rows, value for value, up to the two ids"

    rows = await repo.query(
        "MATCH (k:KnowledgeEntry {project_id: $p})-[d:DOCUMENTS]->() "
        "RETURN valueType(k.updated_at) AS when, valueType(d.patterns) AS patterns, d.patterns AS values, "
        "k.content AS content",
        p=DST,
    )
    assert rows == [{"when": "ZONED DATETIME NOT NULL", "patterns": "LIST<STRING NOT NULL> NOT NULL",
                     "values": ["svc/*.java", f"{DST}::java_class/a.A"], "content": f"see project {DST}"}]
    seeded = await repo.query(
        "MATCH (c:Convention {project_id: $p}) RETURN c.deleted AS deleted, c.created_at IS NULL AS no_stamp", p=DST,
    )
    assert seeded == [{"deleted": "true", "no_stamp": True}], "the default seeded first ends as the source's"


async def test_no_spelling_of_a_source_id_is_left_in_the_copy(repo: Neo4jRepository) -> None:
    """The TypeScript package named after the clone root carries the id with "_" for "-" (keycloak-bench,
    2026-10-28). The trace search is the control that shares no rule with the copy: it sees the source's
    own ids in the source, and none of them in the copy."""
    servicer = GraphServiceImpl(repository=repo)
    await _copy(servicer)
    underscored = DST.replace("-", "_")
    rows = await repo.query("MATCH (t:TSPackage {project_id: $p}) RETURN t.fqn AS fqn, t.qualified_name AS name, "
                            "t.metadata_json AS meta", p=DST)
    assert rows == [{"fqn": f"{DST}::ts_package/{underscored}", "name": underscored,
                     "meta": f'{{"package_name": "{underscored}"}}'}]
    traces = (SRC[:8], SRC_REPO[:8])
    assert (await _digest_traced(servicer, SRC, SRC_REPO, traces))[3] > 0, "the search sees the ids where they are"
    assert (await _digest_traced(servicer, DST, DST_REPO, traces))[3] == 0


async def test_the_digest_goes_red_on_one_changed_value(repo: Neo4jRepository) -> None:
    """The control the copy is judged by: equal digests mean something only if a difference shows."""
    servicer = GraphServiceImpl(repository=repo)
    await _copy(servicer)
    await repo.query(
        "MATCH (f:File {project_id: $p}) SET f.updated_at = datetime('2026-10-28T06:48:01.123456788Z')", p=DST,
    )
    assert (await _digest(servicer, DST, DST_REPO))[0] != (await _digest(servicer, SRC, SRC_REPO))[0]


async def _refusal(servicer: GraphServiceImpl, phase: CopyPhase) -> Any:  # noqa: ANN401
    with pytest.raises(GRPCError) as caught:
        await servicer.copy_project_data_batch(CopyProjectDataBatchRequest(
            source_project_id=SRC, target_project_id=DST, phase=phase, batch_size=PAGE,
        ))
    return caught.value


async def test_a_source_with_an_overlay_is_refused(repo: Neo4jRepository) -> None:
    await repo.query("CREATE (:Entity:File {fqn: $p + '::overlay/x::file/a', project_id: $p + '::overlay/x'})", p=SRC)
    refusal = await _refusal(GraphServiceImpl(repository=repo), CopyPhase.NODES)
    assert refusal.status == Status.FAILED_PRECONDITION and "overlays" in refusal.message


async def test_an_edge_into_another_project_is_refused(repo: Neo4jRepository) -> None:
    await repo.query(
        "MATCH (c:Class {project_id: $p}) CREATE (c)-[:USES]->(:Entity:Class {fqn: 'other::c', project_id: 'other'})",
        p=SRC,
    )
    servicer = GraphServiceImpl(repository=repo)
    after = ""
    while not (reply := await servicer.copy_project_data_batch(CopyProjectDataBatchRequest(
        source_project_id=SRC, target_project_id=DST, phase=CopyPhase.NODES, after_fqn=after, batch_size=PAGE,
    ))).done:
        after = reply.next_after_fqn
    with pytest.raises(GRPCError) as caught:
        after = ""
        while not (reply := await servicer.copy_project_data_batch(CopyProjectDataBatchRequest(
            source_project_id=SRC, target_project_id=DST, phase=CopyPhase.EDGES, after_fqn=after, batch_size=PAGE,
        ))).done:
            after = reply.next_after_fqn
    assert caught.value.status == Status.FAILED_PRECONDITION and "leaves project" in str(caught.value.message)


async def test_a_phase_left_unnamed_is_not_run(repo: Neo4jRepository) -> None:
    refusal = await _refusal(GraphServiceImpl(repository=repo), CopyPhase.UNSPECIFIED)
    assert refusal.status == Status.INVALID_ARGUMENT


#: Two versions of one dependency — the old one closed at the moment the analysis of an accepted result changed
#: it, the new one open from then (`edge_versioning`) — and two edges alike in every value. A copy of a copy that
#: took accepted results holds both shapes (R0, 2026-11-05: 61 versions beyond one an edge, over 47 pairs).
_PARALLEL = """
MATCH (f:File {project_id: $p}), (c:Class {project_id: $p})
CREATE (f)-[:VERSIONED_EDGE {kind: 'DEPENDS_ON', weight: '1', valid_from: '2026-10-23T15:08:49Z',
        valid_until: '2026-11-05T15:42:14Z'}]->(c)
CREATE (f)-[:VERSIONED_EDGE {kind: 'DEPENDS_ON', weight: '2', valid_from: '2026-11-05T15:42:14Z'}]->(c)
CREATE (c)-[:REFERENCES {line: 7}]->(f)
CREATE (c)-[:REFERENCES {line: 7}]->(f)
"""


async def test_parallel_edges_reach_the_copy_each_with_its_own_values(repo: Neo4jRepository) -> None:
    await repo.query(_PARALLEL, p=SRC)
    servicer = GraphServiceImpl(repository=repo)

    assert await _copy(servicer) == {"nodes": 6, "edges": 9}

    source, copy = await _digest(servicer, SRC, SRC_REPO), await _digest(servicer, DST, DST_REPO)
    assert copy[2]["VERSIONED_EDGE"] == 2 and copy[2]["REFERENCES"] == 2, "each version and each twin, as held"
    assert copy[0] == source[0], "and each with its own values"


async def test_an_edge_phase_written_twice_holds_each_edge_once(repo: Neo4jRepository) -> None:
    """A batch whose answer was lost after the commit is written again (`resume`): it adds nothing."""
    await repo.query(_PARALLEL, p=SRC)
    servicer = GraphServiceImpl(repository=repo)
    await _copy(servicer)

    await _copy(servicer)

    source, copy = await _digest(servicer, SRC, SRC_REPO), await _digest(servicer, DST, DST_REPO)
    assert copy[2] == source[2] and copy[0] == source[0]


async def test_a_target_holding_an_edge_beyond_the_source_is_refused(repo: Neo4jRepository) -> None:
    await repo.query(_PARALLEL, p=SRC)
    servicer = GraphServiceImpl(repository=repo)
    await _copy(servicer)
    await repo.query("MATCH (c:Class {project_id: $p}), (f:File {project_id: $p}) "
                     "CREATE (c)-[:REFERENCES {line: 7}]->(f)", p=DST)

    with pytest.raises(GRPCError) as caught:
        await _copy(servicer)

    assert caught.value.status == Status.FAILED_PRECONDITION and "beyond the source" in str(caught.value.message)
