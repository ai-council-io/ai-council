#!/usr/bin/env python3
"""Record what parent inference answers today, for a real repository.

The inference is quadratic (three git processes per branch pair), and the
ranking inside it carries defects that were only ever found by running it live.
Any attempt to make it faster has to prove it changed no answer — so the answers
get written down first, from the SHIPPING implementation, and the optimisation
is held to them.

    # a bare mirror is enough: only refs and history are read
    git clone --mirror <url> /tmp/repo.git
    uv run python scripts/record-inference-oracle.py \
        /tmp/repo.git acme-develop tests/fixtures/branch_inference/<name>.json

Branch answers are independent, so the recorder asks about several at once. That
changes nothing about the answers — it makes a 4.5-hour serial oracle affordable
(743 branches measured at 22 s each). The product stays serial.

Then run the characterisation suite against the mirror:

    AI_COUNCIL_INFERENCE_ORACLE=tests/fixtures/branch_inference/<name>.json \
    AI_COUNCIL_INFERENCE_MIRROR=/tmp/repo.git \
    uv run pytest tests/unit/test_shared/test_infer_parent_characterisation.py
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from ai_council_shared.git_branches.parents import infer_parent
from ai_council_shared.git_branches.reachability import build_reachability_index
from ai_council_shared.git_branches.refs import BranchRef

#: Concurrent branches. Each still runs its own pairwise loop serially, exactly
#: as the product does — this only overlaps independent branches.
#:
#: Capped at a QUARTER of the cores by default, and the recorder runs itself at
#: the lowest priority. This is not politeness: on the machine this was written
#: on, saturating the CPU drops the network, which takes the forge and every
#: container with it. A recorder that costs you the box is not affordable at any
#: speed. Override with AI_COUNCIL_INFERENCE_WORKERS when you have the machine
#: to yourself.
_WORKERS = max(1, int(os.environ.get(
    "AI_COUNCIL_INFERENCE_WORKERS", (os.cpu_count() or 4) // 4,
)))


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


async def main() -> int:
    # Yield to everything else on the box, including whatever keeps the network
    # up. Costs nothing when the machine is idle.
    with contextlib.suppress(OSError, AttributeError):
        os.nice(19)
    if len(sys.argv) < 4:
        print(__doc__)
        return 2
    repo, default, out_path = Path(sys.argv[1]), sys.argv[2], Path(sys.argv[3])
    pattern = sys.argv[4] if len(sys.argv) > 4 else "refs/heads"

    refs = _refs(repo, pattern)
    if not refs:
        print(f"no branches under {pattern} in {repo}")
        return 1
    print(f"recording {len(refs)} branches from {repo}", flush=True)

    answers: dict[str, dict[str, object]] = {}
    index = await build_reachability_index(repo, refs)
    if not index.available:
        print(f"reachability index unavailable, recording the slow way: {index.unavailable_reason}")
    started = time.monotonic()
    done = 0
    sem = asyncio.Semaphore(_WORKERS)

    async def _one(branch: BranchRef) -> None:
        nonlocal done
        async with sem:
            parent, inferred = await infer_parent(
                repo, branch=branch, candidates=refs, default_branch=default, index=index,
            )
        answers[branch.name] = {
            "tip": branch.tip_sha, "parent": parent, "inferred": inferred,
        }
        done += 1
        if done % 25 == 0 or done == len(refs):
            rate = (time.monotonic() - started) / done
            print(f"  {done}/{len(refs)}  {rate:.2f}s/branch  "
                  f"eta {rate * (len(refs) - done) / 60:.1f}min", flush=True)

    await asyncio.gather(*(_one(b) for b in refs))

    out_path.write_text(json.dumps({
        "repository": repo.name,
        "default_branch": default,
        "branch_count": len(refs),
        "answers": answers,
    }, indent=1, sort_keys=True) + "\n")
    print(f"wrote {out_path} ({len(answers)} answers)")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
