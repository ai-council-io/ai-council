"""Tests for the reflection MCP tool — context fetching and checklist rendering.

Uses mocked gateway client to avoid real API calls while verifying
the tools correctly compose context and render templates.
"""
from __future__ import annotations

from collections.abc import Mapping
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

# ---------------------------------------------------------------------------
# Mock gateway responses
# ---------------------------------------------------------------------------

_CONVENTIONS_RESPONSE = MagicMock(
    status_code=200,
    json=lambda: {
        "conventions": [
            {"severity": "must", "name": "no-god-service", "description": "No god service"},
            {"severity": "should", "name": "batch-endpoints", "description": "Use batch endpoints"},
        ],
    },
)
_CONVENTIONS_RESPONSE.raise_for_status = MagicMock()

_SMELLS_RESPONSE = MagicMock(
    status_code=200,
    json=lambda: {
        "smells": [
            {"type": "god_class", "severity": "high", "description": "Large class detected"},
        ],
    },
)
_SMELLS_RESPONSE.raise_for_status = MagicMock()

_KNOWLEDGE_RESPONSE = MagicMock(
    status_code=200,
    json=lambda: {
        "entries": [
            {"type": "decision", "title": "ADR-010", "fqn": "knowledge::adr-010"},
        ],
    },
)
_KNOWLEDGE_RESPONSE.raise_for_status = MagicMock()




def _make_request_mock() -> AsyncMock:
    """Create an AsyncMock for _request that returns appropriate responses."""
    async def side_effect(method: str, path: str, **kwargs: object) -> MagicMock:
        if "conventions" in path:
            return _CONVENTIONS_RESPONSE
        if "smells" in path:
            return _SMELLS_RESPONSE
        if "knowledge" in path:
            return _KNOWLEDGE_RESPONSE
        return MagicMock(status_code=200, json=lambda: {})

    mock = AsyncMock(side_effect=side_effect)
    return mock


# ---------------------------------------------------------------------------
# Tests for _ReflectionMixin.get_reflection_context
# ---------------------------------------------------------------------------


class TestReflectionContext:
    @pytest.mark.asyncio()
    async def test_fetches_conventions_and_smells(self) -> None:
        from mcp_server.gateway_client import AsyncHTTPClient

        client = AsyncHTTPClient.__new__(AsyncHTTPClient)
        client._request = _make_request_mock()

        ctx = await client.get_reflection_context(
            "test-project-id",
            include_conventions=True,
            include_smells=True,
        )

        assert len(ctx["conventions"]) == 2
        assert len(ctx["must_conventions"]) == 1
        assert ctx["must_conventions"][0]["name"] == "no-god-service"
        assert len(ctx["smells"]) == 1
        # The checklist renders no knowledge entries, so none are fetched.
        assert "knowledge_entries" not in ctx

    @pytest.mark.asyncio()
    async def test_handles_request_failure_gracefully(self) -> None:
        from mcp_server.gateway_client import AsyncHTTPClient

        client = AsyncHTTPClient.__new__(AsyncHTTPClient)

        # Simulate one endpoint failing
        call_count = 0

        async def failing_request(method: str, path: str, **kwargs: object) -> MagicMock:
            nonlocal call_count
            call_count += 1
            if "conventions" in path:
                raise ConnectionError("service unavailable")
            if "smells" in path:
                return _SMELLS_RESPONSE
            if "knowledge" in path:
                return _KNOWLEDGE_RESPONSE
            return MagicMock(status_code=200, json=lambda: {})

        client._request = AsyncMock(side_effect=failing_request)

        ctx = await client.get_reflection_context("test-project-id")

        # Conventions failed — should be empty list, not an exception
        assert ctx["conventions"] == []
        # Smells should still be populated
        assert len(ctx["smells"]) == 1


# ---------------------------------------------------------------------------
# Tests for reflection tools end-to-end (mocked client)
# ---------------------------------------------------------------------------


