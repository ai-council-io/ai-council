"""What `RETIRE_SUPERSEDED_FINDINGS` removes, decided by a real Neo4j.

The unit half (`tests/unit/test_review_service/test_a_new_verdict_retires_the_
findings_of_the_old_one.py`) pins what the run stamps and what the writer SENDS.
Whether the Cypher then removes the right nodes is a claim only a database can
refuse: a fake graph answers whatever its author believed the query does.

The graph below is the state the defect LEFT BEHIND, not a fresh one — findings of
an old verdict beside a new one, findings written before verdicts were recorded —
because a clean graph holds nothing to retire and every version of the query would
pass on it.

The query goes through graph-service's own handler, so its parameters are decoded, its
access mode enforced and its reply written exactly as graph-service does it: the wire is
`map<string, string>` on the way in, and the lists arrive as JSON text that only graph-service
turns back into lists.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import TypedDict
from unittest.mock import patch

import pytest_asyncio
from ai_council_proto.ai_council.graph.v1 import (
    BatchUpsertRequest,
    BatchUpsertResponse,
    QueryRequest,
    QueryResponse,
)
from ai_council_shared.graph_batch import decode_rows
from ai_council_shared.overlays import branch_overlay_id
from graph_service.repository import Neo4jRepository
from graph_service.servicer import GraphServiceImpl
from neo4j import AsyncGraphDatabase
from review_service.domain.persist import OverlayNode
from review_service.domain.run import FindingRetirement
from review_service.graph_writer import GraphReviewStateWriter
from testcontainers.community.neo4j import Neo4jContainer

PID = "11111111-1111-1111-1111-111111111111"


class _Line(TypedDict):
    """The line's address, TYPED: a `dict[str, str]` unpacked with `**` type-checks
    against EVERY keyword parameter of the callee, so the day `store` grew `retire`
    this dict claimed a string could land there."""

    project_id: str
    repo_id: str
    branch: str


_LINE: _Line = {"project_id": PID, "repo_id": "repo-1", "branch": "feat/x"}
SCOPE = branch_overlay_id(PID, "repo-1", "feat/x")
_A, _B = "pkg/a.py", "pkg/b.py"


@pytest_asyncio.fixture
async def graph_repo(
    neo4j_container: Neo4jContainer,
) -> AsyncGenerator[Neo4jRepository, None]:
    uri = neo4j_container.get_connection_url()
    driver = AsyncGraphDatabase.driver(uri, auth=("neo4j", "password"))
    repo = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        await repo.query("MATCH (n) DETACH DELETE n")
        try:
            yield repo
        finally:
            await repo.query("MATCH (n) DETACH DELETE n")
            await repo.close()


class _Stub:
    """graph-service's two RPCs over a REAL repository, parameters parsed its way."""

    def __init__(self, repo: Neo4jRepository) -> None:
        self._repo = repo

    async def batch_upsert(self, request: BatchUpsertRequest) -> BatchUpsertResponse:
        return BatchUpsertResponse(upserted_nodes=len(decode_rows(request.rows)[0]), created_edges=0)

    async def query(self, request: QueryRequest) -> QueryResponse:
        assert request.write, "retiring deletes; a read-mode query would be refused"
        return await GraphServiceImpl(repository=self._repo).query(request)


async def _unit(repo: Neo4jRepository, path: str, fingerprint: str, *, incarnation: str = "1") -> None:
    await repo.query(
        "CREATE (:ReviewUnitResult {project_id: $scope, path: $path, "
        "fingerprint: $fp, incarnation: $inc, fqn: $fqn})",
        scope=SCOPE, path=path, fp=fingerprint, inc=incarnation,
        fqn=f"{SCOPE}::review/unit/{incarnation}-{path}",
    )


async def _finding(
    repo: Neo4jRepository, name: str, *, scope: str = SCOPE,
    source_kind: str = "model", **props: str,
) -> None:
    # Born with :Entity, as every node the writer stores is (0 without it on the stand, 2026-10-24):
    # the retirement finds a line's findings through `Entity(project_id, fqn)`.
    await repo.query(
        "CREATE (f:Finding:Entity {fqn: $fqn, project_id: $scope, source_kind: $kind, "
        "judgement: $name}) SET f += $props",
        fqn=f"{scope}::finding/model/c-{name}", scope=scope, kind=source_kind,
        name=name, props=props,
    )


async def _surviving(repo: Neo4jRepository) -> set[str]:
    rows = await repo.query("MATCH (f:Finding) RETURN f.judgement AS name")
    return {row["name"] for row in rows}


