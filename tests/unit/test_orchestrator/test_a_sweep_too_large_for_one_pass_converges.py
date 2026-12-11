"""A branch sweep too large for one pass converges over several, and says it is alive all the way.

## What production showed (2026-09-22, orchestrator log, read-only)

    branch inference for huge-crm: 0 reused, 0 re-ranked, 2597 inferred in full — no previous pass recorded
    branch inference for big-crm: 0 reused, 15 re-ranked, 895 inferred in full — 803 … moved

Every hourly pass, for weeks, for both. Four defects, each enough on its own:

* **A pass that did not finish left nothing the next one could use.** The conditions the answers
  were computed under were written by the last batch only, after the graph write, so a
  repository that could not finish one pass never had them — every pass started cold (huge-crm).
* **The pass was silent for two hundred branches at a time.** It beat once per cache batch, and
  two hundred full inferences on big-crm outlast ``SWEEP_HEARTBEAT``: Temporal killed a working
  pass before its first batch reached the cache (``sync_project_branches`` Heartbeat timeouts in
  19 of 24 hours).
* **The cache was written by count only**, so everything since the last two hundred was lost to
  any kill — and **the soft stop threw away its unwritten tail** outright.
* **"Nothing moved since the records" skipped the merge passes** — but a killed pass rewrites
  records without writing the graph, so the graph can lack refs the records already carry.

The cache is REAL on the graph side here: every cache call goes to graph-service's own servicer
over an in-memory graph (``tests/unit/branch_inference_store_double.py``), so what a batch leaves
behind is decided by the producer and not by this file. The clock is a fake one the ranking
advances, so budgets and the minute between writes are exact rather than slept.
"""

from __future__ import annotations

import contextlib
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

from ai_council_proto.ai_council.graph.v1 import (
    ListLineCutoffsResponse,
    ListStaleAnchorsResponse,
    ListUnplacedAnchorsResponse,
    SyncBranchesResponse,
)
from ai_council_shared.git_branches.content_merges import ContentMerges
from ai_council_shared.git_branches.parents import ParentGuess
from ai_council_shared.git_branches.reachability import ReachabilityIndex
from ai_council_shared.git_branches.refs import BranchRef, BranchReport
from graph_service.audit import NullAuditEmitter
from graph_service.servicer import GraphServiceImpl
from orchestrator_service.activities import sync_branches as mod
from orchestrator_service.activities.sync_branches import (
    BranchSyncResult,
    ContentMergePass,
    RepoToSync,
)
from temporalio.testing import ActivityEnvironment

from tests.unit.branch_inference_store_double import InferenceGraph

PID = "11111111-1111-1111-1111-111111111111"
REPO = "22222222-2222-2222-2222-222222222222"
REFS = [BranchRef("main", "m1")] + [BranchRef(f"feat/{i:02d}", f"t{i}") for i in range(30)]


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class _Graph:
    """The RPCs the sweep makes. The cache ones are answered by graph-service's own servicer."""

    def __init__(self, clock: _Clock) -> None:
        self.cache = InferenceGraph()
        self._servicer = GraphServiceImpl(
            repository=self.cache,  # type: ignore[arg-type] — structural: query + write_transaction
            audit=NullAuditEmitter(),
        )
        self.clock = clock
        #: (fake time, finished) for every cache write, in order.
        self.cache_writes: list[tuple[float, bool]] = []
        self.graph_writes = 0
        self.refuse_graph_write = False

    async def get_branch_inference(self, req: Any) -> Any:  # noqa: ANN401
        return await self._servicer.get_branch_inference(req)

    async def record_branch_inference(self, req: Any) -> Any:  # noqa: ANN401
        self.cache_writes.append((self.clock.now, req.finished))
        return await self._servicer.record_branch_inference(req)

    async def list_stale_anchors(self, *_a: object, **_k: object) -> ListStaleAnchorsResponse:
        # The sweep's first graph question (ADR-167): nothing hidden here.
        return ListStaleAnchorsResponse()

    async def list_unplaced_anchors(self, *_a: object, **_k: object) -> ListUnplacedAnchorsResponse:
        # After the write (BR-3.1c): no anchor here waits for git to place it.
        return ListUnplacedAnchorsResponse()

    async def list_line_cutoffs(self, *_a: object, **_k: object) -> ListLineCutoffsResponse:
        # After the merges (BR-3.2): no fork and no merge here waits for git.
        return ListLineCutoffsResponse()

    async def sync_branches(self, req: Any) -> SyncBranchesResponse:  # noqa: ANN401
        self.graph_writes += 1
        if self.refuse_graph_write:
            return SyncBranchesResponse(refused="refused by the test")
        return SyncBranchesResponse(branches_upserted=len(req.branches))

    def answered(self) -> set[str]:
        """The branches the cache holds an ANSWER for — not a snapshot tip."""
        return {
            rec["name"] for rec in self.cache.records.values()
            if int(rec.get("answered_at") or 0) > 0
        }

    def landed(self) -> bool:
        return any(state.get("landed") == "true" for state in self.cache.states.values())


