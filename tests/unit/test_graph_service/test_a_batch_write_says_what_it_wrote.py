"""`BatchUpsert` reported nothing, so a write that landed nothing looked identical.

Three layers computed the answer and the last one threw it away::

    queries/__init__.py:55   RETURN count(n) AS upserted     Cypher counts
    repository.py:476        -> int  "Number of processed nodes"
    servicer.py:491          -> BatchUpsertResponse           EMPTY message

The log did not rescue it either: it printed `len(req.nodes)` — the INPUT restated
as if it were a result — so "12 asked, 12 written" and "12 asked, 0 written" were
the same sentence.

**The edge half is the one that actually loses data.** `BATCH_CREATE_EDGES` does
`MATCH (a:Entity {fqn}) MATCH (b:Entity {fqn})`, so an edge whose target is not in
the graph produces no row and is dropped with nothing said. That is the exact
failure `overlay_difference`'s stub mechanism exists to prevent, and until now
nothing could observe it happening.

Same shape as the task-overlay teardown (D3), which addressed an empty scope and
reported success for months, and as `DeleteProjectDataResponse`, fixed the same
day by a neighbouring session.
"""

from __future__ import annotations

from typing import Any

import pytest
from ai_council_proto.ai_council.graph.v1 import BatchUpsertRequest
from ai_council_shared.graph_batch import EdgeRow, NodeRow, batch_upsert_requests
from graph_service.servicer import GraphServiceImpl
from grpclib import GRPCError
from grpclib.const import Status


class _Repo:
    """A repository that writes FEWER rows than it was handed.

    The discriminating fixture: with equal counts a servicer that returned
    `len(req.nodes)` would agree with one that returns what the repository
    reported, and every assertion below would pass over the defect.
    """

    def __init__(self, nodes_written: int = 1, edges_written: int = 0) -> None:
        self._nodes = nodes_written
        self._edges = edges_written
        self.node_calls: list[tuple[str, int]] = []
        self.edge_calls: list[tuple[str, int]] = []

    async def batch_upsert(self, label: str, nodes: list[dict[str, Any]]) -> int:
        self.node_calls.append((label, len(nodes)))
        return self._nodes

    async def batch_create_edges(
        self, rel_type: str, edges: list[dict[str, Any]],
    ) -> int:
        self.edge_calls.append((rel_type, len(edges)))
        return self._edges


def _rows(nodes: int = 2, edges: int = 1) -> tuple[list[NodeRow], list[EdgeRow]]:
    return (
        [
            NodeRow(
                fqn=f"pid::file/f{i}.py", label="File",
                properties={"path": f"f{i}.py"}, project_id="pid",
            )
            for i in range(nodes)
        ],
        [
            EdgeRow(
                source_fqn="pid::file/f0.py", target_fqn="pid::file/absent.py",
                edge_type="IMPORTS",
            )
            for _ in range(edges)
        ],
    )


async def _write(
    servicer: GraphServiceImpl, rows: tuple[list[NodeRow], list[EdgeRow]],
) -> tuple[int, int]:
    """The rows through the requests the senders build, and what the responses say was written."""
    nodes, edges = rows
    written = [0, 0]
    for request in batch_upsert_requests(nodes=nodes, edges=edges):
        response = await servicer.batch_upsert(request)
        written[0] += response.upserted_nodes
        written[1] += response.created_edges
    return written[0], written[1]


def _servicer(repo: _Repo) -> GraphServiceImpl:
    """Built through the real constructor, like every sibling test here.

    `__new__` plus an attribute assignment types-checks once silenced and still
    skips `__init__`, leaving `_audit`, `_apoc_export` and `_validator` unset —
    so any path touching one raises `AttributeError` instead of using the Null
    objects the constructor installs, and the subject stops being the servicer
    the service actually builds. Silencing the ARGUMENT keeps the seam narrow
    without inventing an object.
    """
    return GraphServiceImpl(repository=repo)  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_the_response_reports_what_was_written() -> None:
    repo = _Repo(nodes_written=2, edges_written=1)

    written = await _write(_servicer(repo), _rows(nodes=2, edges=1))

    assert written == (2, 1)


@pytest.mark.asyncio
async def test_a_write_that_landed_nothing_says_so() -> None:
    """The discriminating input, and the reason this exists.

    Before, the caller received an empty message either way. A review finding
    written into a branch overlay that landed nowhere would have read exactly
    like one that landed — which is how the teardown defect stayed latent.
    """
    repo = _Repo(nodes_written=0, edges_written=0)

    written = await _write(_servicer(repo), _rows(nodes=3, edges=2))

    assert written == (0, 0)
    assert repo.node_calls, "the repository was never asked — wrong seam"


