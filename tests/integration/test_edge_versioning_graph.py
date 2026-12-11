"""Applying an edge-versioning plan and reading state as of a date (AM-9.2.b, ADR-063).

Acceptance for the block: a "state as of date" query returns a historical slice.

Tested against a real Neo4j because the correctness lives in the Cypher — specifically in the
interval comparison, which a unit test of the query builder cannot exercise at all.

## The detail this file exists for: the interval is HALF-OPEN

`valid_from <= T < valid_until`. At the exact instant of a change, a closed interval and its
replacement both start/end at T. With an inclusive upper bound both versions answer, and the
graph reports two contradictory truths for one moment — which is worse than reporting neither,
because a reader cannot tell it happened.
"""

from __future__ import annotations

import asyncio
from collections.abc import Generator
from typing import TYPE_CHECKING
from unittest.mock import patch

import pytest
from ai_council_shared.overlays import branch_overlay_key, overlay_project_id
from graph_service.domain.edge_versioning import (
    EdgeKey,
    LayerSlice,
    ObservedEdge,
    StoredEdge,
    apply_edge_plan,
    collapse_layers,
    edges_as_of,
    history_bounds,
    plan_edge_versioning,
    reconcile_edges,
    trim_history,
)
from graph_service.repository import Neo4jRepository
from neo4j import AsyncGraphDatabase

if TYPE_CHECKING:
    from testcontainers.community.neo4j import Neo4jContainer

PID = "proj-edge-versioning"
T1 = "2026-01-01T00:00:00Z"
T2 = "2026-06-01T00:00:00Z"
T3 = "2026-09-01T00:00:00Z"


@pytest.fixture()
def event_loop() -> Generator[asyncio.AbstractEventLoop, None, None]:
    loop = asyncio.new_event_loop()
    yield loop
    loop.close()


@pytest.fixture()
def repo(
    neo4j_container: Neo4jContainer, event_loop: asyncio.AbstractEventLoop,
) -> Generator[Neo4jRepository, None, None]:
    uri = neo4j_container.get_connection_url()
    driver = AsyncGraphDatabase.driver(uri, auth=("neo4j", "password"))
    instance = Neo4jRepository(driver=driver)
    with patch("graph_service.repository.settings") as mock_settings:
        mock_settings.neo4j_database = "neo4j"
        for fqn in ("a", "b", "c"):
            event_loop.run_until_complete(
                instance.upsert_node(
                    label="Class", fqn=fqn, properties={"project_id": PID, "name": fqn},
                ),
            )
        yield instance
        event_loop.run_until_complete(instance.query("MATCH (n) DETACH DELETE n"))
    event_loop.run_until_complete(instance.close())


def _observe(*edges: tuple[str, str, int]) -> list[ObservedEdge]:
    return [
        ObservedEdge(key=EdgeKey(src, dst, "CALLS"), properties={"weight": weight})
        for src, dst, weight in edges
    ]


