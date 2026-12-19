"""One read of the commit graph per repository, and the bounds parent inference takes
from it instead of asking git per candidate (ADR-096)."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from ai_council_shared.git_branches.ancestry import tips_containing
from ai_council_shared.git_branches.refs import BranchRef
from ai_council_shared.git_branches.runner import run_git, spawn_git
from ai_council_shared.subprocess_reap import reaped
from ai_council_shared.work_allowance import bounded_timeout

logger = logging.getLogger(__name__)


#: How long the ONE graph read behind a :class:`ReachabilityIndex` may take, in seconds.
#:
#: Its own number, not ``GIT_TIMEOUT_SECONDS``: that bounds one cheap question, while this read
#: walks every commit the branches reach. Measured 2026-09-17 on the largest repository in
#: production (huge-crm: 2 579 distinct branch tips, 11 820 commits reachable from them, 1 715 tags
#: beside) at about one second. Generous on purpose: a build that runs out costs every inference
#: of the pass its pruning — the answers stay the same and every branch takes the per-pair road.
REACHABILITY_INDEX_TIMEOUT_SECONDS = 120.0


@dataclass(frozen=True)
class ReachabilityIndex:
    """Which branch tips reach which commits, read out of the commit graph in one pass.

    What it does NOT do, before what it does:

    * **It knows only the tips it was built from.** A tip outside it — a branch that moved after
      the build, a candidate listed from somewhere else — cannot be answered from it, and every
      question involving such a tip goes to git instead (:meth:`knows`). A stale index therefore
      costs time, never an answer.
    * **It does not rebuild itself.** Whoever holds the refs builds it once per repository per pass
      (:func:`build_reachability_index`) and hands the same object to every question. There is
      deliberately no cache behind it: the single module-level slot it replaced was keyed on the
      exact candidate set, and the sweep's cycle repair asks with the cycle's members left out, so
      every repair question missed the slot and re-read the whole graph (2026-09-16: 1 974
      re-inferences over 865 branches, 64% of a cold pass).
    * **An unavailable index says why** (``unavailable_reason``). Callers take the per-pair road,
      which is slower and identical; the sweep reports the reason in its journal.

    ``groups`` maps a reach-set — a bitmask over the tips — to how many commits have exactly that
    set of tips reaching them. Commits themselves are dropped: nothing asks WHICH commit, only how
    many, and a long shared trunk collapses into one entry (a 30 000-entry scan per branch becomes a
    few hundred on ``big-crm``). A narrower candidate set is a MASK over these bits, never a
    new read.
    """

    #: tip sha -> its bit. Several branches may sit on one commit and share it.
    bit_of: dict[str, int] = field(default_factory=dict)
    #: A reach-set -> how many commits have exactly that set of tips reaching them.
    groups: dict[int, int] = field(default_factory=dict)
    #: tip sha -> the tips that reach IT. Kept for the tips alone, which is all
    #: :func:`_downstream_from_index` needs.
    reach_of_tip: dict[str, int] = field(default_factory=dict)
    #: Empty = built. Otherwise the named reason nothing could be built.
    unavailable_reason: str = ""
    boundary_masks: frozenset[int] = frozenset()
    boundary_shas: frozenset[str] = frozenset()
    reachable_boundaries: frozenset[str] = frozenset()

    @property
    def available(self) -> bool:
        return not self.unavailable_reason

    @classmethod
    def unavailable(cls, reason: str, boundaries: frozenset[str] = frozenset()) -> ReachabilityIndex:
        """An index that answers nothing, and says why."""
        return cls(
            unavailable_reason=reason or "the reachability index was not built",
            boundary_shas=boundaries, reachable_boundaries=boundaries,
        )

    def knows(self, *tips: str) -> bool:
        """Whether every one of these tips was part of the build."""
        return self.available and all(tip in self.bit_of for tip in tips)


async def shallow_boundaries(repo_dir: Path) -> frozenset[str]:
    rc, path, _ = await run_git(repo_dir, "rev-parse", "--path-format=absolute", "--git-path", "shallow")
    if rc or not path.strip():
        return frozenset()
    try:
        return frozenset(Path(path.strip()).read_text(encoding="ascii").split())
    except FileNotFoundError:
        return frozenset()


def _index_from_graph(
    lines: Iterable[str], tips: Sequence[str], boundaries: frozenset[str] = frozenset(),
) -> ReachabilityIndex:
    """The index for ``tips`` from ``rev-list --topo-order --parents`` output.

    ``--topo-order`` lists every commit before any of its ancestors, so one forward pass can push
    each commit's bits onto its parents and never revisit. Without it the order is by date, and a
    back-dated commit would be visited after its own child.

    Commits no tip reaches keep an empty reach-set and join no group — which is why a walk over
    every ref (tags included) and a walk over the branch tips alone give the same index
    (``test_reachability_index.py`` holds that against a repository with tags).
    """
    bit_of: dict[str, int] = {}
    for position, tip in enumerate(dict.fromkeys(tip for tip in tips if tip)):
        bit_of[tip] = 1 << position
    reach: dict[str, int] = {}
    for line in lines:
        parts = line.split()
        if not parts:
            continue
        commit = parts[0]
        bits = reach.get(commit, 0) | bit_of.get(commit, 0)
        reach[commit] = bits
        if not bits:
            continue
        for parent in parts[1:]:
            reach[parent] = reach.get(parent, 0) | bits

    groups: dict[int, int] = {}
    for bits in reach.values():
        if bits:
            groups[bits] = groups.get(bits, 0) + 1
    return ReachabilityIndex(
        bit_of=bit_of,
        groups=groups,
        reach_of_tip={tip: reach.get(tip, 0) for tip in bit_of},
        boundary_masks=frozenset(reach[sha] for sha in boundaries if reach.get(sha)),
        boundary_shas=boundaries,
        reachable_boundaries=frozenset(sha for sha in boundaries if reach.get(sha)),
    )


async def build_reachability_index(
    repo_dir: Path, refs: Sequence[BranchRef],
) -> ReachabilityIndex:
    """Read the commit graph once for every branch tip of ``refs``.

    Fed the tips on stdin rather than walking ``--all``: the branches are the only refs any
    question here is about, and a repository carrying 1 715 tags beside 2 579 branch tips (huge-crm)
    would otherwise walk history no answer uses. The answers are identical either way — pinned by
    ``test_reachability_index.py`` on a repository whose tags reach commits no branch does.

    Never raises: a failure is an index that says why (``unavailable_reason``), with the time
    budget named when the read ran out of it.
    """
    tips = sorted({ref.tip_sha for ref in refs if ref.tip_sha})
    if not tips:
        return ReachabilityIndex.unavailable("the repository has no branch tips to index")
    boundaries = await shallow_boundaries(repo_dir)
    graph, reason = await _read_commit_graph(repo_dir, tips)
    if reason:
        return ReachabilityIndex.unavailable(reason, boundaries)
    return _index_from_graph(graph.splitlines(), tips, boundaries)


async def _read_commit_graph(repo_dir: Path, tips: Sequence[str]) -> tuple[str, str]:
    try:
        proc = await spawn_git(
            "-C", str(repo_dir), "rev-list", "--topo-order", "--parents", "--stdin",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except OSError as exc:
        logger.warning("git is not runnable for %s", repo_dir, exc_info=True)
        return "", f"git rev-list could not be started for the reachability index: {exc}"
    budget = bounded_timeout(REACHABILITY_INDEX_TIMEOUT_SECONDS)
    async with reaped(proc):
        try:
            out, err = await asyncio.wait_for(
                proc.communicate(("\n".join(tips) + "\n").encode()), timeout=budget,
            )
        except TimeoutError:
            logger.warning(
                "the reachability index of %s timed out after %ss", repo_dir, budget,
            )
            return "", f"git rev-list timed out after {budget}s reading the commit graph of {len(tips)} branch tips"
    if proc.returncode:
        detail = err.decode("utf-8", errors="replace").strip() or "no message"
        return "", f"git rev-list failed reading the commit graph (exit {proc.returncode}): {detail}"
    return out.decode("utf-8", errors="replace"), ""


def _lower_bounds(
    index: ReachabilityIndex, branch_tip: str, candidates: list[BranchRef],
) -> dict[str, int] | None:
    """For each candidate, a number its true distance can never fall below.

    ``|A(B) \\ A(C)|`` — the commits this branch has that the candidate does not
    — is that number. The distance the ranking uses counts from the MERGE-BASE
    instead, and the merge-base is a common ancestor, so everything it reaches is
    reachable from the candidate too. Hence ``|A(B) \\ A(C)| <= distance``,
    always, with equality wherever there is a single merge-base.

    That inequality is the whole licence to skip a candidate unasked, and it is
    the same inequality whose EQUALITY does not always hold — collapsing the
    ranking onto this cheaper metric moved 15 of 747 real parents when it was
    tried on 2026-08-04. A bound is sound where a substitute is not.

    ``None`` when this branch is not in the index, which leaves the caller to
    ask git per pair exactly as before.
    """
    own_bit = index.bit_of.get(branch_tip)
    if not own_bit:
        return None

    names_at_bit: dict[int, list[str]] = {}
    wanted = 0
    for candidate in candidates:
        bit = index.bit_of.get(candidate.tip_sha, 0)
        if not bit:
            continue
        wanted |= bit
        names_at_bit.setdefault(bit.bit_length() - 1, []).append(candidate.name)

    bounds = {c.name: 0 for c in candidates}
    for bits, count in index.groups.items():
        if not bits & own_bit:
            continue
        # Count against the candidates MISSING this group rather than the ones
        # holding it. A shared trunk is reached by everyone, so it contributes
        # nothing and costs nothing; a group of the branch's own commits is
        # missing from nearly everyone, but there are only a few such groups.
        # The naive direction is the mirror image and pays the trunk's price on
        # every branch — 556 million operations a sweep instead of a million.
        missing = wanted & ~bits
        while missing:
            lowest = missing & -missing
            for name in names_at_bit.get(lowest.bit_length() - 1, ()):
                bounds[name] += count
            missing ^= lowest
    return bounds


def _downstream_from_index(index: ReachabilityIndex, tip: str) -> set[str]:
    """The same answer as :func:`_downstream_tips`, out of the index.

    ``reach_of_tip[tip]`` is by construction the set of tips that can reach this
    commit — which is exactly "the branches that already contain it". Asking git
    instead cost 123.8 ms a branch, 93.3 s of a 346 s sweep (2026-08-04), for a
    fact the graph read had already established.

    Only candidate tips appear, where git would also list tags and refs nobody
    asked about. That is the narrower and the wanted answer: the caller checks
    candidates against this set and nothing else.
    """
    bits = index.reach_of_tip.get(tip, 0)
    if not bits:
        return set()
    return {other for other, bit in index.bit_of.items() if bits & bit}


async def _downstream_tips(repo_dir: Path, tip: str) -> set[str]:
    """Tips of the refs whose history already contains *tip*.

    The fallback for when no reachability index could be built; see
    :func:`_downstream_from_index`, which answers the same question for free.

    An empty set on failure. That widens the bound back to what it was, which
    costs probes and never an answer.
    """
    return await tips_containing(repo_dir, tip) or set()


def _is_refused_as_downstream(
    candidate: BranchRef,
    *,
    branch_tip: str,
    downstream: set[str],
    default_branch: str,
) -> bool:
    """Whether :func:`infer_parent` will refuse *candidate* as downstream.

    The same three conditions the guard inside the walk applies, stated once so
    the bound and the walk cannot drift apart:

    * the candidate contains this branch whole — which is exactly what makes the
      merge-base the branch's own tip, and so ``distance == 0``;
    * it has moved on by itself — given containment, that is precisely having a
      different tip, which is what ``candidate_ahead > 0`` measures;
    * it is not the default branch, where merging in is the ordinary end of a
      branch rather than evidence about its origin.
    """
    return (
        candidate.tip_sha in downstream
        and candidate.tip_sha != branch_tip
        and candidate.name != default_branch
    )


async def _distance_floor(
    repo_dir: Path, tip: str, candidate_tips: list[str], *, index: ReachabilityIndex,
) -> int | None:
    """Fewest commits any candidate can leave this branch ahead by, or None.

    ``git rev-list --count <tip> --not <every candidate>`` counts the commits of
    this branch that NO candidate reaches. Each individual distance
    ``|B \\ C|`` contains that set, so this is a lower bound on all of them at
    once, for the price of one process.

    That bound is what makes the scan skippable: a candidate reaching it is the
    minimum, and :func:`infer_parent` walks candidates in the rank's own order,
    so the first one to reach it is the winner outright. It is only a BOUND, not
    the minimum itself — a branch that merged two others has commits reachable
    from one candidate and not the other, so the union is strictly smaller than
    every individual difference. Treating the floor as the answer would be
    wrong; treating it as a stopping condition is not.

    None when git cannot answer (an unreadable repository, a collected object).
    The caller then walks every candidate, exactly as before — a missing floor
    costs time, never correctness.

    Counted from ``index`` when it knows this tip and every candidate's: the commits
    reachable from ``tip`` whose reach-set holds no candidate bit are exactly what
    ``rev-list --not`` counts. Measured on prod huge-crm (2026-09-17) the git form cost
    0.26 s a branch, eleven minutes of every pass; the index form costs no process.
    A tip the index does not know sends the question to git.
    """
    if not tip or not candidate_tips:
        return None
    if index.knows(tip, *candidate_tips):
        own = index.bit_of[tip]
        mask = 0
        for candidate in candidate_tips:
            mask |= index.bit_of[candidate]
        return sum(
            count for bits, count in index.groups.items()
            if bits & own and not bits & mask
        )
    rc, out, _ = await run_git(
        repo_dir, "rev-list", "--count", tip, "--not", *candidate_tips,
    )
    if rc != 0:
        return None
    try:
        return int(out.strip() or "0")
    except ValueError:
        return None
