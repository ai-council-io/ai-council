"""create_convention must hand back enough to fix a mis-aimed pattern.

``bound_count`` alone leaves the author guessing at the stored FQN shape (which
carries the repository segment: ``file/<repo>/<path>``) and hides a dead
condition inside an ``OR``. The tool renders the domain's binding diagnostics:
what each condition matched, a sample of what got bound, and — when nothing
matched — real FQNs from the project to copy the shape from.
"""
from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from ai_council_shared.convention_binding import BindingConditions
from mcp_server.tools.conventions_tool import create_convention

# What FastMCP hands the tool once it has validated a client's JSON.
_CONDITIONS = BindingConditions.model_validate_json(
    '{"operator": "OR", "conditions": ['
    '{"type": "fqn_match", "pattern": ".*ui/src/.*Page\\\\.tsx"},'
    '{"type": "fqn_match", "pattern": "file/ui/src/.*Input.*"}]}',
)


def _patched(result: dict[str, Any]):  # noqa: ANN202
    client = AsyncMock()
    client.create_convention = AsyncMock(return_value=result)
    client.get_conventions = AsyncMock(return_value={"conventions": []})
    return (
        patch(
            "mcp_server.tools.conventions_tool.resolve_project",
            new=AsyncMock(return_value="pid"),
        ),
        patch("mcp_server.tools.conventions_tool.get_client", return_value=client),
    )


async def _create() -> str:
    return await create_convention(
        name="r", description="d", project="p", binding_conditions=_CONDITIONS,
    )


@pytest.mark.asyncio
async def test_zero_binding_shows_real_fqns_to_copy_the_shape_from() -> None:
    p1, p2 = _patched({
        "fqn": "conv::x",
        "bound_count": 0,
        "binding_diagnostics": {
            "per_condition": [
                {"index": 0, "type": "fqn_match", "pattern": "file/ui/a", "matched": 0},
            ],
            "bound_sample": [],
            "entity_fqn_examples": [
                "file/ai-council/ui/src/features/chat/components/ChatInput.tsx",
                "python_class/ai-council.services.graph-service.src.x.Y",
            ],
        },
    })
    with p1, p2:
        out = await _create()

    assert "<warning>" in out
    assert "matched 0 entities" in out
    # The shape, shown rather than described — including the repo segment.
    assert "file/ai-council/ui/src/features/chat/components/ChatInput.tsx" in out
    assert "search_code" in out  # how to look an FQN up instead of guessing


@pytest.mark.asyncio
async def test_dead_condition_inside_a_working_or_is_called_out() -> None:
    p1, p2 = _patched({
        "fqn": "conv::x",
        "bound_count": 45,
        "binding_diagnostics": {
            "per_condition": [
                {"index": 0, "type": "fqn_match", "pattern": ".*ui/src/.*Page\\.tsx",
                 "matched": 45},
                {"index": 1, "type": "fqn_match", "pattern": "file/ui/src/.*Input.*",
                 "matched": 0},
            ],
            "bound_sample": ["file/ai-council/ui/src/pages/A.tsx"],
        },
    })
    with p1, p2:
        out = await _create()

    assert 'bound_count="45"' in out
    assert "<warning>" in out
    assert "file/ui/src/.*Input.*" in out          # the dead pattern is named
    assert "file/ai-council/ui/src/pages/A.tsx" in out  # what actually bound


@pytest.mark.asyncio
async def test_healthy_binding_reports_the_sample_and_no_warning() -> None:
    p1, p2 = _patched({
        "fqn": "conv::x",
        "bound_count": 45,
        "binding_diagnostics": {
            "per_condition": [
                {"index": 0, "type": "fqn_match", "pattern": ".*ui/src/", "matched": 45},
            ],
            "bound_sample": [
                "file/ai-council/ui/src/pages/A.tsx",
                "file/ai-council/ui/src/pages/B.tsx",
            ],
        },
    })
    with p1, p2:
        out = await _create()

    assert "<warning>" not in out
    assert "file/ai-council/ui/src/pages/B.tsx" in out


@pytest.mark.asyncio
async def test_missing_diagnostics_still_renders(  # older graph-service, no diagnostics
) -> None:
    p1, p2 = _patched({"fqn": "conv::x", "bound_count": 7})
    with p1, p2:
        out = await _create()

    assert 'bound_count="7"' in out
    assert "<warning>" not in out
