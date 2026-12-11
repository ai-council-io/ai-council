"""The nightly analysis and the forge poll read every project, not the first page of 500 (ADR-180).

Both listings asked state-service for page 1 of 500 and stopped: project number 501 was never
analysed at night and never polled for pushes, and nothing said so. The listing now pages until
`total` — which state-service used to report as the length of the page, so fixing either half
alone would have kept the defect.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_proto.ai_council.common.v1 import PaginatedResponse
from ai_council_proto.ai_council.state.v1 import ListProjectsResponse, Project
from orchestrator_service.activities import project_poll
from temporalio.testing import ActivityEnvironment

_PROJECTS = 1_201


def _state() -> MagicMock:
    state = MagicMock()
    pages: list[int] = []

    async def list_projects(request: Any) -> ListProjectsResponse:  # noqa: ANN401
        page, size = request.pagination.page, request.pagination.page_size
        pages.append(page)
        ids = [f"p-{i:04d}" for i in range(_PROJECTS)][(page - 1) * size: page * size]
        return ListProjectsResponse(
            projects=[Project(id=pid, provider="local") for pid in ids],
            pagination=PaginatedResponse(total=_PROJECTS, page=page, page_size=size),
        )

    state.list_projects = list_projects
    state.pages = pages
    return state


async def test_the_nightly_listing_reaches_every_project(monkeypatch: pytest.MonkeyPatch) -> None:
    state = _state()
    monkeypatch.setattr(project_poll, "create_stub", lambda *_a, **_k: (state, MagicMock()))
    monkeypatch.setattr(project_poll, "close_channel_safely", AsyncMock())

    projects = await ActivityEnvironment().run(project_poll.list_all_projects_for_analysis)

    assert len(projects) == _PROJECTS
    assert state.pages == [1, 2, 3]


async def test_a_short_answer_ends_the_paging(monkeypatch: pytest.MonkeyPatch) -> None:
    """A state-service still reporting the page's length as `total` ends after one page — the
    old behaviour, never a loop."""
    state = MagicMock()
    state.list_projects = AsyncMock(return_value=ListProjectsResponse(
        projects=[Project(id="p-1", provider="local")],
        pagination=PaginatedResponse(total=1, page=1, page_size=500),
    ))
    monkeypatch.setattr(project_poll, "create_stub", lambda *_a, **_k: (state, MagicMock()))
    monkeypatch.setattr(project_poll, "close_channel_safely", AsyncMock())

    projects = await ActivityEnvironment().run(project_poll.list_all_projects_for_analysis)

    assert [p.project_id for p in projects] == ["p-1"]
    assert state.list_projects.await_count == 1


async def test_a_server_that_repeats_a_page_ends_the_listing() -> None:
    """One listing serves every sweep (the poll, the nightly analysis, the purge's orphan pass, the
    vector reconcile), and it counts projects by id. A state-service answering the same page for
    every page number would then never reach `total`: a page that adds no new project ends it."""
    from orchestrator_service.project_listing import every_project

    state = MagicMock()
    state.list_projects = AsyncMock(return_value=ListProjectsResponse(
        projects=[Project(id="p-1"), Project(id="p-2")],
        pagination=PaginatedResponse(total=1_201, page=1, page_size=500),
    ))

    projects = await every_project(state, include_deleting=True)

    assert sorted(p.id for p in projects) == ["p-1", "p-2"]
    assert state.list_projects.await_count == 2, "the repeated page is read once, and ends it"


async def test_the_deleting_projects_are_asked_for_only_by_those_that_need_them() -> None:
    from orchestrator_service.project_listing import every_project

    state = MagicMock()
    state.list_projects = AsyncMock(return_value=ListProjectsResponse(
        projects=[], pagination=PaginatedResponse(total=0),
    ))

    await every_project(state, include_deleting=False)
    await every_project(state, include_deleting=True)

    asked = [call.args[0] for call in state.list_projects.await_args_list]
    assert [a.include_deleting for a in asked] == [False, True]
    assert all(a.scope.all_companies for a in asked), "a sweep has no tenant; it says so"
