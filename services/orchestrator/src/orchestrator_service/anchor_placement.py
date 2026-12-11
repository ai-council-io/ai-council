"""Where an anchor's work is on its line, when only git can say (ADR-233, BR-D1; BR-3.1c).

An anchor written over a clean tree takes, as its point, the first observation of its line's journal whose
tip holds the tree's HEAD (``uncommitted_over``). graph-service settles the HEAD an observation names
(``anchor_points.SETTLE_CYPHER``); a HEAD no observation names — committed locally and pushed under a later
tip, or a tree standing behind its line — needs ``merge-base``, and only the branch sweep holds the clone.
After the sweep's write, this module lists those anchors with the journal (``ListUnplacedAnchors``), asks git,
and sends back what it proved (``PlaceAnchors``), compare-and-set.

The search: within a run of observations each of which git proved a move forward from the one before, "holds
the work" is monotone, so the first holding observation is found by bisection; a run that does not hold it at
its end holds it nowhere. A move git did not prove forward (``unknown``, or not judged) starts a new run.

What it does NOT do:
- It never places on a guess. A HEAD the clone does not have (not pushed yet), a negative a shallow clone
  cannot prove, or a question past :data:`QUESTIONS_PER_PASS` leaves the anchor without a point, to be asked
  about again on the next sweep. In a shallow clone a negative is proven only the other way round: a tip that
  is an ancestor of the HEAD is older than it.
- It looks at the line's current epoch only: a point is never an observation of a history a force-push ended.
- It decides no visibility; nothing reads the point before BR-3.3.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from ai_council_proto.ai_council.graph.v1 import AnchorPlacement, ListUnplacedAnchorsRequest, PlaceAnchorsRequest
from ai_council_shared.branch_vocabulary import TIP_MOVE_FORWARD
from ai_council_shared.git_branches.ancestry import ANCESTOR, ANCESTRY_UNKNOWN, NOT_ANCESTOR, commit_ancestry

if TYPE_CHECKING:
    from pathlib import Path

    from ai_council_proto.ai_council.graph.v1 import GraphServiceStub, LineObservation, UnplacedLine

    from orchestrator_service.activities.sync_branches import BranchSyncResult, RepoToSync

logger = logging.getLogger(__name__)

__all__ = ["QUESTIONS_PER_PASS", "Clone", "Found", "first_holding", "holds", "place_anchor_points"]

#: The most git questions one repository's placement asks in one pass. A question is one ``merge-base``
#: (two in a shallow clone); a pass places each distinct HEAD in about log2 of its line's journal. What is
#: left over is asked on the next pass — said in the journal, never dropped.
QUESTIONS_PER_PASS = 400

#: Does the tip with this sha hold the work? One of git's three answers (``ancestry``).
Ask = Callable[[str], Awaitable[str]]


@dataclass(frozen=True)
class Found:
    """The first observation holding the work: ``seq`` 0 — none holds it yet; ``decided`` False — git could
    not say, and the anchor waits for the next pass."""

    seq: int = 0
    sha: str = ""
    decided: bool = True


_UNDECIDED = Found(decided=False)


@dataclass(frozen=True)
class Clone:
    """The repository's clone as the sweep holds it: where, whether its history is truncated, and how the
    activity says it is alive."""

    repo_dir: Path
    shallow: bool
    beat: Callable[[str], None]


async def holds(repo_dir: Path, work: str, tip: str, *, shallow: bool) -> str:
    """Is ``work`` in ``tip``'s history — ANCESTOR, NOT_ANCESTOR, or ANCESTRY_UNKNOWN.

    A shallow clone cannot prove a negative directly; it can prove ``tip`` is an ancestor of ``work``, and a
    commit strictly newer than a tip is not in it.
    """
    verdict = (await commit_ancestry(repo_dir, work, tip, shallow=shallow)).verdict
    if verdict != ANCESTRY_UNKNOWN or not shallow:
        return verdict
    back = (await commit_ancestry(repo_dir, tip, work, shallow=shallow)).verdict
    return NOT_ANCESTOR if back == ANCESTOR else ANCESTRY_UNKNOWN


def runs(observations: Sequence[LineObservation]) -> list[list[LineObservation]]:
    """The journal cut where git did not vouch that a tip grew out of the one before it."""
    cut: list[list[LineObservation]] = []
    for observation in observations:
        if cut and observation.move == TIP_MOVE_FORWARD:
            cut[-1].append(observation)
        else:
            cut.append([observation])
    return cut


async def _first_in_run(run: list[LineObservation], ask: Ask) -> Found:
    """Bisection over a run whose last observation holds the work."""
    low, high = 0, len(run) - 1
    while low < high:
        middle = (low + high) // 2
        verdict = await ask(run[middle].sha)
        if verdict == ANCESTRY_UNKNOWN:
            return _UNDECIDED
        if verdict == ANCESTOR:
            high = middle
        else:
            low = middle + 1
    return Found(seq=run[high].seq, sha=run[high].sha)


async def first_holding(observations: Sequence[LineObservation], ask: Ask) -> Found:
    """The first observation, in the server's order, whose tip holds the work."""
    for run in runs(observations):
        verdict = await ask(run[-1].sha)
        if verdict == ANCESTRY_UNKNOWN:
            return _UNDECIDED
        if verdict == ANCESTOR:
            return await _first_in_run(run, ask)
    return Found()


