"""``brief_me_on`` must not answer from two different branches in one response.

The brief carries a knowledge section and a conventions section. Measured
2026-09-02, the reader's branch reached the first and not the second:

    servicer.py:928        brief(branch=req.branch, …)           the branch ARRIVES
    enforcement.py:509     _fetch_knowledge(…, branch, repo_id)  knowledge HONOURS it
    enforcement.py:642     ProjectEntityRequest(project_id, fqn) conventions DROP it

So one answer mixed two views of the project, and nothing said so.

## Why the conventions half is the expensive one

The docstring three lines above that call names the stakes itself: this is the
section an agent reads as *"the rules for this module"*, and the KB-first gate
makes ``brief_me_on`` the first call of the turn. A rule bound to code that
exists only on the reader's branch is then silently absent — and, in the words of
the entry that plumbed the sibling road, **it looks like "no rule applies"**.

The knowledge half was fixed for this exact reason (ADR-061 B2.4.c): the brief is
often the ONLY surface an entry reaches an agent through. The same sentence is
true of a convention, and a convention is mandatory.

## Nothing had to be built — two hops dropped a field the rest of the path had

    ProjectEntityRequest.branch        field 4, declared, and left unset by the caller
    get_conventions_for_entity(scopes) parameter EXISTS, feeds `pids` in the Cypher
    get_conventions_for_path           the sibling servicer handler resolves layers
                                       thirty lines above and passes them

This is the shape this project has already paid for repeatedly: a field present
on the wire that some hop does not carry. Here the domain function was built for
it and two hops in the middle never handed it over.

## What these tests do NOT prove

They assert the branch is CARRIED — they run no Cypher, so they cannot show Neo4j
then returns a branch-only rule. That half belongs to the integration suite. What
is checked here is exactly what was broken: a hop dropping a value the next hop
was already built to use.
"""
from __future__ import annotations

from typing import Any
from unittest.mock import patch

import pytest
from ai_council_proto.ai_council.graph.v1 import QueryResponse
from rag_service.enforcement import BriefingHandler
from rag_service.reader_line import ReaderLine

from tests.graph_query_doubles import query_reply

from .test_enforcement import (
    _fake_create_stub,
    _make_graph_stub,
    _make_vector_stub,
)

_TARGET = "services/app/new_on_branch.py"
_BRANCH = "feat/x"
_REPO = "repo-1"


def _resolved_target() -> QueryResponse:
    return query_reply(
        {
            "fqn": "proj::python_module/new_on_branch",
            "name": "new_on_branch",
            "labels": ["Entity", "PythonModule"],
            "file_path": _TARGET,
        },
    )


async def _run_brief() -> Any:
    """Drive the real ``brief`` with a branch in hand, and hand back the stub.

    The stubs are injected the way every other brief test does it — by patching
    the classes ``brief`` constructs — so this exercises the real call path
    rather than a hand-passed collaborator.
    """
    handler = BriefingHandler()
    graph = _make_graph_stub(
        query_responses={"MATCH (n:Entity": _resolved_target()},
        entity_conventions=[],
        briefing_knowledge=[],
    )
    with (
        patch("rag_service.enforcement.create_stub", _fake_create_stub),
        patch("rag_service.enforcement.GraphServiceStub") as graph_cls,
        patch("rag_service.enforcement.VectorServiceStub") as vector_cls,
    ):
        graph_cls.return_value = graph
        vector_cls.return_value = _make_vector_stub()
        await handler.brief(
            "proj-1", _TARGET, line=ReaderLine(branch=_BRANCH, repo_id=_REPO),
        )
    return graph


@pytest.mark.asyncio
async def test_the_conventions_section_is_read_on_the_reader_s_branch() -> None:
    """The branch the brief was called with must reach the conventions fetch."""
    graph = await _run_brief()

    assert graph.get_entity_conventions.await_args is not None, (
        "the conventions fetch never ran — every assertion below would pass "
        "over a call that did not happen"
    )
    sent = graph.get_entity_conventions.await_args.args[0]
    assert sent.branch == _BRANCH, (
        f"the reader's branch did not reach GetEntityConventions "
        f"(branch={sent.branch!r}). A rule bound to branch-only code is then "
        "absent, and absence reads as 'no rule applies' — the one thing a "
        "mandatory rule must never look like."
    )
    assert sent.repo_id == _REPO, (
        f"repo_id did not arrive (repo_id={sent.repo_id!r}). It is half of a "
        "branch's identity (ADR-046): the same branch name in two repositories "
        "is two branches, and a scope resolved from the name alone answers "
        "about whichever one it happened to find."
    )


@pytest.mark.asyncio
async def test_both_sections_of_one_brief_read_the_same_branch() -> None:
    """One response, one view of the project.

    The knowledge half has been branch-scoped since ADR-061 B2.4.c. Comparing
    the two is what makes this a statement about the ANSWER rather than about
    one call site: a brief whose sections disagree describes two projects.
    """
    graph = await _run_brief()

    assert graph.get_knowledge_for_briefing.await_args is not None, (
        "the knowledge fetch never ran — with one side missing the comparison "
        "below is vacuous"
    )
    knowledge = graph.get_knowledge_for_briefing.await_args.args[0]
    conventions = graph.get_entity_conventions.await_args.args[0]

    assert (knowledge.branch, knowledge.repo_id) == (
        conventions.branch, conventions.repo_id,
    ), (
        "the brief's two sections were read on different branches: "
        f"knowledge=({knowledge.branch!r}, {knowledge.repo_id!r}), "
        f"conventions=({conventions.branch!r}, {conventions.repo_id!r}). "
        "One response, two views of the project, and nothing says so."
    )
    assert (conventions.branch, conventions.repo_id) == (_BRANCH, _REPO), (
        "both sections agree — on the WRONG value. Handing the default to both "
        "would satisfy the equality above while scoping neither, so the "
        "agreement is only worth what this line adds to it."
    )
