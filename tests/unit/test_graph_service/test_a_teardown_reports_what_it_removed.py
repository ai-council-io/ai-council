"""A teardown says how much it removed, so "removed nothing" stops being the
same answer as "there was nothing to remove".

`Neo4jRepository.delete_project_data` already counts every node it deletes and
sums the batches into `total_deleted`. The servicer discarded that number, and
`DeleteProjectDataResponse` carried no field to put it in — so the wire answer
for a teardown that removed 289 731 nodes was byte-identical to one that matched
nothing at all.

## Why this is not cosmetic

`DELETE_PROJECT_DATA_BATCH` matches its scope by EXACT equality
(``MATCH (n {project_id: $project_id})``), never by prefix. A caller that
addresses the wrong scope therefore deletes nothing and is told the same thing
as a caller that succeeded.

That is how D3 stayed latent: for months the task-overlay teardown built
``overlay_project_id(pid, task_id)`` while the writer built
``overlay_project_id(pid, task_overlay_key(task_id))``, so the delete went to a
scope that had never held a node — and reported success. The addressing half was
closed by making the divergence unexpressible (``OverlayKey``,
``knowledge/decision/c36181a038d149f4a96732c14c852941``). This is the
observability half, which that entry records as still open: *"a teardown that removed
nothing and said «done» is indistinguishable from a teardown that had nothing to remove"*.

## What the discriminating assertion has to be

NOT "the response has a `deleted_count` attribute" — that passes the moment a
field exists, including on a version that hardcodes one. The property is that
two teardowns which removed DIFFERENT numbers produce DIFFERENT answers. On the
version this file was written against every teardown returned
``DeleteProjectDataResponse()``, and two of those compare EQUAL — which is the
whole defect, expressed as one assertion.

The sibling RPC twelve lines below in the same servicer, `purge_orphaned_nodes`,
already returns nine separate counts, and vector-service's identically-named
message has carried `deleted_count` all along. Graph was the only service that
counted and then threw the number away.
"""

from __future__ import annotations

import pytest
from ai_council_proto.ai_council.graph.v1 import (
    DeleteProjectDataRequest,
    DeleteProjectDataResponse,
)
from graph_service.servicer import GraphServiceImpl

PID = "11111111-1111-1111-1111-111111111111"
#: The shape a task overlay's scope actually has — the D3 subject. Written out
#: rather than abbreviated because the exactness of the match is the point.
TASK_OVERLAY_SCOPE = f"{PID}::overlay/task/22222222-2222-2222-2222-222222222222"

pytestmark = pytest.mark.asyncio


class _Repo:
    """Stands in for `Neo4jRepository`, returning a count the caller chooses.

    It records the scope it was asked for on purpose: a "fix" that reported a
    plausible number while rewriting the scope would satisfy every count
    assertion here and re-open the defect this file exists for.
    """

    def __init__(self, deleted: int) -> None:
        self._deleted = deleted
        self.scopes: list[str] = []

    async def delete_project_data(self, project_id: str) -> int:
        self.scopes.append(project_id)
        return self._deleted


async def _teardown(deleted: int, scope: str = TASK_OVERLAY_SCOPE) -> DeleteProjectDataResponse:
    servicer = GraphServiceImpl(repository=_Repo(deleted))  # type: ignore[arg-type]
    return await servicer.delete_project_data(
        DeleteProjectDataRequest(project_id=scope),
    )


class TestTheCountSurvivesToTheWire:
    async def test_the_total_the_repository_computed_is_the_one_reported(self) -> None:
        """The producer's number, not a recount and not a placeholder."""
        resp = await _teardown(289_731)
        assert resp.deleted_count == 289_731

    async def test_removing_nothing_differs_from_removing_everything(self) -> None:
        """THE discriminating assertion.

        Both calls are well-formed and neither raises. On the version this file
        was written against both produced ``DeleteProjectDataResponse()`` —
        equal objects. A reader handed those two answers could not tell a
        teardown aimed at a scope that never existed from one that emptied the
        project.
        """
        removed_nothing = await _teardown(0)
        removed_everything = await _teardown(289_731)
        assert removed_nothing != removed_everything, (
            "a teardown that removed nothing answers exactly like one that "
            "removed 289 731 nodes — which is why the D3 misaddressing could "
            "not be observed by any instrument in the system"
        )

    async def test_a_genuine_zero_is_reported_as_zero(self) -> None:
        """The control for the assertion above.

        Zero is a FACT here — a project whose analysis never ran legitimately
        has no nodes — so it must be carried, not suppressed. A fix that
        reported the count only when it was non-zero would still pass the
        discriminating test above (0 and 289 731 differ either way) while
        restoring the ambiguity for every caller that reads the field.
        """
        resp = await _teardown(0)
        assert resp.deleted_count == 0


class TestTheScopeIsNotRewrittenOnTheWayIn:
    """Reporting the count must not become a licence to touch the addressing.

    D3 was an addressing defect; this change only observes it. If a later edit
    "helpfully" normalised the scope here, the type that now makes the
    divergence unexpressible would be bypassed at the one hop below it.
    """

    async def test_the_repository_is_asked_for_exactly_the_scope_requested(
        self,
    ) -> None:
        repo = _Repo(7)
        servicer = GraphServiceImpl(repository=repo)  # type: ignore[arg-type]
        await servicer.delete_project_data(
            DeleteProjectDataRequest(project_id=TASK_OVERLAY_SCOPE),
        )
        assert repo.scopes == [TASK_OVERLAY_SCOPE]
