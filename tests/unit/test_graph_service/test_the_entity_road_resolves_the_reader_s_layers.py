"""``GetEntityConventions`` must resolve the reader's layers, like its sibling.

Two servicer handlers deliver conventions. ``get_conventions_for_path`` resolved
the reader's branch into scopes and passed them; ``get_entity_conventions``, its
sibling thirty lines below, did neither — measured 2026-09-02.

The domain function was already built for it:

    get_conventions_for_entity(..., scopes=None)   ->  pids=scopes or [project_id]

So nothing had to be designed. The parameter existed, the proto field existed
(``ProjectEntityRequest.branch``, field 4), and two hops in the middle carried
neither. ``brief_me_on`` therefore answered its knowledge section on the reader's
branch and its conventions section on the base, in one response.

## Why this file exists beside the caller's test

``tests/unit/test_rag/test_the_brief_reads_one_branch_for_both_its_sections.py``
guards the CALLER — that the branch is put on the request. It was written first,
went red, and the fix made it green. Then reverting THIS half was measured:

    servicer stops resolving layers   ->  1650 tests passed

A test written for one hop proves one hop. The caller's gate cannot see a
servicer that receives the branch and drops it, and that is the shape the
producer's own gate already recorded once: with the default in play, a handler
that reads a parameter and one that ignores it are byte-identical.

So the assertion here is on **what reached the domain**, not on what came back.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest
from ai_council_proto.ai_council.graph.v1 import ProjectEntityRequest
from graph_service.domain import conventions, visibility
from graph_service.servicer import GraphServiceImpl

_PID = "proj-1"
_OVERLAY = "proj-1::overlay/branch/repo-1/feat-x"


def _servicer() -> GraphServiceImpl:
    servicer = GraphServiceImpl(repository=MagicMock())
    return servicer


@pytest.fixture
def delivered(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Records what actually reached the producer."""
    calls: list[dict[str, Any]] = []

    async def _spy(*args: object, **kwargs: Any) -> list[dict[str, Any]]:  # noqa: ANN401
        calls.append(kwargs)
        return []

    async def _layers(*args: object, **kwargs: object) -> list[object]:
        return [
            visibility.ReadLayer(scope=_PID, kind="base", branch=""),
            visibility.ReadLayer(scope=_OVERLAY, kind="branch", branch="feat/x"),
        ]

    monkeypatch.setattr(conventions, "get_conventions_for_entity", _spy)
    monkeypatch.setattr(visibility, "read_layers", _layers)
    return calls


@pytest.mark.asyncio
async def test_a_reader_on_a_branch_reaches_the_producer_with_its_layers(
    delivered: list[dict[str, Any]],
) -> None:
    """The input the default cannot express.

    A handler that resolves nothing and one that resolves correctly answer
    identically for a caller who named no branch, so the branch has to be named
    for the check to discriminate at all.
    """
    await _servicer().get_entity_conventions(ProjectEntityRequest(
        project_id=_PID, fqn=f"{_PID}::file/app/new_on_branch.py",
        branch="feat/x", repo_id="repo-1",
    ))

    assert delivered, "the producer was never called — nothing below is measured"
    assert delivered[0]["scopes"] == [_PID, _OVERLAY], (
        f"the reader's layers did not reach the producer: "
        f"scopes={delivered[0].get('scopes')!r}. The domain then reads "
        "`pids=[project_id]`, so a rule bound to code that exists only on the "
        "branch is absent — and absence reads as 'no rule applies'."
    )


@pytest.mark.asyncio
async def test_a_caller_that_names_no_branch_is_unchanged(
    delivered: list[dict[str, Any]],
) -> None:
    """The control, and it is not decoration.

    A handler that resolved layers unconditionally would pass the test above and
    change what every existing caller sees. `scopes=None` is what makes the
    domain fall back to `[project_id]`, which is today's behaviour for the many
    callers that have no branch to give.
    """
    await _servicer().get_entity_conventions(ProjectEntityRequest(
        project_id=_PID, fqn=f"{_PID}::file/app/main.py",
    ))

    assert delivered, "the producer was never called — nothing below is measured"
    assert delivered[0]["scopes"] is None, (
        f"a caller naming no branch had its read narrowed anyway "
        f"(scopes={delivered[0].get('scopes')!r}). Empty must keep meaning "
        "'the base project', not 'some layer set I invented'."
    )


@pytest.mark.asyncio
async def test_the_switch_still_owns_this_handler(
    delivered: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Branch behaviour is one lever, not N.

    An operator must never end up with half the branch model on, so a handler
    that honours the branch while ignoring ``branch_scoped_reads`` is a defect
    even though it looks like the more correct of the two.
    """
    from graph_service.config import settings

    monkeypatch.setattr(settings, "branch_scoped_reads", False)

    await _servicer().get_entity_conventions(ProjectEntityRequest(
        project_id=_PID, fqn=f"{_PID}::file/app/new_on_branch.py",
        branch="feat/x", repo_id="repo-1",
    ))

    assert delivered, "the producer was never called — nothing below is measured"
    assert delivered[0]["scopes"] is None, (
        "the handler narrowed the read with the branch lever switched OFF, so "
        "the branch model is no longer one switch"
    )
