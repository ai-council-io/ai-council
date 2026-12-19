"""A reader's base reaches the line it reads with (ADR-233, BR-3.3).

``base`` is ``git merge-base HEAD <default branch>`` measured in the reader's tree; graph-service cuts the
default line at it through ``visibility.ReaderLine.base``. A request message that carries ``base`` and a
servicer that builds the reader's line from it without passing it on is the "field exists and is unused"
shape: the hook would send a measurement nothing reads.

The population is derived from the source, not listed: every function of ``graph_service`` with a parameter
annotated by a proto request message, and every ``ReaderLine(...)`` / ``WriterLine(...)`` built inside it.
When that message has a ``base`` field, the call passes ``base=``.

Blind spot: a line built from a request reached through an unannotated parameter, or through a Protocol
(``writer_line.CarriesWriterLine``), is outside the population.
"""

from __future__ import annotations

import ast
import dataclasses
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import ai_council_proto.ai_council.graph.v1 as graph_v1
import graph_service
import pytest
from ai_council_proto.ai_council.graph.v1 import ConventionsForPathRequest, GetEntityContextRequest
from graph_service import delivery_rpcs
from graph_service.domain import visibility
from graph_service.servicer import GraphServiceImpl

PACKAGE = Path(graph_service.__file__).parent
LINE_TYPES = {"ReaderLine", "WriterLine"}
BASE = "0123456789abcdef0123456789abcdef01234567"


def _message_with_base(annotation: ast.expr | None) -> str:
    name = annotation.id if isinstance(annotation, ast.Name) else (
        annotation.attr if isinstance(annotation, ast.Attribute) else ""
    )
    message = getattr(graph_v1, name, None)
    if message is None or not dataclasses.is_dataclass(message):
        return ""
    return name if "base" in {f.name for f in dataclasses.fields(message)} else ""


def _called(call: ast.Call) -> str:
    func = call.func
    return func.attr if isinstance(func, ast.Attribute) else (func.id if isinstance(func, ast.Name) else "")


def _lines_built_from_a_request_with_base() -> list[tuple[str, str, bool]]:
    """``(where, message, passes base)`` for every line built inside a function taking a message with ``base``."""
    found: list[tuple[str, str, bool]] = []
    for path in sorted(PACKAGE.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for fn in ast.walk(tree):
            if not isinstance(fn, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            messages = [m for m in (_message_with_base(a.annotation) for a in fn.args.args) if m]
            if not messages:
                continue
            for node in ast.walk(fn):
                if isinstance(node, ast.Call) and _called(node) in LINE_TYPES:
                    passes = any(k.arg == "base" for k in node.keywords)
                    found.append((f"{path.relative_to(PACKAGE)}:{fn.name}:{node.lineno}", messages[0], passes))
    return found


def test_every_line_built_from_a_request_carrying_base_passes_it() -> None:
    found = _lines_built_from_a_request_with_base()
    assert any(message == "ConventionsForPathRequest" for _, message, _ in found), (
        "control: the hook's own road (GetContextForPath) builds a line from ConventionsForPathRequest — "
        "a population without it means the derivation stopped reading the source"
    )
    dropped = [where for where, _, passes in found if not passes]
    assert dropped == [], (
        f"these build the reader's line from a request that carries `base` and drop it: {dropped} — "
        "pass `base=<request>.base`, or the hook's measurement reaches nothing"
    )


@pytest.mark.asyncio
async def test_the_hook_s_road_reads_with_the_base_the_request_carries() -> None:
    """The real servicer, the domain stubbed: what line does the hook's read reach the domain with?"""
    servicer = GraphServiceImpl(repository=MagicMock())
    asked: dict[str, Any] = {}

    async def _context(*_args: object, **kwargs: object) -> dict[str, object]:
        asked.update(kwargs)
        return {}

    with (
        patch.object(servicer, "_delivery_reader", AsyncMock(return_value=((), [], {}))),
        patch.object(delivery_rpcs.context, "get_context_for_path", _context),
    ):
        await servicer.get_context_for_path(ConventionsForPathRequest(
            project_id="p", file_path="a.py", branch="feat/x", base=BASE,
        ))
        assert asked["line"].base == BASE
        assert asked["line"].branch == "feat/x"

        await servicer.get_context_for_path(ConventionsForPathRequest(project_id="p", file_path="a.py"))
        assert asked["line"].base == "", "control: a reader that measured none reads as before"


@pytest.mark.asyncio
@pytest.mark.parametrize("scoped", [True, False])
async def test_entity_context_passes_the_reader_line_to_the_linked_knowledge_read(scoped: bool) -> None:
    repo = MagicMock(query=AsyncMock(return_value=[]))
    servicer = GraphServiceImpl(repository=repo)
    line = visibility.ReaderLine(branch="feat/x", repo_id="repo", base=BASE)
    with (
        patch.object(delivery_rpcs.settings, "branch_scoped_reads", scoped),
        patch.object(delivery_rpcs.repository_roots, "repo_roots", AsyncMock(return_value=())),
        patch.object(delivery_rpcs.entity, "get_knowledge_for_entity", AsyncMock(return_value=[])) as read,
    ):
        await servicer.get_entity_context(GetEntityContextRequest(
            project_id="p", fqn="p::file/a.py", caller_user_id="u",
            branch=line.branch, repo_id=line.repo_id, base=line.base,
        ))

    read.assert_awaited_once_with(
        repo, "p", "p::file/a.py", caller_user_id="u",
        line=line, apply_branch_scope=scoped,
    )


#: The functions through which a write by an existing entry states the writer's line (`writer_line`).
_WRITER_LINE_GATES = {"refuse_unseen_write", "title_search"}


def _requests_a_writer_line_is_read_from() -> set[str]:
    """Every proto message a servicer hands to `refuse_unseen_write` / `title_search` — read off the source.

    The line is built from these through `writer_line.CarriesWriterLine`, the blind spot of the derivation
    above, so this half asks the question by the message instead: the requests the writer's line is read
    from are the parameters (annotated with a proto message) of the functions that pass one on to a gate.
    """
    found: set[str] = set()
    for path in sorted(PACKAGE.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for fn in ast.walk(tree):
            if not isinstance(fn, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            calls_a_gate = any(
                isinstance(node, ast.Call) and _called(node) in _WRITER_LINE_GATES for node in ast.walk(fn)
            )
            if not calls_a_gate:
                continue
            for arg in fn.args.args:
                annotation = arg.annotation
                name = annotation.id if isinstance(annotation, ast.Name) else ""
                if dataclasses.is_dataclass(getattr(graph_v1, name, None)):
                    found.add(name)
    return found


def test_every_request_a_writer_s_line_is_read_from_carries_base_to_it() -> None:
    from graph_service import writer_line

    requests = _requests_a_writer_line_is_read_from()
    assert {"UpdateKnowledgeRequest", "CreateKnowledgeRequest"} <= requests, (
        f"control: update and store-by-title state the writer's line; derived {sorted(requests)}"
    )
    for name in sorted(requests):
        message = getattr(graph_v1, name)
        assert "base" in {f.name for f in dataclasses.fields(message)}, (
            f"{name} states the writer's line and has no `base` — the writer's measurement cannot reach it"
        )
        line = writer_line._line_of(message(project_id="p", branch="feat/x", base=BASE))  # noqa: SLF001
        assert (line.branch, line.base) == ("feat/x", BASE), f"{name}: the writer's line drops its base"
        assert writer_line._line_of(message(project_id="p")).base == "", (  # noqa: SLF001
            f"control: a {name} writer that measured none writes as before"
        )
