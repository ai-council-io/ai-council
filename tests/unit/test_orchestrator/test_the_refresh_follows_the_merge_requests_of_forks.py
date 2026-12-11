"""The ref refresh follows the merge requests opened from forks (ADR-181).

The branch mirror reads ``refs/heads/*`` — and a merge request opened from a fork has its head in
another repository: on ``keycloak/keycloak`` (2026-09-28) 98 of the 100 most recently updated open
pull requests could not be reviewed at all. So the refresh now asks the forge for the repository's
open merge requests, keeps those from forks, and has the merge-request mirror bring their heads in
from the forge's own refs.

Two halves, and the seam between them is where these tests sit:

* **the listing** — what is kept from forge-service's answer, what is asked of it, and when the
  answer may be trusted to be whole: a listing cut at the cap cannot tell "closed" from "beyond
  the cap", and the mirror then removes nothing;
* **the pass** — driven against a real git with a ``file://`` origin, like the branch mirror's
  own tests. Only the project resolve, the credential mint and forge-service are doubles, and
  forge-service's double answers with the REAL message type, checked against forge-service's
  own translator at the bottom of this file.
"""
from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from ai_council_proto.ai_council.forge.v1 import (
    ForgeMergeRequest,
    ListOpenMRsRequest,
    ListOpenMRsResponse,
)
from ai_council_shared.grpc_client import deadline_for_budget
from grpclib import GRPCError
from grpclib.const import Status
from orchestrator_service.activities import clone_repo, sync_branches
from orchestrator_service.activities.forge_credentials import ForgeCredentialResult
from orchestrator_service.activities.sync_branches import (
    MERGE_REQUEST_MIRROR_CAP,
    REFRESH_BUDGET_S,
    BranchRefsRefresh,
    ForkMergeRequests,
    RepoToSync,
)

from tests.scale_profile import HEADROOM, OPEN_MERGE_REQUESTS
from tests.unit.test_orchestrator.test_a_forge_that_cannot_be_read_is_named_by_the_pass import (
    PID,
    _the_project,
    _unreachable,
)
from tests.unit.test_orchestrator.test_the_branch_mirror_keeps_the_progress_it_makes import (
    _Upstream,
    clone,  # noqa: F401 — fixture
    upstream,  # noqa: F401 — fixture
)
from tests.unit.test_orchestrator.test_the_heads_of_merge_requests_from_forks_are_mirrored import (
    _lines,
    _open_from_a_fork,
)

_REPO = RepoToSync(name="repo", repo_id="r-forge", provider="github", provider_repo_id="o/r")


def _fork(number: int, sha: str, *, target: str = "main") -> ForgeMergeRequest:
    """What forge-service puts on the wire for a pull request opened from a fork."""
    return ForgeMergeRequest(
        provider_mr_id=str(number), number=number, source_branch="main", target_branch=target,
        head_sha=sha, source_repository=f"someone/fork-{number}", source_is_fork=True,
        head_ref=f"refs/pull/{number}/head", line=f"pull/{number}",
    )


_FORK_URL = "https://bitbucket.example.test/alice/widgets.git"


def _bitbucket_fork(number: int, sha: str) -> ForgeMergeRequest:
    """What forge-service puts on the wire for a Bitbucket pull request from a fork (ADR-213):
    no head ref in the target, the fork's clone URL instead."""
    return ForgeMergeRequest(
        provider_mr_id=str(number), number=number, source_branch="feature", target_branch="main",
        head_sha=sha, source_repository="alice/widgets", source_is_fork=True,
        line=f"pull-requests/{number}", source_clone_url=_FORK_URL,
    )


class _Forge:
    """forge-service's ListOpenMRs, answering real messages — or refusing, as asked."""

    def __init__(self, answer: list[ForgeMergeRequest] | Exception) -> None:
        self.answer = answer
        self.requests: list[ListOpenMRsRequest] = []

    async def list_open_m_rs(self, request: ListOpenMRsRequest) -> ListOpenMRsResponse:
        self.requests.append(request)
        if isinstance(self.answer, Exception):
            raise self.answer
        return ListOpenMRsResponse(mrs=list(self.answer))