@pytest.mark.asyncio
async def test_the_count_comes_from_the_repository_not_from_the_request() -> None:
    """The sharpest form: asked 3, wrote 1.

    An implementation reporting `len(req.nodes)` passes the first test above,
    because there the two happen to agree. Only a fixture whose counts DIFFER
    separates "what the database did" from "what the caller sent".
    """
    repo = _Repo(nodes_written=1, edges_written=0)

    nodes_written, edges_written = await _write(_servicer(repo), _rows(nodes=3, edges=2))

    assert nodes_written == 1, "the request's length was reported instead"
    assert edges_written == 0, (
        "an edge whose end is absent produces no row; reporting 2 would hide it"
    )


@pytest.mark.asyncio
async def test_counts_accumulate_across_labels_and_edge_types() -> None:
    """Nodes are grouped by label and edges by type, so each becomes several
    calls. Returning the last call's count rather than the sum would be right
    whenever there is exactly one group — which is the common case, and so the
    one a happy-path test would use."""
    repo = _Repo(nodes_written=5, edges_written=3)
    rows = (
        [
            NodeRow(fqn="pid::file/a.py", label="File", project_id="pid"),
            NodeRow(fqn="pid::class/A", label="Class", project_id="pid"),
        ],
        [
            EdgeRow(source_fqn="pid::file/a.py", target_fqn="pid::class/A", edge_type="DEFINES"),
            EdgeRow(source_fqn="pid::class/A", target_fqn="pid::file/a.py", edge_type="CONTAINS"),
        ],
    )

    written = await _write(_servicer(repo), rows)

    assert len(repo.node_calls) == 2, "two labels must produce two calls"
    assert len(repo.edge_calls) == 2
    assert written == (10, 6)


@pytest.mark.asyncio
async def test_an_empty_request_is_refused_and_touches_no_repository() -> None:
    """The positive control for the zero above: a servicer that always answered
    zero would satisfy `test_a_write_that_landed_nothing_says_so`. An empty
    request is not a write that landed nothing — it is a sender that put nothing
    in `rows`, the shape of one that predates ADR-190 — so it is refused, and the
    repository is not called at all."""
    repo = _Repo(nodes_written=99, edges_written=99)

    with pytest.raises(GRPCError) as refused:
        await _servicer(repo).batch_upsert(BatchUpsertRequest())

    assert refused.value.status is Status.INVALID_ARGUMENT
    assert "ADR-190" in str(refused.value.message)
    assert (repo.node_calls, repo.edge_calls) == ([], [])


# --- the count must survive a caller collision --------------------------------


def test_both_counts_are_distinct_so_a_collision_cannot_pass_as_two() -> None:
    """`count(n)` counts ROWS, and that made the check blind to its own hazard.

    Two input rows carrying one fqn MERGE onto ONE node: the second `SET`
    overwrites the first and one caller intent is lost, while a row count returns
    2 and `written == requested` holds. Measured on this Neo4j with the query's
    own shape — three rows with one duplicate give `count(n)` 3 and
    `count(DISTINCT n)` 2; with no duplicates both give 2.

    That collision is exactly what a review unit's address discipline prevents
    (`test_two_units_do_not_share_one_stored_result`). Without DISTINCT the
    write-side check was structurally unable to CONFIRM the prevention worked: it
    could only inherit the composer's correctness. Found by a peer reading the
    module's own stated limit and drawing the consequence it had not.

    A structural assertion: it shows the query ASKS for distinct nodes, not that
    Neo4j honours it. The behavioural half is the measurement above, run live.
    """
    from graph_service.queries import BATCH_CREATE_EDGES, BATCH_UPSERT_NODES

    assert "count(DISTINCT n) AS upserted" in BATCH_UPSERT_NODES
    assert "count(DISTINCT r) AS created" in BATCH_CREATE_EDGES


def test_the_reading_would_notice_a_bare_count() -> None:
    """The positive control.

    Both assertions above are substring checks, and a substring check over the
    wrong text passes for the wrong reason. This proves the same reading finds an
    UNGUARDED count when there is one — so the greens above are about these
    queries rather than about an empty search.
    """
    from graph_service.queries import BATCH_UPSERT_NODES

    assert "RETURN count(n) AS upserted" not in BATCH_UPSERT_NODES
    assert "count(" in BATCH_UPSERT_NODES, (
        "the reading finds no count at all — it is looking at the wrong text, "
        "and both assertions above are then vacuous"
    )
