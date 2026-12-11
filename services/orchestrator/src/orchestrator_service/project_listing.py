"""Every project row, page after page — the one listing the orchestrator's sweeps read (ADR-180).

The nightly analysis, the forge poll, the orphan-data pass and the vector index reconcile each need
every project of every company. Each once carried its own loop, and the first two read only page
one of 500 until 2026-09-28: project number 501 was never analysed at night and never polled, and
nothing said so.

What it does NOT do: filter. A scheduled sweep has no tenant of its own, so the lens is
`scope_every_company()`, said out loud (ADR-065). Whether projects being deleted are in the answer
is the caller's decision: a purge must see them, a poll must not start work on them.

A project is counted by id, so a page that shifted under the listing does not count one twice; and
a page that adds no project ends the listing — a state-service answering the same page for every
page number would otherwise never reach its `total`.
"""

from __future__ import annotations

from ai_council_proto.ai_council.common.v1 import Pagination
from ai_council_proto.ai_council.state.v1 import ListProjectsRequest, Project, StateServiceStub
from ai_council_shared.tenant_scope import scope_every_company

#: Rows per listing page. A deployment holds tens of projects; the loop, not the page, is the bound.
LIST_PAGE_SIZE = 500


async def every_project(state: StateServiceStub, *, include_deleting: bool) -> list[Project]:
    """Every project row, all pages; those being deleted only when ``include_deleting``."""
    projects: dict[str, Project] = {}
    page = 1
    while True:
        resp = await state.list_projects(ListProjectsRequest(
            pagination=Pagination(page=page, page_size=LIST_PAGE_SIZE),
            scope=scope_every_company(),
            include_deleting=include_deleting,
        ))
        before = len(projects)
        projects.update((p.id, p) for p in resp.projects)
        total = resp.pagination.total if resp.pagination else 0
        if len(projects) == before or len(projects) >= total:
            return list(projects.values())
        page += 1