def _stub(forge: _Forge, stubs: list[dict[str, Any]]) -> Any:  # noqa: ANN401
    def _create(cls: type, host: str, **kw: Any) -> Any:  # noqa: ANN401
        stubs.append({"cls": cls.__name__, "host": host, **kw})
        return forge, AsyncMock()

    return _create


async def _listing(
    forge: _Forge, repo: RepoToSync = _REPO,
) -> tuple[ForkMergeRequests, list[dict[str, Any]]]:
    stubs: list[dict[str, Any]] = []
    with patch.object(sync_branches, "create_stub", _stub(forge, stubs)), patch.object(
        sync_branches, "close_channel_safely", AsyncMock(),
    ):
        return await sync_branches._list_fork_merge_requests(repo, "owner-1"), stubs


@pytest.mark.asyncio
class TestTheListingKeepsTheForks:
    async def test_only_a_fork_with_a_line_and_a_head_is_mirrored(self) -> None:
        same_repo = ForgeMergeRequest(
            number=5, source_branch="feat/x", target_branch="main", head_sha="a" * 40,
            head_ref="refs/pull/5/head", line="feat/x",
        )
        no_head = _fork(6, "")
        no_line = ForgeMergeRequest(
            number=0, source_branch="main", head_sha="b" * 40, source_is_fork=True,
        )
        forge = _Forge([_fork(7, "c" * 40), same_repo, no_head, no_line])

        listing, _ = await _listing(forge)

        assert [head.line for head in listing.heads] == ["pull/7"]
        head = listing.heads[0]
        assert (head.number, head.head_ref, head.head_sha, head.target_branch) == (
            7, "refs/pull/7/head", "c" * 40, "main",
        )
        assert head.source_repository == "someone/fork-7"
        assert listing.complete
        assert listing.unreadable == ""

    async def test_a_fork_whose_head_is_fetched_from_the_fork_is_kept_with_its_source(self) -> None:
        """Bitbucket keeps no head ref in the target: the head comes from the fork's own branch."""
        unfetchable = ForgeMergeRequest(
            number=8, source_branch="feature", head_sha="d" * 40, source_repository="bob/widgets",
            source_is_fork=True,
        )
        forge = _Forge([_bitbucket_fork(7, "c" * 40), unfetchable])

        listing, _ = await _listing(forge)

        assert [head.line for head in listing.heads] == ["pull-requests/7"]
        head = listing.heads[0]
        assert (head.head_ref, head.source_branch, head.source_clone_url) == ("", "feature", _FORK_URL)
        assert (head.number, head.head_sha, head.target_branch) == (7, "c" * 40, "main")

    async def test_it_asks_for_the_cap_under_the_refresh_budget_as_the_owner(self) -> None:
        forge = _Forge([])

        _, stubs = await _listing(forge)

        [request] = forge.requests
        assert (request.user_id, request.provider, request.provider_repo_id, request.limit) == (
            "owner-1", "github", "o/r", MERGE_REQUEST_MIRROR_CAP,
        )
        [stub] = stubs
        assert stub["cls"] == "ForgeServiceStub"
        assert stub["timeout"] == deadline_for_budget(REFRESH_BUDGET_S)

    async def test_an_answer_as_long_as_the_cap_is_not_whole(self) -> None:
        with patch.object(sync_branches, "MERGE_REQUEST_MIRROR_CAP", 3):
            listing, _ = await _listing(_Forge([_fork(n, f"{n:040x}") for n in (1, 2, 3)]))

        assert not listing.complete

    async def test_an_answer_shorter_than_the_cap_is_whole(self) -> None:
        with patch.object(sync_branches, "MERGE_REQUEST_MIRROR_CAP", 3):
            listing, _ = await _listing(_Forge([_fork(n, f"{n:040x}") for n in (1, 2)]))

        assert listing.complete

    async def test_a_refusal_is_carried_in_the_forges_words(self) -> None:
        forge = _Forge(GRPCError(
            Status.FAILED_PRECONDITION, "the project owner has no GitHub connection",
        ))

        listing, _ = await _listing(forge)

        assert listing.heads == []
        assert "the project owner has no GitHub connection" in listing.unreadable

    async def test_a_dead_forge_service_is_carried_too(self) -> None:
        listing, _ = await _listing(_Forge(ConnectionRefusedError("forge-service is down")))

        assert "forge-service is down" in listing.unreadable


