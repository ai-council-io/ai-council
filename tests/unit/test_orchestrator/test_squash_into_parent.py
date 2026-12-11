"""A squash into a branch's PARENT must be detected too (E2E third run, D6).

`_merges_from_content` asked only about the DEFAULT branch, justified as "that is
where people squash-merge". True for the last merge of a stack; false for every
one before it. In a stacked workflow each level is squashed into the level below.

The consequence is knowledge LOSS, not noise, and it was reproduced live on
`git_test`:

1. `feat/leaf` was squash-merged into `feat/mid` and then deleted — the ordinary
   GitLab "Squash commits" flow.
2. Reachability could not see it (a squash replaces the commits), the forge knew
   nothing (no merge request), and the content pass never asked about `feat/mid`
   because it is not the default branch.
3. So the sweep marked `feat/leaf` **deleted**, not merged, and ADR-061 §12
   archived its knowledge — while the code that knowledge describes was sitting
   in `feat/mid`.

The reader of `feat/mid` therefore lost a decision about code they now own.

Cost stays the same order: one `git cherry` per branch against its own parent,
i.e. O(branches), not O(branches²). Asking every branch about every other is what
the original docstring rejected, and this does not do that.
"""
from __future__ import annotations

from pathlib import Path

import pytest
from ai_council_shared.git_branches.refs import BranchRef
from orchestrator_service.activities import sync_branches as mod

from tests.unit.test_orchestrator.vanished_pass_fakes import equivalent


def _ref(name: str) -> BranchRef:
    return BranchRef(name=name, tip_sha=f"tip-{name}")


REFS = [_ref("master"), _ref("feat/base"), _ref("feat/mid"), _ref("feat/leaf")]
PARENTS = {
    "feat/base": "master",
    "feat/mid": "feat/base",
    "feat/leaf": "feat/mid",
}


async def _content_merges(
    monkeypatch: pytest.MonkeyPatch,
    contained: dict[str, list[str]],
    default_branch: str = "master",
) -> set[tuple[str, str]]:
    monkeypatch.setattr(mod, "content_merged_into", equivalent(contained))
    found = await mod._merges_from_content(  # noqa: SLF001
        Path("/nowhere"), REFS, default_branch, PARENTS,
    )
    return {(s.source, s.target) for s in found.merges}


@pytest.mark.asyncio
class TestASquashIntoTheParent:
    async def test_it_is_detected(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """The live case: leaf squashed into mid, which is not the default."""
        found = await _content_merges(
            monkeypatch, contained={"feat/mid": ["feat/leaf"]},
        )

        assert ("feat/leaf", "feat/mid") in found

    async def test_the_default_branch_is_still_asked(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The case the pass was built for must not regress."""
        found = await _content_merges(
            monkeypatch, contained={"master": ["feat/base"]},
        )

        assert ("feat/base", "master") in found

    async def test_both_levels_of_a_stack_are_seen(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        found = await _content_merges(
            monkeypatch,
            contained={"feat/mid": ["feat/leaf"], "feat/base": ["feat/mid"]},
        )

        assert found == {
            ("feat/leaf", "feat/mid"), ("feat/mid", "feat/base"),
        }

    async def test_a_branch_is_never_merged_into_itself(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        found = await _content_merges(
            monkeypatch, contained={"feat/mid": ["feat/mid"]},
        )

        assert found == set()

    async def test_an_unknown_parent_costs_nothing(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A branch whose parent could not be inferred must not crash the pass
        or silently target something else."""
        asked: list[str] = []
        monkeypatch.setattr(mod, "content_merged_into", equivalent(None, asked=asked))
        await mod._merges_from_content(  # noqa: SLF001
            Path("/nowhere"), REFS, "master", {"feat/leaf": ""},
        )

        assert "" not in asked

    async def test_no_default_branch_still_checks_parents(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The default is an extra target, not a precondition — a repository
        whose default is unknown must not lose the stack detection too."""
        found = await _content_merges(
            monkeypatch,
            contained={"feat/mid": ["feat/leaf"]},
            default_branch="",
        )

        assert found == {("feat/leaf", "feat/mid")}
