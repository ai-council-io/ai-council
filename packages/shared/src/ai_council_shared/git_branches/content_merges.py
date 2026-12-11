"""Merges git does not record: a branch whose changes reached a target by squash or
cherry-pick, found by patch-id, with a per-commit memory of patch-ids."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
import os
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from ai_council_shared.git_branches.refs import BranchRef
from ai_council_shared.git_branches.runner import run_git, spawn_git
from ai_council_shared.subprocess_reap import reap, reaped
from ai_council_shared.work_allowance import bounded_timeout

logger = logging.getLogger(__name__)


#: How many commits one patch-id pipeline diffs.
#:
#: Small enough that one pipeline is a short, bounded step the branch sweep can announce before
#: it starts (the sweep beats between chunks and never during one), large enough that git's
#: per-process cost does not dominate. Measured on the production clone of ``big-crm``
#: (2026-09-25): 120 commits in chunks of 30 took 4.5 s — one chunk 4.1 s because it held a heavy
#: commit, the other three 0.1-0.2 s each.
_PATCH_ID_CHUNK = 64


#: How long ONE patch-id pipeline may run, in seconds.
#:
#: PUBLIC because the branch sweep's heartbeat window is the cap this must stay under, and the
#: relation is pinned where both are in view (``tests/unit/test_orchestrator/
#: test_activity_budget_deadlines.py``). The sweep announces a chunk before it runs and cannot
#: speak during it, so a chunk allowed to outlast ``SWEEP_HEARTBEAT`` loses to Temporal: the
#: pass is killed as dead ("activity Heartbeat timeout"), where this wait should have ended, the
#: candidate been named unchecked, and the pass gone on. The whole-range pipeline this replaced
#: was allowed 900 s inside a 600 s window, and that is how it went (ADR-168).
#:
#: ``bounded_timeout`` applies on top: inside an activity the time left can only shorten it.
PATCH_ID_CHUNK_TIMEOUT_SECONDS = 120.0


#: What a commit or a patch-id looks like: a SHA-1 id, or a SHA-256 one in a repository using
#: that object format. Anything else found in the memory file is damage (:meth:`PatchIds.load`).
_OBJECT_ID = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")


#: The layout of the patch-id memory file. Bumped by hand when the FILE format changes; what the
#: stored patch-ids MEAN is carried separately, derived from the diff options
#: (:func:`patch_id_file_name`).
_PATCH_ID_FILE_FORMAT = "v1"


#: Options that pin the diff to what patch-id equivalence means, independent of
#: whoever configured the clone:
#:
#: * ``--no-renames`` — rename detection rewrites a rename into a similarity
#:   header, which changes the patch-id (verified: the same commit hashes to two
#:   different ids with and without it). Both sides here are computed with these
#:   same options, so the VALUE does not have to match anything external. What
#:   the flag buys is that it cannot vary: ``diff.renames`` is on by default in
#:   modern git and configurable per clone, and detection is a similarity
#:   heuristic — a change could be seen as a rename in the original commit and
#:   not in its re-application, which would silently lose a real merge.
#: * ``--format=commit %H`` — ``git patch-id`` takes the commit it is describing
#:   from a line beginning ``commit``. The default format also prints the commit
#:   MESSAGE, whose text could begin that way; this prints the header and
#:   nothing else, which is both unambiguous and smaller to pipe.
#: * ``--no-color``/``--no-ext-diff``/``--no-textconv`` — a configured pager,
#:   external differ or textconv filter would otherwise change the bytes.
#:
#: They are also what a remembered patch-id MEANS: :func:`patch_id_file_name` is derived from
#: them, so other options start another memory instead of reusing answers computed under these.
_PATCH_ID_LOG_OPTIONS = (
    "--no-merges", "--no-renames", "-p",
    "--no-color", "--no-ext-diff", "--no-textconv", "--format=commit %H",
)


def patch_id_file_name() -> str:
    """The patch-id memory's file name: its layout, and the options its patch-ids were diffed with.

    Derived rather than versioned by hand. A patch-id is comparable only with one computed under
    the same diff options, and a bump somebody has to remember is the bump that gets forgotten —
    old answers would then be compared with new ones, and every verdict built on them would be
    wrong with nothing to say so.
    """
    digest = hashlib.sha256("\n".join(_PATCH_ID_LOG_OPTIONS).encode()).hexdigest()[:12]
    return f"patch-ids-{_PATCH_ID_FILE_FORMAT}-{digest}.tsv"


async def _diff_patch_ids(repo_dir: Path, commits: Sequence[str]) -> dict[str, str] | None:
    """The stable patch-id of each commit asked about, ``""`` for one whose diff is empty.

    ``git log --no-walk`` over exactly these commits, piped into ``git patch-id --stable``: two
    processes joined by a real pipe, because a chunk of diffs can run to megabytes and holding it
    in memory to hand it on serves nothing. A commit git printed no patch-id for has an empty
    diff — asked and answered, not missing.

    ``None`` means git could not answer for this chunk at all: not runnable, failed, or out of
    :data:`PATCH_ID_CHUNK_TIMEOUT_SECONDS`. Never a partial answer — a chunk that died half-way
    would otherwise report its unreached commits as empty diffs, which reads as "nothing of its
    own" and turns a failure into a verdict.
    """
    if not commits:
        return {}
    read_fd, write_fd = os.pipe()
    try:
        producer = await spawn_git(
            "-C", str(repo_dir), "log", "--no-walk=unsorted", *_PATCH_ID_LOG_OPTIONS, *commits,
            stdout=write_fd, stderr=asyncio.subprocess.DEVNULL,
        )
    except OSError:
        os.close(read_fd)
        logger.warning("git is not runnable for %s", repo_dir, exc_info=True)
        return None
    finally:
        # The consumer only ever sees EOF once this end is closed here.
        os.close(write_fd)

    try:
        consumer = await spawn_git(
            "patch-id", "--stable",
            stdin=read_fd, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
    except OSError:
        await reap(producer)
        logger.warning("git is not runnable for %s", repo_dir, exc_info=True)
        return None
    finally:
        os.close(read_fd)

    async with reaped(consumer, producer):
        try:
            stdout_bytes, _ = await asyncio.wait_for(
                consumer.communicate(),
                timeout=bounded_timeout(PATCH_ID_CHUNK_TIMEOUT_SECONDS),
            )
            await asyncio.wait_for(
                producer.wait(), timeout=bounded_timeout(PATCH_ID_CHUNK_TIMEOUT_SECONDS),
            )
        except TimeoutError:
            logger.warning(
                "patch-ids of %d commit(s) were not computed within %.0f s in %s",
                len(commits), PATCH_ID_CHUNK_TIMEOUT_SECONDS, repo_dir,
            )
            return None
    if producer.returncode or consumer.returncode:
        return None
    answered = dict.fromkeys(commits, "")
    for line in stdout_bytes.decode("utf-8", errors="replace").splitlines():
        patch_id, _, commit = line.strip().partition(" ")
        if patch_id and commit in answered:
            answered[commit] = patch_id
    return answered


class PatchIds:
    """Commit → stable patch-id, every commit diffed at most once (ADR-168).

    **What this does NOT do.** It does not know which commits a repository still holds: it grows
    by every commit it is asked about and is never pruned, so it is bounded by the repository's
    history rather than by its live branches — about 80 bytes a commit on disk. It does not keep a
    commit on a shallow clone's BOUNDARY (see :meth:`resolve`). It never holds a partial answer: a
    chunk git could not finish leaves every commit in it unknown, to be asked again.

    **Why it exists.** ``git cherry`` compares a branch's own commits with the target's commits
    the branch lacks, and on a real repository those ranges share most of their commits across
    branches: measured on production 2026-09-25, ``big-crm`` diffed 240 566 commit
    instances per pass for 2 982 distinct commits, ``huge-crm`` ~2.28 million for 4 754. Diffing each
    commit once turns that into minutes, and keeping the answers between passes lets a pass that
    did not finish leave its work to the next one instead of to nobody.
    """

    def __init__(self, known: Mapping[str, str] | None = None) -> None:
        self._known: dict[str, str] = dict(known or {})
        #: Answers that hold only for this clone as it stands — never saved (see :meth:`resolve`).
        self._transient: dict[str, str] = {}

    def __len__(self) -> int:
        return len(self._known)

    def get(self, commit: str) -> str | None:
        """The remembered patch-id, ``""`` for an empty diff, ``None`` if never asked."""
        known = self._known.get(commit)
        return known if known is not None else self._transient.get(commit)

    def items(self) -> Iterable[tuple[str, str]]:
        return self._known.items()

    def commits(self) -> set[str]:
        return set(self._known)

    async def resolve(
        self,
        repo_dir: Path,
        commits: Sequence[str],
        *,
        boundary: frozenset[str] | None = frozenset(),
        on_progress: Callable[[str], None] | None = None,
        should_stop: Callable[[], bool] | None = None,
    ) -> dict[str, str]:
        """The patch-ids of *commits*, diffing only the ones never asked before.

        A commit missing from the answer is one git could not diff this time. Diffing stops at
        the first chunk that fails: the question the caller is asking already has an unknown in
        it, and spending another chunk's allowance cannot turn it into a verdict. It also stops
        before any chunk once ``should_stop`` answers yes — the commits not reached are missing
        from the answer, exactly like the ones git could not diff.

        ``boundary`` is the clone's shallow boundary. A boundary commit's parent is not in the
        clone, so git diffs it against nothing: its patch-id is a fact about the clone's DEPTH,
        not about the commit, and it is answered for this object's lifetime but never saved.
        ``None`` means the boundary could not be read — then nothing computed here is saved.
        """
        wanted = list(dict.fromkeys(commits))
        missing = [commit for commit in wanted if self.get(commit) is None]
        for start in range(0, len(missing), _PATCH_ID_CHUNK):
            if should_stop is not None and should_stop():
                break
            chunk = missing[start:start + _PATCH_ID_CHUNK]
            if on_progress is not None:
                on_progress(f"diffing commits {start + 1}-{start + len(chunk)} of {len(missing)}")
            answered = await _diff_patch_ids(repo_dir, chunk)
            if answered is None:
                break
            for commit, patch_id in answered.items():
                if boundary is None or commit in boundary:
                    self._transient[commit] = patch_id
                else:
                    self._known[commit] = patch_id
        return {commit: pid for commit in wanted if (pid := self.get(commit)) is not None}

    @classmethod
    def load(cls, path: Path) -> PatchIds:
        """What an earlier pass saved at *path*. A missing or damaged file is an empty memory.

        Derived data: losing it costs one pass the diffs it would have skipped, while refusing
        to start over it would cost the whole branch sweep. A damaged LINE costs that line only.
        """
        try:
            text = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return cls()
        except (OSError, UnicodeDecodeError):
            logger.warning(
                "could not read the patch-id memory %s — every commit it held is diffed again",
                path, exc_info=True,
            )
            return cls()
        known: dict[str, str] = {}
        damaged = 0
        for line in text.splitlines():
            if not line or line.startswith("#"):
                continue
            commit, separator, patch_id = line.partition("\t")
            if (
                not separator
                or not _OBJECT_ID.fullmatch(commit)
                or (patch_id and not _OBJECT_ID.fullmatch(patch_id))
            ):
                damaged += 1
                continue
            known[commit] = patch_id
        if damaged:
            logger.warning(
                "skipped %d damaged line(s) of the patch-id memory %s", damaged, path,
            )
        return cls(known)

    def save(self, path: Path) -> bool:
        """Write the memory to *path* whole, or not at all. ``False`` means it was not written.

        A temporary file beside the target, then ``os.replace``: a reader can never meet a
        half-written memory, and a writer killed mid-save leaves the previous one in place.
        """
        body = "".join(
            f"{commit}\t{patch_id}\n" for commit, patch_id in sorted(self._known.items())
        )
        temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary.write_text(f"# ai-council {path.name}\n{body}", encoding="utf-8")
            os.replace(temporary, path)
        except OSError:
            logger.warning(
                "could not write the patch-id memory %s — the next pass diffs these commits "
                "again", path, exc_info=True,
            )
            with contextlib.suppress(OSError):
                temporary.unlink()
            return False
        return True


@dataclass(frozen=True)
class ContentMerges:
    """What :func:`content_merged_into` decided, and what it could NOT decide.

    ``unchecked`` is never folded into "not merged". A candidate lands there when the deadline
    came first or git could not diff its commits, and a caller that records a finished pass has
    to see that: the silence that used to stand for it read exactly like a branch with nothing
    of its own to account for.
    """

    merged: list[str] = field(default_factory=list)
    unchecked: list[str] = field(default_factory=list)


async def content_merged_into(
    repo_dir: Path,
    *,
    target: BranchRef,
    candidates: list[BranchRef],
    patch_ids: PatchIds | None = None,
    on_progress: Callable[[str], None] | None = None,
    should_stop: Callable[[], bool] | None = None,
) -> ContentMerges:
    """Branches whose work is already in *target* by CONTENT, not by ancestry.

    **What this does NOT catch, verified rather than assumed** (2026-08-02):

    * a squash of SEVERAL commits into one — the combined patch has a different patch-id from
      every original, and ``git cherry`` reports them all missing;
    * a rebase that resolved conflicts, for the same reason.

    A single-commit squash — the ordinary shape of an agent's task branch — is caught, as is any
    rebase that applied cleanly. **Not caught HERE is not the same as lost**: when the branch also
    vanishes — the usual "squash and delete in one action" — the sweep's vanished-branch rescue
    falls back to :func:`content_contained_in`, and tree containment catches a squash of several
    commits (verified end-to-end on 2026-08-05).

    **What it does not decide, and says so.** A candidate not reached before ``should_stop``
    answered yes, or whose commits git could not diff within
    :data:`PATCH_ID_CHUNK_TIMEOUT_SECONDS`, is returned in ``unchecked`` — never as "not merged".
    A commit git can never diff inside that allowance keeps its candidates unchecked on every pass
    until it can; that is named, not hidden.

    The one case with no trace anywhere else (ADR-061 §8): a human squashes or rebases a branch
    into the default locally and pushes the result. No merge request, so the forge knows nothing;
    new commits, so :func:`merged_into` correctly reports nothing. Patch-ids answer anyway. The
    gap above is left open deliberately instead of being closed with a fuzzier test: missing a
    merge leaves the branch name as the handle, which §8 names as the last resort, while
    inventing one would publish a feature branch's knowledge to everyone.

    **How, and why this way** (ADR-168). Each candidate costs ONE ``git rev-list --no-merges
    --left-right target...candidate``, which yields exactly the two sets ``git cherry`` compares:
    the candidate's own commits, and the target's commits the candidate lacks. The candidate is
    merged when every patch-id among its own commits occurs among the target's. The patch-ids come
    from ``patch_ids`` — each commit diffed once and remembered — because the expensive thing was
    never the target: branches share long stretches of history the default never took, and every
    candidate re-diffed all of it. Measured on production 2026-09-25: ``big-crm`` diffed
    240 566 commit instances per pass for 2 982 distinct commits and one target's check outlasted
    the sweep's heartbeat window every hour; ``huge-crm`` ~2.28 million for 4 754. The index this
    replaced (2026-08-04) removed the TARGET's repetition and kept the candidates'; it also had
    to filter its own superset with an ancestry check, which the exact range needs not.

    ``on_progress`` is told before every candidate and every chunk of diffs — the sweep beats
    from it, so no step here runs unannounced. ``should_stop`` is asked at the same points, so a
    stop overshoots by at most one chunk. A predicate rather than a deadline: the caller owns the
    clock its budget is measured on, and a number handed across would be compared against a clock
    this module cannot see.
    """
    if not target.name or not target.tip_sha or not candidates:
        return ContentMerges()
    # Duplicates are not hypothetical: the sweep seeds the default's candidate list with every
    # ref and then appends each branch whose inferred parent IS the default.
    seen: set[str] = set()
    usable: list[BranchRef] = []
    for candidate in candidates:
        if candidate.name == target.name or not candidate.tip_sha or candidate.name in seen:
            continue
        seen.add(candidate.name)
        usable.append(candidate)
    if not usable:
        return ContentMerges()

    memory = patch_ids if patch_ids is not None else PatchIds()
    boundary: frozenset[str] | None = None
    boundary_read = False
    merged: list[str] = []
    unchecked: list[str] = []
    for position, candidate in enumerate(usable):
        if should_stop is not None and should_stop():
            unchecked.extend(later.name for later in usable[position:])
            break
        where = f"{position + 1} of {len(usable)} ({candidate.name})"
        if on_progress is not None:
            on_progress(where)
        sides = await _symmetric_difference(repo_dir, target.tip_sha, candidate.tip_sha)
        if sides is None:
            unchecked.append(candidate.name)
            continue
        theirs, own = sides
        # Nothing of its own to account for. Plain reachability already covers that case, and
        # claiming a content merge for it would double-report.
        if not own:
            continue
        if not boundary_read:
            boundary, boundary_read = await _shallow_boundary(repo_dir), True
        ids = await memory.resolve(
            repo_dir, [*own, *theirs], boundary=boundary,
            on_progress=_within(on_progress, where), should_stop=should_stop,
        )
        if any(commit not in ids for commit in (*own, *theirs)):
            unchecked.append(candidate.name)
            continue
        own_ids = {ids[commit] for commit in own if ids[commit]}
        if not own_ids:
            continue
        if own_ids <= {ids[commit] for commit in theirs if ids[commit]}:
            merged.append(candidate.name)
    return ContentMerges(merged=merged, unchecked=unchecked)


def _within(
    on_progress: Callable[[str], None] | None, where: str,
) -> Callable[[str], None] | None:
    """``on_progress`` for the steps of one candidate, each said as part of it."""
    if on_progress is None:
        return None

    def _say(what: str) -> None:
        on_progress(f"{where}: {what}")

    return _say


async def _symmetric_difference(
    repo_dir: Path, target_sha: str, candidate_sha: str,
) -> tuple[list[str], list[str]] | None:
    """``(the target's commits the candidate lacks, the candidate's own commits)``, merges left out.

    ``None`` when git could not answer — an unknown or collected object, an unreadable clone —
    which the caller reports as unchecked, never as an empty range.
    """
    rc, out, _ = await run_git(
        repo_dir, "rev-list", "--no-merges", "--left-right", f"{target_sha}...{candidate_sha}",
    )
    if rc != 0:
        return None
    theirs: list[str] = []
    own: list[str] = []
    for line in out.splitlines():
        entry = line.strip()
        if entry.startswith("<"):
            theirs.append(entry[1:])
        elif entry.startswith(">"):
            own.append(entry[1:])
    return theirs, own


async def _shallow_boundary(repo_dir: Path) -> frozenset[str] | None:
    """The commits whose parents a shallow clone cut off; empty for a complete clone.

    Asked of git for the file's location (a worktree keeps it elsewhere), then read. ``None``
    means the boundary could not be read at all, and :meth:`PatchIds.resolve` then remembers
    nothing it computes — a depth-dependent answer carried into a pass at another depth is a
    wrong answer nobody can see.
    """
    rc, out, _ = await run_git(repo_dir, "rev-parse", "--git-path", "shallow")
    if rc != 0 or not out.strip():
        return None
    path = Path(out.strip())
    if not path.is_absolute():
        path = repo_dir / path
    try:
        return frozenset(
            line.strip() for line in path.read_text(encoding="utf-8").splitlines() if line.strip()
        )
    except FileNotFoundError:
        return frozenset()
    except (OSError, UnicodeDecodeError):
        logger.warning("could not read the shallow boundary of %s", repo_dir, exc_info=True)
        return None


async def content_contained_in(
    repo_dir: Path,
    *,
    target: BranchRef,
    candidates: list[BranchRef],
) -> list[str]:
    """Candidates whose whole TREE is present, unchanged, inside *target*.

    The question :func:`content_merged_into` cannot answer. Patch-ids identify a
    commit; squashing several commits into one produces a patch that matches
    none of the originals, which its docstring names as a known gap. The eighth
    live run measured the gap: a three-level stack squashed upward and deleted
    lost every entry on every level, and ``git cherry`` called all six commits
    missing. Since patch-id equivalence only ever rescues a ONE-commit branch,
    the gap covered most real branches.

    Trees survive what patches do not. After the squash the target holds every
    file the branch had, byte for byte, so the question becomes containment:
    diff the branch against the target and require nothing but ADDED paths — the
    target may have gained more work since, it may not have altered this.

    The question is asked about the branch's OWN work, and only about that:

    * what the branch touched — the paths differing between its merge-base with
      the target and its tip;
    * where it still disagrees with the target — the paths differing between its
      tip and the target's tip.

    The work landed exactly when those two sets do not intersect. Everything the
    branch changed now reads in the target as the branch left it, and the target
    is free to have moved on elsewhere.

    **The first version asked the wrong question and leaked (D17).** It accepted
    any diff consisting only of ADDED paths, reasoning that the target may have
    gained work since. A branch whose work is DELETING files diffs against the
    target exactly that way — the deleted files are present in the target, so
    they show up as additions — so an abandoned deletion branch was published to
    everyone instead of being archived by §12. Reproduced live the run after the
    rule was introduced. Comparing against what the branch actually touched
    cannot make that mistake: those paths are precisely where the two disagree.

    A branch that touched nothing has no work to find, and is skipped rather
    than called merged — D12's empty branch arriving by another road.

    Still asymmetric, like every other pass here: an unreadable object or two
    unrelated histories yield nothing, so this can rescue a merge and never
    invent one.
    """
    if not target.name or not target.tip_sha or not candidates:
        return []

    merged: list[str] = []
    for candidate in candidates:
        if candidate.name == target.name or not candidate.tip_sha:
            continue
        rc, base, _ = await run_git(
            repo_dir, "merge-base", candidate.tip_sha, target.tip_sha,
        )
        base = base.strip()
        if rc != 0 or not base:
            continue
        rc_own, own, _ = await run_git(
            repo_dir, "diff", "--name-only", base, candidate.tip_sha,
        )
        touched = {ln.strip() for ln in own.splitlines() if ln.strip()}
        if rc_own != 0 or not touched:
            continue
        rc_gap, gap, _ = await run_git(
            repo_dir, "diff", "--name-only", candidate.tip_sha, target.tip_sha,
        )
        if rc_gap != 0:
            continue
        differing = {ln.strip() for ln in gap.splitlines() if ln.strip()}
        if not (touched & differing):
            merged.append(candidate.name)
    return merged
