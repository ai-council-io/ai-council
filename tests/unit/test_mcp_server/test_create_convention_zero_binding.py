"""Tests for the zero-binding warning in create_convention.

A convention created with entity scope and binding conditions that match
nothing is a silent failure — it exists but never surfaces in context.
The tool must warn explicitly instead of burying ``bound_count=0`` in
the response attributes.
"""
from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
from ai_council_shared.convention_binding import BindingConditions
from mcp_server.tools.conventions_tool import create_convention

# What FastMCP hands the tool once it has validated a client's JSON.
_CONDITIONS = BindingConditions.model_validate_json(
    '{"operator": "AND", "conditions":'
    ' [{"type": "fqn_match", "pattern": "orchestrator_service\\\\.workflows\\\\."}]}',
)


def _patched(bound_count: int):  # noqa: ANN202
    client = AsyncMock()
    client.create_convention = AsyncMock(
        return_value={"fqn": "conv::x", "bound_count": bound_count},
    )
    client.get_conventions = AsyncMock(return_value={"conventions": []})
    return (
        patch(
            "mcp_server.tools.conventions_tool.resolve_project",
            new=AsyncMock(return_value="pid"),
        ),
        patch("mcp_server.tools.conventions_tool.get_client", return_value=client),
    )


@pytest.mark.asyncio
async def test_zero_bound_with_conditions_warns() -> None:
    p1, p2 = _patched(0)
    with p1, p2:
        out = await create_convention(
            name="r",
            description="d",
            project="p",
            binding_conditions=_CONDITIONS,
        )
    assert 'bound_count="0"' in out
    assert "<warning>" in out
    assert "matched 0 entities" in out


@pytest.mark.asyncio
async def test_nonzero_bound_no_warning() -> None:
    p1, p2 = _patched(146)
    with p1, p2:
        out = await create_convention(
            name="r",
            description="d",
            project="p",
            binding_conditions=_CONDITIONS,
        )
    assert 'bound_count="146"' in out
    assert "<warning>" not in out


@pytest.mark.asyncio
async def test_project_scope_zero_bound_no_warning() -> None:
    # Project-scoped conventions apply globally; zero bindings are expected.
    p1, p2 = _patched(0)
    with p1, p2:
        out = await create_convention(name="r", description="d", project="p", scope="project")
    assert "<convention_created" in out
    assert "<warning>" not in out


@pytest.mark.asyncio
async def test_entity_scope_without_conditions_is_refused_not_stored_quietly() -> None:
    """This test used to assert "no warning" here — it pinned the silent acceptance of a rule
    that binds nothing by construction. The rule is refused now, before anything is sent."""
    p1, p2 = _patched(0)
    with p1, p2:
        out = await create_convention(name="r", description="d", project="p")
    assert out.startswith("<error>")
    assert "binding_conditions" in out
