"""A repository must be nameable, not only identifiable by UUID (D18).

Reading knowledge on a branch is safe in a multi-repository project only when the
reader also says WHICH repository (ADR-046): without one, a branch name is
project-wide identity — deliberately, because a task branch spans every
repository it touches, and pinning one made the read match nothing.

The ninth live run showed what that costs in practice. A second repository was
given a branch the first one does not have, and a reader who named the branch but
no repository was served the other repository's private knowledge. The tool
documents that trade-off, and the safe path was still unreachable: ``repo`` took
a Council-internal UUID, while a caller knows a checkout, a directory name and a
branch — and is told, in the same docstring, to get the branch from
``git rev-parse``. Nothing tells it how to turn any of that into the id.

So ``repo`` now accepts what a caller actually has, exactly as ``project``
already does: a UUID passes through, a name is matched against the project's
repositories. The default stays as it was — this widens what can be said, not
what is assumed.
"""
from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from mcp_server.client import resolve_repo

PROJECT = "a9000000-0000-4000-8000-000000000009"
REPO_ID = "b2000000-0000-4000-8000-0000000000b2"
OTHER_ID = "bbbbbbbb-0000-4000-8000-bbbbbbbbbbbb"


def _client(repos: list[dict[str, Any]]) -> AsyncMock:
    client = AsyncMock()
    client.get_project.return_value = {"repositories": repos}
    return client


TWO = [
    {"id": REPO_ID, "name": "git_test"},
    {"id": OTHER_ID, "name": "other_repo"},
]


@pytest.mark.asyncio
class TestWhatCallersCanSay:
    async def test_a_uuid_passes_straight_through(self) -> None:
        """No lookup, no round trip — and no chance of a name colliding."""
        with patch("mcp_server.client.get_client") as get_client:
            get_client.return_value = _client(TWO)

            assert await resolve_repo(PROJECT, REPO_ID) == REPO_ID
            get_client.return_value.get_project.assert_not_called()

    async def test_a_name_resolves(self) -> None:
        with patch("mcp_server.client.get_client") as get_client:
            get_client.return_value = _client(TWO)

            assert await resolve_repo(PROJECT, "other_repo") == OTHER_ID

    async def test_a_name_resolves_regardless_of_case(self) -> None:
        with patch("mcp_server.client.get_client") as get_client:
            get_client.return_value = _client(TWO)

            assert await resolve_repo(PROJECT, "Other_Repo") == OTHER_ID

    async def test_dashes_and_underscores_are_the_same_name(self) -> None:
        """A directory, a forge path and a display name disagree about ``-``
        versus ``_`` for one repository — the lesson already learnt on project
        names, applied here before it can be learnt twice."""
        with patch("mcp_server.client.get_client") as get_client:
            get_client.return_value = _client(TWO)

            assert await resolve_repo(PROJECT, "other-repo") == OTHER_ID

    async def test_nothing_given_stays_nothing(self) -> None:
        """The documented default: no repository named, the branch name is read
        project-wide. This function widens what can be said, not what is
        assumed."""
        with patch("mcp_server.client.get_client") as get_client:
            get_client.return_value = _client(TWO)

            assert await resolve_repo(PROJECT, "") == ""
            get_client.return_value.get_project.assert_not_called()


@pytest.mark.asyncio
class TestWhenItCannotAnswer:
    async def test_an_unknown_name_says_what_there_was(self) -> None:
        """Silently reading it as "no repository" would hand the caller the
        project-wide view they were trying to narrow — the exact leak this
        exists to let them avoid."""
        with patch("mcp_server.client.get_client") as get_client:
            get_client.return_value = _client(TWO)

            with pytest.raises(ValueError, match="git_test"):
                await resolve_repo(PROJECT, "typo")

    async def test_an_ambiguous_name_refuses(self) -> None:
        """Two repositories a partial match cannot choose between. Picking one
        writes or reads in a repository the caller did not mean."""
        repos = [
            {"id": REPO_ID, "name": "service_api"},
            {"id": OTHER_ID, "name": "service_api_v2"},
        ]
        with patch("mcp_server.client.get_client") as get_client:
            get_client.return_value = _client(repos)

            with pytest.raises(ValueError, match="ambiguous"):
                await resolve_repo(PROJECT, "service")

    async def test_an_exact_name_wins_over_a_partial_one(self) -> None:
        repos = [
            {"id": REPO_ID, "name": "service_api"},
            {"id": OTHER_ID, "name": "service_api_v2"},
        ]
        with patch("mcp_server.client.get_client") as get_client:
            get_client.return_value = _client(repos)

            assert await resolve_repo(PROJECT, "service_api") == REPO_ID

    async def test_a_project_with_one_repository_still_answers(self) -> None:
        with patch("mcp_server.client.get_client") as get_client:
            get_client.return_value = _client([{"id": REPO_ID, "name": "git_test"}])

            assert await resolve_repo(PROJECT, "git_test") == REPO_ID