@contextlib.contextmanager
def _sweep(
    graph: _Graph,
    refs: list[BranchRef],
    *,
    step: float = 10.0,
    asked: list[str] | None = None,
    events: list[str] | None = None,
    merge_passes: list[str] | None = None,
) -> Iterator[None]:
    """Everything the sweep touches outside its own decisions, faked at one boundary each."""

    async def _rank(*_a: object, **kw: Any) -> ParentGuess:
        branch = kw["branch"]
        if branch.name == "main":
            # The real ranking answers the default branch before its first git process.
            return ParentGuess("", inferred=False, hops=0)
        if asked is not None:
            asked.append(branch.name)
        if events is not None:
            events.append("rank")
        graph.clock.now += step
        return ParentGuess("main", inferred=True, hops=1)

    async def _no_known(*_a: object, **_k: object) -> mod.KnownBranches:
        return mod.KnownBranches()

    async def _nothing(*_a: object, **_k: object) -> list[Any]:
        return []

    async def _git_merges(*_a: object, **_k: object) -> list[Any]:
        if merge_passes is not None:
            merge_passes.append("git")
        return []

    async def _content_merges(*_a: object, **_k: object) -> ContentMergePass:
        if merge_passes is not None:
            merge_passes.append("content")
        return ContentMergePass()

    with patch.object(mod, "list_branches", AsyncMock(return_value=BranchReport(refs=refs))), \
         patch.object(mod, "repo_tree", lambda *_a, **_k: (Path("/nonexistent"), "")), \
         patch.object(mod, "build_reachability_index", AsyncMock(return_value=ReachabilityIndex())), \
         patch.object(mod, "is_shallow_clone", AsyncMock(return_value=False)), \
         patch.object(mod, "rank_parent", _rank), \
         patch.object(mod, "monotonic", graph.clock), \
         patch.object(mod, "_known_branches", _no_known), \
         patch.object(mod, "_repair_parent_chains", AsyncMock()), \
         patch.object(mod, "first_parent_shas", AsyncMock(return_value=[])), \
         patch.object(mod, "_merges_from_forge", _nothing), \
         patch.object(mod, "_merges_from_git", _git_merges), \
         patch.object(mod, "_merges_from_content", _content_merges), \
         patch.object(mod, "_merges_from_vanished", _nothing), \
         patch.object(mod, "checked_out_branch", AsyncMock(return_value="")):
        yield


async def _run(graph: _Graph, refs: list[BranchRef], deadline: float) -> BranchSyncResult:
    """Both phases of one repository's pass, the way ``sync_project_branches`` runs them."""
    result = BranchSyncResult()
    written = await mod._write_branches(  # noqa: SLF001 — one repository, the unit under test
        graph,  # type: ignore[arg-type] — a structural double of the stub methods the sweep uses
        PID,
        RepoToSync(repo_id=REPO, name="r", default_branch="main"),
        {},
        result,
        "u-1",
        infer_deadline=deadline,
    )
    if written is not None:
        await mod._settle_merges(graph, PID, written, result)  # type: ignore[arg-type]  # noqa: SLF001
    return result


def _inferable(refs: list[BranchRef]) -> list[str]:
    return [ref.name for ref in refs if ref.name != "main"]


class TestARepositoryTooLargeForOnePass:
    """Thirty branches at ten seconds each, and a budget of ninety-five: ten per pass."""

    async def test_each_pass_starts_where_the_last_one_stopped(self) -> None:
        graph = _Graph(_Clock())
        per_pass: list[list[str]] = []
        for _ in range(3):
            asked: list[str] = []
            with _sweep(graph, REFS, asked=asked):
                await _run(graph, REFS, deadline=graph.clock.now + 95)
            per_pass.append(asked)

        assert per_pass[0], "control: the first pass must infer something inside its budget"
        everything = [name for names in per_pass for name in names]
        repeated = sorted({name for name in everything if everything.count(name) > 1})
        assert not repeated, f"asked again about what an earlier pass already answered: {repeated}"
        assert sorted(everything) == sorted(_inferable(REFS))

    async def test_only_the_pass_that_reaches_the_end_writes_the_graph(self) -> None:
        """Whole or not at all — the stop still never writes a half-inferred map."""
        graph = _Graph(_Clock())
        results = []
        for _ in range(3):
            with _sweep(graph, REFS):
                results.append(await _run(graph, REFS, deadline=graph.clock.now + 95))

        assert [r.converged for r in results] == [False, False, True]
        assert graph.graph_writes == 1
        assert graph.landed()


