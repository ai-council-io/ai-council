"""Council-side clone activity for forge projects (T2.5.c, ADR-024).

The orchestrator clones a forge-origin project into a shared Docker volume
at ``<clones_dir>/<project_id>`` so parser-service + analysis-worker can
walk the working tree (both mount the same volume read-only — see T2.5.b).

Idempotent two-shape contract:

* Fresh project → ``git clone --depth=N --branch=B <url> <target>``.
* Existing populated repo at the same target → ``git fetch --depth=N origin
  <branch> && git checkout <branch>`` so the working tree advances to the
  branch tip without re-downloading the full history.

The activity does NOT validate the project's forge identity — that lives
in the workflow.  It just expects ``project_id`` to be a UUID-shaped
string (regex enforced as defence-in-depth so a corrupt row can't escape
the sandbox via path traversal).

Credential injection
--------------------

The workflow passes ``git_username`` + ``git_token`` from
``forge-service.GetPushCredential`` (ADR-024 §4):

* GitLab → ``oauth2`` / short-lived OAuth token.
* GitHub → ``x-access-token`` / installation token.

Tokens land in subprocess env vars and are pulled by a one-line credential
helper.  They never appear on argv (visible in ``ps``), never in
``.git/config`` (would persist), never on disk.  Mirror of the council-agent
``CloneRepo`` handler (T4.3) — keep the two implementations in sync if you
extend the credential surface.

Public-repo clones leave both fields empty and the helper is skipped.

Error model
-----------

Returns a :class:`CloneOrPullResult` with ``error`` populated on any failure
— never raises. Workflow inspects the message and decides whether to retry
or surface to the user. Required-field violations land in ``error`` with the
field name so the workflow can also distinguish operator misconfiguration
from transient git failures.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import shutil
import time
import weakref
from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from ai_council_shared.git_branches.runner import NO_BACKGROUND_MAINTENANCE_FLAGS, SAFE_DIRECTORY_FLAGS
from ai_council_shared.git_http import (
    credential_helper_args,
    identity_url_rewrite_args,
    resilient_git_http_args,
)
from ai_council_shared.git_remote import same_remote
from ai_council_shared.merge_request_lines import (
    HEAD_REF_PATTERN,
    LOCAL_REF_NAMESPACE,
    fork_shares_the_host,
    line_of_head_ref,
    line_of_local_ref,
    local_ref_of,
    merge_request_number,
)
from ai_council_shared.subprocess_reap import reaped
from ai_council_shared.work_allowance import bounded_timeout, remaining
from temporalio import activity

from orchestrator_service.activities.clone_history import fetch_depth_args
from orchestrator_service.config import settings
from orchestrator_service.metrics import branch_mirror_incomplete_passes_total

logger = logging.getLogger(__name__)


# Heartbeats while git is downloading. Temporal cancels activities that go
# silent past ``heartbeat_timeout``; cloning a multi-language monorepo can
# stretch into minutes on cold network so we keep ticking.
_HEARTBEAT_INTERVAL_SECONDS = 5.0

# Defence-in-depth: project_id is supposed to be a UUID hex (with optional
# dashes) from state-service, but a hand-edited row could try ``../`` style.
# The activity refuses anything outside ``[A-Za-z0-9_-]`` so a bad value
# can't escape ``<clones_dir>``.
_PROJECT_ID_RE = re.compile(r"^[A-Za-z0-9_-]+$")


@dataclass
class CloneOrPullResult:
    """Outcome of one clone-or-pull invocation.

    ``local_clone_path`` is always populated (the resolved target dir) so
    the workflow can record state even on partial failure.  ``head_sha``
    and ``error`` are mutually exclusive on success / failure.
    """

    local_clone_path: str
    head_sha: str = ""
    error: str = ""
    # Set to the repo's real default branch ONLY when the requested branch was
    # absent on the remote (stale ``projects.default_branch``) and we recovered
    # by cloning/fetching that default instead. Empty otherwise. The workflow
    # uses it to self-heal the stored ``default_branch`` so the poll path + UI
    # stop pointing at a branch that doesn't exist.
    resolved_branch: str = ""


# Repository subdirectory names are filesystem-safe slugs produced by
# ``state_service.repo_slug`` (ADR-046): no path separators, no leading dot.
# Re-validated here as defence-in-depth against a hand-edited row.
_REPO_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


#: Who may write into a clone right now: one lock per clone, keyed by its resolved path.
#:
#: Weak values, so a clone nobody is writing holds no lock at all — the map is as large as
#: the number of clones being written THIS moment, not the number that ever were.
_CLONE_WRITERS: weakref.WeakValueDictionary[Path, asyncio.Lock] = weakref.WeakValueDictionary()


class CloneBusyError(TimeoutError):
    """Another step held the clone for longer than this caller could wait."""


@contextlib.asynccontextmanager
async def clone_writer(repo: Path, *, wait: float | None = None) -> AsyncIterator[None]:
    """Hold the right to write into ONE clone for the length of the block.

    **What it does not do.** It does not serialise across PROCESSES: the lock lives in this
    orchestrator's event loop, and the orchestrator is one container running one process.
    A second replica writing the same clone would need a lock on disk, and nothing here would
    say it is missing. It does not serialise READERS either — the branch sweep reads refs and
    objects while a mirror writes them, which git is built for. And it does not order waiters
    fairly beyond what ``asyncio.Lock`` does (first come, first served).

    **Why it exists.** Two steps write into a clone: the analysis's clone step (fetch, checkout,
    and a mirror of every head) and the hourly branch mirror (``refresh_branch_refs``). The
    second is started by the COMPLETION of an analysis — the same moment the next queued
    analysis starts preparing its tree — so the two met in the same second on production
    (big-crm, 2026-09-22 16:21 UTC). The meeting did two kinds of damage. The mirror's
    fetch rewrote ``FETCH_HEAD`` under the analysis's checkout, which analysed an eighteen-month
    old branch as the default one (closed separately: the checkout no longer reads
    ``FETCH_HEAD``). And two fetches into one repository collide on git's ref and ``shallow``
    locks, while ``could not lock`` is one of ``_LOCAL_STATE_ERROR_SUBSTRINGS`` — so a collision
    reads as a damaged clone, and the clone is thrown away and downloaded again.

    ``wait`` bounds how long a caller queues, in seconds; ``None`` queues until the holder
    finishes (the analysis's clone step: the holder is at worst one mirror pass, itself bounded
    by its activity's allowance). Raises :class:`CloneBusyError` when the wait runs out.
    """
    key = repo.resolve()
    lock = _CLONE_WRITERS.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _CLONE_WRITERS[key] = lock
    if wait is None:
        await lock.acquire()
    else:
        try:
            await asyncio.wait_for(lock.acquire(), timeout=max(wait, 0.0))
        except TimeoutError as exc:
            raise CloneBusyError(
                f"another step held the clone {repo} for the whole {wait:.0f}s this caller "
                "could wait",
            ) from exc
    try:
        yield
    finally:
        lock.release()


@activity.defn
async def clone_or_pull_repo(
    project_id: str,
    canonical_url: str,
    branch: str,
    git_username: str = "",
    git_token: str = "",
    subdir: str = "",
) -> CloneOrPullResult:
    """Temporal activity wrapper — reads ``settings.clones_dir`` + depth.

    ``subdir`` (ADR-046): repository directory name under the project root —
    the clone lands in ``<clones_dir>/<project_id>/<subdir>``. Empty keeps
    the legacy single-repo layout ``<clones_dir>/<project_id>``.
    """
    return await _clone_or_pull(
        project_id=project_id,
        canonical_url=canonical_url,
        branch=branch,
        git_username=git_username,
        git_token=git_token,
        clones_dir=settings.clones_dir,
        depth=settings.clone_depth,
        subdir=subdir,
    )


async def _clone_or_pull(
    *,
    project_id: str,
    canonical_url: str,
    branch: str,
    clones_dir: Path,
    git_username: str = "",
    git_token: str = "",
    depth: int = 50,
    subdir: str = "",
) -> CloneOrPullResult:
    """Pure helper — tests drive this directly with a tmp ``clones_dir``."""
    # Validation guards (these never spawn git).
    if not project_id:
        return CloneOrPullResult(local_clone_path="", error="project_id is required")
    if not _PROJECT_ID_RE.match(project_id):
        return CloneOrPullResult(
            local_clone_path="",
            error=(
                f"project_id contains disallowed characters: {project_id!r} — "
                "must match [A-Za-z0-9_-]"
            ),
        )
    if not canonical_url:
        return CloneOrPullResult(
            local_clone_path="",
            error="canonical_url is required",
        )
    if not branch:
        return CloneOrPullResult(
            local_clone_path="",
            error="branch is required",
        )
    if _is_ssh_url(canonical_url):
        return CloneOrPullResult(
            local_clone_path="",
            error=(
                "ssh URLs are not supported — orchestrator does not manage "
                "SSH keys; use HTTPS clone URL via forge-service "
                "GetPushCredential (ADR-024 §4)"
            ),
        )

    if subdir and (subdir in (".", "..") or not _REPO_NAME_RE.match(subdir)):
        return CloneOrPullResult(
            local_clone_path="",
            error=(
                f"subdir contains disallowed characters: {subdir!r} — "
                "must be a filesystem-safe repository slug"
            ),
        )

    # Drop a symlink sitting in the slot BEFORE resolving: a local repository
    # that just switched to a forge provider leaves one behind, and the link
    # points at the operator's live tree in ``projects_dir``. ``target_dir`` is
    # a RESOLVED path and the reclaim below runs an rmtree — following the link
    # would delete the live tree (or, if it pointed inside ``clones_dir``,
    # another project's root, sailing straight past the containment check).
    # Unlink the link, never its target.
    slot = clones_dir / project_id / subdir if subdir else clones_dir / project_id
    if subdir and slot.is_symlink():
        logger.warning(
            "clone_or_pull_repo: %s is a symlink (stale local-repo link) — "
            "unlinking it so the forge clone can take the slot", slot,
        )
        slot.unlink(missing_ok=True)

    target_dir = slot.resolve()
    # Defence-in-depth: assert the resolved path stays inside clones_dir
    # even if someone slipped a clever value past the regex (symlinks etc.).
    try:
        target_dir.relative_to(clones_dir.resolve())
    except ValueError:
        return CloneOrPullResult(
            local_clone_path="",
            error=(
                f"target resolves outside clones_dir: {target_dir} "
                f"vs {clones_dir.resolve()}"
            ),
        )

    target_dir.parent.mkdir(parents=True, exist_ok=True)

    # The heartbeat starts BEFORE the queue for the clone: waiting out a mirror pass that holds
    # it is part of this step, and a silent wait would read to Temporal as a dead worker.
    heartbeat = _spawn_heartbeat(project_id)
    try:
        async with clone_writer(target_dir):
            return await _clone_or_pull_holding_the_clone(
                target_dir=target_dir,
                canonical_url=canonical_url,
                branch=branch,
                git_username=git_username,
                git_token=git_token,
                depth=depth,
                subdir=subdir,
            )
    finally:
        heartbeat.cancel()


async def _clone_or_pull_holding_the_clone(
    *,
    target_dir: Path,
    canonical_url: str,
    branch: str,
    git_username: str,
    git_token: str,
    depth: int,
    subdir: str,
) -> CloneOrPullResult:
    """Everything :func:`_clone_or_pull` does to the disk — called only with the clone held."""
    # A repository SLOT (``subdir`` set) is Council-owned: operator content
    # never lands there — local repositories are symlinked to ``projects_dir``
    # instead (ADR-046, prepare_project_root). So anything in the slot that
    # isn't a git clone is OUR debris — a leftover of the pre-ADR-046
    # single-repo layout, or a crashed clone — and we reclaim it. Refusing
    # would wedge the project forever: nobody can repair a Docker volume by
    # hand and every retry meets the same disk state.
    #
    # The legacy ``subdir=""`` target is the project ROOT, which under ADR-046
    # is the multi-repo container directory — reclaiming THAT would wipe every
    # repository of the project, so the refuse-to-overwrite guard stays there.
    if subdir and target_dir.exists() and not (target_dir / ".git").exists():
        logger.warning(
            "clone_or_pull_repo: %s is not a git repo — reclaiming the slot "
            "and cloning fresh (Council-managed path)",
            target_dir,
        )
        _reclaim_path(target_dir)

    has_git = (target_dir / ".git").exists()
    target_exists = target_dir.exists()

    if target_exists and not has_git:
        return CloneOrPullResult(
            local_clone_path=str(target_dir),
            error=(
                f"target directory exists and is not a git repo: {target_dir} — "
                "refuse to overwrite"
            ),
        )

    if has_git:
        # Anything a killed git left behind goes before we try to use the
        # clone. Cheap (one directory walk) and it turns the commonest
        # wedge — an ownerless lockfile — into a log line.
        clear_git_debris(target_dir)
        outcome = await _fetch_and_checkout(
            target_dir=target_dir,
            branch=branch,
            git_username=git_username,
            git_token=git_token,
            depth=depth,
        )
        if outcome.error and _is_local_state_error(outcome.error):
            # The clone is damaged in a way fetching cannot repair, and
            # nothing in it is worth keeping — it holds no change anybody
            # needs. Throw it away and clone again rather than report a
            # failure only a human with volume access could clear.
            #
            # Bounded by construction: the replacement path is a FRESH
            # clone, so this cannot recurse. A second failure is reported.
            logger.warning(
                "clone_or_pull_repo: %s is damaged (%s) — discarding the "
                "clone and cloning fresh; a Council clone is a cache and "
                "carries nothing worth preserving",
                target_dir, _tail(outcome.error, 3),
            )
            _reclaim_path(target_dir)
            outcome = await _fresh_clone(
                target_dir=target_dir,
                canonical_url=canonical_url,
                branch=branch,
                git_username=git_username,
                git_token=git_token,
                depth=depth,
            )
    else:
        outcome = await _fresh_clone(
            target_dir=target_dir,
            canonical_url=canonical_url,
            branch=branch,
            git_username=git_username,
            git_token=git_token,
            depth=depth,
        )

    # On a successful clone/update, mirror all remote heads into origin/* (using
    # the orchestrator's forge credentials) so the read-only AI Chat can inspect
    # any branch / MR locally — private repos included — without a chat-side
    # fetch. Covers both the fresh-clone and the re-analysis update path, so
    # pre-existing lean clones gain the mirror on their next analysis.
    #
    # INSIDE the heartbeat, not after it: the mirror is the longest git here, and
    # `clone_or_pull_repo` runs under a 30 s heartbeat timeout. Outside it, a mirror
    # longer than that let Temporal declare the attempt dead and start another one on
    # the same clone while this git was still writing into it. And the UNLOCKED variant,
    # because this step already holds the clone (`clone_writer` does not re-enter).
    if not outcome.error and outcome.head_sha:
        await _mirror_remote_branches(
            target_dir,
            git_username=git_username,
            git_token=git_token,
            depth=depth,
        )
    return outcome


def _reclaim_path(path: Path) -> None:
    """Clear a Council-owned path so it can be rebuilt from scratch.

    Handles every shape the slot may hold: a symlink (never followed — we
    unlink the link, not its target), a plain file, a directory tree. Shared
    with ``prepare_project_root``, which reclaims the same slots for local
    repositories.

    Best-effort by design: the caller (clone / symlink creation) fails with
    its own clean error if the path is still occupied afterwards, which is a
    far better diagnostic than an exception from here.
    """
    try:
        if path.is_symlink() or path.is_file():
            path.unlink(missing_ok=True)
        elif path.is_dir():
            shutil.rmtree(path, ignore_errors=True)
    except OSError:
        logger.exception("could not reclaim %s", path)


async def _do_clone(
    *,
    target_dir: Path,
    canonical_url: str,
    branch: str,
    git_username: str,
    git_token: str,
    depth: int,
) -> tuple[int, str]:
    """Run one ``git clone --branch=<branch>`` and return ``(rc, stderr)``.

    May raise ``FileNotFoundError`` if the ``git`` binary is missing (the
    caller maps that to a permanent error).
    """
    args = _git_argv(
        ["clone"], git_username=git_username, git_token=git_token,
        insteadof_url=canonical_url,
    )
    if depth > 0:
        args.append(f"--depth={depth}")
    args.extend([f"--branch={branch}", canonical_url, str(target_dir)])
    logger.info(
        "clone_or_pull_repo: cloning %s (branch=%s, depth=%s) into %s",
        canonical_url, branch, depth, target_dir,
    )
    return await _run_subprocess(args, env=_subprocess_env(git_username, git_token))


async def _fresh_clone(
    *,
    target_dir: Path,
    canonical_url: str,
    branch: str,
    git_username: str,
    git_token: str,
    depth: int,
) -> CloneOrPullResult:
    """Run ``git clone`` from scratch; clean up partial dir on failure.

    Resilient to a stale ``projects.default_branch``: if the requested branch
    isn't on the remote, discover the repo's real default branch (HEAD symref)
    and retry the clone with it once. ``resolved_branch`` is set on the result
    so the workflow can self-heal the stored value.
    """
    try:
        rc, stderr_text = await _do_clone(
            target_dir=target_dir, canonical_url=canonical_url, branch=branch,
            git_username=git_username, git_token=git_token, depth=depth,
        )
    except FileNotFoundError as exc:
        # ``git`` binary missing in the orchestrator container.  This is a
        # deployment misconfig — workflow should treat it as permanent.
        return CloneOrPullResult(
            local_clone_path=str(target_dir),
            error=f"git binary not available: {exc}",
        )

    resolved_branch = ""
    if rc != 0 and _is_missing_branch_error(stderr_text):
        default_branch = await _discover_default_branch(
            canonical_url, git_username=git_username, git_token=git_token,
        )
        if default_branch and default_branch != branch:
            logger.warning(
                "clone_or_pull_repo: requested branch %r not on remote — "
                "retrying with repo default branch %r (stale default_branch)",
                branch, default_branch,
            )
            # The failed clone may have left a partial dir; clear it so the
            # retry doesn't trip git's "destination path already exists".
            if target_dir.exists():
                shutil.rmtree(target_dir, ignore_errors=True)
            try:
                rc, stderr_text = await _do_clone(
                    target_dir=target_dir, canonical_url=canonical_url,
                    branch=default_branch, git_username=git_username,
                    git_token=git_token, depth=depth,
                )
            except FileNotFoundError as exc:
                return CloneOrPullResult(
                    local_clone_path=str(target_dir),
                    error=f"git binary not available: {exc}",
                )
            if rc == 0:
                resolved_branch = default_branch

    if rc != 0:
        # Clean up partial directory so the next retry doesn't trip the
        # "exists and not a git repo" guard.
        if target_dir.exists():
            shutil.rmtree(target_dir, ignore_errors=True)
        return CloneOrPullResult(
            local_clone_path=str(target_dir),
            error=f"git clone failed (exit={rc}): {_tail(stderr_text, 20)}",
        )

    head_sha = await _git_head_sha(target_dir)
    if not head_sha:
        return CloneOrPullResult(
            local_clone_path=str(target_dir),
            error="git clone succeeded but HEAD SHA could not be resolved",
        )
    logger.info("clone_or_pull_repo: clone success head=%s", head_sha)
    return CloneOrPullResult(
        local_clone_path=str(target_dir),
        head_sha=head_sha,
        resolved_branch=resolved_branch,
    )


@dataclass(frozen=True)
class _FetchCheckout:
    """One fetch-then-checkout attempt: git's status, and the commit it was meant to land on."""

    rc: int
    stderr: str
    #: ``"fetch"`` / ``"checkout"`` for the step that failed, ``"done"`` on success.
    stage: str
    #: The tip the fetch brought for the branch — what the working tree must now BE.
    tip: str = ""


async def _try_fetch_checkout(
    *,
    target_dir: Path,
    branch: str,
    git_username: str,
    git_token: str,
    depth: int,
) -> _FetchCheckout:
    """Fetch ``branch`` into ``origin/<branch>``, then check out exactly that commit.

    **Never through ``FETCH_HEAD``.** That file is ONE per repository and every fetch rewrites
    it — the branch mirror included, which lists every head it fetched, sorted. This used to
    run ``checkout -B <branch> FETCH_HEAD``, and on production (big-crm, 2026-09-22
    16:21 UTC) the mirror fetched in the same second: the checkout took the first line of the
    MIRROR's list, the tip of ``#8125`` from 2025-03-01, and the analysis recorded that
    eighteen-month-old tree as the default branch, COMPLETED. The fetch now names its
    destination ref, and the checkout names the commit read back from it.

    May raise ``FileNotFoundError`` if ``git`` is missing.
    """
    fetch_args = _git_argv(
        ["-C", str(target_dir), "fetch"],
        git_username=git_username,
        git_token=git_token,
        # Naming a remote is NOT immunity from an ambient ``insteadOf``: git
        # resolves ``remote.origin.url`` and rewrites the RESULT. This file
        # used to claim the opposite in a comment, and the identical
        # assumption in the agent's push handler is what produced the
        # 2026-08-21 `Host key verification failed` incident.
        insteadof_url=await _resolve_remote_url(target_dir, "origin"),
    )
    fetch_args.extend(fetch_depth_args(target_dir, depth))
    tracking_ref = f"refs/remotes/origin/{branch}"
    fetch_args.extend(["origin", f"+refs/heads/{branch}:{tracking_ref}"])

    logger.info(
        "clone_or_pull_repo: fetching branch=%s (depth=%s) in %s",
        branch, depth, target_dir,
    )
    rc, stderr_text = await _run_subprocess(
        fetch_args, env=_subprocess_env(git_username, git_token),
    )
    if rc != 0:
        return _FetchCheckout(rc, stderr_text, "fetch")
    tip = await _ref_commit(target_dir, tracking_ref)
    if not tip:
        return _FetchCheckout(
            1, f"the fetch succeeded but {tracking_ref} names no commit", "fetch",
        )

    # Force the working tree to EXACTLY match the freshly-fetched tip. The clone
    # is Council-managed (the project chat is read-only and the tree is root-owned
    # on disk), but re-analysis must survive ANY local drift regardless — a manual
    # operator edit, a crashed prior run, a half-written file:
    #   * ``checkout -f -B`` discards modifications to TRACKED files and resets the
    #     branch to the fetched commit. Without ``-f`` a dirty tree aborts the checkout
    #     ("local changes would be overwritten") and fails the whole re-analysis.
    #   * ``git clean -fd`` then removes untracked files/dirs so a stray file can't
    #     pollute the analysis graph or block a future checkout. (``-d`` not ``-x``
    #     — keep .gitignore'd content; we only purge genuinely untracked cruft.)
    checkout_args = [
        "git", *SAFE_DIRECTORY_FLAGS, "-C", str(target_dir), "checkout", "-f", "-B", branch, tip,
    ]
    rc, stderr_text = await _run_subprocess(checkout_args, env=os.environ.copy())
    if rc != 0:
        return _FetchCheckout(rc, stderr_text, "checkout", tip)
    # Best-effort: the forced checkout already reconciled tracked files, so a
    # clean failure must not fail re-analysis.
    clean_args = ["git", *SAFE_DIRECTORY_FLAGS, "-C", str(target_dir), "clean", "-fd"]
    await _run_subprocess(clean_args, env=os.environ.copy())
    return _FetchCheckout(0, "", "done", tip)


async def _ref_commit(repo: Path, ref: str) -> str:
    """The commit ``ref`` names in ``repo``, or ``""`` when it names none."""
    try:
        rc, stdout, _ = await _run_git_capture(
            [
                "git", *SAFE_DIRECTORY_FLAGS, "-C", str(repo),
                "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}",
            ],
            env=os.environ.copy(),
        )
    except OSError:
        return ""
    return stdout.strip() if rc == 0 else ""


async def _fetch_and_checkout(
    *,
    target_dir: Path,
    branch: str,
    git_username: str,
    git_token: str,
    depth: int,
) -> CloneOrPullResult:
    """Refresh an existing clone — fetch the branch, then checkout to its tip.

    Same stale-``default_branch`` recovery as ``_fresh_clone``: if the branch
    is no longer on ``origin`` (e.g. the repo's default was renamed after the
    initial clone), discover the real default and retry fetch+checkout with it.
    """
    try:
        attempt = await _try_fetch_checkout(
            target_dir=target_dir, branch=branch,
            git_username=git_username, git_token=git_token, depth=depth,
        )
    except FileNotFoundError as exc:
        return CloneOrPullResult(
            local_clone_path=str(target_dir),
            error=f"git binary not available: {exc}",
        )

    resolved_branch = ""
    if (
        attempt.rc != 0 and attempt.stage == "fetch"
        and _is_missing_branch_error(attempt.stderr)
    ):
        default_branch = await _discover_default_branch(
            "origin", cwd=target_dir,
            git_username=git_username, git_token=git_token,
        )
        if default_branch and default_branch != branch:
            logger.warning(
                "clone_or_pull_repo: branch %r not on origin — retrying "
                "fetch with repo default branch %r (stale default_branch)",
                branch, default_branch,
            )
            try:
                attempt = await _try_fetch_checkout(
                    target_dir=target_dir, branch=default_branch,
                    git_username=git_username, git_token=git_token, depth=depth,
                )
            except FileNotFoundError as exc:
                return CloneOrPullResult(
                    local_clone_path=str(target_dir),
                    error=f"git binary not available: {exc}",
                )
            if attempt.rc == 0:
                resolved_branch = default_branch

    if attempt.rc != 0:
        return CloneOrPullResult(
            local_clone_path=str(target_dir),
            error=(
                f"git {attempt.stage} failed (exit={attempt.rc}): "
                f"{_tail(attempt.stderr, 20)}"
            ),
        )

    head_sha = await _git_head_sha(target_dir)
    if not head_sha:
        return CloneOrPullResult(
            local_clone_path=str(target_dir),
            error="git fetch+checkout succeeded but HEAD SHA could not be resolved",
        )
    if head_sha != attempt.tip:
        # Never analysed. A tree that is not the branch the analysis asked for, recorded as
        # that branch, is the one outcome worse than a failure: it reads as a success
        # everywhere downstream (big-crm, 2026-09-22 — see `_try_fetch_checkout`).
        return CloneOrPullResult(
            local_clone_path=str(target_dir),
            error=(
                f"the clone's HEAD is {head_sha} after checking out "
                f"{resolved_branch or branch} at {attempt.tip} — something moved the "
                "working tree while this step held it, so the tree was not analysed"
            ),
        )
    logger.info("clone_or_pull_repo: fetch+checkout success head=%s", head_sha)
    return CloneOrPullResult(
        local_clone_path=str(target_dir),
        head_sha=head_sha,
        resolved_branch=resolved_branch,
    )


# Stall detector for the network side of git: if the HTTP transport delivers
# fewer than ``LOW_SPEED_LIMIT`` bytes for ``LOW_SPEED_TIME`` consecutive
# seconds, git aborts with ``Operation timed out`` / ``RPC failed`` on
# stderr — both classified as transient by ``is_transient_remote_error`` so
# the workflow's retry loop kicks in. Without this, a stale TCP session
# (caught by an upstream blip mid-handshake) can sit idle for the activity's
# entire ``start_to_close_timeout``, then surface as a raised
# ``ActivityError`` that bypasses the workflow's error-envelope retry loop.
_GIT_LOW_SPEED_LIMIT = "1000"  # bytes
_GIT_LOW_SPEED_TIME = "30"  # seconds


def _git_argv(
    base: list[str], *, git_username: str, git_token: str, insteadof_url: str = "",
) -> list[str]:
    """Build the ``git`` argv with credential helper + stall detector.

    ``base`` is the post-``git`` portion ("clone", "fetch", "-C dir fetch",
    ...). The ``-c`` flags go between ``git`` and the verb so they cover
    every fetch/clone/push the same subprocess might trigger.

    ``insteadof_url`` (when set) pins that URL to itself so an ambient
    ``insteadOf`` / ``pushInsteadOf`` rewrite cannot re-route the operation to
    SSH — see :func:`ai_council_shared.git_http.identity_url_rewrite_args`.
    Pass it for EVERY remote operation, including the ones named by remote:
    ``git fetch origin`` resolves ``remote.origin.url`` and rewrites the
    result, so a remote name is not immunity.
    """
    # `safe.directory` FIRST, and at the builder rather than at each caller. A repository on
    # the host belongs to uid 1000 while this container runs as root, and git then refuses
    # with `fatal: detected dubious ownership` — an error about OWNERSHIP that reads like an
    # error about the repository. It also stands in front of every later failure: while it is
    # there, the log shows only it, so a fix verified after removing it goes green once for
    # the wrong reason (the local-provider clone is also a read-only mount).
    argv: list[str] = ["git", *SAFE_DIRECTORY_FLAGS]
    # No detached maintenance behind the clone's lock: `maintain_clone` runs it in the foreground
    # instead (ADR-181) — see NO_BACKGROUND_MAINTENANCE_FLAGS for the fetch it used to break.
    argv.extend(NO_BACKGROUND_MAINTENANCE_FLAGS)
    # Stall detector — always on, even for public-repo clones.
    argv.extend([
        "-c", f"http.lowSpeedLimit={_GIT_LOW_SPEED_LIMIT}",
        "-c", f"http.lowSpeedTime={_GIT_LOW_SPEED_TIME}",
    ])
    # Harden against an HTTP/2 reverse proxy resetting large transfers
    # (the self-hosted GitLab clone-reset issue) — covers this argv's clone/fetch/push.
    argv.extend(resilient_git_http_args())
    argv.extend(identity_url_rewrite_args(insteadof_url))
    argv.extend(credential_helper_args(git_username, git_token))
    argv.extend(base)
    return argv


def _subprocess_env(git_username: str, git_token: str) -> dict[str, str]:
    """Compose the subprocess env so the credential helper finds the secret.

    Copy parent env so PATH propagates; layer the auth vars only when both
    fields are non-empty (public-repo clone passes empty strings and the
    helper is skipped via ``_git_argv``).
    """
    env = os.environ.copy()
    if git_username and git_token:
        env["AI_COUNCIL_GIT_USERNAME"] = git_username
        env["AI_COUNCIL_GIT_TOKEN"] = git_token
    return env


# Subprocess-level timeout for any single ``git`` invocation. This is the
# only reliable way to fast-fail a clone that hangs in the TLS handshake —
# libcurl's ``http.lowSpeedLimit`` does NOT apply before the handshake
# completes, so a stale TCP session caught mid-TLS can sit idle until the
# Temporal activity ``start_to_close_timeout`` (which then bypasses the
# workflow's error-envelope retry loop and bubbles up as ActivityError).
# 5 minutes is enough for a depth=50 clone of a multi-thousand-file
# monorepo on cold cache; anything longer is a hang we want to abort.
_GIT_SUBPROCESS_TIMEOUT_SECONDS = 300.0

#: How long a git gets to clean up after SIGTERM before SIGKILL.
_SIGTERM_GRACE_SECONDS = 10.0

#: The all-heads mirror gets its own, larger budget. It is the heaviest git in
#: the pipeline — 695 heads of an 865 MB repository is a real project here — and
#: the generic budget is sized for a depth-limited clone of ONE branch. Blowing
#: it is what killed a fetch mid-write and wedged a project for nineteen days.
#:
#: Affordable precisely because this fetch is best-effort and runs AFTER the
#: checkout the analysis needs: spending longer here delays nothing that has to
#: happen, and timing out now costs only branch availability — the debris it
#: used to leave is cleared before the next one.
_MIRROR_FETCH_TIMEOUT_SECONDS = 1800.0

#: Debris older than this cannot belong to a git WE started: every one is stopped at
#: its own timeout — the longest being the mirror fetch — plus the SIGTERM grace, so
#: past twice that the writer is gone and the file is debris. Derived rather than
#: written down, because the first horizon here was a literal (20 minutes) that a
#: later, longer fetch outgrew: a lock held by a thirty-minute mirror counted as
#: "ownerless" at twenty. Age is the only ownership signal available — the writer may
#: have died in an earlier container, and PIDs do not survive that.
_STALE_DEBRIS_AGE_SECONDS = 2 * (
    max(_GIT_SUBPROCESS_TIMEOUT_SECONDS, _MIRROR_FETCH_TIMEOUT_SECONDS)
    + _SIGTERM_GRACE_SECONDS
)

#: What git writes into ``pack-*.keep`` while a fetch is receiving that pack. It removes
#: the file once the refs are updated, so one that outlives the horizon belongs to a fetch
#: that was stopped in between. Any other content is a pin somebody meant.
_FETCH_KEEP_MESSAGE_PREFIX = "fetch-pack "


def _is_debris(path: Path, git_dir: Path) -> bool:
    """Whether ``path`` is something only an unfinished git writes and leaves behind."""
    if path.name.endswith(".lock"):
        return True
    if path.parent != git_dir / "objects" / "pack":
        return False
    if path.name.startswith("tmp_"):
        return True
    if path.name.startswith("pack-") and path.name.endswith(".keep"):
        try:
            return path.read_text(errors="replace").startswith(_FETCH_KEEP_MESSAGE_PREFIX)
        except OSError:
            return False
    return False


def clear_git_debris(repo_dir: Path) -> list[Path]:
    """Remove what a stopped git left under ``.git``. Returns what went.

    **What this does NOT do.** It never reclaims space held by a real pack: a
    ``pack-*.keep`` of a dead fetch is removed, the pack it pinned stays — it is valid
    data, and only a repack may consolidate it. It judges by AGE alone, so debris younger
    than :data:`_STALE_DEBRIS_AGE_SECONDS` (about an hour) waits for a later call: a
    clone that is stopped every hour can hold two or three half-received packs at once.
    And it is called only where a git is about to run in the clone; a clone nobody
    fetches into is never swept.

    Council's clone is a CACHE: it never holds a change anybody needs, so anything in it
    that gets in the way can be discarded. The working tree has always been treated that
    way (``checkout -f`` then ``clean -fd``); ``.git`` metadata was not, twice:

    * **Locks** (2026-07-15 → 2026-08-03). A ``git fetch`` mirroring 695 branches ran
      past its timeout and was SIGKILLed mid-rewrite of ``.git/shallow``. The orphan
      ``shallow.lock`` outlived the process, two container lifetimes and a restart, and
      stopped every analysis of the project for nineteen days.
    * **Half-received packs** (2026-09-20). index-pack writes an incoming pack to
      ``objects/pack/tmp_pack_*`` and removes it only on success. Nothing in git removes it
      afterwards either: ``gc --auto`` and ``maintenance run --auto`` — all a fetch
      triggers — count it towards no threshold and run no prune (measured on git 2.54 with
      a control: an explicit ``git gc`` does remove it). 171 of them, ~300 MB each, filled
      the production disk and stopped every database on the host.

    Only files older than the horizon go, which is what keeps this safe next to a
    CONCURRENT git: ours cannot outlive their timeouts, so past that horizon "old" means
    "ownerless" as a fact rather than a hope — and a pack still being received is written
    to continuously, so its age is its last write.

    Never raises. It runs before git operations, including on paths that hold no clone
    yet, and must never be the thing that fails.
    """
    git_dir = repo_dir / ".git"
    if not git_dir.is_dir():
        return []

    cutoff = time.time() - _STALE_DEBRIS_AGE_SECONDS
    removed: list[Path] = []
    try:
        candidates = [
            *git_dir.rglob("*.lock"),
            *(git_dir / "objects" / "pack").glob("tmp_*"),
            *(git_dir / "objects" / "pack").glob("pack-*.keep"),
        ]
    except OSError:
        logger.warning("could not scan %s for git debris", git_dir, exc_info=True)
        return []
    for path in candidates:
        try:
            if not path.is_file() or path.stat().st_mtime > cutoff:
                continue
            if not _is_debris(path, git_dir):
                continue
            path.unlink()
        except OSError:
            logger.warning("could not remove git debris %s", path, exc_info=True)
            continue
        removed.append(path)
    if removed:
        logger.warning(
            "cleared %d item(s) of git debris in %s (%s) — a stopped git left them "
            "behind; nothing in git removes them, and a lock stops every retry",
            len(removed), repo_dir, ", ".join(p.name for p in removed),
        )
    return removed


#: Errors that say the DISK is wrong rather than the network or the credentials.
#: A clone in this state cannot be fetched into, and no number of retries
#: changes that — but throwing the clone away and starting again always can,
#: because nothing in it was worth keeping.
_LOCAL_STATE_ERROR_SUBSTRINGS: tuple[str, ...] = (
    "File exists",           # Unable to create '<path>.lock': File exists
    "could not lock",
    "index.lock",
    "is corrupt",
    "object file",
    "not a git repository",
    "bad object",
    "unable to read tree",
    "did not send all necessary objects",
)


def _is_local_state_error(stderr_text: str) -> bool:
    """Whether this failure is about our own disk state (see the list above)."""
    return any(s in stderr_text for s in _LOCAL_STATE_ERROR_SUBSTRINGS)


def _timed_out_message(requested: float, applied: float) -> str:
    """The synthetic stderr of a git we stopped. Starts with ``Operation timed out``, which
    ``is_transient_remote_error`` matches, so the workflow's retry loop tries again — in a new
    attempt, with a new allowance. Says which cap stopped it: the git's own, or what was left
    of the activity's."""
    if applied < requested:
        return (
            f"Operation timed out after {int(applied)}s (the activity's time allowance ran "
            f"out; {int(requested)}s were requested): aborted by orchestrator"
        )
    return f"Operation timed out after {int(applied)}s: aborted by orchestrator"


async def _run_git_process(
    args: list[str],
    *,
    env: dict[str, str],
    timeout: float | None = None,
    stdin: bytes | None = None,
) -> tuple[int, str, str]:
    """Run one git and return ``(rc, stdout, stderr)``. Every git this module starts, starts here.

    The wait is the SHORTER of the git's own timeout and what is left of the enclosing activity's
    allowance (``work_allowance.bounded_timeout``). The other order is how the production disk
    filled on 2026-09-20: a fetch allowed 1 800 s ran inside a 600 s activity, Temporal fired
    first, and every cancelled download left a ``tmp_pack_*`` behind. A git that could not finish
    in what is left is not started at all — starting it would only produce that debris.

    On a timeout the SIGTERM-then-SIGKILL escalation and the pipe drain are ``reaped``'s: git
    removes the lockfiles it holds from a SIGTERM handler, and killing outright leaves them behind
    — which is how one orphan ``shallow.lock`` stopped every analysis of a project for nineteen
    days (2026-07-15). Cancellation lands in the same reaper. May raise ``OSError`` if git cannot
    be spawned at all.
    """
    requested = timeout if timeout is not None else _GIT_SUBPROCESS_TIMEOUT_SECONDS
    budget = bounded_timeout(requested)
    if budget <= 0:
        return -1, "", _timed_out_message(requested, budget)
    proc = await asyncio.create_subprocess_exec(
        *args,
        env=env,
        stdin=asyncio.subprocess.PIPE if stdin is not None else None,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    async with reaped(proc, grace=_SIGTERM_GRACE_SECONDS):
        try:
            stdout_bytes, stderr_bytes = await asyncio.wait_for(
                proc.communicate(stdin), timeout=budget,
            )
        except TimeoutError:
            return -1, "", _timed_out_message(requested, budget)
    rc = proc.returncode if proc.returncode is not None else -1
    return (
        rc,
        stdout_bytes.decode("utf-8", errors="replace"),
        stderr_bytes.decode("utf-8", errors="replace").strip(),
    )


async def _run_subprocess(
    args: list[str], *, env: dict[str, str], timeout: float | None = None,
) -> tuple[int, str]:
    """Run one git and return ``(rc, stderr)`` — stderr is where git reports progress and errors.

    See :func:`_run_git_process` for the timeout, the allowance and the reaping.
    """
    rc, _, stderr_text = await _run_git_process(args, env=env, timeout=timeout)
    return rc, stderr_text


async def _widen_fetch_refspec(repo: Path) -> None:
    """Widen ``remote.origin.fetch`` to ALL heads so any future ``git fetch``
    tracks every branch as ``origin/<branch>``.

    The clone is lean — ``git clone --branch=<B> --depth=N`` pins
    ``remote.origin.fetch`` to the single analysis branch. Widening it means the
    next-re-analysis update fetch (and a public-repo on-demand chat fetch) tracks
    all heads, not just the analysis branch.

    Local config write — no network, no credentials. Best-effort: a failure does
    NOT fail the clone (the checkout is already valid; this only enables the
    branch-review convenience), so we log and move on.
    """
    try:
        rc, stderr_text = await _run_subprocess(
            [
                "git", *SAFE_DIRECTORY_FLAGS, "-C", str(repo), "config",
                "remote.origin.fetch", "+refs/heads/*:refs/remotes/origin/*",
            ],
            env=os.environ.copy(),
        )
    except FileNotFoundError:
        return
    if rc != 0:
        logger.warning(
            "clone_or_pull_repo: could not widen remote.origin.fetch in %s: %s",
            repo, _tail(stderr_text, 5),
        )


#: How many heads one mirror fetch names. The unit of progress that is KEPT: a batch
#: that finishes stays in the clone even if the pass is stopped right after it.
#:
#: An estimate, not a measurement: the one production pack a heavy pass left whole
#: (2026-09-15) held 9 663 commits at depth 50 — about 190 branch windows — in 330 MB
#: over roughly ten minutes, so ~1.7 MB and ~3 s per head, and ~2.5 minutes per batch
#: of fifty. Small enough to finish well inside a ten-minute activity; large enough
#: that an unchanged hour costs nothing and an ordinary one costs one fetch.
_MIRROR_BATCH_REFS = 50

#: A batch is not STARTED with less of the allowance left than this: it would only be
#: stopped mid-download, and a stopped download is exactly the debris this exists to
#: stop making. What is left waits for the next pass.
_MIRROR_MIN_BATCH_ALLOWANCE_S = 60.0

#: git refuses a whole fetch when one named source is gone — and a forge with thousands
#: of branches deletes some while a pass runs. The name is read back from the refusal.
_MISSING_REMOTE_REF_RE = re.compile(r"couldn't find remote ref refs/heads/(\S+)")

#: Why a pass left the clone behind its forge — the ``reason`` label of
#: ``branch_mirror_incomplete_passes_total``, read by ``BranchMirrorKeepsFallingBehind``.
MIRROR_GIT_FAILED = "git_failed"
MIRROR_OUT_OF_TIME = "out_of_time"


@dataclass
class MirrorOutcome:
    """What one mirror pass did — every number a reader needs to tell "nothing to do" from
    "could not do it" from "did part of it".

    ``deferred`` heads were new or moved and are NOT in the clone yet: the allowance ran out,
    or the forge stopped answering. They are the next pass's work, not a failure of this one;
    ``failures`` says why a pass stopped short, in git's own words.
    """

    listed: int = 0
    changed: int = 0
    fetched: int = 0
    pruned: int = 0
    deferred: int = 0
    failures: list[str] = field(default_factory=list)
    #: Set when another writer held the clone for the whole wait, so the pass never started:
    #: nothing was listed, and every head the forge moved waits for the next pass.
    waited_out: str = ""

    def summary(self) -> str:
        if self.waited_out:
            return f"not started — {self.waited_out}; the next pass mirrors instead"
        text = (
            f"{self.listed} head(s) listed, {self.changed} new or moved, {self.fetched} "
            f"fetched, {self.pruned} removed, {self.deferred} deferred to the next pass"
        )
        if self.failures:
            text += " — " + "; ".join(self.failures)
        return text

    @property
    def behind_because(self) -> str:
        """Why the pass left the clone behind its forge, or ``""`` when it did not.

        A failure wins over deferral: a failed batch puts its heads back into ``deferred``, and
        the failure is the cause of that, not a second finding. A pass that waited the clone
        out ran out of time before it could start, so it counts with the passes that ran out
        of time mid-way — git never ran, so it cannot have failed.
        """
        if self.failures:
            return MIRROR_GIT_FAILED
        if self.deferred or self.waited_out:
            return MIRROR_OUT_OF_TIME
        return ""


async def _list_remote_heads(
    repo: Path, *, git_username: str, git_token: str, insteadof_url: str,
) -> tuple[dict[str, str] | None, str]:
    """The forge's heads as ``{branch: sha}``, or ``(None, why)`` when it did not answer.

    A forge branch named ``HEAD`` is left out: it cannot be mirrored. Its place in the clone,
    ``refs/remotes/origin/HEAD``, is git's alias for the default branch, and a fetch into that
    symbolic ref writes THROUGH it onto ``origin/<default>``. Measured on the stand's and
    production's ``huge-crm`` (2026-09-25, reflog ``+refs/heads/HEAD:refs/remotes/origin/HEAD:
    forced-update``): every other hourly pass moved ``origin/develop`` onto that branch's commit
    and the next one fetched develop back. Nothing tracked is lost — the branch sweep never read
    such a branch (``list_branches`` skips ``origin/HEAD``) — but the branch is not in the clone,
    so a reader of the clone cannot see it either.
    """
    args = _git_argv(
        ["-C", str(repo), "ls-remote", "--heads", "origin"],
        git_username=git_username, git_token=git_token, insteadof_url=insteadof_url,
    )
    try:
        rc, stdout, stderr_text = await _run_git_capture(
            args, env=_subprocess_env(git_username, git_token),
        )
    except OSError as exc:
        return None, f"could not run git ls-remote: {exc}"
    if rc != 0:
        return None, f"git ls-remote failed: {_tail(stderr_text, 3)}"
    heads: dict[str, str] = {}
    for line in stdout.splitlines():
        sha, _, ref = line.partition("\t")
        if not ref.startswith("refs/heads/"):
            continue
        name = ref.removeprefix("refs/heads/")
        if name == "HEAD":
            logger.info(
                "branch mirror of %s: the forge has a branch named HEAD — not mirrored, because "
                "the clone's origin/HEAD is the alias of the default branch and a fetch into it "
                "would move that branch", repo,
            )
            continue
        heads[name] = sha.strip()
    return heads, ""


async def _list_mirrored_heads(repo: Path) -> tuple[dict[str, str] | None, str]:
    """The clone's ``origin/*`` as ``{branch: sha}``; the ``origin/HEAD`` symref is not a head.

    Nor is a forge branch of that name ever fetched into it — see :func:`_list_remote_heads`.
    """
    try:
        rc, stdout, stderr_text = await _run_git_capture(
            [
                "git", *SAFE_DIRECTORY_FLAGS, "-C", str(repo), "for-each-ref",
                "--format=%(objectname) %(refname) %(symref)", "refs/remotes/origin/",
            ],
            env=os.environ.copy(),
        )
    except OSError as exc:
        return None, f"could not read the clone's refs: {exc}"
    if rc != 0:
        return None, f"could not read the clone's refs: {_tail(stderr_text, 3)}"
    mirrored: dict[str, str] = {}
    for line in stdout.splitlines():
        sha, _, rest = line.partition(" ")
        ref, _, symref = rest.partition(" ")
        if symref.strip():
            continue
        mirrored[ref.removeprefix("refs/remotes/origin/")] = sha
    return mirrored, ""


async def _prune_mirrored_heads(repo: Path, gone: list[str]) -> str:
    """Drop ``origin/<name>`` for heads the forge no longer has, in one ref transaction.

    Refs only, never objects: ``_merges_from_vanished`` still asks git about a vanished
    branch's recorded tip, which works because the objects outlive the ref.
    """
    commands = "".join(f"delete refs/remotes/origin/{name}\n" for name in gone)
    try:
        rc, _, stderr_text = await _run_git_capture(
            ["git", *SAFE_DIRECTORY_FLAGS, "-C", str(repo), "update-ref", "--stdin"],
            env=os.environ.copy(), stdin=commands.encode(),
        )
    except OSError as exc:
        return f"could not remove {len(gone)} vanished head(s): {exc}"
    if rc != 0:
        return f"could not remove {len(gone)} vanished head(s): {_tail(stderr_text, 3)}"
    return ""


async def _fetch_heads(
    repo: Path, names: list[str], *,
    git_username: str, git_token: str, insteadof_url: str, depth: int,
) -> tuple[int, str]:
    """Fetch ``names`` into ``origin/*``. Returns ``(heads fetched, why it stopped short)``.

    A head deleted upstream since the listing makes git refuse the whole fetch; it is
    dropped and the rest retried, so a forge that deletes branches while a pass runs does
    not sink the other forty-nine. Any other refusal ends the batch — the forge or the
    network is failing, and the next batch would only meet the same answer.
    """
    batch = list(names)
    while batch:
        args = _git_argv(
            ["-C", str(repo), "fetch"],
            git_username=git_username, git_token=git_token, insteadof_url=insteadof_url,
        )
        args.extend(fetch_depth_args(repo, depth))
        # Heads only. Nothing in Council reads a tag — the branch sweep walks
        # ``refs/remotes/origin/*`` and the chat asks for branches — while git
        # otherwise follows every tag into what it fetches: 498 on the repository
        # that wedged this pipeline, 1 715 on production's heaviest, for nobody.
        args.extend(["--no-tags", "origin"])
        args.extend(f"+refs/heads/{name}:refs/remotes/origin/{name}" for name in batch)
        try:
            rc, stderr_text = await _run_subprocess(
                args, env=_subprocess_env(git_username, git_token),
                timeout=_MIRROR_FETCH_TIMEOUT_SECONDS,
            )
        except OSError as exc:
            return 0, f"could not run git fetch: {exc}"
        if rc == 0:
            return len(batch), ""
        vanished = set(_MISSING_REMOTE_REF_RE.findall(stderr_text)) & set(batch)
        if not vanished:
            return 0, f"fetch of {len(batch)} head(s) failed: {_tail(stderr_text, 3)}"
        batch = [name for name in batch if name not in vanished]
    return 0, ""


#: How long the hourly mirror queues behind another writer of the same clone, in seconds —
#: at most, and never past what is left of its activity's allowance (``bounded_timeout``).
#: The other writer is an analysis's clone step, and on a fresh clone of a large repository
#: that can outlast any wait worth making: the mirror then reports it waited the clone out and
#: leaves the work to the next pass, which is what it would have done with a clone it could
#: not reach.
_MIRROR_WRITER_WAIT_S = 300.0


async def populate_remote_branches(
    repo: Path, *, git_username: str, git_token: str, depth: int,
) -> MirrorOutcome:
    """The branch mirror for a caller that does not already hold the clone (the hourly refresh).

    Queues behind any other writer of the same clone first — see :func:`clone_writer` for why
    two writers of one clone must take turns, and :data:`_MIRROR_WRITER_WAIT_S` for how long.
    The mirror itself is :func:`_mirror_remote_branches`.
    """
    try:
        async with clone_writer(repo, wait=bounded_timeout(_MIRROR_WRITER_WAIT_S)):
            return await _mirror_remote_branches(
                repo, git_username=git_username, git_token=git_token, depth=depth,
            )
    except CloneBusyError as exc:
        outcome = MirrorOutcome(waited_out=str(exc))
        _report_mirror(repo, outcome)
        return outcome


async def _mirror_remote_branches(
    repo: Path, *, git_username: str, git_token: str, depth: int,
) -> MirrorOutcome:
    """Keep the clone's ``origin/*`` equal to the forge's heads, in batches whose progress is KEPT.

    Called only by a caller that HOLDS the clone (:func:`clone_writer`).

    **What this does NOT do.** It never finishes a large catch-up in one pass when the
    allowance is short: what does not fit is counted as ``deferred`` and fetched by the next
    pass, so a clone can trail its forge by several passes after a burst. It does not remove a
    head when the forge lists NO heads at all — that is reported as a failure and nothing is
    deleted. A COLD mirror (a fresh clone, every head new) costs more in batches than in one
    fetch — each batch negotiates alone and re-receives shared history: 6.5 MB against 1.8 MB
    on a 2 600-head model — paid once per clone. And it never raises: the checkout it follows
    has already succeeded.

    **Why it names only the heads that moved.** With many heads, a shallow wildcard fetch
    (``--depth=N +refs/heads/*:refs/remotes/origin/*``) re-downloads the depth windows of EVERY
    branch when NOTHING moved: 0 bytes at 400 branches and 178 KB at 800 on a model, 6.8 MB at
    2 600, and ~300 MB an hour on production's 2 597-head ``huge-crm`` (2026-09-21 10:18Z: eight
    minutes of download, ``refreshed refs for 0/1``). The pack such a pass left behind held
    9 663 commits from 2016–2025 — it looked like two hundred branches of new work and was the
    idle hour. An idle pass here runs no fetch at all.

    Why a mirror at all: the read-only AI Chat inspects any branch or merge request locally
    (``git log origin/<branch>``), private repositories included, and the chat's host user has
    no forge credentials; the orchestrator does (``_git_argv`` + ``_subprocess_env``). The
    branch sweep reads the same refs.

    Why batches: this used to be ONE fetch of ``+refs/heads/*:refs/remotes/origin/*`` — and a
    fetch is indivisible, so one stopped at 99 % had brought in nothing and the next started
    from zero. Most hourly passes on production finished in seconds; some needed ~330 MB, could
    not finish inside the activity's ten minutes, and each left a ``tmp_pack_*`` behind — 171 of
    them filled the disk on 2026-09-20. Now the forge is asked for its heads (``ls-remote``),
    only new or moved ones are fetched, ``_MIRROR_BATCH_REFS`` at a time, and a batch is not
    started without ``_MIRROR_MIN_BATCH_ALLOWANCE_S`` of the allowance left.

    Heads deleted upstream are removed from the clone — the job ``--prune`` used to do (D5,
    2026-08-02): the sweep reads this clone, and a branch that lingers here stays ``active`` in
    the graph, so ADR-061 §12 — archive the knowledge of a branch abandoned without a merge —
    never fires. Kept lean with ``--depth``: a diff against a base older than the depth may be
    partial; deepen the configured clone depth if that matters.
    """
    outcome = MirrorOutcome()
    # The heaviest git in the pipeline, so the one most likely to have been stopped
    # mid-write last time. Clear what it left before adding to it: a `shallow.lock`
    # stops the fetch dead (nineteen days, 2026-07-15), and half-received packs fill
    # the disk (2026-09-20).
    clear_git_debris(repo)
    # Widen the stored refspec so a plain fetch (a public-repo chat fetching on demand)
    # tracks every head too.
    await _widen_fetch_refspec(repo)
    insteadof_url = await _resolve_remote_url(repo, "origin")

    remote, why = await _list_remote_heads(
        repo, git_username=git_username, git_token=git_token, insteadof_url=insteadof_url,
    )
    if remote is None:
        outcome.failures.append(why)
        _report_mirror(repo, outcome)
        return outcome
    mirrored, why = await _list_mirrored_heads(repo)
    if mirrored is None:
        outcome.failures.append(why)
        _report_mirror(repo, outcome)
        return outcome
    outcome.listed = len(remote)

    if not remote:
        # An empty answer is not evidence enough to delete every branch: removing refs is
        # what archives branch knowledge downstream, and "the forge listed nothing" is far
        # more often a forge or permission fault than a repository with no branches.
        outcome.failures.append("the forge listed no heads — nothing removed")
    else:
        gone = sorted(set(mirrored) - set(remote))
        if gone:
            failure = await _prune_mirrored_heads(repo, gone)
            if failure:
                outcome.failures.append(failure)
            else:
                outcome.pruned = len(gone)

    changed = sorted(name for name, sha in remote.items() if mirrored.get(name) != sha)
    outcome.changed = len(changed)
    pending = changed
    while pending:
        left = remaining()
        if left is not None and left < _MIRROR_MIN_BATCH_ALLOWANCE_S:
            break
        batch, pending = pending[:_MIRROR_BATCH_REFS], pending[_MIRROR_BATCH_REFS:]
        fetched, failure = await _fetch_heads(
            repo, batch, git_username=git_username, git_token=git_token,
            insteadof_url=insteadof_url, depth=depth,
        )
        outcome.fetched += fetched
        if failure:
            outcome.failures.append(failure)
            pending = batch + pending
            break
    outcome.deferred = len(pending)
    if remote:
        await _record_mirror_state(repo, remote)
    _report_mirror(repo, outcome)
    return outcome


#: Where a mirror pass records which of the forge's heads the clone still lacks (ADR-167).
#: Inside ``.git`` so it lives and dies with the clone: a fresh clone starts without one, and
#: the sweep reads "no record" as "cannot vouch for the forge's branches" — never as "nothing
#: is missing".
MIRROR_STATE_FILE = "ai-council-mirror.json"


@dataclass(frozen=True)
class MirrorState:
    """What the last mirror pass that could list the forge left in the clone.

    ``absent`` names heads the forge listed and the clone does not hold: new heads a pass had
    no allowance left to fetch (ADR-115), which is exactly the population a sweep would
    otherwise mark deleted — and bring back later under a new incarnation that hides every
    anchor written before (production 2026-09-25: 20 entries of one project).
    """

    listed_at: str
    forge_heads: int
    absent: tuple[str, ...]


def _record_path(repo: Path, name: str) -> Path | None:
    """Where a mirror keeps a record of *name* inside the clone's git directory.

    A worktree's ``.git`` is a FILE; a Council clone never is one. Refusing to guess where such a
    git directory lives costs only the record, and its reader then defers deletions.
    """
    git_dir = repo / ".git"
    return git_dir / name if git_dir.is_dir() else None


def _mirror_state_path(repo: Path) -> Path | None:
    return _record_path(repo, MIRROR_STATE_FILE)


def _write_record(repo: Path, path: Path, record: Mapping[str, object]) -> None:
    """Replace *path* with *record* whole — a reader sees the old record or the new, never half."""
    staging = path.with_name(path.name + ".tmp")
    try:
        staging.write_text(json.dumps(record), encoding="utf-8")
        os.replace(staging, path)
    except OSError:
        logger.warning("mirror of %s: could not record %s", repo, path.name, exc_info=True)


async def _record_mirror_state(repo: Path, remote: dict[str, str]) -> None:
    """Write which of *remote*'s heads the clone lacks, MEASURED after the pass.

    Measured rather than derived from the pass's own bookkeeping: a batch that failed half-way,
    a head the forge deleted between listing and fetching, or another writer's fetch all change
    what the clone holds, and the sweep asks about the clone. One ``for-each-ref`` buys that.
    A clone git cannot list is left WITHOUT a new record — the previous one still describes it,
    since nothing was fetched that git could see.
    """
    path = _mirror_state_path(repo)
    if path is None:
        logger.warning("branch mirror of %s: no git directory to record its state in", repo)
        return
    after, why = await _list_mirrored_heads(repo)
    if after is None:
        logger.warning("branch mirror of %s: state not recorded — %s", repo, why)
        return
    _write_record(repo, path, {
        "listed_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "forge_heads": len(remote),
        "absent": sorted(set(remote) - set(after)),
    })


def read_mirror_state(repo: Path) -> tuple[MirrorState | None, str]:
    """The clone's last mirror record, or ``(None, why)`` when there is nothing to vouch with.

    **What this does NOT do.** It does not say the record is current: it is what the LAST pass
    that could list the forge measured. A branch created on the forge since then is in neither
    the record nor the clone — and not in the graph either, so no reader can mistake it for a
    deletion. A branch deleted since then still sits in the clone, because pruning is the
    mirror's job too; the sweep keeps it active one pass longer, which is the safe direction.
    """
    path = _mirror_state_path(repo)
    if path is None:
        return None, "the clone has no git directory the branch mirror could record into"
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None, "the branch mirror has not listed the forge's heads for this clone yet"
    except OSError as exc:
        return None, f"the branch mirror's record could not be read: {exc}"
    try:
        data = json.loads(raw)
        return MirrorState(
            listed_at=str(data["listed_at"]),
            forge_heads=int(data["forge_heads"]),
            absent=tuple(str(name) for name in data["absent"]),
        ), ""
    except (ValueError, KeyError, TypeError) as exc:
        return None, f"the branch mirror's record is malformed: {exc}"


def mirror_label(repo: Path) -> str:
    """How a clone is named on the mirror metric: its path under ``clones_dir``.

    ``<project_id>/<repo>`` is what an admin can find on disk and in the log line; a path
    outside ``clones_dir`` (none in production) keeps its full spelling rather than guessing.
    """
    try:
        return str(repo.relative_to(settings.clones_dir))
    except ValueError:
        return str(repo)


def _report_mirror(repo: Path, outcome: MirrorOutcome) -> None:
    """Count the pass, and write one line for it — a warning whenever it left the clone behind.

    The ONE place every pass ends, so neither caller (the hourly refresh, the analysis clone)
    can forget either half. Both reasons are touched first: the series then exists at zero, so
    "0" reads as "every head arrived" and a first bad pass has a sample to grow from.

    A merge-request mirror pass (:class:`MergeRequestMirrorOutcome`, ADR-181) ends here too and
    counts on the same series: the question the alert asks — does this clone keep falling behind
    its forge — has one answer for both kinds of ref, and it counts HOURS with a bad pass, so two
    passes in one hour are one sample. Its line starts the same way ("branch mirror of <clone>:"),
    which is where the alert's description sends the reader, and names the merge requests.
    """
    label = mirror_label(repo)
    for reason in (MIRROR_GIT_FAILED, MIRROR_OUT_OF_TIME):
        branch_mirror_incomplete_passes_total.labels(clone=label, reason=reason)
    if reason := outcome.behind_because:
        branch_mirror_incomplete_passes_total.labels(clone=label, reason=reason).inc()
        logger.warning("branch mirror of %s: %s", repo, outcome.summary())
    elif outcome.changed or outcome.pruned:
        logger.info("branch mirror of %s: %s", repo, outcome.summary())


#: How long a clone's own maintenance may run, at most and never past the allowance.
_MAINTENANCE_TIMEOUT_S = 300.0

#: Maintenance is not STARTED with less of the allowance left than this: a repack stopped half-way
#: leaves the same `tmp_pack_*` debris ADR-115 exists to stop making, and the next pass maintains.
_MAINTENANCE_MIN_ALLOWANCE_S = 120.0


async def maintain_clone(repo: Path) -> str:
    """Run git's automatic maintenance on a Council clone in the FOREGROUND, under its lock (ADR-181).

    Returns ``""`` when it ran (``gc --auto`` does nothing until git's own thresholds say so), or
    why it did not.

    **What this does NOT do.** It never runs detached, and it is the only maintenance a Council
    clone gets: every git Council starts carries ``NO_BACKGROUND_MAINTENANCE_FLAGS``, because
    maintenance git starts by itself runs detached, outlives the clone's lock, and rewrote
    ``.git/shallow`` under the merge-request mirror's next fetch on keycloak. It does not run
    without the allowance to finish (``_MAINTENANCE_MIN_ALLOWANCE_S``): a repository whose repack
    does not fit keeps its packs until a pass with time to spare — a slower clone, never a broken
    one. It queues behind the clone's other writers like the mirrors do, and gives up after the
    same wait.
    """
    left = remaining()
    if left is not None and left < _MAINTENANCE_MIN_ALLOWANCE_S:
        return (
            f"not started — {left:.0f}s of the allowance left, and a maintenance stopped half-way "
            "is debris; the next pass maintains"
        )
    try:
        async with clone_writer(repo, wait=bounded_timeout(_MIRROR_WRITER_WAIT_S)):
            clear_git_debris(repo)
            rc, stderr_text = await _run_subprocess(
                [
                    # Foreground by construction: `gc --auto` honours autoDetach, and a detached
                    # gc is exactly what this exists to replace. NOT the no-maintenance flags —
                    # `gc.auto=0` would make `gc --auto` a no-op.
                    "git", *SAFE_DIRECTORY_FLAGS,
                    "-c", "gc.autoDetach=false", "-c", "maintenance.autoDetach=false",
                    "-C", str(repo), "gc", "--auto", "--quiet",
                ],
                env=os.environ.copy(), timeout=_MAINTENANCE_TIMEOUT_S,
            )
    except CloneBusyError as exc:
        return f"not started — {exc}"
    except OSError as exc:
        return f"could not run git gc: {exc}"
    if rc != 0:
        return f"git gc --auto failed: {_tail(stderr_text, 3)}"
    return ""


# ---------------------------------------------------------------------------
# Merge requests opened from forks (ADR-181)
# ---------------------------------------------------------------------------

#: How many merge-request heads one fetch names — the same unit of KEPT progress as a branch
#: batch (:data:`_MIRROR_BATCH_REFS`). Each head is fetched at ``--depth=1``: a line needs only its
#: tip — an overlay diffs two trees, and the review clone fetches its own history — so a batch
#: costs fifty heads' trees minus what the clone already holds.
_MERGE_REQUEST_BATCH_REFS = 50

#: git names a merge request's missing head the way it names a missing branch, and refuses the
#: whole fetch for it. GitLab removes the head refs of closed merge requests, so one closed
#: between the listing and the fetch would otherwise sink its forty-nine neighbours. A head
#: fetched from a fork is a branch there (ADR-213), deleted the same way.
_MISSING_MERGE_REQUEST_REF_RE = re.compile(
    rf"couldn't find remote ref ((?:{HEAD_REF_PATTERN})|refs/heads/\S+)",
)

#: git's words for a fork that serves this connection nothing at all — gone, or private to it.
#: Asking again would not change them, so its heads are "not served", never the pass's failure.
#: Written from git's own messages (``repository '…' not found``, a path that is no repository,
#: an HTTP 403); Bitbucket's answer for a fork the user may not read was not measured (ADR-213).
_FORK_SERVES_NOTHING_RE = re.compile(
    r"repository '[^']*' not found|Repository not found|does not appear to be a git repository"
    r"|The requested URL returned error: 403",
    re.IGNORECASE,
)

#: What git refuses in a branch name (``git check-ref-format``), and so what a fork's source
#: branch may not carry: it becomes half of a refspec on git's command line, where a ``:`` would
#: name a destination of the sender's choosing.
_NOT_IN_A_BRANCH_NAME_RE = re.compile(r"[\x00-\x20\x7f~^:?*\[\\]|\.\.|@\{|//|/\.|\.lock(?:/|$)")

#: A commit id as git prints one. A head is written onto ``update-ref --stdin``, one command per
#: line, so anything else — a newline above all — would be a command of its own.
_OBJECT_ID_RE = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")


@dataclass(frozen=True)
class MergeRequestHead:
    """One open merge request from a fork, as its forge listed it (ADR-181).

    ``line`` is the Council line its head is kept on (``pull/53258``); ``head_ref`` is the forge's
    own ref for that head IN THIS repository (``refs/pull/53258/head``); ``head_sha`` is where it
    pointed when listed. ``target_branch`` becomes the line's parent — a fact the forge states,
    where for an ordinary branch the sweep can only guess.

    A forge that keeps no ref for the head in the target (Bitbucket, ADR-213) leaves ``head_ref``
    empty and names the fork instead: ``source_clone_url``, where the head is ``source_branch``.
    """

    line: str
    number: int
    head_ref: str
    head_sha: str
    target_branch: str
    source_repository: str = ""
    source_branch: str = ""
    source_clone_url: str = ""

    def recorded(self) -> MergeRequestLine:
        """What the merge-request record keeps of this head's line."""
        return MergeRequestLine(
            number=self.number, target_branch=self.target_branch,
            source_repository=self.source_repository, source_clone_url=self.source_clone_url,
        )


@dataclass
class MergeRequestMirrorOutcome(MirrorOutcome):
    """What one merge-request mirror pass did: :class:`MirrorOutcome`'s counts, plus three.

    ``pointed`` heads were already in the clone and got their line without a fetch — a
    ``--depth=1`` fetch of a commit the clone holds marks it shallow and cuts the history of every
    branch running through it. ``kept_unlisted`` lines were missing from a listing cut at the cap,
    where "closed" cannot be told from "beyond the cap", so nothing was removed. ``unserved``
    heads were listed and the forge would not serve them (GitLab drops the head ref of a merge
    request closed since the listing).
    """

    pointed: int = 0
    kept_unlisted: int = 0
    unserved: int = 0
    #: Heads of forks on a host other than the repository's, never fetched: the credential is the
    #: repository's, and sent there it would be handed to whoever answers (ADR-213).
    foreign: int = 0

    def summary(self) -> str:
        if self.waited_out:
            return (
                f"merge requests from forks: not started — {self.waited_out}; "
                "the next pass mirrors instead"
            )
        text = (
            f"merge requests from forks: {self.listed} head(s) listed, {self.changed} new or "
            f"moved, {self.fetched} fetched, {self.pointed} already in the clone, "
            f"{self.pruned} removed, {self.deferred} deferred to the next pass"
        )
        if self.unserved:
            text += f", {self.unserved} not served by the forge"
        if self.foreign:
            text += (
                f", {self.foreign} in a fork on another host than the repository — not fetched, "
                "the repository's credential stays on its own host"
            )
        if self.kept_unlisted:
            text += (
                f", {self.kept_unlisted} kept though not listed — the listing reached its cap, "
                "so a closed merge request cannot be told from one beyond it"
            )
        if self.failures:
            text += " — " + "; ".join(self.failures)
        return text


#: Where a merge-request mirror pass records what it listed and what the clone still lacks. Inside
#: ``.git`` like the branch mirror's record, and read the same way: no record means "the
#: merge-request mirror cannot vouch for this clone", never "no merge request is open".
MERGE_REQUEST_STATE_FILE = "ai-council-merge-requests.json"


@dataclass(frozen=True)
class MergeRequestLine:
    """What the record keeps of one merge request's line: what the sweep needs to write it, and
    the fork its head was fetched from — what the review clone needs to fetch it again (ADR-213)."""

    number: int
    target_branch: str
    source_repository: str = ""
    source_clone_url: str = ""

    @classmethod
    def read(cls, known: Mapping[str, object]) -> MergeRequestLine:
        """One line of the record as written; a key a record older than it lacks reads empty."""
        return cls(
            number=int(str(known["number"])), target_branch=str(known["target_branch"]),
            source_repository=str(known.get("source_repository") or ""),
            source_clone_url=str(known.get("source_clone_url") or ""),
        )


@dataclass(frozen=True)
class MergeRequestState:
    """What the last merge-request mirror pass that could list the forge left in the clone.

    ``lines`` holds every line that pass listed — and, when the listing was cut at the cap
    (``complete`` false), the lines it kept from the record before, since it could not call them
    closed. ``absent`` names lines listed and NOT in the clone after the pass: heads there was no
    allowance left to fetch, or heads the forge would not serve. They are open merge requests
    whatever the clone shows, and the sweep must not call them closed.
    """

    listed_at: str
    complete: bool
    lines: Mapping[str, MergeRequestLine]
    absent: tuple[str, ...]


async def populate_merge_request_heads(
    repo: Path,
    heads: Sequence[MergeRequestHead],
    *,
    complete: bool,
    git_username: str,
    git_token: str,
) -> MergeRequestMirrorOutcome:
    """The merge-request mirror for a caller that does not already hold the clone (ADR-181).

    Queues behind any other writer of the same clone first, exactly as the branch mirror does
    (:func:`populate_remote_branches`). The mirror itself is :func:`_mirror_merge_request_heads`.
    """
    try:
        async with clone_writer(repo, wait=bounded_timeout(_MIRROR_WRITER_WAIT_S)):
            return await _mirror_merge_request_heads(
                repo, heads, complete=complete, git_username=git_username, git_token=git_token,
            )
    except CloneBusyError as exc:
        outcome = MergeRequestMirrorOutcome(waited_out=str(exc))
        _report_mirror(repo, outcome)
        return outcome


def _mirrorable(head: MergeRequestHead) -> bool:
    """Is *head* one the mirror may put on a git command line? Refused rather than repaired.

    Its head ref must be a merge request's head ref naming its own line — or, with no head ref,
    its fork named and its source branch a name git would accept as a branch — and its commit a
    commit id: the ref becomes a refspec and the id a line of ``update-ref --stdin``, and a value
    that is anything else would be a refspec, or a command, of its sender's choosing.
    """
    try:
        named = (
            line_of_head_ref(head.head_ref) == head.line if head.head_ref
            else bool(head.source_clone_url) and _a_branch_name(head.source_branch)
        )
        return (
            named and merge_request_number(head.line) == head.number
            and _OBJECT_ID_RE.fullmatch(head.head_sha) is not None
        )
    except ValueError:
        return False


def _a_branch_name(name: str) -> bool:
    """Whether git would take *name* as a branch name (``git check-ref-format --branch``)."""
    return (
        bool(name) and name != "@" and _NOT_IN_A_BRANCH_NAME_RE.search(name) is None
        and not name.startswith(("-", "/", ".")) and not name.endswith(("/", "."))
    )


async def _mirror_merge_request_heads(
    repo: Path,
    heads: Sequence[MergeRequestHead],
    *,
    complete: bool,
    git_username: str,
    git_token: str,
) -> MergeRequestMirrorOutcome:
    """Keep ``refs/council/merge-requests/*`` equal to the forge's open merge requests from forks.

    Called only by a caller that HOLDS the clone (:func:`clone_writer`).

    **What this does NOT do.** It lists nothing itself: *heads* is the forge's listing, read by the
    caller, in the forge's order — most recently updated first, which is the order heads are
    fetched in, so a pass that runs out of allowance has brought in the merge requests people are
    looking at. It never removes a line the listing may merely have cut (``complete`` false). It
    never fetches a head the clone already holds, and never fetches deeper than one commit: a
    line is a tip for the overlay to diff; history, where a review needs it, is the review clone's
    to fetch. It does not keep a head the forge no longer lists — a closed merge request's line
    leaves the clone, and the sweep then calls it merged or deleted by the forge's word. And it
    never raises.

    **Why a head the clone holds is pointed at, not fetched.** ``git fetch --depth=1`` marks the
    commit it brings in as shallow, and a commit already in the clone is then cut off from its
    parents for EVERY ref: measured on this git, a pull request whose head was ``main~2`` cut
    ``origin/main`` from 6 commits to 4. So the heads are first looked up (one ``cat-file``), those
    present get their ref in one ``update-ref`` transaction, and only the rest are fetched.

    **Why batches**, and why a batch is not started without ``_MIRROR_MIN_BATCH_ALLOWANCE_S`` of
    the allowance left: as for the branch mirror — a fetch is indivisible, a batch that finishes is
    kept, and a stopped download is debris (ADR-115). What does not fit waits for the next pass
    and is named in the record's ``absent``.

    The cost is measured, not assumed: 512 open pull requests on ``keycloak/keycloak``
    (2026-09-28), all but a handful from forks — about eleven fetches of fifty the first time, and
    on an ordinary hour only the heads that moved.

    **Where the target keeps no ref for a head** (Bitbucket, ADR-213), it is fetched from the fork
    by its source branch — one fetch per fork, only on the repository's own host, since the
    credential is the repository's (:func:`_fetch_by_source`). The worst case, a fork per pull
    request, is a fetch per head; the first pass then spreads over several, as deferral allows.
    """
    wanted = [head for head in heads if _mirrorable(head)]
    if len(wanted) != len(heads):
        logger.warning(
            "branch mirror of %s: %d merge-request head(s) refused — not a merge request's head "
            "ref and commit id", repo, len(heads) - len(wanted),
        )
    outcome = MergeRequestMirrorOutcome(listed=len(wanted))
    clear_git_debris(repo)
    insteadof_url = await _resolve_remote_url(repo, "origin")

    mirrored, why = await _list_mirrored_merge_requests(repo)
    if mirrored is None:
        outcome.failures.append(why)
        _report_mirror(repo, outcome)
        return outcome

    listed = {head.line for head in wanted}
    gone = sorted(set(mirrored) - listed)
    if gone and not complete:
        outcome.kept_unlisted = len(gone)
        gone = []

    changed = [head for head in wanted if mirrored.get(head.line) != head.head_sha]
    outcome.changed = len(changed)
    present, why = await _commits_present(repo, [head.head_sha for head in changed])
    if present is None:
        # Not knowing what the clone holds, a shallow fetch could cut a branch's history: nothing
        # is fetched, and the heads wait for a pass that can ask.
        outcome.failures.append(why)
        present = set()
        fetchable: list[MergeRequestHead] = []
        waiting = list(changed)
    else:
        fetchable = [head for head in changed if head.head_sha not in present]
        waiting = []
    pointed = [head for head in changed if head.head_sha in present]

    failure = await _update_merge_request_refs(repo, gone=gone, pointed=pointed)
    if failure:
        outcome.failures.append(failure)
    else:
        outcome.pruned = len(gone)
        outcome.pointed = len(pointed)

    done = await _fetch_by_source(
        repo, fetchable, origin_url=insteadof_url, auth=_FetchAuth(git_username, git_token),
    )
    outcome.fetched, outcome.unserved, outcome.foreign = done.fetched, done.unserved, done.foreign
    outcome.failures.extend(done.failures)
    outcome.deferred = done.deferred + len(waiting)
    await _record_merge_request_state(repo, wanted, complete=complete)
    _report_mirror(repo, outcome)
    return outcome


async def _list_mirrored_merge_requests(repo: Path) -> tuple[dict[str, str] | None, str]:
    """The clone's merge-request lines as ``{line: sha}``, or ``(None, why)``."""
    try:
        rc, stdout, stderr_text = await _run_git_capture(
            [
                "git", *SAFE_DIRECTORY_FLAGS, "-C", str(repo), "for-each-ref",
                "--format=%(objectname) %(refname)", LOCAL_REF_NAMESPACE,
            ],
            env=os.environ.copy(),
        )
    except OSError as exc:
        return None, f"could not read the clone's merge-request refs: {exc}"
    if rc != 0:
        return None, f"could not read the clone's merge-request refs: {_tail(stderr_text, 3)}"
    mirrored: dict[str, str] = {}
    for row in stdout.splitlines():
        sha, _, ref = row.partition(" ")
        line = line_of_local_ref(ref.strip())
        if line:
            mirrored[line] = sha.strip()
    return mirrored, ""


async def _commits_present(repo: Path, shas: Sequence[str]) -> tuple[set[str] | None, str]:
    """Which of *shas* the clone already holds as commits — one ``cat-file`` for all of them."""
    if not shas:
        return set(), ""
    try:
        rc, stdout, stderr_text = await _run_git_capture(
            [
                "git", *SAFE_DIRECTORY_FLAGS, "-C", str(repo), "cat-file",
                "--batch-check=%(objectname) %(objecttype)",
            ],
            env=os.environ.copy(), stdin="".join(f"{sha}\n" for sha in shas).encode(),
        )
    except OSError as exc:
        return None, f"could not ask the clone which merge-request heads it holds: {exc}"
    if rc != 0:
        return None, (
            f"could not ask the clone which merge-request heads it holds: {_tail(stderr_text, 3)}"
        )
    present: set[str] = set()
    for row in stdout.splitlines():
        sha, _, kind = row.partition(" ")
        if kind.strip() == "commit":
            present.add(sha.strip())
    return present, ""


async def _update_merge_request_refs(
    repo: Path, *, gone: Sequence[str], pointed: Sequence[MergeRequestHead],
) -> str:
    """Remove the lines of closed merge requests and point lines at heads the clone holds.

    One ref transaction, refs only — never objects: a closed merge request's head is still
    something the sweep can ask git about while its line is being marked.
    """
    commands = "".join(f"delete {local_ref_of(line)}\n" for line in gone) + "".join(
        f"update {local_ref_of(head.line)} {head.head_sha}\n" for head in pointed
    )
    if not commands:
        return ""
    try:
        rc, _, stderr_text = await _run_git_capture(
            ["git", *SAFE_DIRECTORY_FLAGS, "-C", str(repo), "update-ref", "--stdin"],
            env=os.environ.copy(), stdin=commands.encode(),
        )
    except OSError as exc:
        return f"could not update {len(gone) + len(pointed)} merge-request line(s): {exc}"
    if rc != 0:
        return (
            f"could not update {len(gone) + len(pointed)} merge-request line(s): "
            f"{_tail(stderr_text, 3)}"
        )
    return ""


@dataclass(frozen=True)
class _FetchAuth:
    """The repository's credential, as a fetch's credential helper presents it."""

    username: str
    token: str


@dataclass(frozen=True)
class _HeadSource:
    """Where one group of merge-request heads is fetched from (ADR-181, ADR-213).

    The repository itself — ``origin``, each head under its forge's head ref — or one fork of it,
    each head its source branch there. ``pin`` is the address git must resolve as itself
    (:func:`_git_argv`): the repository's configured URL, or the fork's.
    """

    remote: str
    pin: str

    @property
    def is_fork(self) -> bool:
        return self.remote != "origin"

    def ref_of(self, head: MergeRequestHead) -> str:
        return f"refs/heads/{head.source_branch}" if self.is_fork else head.head_ref


@dataclass
class _Fetched:
    """What fetching the heads the clone lacked did, source by source."""

    fetched: int = 0
    unserved: int = 0
    foreign: int = 0
    deferred: int = 0
    failures: list[str] = field(default_factory=list)


def _sources_of(
    heads: Sequence[MergeRequestHead], origin_url: str,
) -> tuple[list[tuple[_HeadSource, list[MergeRequestHead]]], int]:
    """*heads* grouped by where each is fetched from, in the order each group's first head was
    listed — and how many sit in a fork on another host, which are fetched from nowhere.

    A fork is judged against the repository's CONFIGURED address: one that could not be read
    (``origin_url`` empty) is no evidence, so every fork is then on "another host".
    """
    groups: dict[str, list[MergeRequestHead]] = {}
    foreign = 0
    for head in heads:
        if head.head_ref:
            groups.setdefault("origin", []).append(head)
        elif fork_shares_the_host(head.source_clone_url, origin_url):
            groups.setdefault(head.source_clone_url, []).append(head)
        else:
            foreign += 1
    return [
        (_HeadSource(remote=key, pin=origin_url if key == "origin" else key), group)
        for key, group in groups.items()
    ], foreign


async def _fetch_by_source(
    repo: Path, heads: Sequence[MergeRequestHead], *, origin_url: str, auth: _FetchAuth,
) -> _Fetched:
    """Fetch *heads* source by source, in batches, until done, out of allowance, or failed.

    A fork's heads can only be named in that fork, so each fork costs a fetch of its own — the
    worst case is a fork per merge request. A pass therefore stops between forks as it stops
    between batches, and everything it did not reach is ``deferred`` to the next pass.
    """
    sources, foreign = _sources_of(heads, origin_url)
    done = _Fetched(foreign=foreign)
    for index, (source, group) in enumerate(sources):
        left = await _fetch_in_batches(repo, source, group, auth=auth, done=done)
        if left:
            done.deferred = len(left) + sum(len(rest) for _, rest in sources[index + 1:])
            break
    return done


async def _fetch_in_batches(
    repo: Path, source: _HeadSource, heads: Sequence[MergeRequestHead], *,
    auth: _FetchAuth, done: _Fetched,
) -> list[MergeRequestHead]:
    """Fetch one source's *heads*; return those left when the pass must stop.

    A batch is not started without ``_MIRROR_MIN_BATCH_ALLOWANCE_S`` of the allowance left: a fetch
    is indivisible, a batch that finishes is kept, and a stopped download is debris (ADR-115). A
    failed fetch stops the pass too, its reason in ``done.failures``.
    """
    pending = list(heads)
    while pending:
        left = remaining()
        if left is not None and left < _MIRROR_MIN_BATCH_ALLOWANCE_S:
            return pending
        batch, pending = pending[:_MERGE_REQUEST_BATCH_REFS], pending[_MERGE_REQUEST_BATCH_REFS:]
        fetched, unserved, failure = await _fetch_merge_request_heads(
            repo, batch, source=source, auth=auth,
        )
        done.fetched += fetched
        done.unserved += unserved
        if failure:
            done.failures.append(failure)
            return batch + pending
    return []


async def _fetch_merge_request_heads(
    repo: Path, heads: Sequence[MergeRequestHead], *, source: _HeadSource, auth: _FetchAuth,
) -> tuple[int, int, str]:
    """Fetch *heads* from *source* onto their lines. ``(fetched, not served, why it stopped short)``.

    A head the forge no longer serves makes git refuse the whole fetch; it is dropped and the rest
    retried, as in :func:`_fetch_heads`. A fork that serves nothing at all is :func:`_refused` —
    not the pass's failure. Any other refusal ends the batch.
    """
    batch = list(heads)
    unserved = 0
    while batch:
        try:
            rc, stderr_text = await _run_subprocess(
                _head_fetch_argv(repo, batch, source=source, auth=auth),
                env=_subprocess_env(auth.username, auth.token),
                timeout=_MIRROR_FETCH_TIMEOUT_SECONDS,
            )
        except OSError as exc:
            return 0, unserved, f"could not run git fetch: {exc}"
        if rc == 0:
            return len(batch), unserved, ""
        missing = set(_MISSING_MERGE_REQUEST_REF_RE.findall(stderr_text))
        served = [head for head in batch if source.ref_of(head) not in missing]
        if len(served) == len(batch):
            return _refused(source, batch, stderr_text, unserved)
        unserved += len(batch) - len(served)
        batch = served
    return 0, unserved, ""


def _head_fetch_argv(
    repo: Path, heads: Sequence[MergeRequestHead], *, source: _HeadSource, auth: _FetchAuth,
) -> list[str]:
    args = _git_argv(
        ["-C", str(repo), "fetch"],
        git_username=auth.username, git_token=auth.token, insteadof_url=source.pin,
    )
    # One commit per head (see _MERGE_REQUEST_BATCH_REFS), and no tags, as for the branches.
    args.extend(["--depth=1", "--no-tags", source.remote])
    args.extend(f"+{source.ref_of(head)}:{local_ref_of(head.line)}" for head in heads)
    return args


def _refused(
    source: _HeadSource, heads: Sequence[MergeRequestHead], stderr_text: str, unserved: int,
) -> tuple[int, int, str]:
    """A fetch git refused for something other than a missing head.

    From the repository itself, the pass's failure. From a fork, the same — unless the fork serves
    this connection nothing at all (:data:`_FORK_SERVES_NOTHING_RE`): one person deleting their
    fork must not fail every pass of a repository, so its heads are not served, and the next fork
    is asked.
    """
    if source.is_fork and _FORK_SERVES_NOTHING_RE.search(stderr_text):
        logger.warning(
            "merge-request mirror: the fork %s served none of %d head(s): %s",
            source.remote, len(heads), _tail(stderr_text, 3),
        )
        return 0, unserved + len(heads), ""
    where = f" from the fork {source.remote}" if source.is_fork else ""
    return 0, unserved, (
        f"fetch of {len(heads)} merge-request head(s){where} failed: {_tail(stderr_text, 3)}"
    )


async def _record_merge_request_state(
    repo: Path, heads: Sequence[MergeRequestHead], *, complete: bool,
) -> None:
    """Write what the pass listed and which listed lines the clone lacks, MEASURED after it.

    Measured for the same reason as the branch mirror's record: the sweep asks about the clone,
    not about what the pass meant to do. A clone git cannot list keeps its previous record.
    """
    path = _record_path(repo, MERGE_REQUEST_STATE_FILE)
    if path is None:
        logger.warning("branch mirror of %s: no git directory to record merge requests in", repo)
        return
    after, why = await _list_mirrored_merge_requests(repo)
    if after is None:
        logger.warning("branch mirror of %s: merge requests not recorded — %s", repo, why)
        return
    lines: dict[str, MergeRequestLine] = {}
    if not complete:
        previous, _ = read_merge_request_state(repo)
        if previous is not None:
            lines.update({
                line: known for line, known in previous.lines.items() if line in after
            })
    lines.update({head.line: head.recorded() for head in heads})
    _write_record(repo, path, {
        "listed_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "complete": complete,
        "lines": {line: asdict(known) for line, known in sorted(lines.items())},
        "absent": sorted({head.line for head in heads} - set(after)),
    })


async def merge_request_fork(repo: Path, sha: str, *, of_remote: str) -> str:
    """The fork the mirror fetched a line's head *sha* from, in *repo*, or ``""`` (ADR-213).

    For the review clone, which must fetch the same head — and its history — where it lives: a
    forge that keeps no ref for the head in the target has it in the fork alone. Answered only by
    the clone of *of_remote*, told by its CONFIGURED origin, and only when *sha* is the tip of a
    merge-request line the record says came from a fork. Reads, never writes, never raises.
    """
    configured = await _resolve_remote_url(repo, "origin")
    if not (configured == of_remote or same_remote(configured, of_remote)):
        return ""
    if _OBJECT_ID_RE.fullmatch(sha) is None:
        return ""
    try:
        rc, stdout, _ = await _run_git_capture(
            [
                "git", *SAFE_DIRECTORY_FLAGS, "-C", str(repo), "for-each-ref", f"--points-at={sha}",
                "--format=%(refname)", LOCAL_REF_NAMESPACE,
            ],
            env=os.environ.copy(),
        )
    except OSError:
        return ""
    state, _ = read_merge_request_state(repo) if rc == 0 else (None, "")
    lines = state.lines if state is not None else {}
    for known in (lines.get(line_of_local_ref(ref.strip())) for ref in stdout.splitlines()):
        if known is not None and known.source_clone_url:
            return known.source_clone_url
    return ""


def read_merge_request_state(repo: Path) -> tuple[MergeRequestState | None, str]:
    """The clone's last merge-request record, or ``(None, why)`` when there is nothing to vouch with.

    **What this does NOT do.** Say the record is current: it is what the LAST pass that could list
    the forge measured, like :func:`read_mirror_state`. A merge request opened since then is in
    neither the record nor the clone nor the graph; one closed since then keeps its line one pass
    longer — the safe direction.
    """
    path = _record_path(repo, MERGE_REQUEST_STATE_FILE)
    if path is None:
        return None, "the clone has no git directory the merge-request mirror could record into"
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None, (
            "no merge-request mirror pass has listed the forge's open merge requests for this "
            "clone yet"
        )
    except OSError as exc:
        return None, f"the merge-request mirror's record could not be read: {exc}"
    try:
        data = json.loads(raw)
        lines = {str(line): MergeRequestLine.read(known) for line, known in data["lines"].items()}
        return MergeRequestState(
            listed_at=str(data["listed_at"]),
            complete=bool(data["complete"]),
            lines=lines,
            absent=tuple(str(line) for line in data["absent"]),
        ), ""
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        return None, f"the merge-request mirror's record is malformed: {exc}"


@dataclass(frozen=True)
class HeadCommit:
    """The commit a checkout stands on: sha, subject line, committer date (ISO 8601).

    All three empty when the directory is not a git work tree or git could not be asked — a
    record of "not read", never a guess.
    """

    sha: str = ""
    subject: str = ""
    committed_at: str = ""


async def _git_head_commit(repo: Path) -> HeadCommit:
    """HEAD's sha, subject line and committer date in ONE ``git log`` (ADR-203).

    Read for the record of where an analysis started; nothing decides on it. The subject line
    only: a body is the author's, and the analysis page shows one line per repository.
    """
    try:
        rc, stdout, _ = await _run_git_capture(
            ["git", *SAFE_DIRECTORY_FLAGS, "-C", str(repo),
             "log", "-1", "--format=%H%x00%s%x00%cI", "HEAD"],
            env=os.environ.copy(),
        )
    except OSError:
        return HeadCommit()
    fields = stdout.strip("\n").split("\x00") if rc == 0 else []
    if len(fields) != 3 or not fields[0]:
        return HeadCommit()
    return HeadCommit(sha=fields[0], subject=fields[1], committed_at=fields[2])


async def _git_head_sha(repo: Path) -> str:
    """Return the repo's current HEAD SHA, or empty string on failure."""
    try:
        rc, stdout, _ = await _run_git_capture(
            ["git", *SAFE_DIRECTORY_FLAGS, "-C", str(repo), "rev-parse", "HEAD"],
            env=os.environ.copy(),
        )
    except OSError:
        return ""
    return stdout.strip() if rc == 0 else ""


async def _resolve_remote_url(repo: Path, remote: str) -> str:
    """RAW ``remote.<name>.url`` configured in *repo*, or "" when unreadable.

    ``git config --get``, never ``git remote get-url``: the latter reports the
    URL git has ALREADY put through the ``insteadOf`` table, which on a machine
    carrying the rewrite is the ``git@host:…`` SSH form — pinning that would
    pin the breakage. Best-effort: "" simply means the operation runs without
    the pin, which is the behaviour every fetch here had before.
    """
    try:
        rc, stdout, _ = await _run_git_capture(
            ["git", *SAFE_DIRECTORY_FLAGS, "-C", str(repo), "config", "--get", f"remote.{remote}.url"],
            env=os.environ.copy(),
        )
    except FileNotFoundError:
        return ""
    return stdout.strip() if rc == 0 else ""


async def _run_git_capture(
    args: list[str], *, env: dict[str, str], stdin: bytes | None = None,
) -> tuple[int, str, str]:
    """Run a short git command, capturing ``(rc, stdout, stderr)``.

    Like :func:`_run_subprocess` but also returns stdout (needed for ``ls-remote``,
    ``for-each-ref``) and can feed stdin (``update-ref --stdin``). Same timeout and
    allowance, so a hung ``ls-remote`` cannot wedge the activity. May raise
    ``OSError`` if ``git`` cannot be spawned.
    """
    return await _run_git_process(args, env=env, stdin=stdin)


async def _discover_default_branch(
    remote: str, *, git_username: str, git_token: str, cwd: Path | None = None,
) -> str:
    """Discover the remote's default branch (HEAD symref), or ``""`` on failure.

    Recovers from a stale ``projects.default_branch``: the row points at a
    branch the repo no longer has (e.g. ``"main"`` when the repo's default is
    ``"master"``). ``git ls-remote --symref <remote> HEAD`` prints
    ``ref: refs/heads/<default>\tHEAD`` — we parse ``<default>``. ``remote`` is
    the clone URL for a fresh clone, or ``"origin"`` (with ``cwd`` pointing at
    the existing clone) for a fetch. Best-effort: any failure returns ``""`` and
    the caller surfaces the original branch-not-found error unchanged.
    """
    base = ["ls-remote", "--symref", remote, "HEAD"]
    # ``remote`` is a clone URL for the fresh-clone path (cwd is None) — pin it
    # so ``insteadOf`` can't reroute the symref probe to SSH. On the fetch path
    # it is a remote NAME, which git resolves to ``remote.<name>.url`` and then
    # rewrites just the same, so that URL has to be looked up and pinned too.
    insteadof_url = remote if cwd is None else await _resolve_remote_url(cwd, remote)
    if cwd is not None:
        base = ["-C", str(cwd), *base]
    args = _git_argv(
        base, git_username=git_username, git_token=git_token,
        insteadof_url=insteadof_url,
    )
    try:
        rc, stdout, _ = await _run_git_capture(
            args, env=_subprocess_env(git_username, git_token),
        )
    except FileNotFoundError:
        return ""
    if rc != 0:
        return ""
    prefix = "refs/heads/"
    for raw in stdout.splitlines():
        line = raw.strip()
        # e.g. "ref: refs/heads/master\tHEAD"
        if line.startswith("ref:") and prefix in line:
            ref = line[len("ref:"):].strip().split()[0]
            if ref.startswith(prefix):
                return ref[len(prefix):]
    return ""


def _is_missing_branch_error(stderr: str) -> bool:
    """True when git failed solely because the requested branch is absent.

    Covers both clone and fetch wording across git versions:

    * clone — ``Remote branch X not found in upstream origin`` /
      ``Could not find remote branch X to clone``
    * fetch — ``couldn't find remote ref X``

    A false negative (unrecognised wording) just means no recovery is
    attempted and the original error surfaces — strictly additive.
    """
    s = stderr.lower()
    if "remote branch" in s and ("not found" in s or "could not find" in s):
        return True
    return "remote ref" in s and ("couldn't find" in s or "could not find" in s)


def _spawn_heartbeat(project_id: str) -> asyncio.Task[None]:
    """Background task that emits Temporal heartbeats while git runs.

    Cancelled in the activity's ``finally`` block.  When the activity is
    invoked outside Temporal (tests), ``activity.heartbeat`` raises a
    ``RuntimeError`` because there's no in-flight info — swallowed.
    """

    async def _loop() -> None:
        while True:
            with contextlib.suppress(Exception):
                # Best-effort: outside Temporal there's no in-flight info,
                # ``activity.heartbeat`` raises and we move on.
                activity.heartbeat(project_id)
            await asyncio.sleep(_HEARTBEAT_INTERVAL_SECONDS)

    return asyncio.create_task(_loop())


# The transient/permanent classification lives in ``ai_council_shared.git_http``
# (imported above), not here. It used to be defined in this file while the
# council-agent carried a second list of its own under a different name — so a
# grep for either name reported the other as absent, and the two drifted. The
# workflow's retry loop and the scan worker's re-clone now ask one function.


def _is_ssh_url(url: str) -> bool:
    """Return True for the two ssh URL shapes git understands.

    * ``ssh://user@host/path`` — explicit scheme.
    * ``user@host:path`` — scp-like shorthand.

    Carefully avoids false-positives on URLs like
    ``https://user:tok@host/path`` (has ``@`` but a real scheme).
    """
    lowered = url.strip().lower()
    if lowered.startswith("ssh://"):
        return True
    if "://" in lowered:
        return False
    if "@" not in url:
        return False
    head = url.split("/", 1)[0]
    return ":" in head


def _tail(text: str, max_lines: int) -> str:
    """Return at most ``max_lines`` trailing lines of ``text``."""
    lines = text.splitlines()
    if len(lines) <= max_lines:
        return text
    return "\n".join(lines[-max_lines:])