@pytest.mark.asyncio
class TestTenTimesTheMostOpenMergeRequestsMeasured:
    """``OPEN_MERGE_REQUESTS`` × ``HEADROOM`` open merge requests in one listing, every one a fork.

    What grows: the listing, one element per open merge request, each carrying the pull request's
    whole description (keycloak's hundred averaged 2.1 KB, the largest 65 KB) — about 11 MB at this
    size. It crosses no bounded channel: grpclib caps no message, and the listing never reaches
    Temporal (the activity returns counts). What must hold is that every head survives and the
    answer is judged whole below the cap.
    """

    async def test_every_head_survives_the_listing(self) -> None:
        count = OPEN_MERGE_REQUESTS * HEADROOM
        assert count < MERGE_REQUEST_MIRROR_CAP, "the cap must hold ten times the largest measured"
        forge = _Forge([_fork(n, f"{n:040x}") for n in range(1, count + 1)])

        listing, _ = await _listing(forge)

        assert len(listing.heads) == count
        assert listing.complete


async def _refresh(
    clone: Path,  # noqa: F811 — the fixture's value, handed on
    forge: _Forge,
    *,
    creds: ForgeCredentialResult | None = None,
) -> BranchRefsRefresh:
    with _the_project(clone, creds, listing=None), patch.object(
        sync_branches, "create_stub", _stub(forge, []),
    ), patch.object(sync_branches, "close_channel_safely", AsyncMock()):
        return await sync_branches.refresh_branch_refs_v2(PID, "owner-1")


