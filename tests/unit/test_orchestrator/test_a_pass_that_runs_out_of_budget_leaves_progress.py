"""A sweep too large for one pass stops cleanly, reports how far it got, and writes nothing.

## What it used to do instead

Nothing. On the largest repository in production (huge-crm, 2 590 branches) the inference did not
fit the activity's budget, so Temporal abandoned the activity mid-walk — and an abandoned
activity reports NOTHING. The journal held an error row every hour for three weeks, identical
each time, with no number in it that said whether the pass had got further than the one before.
From outside, "too large for one pass" and "broken" were the same row.

## The three properties, and why each is not the others

* **The stop is SOFT.** Continuing past the budget does not finish sooner — it gets killed, and
  a killed activity reports nothing at all. Stopping is what turns the pass into a result.
* **The repository is NOT written.** The branches the pass did reach have correct parents; the
  ones it did not have none, and ``sync_branches`` writes what it is given. Writing a partial
  map would overwrite real parents with nothing, and those branches would read the default
  branch's knowledge instead of their own line's. Whole or not at all.
* **The work is NOT lost.** Every answer the inference produced reaches the cache, the stop's
  unwritten tail included, so the next pass starts from it and reaches further. That is the
  difference between a repository that converges in several passes and one that never does —
  held in ``test_a_sweep_too_large_for_one_pass_converges.py``, against graph-service's own
  cache. The test that stood here for it ran a pass that never stopped, so it passed on the
  code that threw the tail away (production, 2026-09-22: huge-crm, 2 597 branches re-inferred
  every hour).
"""

from __future__ import annotations

import contextlib
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

from ai_council_proto.ai_council.graph.v1 import (
    GetBranchInferenceResponse,
    ListLineCutoffsResponse,
    ListStaleAnchorsResponse,
    ListUnplacedAnchorsResponse,
    SyncBranchesResponse,
)
from ai_council_shared.git_branches.parents import ParentGuess
from ai_council_shared.git_branches.reachability import ReachabilityIndex
from ai_council_shared.git_branches.refs import BranchRef, BranchReport
from orchestrator_service.activities import sync_branches as mod
from orchestrator_service.activities.sync_branches import (
    BranchSyncResult,
    ContentMergePass,
    RepoToSync,
)
from temporalio.testing import ActivityEnvironment

PID = "11111111-1111-1111-1111-111111111111"
REPO = "22222222-2222-2222-2222-222222222222"


class _Stub:
    """Answers the three RPCs the sweep makes, and remembers whether it was asked to write."""

    def __init__(self) -> None:
        self.wrote = 0
        self.recorded: list[int] = []

    async def get_branch_inference(self, *_a: object, **_k: object) -> object:
        return GetBranchInferenceResponse()

    async def record_branch_inference(self, req: Any) -> object:  # noqa: ANN401
        self.recorded.append(len(req.records))
        return object()

    async def list_stale_anchors(self, *_a: object, **_k: object) -> ListStaleAnchorsResponse:
        # The sweep's first graph question (ADR-167): nothing hidden here.
        return ListStaleAnchorsResponse()

    async def list_unplaced_anchors(self, *_a: object, **_k: object) -> ListUnplacedAnchorsResponse:
        # After the write (BR-3.1c): no anchor here waits for git to place it.
        return ListUnplacedAnchorsResponse()

    async def list_line_cutoffs(self, *_a: object, **_k: object) -> ListLineCutoffsResponse:
        # After the merges (BR-3.2): no fork and no merge here waits for git.
        return ListLineCutoffsResponse()

    async def sync_branches(self, *_a: object, **_k: object) -> SyncBranchesResponse:
        self.wrote += 1
        return SyncBranchesResponse(branches_upserted=3)

    async def get_branches(self, *_a: object, **_k: object) -> object:
        raise AssertionError("the pass must stop before it reads the graph's branches")


@contextlib.contextmanager
def _sweep(refs: list[BranchRef], *, asked: list[str] | None = None) -> Iterator[_Stub]:
    """Everything the sweep touches outside its own decision, faked at one boundary each."""
    stub = _Stub()

    async def _rank(*_a: object, **kw: Any) -> ParentGuess:
        if asked is not None:
            asked.append(str(kw["branch"].name))
        return ParentGuess("main", inferred=True, hops=1)

    async def _no_known(*_a: object, **_k: object) -> mod.KnownBranches:
        return mod.KnownBranches()

    async def _nothing(*_a: object, **_k: object) -> list[Any]:
        return []

    async def _no_content(*_a: object, **_k: object) -> ContentMergePass:
        return ContentMergePass()

    with patch.object(mod, "list_branches", AsyncMock(return_value=BranchReport(refs=refs))), \
         patch.object(mod, "repo_tree", lambda *_a, **_k: (Path("/nonexistent"), "")), \
         patch.object(mod, "build_reachability_index", AsyncMock(return_value=ReachabilityIndex())), \
         patch.object(mod, "is_shallow_clone", AsyncMock(return_value=False)), \
         patch.object(mod, "rank_parent", _rank), \
         patch.object(mod, "_known_branches", _no_known), \
         patch.object(mod, "_repair_parent_chains", AsyncMock()), \
         patch.object(mod, "first_parent_shas", AsyncMock(return_value=[])), \
         patch.object(mod, "_merges_from_forge", _nothing), \
         patch.object(mod, "_merges_from_git", _nothing), \
         patch.object(mod, "_merges_from_content", _no_content), \
         patch.object(mod, "_merges_from_vanished", _nothing), \
         patch.object(mod, "checked_out_branch", AsyncMock(return_value="")):
        yield stub


