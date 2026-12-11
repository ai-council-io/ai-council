"""Project name → id resolution must not be limited by the display scope.

`GET /projects` defaults to the caller's ACTIVE company, which is right for
"what is there" and wrong for "which project do you mean": the caller reads and
writes those projects by id anyway, so refusing to turn a NAME into that id was a
lookup obstacle, not a security boundary. Measured 2026-07-28: an MCP credential
bound to one company could not name a project living in another, while every call
on the resolved UUID succeeded.

Since 2026-07-31 the widened scope is not admin-only — it is every company the
caller belongs to — and the ``list_projects`` TOOL asks for the same scope. A
listing narrower than the resolver is not a cosmetic mismatch: it makes a
resolvable project look nonexistent, which is how knowledge was once written into
a different tenant's project.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from mcp_server import client as client_mod


@pytest.fixture
def fake_gateway(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    gw = MagicMock()
    gw.list_projects = AsyncMock(
        return_value={
            "projects": [
                {"id": "11111111-1111-1111-1111-111111111111", "name": "ai_council"},
                {"id": "22222222-2222-2222-2222-222222222222", "name": "other"},
            ],
        },
    )
    monkeypatch.setattr(client_mod, "get_client", lambda: gw)
    return gw


@pytest.mark.asyncio
class TestResolveProject:
    async def test_resolution_asks_across_companies(
        self, fake_gateway: MagicMock,
    ) -> None:
        await client_mod.resolve_project("ai_council")
        assert fake_gateway.list_projects.await_args.kwargs["all_companies"] is True

    async def test_resolves_an_exact_name(self, fake_gateway: MagicMock) -> None:
        got = await client_mod.resolve_project("ai_council")
        assert got == "11111111-1111-1111-1111-111111111111"

    async def test_resolves_case_insensitively(self, fake_gateway: MagicMock) -> None:
        got = await client_mod.resolve_project("AI_Council")
        assert got == "11111111-1111-1111-1111-111111111111"

    async def test_a_uuid_never_hits_the_gateway(
        self, fake_gateway: MagicMock,
    ) -> None:
        """The cheap path stays cheap — and keeps working when a list cannot be
        fetched at all."""
        got = await client_mod.resolve_project(
            "33333333-3333-3333-3333-333333333333",
        )
        assert got == "33333333-3333-3333-3333-333333333333"
        fake_gateway.list_projects.assert_not_awaited()

    async def test_an_unknown_name_still_reports_what_was_searched(
        self, fake_gateway: MagicMock,
    ) -> None:
        with pytest.raises(ValueError, match="not found") as exc:
            await client_mod.resolve_project("nope")
        assert "ai_council" in str(exc.value)
