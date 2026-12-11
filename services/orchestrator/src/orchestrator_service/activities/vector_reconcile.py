"""The vector index reconcile: every stored point held against the node it names (ADR-191).

**What it does NOT do.** It never deletes by difference against a listing of what is live. A point
is removed only when graph-service NAMES that point's own FQN as gone — no node carries it
(``absent``), or only a knowledge entry the graph soft-deleted does (``retired``) — and names it
again :data:`RECHECK_AFTER_S` later, because a hook's reanalysis deletes a file's nodes and writes
them again and a single ask can land in between; an FQN the answer does not name is live. A page
it could not read or judge and a point with no FQN are left in place and COUNTED, so the report
says what stayed and why; a scroll that fails, or whose cursor comes back to a page already read,
ends its collection for this pass and is named. It re-indexes only knowledge: after the points it
asks rag-service, project by project, to rebuild the knowledge vectors whose stored text the
indexer no longer writes (`RefreshKnowledgeVectors`, KC-2.21) — a code node with no vector stays
the analysis' concern (its full sync). And a live node is a live source — a point whose FQN was
reused by a different node is not recognised as stale.

It does not protect a writer that stores a vector BEFORE its node for longer than the recheck: the
contract it relies on is that every writer writes the node first and drops the vector before or
with the node. Read in the four writers on 2026-09-30 — the analysis' vector sync runs after the
graph pass: a whole-project pass deletes only the nodes it no longer emits (diff cleanup), an
incremental one drops the changed files' vectors with their nodes (`_cleanup_affected_nodes`) and
upserts every one of them after; the hook's reanalysis deletes a file's vectors before its nodes
and writes them back after; the knowledge index and a knowledge import write the entry first — and
the one graph-wide delete is a project's purge, whose points go anyway. Overlays carry no vectors
(0 of 538 720 points named one). So a project being analysed or purged is judged like any other:
skipped while it was, a project analysed without a break — keycloak on the stand, a full analysis
per upstream commit — was never looked at, a fifth of the largest collection.

Why it exists — measured 2026-09-30 on the stand, a full scroll of the four searchable collections
(383 530 points), each FQN checked exactly against the graph: 38 points named no node — 3 in
``code_elements``, 8 ``architecture`` points of a label no longer present in their project, 27 in
``architecture_insights`` for knowledge gone from the graph entirely (a discarded task's entries,
two deleted projects). No writer would ever remove them: the analysis pruned only the labels its
run carried, the curator only knowledge it could list as soft-deleted — and an entry hard-deleted
out of the graph leaves nothing that says its FQN existed (AF-274 named that residue and left it).
This replaces the curator's per-project orphaned-vector sweep: one reader for every project, every
collection and every path that removes a source. The knowledge refresh is the curator's other
maintenance duty, moved here when the curator was removed (KC-2.21, R-KR-43): an embedding-format
change, a vector write that failed, an entry indexed without its freshness key all heal within a
pass or a few, bounded per project (`REFRESH_LIMIT` in rag-service) — without a person.

The pass is recorded in state-service every time, a pass that removed nothing included — a
converged index and a reconcile that never ran must not look alike — and System Health reads it.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field

from ai_council_proto.ai_council.graph.v1 import GraphServiceStub, VectorSourcesRequest
from ai_council_proto.ai_council.rag.v1 import RagServiceStub, RefreshKnowledgeVectorsRequest
from ai_council_proto.ai_council.state.v1 import (
    GetVectorReconcileRequest,
    StateServiceStub,
    VectorReconcileCollection,
    VectorReconcilePass,
)
from ai_council_proto.ai_council.vector.v1 import (
    DeletePointsRequest,
    ScrollPointsRequest,
    VectorServiceStub,
)
from ai_council_shared.grpc_client import close_channel_safely, create_stub, deadline_for_budget
from ai_council_shared.pacing import Paced
from ai_council_shared.vector_collections import SEARCHABLE_COLLECTIONS
from ai_council_shared.vector_scroll import PointRow, decode_point_rows
from temporalio import activity

from orchestrator_service.config import settings
from orchestrator_service.project_listing import every_project

logger = logging.getLogger(__name__)

#: The allowance of one pass — the workflow's ``start_to_close`` and, through
#: `deadline_for_budget`, every stub's deadline (case 4 of the budget convention). The stand's
#: first pass (2026-09-30 20:50Z, `SELECT finished_at - started_at FROM vector_reconcile`): 540
#: pages over four collections, 538 720 points, in 187 s — 90 s of it the three waits before a
#: recheck, so ~0.18 s a page for a scroll and a source request. Ten times the largest collection
#: is 4 756 pages (`tests/scale_profile.py`), ~15 min at that rate; the ten-times test holds the
#: pass to one scroll and one source request a page (`tests/unit/test_orchestrator/
#: test_ten_times_the_largest_collection_is_reconciled_in_bounded_pages.py`).
VECTOR_RECONCILE_BUDGET_S = 3_000
VECTOR_RECONCILE_HEARTBEAT_S = 120
_BEAT_EVERY_S = 10.0

#: Points per scroll page, judged by ONE source request — so at or under both vector-service's
#: page ceiling and graph-service's `VECTOR_SOURCES_MAX` (`test_a_page_is_judged_whole_…`).
RECONCILE_PAGE_SIZE = 1_000
#: Candidates held before they are asked about again; the recheck is one source request.
RECHECK_BATCH = 4_000
#: How long after the first "gone" a candidate is asked about again. A hook's reanalysis of one
#: file — nodes deleted, parsed, written back — takes seconds; half a minute clears it by a margin.
RECHECK_AFTER_S = 30.0
#: How many removed FQNs a report names per collection, for a person to recognise what went.
REMOVED_EXAMPLES = 20

#: Why a source is gone, as graph-service names it: no node carries the FQN, or only knowledge
#: entries the graph soft-deleted do. An FQN named in neither list is live.
_ABSENT, _RETIRED = "absent", "retired"

#: Of the pass's allowance, what the knowledge refresh leaves for the record: the last thing a pass
#: does is tell state-service what it did, and a refresh that ate that time would leave no report.
REFRESH_RECORD_RESERVE_S = 60.0
#: A project's knowledge refresh is not started with less than this left after the reserve. It is
#: also the per-call deadline's floor: a refresh cut off by its deadline rebuilds what it reached
#: and the rest waits for the next pass, named.
REFRESH_FLOOR_S = 120.0


@dataclass
class VectorReconcileResult:
    """What one pass did, for the workflow's result and log. The report itself is in state-service."""

    scanned: int = 0
    removed: int = 0
    kept: int = 0
    failure: str = ""
    #: Knowledge vectors rebuilt this pass, over every project (KC-2.21).
    knowledge_rebuilt: int = 0
    #: Knowledge vectors found stale this pass, and those of them left for a later pass — past a
    #: project's limit, a body that would not load, a write that failed.
    knowledge_stale: int = 0
    knowledge_left: int = 0
    #: Projects whose knowledge could not be checked this pass — refused, unreachable, or not
    #: reached within the allowance. Each is named in ``failure``: not checked is not clean.
    knowledge_unchecked: int = 0


