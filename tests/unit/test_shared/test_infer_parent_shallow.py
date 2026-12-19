"""Real Git distinguishes hidden ancestry from a proved empty parent."""

from dataclasses import replace
from pathlib import Path

import pytest
from ai_council_shared.branch_inference import (
    INFERENCE_RECIPE,
    InferenceConditions,
    RecordedInference,
    inference_recipe,
    plan_for_history,
    plan_inference,
)
from ai_council_shared.git_branches.parents import PlannedPass, rank_parent
from ai_council_shared.git_branches.reachability import build_reachability_index
from ai_council_shared.git_branches.refs import list_branches

from tests.unit.test_shared.test_infer_parent_incremental import _commit, _git, _repo


async def _rank(repo: Path, name: str):
    refs = (await list_branches(repo)).refs
    branch = next(ref for ref in refs if ref.name == name)
    index = await build_reachability_index(repo, refs)
    return await rank_parent(repo, branch=branch, candidates=refs, default_branch="main", index=index)


@pytest.mark.parametrize("old_tip", ["visible ancestor", "outside the clone"])
@pytest.mark.asyncio
async def test_a_visible_candidate_cannot_replace_a_parent_hidden_by_depth(tmp_path: Path, old_tip: str) -> None:
    repo = _repo(tmp_path)
    _commit(repo, "fork")
    _git(repo, "checkout", "-qb", "feature")
    _commit(repo, "feature")
    _git(repo, "branch", "alternative", "HEAD~1")
    _git(repo, "checkout", "-q", "main")
    for number in range(3):
        _commit(repo, f"main-{number}")
    old_parent_tip = _git(repo, "rev-parse", "HEAD~1" if old_tip == "visible ancestor" else "HEAD~3")
    clone = tmp_path / "shallow"
    _git(repo, "clone", "--depth=2", "--no-single-branch", repo.as_uri(), str(clone))
    refs = (await list_branches(clone)).refs
    by_name = {ref.name: ref for ref in refs}
    feature = by_name["feature"]
    assert (await _rank(repo, "feature")).parent == "main"
    recorded = {
        ref.name: RecordedInference(ref.name, ref.tip_sha, "", answered_at=1, tip_since=1)
        for ref in refs
    }
    recorded["feature"] = replace(recorded["feature"], parent="main", hops=1)
    recorded["main"] = replace(recorded["main"], branch_tip=old_parent_tip)
    previous = InferenceConditions("main", True, INFERENCE_RECIPE, True)
    plan = plan_inference(
        refs=refs, recorded=recorded, previous=previous, default_branch="main",
        shallow=True, known_parents=set(),
    )
    index = await build_reachability_index(clone, refs)
    result = await PlannedPass(clone, plan, recorded, refs, "main", index).answer(feature)
    assert result.parent == ("main" if old_tip == "visible ancestor" else "")
    assert result.incomplete


@pytest.mark.asyncio
async def test_unrelated_complete_histories_are_a_definitive_empty_answer(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _git(repo, "checkout", "--orphan", "feature")
    _commit(repo, "unrelated")
    answer = await _rank(repo, "feature")
    assert answer.parent == ""
    assert not answer.incomplete


@pytest.mark.asyncio
async def test_partial_history_does_not_probe_every_other_branch_at_installation_scale(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ai_council_shared.git_branches.parents import ReachabilityIndex
    from ai_council_shared.git_branches.refs import BranchRef

    from tests.scale_profile import BRANCHES_ON_THE_INSTALLATION, HEADROOM

    async def unexpected_git(*_args: object, **_kwargs: object) -> tuple[int, str, str]:
        pytest.fail("partial history must not probe other refs one by one")

    monkeypatch.setattr("ai_council_shared.git_branches.parents.run_git", unexpected_git)
    refs = [
        BranchRef(name=f"branch-{number}", tip_sha="other")
        for number in range(HEADROOM * BRANCHES_ON_THE_INSTALLATION)
    ]
    branch = BranchRef(name="feature", tip_sha="own")
    index = ReachabilityIndex(
        bit_of={"own": 1, "other": 2}, reach_of_tip={"own": 1, "other": 2},
        boundary_masks=frozenset({1}), boundary_shas=frozenset({"own"}),
    )
    answer = await rank_parent(tmp_path, branch=branch, candidates=refs, default_branch="main", index=index)
    assert answer.incomplete and not answer.parent


@pytest.mark.asyncio
async def test_deepening_invalidates_an_old_empty_answer_even_with_the_same_refs(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    for number in range(10):
        _commit(repo, f"main-{number}")
    _git(repo, "branch", "feature", "HEAD~3")
    clone = tmp_path / "shallow"
    _git(repo, "clone", "--depth=2", "--no-single-branch", repo.as_uri(), str(clone))
    refs = (await list_branches(clone)).refs
    initial = await build_reachability_index(clone, refs)
    previous = InferenceConditions("main", True, inference_recipe(initial.reachable_boundaries, shallow=True), True)
    recorded = {
        ref.name: RecordedInference(ref.name, ref.tip_sha, "", answered_at=1, tip_since=1) for ref in refs
    }
    _git(clone, "fetch", "--deepen=2", "origin")
    assert _git(clone, "rev-parse", "--is-shallow-repository") == "true"
    assert (await list_branches(clone)).refs == refs
    index = await build_reachability_index(clone, refs)
    current = InferenceConditions("main", True, inference_recipe(index.reachable_boundaries, shallow=True), False)
    plan = plan_for_history(refs, recorded, previous, current)
    feature = next(ref for ref in refs if ref.name == "feature")
    answer = await PlannedPass(clone, plan, recorded, refs, "main", index).answer(feature)
    assert answer.parent == (await _rank(repo, "feature")).parent == "main"
    assert not answer.incomplete
