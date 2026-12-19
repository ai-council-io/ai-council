"""Where each branch left each of its ancestors, and when each merge reached its target (ADR-233, BR-D2; BR-3.2).

Both are numbers of a line's journal of observations (``graph_service.domain.line_journal``), never clocks:

- **A fork.** For a live branch X and each line L on its ``BRANCHED_FROM`` chain, ``F = merge-base(X, L)``;
  the fork is the first observation of L whose tip holds F (``seq``), and whether F IS that tip (``is_tip``).
  Each ancestor is asked directly, not through the chain: a parent that merged the grandparent after X was cut
  has a newer fork with it than X has.
- **A merge.** The first observation of the target whose tip holds the merge — the merge commit when the
  merge carries one, the source's tip otherwise (a fast-forward, or a merge git found by ancestry).
- **A reader's base.** ``merge-base(HEAD, default branch)`` a reader sent that no observation names as its tip
  (``graph_service.domain.reader_bases``): the first observation holding it. Asked first — a reader waits for it.

graph-service lists what moved since it last recorded an answer (``ListLineCutoffs``), this module asks git in
the sweep's clone, and sends back what it found (``RecordLineCutoffs``), compare-and-set. Run after the sweep's
last merge write of the repository, so a merge found in the same pass is asked about in it.

What it does NOT do:
- It never answers on a guess. A merge-base a shallow clone cannot vouch for (none found, or a commit whose
  parents the clone does not hold) is recorded as UNKNOWN with the reason, and asked again in later sweeps.
  It does not deepen the clone: the sweep's clone is shared, and a fetch inside the sweep's activity is the
  shape of ADR-115's incident.
- It looks at the line's current epoch only: an observation of a history a force-push ended is never a fork.
- It decides no visibility; the rule that reads these numbers is BR-3.3.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING

from ai_council_proto.ai_council.graph.v1 import (
    BaseAnswer,
    ForkAnswer,
    ListLineCutoffsRequest,
    MergeAnswer,
    RecordLineCutoffsRequest,
    RecordLineCutoffsResponse,
)
from ai_council_shared.branch_vocabulary import SHALLOW_HISTORY_REASON
from ai_council_shared.git_branches.ancestry import ANCESTRY_UNKNOWN
from ai_council_shared.git_branches.reachability import shallow_boundaries
from ai_council_shared.git_branches.runner import run_git

from orchestrator_service.anchor_placement import Found, first_holding, holds

if TYPE_CHECKING:
    from pathlib import Path

    from ai_council_proto.ai_council.graph.v1 import (
        BaseQuestion,
        ForkQuestion,
        GraphServiceStub,
        LineJournal,
        ListLineCutoffsResponse,
        MergeQuestion,
    )

    from orchestrator_service.activities.sync_branches import BranchSyncResult, RepoToSync
    from orchestrator_service.anchor_placement import Ask, Clone

logger = logging.getLogger(__name__)

__all__ = ["CUTOFF_QUESTIONS_PER_PASS", "LineFork", "line_fork", "settle_line_cutoffs"]

#: The most git questions one repository's cutoffs ask in one pass: a merge-base per fork, then about log2 of
#: the line's journal per answer. What is left is asked on the next pass — said in the journal, never dropped.
CUTOFF_QUESTIONS_PER_PASS = 600


@dataclass(frozen=True)
class LineFork:
    """``merge-base`` of two tips, or why there is none the clone can vouch for (``sha`` empty)."""

    sha: str = ""
    reason: str = ""


async def line_fork(repo_dir: Path, branch_tip: str, line_tip: str, *, shallow: bool) -> LineFork:
    """Where ``branch_tip`` left ``line_tip``'s history.

    In a shallow clone a merge-base whose parents the clone does not hold is a question about depth, not an
    answer: an older common ancestor may hide behind it. A root commit reads the same way there, and is refused
    with it — the conservative side.
    """
    boundaries = await shallow_boundaries(repo_dir) if shallow else frozenset()
    return await _line_fork(repo_dir, branch_tip, line_tip, boundaries)


async def _line_fork(repo_dir: Path, branch_tip: str, line_tip: str, boundaries: frozenset[str]) -> LineFork:
    rc, stdout, stderr = await run_git(repo_dir, "merge-base", branch_tip, line_tip)
    sha = stdout.strip() if rc == 0 else ""
    if not sha:
        if boundaries:
            return LineFork(reason=(
                f"{SHALLOW_HISTORY_REASON} git could not find where {branch_tip[:12]} left {line_tip[:12]}"
            ))
        return LineFork(reason=(
            f"{branch_tip[:12]} and {line_tip[:12]} share no history: {stderr or 'git found no merge base'}"
        ))
    if boundaries and sha not in (branch_tip, line_tip):
        rc, walked, _ = await run_git(repo_dir, "rev-list", branch_tip, line_tip, f"^{sha}")
        if rc or sha in boundaries or not boundaries.isdisjoint(walked.splitlines()):
            return LineFork(reason=f"{SHALLOW_HISTORY_REASON} git could not confirm the merge base {sha[:12]}")
    return LineFork(sha=sha)


@dataclass
class _Pass:
    """One repository's cutoffs: the questions left, and the answers to send."""

    clone: Clone
    journals: dict[str, LineJournal]
    boundaries: frozenset[str] = frozenset()
    left: int = CUTOFF_QUESTIONS_PER_PASS
    forks: list[ForkAnswer] = field(default_factory=list)
    merges: list[MergeAnswer] = field(default_factory=list)
    bases: list[BaseAnswer] = field(default_factory=list)
    deferred: int = 0

    def asking(self, line: str, work: str) -> Ask:
        async def ask(tip: str) -> str:
            if self.left <= 0:
                return ANCESTRY_UNKNOWN
            self.left -= 1
            self.clone.beat(f"line cutoffs: is {work[:12]} on {line} at {tip[:12]}")
            return await holds(self.clone.repo_dir, work, tip, shallow=self.clone.shallow)
        return ask

    async def first_holding(self, line: str, work: str) -> tuple[Found, str]:
        """The first observation of ``line`` holding ``work``, or why there is none to record. An empty reason
        with an undecided answer means the pass ran out of questions — nothing is recorded."""
        found = await first_holding(self.journals[line].observations, self.asking(line, work))
        if found.seq:
            return found, ""
        if not found.decided:
            return found, "" if self.left <= 0 else f"git could not say which observation of {line} holds {work[:12]}"
        return found, f"no observation of {line} in its current epoch holds {work[:12]}"

    async def fork(self, question: ForkQuestion) -> None:
        journal = self.journals.get(question.line)
        if journal is None or self.left <= 0:
            self.deferred += 1
            return
        self.left -= 1
        self.clone.beat(f"line cutoffs: where {question.branch} left {question.line}")
        fork = await _line_fork(self.clone.repo_dir, question.branch_tip, journal.tip_sha, self.boundaries)
        found, reason = (Found(decided=False), fork.reason) if not fork.sha else await self.first_holding(
            question.line, fork.sha,
        )
        if self.clone.shallow and fork.sha and not found.decided and reason:
            reason = f"{SHALLOW_HISTORY_REASON} {reason}"
        if not found.seq and not reason:
            self.deferred += 1
            return
        self.forks.append(ForkAnswer(
            branch=question.branch, branch_tip=question.branch_tip, line=question.line,
            line_seq=question.line_seq, fork_sha=fork.sha, seq=found.seq, sha=found.sha, unknown=reason,
        ))

    async def merge(self, question: MergeQuestion) -> None:
        if question.target not in self.journals or self.left <= 0:
            self.deferred += 1
            return
        found, reason = await self.first_holding(question.target, question.work)
        if not found.seq and not reason:
            self.deferred += 1
            return
        self.merges.append(MergeAnswer(
            source_fqn=question.source_fqn, target=question.target, target_seq=question.target_seq,
            seq=found.seq, sha=found.sha, unknown=reason,
        ))

    async def base(self, question: BaseQuestion) -> None:
        if question.line not in self.journals or self.left <= 0:
            self.deferred += 1
            return
        found, reason = await self.first_holding(question.line, question.sha)
        if not found.seq and not reason:
            self.deferred += 1
            return
        self.bases.append(BaseAnswer(
            line=question.line, base_sha=question.sha, line_seq=question.line_seq, seq=found.seq, sha=found.sha,
            unknown=reason,
        ))

    async def answer(self, listing: ListLineCutoffsResponse) -> None:
        """Ask git about everything listed: readers' bases first — a reader waits for them — then forks, merges."""
        for base in listing.bases:
            await self.base(base)
        for fork in listing.forks:
            await self.fork(fork)
        for merge in listing.merges:
            await self.merge(merge)

    async def send(self, stub: GraphServiceStub, project_id: str, repo_id: str) -> RecordLineCutoffsResponse:
        """What the graph took of the answers; nothing is sent when there is nothing to record."""
        if not (self.forks or self.merges or self.bases):
            return RecordLineCutoffsResponse()
        return await stub.record_line_cutoffs(RecordLineCutoffsRequest(
            project_id=project_id, repo_id=repo_id, forks=self.forks, merges=self.merges, bases=self.bases,
        ))

    def log(self, where: str, taken: RecordLineCutoffsResponse) -> None:
        logger.info(
            "line cutoffs for %s: %d fork(s), %d merge(s) and %d reader base(s) recorded (%d unknown), %d left for "
            "the next pass%s, %d changed since listed",
            where, taken.forks_recorded, taken.merges_recorded, taken.bases_recorded,
            sum(1 for a in [*self.forks, *self.merges, *self.bases] if a.unknown), self.deferred,
            " (out of questions this pass)" if self.left <= 0 else "", taken.changed_since_listed,
        )