@pytest.mark.integration
class TestApplyingAPlan:
    def test_an_appeared_edge_opens_an_interval(
        self, repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        plan = plan_edge_versioning(observed=_observe(("a", "b", 1)), stored=[], scope={"a"})
        event_loop.run_until_complete(apply_edge_plan(repo, PID, plan, at=T1))
        rows = event_loop.run_until_complete(edges_as_of(repo, PID, T2))
        assert [(r["source"], r["target"]) for r in rows] == [("a", "b")]
        assert rows[0]["valid_until"] is None

    def test_an_edge_is_not_yet_valid_before_its_interval_opens(
        self, repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """History runs both ways: asking about last year must not show this year's edges."""
        plan = plan_edge_versioning(observed=_observe(("a", "b", 1)), stored=[], scope={"a"})
        event_loop.run_until_complete(apply_edge_plan(repo, PID, plan, at=T2))
        assert event_loop.run_until_complete(edges_as_of(repo, PID, T1)) == []

    def test_a_disappeared_edge_stops_being_valid_but_stays_readable_in_the_past(
        self, repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """The whole point of versioning instead of deleting."""
        first = plan_edge_versioning(observed=_observe(("a", "b", 1)), stored=[], scope={"a"})
        event_loop.run_until_complete(apply_edge_plan(repo, PID, first, at=T1))

        gone = plan_edge_versioning(
            observed=[], stored=_stored_from(repo, event_loop), scope={"a"},
        )
        assert len(gone.disappeared) == 1
        event_loop.run_until_complete(apply_edge_plan(repo, PID, gone, at=T2))

        assert event_loop.run_until_complete(edges_as_of(repo, PID, T3)) == []
        past = event_loop.run_until_complete(edges_as_of(repo, PID, T1))
        assert [(r["source"], r["target"]) for r in past] == [("a", "b")]


def _stored_from(
    repo: Neo4jRepository, loop: asyncio.AbstractEventLoop, pid: str = PID,
) -> list[StoredEdge]:
    """Read the open edges back as `StoredEdge`s, the way a real caller would.

    `pid` is the LINE being reconciled — the base project, or an overlay id. It is a
    parameter rather than the constant because a line is a graph scope (ADR-064), so
    reconciling a branch is the same call against a different scope.
    """
    rows = loop.run_until_complete(
        repo.query(
            "MATCH (s {project_id: $pid})-[r:VERSIONED_EDGE]->(t {project_id: $pid}) "
            "WHERE r.valid_until IS NULL "
            "RETURN s.fqn AS source, t.fqn AS target, r.kind AS kind, "
            "r.content_hash AS content_hash, r.valid_from AS valid_from",
            pid=pid,
        ),
    )
    return [
        StoredEdge(
            key=EdgeKey(str(row["source"]), str(row["target"]), str(row["kind"])),
            content_hash=str(row["content_hash"]),
            valid_from=str(row["valid_from"]),
        )
        for row in rows
    ]


@pytest.mark.integration
class TestTheHalfOpenInterval:
    """The reason this file is an integration test."""

    def test_at_the_instant_of_a_change_exactly_one_version_answers(
        self, repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """With an inclusive upper bound BOTH versions would answer at T2.

        Two contradictory truths for one moment is worse than none, because nothing in the
        answer tells the reader it happened.
        """
        first = plan_edge_versioning(observed=_observe(("a", "b", 1)), stored=[], scope={"a"})
        event_loop.run_until_complete(apply_edge_plan(repo, PID, first, at=T1))

        changed = plan_edge_versioning(
            observed=_observe(("a", "b", 2)),
            stored=_stored_from(repo, event_loop),
            scope={"a"},
        )
        assert len(changed.changed) == 1
        event_loop.run_until_complete(apply_edge_plan(repo, PID, changed, at=T2))

        at_change = event_loop.run_until_complete(edges_as_of(repo, PID, T2))
        assert len(at_change) == 1, f"two versions answered at the change instant: {at_change}"
        assert at_change[0]["valid_from"] == T2, "the NEW version is the one that answers"

    def test_the_old_content_is_still_the_answer_before_the_change(
        self, repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        first = plan_edge_versioning(observed=_observe(("a", "b", 1)), stored=[], scope={"a"})
        event_loop.run_until_complete(apply_edge_plan(repo, PID, first, at=T1))
        old_hash = event_loop.run_until_complete(edges_as_of(repo, PID, T1))[0]["content_hash"]

        changed = plan_edge_versioning(
            observed=_observe(("a", "b", 2)),
            stored=_stored_from(repo, event_loop),
            scope={"a"},
        )
        event_loop.run_until_complete(apply_edge_plan(repo, PID, changed, at=T2))

        past = event_loop.run_until_complete(edges_as_of(repo, PID, T1))
        assert len(past) == 1
        assert past[0]["content_hash"] == old_hash, (
            "the old content was overwritten, so history is gone"
        )


@pytest.mark.integration
class TestTheBoundaryHoldsInTheGraphToo:
    def test_an_out_of_scope_edge_keeps_its_open_interval(
        self, repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """The pure plan already refuses to retire it; this proves nothing else does either."""
        first = plan_edge_versioning(observed=_observe(("a", "b", 1)), stored=[], scope={"a"})
        event_loop.run_until_complete(apply_edge_plan(repo, PID, first, at=T1))

        elsewhere = plan_edge_versioning(
            observed=[],
            stored=_stored_from(repo, event_loop),
            scope={"c"},
        )
        assert elsewhere.disappeared == ()
        event_loop.run_until_complete(apply_edge_plan(repo, PID, elsewhere, at=T2))

        still_there = event_loop.run_until_complete(edges_as_of(repo, PID, T3))
        assert [(r["source"], r["target"]) for r in still_there] == [("a", "b")]

    def test_closing_twice_does_not_move_the_end_instant(
        self, repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """A rerun must not rewrite history — the Cypher is scoped to the OPEN version."""
        first = plan_edge_versioning(observed=_observe(("a", "b", 1)), stored=[], scope={"a"})
        event_loop.run_until_complete(apply_edge_plan(repo, PID, first, at=T1))
        stored = _stored_from(repo, event_loop)

        gone = plan_edge_versioning(observed=[], stored=stored, scope={"a"})
        event_loop.run_until_complete(apply_edge_plan(repo, PID, gone, at=T2))
        event_loop.run_until_complete(apply_edge_plan(repo, PID, gone, at=T3))

        rows = event_loop.run_until_complete(
            repo.query(
                "MATCH ()-[r:VERSIONED_EDGE]->() RETURN r.valid_until AS until", pid=PID,
            ),
        )
        assert [r["until"] for r in rows] == [T2], "a rerun moved the retirement instant"


@pytest.mark.integration
class TestReconcilingAWholeLine:
    """`reconcile_edges` end to end: read the graph, plan, write — the path AF-1 added.

    These exercise the thing the unit tests cannot: that the observation query finds the REAL
    edges an analysis wrote, and that the scope decision survives contact with them.
    """

    def _depends(
        self, repo: Neo4jRepository, loop: asyncio.AbstractEventLoop,
        src: str, dst: str, weight: str,
    ) -> None:
        """Write a real DEPENDS_ON edge the way the analysis worker does — stamp included."""
        loop.run_until_complete(repo.query(
            "MATCH (s:Entity {fqn: $src}), (t:Entity {fqn: $dst}) "
            "MERGE (s)-[r:DEPENDS_ON]->(t) "
            "SET r.weight = $weight SET r.updated_at = datetime()",
            src=src, dst=dst, weight=weight,
        ))

    def _open_intervals(
        self, repo: Neo4jRepository, loop: asyncio.AbstractEventLoop,
    ) -> list[tuple[str, str]]:
        rows = loop.run_until_complete(repo.query(
            "MATCH (s {project_id: $pid})-[r:VERSIONED_EDGE]->(t) "
            "WHERE r.valid_until IS NULL RETURN s.fqn AS src, t.fqn AS dst ORDER BY src",
            pid=PID,
        ))
        return [(str(r["src"]), str(r["dst"])) for r in rows]

    def test_a_full_run_records_the_architecture_it_found(
        self, repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        self._depends(repo, event_loop, "a", "b", "1")
        result = event_loop.run_until_complete(reconcile_edges(
            repo, PID, kinds=["DEPENDS_ON"], at=T1, full_scope=True,
        ))
        assert result["appeared"] == 1
        assert self._open_intervals(repo, event_loop) == [("a", "b")]

    def test_a_second_full_run_after_the_code_changed_closes_the_interval(
        self, repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """The acceptance sentence of AM-9.2, run against a real graph."""
        self._depends(repo, event_loop, "a", "b", "1")
        event_loop.run_until_complete(reconcile_edges(
            repo, PID, kinds=["DEPENDS_ON"], at=T1, full_scope=True,
        ))
        event_loop.run_until_complete(repo.query(
            "MATCH ()-[r:DEPENDS_ON]->() DELETE r",
        ))
        result = event_loop.run_until_complete(reconcile_edges(
            repo, PID, kinds=["DEPENDS_ON"], at=T2, full_scope=True,
        ))

        assert result["disappeared"] == 1
        assert self._open_intervals(repo, event_loop) == []
        past = event_loop.run_until_complete(edges_as_of(repo, PID, T1))
        assert [(r["source"], r["target"]) for r in past] == [("a", "b")], (
            "closing the interval also destroyed the past, which is the only reason to version"
        )

    def test_a_partial_run_never_stamps_valid_until_on_a_live_edge(
        self, repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """The worst outcome this mechanism can produce, and the reason `full_scope` exists.

        An incremental analysis looked at two files. It has no basis for concluding that the
        dependency it did not re-examine is gone — and if it says so, the graph records a lie
        about history that nothing later can distinguish from the truth.
        """
        self._depends(repo, event_loop, "a", "b", "1")
        event_loop.run_until_complete(reconcile_edges(
            repo, PID, kinds=["DEPENDS_ON"], at=T1, full_scope=True,
        ))
        event_loop.run_until_complete(repo.query(
            "MATCH ()-[r:DEPENDS_ON]->() DELETE r",
        ))

        result = event_loop.run_until_complete(reconcile_edges(
            repo, PID, kinds=["DEPENDS_ON"], at=T2, full_scope=False, examined_fqns=["c"],
        ))

        assert result["disappeared"] == 0
        assert result["out_of_scope"] == 1
        assert self._open_intervals(repo, event_loop) == [("a", "b")], (
            "a partial run retired an edge it never looked at"
        )

    def test_the_writer_s_timestamp_does_not_make_every_run_a_change(
        self, repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """Against a REAL edge, whose `updated_at` genuinely moves between the two runs.

        The unit test proves the hash ignores the property; this proves the property is the one
        the graph actually stamps, and that reading it back through `properties(r)` does not
        reintroduce it.
        """
        self._depends(repo, event_loop, "a", "b", "1")
        event_loop.run_until_complete(reconcile_edges(
            repo, PID, kinds=["DEPENDS_ON"], at=T1, full_scope=True,
        ))
        # Same dependency, re-written by a later analysis: only `updated_at` moves.
        self._depends(repo, event_loop, "a", "b", "1")
        result = event_loop.run_until_complete(reconcile_edges(
            repo, PID, kinds=["DEPENDS_ON"], at=T2, full_scope=True,
        ))

        assert result["unchanged"] == 1, "the re-stamped edge was reported as changed"
        assert result["changed"] == 0
        rows = event_loop.run_until_complete(edges_as_of(repo, PID, T3))
        assert len(rows) == 1, "history gained a second version of an unchanged dependency"

    def test_a_real_content_change_still_closes_and_reopens(
        self, repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """The control case for the test above."""
        self._depends(repo, event_loop, "a", "b", "1")
        event_loop.run_until_complete(reconcile_edges(
            repo, PID, kinds=["DEPENDS_ON"], at=T1, full_scope=True,
        ))
        self._depends(repo, event_loop, "a", "b", "9")
        result = event_loop.run_until_complete(reconcile_edges(
            repo, PID, kinds=["DEPENDS_ON"], at=T2, full_scope=True,
        ))
        assert result["changed"] == 1
        assert self._open_intervals(repo, event_loop) == [("a", "b")]
        past = event_loop.run_until_complete(edges_as_of(repo, PID, T1))
        assert past[0]["valid_until"] is not None, "the old version was never closed"

    def test_only_the_declared_kinds_get_a_history(
        self, repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """The growth bound of ADR-063 point 6, checked where it actually applies."""
        self._depends(repo, event_loop, "a", "b", "1")
        event_loop.run_until_complete(repo.query(
            "MATCH (s:Entity {fqn: 'a'}), (t:Entity {fqn: 'c'}) MERGE (s)-[:CALLS]->(t)",
        ))
        event_loop.run_until_complete(reconcile_edges(
            repo, PID, kinds=["DEPENDS_ON"], at=T1, full_scope=True,
        ))
        rows = event_loop.run_until_complete(edges_as_of(repo, PID, T2))
        assert [r["kind"] for r in rows] == ["DEPENDS_ON"]


@pytest.mark.integration
class TestTheRetentionHorizonAgainstARealGraph:
    """The trim, driven through the real DELETE rather than through a recorder (AF-61).

    The unit test proves the horizon arithmetic and that the query names `valid_until IS NOT NULL`.
    What only a real graph can prove is the consequence: that an OPEN interval with a very old
    `valid_from` is not what "old history" means. Getting that wrong deletes the present while
    claiming to bound the past, and it deletes it silently.
    """

    async def _history(self, repo: Neo4jRepository) -> None:
        """One edge with a long-closed version, and one that has been true since 2023."""
        # a→b changed at T2: the version that ran until then is closed and ancient.
        await apply_edge_plan(
            repo, PID,
            plan_edge_versioning(observed=_observe(("a", "b", 1)), stored=[], scope={"a"}),
            at=T1,
        )
        await apply_edge_plan(
            repo, PID,
            plan_edge_versioning(
                observed=_observe(("a", "b", 2)),
                stored=[StoredEdge(key=EdgeKey("a", "b", "CALLS"), content_hash="stale",
                                   valid_from=T1)],
                scope={"a"},
            ),
            at=T2,
        )
        # a→c has been open since T1 and never changed. Same age, entirely different meaning.
        await apply_edge_plan(
            repo, PID,
            plan_edge_versioning(observed=_observe(("a", "c", 1)), stored=[], scope={"a"}),
            at=T1,
        )

    def test_a_closed_version_behind_the_horizon_goes(
        self, repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        event_loop.run_until_complete(self._history(repo))

        trimmed = event_loop.run_until_complete(
            trim_history(repo, PID, horizon="2026-08-01T00:00:00.000000Z"),
        )
        bounds = event_loop.run_until_complete(history_bounds(repo, PID))

        assert trimmed == 1
        assert bounds["closed"] == 0

    def test_an_open_version_older_than_the_horizon_survives(
        self, repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """The control that matters: `a→c` opened at T1 (January), seven months behind the
        horizon, and is still the architecture. A trim by age alone would take it."""
        event_loop.run_until_complete(self._history(repo))

        event_loop.run_until_complete(
            trim_history(repo, PID, horizon="2026-08-01T00:00:00.000000Z"),
        )
        rows = event_loop.run_until_complete(edges_as_of(repo, PID, T3))

        assert sorted((r["source"], r["target"]) for r in rows) == [("a", "b"), ("a", "c")]

    def test_no_horizon_deletes_nothing(
        self, repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        event_loop.run_until_complete(self._history(repo))

        trimmed = event_loop.run_until_complete(trim_history(repo, PID, horizon=""))
        bounds = event_loop.run_until_complete(history_bounds(repo, PID))

        assert (trimmed, bounds["closed"]) == (0, 1)


BRANCH_SCOPE = overlay_project_id(PID, branch_overlay_key("repo-1", "feat"))


def _observe_in(scope: str, *edges: tuple[str, str, int]) -> list[ObservedEdge]:
    """The same edges as `_observe`, addressed inside `scope`.

    Overlay FQNs are rebased into the overlay's namespace (ADR-061 B4.1.b), so the base's
    `a` is `<overlay>::a` on a branch line. Both ends, because a graph read scopes only the
    source end and a half-rebased edge is matched by a plain base query.
    """
    return [
        ObservedEdge(
            key=EdgeKey(f"{scope}::{src}", f"{scope}::{dst}", "CALLS"),
            properties={"weight": weight},
        )
        for src, dst, weight in edges
    ]


@pytest.mark.integration
class TestOneEdgeReadFromTwoLinesAtTwoMoments:
    """ADR-063's own acceptance: the two axes never collapse into one.

    The ADR closes with it — *"no query may look at a 'version' of an edge without saying
    which branch and which moment it is asking about. Checked by a test that reads one edge
    from two branches at two moments and requires four different answers."* Until 2026-08-26
    no such test existed: the branch axis is covered by `collapse_layers` unit tests and the
    time axis by the classes above, and the CROSSING — the ADR's own point 1, named there as
    the primary trap — by neither.

    It could not have existed as the ADR was accepted. Decision (a) made branch overlays
    snapshots without history, so a branch had no second moment to be read at; ADR-064
    reversed that by making a line a graph SCOPE, which is what makes the four answers
    reachable at all.

    One edge, `a -> b`. Four content hashes, all different — so a version that ignored the
    instant would collapse the columns, and one that ignored the scope would collapse the
    rows.

                        T1            T3
        base line       base-first    base-second
        branch line     branch-first  branch-second
    """

    def _write_both_lines(
        self, repo: Neo4jRepository, loop: asyncio.AbstractEventLoop,
    ) -> None:
        for fqn in ("a", "b"):
            loop.run_until_complete(
                repo.upsert_node(
                    label="Class",
                    fqn=f"{BRANCH_SCOPE}::{fqn}",
                    properties={"project_id": BRANCH_SCOPE, "name": fqn},
                ),
            )

        base_first = plan_edge_versioning(observed=_observe(("a", "b", 1)), stored=[], scope={"a"})
        loop.run_until_complete(apply_edge_plan(repo, PID, base_first, at=T1))
        branch_first = plan_edge_versioning(
            observed=_observe_in(BRANCH_SCOPE, ("a", "b", 9)), stored=[],
            scope={f"{BRANCH_SCOPE}::a"},
        )
        loop.run_until_complete(apply_edge_plan(repo, BRANCH_SCOPE, branch_first, at=T1))

        base_second = plan_edge_versioning(
            observed=_observe(("a", "b", 2)), stored=_stored_from(repo, loop, PID), scope={"a"},
        )
        assert len(base_second.changed) == 1
        loop.run_until_complete(apply_edge_plan(repo, PID, base_second, at=T2))
        branch_second = plan_edge_versioning(
            observed=_observe_in(BRANCH_SCOPE, ("a", "b", 8)),
            stored=_stored_from(repo, loop, BRANCH_SCOPE),
            scope={f"{BRANCH_SCOPE}::a"},
        )
        assert len(branch_second.changed) == 1
        loop.run_until_complete(apply_edge_plan(repo, BRANCH_SCOPE, branch_second, at=T2))

    def _read(
        self, repo: Neo4jRepository, loop: asyncio.AbstractEventLoop,
        *, branch: bool, at: str,
    ) -> list[dict[str, object]]:
        """One point in `(line, instant)`, through the reader's own path."""
        slices = [
            LayerSlice(
                scope=PID, kind="base",
                rows=tuple(loop.run_until_complete(edges_as_of(repo, PID, at))),
            ),
        ]
        if branch:
            slices.append(
                LayerSlice(
                    scope=BRANCH_SCOPE, kind="branch", branch="feat",
                    rows=tuple(loop.run_until_complete(edges_as_of(repo, BRANCH_SCOPE, at))),
                ),
            )
        return collapse_layers(slices)

    def test_the_two_axes_give_four_different_answers(
        self, repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        self._write_both_lines(repo, event_loop)

        answers = {
            ("base", T1): self._read(repo, event_loop, branch=False, at=T1),
            ("base", T3): self._read(repo, event_loop, branch=False, at=T3),
            ("branch", T1): self._read(repo, event_loop, branch=True, at=T1),
            ("branch", T3): self._read(repo, event_loop, branch=True, at=T3),
        }

        for point, rows in answers.items():
            assert len(rows) == 1, (
                f"{point} answered with {len(rows)} rows for one edge — the layering "
                "degraded into concatenation, so the project appears to hold the same "
                "dependency once per line"
            )
            assert (rows[0]["source"], rows[0]["target"]) == ("a", "b")

        hashes = {point: rows[0]["content_hash"] for point, rows in answers.items()}
        assert len(set(hashes.values())) == 4, (
            "one edge read at two moments on two lines must give four different answers; "
            f"got {hashes} — equal values across a ROW mean the instant was ignored, "
            "equal values down a COLUMN mean the line was"
        )

    def test_each_answer_names_the_line_it_came_from(
        self, repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """The control on the branch half: overriding is only visible if it is labelled.

        Without this, a branch answer identical in shape to a base answer would satisfy the
        test above by accident of the hashes differing for some other reason.
        """
        self._write_both_lines(repo, event_loop)

        for at in (T1, T3):
            assert self._read(repo, event_loop, branch=False, at=at)[0]["layer"] == "base"
            branch_row = self._read(repo, event_loop, branch=True, at=at)[0]
            assert branch_row["layer"] == "branch"
            assert branch_row["layer_branch"] == "feat"

    def test_a_branch_that_versioned_nothing_reads_the_base_at_that_moment(
        self, repo: Neo4jRepository, event_loop: asyncio.AbstractEventLoop,
    ) -> None:
        """The other control: the axes are orthogonal, not merely different.

        A line with no version of its own must fall through to the base AT THE ASKED MOMENT —
        not to the base's present. If the instant were applied per line rather than to the
        read, this would answer with `base-second` at T1.
        """
        base_first = plan_edge_versioning(
            observed=_observe(("a", "b", 1)), stored=[], scope={"a"},
        )
        event_loop.run_until_complete(apply_edge_plan(repo, PID, base_first, at=T1))
        base_second = plan_edge_versioning(
            observed=_observe(("a", "b", 2)), stored=_stored_from(repo, event_loop, PID),
            scope={"a"},
        )
        event_loop.run_until_complete(apply_edge_plan(repo, PID, base_second, at=T2))

        at_t1 = self._read(repo, event_loop, branch=True, at=T1)
        at_t3 = self._read(repo, event_loop, branch=True, at=T3)
        assert [r["layer"] for r in at_t1] == ["base"]
        assert at_t1[0]["content_hash"] != at_t3[0]["content_hash"]