class TestReflectionToolsEndToEnd:
    """Test the full tool flow: resolve project → fetch context → render."""

    @pytest.mark.asyncio()
    async def test_think_about_whether_you_are_done(self) -> None:
        from mcp_server.tools.reflection import think_about_whether_you_are_done

        mock_client = MagicMock()
        mock_client.get_reflection_context = AsyncMock(return_value={
            "conventions": [],
            "must_conventions": [
                {"name": "TDD", "description": "Write tests first"},
            ],
            "smells": [],
            "smells_in_area": [],
            "knowledge_entries": [],
            "edited_files": ["src/foo.py"],
        })

        with (
            patch("mcp_server.tools.reflection.resolve_project", new=AsyncMock(return_value="proj-123")),
            patch("mcp_server.reflection_core.get_client", return_value=mock_client),
        ):
            result = await think_about_whether_you_are_done(
                project="test", edited_files=["src/foo.py"],
            )

        assert "Completion Check" in result
        assert "TDD" in result
        assert "src/foo.py" in result

# ---------------------------------------------------------------------------
# Tests for reflection tools registered in FastMCP
# ---------------------------------------------------------------------------


def test_the_hook_delivered_checklist_stays_out_of_the_dev_profile() -> None:
    """Under the default `dev` profile the checklist tool is not registered: the Stop hook does its job."""

    from mcp_server.server import REFLECTION_TOOLS_ENABLED, mcp

    if not REFLECTION_TOOLS_ENABLED:
        pytest.skip("reflection tools disabled in test env")

    registered = set(mcp._tool_manager._tools.keys())  # noqa: SLF001
    assert "think_about_whether_you_are_done" not in registered, (
        "HookDelivered tools must not register under the dev profile (A3)"
    )

# ---------------------------------------------------------------------------
# M1 regressions: reflection output must stay inline-sized on big projects
# ---------------------------------------------------------------------------

_BIG_CONVENTIONS = {
    "conventions": [
        {
            "severity": "must" if i % 3 == 0 else "should",
            "name": f"convention-{i}",
            "description": f"Rule {i}. " + ("Full convention body text, never truncated. " * 30),
        }
        for i in range(35)
    ],
}
_BIG_SMELLS = {
    "smells": [
        {
            "type": "long_method" if i % 2 else "god_class",
            "severity": ["high", "medium", "low"][i % 3],
            "description": f"Problem number {i} with a reasonably long description of the issue",
            "file_path": f"services/svc{i % 40}/src/mod{i}.py",
            "entity_fqn": None,
        }
        for i in range(900)
    ],
}
_BIG_KNOWLEDGE = {
    "entries": [
        {
            "type": "note",
            "title": f"Knowledge entry number {i} with a fairly descriptive title",
            "fqn": f"proj::knowledge/note/{i:040d}",
            "created_at": f"2026-{(i % 12) + 1:02d}-01T00:00:00Z",
        }
        for i in range(600)
    ],
}


def _make_big_request_mock() -> AsyncMock:
    """The gateway hop, answering the way the live route does — the page AND the project's totals.

    It HONOURS `paths` and `limit`, because the narrowing and the capping are the server's work
    now (`graph_service.domain.quality.get_smells_for_paths`): a double that ignored them would
    hand the renderer every problem of the project and let a test pass on a checkpoint that shows
    a person somebody else's files.
    """
    async def side_effect(method: str, path: str, **kwargs: object) -> MagicMock:
        raw = kwargs.get("params") or {}
        params: dict[str, str] = (
            {str(k): str(v) for k, v in raw.items()} if isinstance(raw, dict) else {}
        )
        payload: Mapping[str, object] | None = None
        if "conventions" in path:
            payload = _BIG_CONVENTIONS
        elif "smells" in path:
            rows = _BIG_SMELLS["smells"]
            wanted = [p for p in str(params.get("paths", "")).split(",") if p]
            narrowed = (
                [r for r in rows if r.get("file_path") in wanted] if wanted else list(rows)
            )
            limit = int(params.get("limit") or 0)
            payload = {
                "smells": narrowed[:limit] if limit else narrowed,
                # The PROJECT's counts, which is what the renderer prints as the total.
                "total": len(rows),
                "by_severity": {"high": len(rows)},
                "filtered_to_paths": bool(wanted),
            }
        elif "knowledge" in path:
            entries = sorted(
                _BIG_KNOWLEDGE["entries"],
                key=lambda e: str(e.get("created_at") or ""),
                reverse=True,
            ) if params.get("sort_by") == "created_at" else list(_BIG_KNOWLEDGE["entries"])
            limit = int(params.get("limit") or 0)
            payload = {
                "entries": entries[:limit] if limit else entries,
                "total": len(_BIG_KNOWLEDGE["entries"]),
            }
        resp = MagicMock(status_code=200, json=lambda p=payload or {}: p)
        resp.raise_for_status = MagicMock()
        return resp

    return AsyncMock(side_effect=side_effect)