async def test_only_what_no_current_verdict_stands_behind_is_retired(
    graph_repo: Neo4jRepository,
) -> None:
    # The line's CURRENT verdicts: a.py was judged again (A2), b.py kept B1.
    await _unit(graph_repo, _A, "A2")
    await _unit(graph_repo, _B, "B1")
    # A unit node of a PREVIOUS incarnation of the name: its verdict is no
    # verdict of this line any more.
    await _unit(graph_repo, _A, "A0", incarnation="0")

    await _finding(graph_repo, "placed-old-verdict", review_verdicts="A1", file_path=_A)
    await _finding(graph_repo, "placed-current-verdict", review_verdicts="A2", file_path=_A)
    await _finding(graph_repo, "unplaced-one-verdict-current", review_verdicts="A1\nB1")
    await _finding(graph_repo, "unplaced-all-verdicts-old", review_verdicts="A1\nB0")
    await _finding(graph_repo, "other-incarnation-verdict", review_verdicts="A0", file_path=_A)
    await _finding(graph_repo, "kept-by-this-run", review_verdicts="A9", file_path=_A)
    # ADR-170: a unit judged again under UNCHANGED inputs keeps its verdict id, so a finding
    # this run did not raise again still reads as stood behind. Every unit it speaks for was
    # judged by THIS run, and this run's word does not include it: superseded.
    await _finding(graph_repo, "rejudged-same-verdict-not-raised",
                   review_verdicts="A2", file_path=_A, review_units=_A)
    # The control: one of its two units was judged again, the other still stands behind it.
    await _finding(graph_repo, "two-units-one-rejudged",
                   review_verdicts="A2\nB1", review_units=f"{_A}\n{_B}")
    # Written before verdicts were recorded.
    await _finding(graph_repo, "legacy-in-rejudged-unit", file_path=_A)
    await _finding(graph_repo, "legacy-in-reused-unit", file_path=_B)
    await _finding(graph_repo, "legacy-placed-nowhere")
    # Controls the query must not reach.
    await _finding(
        graph_repo, "another-line", scope=branch_overlay_id(PID, "repo-1", "feat/y"),
        review_verdicts="A1", file_path=_A,
    )
    await _finding(graph_repo, "scanner-finding", source_kind="sonarqube", file_path=_A)

    outcome = await GraphReviewStateWriter(_Stub(graph_repo)).store(  # type: ignore[arg-type]
        **_LINE,
        nodes=[OverlayNode(fqn=f"{SCOPE}::review/state/1", label="ReviewState", properties={})],
        retire=FindingRetirement(
            incarnation="1",
            rejudged=frozenset({_A}),
            keep=frozenset({f"{SCOPE}::finding/model/c-kept-by-this-run"}),
        ),
    )

    assert not outcome.retire_reason, outcome.retire_reason
    assert await _surviving(graph_repo) == {
        "placed-current-verdict",
        "unplaced-one-verdict-current",
        "kept-by-this-run",
        "two-units-one-rejudged",
        "legacy-in-reused-unit",
        "legacy-placed-nowhere",
        "another-line",
        "scanner-finding",
    }
    assert outcome.retired == 5, (
        "placed-old-verdict, unplaced-all-verdicts-old, other-incarnation-verdict, "
        "rejudged-same-verdict-not-raised, legacy-in-rejudged-unit"
    )


async def test_retiring_twice_retires_nothing_more(graph_repo: Neo4jRepository) -> None:
    """Idempotent: the next run's write repeats the retirement, and on a line
    already clean it must find nothing — otherwise every run erodes the line."""
    await _unit(graph_repo, _A, "A2")
    await _finding(graph_repo, "placed-current-verdict", review_verdicts="A2", file_path=_A)
    await _finding(graph_repo, "placed-old-verdict", review_verdicts="A1", file_path=_A)
    writer = GraphReviewStateWriter(_Stub(graph_repo))  # type: ignore[arg-type]
    retire = FindingRetirement(incarnation="1", rejudged=frozenset(), keep=frozenset())
    node = OverlayNode(fqn=f"{SCOPE}::review/state/1", label="ReviewState", properties={})

    first = await writer.store(**_LINE, nodes=[node], retire=retire)
    second = await writer.store(**_LINE, nodes=[node], retire=retire)

    assert (first.retired, second.retired) == (1, 0)
    assert await _surviving(graph_repo) == {"placed-current-verdict"}
