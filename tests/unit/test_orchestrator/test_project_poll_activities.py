"""Tests for ``project_main_poll`` activities (T1.8.b, ADR-024)."""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from ai_council_proto.ai_council.common.v1 import Timestamp
from ai_council_proto.ai_council.forge.v1 import (
    ForgeCommit,
    PollSinceResponse,
)
from ai_council_proto.ai_council.state.v1 import (
    ListProjectsResponse,
    ListUsersResponse,
    SetProjectLastBatchShaResponse,
    SetProjectLastPolledShaResponse,
    UserInfo,
)
from ai_council_proto.ai_council.state.v1 import (
    Project as ProtoProject,
)
from ai_council_proto.ai_council.state.v1 import (
    Repository as ProtoRepository,
)
from orchestrator_service.activities.project_poll import (
    ForgeProjectToPoll,
    list_forge_projects_for_poll,
    poll_project_commits,
    set_project_last_batch_sha,
    set_project_watermark,
)


def _proto_project(
    *,
    id_: str = "p-1",
    provider: str = "github",
    provider_project_id: str = "acme/alpha",
    owner_id: str = "user-1",
    default_branch: str = "main",
    last_polled_sha: str = "",
    company_id: str = "",
    repositories: list[ProtoRepository] | None = None,
) -> ProtoProject:
    # ADR-046 (M3.1): sweep eligibility is repo-driven. Unless overridden,
    # mirror the legacy scalar identity into one repository row (the shape
    # migration 033 backfills for every real project).
    if repositories is None:
        repositories = [ProtoRepository(
            id=f"repo-{id_}",
            project_id=id_,
            name="repo",
            provider=provider,
            canonical_url=f"https://{provider}.example/{provider_project_id}",
            provider_repo_id=provider_project_id,
            default_branch=default_branch,
            last_polled_sha=last_polled_sha,
        )]
    return ProtoProject(
        id=id_,
        name="demo",
        path="",
        languages=[],
        created_at=Timestamp(seconds=0),
        updated_at=Timestamp(seconds=0),
        canonical_url=f"https://{provider}.example/{provider_project_id}",
        provider=provider,
        provider_project_id=provider_project_id,
        default_branch=default_branch,
        owner_id=owner_id,
        last_polled_sha=last_polled_sha,
        company_id=company_id,
        repositories=repositories,
    )


def _patch_state_stub(response_or_exc: object, *, admins: list[str] | None = None):
    """Patch the state stub. ``admins`` seeds the ``list_users`` response with
    admin-role users so the owner-less fallback can resolve one (default: no
    admins → ``list_users`` returns an empty roster)."""
    mock_stub = AsyncMock()
    if isinstance(response_or_exc, BaseException):
        mock_stub.list_projects = AsyncMock(side_effect=response_or_exc)
    else:
        mock_stub.list_projects = AsyncMock(return_value=response_or_exc)
    mock_stub.list_users = AsyncMock(
        return_value=ListUsersResponse(
            users=[
                UserInfo(id=uid, email=f"{uid}@x", role="admin")
                for uid in (admins or [])
            ],
        ),
    )
    mock_channel = MagicMock()
    return (
        patch(
            "orchestrator_service.activities.project_poll.create_stub",
            return_value=(mock_stub, mock_channel),
        ),
        mock_stub,
        mock_channel,
    )


def _patch_forge_stub(response_or_exc: object):
    mock_stub = AsyncMock()
    if isinstance(response_or_exc, BaseException):
        mock_stub.poll_since = AsyncMock(side_effect=response_or_exc)
    else:
        mock_stub.poll_since = AsyncMock(return_value=response_or_exc)
    mock_channel = MagicMock()
    return (
        patch(
            "orchestrator_service.activities.project_poll.create_stub",
            return_value=(mock_stub, mock_channel),
        ),
        mock_stub,
        mock_channel,
    )


