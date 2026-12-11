"""Starting git against a Council clone, and the one-line plumbing questions.

``spawn_git`` is the only place in the package that starts git: every module goes
through it, directly or through ``run_git``, so the flags every Council-side git needs
(``SAFE_DIRECTORY_FLAGS``, ``NO_BACKGROUND_MAINTENANCE_FLAGS``) are added once.
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path

from ai_council_shared.subprocess_reap import reaped
from ai_council_shared.work_allowance import bounded_timeout

logger = logging.getLogger(__name__)


#: Plumbing calls are local and tiny; a hang means something is very wrong
#: (a lock held by another process, a corrupted repo) and waiting longer will
#: not help.
#:
#: PUBLIC because a Temporal activity calling into this module carries the budget
#: for it. Its `start_to_close_timeout` is what actually bounds the git call, so
#: it must be DERIVED from this number rather than restated beside it: two
#: literals are two caps, and the shorter one wins silently with an error that
#: names the wrong layer.
GIT_TIMEOUT_SECONDS = 30.0


#: Exit codes :func:`run_git` reports for "no answer was obtained", as opposed to git answering
#: in the negative. 127 and 124 are ours (the shell conventions for not-found and timed-out,
#: chosen so a caller can tell them from git's own 1); 128 is git's blanket fatal.
_GIT_NOT_RUNNABLE_RC = 127


_GIT_TIMED_OUT_RC = 124


_GIT_FATAL_RC = 128


#: Full ref namespace, not the short form. ``refname:short`` renders
#: ``refs/remotes/origin/HEAD`` as plain ``origin`` — filtering on the short name
#: therefore lets a phantom branch called "origin" through, which is exactly what
#: happened on the first attempt.
_REMOTE_NAMESPACE = "refs/remotes/origin/"


_REMOTE_HEAD_REF = "refs/remotes/origin/HEAD"


_LOCAL_NAMESPACE = "refs/heads/"


#: Council reads trees it did not create: a ``local``-provider repository is a
#: symlink to the developer's own working tree, owned by their uid, while every
#: service runs as root. Since CVE-2022-24765 git REFUSES such a repository
#: outright — ``fatal: detected dubious ownership`` — so without this flag every
#: read here returns nothing at all.
#:
#: Measured 2026-08-27 (AF-379): 6 of 6 local-provider repositories on the
#: install refused, a Council-made clone answered normally, and two projects had
#: had their branch data frozen for six days behind the empty report that
#: produced. ``discover_local_origin`` and ``build_local_bundle`` already carried
#: the same flag, and the workspace image sets it system-wide; this runner was
#: the path that missed it.
#:
#: It has to be ``*`` rather than the tree's own path: git compares the RESOLVED
#: path, so ``safe.directory=/clones/<id>/<repo>`` does not match a symlink into
#: ``/projects/<name>`` — verified both ways before choosing. Naming resolved
#: paths instead would put the layout rule in this runner, where it does not
#: belong; ``repo_tree`` owns it.
#: THE declaration. Public, and imported by every Council-side site that starts git —
#: `discover_local_origin`, `build_local_bundle`, `clone_repo`, `seed_knowledge_from_history`
#: and the `git_coupling` layer each carried, or lacked, their own copy until 2026-08-27.
#: Three copies existed then and the runner that mattered had none of them, which is how
#: ADR-033's sentence "Activities pass the flag on EVERY git invocation" stayed false for
#: months: a population held in people's heads. `tests/unit/test_shared/
#: test_council_side_git_starts_with_the_safe_directory_flags.py` now derives that population
#: from the AST and fails on a second declaration as well as on a bare call site.
SAFE_DIRECTORY_FLAGS = ("-c", "safe.directory=*")


#: git's automatic maintenance stays out of the background of every git Council starts (ADR-181).
#: A command that writes objects — a fetch above all — starts `git maintenance run --auto` (on older
#: gits `gc --auto`) DETACHED: it outlives the command, and with it whatever lock the caller holds
#: over the repository. Detached, it rewrites `.git/shallow` under the next fetch of the same pass,
#: and that fetch dies with "fatal: shallow file has changed since we read it" — measured on
#: keycloak's clone 2026-09-28 (the merge-request mirror's third batch of fifty), and reproduced
#: with a control: six batches into a clone maintained after every fetch, two failed without these
#: flags and none with them. Maintenance is not dropped: `clone_repo.maintain_clone` runs it in the
#: foreground, under the clone's lock, when the allowance says it can finish.
NO_BACKGROUND_MAINTENANCE_FLAGS = ("-c", "maintenance.auto=false", "-c", "gc.auto=0")


async def spawn_git(
    *args: str,
    stdin: int | None = None,
    stdout: int | None = None,
    stderr: int | None = None,
    env: dict[str, str] | None = None,
) -> asyncio.subprocess.Process:
    """Start a git process. **Every** git process this module starts starts here.

    Not tidiness: a site that cannot spell ``"git"`` itself cannot forget what
    has to travel beside it. The alternative — a list of spawn sites and a gate
    that checks each carries the flags — is the weaker of the two options the
    hand-maintained-registry rule offers, and it holds only until somebody adds
    a sixth way to reach git.

    Measured 2026-08-27: the first cut of the AF-379 fix put the flags in the
    RUNNER, and two sites in this same file open a repository without going
    through it — the patch-id pipeline's producer (``_diff_patch_ids`` since
    ADR-168) and ``export_tree``'s archive,
    both of which need a pipe and so cannot use ``run_git``. A neighbouring session
    found them by walking the AST minutes after the runner was fixed. The
    ``patch-id`` consumer takes no ``-C`` and opens no repository, so the flags
    are inert there; it goes through here anyway, because an exception is a
    thing to remember and this rule is meant to need no memory.
    """
    # `env` exists for ONE reason: a short-lived credential must reach git
    # without touching argv or disk. `credential_helper_args` names two variables
    # and the values travel here, in the CHILD's environment only — the parent's
    # `os.environ` is never modified, and the values die with the process. The
    # same discipline the VM-side clone already follows, for the same reason: a
    # token in argv is readable from `/proc`, and one in the remote URL survives
    # in `.git/config` long after the operation.
    #
    # `None` passes the parent environment through unchanged, which is what every
    # caller that needs no credential wants.
    return await asyncio.create_subprocess_exec(
        "git", *SAFE_DIRECTORY_FLAGS, *NO_BACKGROUND_MAINTENANCE_FLAGS, *args,
        stdin=stdin, stdout=stdout, stderr=stderr, env=env,
    )


async def run_git(repo_dir: Path, *args: str) -> tuple[int, str, str]:
    """Run one read-only git command in *repo_dir*. Returns ``(rc, stdout, stderr)``.

    Own runner rather than ``clone_repo._run_subprocess``: that one returns
    ``(rc, stderr)`` and **discards stdout**, which is precisely what every
    command here produces. Widening it was rejected — it sits on the
    clone/fetch/push path, and a change there is paid for by every project.

    **stderr is RETURNED, not merely logged.** Discarding it is how AF-379 lasted
    six days: git named its refusal precisely, the runner dropped the sentence,
    and the caller was left with an empty answer indistinguishable from a
    repository that genuinely has no branches. A log line would not have closed
    that — the reader is an operator looking at a journal row, and the cause has
    to reach the record they read, not the container they cannot open.
    """
    try:
        proc = await spawn_git(
            "-C", str(repo_dir), *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except OSError as exc:
        logger.warning("git is not runnable for %s", repo_dir, exc_info=True)
        return _GIT_NOT_RUNNABLE_RC, "", f"git is not runnable: {exc}"
    budget = bounded_timeout(GIT_TIMEOUT_SECONDS)
    async with reaped(proc):
        try:
            stdout_bytes, stderr_bytes = await asyncio.wait_for(
                proc.communicate(), timeout=budget,
            )
        except TimeoutError:
            logger.warning("git %s timed out in %s", args[0] if args else "", repo_dir)
            return _GIT_TIMED_OUT_RC, "", (
                f"git {args[0] if args else ''} timed out after {budget}s"
            )
    return (
        proc.returncode or 0,
        stdout_bytes.decode("utf-8", errors="replace"),
        stderr_bytes.decode("utf-8", errors="replace").strip(),
    )


async def _is_ancestor(repo_dir: Path, maybe_ancestor: str, descendant: str) -> bool:
    """Whether *maybe_ancestor* is contained in *descendant*'s history."""
    rc, _out, _ = await run_git(
        repo_dir, "merge-base", "--is-ancestor", maybe_ancestor, descendant,
    )
    return rc == 0


