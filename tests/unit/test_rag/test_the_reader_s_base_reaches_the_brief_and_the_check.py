"""The reader's base crosses rag-service to every graph read the brief and the rule check make (ADR-233, BR-3.3).

`brief_me_on` and `check_conventions_before_editing` reach graph-service through rag-service. The branch
has crossed this hop since ADR-061; the base (``git merge-base HEAD <default branch>``, measured beside it)
must cross with it, or the brief reads the default line by its stored fork while the listing beside it reads
the line at the reader's base — two moments of the project in front of one agent.

The first tests drive the REAL servicer with the proto request the gateway sends, and read what reached the
graph stub. The gate derives its population from rag-service's source: every construction of a graph request
message that HAS a ``base`` field and is given a ``branch`` must be given the base too. A request built
without a branch is a read that never knew the reader's line — another defect, not this one.

WHAT TURNS THESE RED: the servicer not reading ``base``; a section of the brief built with the branch and
without the base; a new graph read in rag-service that carries the branch and forgets the base.
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import ai_council_proto.ai_council.graph.v1 as graph_v1
import pytest
import rag_service
from ai_council_proto.ai_council.rag.v1 import BriefMeOnRequest, CheckConventionsRequest
from rag_service.servicer import RagServiceImpl

from tests.graph_query_doubles import query_reply

from .test_enforcement import _fake_create_stub, _make_graph_stub, _make_vector_stub

_BASE = "0123456789abcdef0123456789abcdef01234567"
_TARGET = "services/app/x.py"


def _graph(*, resolves: bool) -> Any:  # noqa: ANN401
    """A graph stub; with ``resolves`` the target is an entity, without it the brief reads it as a place."""
    entity = {"fqn": "p::python_module/x", "name": "x", "labels": ["Entity", "PythonModule"], "file_path": _TARGET}
    return _make_graph_stub(
        query_responses={"MATCH (n:Entity": query_reply(entity)} if resolves else None,
        entity_conventions=[], briefing_knowledge=[],
    )


async def _served(graph: Any, call: str, request: object) -> None:  # noqa: ANN401
    servicer = RagServiceImpl(inner=MagicMock())
    with (
        patch("rag_service.enforcement.create_stub", _fake_create_stub),
        patch("rag_service.enforcement.GraphServiceStub", return_value=graph),
        patch("rag_service.enforcement.VectorServiceStub", return_value=_make_vector_stub()),
    ):
        await getattr(servicer, call)(request)


def _sent(method: Any) -> Any:  # noqa: ANN401
    assert method.await_count >= 1, "the read was not made at all"
    return method.await_args.args[0]


@pytest.mark.asyncio
async def test_the_brief_reads_the_target_s_knowledge_at_the_reader_s_base() -> None:
    graph = _graph(resolves=True)

    await _served(graph, "brief_me_on", BriefMeOnRequest(
        project_id="p", target=_TARGET, branch="feat/x", repo_id="r1", base=_BASE,
    ))

    sent = _sent(graph.get_knowledge_for_briefing)
    assert sent.base == _BASE
    assert (sent.branch, sent.repo_id) == ("feat/x", "r1"), "control: the coordinates beside it"


@pytest.mark.asyncio
async def test_a_brief_for_a_place_reads_its_path_at_the_reader_s_base() -> None:
    graph = _graph(resolves=False)

    await _served(graph, "brief_me_on", BriefMeOnRequest(project_id="p", target=_TARGET, branch="feat/x", base=_BASE))

    assert _sent(graph.get_conventions_for_path).base == _BASE


@pytest.mark.asyncio
async def test_the_rule_check_reads_each_path_at_the_reader_s_base() -> None:
    graph = _graph(resolves=False)

    await _served(graph, "check_conventions_before_editing", CheckConventionsRequest(
        project_id="p", paths=[_TARGET], branch="feat/x", repo_id="r1", base=_BASE,
    ))

    sent = _sent(graph.get_context_for_path)
    assert sent.base == _BASE
    assert (sent.branch, sent.repo_id) == ("feat/x", "r1"), "control: the coordinates beside it"


@pytest.mark.asyncio
async def test_a_reader_that_measured_no_base_sends_none() -> None:
    """The control, and every caller that predates the base."""
    graph = _graph(resolves=True)

    await _served(graph, "brief_me_on", BriefMeOnRequest(project_id="p", target=_TARGET, branch="feat/x"))

    assert (_sent(graph.get_knowledge_for_briefing).base, _sent(graph.get_knowledge_for_briefing).branch) == (
        "", "feat/x",
    )


def _messages_with_a_base() -> set[str]:
    return {
        name for name, cls in vars(graph_v1).items()
        if isinstance(cls, type) and "base" in getattr(cls, "__dataclass_fields__", {})
        and "branch" in getattr(cls, "__dataclass_fields__", {})
    }


def _wide(call: ast.Call) -> bool:
    """``branch=BRANCH_ALL`` / ``"*"`` is the wide view: a scope, not a position, so there is no line to cut."""
    branch = next(kw.value for kw in call.keywords if kw.arg == "branch")
    return (isinstance(branch, ast.Name) and branch.id == "BRANCH_ALL") or (
        isinstance(branch, ast.Constant) and branch.value == "*"
    )


def _carrying_the_branch_without_the_base() -> list[str]:
    messages = _messages_with_a_base()
    root = Path(rag_service.__file__).parent
    found: list[str] = []
    for path in sorted(root.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in messages):
                continue
            named = {kw.arg for kw in node.keywords}
            if "branch" in named and "base" not in named and not _wide(node):
                found.append(f"{path.relative_to(root)}:{node.lineno} {node.func.id}")
    return found


def test_the_population_is_derived_from_the_proto() -> None:
    """The control: the messages the brief and the check build are in the population."""
    assert {"ProjectEntityRequest", "ConventionsForPathRequest"} <= _messages_with_a_base()


def test_no_graph_read_in_rag_service_carries_the_branch_without_the_base() -> None:
    assert _carrying_the_branch_without_the_base() == [], (
        "these graph reads carry the reader's branch and drop the base it was measured beside (ADR-233): "
        f"{_carrying_the_branch_without_the_base()}"
    )
