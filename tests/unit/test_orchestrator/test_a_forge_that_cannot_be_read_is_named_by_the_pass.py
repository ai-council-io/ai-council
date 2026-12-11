"""A ref refresh that could not read a repository's forge says WHICH, and why (defect E).

Found on the block-6 acceptance on git_test, 2026-09-23: the forge did not answer for 135 s, the
mirror failed, and the branch pass journalled ``errors: []``. The row read exactly like a fresh
pass, and the review page went on saying "awaiting analysis" with nothing behind it. The mirror
knew — ``MirrorOutcome.failures``, a WARNING line, a counter three hours short of an alert — but
the activity returned the number of repositories whose refs MOVED and dropped the rest, so "no
ref moved" and "no forge answered" were the same ``0``.

Driven against a real git with a ``file://`` origin, like the mirror's own tests; only the project
resolve, the credential mint and forge-service's listing of open merge requests (ADR-181) are
doubles.
"""
from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from orchestrator_service.activities import clone_repo as mirror_mod
from orchestrator_service.activities import sync_branches
from orchestrator_service.activities.forge_credentials import ForgeCredentialResult
from orchestrator_service.activities.sync_branches import (
    BranchRefsRefresh,
    ForkMergeRequests,
    ReposToSync,
    RepoToSync,
)

from tests.unit.test_orchestrator.test_the_branch_mirror_keeps_the_progress_it_makes import (
    PID,
    _git,
    _Upstream,
    clone,  # noqa: F401 — fixture
    upstream,  # noqa: F401 — fixture
)

_RESOLVED = ReposToSync(
    repos=[RepoToSync(name="repo", repo_id="r-forge", provider="gitlab", provider_repo_id="7")],
    owner_user_id="owner-1",
)


async def _refresh(
    clone: Path,  # noqa: F811 — the fixture's value, handed on
    *,
    creds: ForgeCredentialResult | None = None,
) -> BranchRefsRefresh:
    with _the_project(clone, creds):
        return await sync_branches.refresh_branch_refs_v2(PID, "owner-1")


#: What forge-service answers when a repository has no open merge request from a fork (ADR-181).
_NO_FORK_MERGE_REQUESTS = ForkMergeRequests()


def _the_project(  # noqa: ANN202
    clone: Path,  # noqa: F811
    creds: ForgeCredentialResult | None,
    *,
    listing: ForkMergeRequests | None = _NO_FORK_MERGE_REQUESTS,
):
    """One forge repository whose slot is the real clone; everything else is the real road.

    ``listing`` is forge-service's answer about open merge requests from forks; ``None`` leaves the
    real listing in place, for a caller that doubles forge-service itself.
    """
    from contextlib import ExitStack

    stack = ExitStack()
    if listing is not None:
        stack.enter_context(patch.object(
            sync_branches, "_list_fork_merge_requests", AsyncMock(return_value=listing),
        ))
    stack.enter_context(patch.object(
        sync_branches, "_resolve_repos", AsyncMock(return_value=_RESOLVED),
    ))
    stack.enter_context(patch.object(
        sync_branches, "get_forge_push_credential",
        AsyncMock(return_value=creds or ForgeCredentialResult()),
    ))
    stack.enter_context(patch.object(
        sync_branches.settings, "clones_dir", str(clone.parent.parent),
    ))
    stack.enter_context(patch.object(sync_branches.settings, "clone_depth", 5))
    return stack


def _unreachable(clone: Path, tmp_path: Path) -> None:  # noqa: F811
    _git(clone, "config", "remote.origin.url", f"file://{tmp_path / 'nowhere.git'}")


@pytest.mark.asyncio
class TestAnUnreadableForgeIsNamed:
    async def test_the_repository_is_named_with_gits_own_words(
        self, clone: Path, tmp_path: Path,  # noqa: F811
    ) -> None:
        _unreachable(clone, tmp_path)

        result = await _refresh(clone)

        assert result.refreshed == 0
        [sentence] = result.unread
        assert sentence.startswith("Reading the branches of repo from its forge failed: "), sentence
        assert "git ls-remote failed" in sentence, "git's own words are the cause a reader acts on"
        assert "as Council last read them" in sentence, (
            "the consequence is what makes it an error: the pass swept a picture it could not "
            "refresh"
        )
        assert "Root cause" not in sentence, "no credential failed, so none may be blamed"

    async def test_a_credential_that_could_not_be_minted_is_named_as_the_cause(
        self, clone: Path, tmp_path: Path,  # noqa: F811
    ) -> None:
        """git's words alone would be the symptom: the mirror ran without a credential, so a
        private forge answers with something shaped like a dead grant, whatever broke."""
        _unreachable(clone, tmp_path)
        creds = ForgeCredentialResult(
            error="forge GetPushCredential failed: UNAVAILABLE: forge-service is down",
        )

        [sentence] = (await _refresh(clone, creds=creds)).unread

        assert "Root cause: forge credentials were unavailable" in sentence
        assert "forge-service is down" in sentence
        assert "Next step:" in sentence


@pytest.mark.asyncio
class TestWhatIsNotAFailure:
    async def test_a_forge_that_answered_names_nothing_and_counts_the_move(
        self, upstream: _Upstream, clone: Path,  # noqa: F811
    ) -> None:
        """The control: the same road with a forge that answers."""
        upstream.commit("feat/x", "new work")

        result = await _refresh(clone)

        assert result.unread == []
        assert result.refreshed == 1

    @pytest.mark.parametrize(
        "outcome",
        [
            mirror_mod.MirrorOutcome(listed=9, changed=9, deferred=9),
            mirror_mod.MirrorOutcome(waited_out="another writer held the clone"),
        ],
        ids=["deferred", "waited-out"],
    )
    async def test_a_pass_that_ran_out_of_time_is_progress_not_a_failure(
        self, clone: Path, outcome: mirror_mod.MirrorOutcome,  # noqa: F811
    ) -> None:
        """ADR-115 defers what does not fit to the next pass by design. Listing that as an error
        would put a state in the failure channel — the AF-255 mistake, where 196 of ~200 error
        rows were states and buried the two real ones. `BranchMirrorKeepsFallingBehind` is what
        says when it keeps happening."""
        with patch.object(
            sync_branches, "populate_remote_branches", AsyncMock(return_value=outcome),
        ):
            result = await _refresh(clone)

        assert result.unread == []

    async def test_a_credential_error_on_a_forge_that_answered_is_not_reported(
        self, clone: Path,  # noqa: F811
    ) -> None:
        """A public repository reads without a credential. Blaming the mint for a pass that
        worked would be an alarm about nothing."""
        creds = ForgeCredentialResult(error="the project owner has no GitLab connection")

        result = await _refresh(clone, creds=creds)

        assert result.unread == []


@pytest.mark.asyncio
class TestTheLegacyActivity:
    async def test_it_answers_the_count_the_new_one_carries(
        self, upstream: _Upstream, clone: Path,  # noqa: F811
    ) -> None:
        """Histories recorded before `refresh_branch_refs_v2` replay against the old activity,
        and a pass scheduled by the old code is still answered by it: it must keep meaning
        exactly what it meant — repositories whose refs moved."""
        upstream.commit("feat/y", "more work")

        with _the_project(clone, None):
            assert await sync_branches.refresh_branch_refs(PID, "owner-1") == 1