async def is_shallow_clone(repo_dir: Path) -> bool:
    """Does this clone carry a TRUNCATED history?

    Asked of git rather than read off ``.git/shallow``: a worktree's ``.git`` is a file pointing
    elsewhere, a bare mirror has no such directory at all, and both would read as complete. The
    answer decides whether a recorded merge-base distance may be reused (ADR-106), and a clone
    that became shallow answers the same question differently while every tip stands still — the
    one change on this axis that nothing about the refs would report.

    Unreadable reads as SHALLOW. That costs a full inference and never a wrong reuse: the honest
    direction when the instrument itself could not answer.
    """
    rc, out, _ = await run_git(repo_dir, "rev-parse", "--is-shallow-repository")
    if rc != 0:
        return True
    return out.strip() != "false"


async def rev_parse(repo_dir: Path, rev: str) -> tuple[str, str]:
    """One revision resolved to a commit sha, or a reason it could not be.

    Returns ``(sha, reason)`` and never raises: a review's product is a review,
    and an unreadable revision is a fact the caller must be able to report
    rather than an exception that loses the run.

    The EMPTY reason means git answered — the same load-bearing emptiness this
    module already uses for `BranchReport.unreadable_reason` and
    `ChangedFiles.unreadable_reason`. A sha with a reason beside it, or neither,
    is not a shape this function produces.
    """
    rc, stdout, stderr = await run_git(repo_dir, "rev-parse", "--verify", f"{rev}^{{commit}}")
    if rc != 0:
        return "", f"could not resolve {rev!r}: {stderr or 'git said nothing'}"
    sha = stdout.strip()
    if not sha:
        # git exiting 0 with no output is not a commit; treating the empty
        # string as a sha would send an empty range to `diff`, which answers
        # "nothing changed" — the inversion this module keeps closing.
        return "", f"git resolved {rev!r} to nothing"
    return sha, ""


async def merge_base(repo_dir: Path, left: str, right: str) -> tuple[str, str]:
    """Where two commits last agreed, or a reason there is no such point.

    This is what a branch review compares against, and NOT the other branch's
    tip: a branch cut a week ago and never rebased differs from today's default
    by everything that landed meanwhile, so reviewing against the tip would
    judge other people's work as this branch's change.

    Unrelated histories are a REASON, not an error — a repository can legitimately
    hold two, and the reader needs to be told which pair could not be joined.
    """
    rc, stdout, stderr = await run_git(repo_dir, "merge-base", left, right)
    if rc != 0:
        return "", (
            f"{left[:12]} and {right[:12]} share no history, so there is no "
            f"base to review against: {stderr or 'git said nothing'}"
        )
    sha = stdout.strip()
    if not sha:
        return "", f"git found no merge base between {left[:12]} and {right[:12]}"
    return sha, ""