async def _run(stub: _Stub, refs: list[BranchRef], deadline: float | None) -> BranchSyncResult:
    """Both phases of one repository's pass, the way ``sync_project_branches`` runs them."""
    result = BranchSyncResult()
    written = await mod._write_branches(  # noqa: SLF001 — one repository, the unit under test
        stub,  # type: ignore[arg-type] — a structural double of the one stub method set used
        PID,
        RepoToSync(repo_id=REPO, name="r", default_branch="main"),
        {},
        result,
        "u-1",
        infer_deadline=deadline,
    )
    if written is not None:
        await mod._settle_merges(stub, PID, written, result)  # type: ignore[arg-type]  # noqa: SLF001
    return result


REFS = [
    BranchRef("main", "m1"),
    BranchRef("feat/a", "a1"),
    BranchRef("feat/b", "b1"),
    BranchRef("feat/c", "c1"),
]


class TestTheBudgetRanOut:
    async def test_the_repository_is_not_written(self) -> None:
        """A map missing parents overwrites real ones with nothing. Whole or not at all."""
        with _sweep(REFS) as stub:
            result = await _run(stub, REFS, deadline=float("-inf"))

        assert stub.wrote == 0
        assert result.repos_synced == 0

    async def test_it_says_how_many_it_did_not_reach(self) -> None:
        with _sweep(REFS) as stub:
            result = await _run(stub, REFS, deadline=float("-inf"))

        # `main` is the default branch: it has no parent to infer, so it is not pending.
        assert result.branches_pending == 3
        assert result.converged is False

    async def test_it_stops_asking_about_the_branches_it_left(self) -> None:
        """Not a timeout. Continuing would be killed by the activity's own budget, and a killed
        activity reports nothing — which is the state this whole change exists to end.

        The DEFAULT branch is still asked, and that costs no git process: the ranking returns
        before its first call for a branch that has no parent by construction. Asserting
        "asked nobody" would pin an implementation detail rather than the property."""
        asked: list[str] = []
        with _sweep(REFS, asked=asked) as stub:
            await _run(stub, REFS, deadline=float("-inf"))

        assert [name for name in asked if name != "main"] == [], (
            f"the inference was asked about {asked} after its budget ran out"
        )

    async def test_the_control_asks_about_all_of_them(self) -> None:
        """Without it, a sweep that asked about nothing at all would satisfy the assertion
        above and read as a working soft stop."""
        asked: list[str] = []
        with _sweep(REFS, asked=asked) as stub:
            await _run(stub, REFS, deadline=float("inf"))

        assert sorted(name for name in asked if name != "main") == [
            "feat/a", "feat/b", "feat/c",
        ]


class TestTheBudgetHeld:
    async def test_the_repository_is_written_and_the_pass_converges(self) -> None:
        """The control. Without it, a sweep that never wrote anything would satisfy every
        assertion above and read as a working soft stop."""
        with _sweep(REFS) as stub:
            result = await _run(stub, REFS, deadline=float("inf"))

        assert stub.wrote == 1
        assert result.branches_pending == 0
        assert result.converged is True

    async def test_no_deadline_at_all_behaves_as_an_unlimited_one(self) -> None:
        """A caller that passes none — every test and every path that predates the budget — must
        not suddenly stop inferring."""
        with _sweep(REFS) as stub:
            result = await _run(stub, REFS, deadline=None)

        assert stub.wrote == 1
        assert result.converged is True


class TestThePassSaysItIsAlive:
    """A thirty-minute activity that never heartbeats is a thirty-minute silence.

    Without one, Temporal learns a worker died only when `start_to_close` expires — so an
    orchestrator restarted two minutes into a sweep costs twenty-eight minutes of nothing
    before the pass is even rescheduled. With one, the same death is noticed in seconds.

    The beat carries what it is working on, which is the only progress signal a person
    watching a large sweep has: until the pass writes, nothing says which of twenty-five
    repositories it is chewing on.
    """

    async def test_it_beats_while_it_works(self) -> None:
        beats: list[Any] = []
        env = ActivityEnvironment()
        env.on_heartbeat = lambda *a: beats.append(a)

        with _sweep(REFS) as stub:
            await env.run(_run, stub, REFS, float("inf"))

        assert beats, (
            "the sweep ran a whole repository without a single heartbeat — a worker that "
            "dies here is invisible until the activity's own budget expires"
        )

    async def test_the_beat_names_what_it_is_on(self) -> None:
        """A beat nobody can read is only half of it: the details are what the Temporal UI
        shows, so they are the one progress report a long pass emits."""
        beats: list[Any] = []
        env = ActivityEnvironment()
        env.on_heartbeat = lambda *a: beats.append(a)

        with _sweep(REFS) as stub:
            await env.run(_run, stub, REFS, float("inf"))

        assert any(str(b) not in ("", "()") for b in beats), f"beats carry nothing: {beats}"
