"""A tool called without `project` works in the project its caller is working in — and says so.

Before 2026-09-17 such a call answered only "No project specified. Available projects: …", on
every install and for every tool: an agent that forgot the argument got a list, re-called, and paid
a round trip for a fact its own hooks had reported minutes earlier. The gateway now remembers which
projects a session — else its working tree — reported (`/api/v1/session-projects`), so:

    one project    -> used, and the answer says it was DERIVED and from what
    several        -> refused, naming only those, so the caller picks among what it works in
    none           -> the old answer, the full list

A derived project is never silent: an answer about a project nobody named, read as if it had been
named, is how a note gets written into the wrong project (knowledge 1b0ad09c).

The resolved project — named or derived — also fills `project_id` on the telemetry event, which was
empty for every tool call.
"""

from __future__ import annotations

from typing import Any

import pytest

from tests.unit.gateway_double import gateway_double
from tests.unit.mcp_caller import calling_as

_PROJECTS = {"projects": [
    {"id": "11111111-1111-1111-1111-111111111111", "name": "big-crm"},
    {"id": "22222222-2222-2222-2222-222222222222", "name": "northwind"},
    {"id": "33333333-3333-3333-3333-333333333333", "name": "ai_council"},
]}
_BIG_CRM = "11111111-1111-1111-1111-111111111111"
_NORTHWIND = "22222222-2222-2222-2222-222222222222"


@pytest.fixture
def gateway(monkeypatch: pytest.MonkeyPatch) -> Any:  # noqa: ANN401 — returns a factory
    import mcp_server.client as client_module

    monkeypatch.setattr(client_module, "DEFAULT_PROJECT", "")

    def install(**answers: object) -> Any:  # noqa: ANN401
        double = gateway_double(**answers)
        monkeypatch.setattr(client_module, "_client", double)
        return double

    return install


@pytest.mark.asyncio
async def test_the_one_project_the_session_works_in_is_used(gateway: Any) -> None:  # noqa: ANN401
    from mcp_server.client import resolve_project
    from mcp_server.project_scope import resolved_project

    double = gateway(
        get_session_projects={"projects": [_BIG_CRM], "source": "session"}, list_projects=_PROJECTS,
    )

    with calling_as(session_id="s-1", source="hook", tree="0123456789abcdef"):
        project_id = await resolve_project(None)
        scope = resolved_project()

    assert project_id == _BIG_CRM
    assert scope is not None
    assert (scope.project_id, scope.project_name, scope.derived_from) == (_BIG_CRM, "big-crm", "session")
    double.get_session_projects.assert_awaited_once_with(session_id="s-1", tree="0123456789abcdef")


@pytest.mark.asyncio
async def test_several_projects_are_named_and_nothing_else_is(gateway: Any) -> None:  # noqa: ANN401
    from mcp_server.client import resolve_project

    gateway(
        get_session_projects={"projects": [_NORTHWIND, _BIG_CRM], "source": "tree"}, list_projects=_PROJECTS,
    )

    with (
        calling_as(session_id="s-1", source="hook"),
        pytest.raises(ValueError, match="big-crm") as refused,
    ):
        await resolve_project(None)

    message = str(refused.value)
    assert "northwind" in message
    assert "ai_council" not in message, (
        "the refusal names the projects this caller works in, not everything it may see"
    )


@pytest.mark.asyncio
async def test_nothing_recorded_keeps_the_full_list(gateway: Any) -> None:  # noqa: ANN401
    from mcp_server.client import resolve_project

    gateway(get_session_projects={"projects": [], "source": ""}, list_projects=_PROJECTS)

    with (
        calling_as(session_id="s-1", source="hook"),
        pytest.raises(ValueError, match="No project specified") as refused,
    ):
        await resolve_project(None)

    assert "ai_council" in str(refused.value), "control: the old answer, every visible project"


@pytest.mark.asyncio
async def test_a_named_project_does_not_ask_the_session(gateway: Any) -> None:  # noqa: ANN401
    """`get_session_projects` is left undeclared: the double refuses it by name if the road asks."""
    from mcp_server.client import resolve_project
    from mcp_server.project_scope import resolved_project

    gateway()

    with calling_as(session_id="s-1", source="hook"):
        project_id = await resolve_project(_NORTHWIND)
        scope = resolved_project()

    assert project_id == _NORTHWIND
    assert scope is not None and scope.derived_from == ""


@pytest.mark.asyncio
async def test_the_answer_says_the_project_was_derived(gateway: Any) -> None:  # noqa: ANN401
    from mcp_server.client import resolve_project
    from mcp_server.project_scope import with_project_scope

    gateway(get_session_projects={"projects": [_BIG_CRM], "source": "session"}, list_projects=_PROJECTS)

    async def tool(project: str | None = None) -> str:
        await resolve_project(project)
        return "<result/>"

    async def json_tool(project: str | None = None) -> str:
        await resolve_project(project)
        return '{"ok": true}'

    with calling_as(session_id="s-1", source="hook"):
        derived = await with_project_scope(tool)()
        named = await with_project_scope(tool)(project=_NORTHWIND)
        as_json = await with_project_scope(json_tool)()

    assert '<project_derived project="big-crm"' in derived
    assert 'from="session"' in derived
    assert "project_derived" not in named, "control: a named project needs no notice"
    assert as_json == '{"ok": true}', "strict JSON answers are not turned into parse errors"


@pytest.mark.asyncio
async def test_one_call_s_project_does_not_leak_into_the_next(gateway: Any) -> None:  # noqa: ANN401
    from mcp_server.client import resolve_project
    from mcp_server.project_scope import resolved_project, with_project_scope

    gateway(get_session_projects={"projects": [_BIG_CRM], "source": "session"}, list_projects=_PROJECTS)
    seen: list[object] = []

    async def resolving(project: str | None = None) -> str:
        await resolve_project(project)
        return "a"

    async def not_resolving() -> str:
        seen.append(resolved_project())
        return "b"

    with calling_as(session_id="s-1", source="hook"):
        await with_project_scope(resolving)()
        await with_project_scope(not_resolving)()

    assert seen == [None]


@pytest.mark.asyncio
async def test_telemetry_carries_the_resolved_project(gateway: Any) -> None:  # noqa: ANN401
    from mcp_server.client import resolve_project
    from mcp_server.telemetry.context import TelemetryContextProvider
    from mcp_server.telemetry.wrap import _make_context_provider

    gateway()
    context = _make_context_provider(TelemetryContextProvider())

    with calling_as(session_id="s-1", source="hook"):
        before = context().project_id
        await resolve_project(_NORTHWIND)
        after = context().project_id

    assert before == ""
    assert after == _NORTHWIND