@dataclass
class _Pass:
    """One repository's placement: the questions left, and what became of each entry."""

    clone: Clone
    left: int = QUESTIONS_PER_PASS
    placements: list[AnchorPlacement] = field(default_factory=list)
    not_yet: int = 0
    undecided: int = 0

    def asking(self, branch: str, over: str) -> Ask:
        async def ask(tip: str) -> str:
            if self.left <= 0:
                return ANCESTRY_UNKNOWN
            self.left -= 1
            self.clone.beat(f"anchor points: is {over[:12]} on {branch} at {tip[:12]}")
            return await holds(self.clone.repo_dir, over, tip, shallow=self.clone.shallow)
        return ask

    async def decide(self, line: UnplacedLine) -> None:
        for work in line.works:
            found = await first_holding(line.observations, self.asking(line.branch, work.over))
            if found.seq:
                self.placements.append(AnchorPlacement(
                    branch=line.branch, over=work.over, seq=found.seq, sha=found.sha, entry_fqns=work.entry_fqns,
                ))
            elif found.decided:
                self.not_yet += len(work.entry_fqns)
            else:
                self.undecided += len(work.entry_fqns)


async def place_anchor_points(
    stub: GraphServiceStub, project_id: str, repo: RepoToSync, result: BranchSyncResult, clone: Clone,
) -> None:
    """Place the anchors of this repository only git can place. Run after the sweep's write, which numbered the
    tips; a failure costs the points of this pass, never the branch write, and is named in ``errors``."""
    where = repo.name or "."
    try:
        listing = await stub.list_unplaced_anchors(
            ListUnplacedAnchorsRequest(project_id=project_id, repo_id=repo.repo_id),
        )
        work = _Pass(clone)
        for line in listing.lines:
            await work.decide(line)
        placed = changed = 0
        if work.placements:
            answer = await stub.place_anchors(
                PlaceAnchorsRequest(project_id=project_id, repo_id=repo.repo_id, placements=work.placements),
            )
            placed, changed = answer.placed, answer.changed_since_listed
    except Exception as exc:  # noqa: BLE001 — the points must not cost the branch write
        result.errors.append(f"{where}: anchor points git can place were not placed: {exc}")
        logger.warning("placing anchor points failed for repo %s of project %s", where, project_id, exc_info=True)
        return
    if listing.lines:
        logger.info(
            "anchor points for %s: %d placed by git, %d not in any tip yet, %d undecided%s, %d changed since listed",
            where, placed, work.not_yet, work.undecided,
            " (out of questions this pass)" if work.left <= 0 else "", changed,
        )
