"""Writing a branch's tree out of the clone, and measuring it first."""

from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path

from ai_council_shared.git_branches.runner import GIT_TIMEOUT_SECONDS, run_git, spawn_git
from ai_council_shared.subprocess_reap import reaped
from ai_council_shared.work_allowance import bounded_timeout

logger = logging.getLogger(__name__)


async def export_tree(repo_dir: Path, commit: str, dest: Path) -> bool:
    """Materialise a commit's tree into *dest*. Returns whether it worked.

    ``git archive`` reads the object store, so a branch that is NOT checked out
    is exported without touching the working copy. That matters here more than
    convenience: a Council-side clone has one branch checked out and analysis
    reads it continuously, so ``git checkout`` to reach another branch would
    race a running analysis for the working tree — and ``git worktree`` would
    add locks and directories to clean up for the same result.

    Verified rather than assumed (2026-08-02): exporting a branch other than the
    checked-out one leaves the checkout exactly as it was.

    The tar is piped rather than written: a large repository's archive is
    hundreds of megabytes and there is no reason for it to exist as a file.
    """
    if not commit:
        return False
    dest.mkdir(parents=True, exist_ok=True)
    # A real OS pipe, not ``asyncio.subprocess.PIPE``: the latter hands back a
    # StreamReader, which the second process cannot be given as stdin.
    read_fd, write_fd = os.pipe()
    try:
        archive = await spawn_git(
            "-C", str(repo_dir), "archive", commit,
            stdout=write_fd,
            stderr=asyncio.subprocess.DEVNULL,
        )
        extract = await asyncio.create_subprocess_exec(
            "tar", "-x", "-C", str(dest),
            stdin=read_fd,
            stderr=asyncio.subprocess.DEVNULL,
        )
    except OSError:
        logger.warning("could not run git archive for %s", repo_dir, exc_info=True)
        return False
    finally:
        # Both ends must be closed HERE. Holding the write end open leaves tar
        # waiting for an EOF that never comes, and the export hangs until the
        # timeout instead of finishing.
        os.close(write_fd)
        os.close(read_fd)

    async with reaped(extract, archive):
        try:
            await asyncio.wait_for(extract.wait(), timeout=bounded_timeout(GIT_TIMEOUT_SECONDS))
            await asyncio.wait_for(archive.wait(), timeout=bounded_timeout(GIT_TIMEOUT_SECONDS))
        except TimeoutError:
            logger.warning("git archive timed out for %s in %s", commit, repo_dir)
            return False

    if archive.returncode or extract.returncode:
        logger.warning(
            "git archive %s failed in %s (git=%s tar=%s)",
            commit, repo_dir, archive.returncode, extract.returncode,
        )
        return False
    return True


async def tree_size(repo_dir: Path, commit: str) -> int | None:
    """Bytes of every blob in *commit*'s tree — what ``export_tree`` of it writes.

    Read from the object store (``git ls-tree -r -l``), so nothing is written to learn it: the
    branch-overlay export asks before it writes a tree to a disk the databases share (2026-10-08).
    Filesystem overhead — block rounding, directory entries — comes on top. A submodule entry
    carries no size and counts as nothing. ``None`` when git cannot say (an unknown commit, a git
    that failed or ran out of time): an unknown size must not read as "it fits".
    """
    rc, out, err = await run_git(repo_dir, "ls-tree", "-r", "-l", "-z", commit)
    if rc != 0:
        logger.warning("cannot read the size of %s in %s: %s", commit, repo_dir, err)
        return None
    total = 0
    for entry in out.split("\0"):
        # "<mode> <type> <object> <size>\t<path>"; the size is right-aligned, "-" for a submodule.
        fields = entry.split("\t", 1)[0].split()
        if len(fields) == 4 and fields[3].isdigit():
            total += int(fields[3])
    return total