def _conventions_budget() -> int:
    return sum(len(c["description"]) for c in _BIG_CONVENTIONS["conventions"])


class TestM1ReflectionOutputBudget:
    """The checklist must be readable inline: convention full texts stay (each
    exactly once), the problems are summarized with counts."""

    async def _render(self, tool_name: str, **kwargs: object) -> str:
        from mcp_server.client import get_client
        from mcp_server.tools import reflection

        client = get_client()
        with (
            patch.object(type(client), "_request", _make_big_request_mock()),
            patch("mcp_server.tools.reflection.resolve_project",
                  AsyncMock(return_value="proj-1")),
        ):
            tool = getattr(reflection, tool_name)
            return await tool(project="proj-1", **kwargs)

    @pytest.mark.asyncio
    async def test_done_size_budget_and_convention_once(self) -> None:
        out = await self._render(
            "think_about_whether_you_are_done",
            edited_files=["services/svc3/src/mod3.py"],
        )
        assert len(out) <= _conventions_budget() + 20_000, len(out)
        # every must-convention's full body appears exactly once
        body = _BIG_CONVENTIONS["conventions"][0]["description"]
        assert out.count(body) == 1

    @pytest.mark.asyncio
    async def test_smells_capped_with_totals(self) -> None:
        out = await self._render("think_about_whether_you_are_done")
        assert "900" in out  # total surfaced
        assert 0 < out.count("Problem number") <= 15  # capped list, and not empty

    @pytest.mark.asyncio
    async def test_done_filters_smells_to_edited_files(self) -> None:
        out = await self._render(
            "think_about_whether_you_are_done",
            edited_files=["services/svc7/src/mod7.py"],
        )
        assert "Problem number 7 " in out
        assert "Problem number 8 " not in out


# ---------------------------------------------------------------------------
# /reflection/completion-check HTTP route (A1 Stop hook backend)
# ---------------------------------------------------------------------------


class TestCompletionCheckRoute:
    def _request(
        self, params: dict[str, str], auth: str | None = "Bearer aic_test",
    ) -> MagicMock:
        req = MagicMock()
        req.query_params = params
        req.headers = {"authorization": auth} if auth else {}
        return req

    @pytest.mark.asyncio
    async def test_missing_auth_is_401(self) -> None:
        from mcp_server.server import reflection_completion_check

        resp = await reflection_completion_check(
            self._request({"project": "p"}, auth=None),
        )
        assert resp.status_code == 401

    @pytest.mark.asyncio
    async def test_renders_checklist_for_project(self) -> None:
        from mcp_server.client import get_client
        from mcp_server.server import reflection_completion_check

        client = get_client()
        with (
            patch.object(type(client), "_request", _make_request_mock()),
            patch("mcp_server.client.resolve_project", AsyncMock(return_value="proj-1")),
        ):
            resp = await reflection_completion_check(
                self._request({"project": "proj-1", "edited_files": "src/a.py,src/b.py"}),
            )
        assert resp.status_code == 200
        body = bytes(resp.body).decode()
        assert "## Completion Check" in body
        assert "src/a.py" in body

    @pytest.mark.asyncio
    async def test_missing_project_is_400(self) -> None:
        from mcp_server.server import reflection_completion_check

        resp = await reflection_completion_check(self._request({}))
        assert resp.status_code == 400

    @pytest.mark.asyncio
    async def test_backend_failure_is_503(self) -> None:
        from mcp_server.server import reflection_completion_check

        with patch(
            "mcp_server.client.resolve_project",
            AsyncMock(side_effect=RuntimeError("gateway down")),
        ):
            resp = await reflection_completion_check(self._request({"project": "p"}))
        assert resp.status_code == 503