async def settle_line_cutoffs(
    stub: GraphServiceStub, project_id: str, repo: RepoToSync, result: BranchSyncResult, clone: Clone,
) -> None:
    """Record where this repository's branches left their ancestors, when its merges reached their targets and
    where its readers' bases stand. A failure costs this pass's cutoffs, never the branch write, and is named in
    ``errors``."""
    where = repo.name or "."
    try:
        listing = await stub.list_line_cutoffs(ListLineCutoffsRequest(project_id=project_id, repo_id=repo.repo_id))
        boundaries = await shallow_boundaries(clone.repo_dir)
        work = _Pass(replace(clone, shallow=bool(boundaries)), {j.line: j for j in listing.journals}, boundaries)
        await work.answer(listing)
        if boundaries != await shallow_boundaries(clone.repo_dir):
            result.errors.append(f"{where}: clone depth changed while finding line cutoffs")
            return
        taken = await work.send(stub, project_id, repo.repo_id)
    except Exception as exc:  # noqa: BLE001 — the cutoffs must not cost the branch write
        result.errors.append(f"{where}: where branches left their lines was not recorded: {exc}")
        logger.warning("settling line cutoffs failed for repo %s of project %s", where, project_id, exc_info=True)
        return
    if listing.forks or listing.merges or listing.bases:
        work.log(where, taken)
