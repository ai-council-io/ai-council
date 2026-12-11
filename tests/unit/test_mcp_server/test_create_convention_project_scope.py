"""A project-scope convention must not report itself as dead on arrival.

Entity binding only ever runs for ``scope="entity"``, so a project-scope rule
always comes back with ``bound_count=0``. The tool used to render that as a bare
"Bound to 0 entities" — the same line an entity-scope rule prints when its
pattern matched nothing, i.e. when it will never surface in context. On
2026-07-24 that sent the author chasing a binding bug that did not exist, while
the rule was in fact being delivered correctly.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
from ai_council_shared.convention_binding import BindingConditions
from mcp_server.tools.conventions_tool import create_convention

# What FastMCP hands the tool once it has validated a client's JSON.
_CONDITIONS = BindingConditions.model_validate_json(
    '{"operator": "OR", "conditions":'
    ' [{"type": "fqn_match", "pattern": "graph_service/repository.py"}]}',
)


def _patched(bound_count: int = 0):  # noqa: ANN202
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
async def test_project_scope_explains_instead_of_counting_zero() -> None:
    p1, p2 = _patched()
    with p1, p2:
        out = await create_convention(
            name="r", description="d", project="p", scope="project",
        )
    assert "Bound to 0 entities" not in out
    assert "project" in out.lower()
    assert "<warning>" not in out


@pytest.mark.asyncio
async def test_project_scope_does_not_forward_conditions() -> None:
    """The API rejects that combination; the tool must not pretend otherwise —
    it says so before the round-trip instead of surfacing a raw 422."""
    p1, p2 = _patched()
    with p1, p2:
        out = await create_convention(
            name="r", description="d", project="p", scope="project",
            binding_conditions=_CONDITIONS,
        )
    assert "<error>" in out
    assert "entity" in out


@pytest.mark.asyncio
async def test_entity_scope_zero_binding_still_warns() -> None:
    """The existing dead-on-arrival warning must survive this change."""
    p1, p2 = _patched()
    with p1, p2:
        out = await create_convention(
            name="r", description="d", project="p", scope="entity",
            binding_conditions=_CONDITIONS,
        )
    assert "<warning>" in out
    assert "matched 0 entities" in out
