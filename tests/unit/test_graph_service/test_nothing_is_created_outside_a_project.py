"""A graph-service RPC that creates something refuses an empty project_id.

Measured 2026-09-22: 21 knowledge entries lived under project_id "" — the weekly telemetry report,
one a week from April to September, because its schedule said "" and graph-service took it. An entry
without a project belongs to no page, no hook and no search: every reader asks by project, so nobody
could ever read them, and nothing said so. An empty project_id is what a LOST variable looks like
(the reason ADR-065 made an unscoped tenant read refuse), so a creating RPC refuses it at the door,
before anything reaches the store.

The population is derived from the servicer, not listed: every handler named ``create_*``,
``import_*`` or ``seed_*`` whose request carries a ``project_id``. A new one must refuse, or be
exempted below with its reason.

What this does NOT cover: writes that change an EXISTING node (update, merge, move, record). They
address it by FQN, and an FQN that names nothing is answered "not found" by the domain.
"""

from __future__ import annotations

import dataclasses
import inspect
from typing import Any, get_type_hints

import pytest
from ai_council_proto.ai_council.graph.v1 import CreateKnowledgeRequest
from graph_service.servicer import GraphServiceImpl
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus

_CREATING = ("create_", "import_", "seed_")

#: Handlers that match the shape and legitimately ignore the field — a decision, so it carries its
#: reason where the next reader meets it.
_EXEMPT = {
    "create_edge": (
        "writes an edge between two nodes that already carry their project in their FQNs; the "
        "handler never reads project_id"
    ),
}


class _Untouchable:
    """A repository that fails the test the moment anything reaches it."""

    def __getattr__(self, name: str) -> Any:  # noqa: ANN401
        msg = f"the repository was reached ({name}) — the refusal must come first"
        raise AssertionError(msg)


def _population() -> list[tuple[str, type]]:
    found: list[tuple[str, type]] = []
    for name, handler in inspect.getmembers(GraphServiceImpl, inspect.iscoroutinefunction):
        if not name.startswith(_CREATING):
            continue
        first = next(p for p in inspect.signature(handler).parameters if p != "self")
        request_type = get_type_hints(handler).get(first)
        if isinstance(request_type, type) and dataclasses.is_dataclass(request_type) and (
            "project_id" in {f.name for f in dataclasses.fields(request_type)}
        ):
            found.append((name, request_type))
    return found


_SUBJECTS = [(n, t) for n, t in _population() if n not in _EXEMPT]


def test_the_population_is_found_rather_than_empty() -> None:
    names = {name for name, _ in _population()}
    assert {"create_knowledge", "create_convention", "import_knowledge"} <= names, names


@pytest.mark.parametrize(("name", "request_type"), _SUBJECTS, ids=[n for n, _ in _SUBJECTS])
async def test_an_empty_project_is_refused_before_the_store(name: str, request_type: type) -> None:
    servicer = GraphServiceImpl(repository=_Untouchable())  # type: ignore[arg-type]
    with pytest.raises(GRPCError) as caught:
        await getattr(servicer, name)(request_type())
    assert caught.value.status == GRPCStatus.INVALID_ARGUMENT
    assert "project_id" in (caught.value.message or ""), caught.value.message


def test_the_exemptions_name_handlers_that_exist() -> None:
    present = {name for name, _ in _population()}
    stale = set(_EXEMPT) - present
    assert not stale, f"exempted but no longer a creating handler with a project_id: {sorted(stale)}"


async def test_the_control_a_request_with_a_project_gets_past_the_door() -> None:
    # Without this, a handler that refused EVERYTHING would pass the gate above.
    servicer = GraphServiceImpl(repository=_Untouchable())  # type: ignore[arg-type]
    with pytest.raises(AssertionError, match="repository was reached"):
        await servicer.create_knowledge(
            CreateKnowledgeRequest(project_id="p1", type="note", title="t", content="c"),
        )