class TestAStopKeepsWhatItHadNotWritten:
    async def test_the_answers_since_the_last_write_reach_the_cache(self) -> None:
        """Four branches inside the budget, well under a batch and a minute: before, the stop
        returned with those four in hand and wrote none of them."""
        graph = _Graph(_Clock())
        with _sweep(graph, REFS):
            await _run(graph, REFS, deadline=35)

        assert graph.answered() == {"feat/00", "feat/01", "feat/02", "feat/03"}
        assert not graph.landed()


class TestTheCacheIsWrittenAsTheWorkGoes:
    async def test_no_stretch_longer_than_a_minute_goes_unwritten(self) -> None:
        """What a kill costs is what was not yet written. By count alone that was up to two
        hundred full inferences; by time it is a minute of work, whatever the repository."""
        graph = _Graph(_Clock())
        step = 7.0
        with _sweep(graph, REFS, step=step):
            await _run(graph, REFS, deadline=float("inf"))

        times = [0.0] + [at for at, _ in graph.cache_writes]
        gaps = [later - earlier for earlier, later in zip(times, times[1:], strict=False)]
        assert max(gaps) <= mod._INFERENCE_WRITE_EVERY_S + step, (  # noqa: SLF001
            f"the cache went {max(gaps):.0f} s without a write: {graph.cache_writes}"
        )


class TestThePassAnnouncesEveryBranch:
    async def test_no_git_question_goes_unannounced(self) -> None:
        """A beat per branch costs nothing: the SDK queues the details and sends at most one
        heartbeat per min(0.8 x heartbeat_timeout, 60 s) — temporalio 1.31.0,
        ``worker/_worker.py`` (``max_heartbeat_throttle_interval``). The silence it buys back is
        the difference between a slow pass and a killed one."""
        graph = _Graph(_Clock())
        events: list[str] = []
        env = ActivityEnvironment()
        env.on_heartbeat = lambda *_details: events.append("beat")

        with _sweep(graph, REFS, events=events):
            await env.run(_run, graph, REFS, float("inf"))

        assert events.count("rank") == len(_inferable(REFS)), "control: every branch was ranked"
        unannounced = [
            i for i, (a, b) in enumerate(zip(events, events[1:], strict=False))
            if a == b == "rank"
        ]
        assert not unannounced, f"two git questions with no beat between them at {unannounced}"


class TestAfterAPassThatDidNotLand:
    """The merge passes are skipped when nothing moved — against what the GRAPH last received."""

    SMALL = [BranchRef("main", "m1"), BranchRef("feat/a", "a1"), BranchRef("feat/b", "b1")]
    MOVED = [BranchRef("main", "m1"), BranchRef("feat/a", "a2"), BranchRef("feat/b", "b1")]

    async def test_the_merge_passes_run_even_if_nothing_moved_since_its_records(self) -> None:
        """Pass B sees ``feat/a`` move, writes its new tip into the cache and has its graph write
        refused. Pass C sees the same refs as B: the records say nothing moved, and the graph
        has never seen ``a2``."""
        graph = _Graph(_Clock())
        with _sweep(graph, self.SMALL):
            await _run(graph, self.SMALL, deadline=float("inf"))
        graph.refuse_graph_write = True
        with _sweep(graph, self.MOVED):
            await _run(graph, self.MOVED, deadline=float("inf"))
        graph.refuse_graph_write = False

        merge_passes: list[str] = []
        with _sweep(graph, self.MOVED, merge_passes=merge_passes):
            await _run(graph, self.MOVED, deadline=float("inf"))

        assert merge_passes == ["git", "content"], (
            f"the graph never received a2, and its merges were not looked for: {merge_passes}"
        )

    async def test_the_control_a_landed_pass_skips_them(self) -> None:
        """Without it, a sweep that never skipped anything would pass the test above."""
        graph = _Graph(_Clock())
        with _sweep(graph, self.SMALL):
            await _run(graph, self.SMALL, deadline=float("inf"))

        merge_passes: list[str] = []
        with _sweep(graph, self.SMALL, merge_passes=merge_passes):
            await _run(graph, self.SMALL, deadline=float("inf"))

        assert merge_passes == []