@dataclass
class _KnowledgeRefresh:
    rebuilt: int = 0
    stale: int = 0
    left: int = 0
    unchecked: int = 0
    problems: list[str] = field(default_factory=list)


async def _wait_for_recheck(beat: Paced) -> None:
    """Wait :data:`RECHECK_AFTER_S`, heartbeating, so a long wait is not read as a dead activity."""
    deadline = time.monotonic() + RECHECK_AFTER_S
    while (left := deadline - time.monotonic()) > 0:
        beat("waiting to ask about removal candidates again")
        await asyncio.sleep(min(left, _BEAT_EVERY_S))


class _Collection:
    """One collection's pass: the tally the report carries, and the candidates awaiting a recheck."""

    def __init__(
        self, name: str, *, vector: VectorServiceStub, graph: GraphServiceStub, beat: Paced,
    ) -> None:
        self.tally = VectorReconcileCollection(name=name)
        self.problems: list[str] = []
        self._vector, self._graph, self._beat = vector, graph, beat
        self._candidates: dict[str, str] = {}  # point id -> fqn

    async def run(self) -> None:
        offset = ""
        # Qdrant's cursor is the id the next page starts at, so it only moves forward. One that
        # comes back to a page this pass already asked for would be followed forever — the pass
        # never recording itself, killed at its budget every hour — so it ends the collection and
        # is named, like a page that could not be read.
        asked = {offset}
        while True:
            self._beat(f"{self.tally.name}: {self.tally.scanned} points looked at")
            try:
                page = await self._vector.scroll_points(ScrollPointsRequest(
                    collection_name=self.tally.name, page_size=RECONCILE_PAGE_SIZE,
                    page_offset=offset,
                ))
                points = decode_point_rows(page.rows)
            except Exception as exc:  # noqa: BLE001 — the rest of the collection stays unseen
                logger.warning(
                    "Vector reconcile: a page of %s could not be read after %d points",
                    self.tally.name, self.tally.scanned, exc_info=True,
                )
                self.tally.unreadable_pages += 1
                self.problems.append(
                    f"{self.tally.name}: a page could not be read after {self.tally.scanned} "
                    f"points, so the rest of the collection was not looked at ({exc})",
                )
                break
            self.tally.scanned += len(points)
            await self._judge(points)
            if len(self._candidates) >= RECHECK_BATCH:
                await self._recheck_and_remove()
            if not page.next_page_offset:
                break
            if page.next_page_offset in asked:
                logger.warning(
                    "Vector reconcile: the cursor of %s came back to %r after %d points",
                    self.tally.name, page.next_page_offset, self.tally.scanned,
                )
                self.tally.unreadable_pages += 1
                self.problems.append(
                    f"{self.tally.name}: the cursor came back to a page already read after "
                    f"{self.tally.scanned} points, so the rest of the collection was not looked at",
                )
                break
            offset = page.next_page_offset
            asked.add(offset)
        if self._candidates:
            await self._recheck_and_remove()

    async def _judge(self, points: list[PointRow]) -> None:
        # Counted in locals and added once a page: the tally is a proto message, and each of its
        # attribute reads and writes goes through betterproto — per point, that was most of what
        # the pass cost (28 s of 66 under a profile at the stand's size).
        judged = [point for point in points if point.fqn]
        self.tally.without_fqn += len(points) - len(judged)
        if not judged:
            return
        try:
            gone = await self._gone({point.fqn for point in judged})
        except Exception:  # noqa: BLE001 — an unjudged page removes nothing
            logger.warning(
                "Vector reconcile: %d points of %s could not be judged; they stay",
                len(judged), self.tally.name, exc_info=True,
            )
            self.tally.unreadable_pages += 1
            self.tally.kept += len(judged)
            return
        kept = 0
        for point in judged:
            if point.fqn in gone:
                self._candidates[point.id] = point.fqn
            else:
                kept += 1
        self.tally.kept += kept

    async def _gone(self, fqns: set[str]) -> dict[str, str]:
        """Which of these FQNs graph-service NAMES as gone, each with why. Only a named FQN is
        gone: one the answer leaves out is live, so a verdict lost on the way keeps a point."""
        answer = await self._graph.vector_sources(VectorSourcesRequest(fqns=sorted(fqns)))
        gone = dict.fromkeys((fqn for fqn in answer.retired if fqn in fqns), _RETIRED)
        gone.update(dict.fromkeys((fqn for fqn in answer.absent if fqn in fqns), _ABSENT))
        return gone

    async def _recheck_and_remove(self) -> None:
        candidates, self._candidates = self._candidates, {}
        await _wait_for_recheck(self._beat)
        try:
            again = await self._gone(set(candidates.values()))
        except Exception:  # noqa: BLE001 — unconfirmed candidates stay
            logger.warning(
                "Vector reconcile: %d removal candidates of %s could not be asked about again; "
                "they stay", len(candidates), self.tally.name, exc_info=True,
            )
            self.tally.unreadable_pages += 1
            self.tally.kept += len(candidates)
            return
        removable = {point_id: fqn for point_id, fqn in candidates.items() if fqn in again}
        self.tally.kept += len(candidates) - len(removable)
        if not removable:
            return
        try:
            await self._vector.delete_points(DeletePointsRequest(
                collection_name=self.tally.name, point_ids=sorted(removable),
            ))
        except Exception as exc:  # noqa: BLE001 — the next pass tries again
            logger.warning(
                "Vector reconcile: removing %d points of %s failed; they stay",
                len(removable), self.tally.name, exc_info=True,
            )
            self.tally.not_removed += len(removable)
            self.problems.append(f"{self.tally.name}: {len(removable)} points could not be removed ({exc})")
            return
        retired = sum(1 for fqn in removable.values() if again[fqn] == _RETIRED)
        self.tally.removed_retired += retired
        self.tally.removed_absent += len(removable) - retired
        room = REMOVED_EXAMPLES - len(self.tally.removed_examples)
        if room > 0:
            self.tally.removed_examples.extend(list(removable.values())[:room])


