#!/usr/bin/env python3
"""Prove ``content_merged_into`` still answers what ``git cherry`` answered.

The unit suite (``tests/unit/test_shared/test_content_merge_equivalence.py``)
compares the two on built repositories and runs in CI. It cannot cover
everything a real history contains — thousands of commits, merges of merges,
reverts, vendored trees, binary files — and the implementation it guards was
changed for SPEED, where the failure mode is a subtly different patch-id rather
than a wrong branch of an ``if``. So the same comparison is available against a
real clone, on demand:

    uv run python scripts/verify-content-merge-equivalence.py <repo> <default> [pattern] [every]

``every`` keeps every N-th candidate: ``git cherry`` per branch is the slow side, and on a
2 600-branch clone the full comparison takes longer than the question is worth.

or, against the clone the product actually swept:

    docker compose -f infrastructure/docker-compose.yml exec orchestrator \\
        python /tmp/verify-content-merge-equivalence.py \\
        /clones/<project-id>/<repo> acme-develop

It reports every disagreement with the branch it happened on, and the time each
side took — the reason the change was made in the first place.
"""
from __future__ import annotations

import asyncio
import contextlib
import os
import subprocess
import sys
import time
from pathlib import Path

from ai_council_shared.git_branches.content_merges import content_merged_into
from ai_council_shared.git_branches.refs import BranchRef


def _refs(repo: Path, pattern: str) -> list[BranchRef]:
    out = subprocess.run(  # noqa: S603
        ["git", "-C", str(repo), "for-each-ref",  # noqa: S607
         "--format=%(refname:short)\t%(objectname)", pattern],
        check=True, capture_output=True, text=True,
    ).stdout
    rows: list[BranchRef] = []
    for line in out.splitlines():
        name, _, sha = line.partition("\t")
        if name and sha:
            rows.append(BranchRef(name=name, tip_sha=sha))
    return rows


def _cherry_says_merged(repo: Path, target: str, candidate: str) -> bool:
    """The verdict exactly as the pass used to read it, before any faster implementation."""
    proc = subprocess.run(  # noqa: S603
        ["git", "-C", str(repo), "cherry", target, candidate],  # noqa: S607
        check=False, capture_output=True, text=True,
    )
    if proc.returncode != 0:
        return False
    lines = [ln for ln in proc.stdout.splitlines() if ln.strip()]
    return bool(lines) and all(ln.startswith("-") for ln in lines)


async def main() -> int:
    # The reference side is thousands of git processes; yielding to the rest of
    # the box costs nothing and keeps the network up on a busy machine.
    with contextlib.suppress(OSError, AttributeError):
        os.nice(19)
    if len(sys.argv) < 3:
        print(__doc__)
        return 2
    repo, default = Path(sys.argv[1]), sys.argv[2]
    pattern = sys.argv[3] if len(sys.argv) > 3 else "refs/remotes/origin"
    every = max(1, int(sys.argv[4])) if len(sys.argv) > 4 else 1

    refs = _refs(repo, pattern)
    target = next((r for r in refs if r.name.endswith(default)), None)
    if target is None:
        print(f"default branch {default!r} not found among {len(refs)} refs")
        return 1
    candidates = [r for r in refs if r.name != target.name][::every]
    print(f"{repo.name}: {len(candidates)} candidates against {target.name}",
          flush=True)

    started = time.monotonic()
    answer = await content_merged_into(repo, target=target, candidates=candidates)
    new = set(answer.merged)
    new_seconds = time.monotonic() - started
    print(f"  per-commit memory: {new_seconds:7.1f} s  -> {len(new)} merged, "
          f"{len(answer.unchecked)} unchecked", flush=True)
    if answer.unchecked:
        # No verdict is not a verdict: equality cannot be claimed for these, so they fail it.
        print(f"\nUNCHECKED {len(answer.unchecked)} branches — no verdict to compare:")
        for name in answer.unchecked:
            print(f"  {name}")
        return 1

    started = time.monotonic()
    old = {
        c.name for c in candidates
        if _cherry_says_merged(repo, target.tip_sha, c.tip_sha)
    }
    old_seconds = time.monotonic() - started
    print(f"  git cherry (as before): {old_seconds:6.1f} s  -> {len(old)} merged",
          flush=True)

    only_new = sorted(new - old)
    only_old = sorted(old - new)
    if not only_new and not only_old:
        speedup = old_seconds / new_seconds if new_seconds else float("inf")
        print(f"\nIDENTICAL on {len(candidates)} branches. "
              f"{speedup:.0f}x faster ({old_seconds:.0f}s -> {new_seconds:.0f}s).")
        return 0

    print(f"\nDISAGREEMENT on {len(only_new) + len(only_old)} branches")
    for name in only_new:
        print(f"  memory says merged, git cherry does not: {name}")
    for name in only_old:
        print(f"  git cherry says merged, memory does not: {name}")
    return 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