class TestALandedPassLeavesEveryAnswer:
    """The landing batch names every branch of the pass, not the tail since the last write."""

    async def test_the_pass_after_a_landing_asks_about_nothing(self) -> None:
        """graph-service drops every record the finished batch does not name. With only the tail
        in it, a pass large enough to write in the middle landed by deleting most of its own
        answers — and the next pass inferred them all again, on a repository where nothing moved.
        """
        graph = _Graph(_Clock())
        with patch.object(mod, "_INFERENCE_BATCH", 4):
            with _sweep(graph, REFS):
                first = await _run(graph, REFS, deadline=float("inf"))
            asked: list[str] = []
            with _sweep(graph, REFS, asked=asked):
                await _run(graph, REFS, deadline=float("inf"))

        assert first.converged and graph.landed(), "control: the first pass landed"
        assert sum(1 for _, finished in graph.cache_writes if not finished) > 1, (
            "control: the first pass wrote in the middle, which is the case this is about"
        )
        assert asked == [], f"asked again about branches the landed pass had answered: {asked}"


class TestAContentPhaseThatDidNotFinish:
    """The branches are written; the landing waits until every content-merge check is decided."""

    async def test_it_does_not_land_and_the_next_pass_asks_again(self) -> None:
        graph = _Graph(_Clock())
        unfinished = ContentMergePass(unchecked=[("feat/00", "main")])
        with _sweep(graph, REFS), patch.object(
            mod, "_merges_from_content", AsyncMock(return_value=unfinished),
        ):
            first = await _run(graph, REFS, deadline=float("inf"))

        assert graph.graph_writes == 1, "control: the branches were written all the same"
        assert not graph.landed()
        assert first.converged is False
        assert first.content_merges_unchecked == 1

        merge_passes: list[str] = []
        with _sweep(graph, REFS, merge_passes=merge_passes):
            second = await _run(graph, REFS, deadline=float("inf"))

        assert merge_passes == ["git", "content"], (
            "a pass that did not land let the next one skip the merge passes as though it had"
        )
        assert graph.landed()
        assert second.converged is True
        assert second.content_merges_unchecked == 0

    async def test_a_pass_that_never_reached_the_phase_reports_no_count(self) -> None:
        """``None``, not 0: "no check was left undecided" is a claim only a pass that asked can
        make. A pass the inference budget stopped never asked."""
        graph = _Graph(_Clock())
        with _sweep(graph, REFS):
            stopped = await _run(graph, REFS, deadline=float("-inf"))

        assert stopped.branches_pending, "control: the inference budget stopped this pass"
        assert stopped.content_merges_unchecked is None


def _unannounced(events: list[str], kind: str) -> list[int]:
    return [i for i, (a, b) in enumerate(zip(events, events[1:], strict=False)) if a == b == kind]


class TestTheMergePassesAnnounceEveryTarget:
    """The same silence one phase later: a git check per target, announced once per fifty."""

    TARGETS = [BranchRef("main", "m1")] + [BranchRef(f"f{i:03d}", f"t{i}") for i in range(60)]

    async def test_the_git_pass(self) -> None:
        events: list[str] = []
        env = ActivityEnvironment()
        env.on_heartbeat = lambda *_details: events.append("beat")

        async def _check(*_a: object, **_k: object) -> list[str]:
            events.append("check")
            return []

        with patch.object(mod, "merged_into", _check), \
             patch.object(mod, "contained_in", AsyncMock(return_value=[])), \
             patch.object(mod, "first_parent_shas", AsyncMock(return_value=set())):
            await env.run(mod._merges_from_git, Path("/nonexistent"), self.TARGETS, "main", None)  # noqa: SLF001

        assert events.count("check") == len(self.TARGETS), "control: every target was checked"
        assert not _unannounced(events, "check")

    async def test_the_content_pass(self) -> None:
        events: list[str] = []
        env = ActivityEnvironment()
        env.on_heartbeat = lambda *_details: events.append("beat")
        parent_of = {f"f{i:03d}": f"f{i + 1:03d}" for i in range(59)}

        async def _check(*_a: object, **_k: object) -> ContentMerges:
            events.append("check")
            return ContentMerges()

        with patch.object(mod, "content_merged_into", _check):
            await env.run(
                mod._merges_from_content,  # noqa: SLF001
                Path("/nonexistent"), self.TARGETS, "main", parent_of,
            )

        assert events.count("check") == 60, "control: main and the 59 parents were checked"
        assert not _unannounced(events, "check")
