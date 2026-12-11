"""A merge request says where its head lives, and which Council line reviews it (ADR-181).

Measured 2026-09-28 on ``keycloak/keycloak``: 98 of the 100 most recently updated open pull
requests were opened from forks. `_parse_pr` kept ``head.ref`` — a branch name in the FORK — and
dropped ``head.repo``, so nothing downstream could tell a fork's ``main`` from keycloak's own.

Payloads below are shaped from the live GitHub listing of that day (``head.repo`` and
``base.repo`` are objects carrying ``full_name``; a deleted fork's ``head.repo`` is null) and from
GitLab's documented merge-request fields (``source_project_id`` / ``target_project_id``).
"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from forge_service.adapter import MergeRequest, MergeRequestState
from forge_service.github import GitHubAdapter
from forge_service.servicer import _mr_to_proto


def _gh_pr(
    number: int, *, ref: str, head_repo: str | None, base_repo: str = "keycloak/keycloak",
) -> dict[str, Any]:
    return {
        "number": number,
        "state": "open",
        "merged": False,
        "title": f"pull request {number}",
        "body": None,
        "head": {
            "ref": ref,
            "sha": f"{number:040x}",
            "repo": None if head_repo is None else {"full_name": head_repo},
        },
        "base": {"ref": "main", "sha": "b" * 40, "repo": {"full_name": base_repo}},
        "html_url": f"https://github.com/{base_repo}/pull/{number}",
        "created_at": "2026-09-01T10:00:00Z",
        "updated_at": "2026-09-01T11:00:00Z",
        "merged_at": None,
        "merge_commit_sha": None,
    }


def _github(payload: list[dict[str, Any]]) -> GitHubAdapter:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload)

    client = httpx.AsyncClient(
        base_url="https://api.github.com", transport=httpx.MockTransport(handler),
    )
    return GitHubAdapter(client)


class TestGitHub:
    @pytest.mark.asyncio
    async def test_a_pull_request_from_a_fork_is_reviewed_on_its_own_line(self) -> None:
        [mr] = await _github([
            _gh_pr(53258, ref="issues/53219-Marking", head_repo="jimmychakkalakal/keycloak"),
        ]).list_open_mrs("keycloak/keycloak")

        assert mr.source_is_fork is True
        assert mr.source_repository == "jimmychakkalakal/keycloak"
        assert mr.head_ref == "refs/pull/53258/head"
        assert mr.line == "pull/53258"
        assert mr.source_branch == "issues/53219-Marking"

    @pytest.mark.asyncio
    async def test_a_pull_request_from_the_repository_itself_keeps_its_branch(self) -> None:
        [mr] = await _github([
            _gh_pr(53236, ref="dependabot/github_actions/x", head_repo="keycloak/keycloak"),
        ]).list_open_mrs("keycloak/keycloak")

        assert mr.source_is_fork is False
        assert mr.line == "dependabot/github_actions/x"

    @pytest.mark.asyncio
    async def test_two_forks_opened_from_main_are_two_lines_and_neither_is_main(self) -> None:
        mrs = await _github([
            _gh_pr(52892, ref="main", head_repo="Haeata-Ash/keycloak"),
            _gh_pr(53203, ref="main", head_repo="UCNDanny/keycloak"),
        ]).list_open_mrs("keycloak/keycloak")

        assert [mr.line for mr in mrs] == ["pull/52892", "pull/53203"]

    @pytest.mark.asyncio
    async def test_a_deleted_fork_is_still_a_fork(self) -> None:
        """GitHub nulls `head.repo` once the fork is gone, and keeps `refs/pull/<n>/head`."""
        [mr] = await _github([_gh_pr(47277, ref="fix", head_repo=None)]).list_open_mrs(
            "keycloak/keycloak",
        )

        assert mr.source_is_fork is True
        assert mr.source_repository == ""
        assert mr.line == "pull/47277"

    @pytest.mark.asyncio
    async def test_the_translator_carries_the_line_and_where_the_head_lives(self) -> None:
        [mr] = await _github([
            _gh_pr(53258, ref="issues/53219-Marking", head_repo="jimmychakkalakal/keycloak"),
        ]).list_open_mrs("keycloak/keycloak")

        wire = _mr_to_proto(mr)

        assert wire.line == "pull/53258"
        assert wire.source_is_fork is True
        assert wire.source_repository == "jimmychakkalakal/keycloak"
        assert wire.head_ref == "refs/pull/53258/head"


class TestBitbucket:
    """Bitbucket keeps no documented ref for a fork's head in the target (ADR-213)."""

    def test_the_translator_carries_where_the_head_is_fetched_from(self) -> None:
        """Only the orchestrator's mirror reads it, and it must arrive there whole."""
        mr = _bitbucket_fork(7)

        wire = _mr_to_proto(mr)

        assert wire.line == "pull-requests/7"
        assert wire.source_clone_url == "https://bitbucket.example.test/alice/widgets.git"
        assert (wire.source_is_fork, wire.head_ref) == (True, "")


def _bitbucket_fork(number: int) -> MergeRequest:
    when = datetime(2026, 10, 1, tzinfo=UTC)
    return MergeRequest(
        provider_mr_id=str(number), number=number, title="t", description="",
        source_branch="main", target_branch="main", state=MergeRequestState.OPEN,
        web_url="", created_at=when, updated_at=when, head_sha="a" * 40,
        source_repository="alice/widgets", source_is_fork=True,
        source_clone_url="https://bitbucket.example.test/alice/widgets.git",
        fork_line=f"pull-requests/{number}",
    )
