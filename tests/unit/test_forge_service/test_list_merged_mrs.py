"""``list_merged_mrs`` on both providers (ADR-061 §8, B1.3.b).

The branch graph needs to learn that a merge happened even when Council had
nothing to do with it — a human can open and merge a request from the forge UI
(ADR-061 §6). So these ask the forge about the *repository*, never about MRs
Council created.

What actually matters downstream is ``merge_commit_sha``: after a squash or
rebase the source's own commits no longer exist, and a knowledge anchor pointing
at them dangles until it is moved onto the commit the merge produced.
"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from forge_service.github import GitHubAdapter


def _gh_pr(
    number: int = 1,
    source: str = "feat/x",
    target: str = "main",
    merged_at: str | None = "2026-01-02T04:00:00Z",
    merge_sha: str | None = "abc123",
    updated: str = "2026-01-02T04:05:06Z",
) -> dict[str, Any]:
    return {
        "number": number,
        "state": "closed",
        "merged": merged_at is not None,
        "merged_at": merged_at,
        "title": "t",
        "body": "d",
        "head": {"ref": source},
        "base": {"ref": target},
        "html_url": "https://gh/pull/1",
        "created_at": "2026-01-02T03:04:05Z",
        "updated_at": updated,
        "merge_commit_sha": merge_sha,
    }


def _github(handler: Any) -> GitHubAdapter:
    client = httpx.AsyncClient(
        base_url="https://api.github.com", transport=httpx.MockTransport(handler),
    )
    return GitHubAdapter(client=client)


@pytest.mark.asyncio
class TestGitHub:
    async def test_a_pr_closed_without_merging_is_dropped(self) -> None:
        """GitHub has no "merged" filter — ``state=closed`` also returns PRs that
        were abandoned. Those produced no commit, so there is nothing to anchor
        and reporting them would invent a merge that never happened."""

        def handler(_r: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json=[
                    _gh_pr(number=1, merged_at=None, merge_sha=None),
                    _gh_pr(number=2, source="feat/y"),
                ],
            )

        mrs = await _github(handler).list_merged_mrs("o/r")
        assert [m.number for m in mrs] == [2]
        assert mrs[0].merge_commit_sha == "abc123"

    async def test_the_walk_stops_at_the_watermark(self) -> None:
        """The pulls endpoint has no ``since`` parameter. Sorting by updated
        descending lets the walk stop instead of paginating whole history."""
        pages = 0

        def handler(_r: httpx.Request) -> httpx.Response:
            nonlocal pages
            pages += 1
            return httpx.Response(
                200,
                json=[
                    _gh_pr(number=1, updated="2026-01-05T00:00:00Z"),
                    _gh_pr(number=2, updated="2025-12-01T00:00:00Z"),
                ],
            )

        mrs = await _github(handler).list_merged_mrs(
            "o/r", since=datetime(2026, 1, 1, tzinfo=UTC),
        )
        assert [m.number for m in mrs] == [1]
        assert pages == 1, "must not page past the watermark"

    async def test_squash_is_left_unknown_rather_than_guessed(self) -> None:
        """GitHub's PR payload does not say how the merge was performed. The flag
        is informational anyway — ``merge_commit_sha`` is what re-anchoring
        uses, and GitHub fills it for every strategy."""

        def handler(_r: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json=[_gh_pr()])

        mrs = await _github(handler).list_merged_mrs("o/r")
        assert mrs[0].squash is False
        assert mrs[0].merge_commit_sha == "abc123"

    async def test_an_empty_repository_is_not_an_error(self) -> None:
        def handler(_r: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json=[])

        assert await _github(handler).list_merged_mrs("o/r") == []
