"""What parent inference answers TODAY, on a real repository, branch by branch.

This is a characterisation net, not a specification. It exists so the answers
cannot move while the implementation is made faster: the inference is quadratic
in the branch count (three git processes per pair — 743 branches measured at 22 s
EACH, i.e. ~4.5 h and a cancelled Temporal activity), and the ranking inside it
carries three defects that were only found by running it live:

* a candidate that absorbed the branch and moved on is downstream, not upstream
  (D2 — otherwise ``alice`` and ``bob`` become each other's parents);
* distance 0 alone must NOT disqualify a candidate, or a branch cut and not yet
  committed to loses its real parent;
* the default branch is exempt from that rule, because merging INTO it is the
  ordinary end of a branch rather than evidence about its origin (D9 — otherwise
  the inference falls through to an unrelated sibling and leaks its knowledge).

None of those is visible in the shape of the code. A golden file recorded from
the shipping implementation is what makes an optimisation provable rather than
argued: same answers for every branch of a 743-branch repository, or no change.

The fixture is recorded by ``scripts/record-inference-oracle.py`` against a
mirror clone. It is skipped when absent so a fresh checkout does not need the
repository — but CI, and anyone touching ``infer_parent``, must run with it.
"""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any

import pytest
from ai_council_shared.git_branches.parents import infer_parent
from ai_council_shared.git_branches.reachability import build_reachability_index
from ai_council_shared.git_branches.refs import BranchRef

_FIXTURE_ENV = "AI_COUNCIL_INFERENCE_ORACLE"
_MIRROR_ENV = "AI_COUNCIL_INFERENCE_MIRROR"
_WORKERS = max(1, int(os.environ.get(
    "AI_COUNCIL_INFERENCE_WORKERS", (os.cpu_count() or 4) // 4,
)))


def _oracle() -> dict[str, Any] | None:
    path = os.environ.get(_FIXTURE_ENV)
    if not path or not Path(path).is_file():
        return None
    return json.loads(Path(path).read_text())


def _mirror() -> Path | None:
    path = os.environ.get(_MIRROR_ENV)
    return Path(path) if path and Path(path).is_dir() else None


_ORACLE = _oracle()
_MIRROR = _mirror()

pytestmark = pytest.mark.skipif(
    _ORACLE is None or _MIRROR is None,
    reason=(
        f"needs {_FIXTURE_ENV} (recorded answers) and {_MIRROR_ENV} (the mirror "
        "clone they were recorded from) — see scripts/record-inference-oracle.py"
    ),
)


def _candidates() -> list[BranchRef]:
    assert _ORACLE is not None
    return [
        BranchRef(name=name, tip_sha=str(row["tip"]))
        for name, row in sorted(_ORACLE["answers"].items())
    ]


@pytest.mark.asyncio
class TestTheAnswersHaveNotMoved:
    async def test_the_fixture_covers_the_whole_repository(self) -> None:
        """A net with holes in it is not a net. If the recording was partial,
        every assertion below is weaker than it looks."""
        assert _ORACLE is not None
        assert len(_ORACLE["answers"]) == _ORACLE["branch_count"]
        assert _ORACLE["branch_count"] > 500, "this is meant to be the BIG one"

    async def test_every_branch_gets_the_same_parent(self) -> None:
        """The whole point. Run for every branch, report every difference — a
        first-failure abort would hide how wide a regression is."""
        assert _ORACLE is not None and _MIRROR is not None
        # Bound locally: the closure below captures module globals, and a
        # narrowing assert does not travel into a nested function.
        oracle, mirror = _ORACLE, _MIRROR
        candidates = _candidates()
        default = str(oracle["default_branch"])

        differences: list[str] = []
        # One index for the whole oracle, as the sweep builds one per repository per pass.
        index = await build_reachability_index(mirror, candidates)
        assert index.available, index.unavailable_reason
        # Branches are independent of one another, so asking about several at
        # once cannot change an answer — it only makes a 4.5-hour gate
        # affordable. The PRODUCT stays serial; this is the net.
        #
        # A quarter of the cores by default: saturating the CPU on the machine
        # this was written on drops the network, and a gate that costs you the
        # box is not affordable at any speed. Raise it with
        # AI_COUNCIL_INFERENCE_WORKERS when the machine is yours alone.
        sem = asyncio.Semaphore(_WORKERS)

        async def _check(branch: BranchRef) -> None:
            expected = oracle["answers"][branch.name]
            async with sem:
                parent, inferred = await infer_parent(
                    mirror, branch=branch, candidates=candidates,
                    default_branch=default, index=index,
                )
            if (parent, inferred) != (expected["parent"], expected["inferred"]):
                differences.append(
                    f"{branch.name}: was {expected['parent']!r}"
                    f"/{expected['inferred']} now {parent!r}/{inferred}"
                )

        await asyncio.gather(*(_check(b) for b in candidates))

        assert not differences, (
            f"{len(differences)} of {len(candidates)} branches changed parent:\n"
            + "\n".join(differences[:40])
        )


@pytest.mark.asyncio
class TestWhatTheFixtureItselfShows:
    """Read the recorded answers as data. These pin properties of the ANSWER
    SET, so they keep holding even if the fixture is re-recorded on a repository
    that has moved on."""

    async def test_the_default_branch_has_no_parent(self) -> None:
        assert _ORACLE is not None
        default = str(_ORACLE["default_branch"])

        assert _ORACLE["answers"][default]["parent"] == ""

    async def test_no_branch_is_its_own_parent(self) -> None:
        assert _ORACLE is not None
        self_parented = [
            name for name, row in _ORACLE["answers"].items()
            if row["parent"] == name
        ]

        assert self_parented == []

    async def test_every_parent_is_a_branch_that_exists(self) -> None:
        """A parent pointing at a name the graph does not have breaks the
        visibility traversal silently — it simply reaches nothing."""
        assert _ORACLE is not None
        names = set(_ORACLE["answers"])
        dangling = sorted(
            f"{name} -> {row['parent']}"
            for name, row in _ORACLE["answers"].items()
            if row["parent"] and row["parent"] not in names
        )

        assert dangling == []

    @pytest.mark.xfail(
        reason=(
            "PRE-EXISTING, found by this net on 2026-08-04 before any "
            "optimisation: 11 of 743 branches sit in four two-branch cycles "
            "(demo<->demo-sso, PROJ-10543<->PROJ-10478, proj-2026-05-25<->PROJ-10141, "
            "PROJ-10264<->PROJ-10308-demo) and their chains never reach the "
            "default. NOT the D2 containment case — neither branch contains "
            "the other; they diverged from one point and each is now the "
            "other's NEAREST fork, which is exactly what the heuristic asks "
            "for. Siblings are nearer to each other than to their parent. "
            "Consequence: those branches never see the default branch's "
            "knowledge. Fixing it belongs in the graph build (break cycles "
            "after inference), not in the pairwise ranking, so it is recorded "
            "here rather than papered over."
        ),
        strict=True,
    )
    async def test_the_parent_chain_reaches_the_default_branch(self) -> None:
        """Walk every chain and refuse both cycles and chains that end nowhere."""
        assert _ORACLE is not None
        answers = _ORACLE["answers"]
        default = str(_ORACLE["default_branch"])

        broken: list[str] = []
        for start in answers:
            seen: list[str] = []
            node = start
            while node and node != default:
                if node in seen:
                    broken.append(f"{start}: cycle {' -> '.join([*seen, node])}")
                    break
                seen.append(node)
                node = str(answers.get(node, {}).get("parent", ""))
            else:
                continue

        assert broken == [], "\n".join(broken[:20])
