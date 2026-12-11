"""A caller that can see exactly ONE project does not have to name it.

## What it used to do instead

Refuse, with a list of one. `resolve_project(None)` derives the project from what the
caller's session — else its working tree — reported through the hooks, and an in-stack job
has neither: no session id, no tree. So the derivation could never fire for it, and the only
remaining answer was the refusal.

Measured on production: nine impediment reports from ticket-distillation jobs, every one with
an empty `project_id`. `report_impediment` treats resolution as best effort on purpose — an
agent that cannot see its project is the complaint most worth keeping — so the report was
stored anyway, addressed to nobody. An operator reading System Health could not tell which
project's ticket produced it.

## Why one visible project is not a guess

With two, this still refuses and names them. With one, there is no second candidate to be
wrong about: the caller is being shown that project because it is the only one its token
reaches, and a job token is minted for exactly one. The rule widens no authority — every
project the listing returns has already passed that company's own permission gate.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from mcp_server import client as mod

ONE = "11111111-1111-1111-1111-111111111111"
TWO = "22222222-2222-2222-2222-222222222222"


async def _resolve(projects: list[dict[str, Any]], *, works_in: list[str]) -> str:
    fake = AsyncMock()
    fake.list_projects = AsyncMock(return_value={"projects": projects})
    with (
        patch.object(mod, "get_client", return_value=fake),
        patch.object(mod, "DEFAULT_PROJECT", ""),
        patch.object(
            mod, "projects_the_caller_works_in",
            AsyncMock(return_value=(works_in, "session")),
        ),
    ):
        return await mod.resolve_project(None)


@pytest.mark.asyncio
class TestACallerThatNamedNoProject:
    async def test_one_visible_project_is_the_answer(self) -> None:
        """The in-stack job's case: no session, no tree, one project on the token."""
        assert await _resolve([{"id": ONE, "name": "big-crm"}], works_in=[]) == ONE

    async def test_two_visible_projects_are_still_refused_by_name(self) -> None:
        """The control, and the whole reason the rule above is not a guess."""
        with pytest.raises(ValueError, match="No project specified") as caught:
            await _resolve(
                [{"id": ONE, "name": "big-crm"}, {"id": TWO, "name": "huge-crm"}], works_in=[],
            )

        assert "big-crm" in str(caught.value)
        assert "huge-crm" in str(caught.value)

    async def test_no_visible_project_is_refused(self) -> None:
        """A caller who can reach nothing must not be handed anything."""
        with pytest.raises(ValueError):
            await _resolve([], works_in=[])

    async def test_what_the_caller_works_in_still_wins(self) -> None:
        """Derivation from the session comes FIRST. Without this, a caller working in one of
        several projects would fall through to the refusal it used to get."""
        chosen = await _resolve(
            [{"id": ONE, "name": "big-crm"}, {"id": TWO, "name": "huge-crm"}], works_in=[TWO],
        )

        assert chosen == TWO