def _patch_settings():
    return patch(
        "orchestrator_service.activities.project_poll.settings",
        MagicMock(
            state_service_host="state-service:50054",
            forge_service_host="forge-service:50059",
        ),
    )


# ------------------------------ list_forge_projects ------------------------------


@pytest.mark.asyncio
class TestListForgeProjectsForPoll:
    async def test_returns_github_and_gitlab_rows_stripped_to_poll_fields(self) -> None:
        patcher, _stub, ch = _patch_state_stub(
            ListProjectsResponse(
                projects=[
                    _proto_project(id_="p-1", provider="github"),
                    _proto_project(
                        id_="p-2",
                        provider="gitlab",
                        provider_project_id="42",
                        default_branch="develop",
                        last_polled_sha="sha-prev",
                    ),
                ],
            ),
        )
        with patcher, _patch_settings():
            out = await list_forge_projects_for_poll()

        assert [p.project_id for p in out] == ["p-1", "p-2"]
        assert out[1].default_branch == "develop"
        assert out[1].last_polled_sha == "sha-prev"
        ch.close.assert_called_once()

    async def test_skips_local_provider(self) -> None:
        patcher, _stub, _ch = _patch_state_stub(
            ListProjectsResponse(
                projects=[
                    _proto_project(id_="p-1", provider="local"),
                    _proto_project(id_="p-2", provider="github"),
                ],
            ),
        )
        with patcher, _patch_settings():
            out = await list_forge_projects_for_poll()
        assert [p.project_id for p in out] == ["p-2"]

    async def test_carries_company_id_for_tenant_attribution(self) -> None:
        # ADR-041 phase 7.3: the poll view carries the project's tenant so the child
        # AnalyzeProjectInput is company-attributed (sweep path).
        patcher, _stub, _ch = _patch_state_stub(
            ListProjectsResponse(
                projects=[
                    _proto_project(
                        id_="p-1", provider="github", owner_id="u-1", company_id="co-9",
                    ),
                ],
            ),
        )
        with patcher, _patch_settings():
            out = await list_forge_projects_for_poll()
        assert out[0].company_id == "co-9"

    async def test_owner_less_row_skipped_no_admin_fallback(self) -> None:
        # Owner-token model: sweeps poll under the owner only — NO admin
        # fallback (would cross company boundaries). An owner-less row is
        # skipped, the owned row passes through, and no ListUsers lookup happens.
        patcher, stub, _ch = _patch_state_stub(
            ListProjectsResponse(
                projects=[
                    _proto_project(id_="p-legacy", provider="github", owner_id=""),
                    _proto_project(id_="p-new", provider="github", owner_id="u-1"),
                ],
            ),
            admins=["admin-1"],  # an admin exists, but must NEVER be used
        )
        with patcher, _patch_settings():
            out = await list_forge_projects_for_poll()
        by_id = {p.project_id: p for p in out}
        assert set(by_id) == {"p-new"}  # owner-less p-legacy skipped
        assert by_id["p-new"].owner_id == "u-1"
        stub.list_users.assert_not_called()  # no admin lookup ever

    async def test_owner_less_row_skipped_when_no_admin(self) -> None:
        # No admin to fall back to → the owner-less row is still skipped
        # (no resolvable identity), while the owned row passes through.
        patcher, _stub, _ch = _patch_state_stub(
            ListProjectsResponse(
                projects=[
                    _proto_project(id_="p-legacy", provider="github", owner_id=""),
                    _proto_project(id_="p-new", provider="github", owner_id="u-1"),
                ],
            ),
            admins=[],
        )
        with patcher, _patch_settings():
            out = await list_forge_projects_for_poll()
        assert [p.project_id for p in out] == ["p-new"]

    async def test_no_admin_lookup_when_all_rows_owned(self) -> None:
        # The admin lookup is skipped entirely when every forge row already
        # has an owner — avoids a needless ListUsers round-trip.
        patcher, stub, _ch = _patch_state_stub(
            ListProjectsResponse(
                projects=[
                    _proto_project(id_="p-1", provider="github", owner_id="u-1"),
                    _proto_project(id_="p-2", provider="gitlab", owner_id="u-2"),
                ],
            ),
        )
        with patcher, _patch_settings():
            out = await list_forge_projects_for_poll()
        assert [p.project_id for p in out] == ["p-1", "p-2"]
        stub.list_users.assert_not_awaited()

    async def test_skips_rows_without_provider_project_id(self) -> None:
        patcher, _stub, _ch = _patch_state_stub(
            ListProjectsResponse(
                projects=[
                    _proto_project(id_="p-missing", provider_project_id=""),
                    _proto_project(id_="p-ok"),
                ],
            ),
        )
        with patcher, _patch_settings():
            out = await list_forge_projects_for_poll()
        assert [p.project_id for p in out] == ["p-ok"]

    async def test_defaults_blank_default_branch_to_main(self) -> None:
        patcher, _stub, _ch = _patch_state_stub(
            ListProjectsResponse(
                projects=[
                    _proto_project(id_="p-blank-branch", default_branch=""),
                ],
            ),
        )
        with patcher, _patch_settings():
            out = await list_forge_projects_for_poll()
        assert out[0].default_branch == "main"


