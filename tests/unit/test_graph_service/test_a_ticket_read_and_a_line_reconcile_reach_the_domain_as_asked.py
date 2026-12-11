"""A ticket read and a line's edge reconcile reach the domain with what the caller asked.

Both handlers are thin, and that is what makes them easy to break without a test noticing: the
ticket listing turns an unset page size into the default page, and the reconcile maps a branch to
the overlay scope its history lives in (ADR-064). A wrong page size reads as "the project has one
ticket"; a branch reconciled in the base scope retires the base's architecture on the strength of
one feature branch.

The domain functions are replaced on their own modules (`tickets`, `edge_versioning`), not on the
module that holds the handler, so the doubles reach the handler wherever it lives.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from ai_council_proto.ai_council.graph.v1 import (
    ListTicketsRequest,
    ReconcileEdgeVersionsRequest,
    TicketDetailRequest,
)
from ai_council_shared.overlays import branch_overlay_key, overlay_project_id
from graph_service.audit import NullAuditEmitter
from graph_service.domain import edge_versioning, tickets, visibility
from graph_service.servicer import GraphServiceImpl

PID = "11111111-1111-1111-1111-111111111111"


def _servicer() -> GraphServiceImpl:
    return GraphServiceImpl(repository=object(), audit=NullAuditEmitter())  # type: ignore[arg-type]


class _Spy:
    def __init__(self, answer: Any) -> None:  # noqa: ANN401 - whatever the domain returns
        self.answer = answer
        self.calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []

    async def __call__(self, *args: Any, **kwargs: Any) -> Any:  # noqa: ANN401
        self.calls.append((args, kwargs))
        return self.answer


class TestTheTicketListing:
    @pytest.mark.asyncio
    async def test_an_unset_page_size_asks_for_the_default_page(self, monkeypatch: pytest.MonkeyPatch) -> None:
        spy = _Spy({"tickets": [], "total": 0})
        monkeypatch.setattr(tickets, "list_tickets", spy)

        await _servicer().list_tickets(ListTicketsRequest(project_id=PID))

        (_args, kwargs), = spy.calls
        assert kwargs["limit"] == 200

    @pytest.mark.asyncio
    async def test_every_filter_the_caller_sets_reaches_the_domain(self, monkeypatch: pytest.MonkeyPatch) -> None:
        spy = _Spy({"tickets": [{"external_id": "42"}], "total": 1})
        monkeypatch.setattr(tickets, "list_tickets", spy)

        response = await _servicer().list_tickets(ListTicketsRequest(
            project_id=PID, source_id="src-1", limit=25, offset=50, query="login", status="Open",
        ))

        (args, kwargs), = spy.calls
        assert args[1] == PID
        assert kwargs == {
            "source_id": "src-1", "limit": 25, "offset": 50, "query": "login", "status": "Open",
        }
        assert json.loads(response.json_payload) == spy.answer

    @pytest.mark.asyncio
    async def test_a_ticket_detail_is_read_on_the_reader_s_line(self, monkeypatch: pytest.MonkeyPatch) -> None:
        spy = _Spy({"external_id": "42"})
        monkeypatch.setattr(tickets, "get_ticket_detail", spy)

        await _servicer().get_ticket_detail(TicketDetailRequest(
            project_id=PID, external_id="42", caller_user_id="u-1", branch="feat/x", repo_id="r1",
            task_id="t-1",
        ))

        (args, kwargs), = spy.calls
        assert args[1:] == (PID, "42")
        assert kwargs["caller_user_id"] == "u-1"
        assert kwargs["line"] == visibility.ReaderLine(branch="feat/x", repo_id="r1", task_id="t-1")


class TestTheLineReconcile:
    @pytest.mark.asyncio
    async def test_the_base_line_reconciles_in_the_project_scope(self, monkeypatch: pytest.MonkeyPatch) -> None:
        spy = _Spy({"opened": 0, "closed": 0})
        monkeypatch.setattr(edge_versioning, "reconcile_edges", spy)

        await _servicer().reconcile_edge_versions(ReconcileEdgeVersionsRequest(project_id=PID))

        (args, _kwargs), = spy.calls
        assert args[1] == PID

    @pytest.mark.asyncio
    async def test_a_branch_reconciles_in_its_own_overlay_scope(self, monkeypatch: pytest.MonkeyPatch) -> None:
        spy = _Spy({"opened": 0, "closed": 0})
        monkeypatch.setattr(edge_versioning, "reconcile_edges", spy)

        response = await _servicer().reconcile_edge_versions(ReconcileEdgeVersionsRequest(
            project_id=PID, branch="feat/x", repo_id="r1",
        ))

        (args, _kwargs), = spy.calls
        assert args[1] == overlay_project_id(PID, branch_overlay_key("r1", "feat/x"))
        assert args[1] != PID
        assert json.loads(response.json_payload)["branch"] == "feat/x"
