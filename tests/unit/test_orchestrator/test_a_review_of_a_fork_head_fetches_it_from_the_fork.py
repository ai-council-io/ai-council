"""A review of a pull request whose head lives only in its fork stands its material up (ADR-213).

Bitbucket keeps no documented ref for a pull request's head in the target: on Cloud the head is in
the fork alone, so the review clone, which fetches from the TARGET, could never reach it. The
merge-request mirror already fetched that head into the analysis clone and recorded the fork it
came from; `resolve_review_bases` reads that record — in the analysis clone of the same
repository, found by its configured origin — and hands the fork to the review clone as the place
the head lives.

Everything here is real: a ``file://`` target, a fork cloned from it, the mirror, the record, the
review clone. Only the credential mint is replaced (there is no forge to mint from).
"""
from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from orchestrator_service.activities import review_material as module
from orchestrator_service.activities.clone_repo import MergeRequestHead, populate_merge_request_heads
from orchestrator_service.activities.review_material import resolve_review_bases

from tests.unit.test_orchestrator.test_the_branch_mirror_keeps_the_progress_it_makes import (
    PID,
    _git,
    _Upstream,
    clone,  # noqa: F401 — the fixture
    upstream,  # noqa: F401 — the fixture
)
from tests.unit.test_orchestrator.test_the_heads_of_forks_without_a_head_ref_are_fetched_from_the_fork import (
    _Fork,
)


async def _mirror_fork_head(repo: Path, fork: _Fork, sha: str) -> None:
    head = MergeRequestHead(
        line="pull-requests/7", number=7, head_ref="", head_sha=sha, target_branch="main",
        source_repository="alice/widgets", source_branch="feature", source_clone_url=fork.url,
    )
    outcome = await populate_merge_request_heads(
        repo, [head], complete=True, git_username="", git_token="",
    )
    assert outcome.fetched == 1, outcome.summary()


async def _bases(clones_dir: Path, remote: str, wanted: list[str], *, provider: str = "bitbucket") -> dict:
    with patch.object(module.settings, "clones_dir", clones_dir), patch.object(
        module, "_clone_credential", AsyncMock(return_value=(None, "")),
    ):
        return await resolve_review_bases(
            PID, "r-1", remote, wanted, "owner-1", provider, "acme/widgets", wanted,
        )


def _commits_on(fork: _Fork, count: int) -> str:
    """*count* commits on the fork's ``feature``, one after another, cut from the target's main."""
    _git(fork.work, "checkout", "-q", "-B", "feature", "origin/main")
    for i in range(count):
        (fork.work / f"fork-{i}.txt").write_text(f"fork work {i}\n")
        _git(fork.work, "add", "-A")
        _git(fork.work, "commit", "-q", "-m", f"fork work {i}")
    _git(fork.work, "push", "-q", "-f", "origin", "feature:refs/heads/feature")
    return _git(fork.work, "rev-parse", "HEAD")


@pytest.mark.asyncio
class TestAForkHeadReachesTheReviewClone:
    async def test_the_head_and_where_it_left_the_base_are_found(
        self, tmp_path: Path, upstream: _Upstream, clone: Path,  # noqa: F811 — the fixture's value
    ) -> None:
        fork = _Fork(tmp_path, upstream, "alice")
        cut = _git(upstream.bare, "rev-parse", "refs/heads/main")
        head = _commits_on(fork, 3)
        for i in range(2):
            upstream.commit("main", f"later {i}")
        base_tip = _git(upstream.bare, "rev-parse", "refs/heads/main")
        await _mirror_fork_head(clone, fork, head)

        answer = await _bases(clone.parent.parent, upstream.url, [base_tip, head])

        assert (answer["unreadable_reason"], answer["unresolved_reason"]) == ("", "")
        assert set(answer["resolvable"]) == {base_tip, head}
        assert answer["fork_sha"] == cut

    async def test_without_the_mirror_s_record_the_head_stays_out_of_reach(
        self, tmp_path: Path, upstream: _Upstream, clone: Path,  # noqa: F811 — the fixture's value
    ) -> None:
        """The control: the target alone never held the fork's head."""
        fork = _Fork(tmp_path, upstream, "alice")
        head = _commits_on(fork, 2)
        base_tip = _git(upstream.bare, "rev-parse", "refs/heads/main")

        answer = await _bases(clone.parent.parent, upstream.url, [base_tip, head])

        assert head not in answer["resolvable"]

    async def test_a_record_in_another_repository_s_clone_is_not_read(
        self, tmp_path: Path, upstream: _Upstream, clone: Path,  # noqa: F811 — the fixture's value
    ) -> None:
        """The record belongs to the clone of THIS repository, told by its configured origin."""
        fork = _Fork(tmp_path, upstream, "alice")
        head = _commits_on(fork, 2)
        base_tip = _git(upstream.bare, "rev-parse", "refs/heads/main")
        await _mirror_fork_head(clone, fork, head)
        _git(clone, "config", "remote.origin.url", "https://bitbucket.example.test/other/widgets.git")

        answer = await _bases(clone.parent.parent, upstream.url, [base_tip, head])

        assert head not in answer["resolvable"]

    async def test_a_forge_that_keeps_the_head_in_the_target_is_not_asked_about_forks(
        self, tmp_path: Path, upstream: _Upstream, clone: Path,  # noqa: F811 — the fixture's value
    ) -> None:
        """GitHub and GitLab serve a fork's head from the target itself (ADR-181): the record is
        not read for them, and no fork is fetched from."""
        fork = _Fork(tmp_path, upstream, "alice")
        head = _commits_on(fork, 2)
        base_tip = _git(upstream.bare, "rev-parse", "refs/heads/main")
        await _mirror_fork_head(clone, fork, head)

        answer = await _bases(clone.parent.parent, upstream.url, [base_tip, head], provider="github")

        assert head not in answer["resolvable"]