# ------------------------------ poll_project_commits ------------------------------


def _project() -> ForgeProjectToPoll:
    return ForgeProjectToPoll(
        project_id="p-1",
        owner_id="u-1",
        provider="github",
        provider_project_id="acme/alpha",
        default_branch="main",
        last_polled_sha="prev-sha",
    )


def _commit(sha: str) -> ForgeCommit:
    return ForgeCommit(
        sha=sha,
        message="msg",
        author_name="a",
        author_email="a@example.com",
        authored_at=Timestamp(seconds=int(datetime.now(UTC).timestamp())),
        committed_at=Timestamp(seconds=int(datetime.now(UTC).timestamp())),
    )


@pytest.mark.asyncio
class TestPollProjectCommits:
    async def test_returns_latest_head_when_commits_present(self) -> None:
        patcher, stub, ch = _patch_forge_stub(
            # Oldest-first — ADR-024 §5 / GitLab adapter knowledge note.
            PollSinceResponse(commits=[_commit("old"), _commit("new")]),
        )
        with patcher, _patch_settings():
            result = await poll_project_commits(_project())
        assert result.project_id == "p-1"
        assert result.new_head_sha == "new"
        assert result.has_new_commits is True

        req = stub.poll_since.await_args.args[0]
        assert req.user_id == "u-1"
        assert req.provider == "github"
        assert req.provider_repo_id == "acme/alpha"
        assert req.branch == "main"
        assert req.since_sha == "prev-sha"
        ch.close.assert_called_once()

    async def test_empty_response_means_no_new_commits(self) -> None:
        patcher, _stub, _ch = _patch_forge_stub(PollSinceResponse(commits=[]))
        with patcher, _patch_settings():
            result = await poll_project_commits(_project())
        assert result.has_new_commits is False
        assert result.new_head_sha == ""

    async def test_forge_failure_degrades_without_raising(self) -> None:
        """Forge outage must not pause the sweep — swallow and return empty."""
        patcher, _stub, ch = _patch_forge_stub(ConnectionError("forge 503"))
        with patcher, _patch_settings(), patch(
            "orchestrator_service.activities.project_poll.logger",
        ) as mock_logger:
            result = await poll_project_commits(_project())
        assert result.has_new_commits is False
        assert result.new_head_sha == ""
        ch.close.assert_called_once()
        assert mock_logger.warning.called

    async def test_baseline_observation_single_commit_returns_tip(self) -> None:
        """since_sha="" → adapter returns tip only; workflow decides baseline."""
        patcher, _stub, _ch = _patch_forge_stub(
            PollSinceResponse(commits=[_commit("tip")]),
        )
        first_obs = ForgeProjectToPoll(
            project_id="p-new",
            owner_id="u-1",
            provider="gitlab",
            provider_project_id="99",
            default_branch="main",
            last_polled_sha="",
        )
        with patcher, _patch_settings():
            result = await poll_project_commits(first_obs)
        assert result.new_head_sha == "tip"
        assert result.has_new_commits is True


