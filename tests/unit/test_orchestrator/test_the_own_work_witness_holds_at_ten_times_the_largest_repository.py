"""The own-work witness at ten times the largest measured repository (ADR-061 amendment 2026-10-28).

What grows: the branches of one repository — huge-crm, 2 599 (``tests/scale_profile.py``), so 25 990 here.
The observation must stay ONE git process a pass however many branches there are (a process per
branch is the shape that killed the sweep on huge-crm, ADR-168), and the rule must add no git question
to the merge pass at all: it is decided from the trunk the pass has already read and the witnesses
the graph already holds.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from ai_council_proto.ai_council.graph.v1 import BranchSpec
from ai_council_shared.git_branches.refs import BranchRef
from orchestrator_service.activities import sync_branches as mod
from orchestrator_service.branch_witness import BranchHistory

from tests.scale_profile import HEADROOM, HUGE_CRM

BRANCHES = HUGE_CRM.branches * HEADROOM
REFS = [BranchRef("main", "m0"), *(BranchRef(f"feat/{i}", f"t{i}") for i in range(BRANCHES - 1))]


@pytest.mark.asyncio
async def test_the_observation_is_one_git_process_however_many_branches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[str] = []

    async def _tips_containing(_repo: Path, commit: str) -> set[str]:
        asked.append(commit)
        return {"m0", *(f"t{i}" for i in range(0, BRANCHES - 1, 2))}

    monkeypatch.setattr(mod, "tips_containing", _tips_containing)
    specs = [BranchSpec(name=r.name, tip_sha=r.tip_sha) for r in REFS]

    await mod._observe_own_work(Path("/nowhere"), REFS, specs, "main")  # noqa: SLF001

    assert asked == ["m0"]
    assert sum(1 for s in specs if s.own_work_sha) == (BRANCHES - 1 + 1) // 2


@pytest.mark.asyncio
async def test_the_rule_adds_no_git_question_to_the_merge_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: dict[str, int] = {}

    async def _merged_into(_repo: Path, *, target: BranchRef, candidates: list[str]) -> list[str]:
        calls["merged_into"] = calls.get("merged_into", 0) + 1
        return [f"feat/{i}" for i in range(0, 50)] if target.name == "main" else []

    async def _contained_in(*_a: object, **_k: object) -> list[str]:
        calls["contained_in"] = calls.get("contained_in", 0) + 1
        return []

    async def _first_parent_shas(*_a: object, **_k: object) -> set[str]:
        calls["first_parent_shas"] = calls.get("first_parent_shas", 0) + 1
        return set()

    monkeypatch.setattr(mod, "merged_into", _merged_into)
    monkeypatch.setattr(mod, "contained_in", _contained_in)
    monkeypatch.setattr(mod, "first_parent_shas", _first_parent_shas)
    trunks = {"main": {"m0", *(f"t{i}" for i in range(50))}}

    async def _pass(own_work: dict[str, frozenset[str]]) -> tuple[dict[str, int], int]:
        calls.clear()
        merges = await mod._merges_from_git(  # noqa: SLF001
            Path("/nowhere"), REFS, "main", BranchHistory(trunks=trunks, own_work=own_work),
        )
        return dict(calls), len(merges)

    without, none_merged = await _pass({})
    with_witness, merged = await _pass({f"feat/{i}": frozenset({f"t{i}"}) for i in range(BRANCHES - 1)})

    assert with_witness == without
    assert (none_merged, merged) == (0, 50)