@contextlib.asynccontextmanager
async def _beating(beat: Paced, where: str) -> AsyncIterator[None]:
    """Beat while the block waits on another service: a project's knowledge refresh is one call
    that may run for minutes (a format change rebuilds up to its limit), longer than the
    activity's heartbeat window. A pass that is waiting is alive, and says on what."""
    started = time.monotonic()

    async def _keep_saying() -> None:
        while True:
            await asyncio.sleep(_BEAT_EVERY_S)
            beat(f"{where} (waiting {int(time.monotonic() - started)} s)")

    beat(where)
    keeper = asyncio.create_task(_keep_saying())
    try:
        yield
    finally:
        keeper.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await keeper


async def _refresh_knowledge(
    state: StateServiceStub, rag: RagServiceStub, beat: Paced, *, started: float,
) -> _KnowledgeRefresh:
    """Ask rag-service to rebuild every live project's stale knowledge vectors, one project at a
    time, inside what is left of the pass's allowance (KC-2.21).

    Every live project, not only those with points: an entry whose vector write failed has no
    point at all. A project whose refresh could not run, or that the allowance did not reach, is
    counted and named — "could not check" never reads as "nothing stale". One project's failure
    does not stop the rest. The order is the listing's, so a pass cut short by its allowance
    reaches the same first projects each time; only an embedding-format change on a base many
    times the largest measured fills a pass, and the per-project limit bounds even that.
    """
    out = _KnowledgeRefresh()
    try:
        beat("knowledge vectors: listing the projects")
        projects = await every_project(state, include_deleting=False)
    except Exception as exc:  # noqa: BLE001 — the points pass is done and is still recorded
        logger.warning("Vector reconcile: the projects could not be listed for the knowledge refresh",
                       exc_info=True)
        out.problems.append(
            f"knowledge vectors: the projects could not be listed, so none was refreshed ({exc})",
        )
        return out
    for position, project in enumerate(projects):
        name = project.name or project.id
        left = VECTOR_RECONCILE_BUDGET_S - (time.monotonic() - started) - REFRESH_RECORD_RESERVE_S
        if left < REFRESH_FLOOR_S:
            rest = len(projects) - position
            out.unchecked += rest
            out.problems.append(
                f"knowledge vectors: {rest} project(s) not reached within the pass's allowance; "
                f"the next pass takes them",
            )
            break
        try:
            async with _beating(beat, f"knowledge vectors of {name} ({position + 1} of {len(projects)})"):
                answer = await rag.refresh_knowledge_vectors(
                    RefreshKnowledgeVectorsRequest(project_id=project.id), timeout=left,
                )
        except Exception as exc:  # noqa: BLE001 — one project's refresh must not cost the others
            logger.warning("Vector reconcile: the knowledge refresh of %s failed", name, exc_info=True)
            out.unchecked += 1
            out.problems.append(f"knowledge vectors of {name}: the refresh failed ({exc})")
            continue
        if answer.failure:
            out.unchecked += 1
            out.problems.append(f"knowledge vectors of {name}: {answer.failure}")
            continue
        out.rebuilt += answer.rebuilt
        out.stale += answer.stale
        out.left += answer.skipped + answer.failed + answer.deferred
        if answer.skipped or answer.failed:
            out.problems.append(
                f"knowledge vectors of {name}: {answer.skipped + answer.failed} left stale "
                f"({answer.skipped} with a body that would not load, {answer.failed} whose write "
                f"failed); the next pass tries again",
            )
    return out