# ------------------------------ set_project_watermark ------------------------------


def _patch_watermark_stub(response_or_exc: object):
    mock_stub = AsyncMock()
    if isinstance(response_or_exc, BaseException):
        mock_stub.set_project_last_polled_sha = AsyncMock(side_effect=response_or_exc)
    else:
        mock_stub.set_project_last_polled_sha = AsyncMock(return_value=response_or_exc)
    mock_channel = MagicMock()
    return (
        patch(
            "orchestrator_service.activities.project_poll.create_stub",
            return_value=(mock_stub, mock_channel),
        ),
        mock_stub,
        mock_channel,
    )


@pytest.mark.asyncio
class TestSetProjectWatermark:
    async def test_returns_true_on_updated(self) -> None:
        patcher, stub, ch = _patch_watermark_stub(
            SetProjectLastPolledShaResponse(updated=True),
        )
        with patcher, _patch_settings():
            ok = await set_project_watermark("p-1", "sha-abc")
        assert ok is True
        ch.close.assert_called_once()
        req = stub.set_project_last_polled_sha.await_args.args[0]
        assert req.project_id == "p-1"
        assert req.sha == "sha-abc"

    async def test_returns_false_when_row_missing(self) -> None:
        patcher, _stub, _ch = _patch_watermark_stub(
            SetProjectLastPolledShaResponse(updated=False),
        )
        with patcher, _patch_settings():
            ok = await set_project_watermark("p-gone", "sha")
        assert ok is False

    async def test_grpc_error_propagates(self) -> None:
        """State-service is source of truth — transient failures should retry."""
        patcher, _stub, _ch = _patch_watermark_stub(RuntimeError("state down"))
        with patcher, _patch_settings(), pytest.raises(RuntimeError, match="state down"):
            await set_project_watermark("p-1", "sha")


# --------------------------- set_project_last_batch_sha ---------------------------


def _patch_batch_sha_stub(response_or_exc: object):
    mock_stub = AsyncMock()
    if isinstance(response_or_exc, BaseException):
        mock_stub.set_project_last_batch_sha = AsyncMock(side_effect=response_or_exc)
    else:
        mock_stub.set_project_last_batch_sha = AsyncMock(return_value=response_or_exc)
    mock_channel = MagicMock()
    return (
        patch(
            "orchestrator_service.activities.project_poll.create_stub",
            return_value=(mock_stub, mock_channel),
        ),
        mock_stub,
        mock_channel,
    )


@pytest.mark.asyncio
class TestSetProjectLastBatchSha:
    async def test_returns_true_on_updated(self) -> None:
        patcher, stub, ch = _patch_batch_sha_stub(
            SetProjectLastBatchShaResponse(updated=True),
        )
        with patcher, _patch_settings():
            ok = await set_project_last_batch_sha("p-1", "batch-sha")
        assert ok is True
        ch.close.assert_called_once()
        req = stub.set_project_last_batch_sha.await_args.args[0]
        assert req.project_id == "p-1"
        assert req.sha == "batch-sha"

    async def test_returns_false_when_row_missing(self) -> None:
        # Project deleted mid-run — best-effort stamp tolerates the race.
        patcher, _stub, _ch = _patch_batch_sha_stub(
            SetProjectLastBatchShaResponse(updated=False),
        )
        with patcher, _patch_settings():
            ok = await set_project_last_batch_sha("p-gone", "sha")
        assert ok is False

    async def test_grpc_error_propagates(self) -> None:
        patcher, _stub, _ch = _patch_batch_sha_stub(RuntimeError("state down"))
        with patcher, _patch_settings(), pytest.raises(RuntimeError, match="state down"):
            await set_project_last_batch_sha("p-1", "sha")


