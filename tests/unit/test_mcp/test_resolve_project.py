from __future__ import annotations

from contextlib import AbstractContextManager
from unittest.mock import AsyncMock, patch

import pytest
from mcp_server.client import resolve_project

PROJECTS = {
    "projects": [
        {"id": "aaa-bbb", "name": "my-app"},
        {"id": "ccc-ddd", "name": "backend-service"},
        {"id": "eee-fff", "name": "backend-worker"},
    ]
}


def _patch_list(data: object = PROJECTS) -> AbstractContextManager[object]:
    mock_client = AsyncMock()
    mock_client.list_projects.return_value = data
    return patch("mcp_server.client.get_client", return_value=mock_client)


@pytest.mark.asyncio()
async def test_uuid_passthrough() -> None:
    result = await resolve_project("11111111-1111-1111-1111-111111111111")
    assert result == "11111111-1111-1111-1111-111111111111"


@pytest.mark.asyncio()
async def test_exact_name_match() -> None:
    with _patch_list():
        result = await resolve_project("my-app")
    assert result == "aaa-bbb"


@pytest.mark.asyncio()
async def test_case_insensitive_match() -> None:
    with _patch_list():
        result = await resolve_project("My-App")
    assert result == "aaa-bbb"


@pytest.mark.asyncio()
async def test_partial_match_unique() -> None:
    with _patch_list():
        result = await resolve_project("my-a")
    assert result == "aaa-bbb"


@pytest.mark.asyncio()
async def test_partial_match_ambiguous() -> None:
    with _patch_list(), pytest.raises(ValueError, match="Ambiguous"):
        await resolve_project("backend")


@pytest.mark.asyncio()
async def test_not_found() -> None:
    with _patch_list(), pytest.raises(ValueError, match="not found"):
        await resolve_project("nonexistent")


@pytest.mark.asyncio()
async def test_none_lists_available() -> None:
    with _patch_list(), pytest.raises(ValueError, match="No project specified"):
        await resolve_project(None)


# The 2026-07-31 mis-resolve, kept as a regression: `ai-council` reached a
# project named `ai-council/license_gen` while the intended `ai_council` sat
# right there. Separator-exact matching made the near-identical name invisible,
# and the unrelated one was then the ONLY substring hit — so it resolved
# silently, with no ambiguity to report. Knowledge was written into it.
SEPARATOR_TRAP = {
    "projects": [
        {"id": "right-one", "name": "ai_council"},
        {"id": "wrong-one", "name": "ai-council/license_gen"},
    ]
}


@pytest.mark.asyncio()
async def test_hyphen_resolves_the_underscore_project() -> None:
    """A repo directory, a GitLab path and a display name disagree about `-`
    versus `_` for the same project. Treating that as a difference is not
    cosmetic — it silently selects a different project."""
    with _patch_list(SEPARATOR_TRAP):
        assert await resolve_project("ai-council") == "right-one"


@pytest.mark.asyncio()
async def test_underscore_resolves_the_hyphen_project() -> None:
    with _patch_list({"projects": [{"id": "x", "name": "ai-council"}]}):
        assert await resolve_project("ai_council") == "x"


@pytest.mark.asyncio()
async def test_an_exact_name_beats_a_substring_of_a_longer_one() -> None:
    """The trap's shape: the intended project is an EXACT name, the wrong one
    merely contains it. Exact must win outright, not tie-break."""
    with _patch_list(SEPARATOR_TRAP):
        assert await resolve_project("ai_council") == "right-one"


@pytest.mark.asyncio()
async def test_two_names_that_differ_only_by_separator_are_ambiguous() -> None:
    """If both spellings genuinely exist as separate projects, guessing is
    worse than asking — the caller gets ids to choose from."""
    projects = {
        "projects": [
            {"id": "one", "name": "ai-council"},
            {"id": "two", "name": "ai_council"},
        ]
    }
    with _patch_list(projects), pytest.raises(ValueError, match="Ambiguous"):
        await resolve_project("ai council")


@pytest.mark.asyncio()
async def test_a_namespace_separator_still_separates() -> None:
    """`/` divides a namespace from a project and is NOT folded — doing so would
    merge genuinely different rows."""
    projects = {
        "projects": [
            {"id": "ns", "name": "acme/widget"},
            {"id": "flat", "name": "acme-widget"},
        ]
    }
    with _patch_list(projects):
        assert await resolve_project("acme-widget") == "flat"