@activity.defn
async def reconcile_vector_index() -> VectorReconcileResult:
    """Hold every point of every searchable collection against the node it names; remove the ones
    whose source is gone, twice confirmed; refresh every live project's stale knowledge vectors;
    record the pass whatever it found."""
    started = time.monotonic()
    deadline = deadline_for_budget(VECTOR_RECONCILE_BUDGET_S)
    vector, vector_channel = create_stub(
        VectorServiceStub, settings.vector_service_host, timeout=deadline,
    )
    graph, graph_channel = create_stub(GraphServiceStub, settings.graph_service_host, timeout=deadline)
    state, state_channel = create_stub(StateServiceStub, settings.state_service_host, timeout=deadline)
    rag, rag_channel = create_stub(RagServiceStub, settings.rag_service_host, timeout=deadline)
    beat = Paced(activity.heartbeat, every=_BEAT_EVERY_S)
    started_at = int(time.time())
    collections: list[VectorReconcileCollection] = []
    problems: list[str] = []
    knowledge = _KnowledgeRefresh()
    try:
        try:
            # A readiness read of the store the report goes to, not a promise the record lands:
            # a pass that already knows its removals could not be reported removes nothing.
            beat("asking state-service, where the pass is recorded")
            await state.get_vector_reconcile(GetVectorReconcileRequest())
        except Exception as exc:
            await _record(state, started_at, collections, [
                f"state-service, where the pass is recorded, did not answer, so nothing was "
                f"judged ({exc})",
            ])
            raise
        for name in SEARCHABLE_COLLECTIONS:
            one = _Collection(name, vector=vector, graph=graph, beat=beat)
            await one.run()
            collections.append(one.tally)
            problems.extend(one.problems)
        knowledge = await _refresh_knowledge(state, rag, beat, started=started)
        problems.extend(knowledge.problems)
        await _record(state, started_at, collections, problems)
    finally:
        await close_channel_safely(rag_channel)
        await close_channel_safely(state_channel)
        await close_channel_safely(graph_channel)
        await close_channel_safely(vector_channel)
    result = VectorReconcileResult(
        scanned=sum(c.scanned for c in collections),
        removed=sum(c.removed_absent + c.removed_retired for c in collections),
        kept=sum(c.kept for c in collections),
        failure="; ".join(problems),
        knowledge_rebuilt=knowledge.rebuilt,
        knowledge_stale=knowledge.stale,
        knowledge_left=knowledge.left,
        knowledge_unchecked=knowledge.unchecked,
    )
    # Said even at zero: a converged index and a pass that never ran must not read alike.
    logger.info(
        "Vector reconcile: scanned=%d removed=%d kept=%d knowledge_stale=%d knowledge_rebuilt=%d "
        "knowledge_left=%d knowledge_unchecked=%d%s",
        result.scanned, result.removed, result.kept, result.knowledge_stale,
        result.knowledge_rebuilt, result.knowledge_left, result.knowledge_unchecked,
        f" problems={result.failure}" if result.failure else "",
    )
    return result


async def _record(
    state: StateServiceStub, started_at: int, collections: list[VectorReconcileCollection],
    problems: list[str],
) -> None:
    await state.record_vector_reconcile(VectorReconcilePass(
        started_at=started_at,
        finished_at=int(time.time()),
        interval_seconds=settings.vector_index_reconcile_interval_seconds,
        failure="; ".join(problems),
        collections=collections,
    ))