@pytest.mark.asyncio
class TestRepoDrivenEligibility:
    """ADR-046 (M3.1): sweep eligibility comes from the repository set."""

    async def test_local_project_with_forge_repo_is_polled(self) -> None:
        # Mixed project: provider='local' at the project level, but one of
        # its repositories is a forge repo — must be polled (pre-M3.1 gap).
        project = _proto_project(
            id_="p-mixed", provider="local", provider_project_id="",
            repositories=[
                ProtoRepository(
                    id="r-loc", project_id="p-mixed", name="app",
                    provider="local", canonical_url="local://r-loc",
                    local_path="/projects/app",
                ),
                ProtoRepository(
                    id="r-forge", project_id="p-mixed", name="api",
                    provider="gitlab",
                    canonical_url="https://gl.example/org/api.git",
                    provider_repo_id="42", default_branch="develop",
                    last_polled_sha="abc",
                ),
            ],
        )
        ctx, _, _ = _patch_state_stub(ListProjectsResponse(projects=[project]))
        with ctx, _patch_settings():
            out = await list_forge_projects_for_poll()
        assert len(out) == 1
        polls = out[0].repos_to_poll
        assert [r.repository_id for r in polls] == ["r-forge"]
        assert polls[0].branch == "develop"
        assert polls[0].last_polled_sha == "abc"
        # The local repo is repo #1 → the forge repo is NOT first (no legacy
        # project-watermark mirroring for it).
        assert polls[0].is_first is False

    async def test_first_repo_flag_marks_creation_order_head(self) -> None:
        project = _proto_project(id_="p-1")
        ctx, _, _ = _patch_state_stub(ListProjectsResponse(projects=[project]))
        with ctx, _patch_settings():
            out = await list_forge_projects_for_poll()
        assert out[0].repos_to_poll[0].is_first is True


@pytest.mark.asyncio
class TestPollRepositoryCommits:
    async def test_polls_with_repo_identity(self) -> None:
        from orchestrator_service.activities.project_poll import (
            RepoToPoll,
            poll_repository_commits,
        )
        resp = PollSinceResponse(commits=[
            ForgeCommit(sha="a1"), ForgeCommit(sha="b2"),
        ])
        ctx, stub, _ = _patch_forge_stub(resp)
        repo = RepoToPoll(
            repository_id="r-1", name="api", provider="gitlab",
            provider_repo_id="42", branch="develop", last_polled_sha="old",
        )
        with ctx, _patch_settings():
            result = await poll_repository_commits("user-1", "p-1", repo)
        assert result.has_new_commits is True
        assert result.new_head_sha == "b2"
        req = stub.poll_since.await_args.args[0]
        assert req.provider_repo_id == "42"
        assert req.branch == "develop"
        assert req.since_sha == "old"

    async def test_forge_failure_swallowed(self) -> None:
        from orchestrator_service.activities.project_poll import (
            RepoToPoll,
            poll_repository_commits,
        )
        ctx, _, _ = _patch_forge_stub(RuntimeError("forge down"))
        repo = RepoToPoll(
            repository_id="r-1", name="api", provider="gitlab",
            provider_repo_id="42", branch="main", last_polled_sha="",
        )
        with ctx, _patch_settings():
            result = await poll_repository_commits("user-1", "p-1", repo)
        assert result.has_new_commits is False


@pytest.mark.asyncio
class TestSetRepositoryWatermark:
    async def test_updates_and_reports_flag(self) -> None:
        from ai_council_proto.ai_council.state.v1 import (
            SetRepositoryLastPolledShaResponse,
        )
        from orchestrator_service.activities.project_poll import (
            set_repository_watermark,
        )
        mock_stub = AsyncMock()
        mock_stub.set_repository_last_polled_sha = AsyncMock(
            return_value=SetRepositoryLastPolledShaResponse(updated=True),
        )
        with patch(
            "orchestrator_service.activities.project_poll.create_stub",
            return_value=(mock_stub, MagicMock()),
        ), _patch_settings():
            assert await set_repository_watermark("r-1", "abc") is True
        req = mock_stub.set_repository_last_polled_sha.await_args.args[0]
        assert req.repository_id == "r-1"
        assert req.sha == "abc"


