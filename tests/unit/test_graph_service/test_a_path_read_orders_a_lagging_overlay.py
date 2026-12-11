"""A path read on a branch whose overlay lags orders its rebuild, and the read does not wait (ADR-075).

ADR-075 made the READ the evidence of demand: a reader who asks about a branch whose overlay lags
writes `overlay_demanded_at`, and the branch-overlay pass builds the overlays somebody asked about
first — the only way a line outside the activity window is built at all. One read road did it
(`architecture_as_of`). The roads a developer actually stands on — the Read/Edit hook and
`check_conventions_before_editing` (`GetContextForPath`) and the review's rulebook
(`GetConventionsForPath(s)`) — never did, so an overlay built under an old recipe stayed old for as
long as nobody reviewed its branch. Measured 2026-09-30 on the stand, active non-base branches with
an overlay:

    MATCH (b:Branch) WHERE coalesce(b.overlay_sha,'') <> '' AND coalesce(b.is_base,'false') <> 'true'
      AND coalesce(b.status,'active') = 'active'
    RETURN coalesce(b.overlay_recipe,'') AS recipe, b.overlay_sha = b.tip_sha AS at_tip,
           b.overlay_demanded_at IS NOT NULL AS demanded, count(*)
    -> recipe "" at tip 62, recipe "2" behind tip 25 — none demanded

The population is DERIVED from the servicer's route table (every RPC taking a path request), so
a path road added later is held here without its author knowing this file exists.

KR-20: the same read also stamps the reader on the line (`branches.mark_reader_seen` →
``reader_seen_at``) — on EVERY read past the throttle, fresh overlay or not, because the stamp is the
evidence that somebody works on the line and the order is not: a build clears the order. The stamp and
the order are judged by one read of the line (`READ_OVERLAY_ORDER_SUBJECT`), never two. RED: a stamp only
when the overlay lags; a stamp on the base line, on a line no pass builds, or on a line the graph does not
hold; a second read of the line for the stamp; a stamp per read inside the throttle window.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

import pytest
from ai_council_proto.ai_council.graph.v1 import (
    ConventionsForPathRequest,
    ConventionsForPathsRequest,
)
from graph_service import delivery_rpcs
from graph_service.audit import NullAuditEmitter
from graph_service.domain.branches import (
    FIND_BRANCH_REPOS,
    GET_OVERLAY_SHA,
    MARK_OVERLAY_DEMANDED,
    MARK_READER_SEEN,
    OVERLAY_RECIPE,
    READ_OVERLAY_ORDER_SUBJECT,
)
from graph_service.servicer import GraphServiceImpl

PID = "11111111-1111-1111-1111-111111111111"
BRANCH = "feat/x"
PATH = "services/auth/src/main/java/org/acme/Gzip.java"

#: The branch as `GET_OVERLAY_SHA` projects it. Built under the current recipe from the tip, on
#: the base tip it was built against: nothing lags.
FRESH = {
    "overlay_sha": "t1", "tip_sha": "t1", "overlay_base_sha": "b1", "overlay_base_branch": "main",
    "overlay_recipe": OVERLAY_RECIPE, "overlay_computed_at": "2026-09-30T00:00:00Z",
    "is_base": "false", "live_base_branch": "main", "live_base_tip": "b1",
}
#: The same overlay, built before recipes existed — 62 of the stand's overlays.
OLD_RECIPE = {**FRESH, "overlay_recipe": ""}
LIVE = {"name": BRANCH, "is_base": "false", "status": "active", "observed": "true", "tip_sha": "t1"}
#: The repository's base line, as both reads project it: the base graph describes it.
BASE_OVERLAY = {**FRESH, "overlay_sha": "", "is_base": "true"}
BASE = {**LIVE, "is_base": "true"}
#: A line no pass builds any more: merged.
MERGED = {**LIVE, "status": "merged"}


class _Repo:
    """Answers the branch statements of a demand as a real MATCH would; every other query is empty.

    ``gate`` holds the staleness read until the test opens it, so a road that WAITED for the demand
    would never return while it is shut. ``subject`` is the line as `READ_OVERLAY_ORDER_SUBJECT` reads
    it, ``None`` for a line the graph does not hold — then the staleness read finds no line either.
    ``writes`` are the orders (`MARK_OVERLAY_DEMANDED`), ``stamps`` the reader stamps (`MARK_READER_SEEN`).
    """

    def __init__(self, overlay: dict[str, str], *, gate: asyncio.Event | None = None,
                 fails: bool = False, subject: dict[str, str] | None = LIVE,
                 stamp_fails: bool = False) -> None:
        self.overlay = overlay
        self.gate = gate
        self.fails = fails
        self.subject = subject
        self.stamp_fails = stamp_fails
        self.queries: list[str] = []
        self.writes: list[dict[str, Any]] = []
        self.stamps: list[dict[str, Any]] = []

    async def query(self, cypher: str, **params: Any) -> list[dict[str, Any]]:
        self.queries.append(cypher)
        if cypher == FIND_BRANCH_REPOS:
            return [{"repo_id": "r1"}] if params["name"] == BRANCH else []
        if cypher == GET_OVERLAY_SHA:
            if self.gate is not None:
                await self.gate.wait()
            if self.fails:
                raise RuntimeError("neo4j went away")
            return [dict(self.overlay)] if self.subject is not None else []
        if cypher == READ_OVERLAY_ORDER_SUBJECT:
            return [dict(self.subject)] if self.subject is not None else []
        if cypher == MARK_OVERLAY_DEMANDED:
            self.writes.append(params)
            return [{"name": params["name"]}]
        if cypher == MARK_READER_SEEN:
            if self.stamp_fails:
                raise RuntimeError("the stamp could not be written")
            self.stamps.append(params)
            return [{"name": params["name"]}]
        return []


def _snake(camel: str) -> str:
    return "".join(f"_{c.lower()}" if c.isupper() else c for c in camel).lstrip("_")


def _path_roads() -> dict[str, type]:
    """Servicer methods whose request message names a path, with that message type."""
    servicer = GraphServiceImpl(repository=_Repo(FRESH), audit=NullAuditEmitter())  # type: ignore[arg-type]
    return {
        _snake(route.rsplit("/", 1)[-1]): handler.request_type
        for route, handler in servicer.__mapping__().items()
        if handler.request_type in (ConventionsForPathRequest, ConventionsForPathsRequest)
    }


_REQUEST_OF = _path_roads()
ROADS = sorted(_REQUEST_OF)


async def _read(  # noqa: ANN401
    servicer: GraphServiceImpl, road: str, *, branch: str = BRANCH, repo_id: str = "",
) -> Any:
    if _REQUEST_OF[road] is ConventionsForPathsRequest:
        request: Any = ConventionsForPathsRequest(
            project_id=PID, file_paths=[PATH], branch=branch, repo_id=repo_id,
        )
    else:
        request = ConventionsForPathRequest(project_id=PID, file_path=PATH, branch=branch, repo_id=repo_id)
    return json.loads((await getattr(servicer, road)(request)).json_payload)


async def _settle() -> None:
    """Wait for every task the reads left behind — the only way to see that one wrote NOTHING."""
    others = [task for task in asyncio.all_tasks() if task is not asyncio.current_task()]
    if others:
        _, pending = await asyncio.wait(others, timeout=5)
        assert not pending, f"background work did not finish: {pending}"


def test_the_population_holds_the_roads_known_to_take_a_path() -> None:
    """The known-answer rows: an empty derivation would pass every test below over nothing."""
    assert {"get_context_for_path", "get_conventions_for_path", "get_conventions_for_paths"} <= set(ROADS)


@pytest.mark.asyncio
@pytest.mark.parametrize("road", ROADS)
async def test_a_read_on_a_lagging_branch_orders_its_overlay(road: str) -> None:
    repo = _Repo(OLD_RECIPE)
    await _read(GraphServiceImpl(repository=repo, audit=NullAuditEmitter()), road)  # type: ignore[arg-type]
    await _settle()

    [written] = repo.writes
    assert (written["project_id"], written["repo_id"], written["name"]) == (PID, "r1", BRANCH)
    assert written["at"], "a demand with no time cannot be ordered against the last attempt"
    [stamped] = repo.stamps
    assert (stamped["project_id"], stamped["repo_id"], stamped["name"]) == (PID, "r1", BRANCH)
    assert repo.queries.count(READ_OVERLAY_ORDER_SUBJECT) == 1, (
        "the stamp and the order are judged by ONE read of the line, not a round each"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("road", ROADS)
async def test_a_read_on_a_fresh_branch_orders_nothing_and_stamps_the_reader(road: str) -> None:
    """KR-20: the stamp is what differs from the order. The overlay is current, so nothing is ordered —
    the control that the staleness WAS read — and the reader is still recorded: the build of an overlay
    clears its order, and a developer reading on their branch after that is still working on it."""
    repo = _Repo(FRESH)
    await _read(GraphServiceImpl(repository=repo, audit=NullAuditEmitter()), road)  # type: ignore[arg-type]
    await _settle()

    assert GET_OVERLAY_SHA in repo.queries
    assert repo.writes == []
    [stamped] = repo.stamps
    assert (stamped["project_id"], stamped["repo_id"], stamped["name"]) == (PID, "r1", BRANCH)
    assert stamped["at"], "a stamp with no time cannot be judged by the activity window"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("overlay", "subject"),
    [(BASE_OVERLAY, BASE), (OLD_RECIPE, MERGED)],
    ids=["the-base-line", "a-line-no-pass-builds"],
)
async def test_a_read_on_a_line_the_rule_never_serves_by_its_reader_is_not_stamped(
    overlay: dict[str, str], subject: dict[str, str],
) -> None:
    """The base is worked on always, and a merged line never: a stamp there is a write no rule reads.
    The line WAS read — the refusal is a verdict, not a skipped check."""
    repo = _Repo(overlay, subject=subject)
    await _read(GraphServiceImpl(repository=repo, audit=NullAuditEmitter()), "get_context_for_path")  # type: ignore[arg-type]
    await _settle()

    assert READ_OVERLAY_ORDER_SUBJECT in repo.queries
    assert (repo.stamps, repo.writes) == ([], [])


@pytest.mark.asyncio
async def test_a_read_on_a_line_the_graph_does_not_hold_stamps_nothing() -> None:
    """Pushed, not yet swept: the next read after the pass that brings the line in stamps it."""
    repo = _Repo(OLD_RECIPE, subject=None)
    await _read(GraphServiceImpl(repository=repo, audit=NullAuditEmitter()), "get_context_for_path",  # type: ignore[arg-type]
                branch="feat/pushed-a-minute-ago", repo_id="r1")
    await _settle()

    assert READ_OVERLAY_ORDER_SUBJECT in repo.queries
    assert (repo.stamps, repo.writes) == ([], [])


@pytest.mark.asyncio
async def test_a_read_with_no_branch_asks_nothing_about_branches() -> None:
    repo = _Repo(OLD_RECIPE)
    await _read(GraphServiceImpl(repository=repo, audit=NullAuditEmitter()), "get_context_for_path",  # type: ignore[arg-type]
                branch="")
    await _settle()

    assert GET_OVERLAY_SHA not in repo.queries and repo.writes == []


@pytest.mark.asyncio
async def test_the_read_does_not_wait_for_the_demand() -> None:
    """The hook's read is on the agent's turn; the demand is for a pass an hour away."""
    gate = asyncio.Event()
    repo = _Repo(OLD_RECIPE, gate=gate)
    servicer = GraphServiceImpl(repository=repo, audit=NullAuditEmitter())  # type: ignore[arg-type]

    await asyncio.wait_for(_read(servicer, "get_context_for_path"), timeout=5)
    assert (repo.writes, repo.stamps) == ([], []), "the read returned only after the demand was written"

    gate.set()
    await _settle()
    assert (len(repo.writes), len(repo.stamps)) == (1, 1)


@pytest.mark.asyncio
async def test_reads_inside_the_window_write_once() -> None:
    """The hook fires on every Read and Edit: a write per read would be a write storm on one node."""
    repo = _Repo(OLD_RECIPE)
    servicer = GraphServiceImpl(repository=repo, audit=NullAuditEmitter())  # type: ignore[arg-type]

    for road in ("get_context_for_path", "get_context_for_path", "get_conventions_for_paths"):
        await _read(servicer, road)
        await _settle()

    assert (len(repo.writes), len(repo.stamps)) == (1, 1)


@pytest.mark.asyncio
async def test_a_read_after_the_window_orders_again(monkeypatch: pytest.MonkeyPatch) -> None:
    """The control for the test above: the window, not a one-shot latch, is what kept it at one —
    so a branch still being read keeps a recent demand, which is what the pass orders by."""
    monkeypatch.setattr(delivery_rpcs, "READER_DEMAND_REFRESH_S", 0.0)
    repo = _Repo(OLD_RECIPE)
    servicer = GraphServiceImpl(repository=repo, audit=NullAuditEmitter())  # type: ignore[arg-type]

    for _ in range(2):
        await _read(servicer, "get_context_for_path")
        await _settle()

    assert (len(repo.writes), len(repo.stamps)) == (2, 2)


@pytest.mark.asyncio
async def test_a_demand_that_cannot_be_read_does_not_fail_the_read(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A lost demand costs one pass of latency; a failed read costs the answer. The cause is still
    logged where an operator reads it (convention: log the cause before degrading)."""
    repo = _Repo(OLD_RECIPE, fails=True)
    servicer = GraphServiceImpl(repository=repo, audit=NullAuditEmitter())  # type: ignore[arg-type]

    with caplog.at_level("WARNING", logger="graph_service.reader_overlay"):
        await _read(servicer, "get_context_for_path")
        await _settle()

    assert (repo.writes, repo.stamps) == ([], [])
    causes = [
        record for record in caplog.records
        if record.name == "graph_service.reader_overlay" and record.exc_info
        and "neo4j went away" in str(record.exc_info[1])
    ]
    assert causes, [record.getMessage() for record in caplog.records]
    assert all(record.levelno >= logging.WARNING for record in causes), (
        "a debug line is off in production — the cause would be logged nowhere anyone reads"
    )


@pytest.mark.asyncio
async def test_a_stamp_that_cannot_be_written_does_not_fail_the_read(caplog: pytest.LogCaptureFixture) -> None:
    """The stamp is a write on the read path: losing one costs the line a window of service at worst,
    failing the read costs the answer. The cause is logged where an operator reads it."""
    repo = _Repo(FRESH, stamp_fails=True)
    servicer = GraphServiceImpl(repository=repo, audit=NullAuditEmitter())  # type: ignore[arg-type]

    with caplog.at_level("WARNING", logger="graph_service.delivery_rpcs"):
        answer = await _read(servicer, "get_context_for_path")
        await _settle()

    assert isinstance(answer, dict)
    assert any(
        record.name == "graph_service.delivery_rpcs" and record.levelno >= logging.WARNING and record.exc_info
        and "the stamp could not be written" in str(record.exc_info[1])
        for record in caplog.records
    ), [record.getMessage() for record in caplog.records]