@pytest.mark.asyncio
class TestThePassBringsTheHeadsIn:
    async def test_a_forks_head_lands_on_its_line(
        self, upstream: _Upstream, clone: Path,  # noqa: F811
    ) -> None:
        sha = _open_from_a_fork(upstream, 7, "fork seven")

        result = await _refresh(clone, _Forge([_fork(7, sha)]))

        assert _lines(clone) == {"pull/7": sha}
        assert result.unread == []
        assert result.refreshed == 1, "a new line is a moved ref"

    async def test_a_listing_the_forge_refused_is_named_and_removes_nothing(
        self, upstream: _Upstream, clone: Path,  # noqa: F811
    ) -> None:
        sha = _open_from_a_fork(upstream, 7, "fork seven")
        await _refresh(clone, _Forge([_fork(7, sha)]))

        result = await _refresh(clone, _Forge(GRPCError(
            Status.FAILED_PRECONDITION, "the project owner has no GitHub connection",
        )))

        assert _lines(clone) == {"pull/7": sha}, "a refusal is not an empty listing"
        [sentence] = result.unread
        assert "merge requests opened from forks" in sentence
        assert "the project owner has no GitHub connection" in sentence
        assert "cannot be reviewed" in sentence, "the consequence is what makes it an error"

    async def test_a_repository_whose_branches_could_not_be_read_is_named_once(
        self, upstream: _Upstream, clone: Path, tmp_path: Path,  # noqa: F811
    ) -> None:
        """Both roads fail together when the forge is unreachable; one sentence says it."""
        sha = _open_from_a_fork(upstream, 7, "fork seven")
        _unreachable(clone, tmp_path)

        result = await _refresh(clone, _Forge([_fork(7, sha)]))

        [sentence] = result.unread
        assert sentence.startswith("Reading the branches of repo from its forge failed: ")

    async def test_heads_git_could_not_fetch_are_named_in_gits_words_and_nothing_else_is_blamed(
        self, upstream: _Upstream, clone: Path, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
    ) -> None:
        """keycloak, 2026-09-28: the push-credential mint failed, the anonymous mirror read every
        branch, and a batch of heads failed on a race in git. A sentence blaming the credential
        sent the reader to install an App that would have changed nothing."""
        sha = _open_from_a_fork(upstream, 7, "fork seven")

        async def _refused(*_a: object, **_kw: object) -> tuple[int, int, str]:
            return 0, 0, (
                "fetch of 1 merge-request head(s) failed: "
                "fatal: shallow file has changed since we read it"
            )

        monkeypatch.setattr(clone_repo, "_fetch_merge_request_heads", _refused)
        creds = ForgeCredentialResult(
            error="the GitHub App installation cannot reach o/r — install the GitHub App",
        )

        result = await _refresh(clone, _Forge([_fork(7, sha)]), creds=creds)

        [sentence] = result.unread
        assert "shallow file has changed since we read it" in sentence
        assert "Root cause" not in sentence
        assert "GitHub App" not in sentence

    async def test_a_local_repository_is_never_listed(
        self, clone: Path,  # noqa: F811
    ) -> None:
        forge = _Forge([])
        local = sync_branches.ReposToSync(
            repos=[RepoToSync(name="repo", repo_id="r-local", provider="local")],
            owner_user_id="owner-1",
        )
        with _the_project(clone, None, listing=None), patch.object(
            sync_branches, "_resolve_repos", AsyncMock(return_value=local),
        ), patch.object(sync_branches, "create_stub", _stub(forge, [])):
            await sync_branches.refresh_branch_refs_v2(PID, "owner-1")

        assert forge.requests == []


def test_the_fixture_forge_speaks_the_real_message() -> None:
    """The double answers what forge-service's own translator emits for a fork, field for field:
    a value it invented would test the pass against a payload no forge-service sends."""
    from forge_service.adapter import MergeRequest, MergeRequestState
    from forge_service.servicer import _mr_to_proto

    moment = datetime(2026, 9, 28, tzinfo=UTC)
    produced = _mr_to_proto(MergeRequest(
        provider_mr_id="7", number=7, title="", description="", source_branch="main",
        target_branch="main", state=MergeRequestState.OPEN, web_url="",
        created_at=moment, updated_at=moment, head_sha="c" * 40,
        source_repository="someone/fork-7", source_is_fork=True, head_ref="refs/pull/7/head",
    ))
    double = _fork(7, "c" * 40)

    for name in ("number", "head_sha", "head_ref", "line", "source_is_fork", "source_repository"):
        assert getattr(double, name) == getattr(produced, name), name


def test_the_fixture_forge_speaks_the_real_message_for_a_bitbucket_fork() -> None:
    """The same check for the fork whose head is fetched from the fork (ADR-213)."""
    from forge_service.adapter import MergeRequest, MergeRequestState
    from forge_service.servicer import _mr_to_proto

    moment = datetime(2026, 10, 22, tzinfo=UTC)
    produced = _mr_to_proto(MergeRequest(
        provider_mr_id="7", number=7, title="", description="", source_branch="feature",
        target_branch="main", state=MergeRequestState.OPEN, web_url="",
        created_at=moment, updated_at=moment, head_sha="c" * 40,
        source_repository="alice/widgets", source_is_fork=True,
        source_clone_url=_FORK_URL, fork_line="pull-requests/7",
    ))
    double = _bitbucket_fork(7, "c" * 40)

    for name in (
        "number", "head_sha", "head_ref", "line", "source_is_fork", "source_repository",
        "source_branch", "source_clone_url",
    ):
        assert getattr(double, name) == getattr(produced, name), name