@pytest.mark.asyncio
class TestAnUnreachableForgeSaysSo:
    """The producer half, because the sweep's tests cannot see it.

    `test_project_main_poll_workflow.py` drives the sweep against a FAKE poller
    and hands it `PollResult(unreachable_reason=...)` by hand. That proves the
    workflow acts on the reason and is structurally blind to whether the real
    activity ever sets one — the same seam that let a shipped defect sit under
    green tests in `forge-service` earlier today, where every test called the
    parser directly and none called the method whose argument was wrong.

    So the swallow itself is pinned here, at the only place that can see it.
    """

    async def test_the_swallowed_failure_carries_its_cause(self) -> None:
        from orchestrator_service.activities.project_poll import (  # noqa: PLC0415
            RepoToPoll,
            poll_repository_commits,
        )

        patcher, _stub, ch = _patch_forge_stub(
            ConnectionError("401 Unauthorized: token revoked"),
        )
        repo = RepoToPoll(
            repository_id="r-1", name="repo", provider="gitlab",
            provider_repo_id="90", branch="main", last_polled_sha="old",
        )
        with patcher as opened, _patch_settings(), patch(
            "orchestrator_service.activities.project_poll.logger",
        ):
            result = await poll_repository_commits("user-1", "p-1", repo)

        assert result.has_new_commits is False
        assert "401 Unauthorized: token revoked" in result.unreachable_reason, (
            "the sweep records this string for an operator; a bare 'poll "
            "failed' cannot tell them whether to reconnect a token or to go "
            "look at forge-service"
        )
        # Every channel this activity opens is closed. It used to be exactly one;
        # since migration 063 the failure path also opens one to record the
        # backoff, and the property worth keeping is "nothing is leaked", not the
        # literal count — which is why this is derived from the double rather
        # than restated as 2.
        assert ch.close.call_count == opened.call_count, (
            "a channel was opened and not closed — the fd leak that took "
            "forge-service down on 2026-07-23 started exactly here"
        )

    async def test_a_reasonless_exception_still_names_something(self) -> None:
        """`str(exc)` is empty for a bare raise, and empty means 'succeeded'.

        The reason doubles as the flag, so a blank one would put the project
        straight back into the quiet bucket this whole change exists to empty.
        """
        from orchestrator_service.activities.project_poll import (  # noqa: PLC0415
            RepoToPoll,
            poll_repository_commits,
        )

        patcher, _stub, _ch = _patch_forge_stub(TimeoutError())
        repo = RepoToPoll(
            repository_id="r-1", name="repo", provider="gitlab",
            provider_repo_id="90", branch="main", last_polled_sha="old",
        )
        with patcher, _patch_settings(), patch(
            "orchestrator_service.activities.project_poll.logger",
        ):
            result = await poll_repository_commits("user-1", "p-1", repo)

        assert result.unreachable_reason == "TimeoutError"

    async def test_a_successful_poll_gives_no_reason(self) -> None:
        """The control: an empty branch is not an unreachable one.

        Without this, an implementation stamping a reason on every poll would
        pass both tests above and report the whole install as unreachable.
        """
        from orchestrator_service.activities.project_poll import (  # noqa: PLC0415
            RepoToPoll,
            poll_repository_commits,
        )

        patcher, _stub, _ch = _patch_forge_stub(PollSinceResponse(commits=[]))
        repo = RepoToPoll(
            repository_id="r-1", name="repo", provider="gitlab",
            provider_repo_id="90", branch="main", last_polled_sha="old",
        )
        with patcher, _patch_settings():
            result = await poll_repository_commits("user-1", "p-1", repo)

        assert result.unreachable_reason == ""
        assert result.has_new_commits is False
