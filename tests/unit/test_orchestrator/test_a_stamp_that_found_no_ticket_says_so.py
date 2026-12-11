"""A distill stamp that found no ticket node says so in the log.

The stamp is `existing_only` (ADR-190, amendment 2026-10-01): on a missing node it writes nothing,
by design, so that it never leaves a "(no subject)" husk behind. That makes it a mechanism allowed
to stay quiet, and its quiet proves nothing. The one place the shortfall is visible is the count the
graph answers, and these tests hold that the reconcile and the advance read it out loud. The graph
double counts a stamp only when its node exists, as graph-service does.

Live on the stand the warning had no case to fire on: the missing tickets still had their husks,
which are `:Ticket` nodes too, so the stamp found them.
"""

from __future__ import annotations

import logging
from unittest.mock import AsyncMock, MagicMock

import pytest
from orchestrator_service.activities import ticket_source_poll as mod
from orchestrator_service.activities.ticket_source_poll import (
    advance_ticket_distill,
    sync_ticket_source,
)

from tests.graph_batch_doubles import GraphServer
from tests.unit.test_orchestrator.test_ticket_source_poll import (
    _SOURCE,
    _install,
    _patch_state_stub,
    _stored,
    _summary,
)

_FOUND_NOTHING = "found nothing to mark"


async def _reconcile(monkeypatch: pytest.MonkeyPatch, existing: tuple[str, ...]) -> None:
    stored = [
        _stored("a", "fp-a", 100, graph_fqn="proj-1::ticket/redmine/a", knowledge_fqn="k-a"),
        _stored("b", "fp-b", 200, graph_fqn="proj-1::ticket/redmine/b", knowledge_fqn="k-b"),
    ]
    summaries = [_summary("a", "rev:100", 100), _summary("b", "rev:200", 200)]
    _, _, graph_stub = _install(
        monkeypatch, summaries=summaries, stored=stored, get_ticket=AsyncMock(),
    )
    graph_stub.batch_upsert = AsyncMock(side_effect=GraphServer(existing=existing).batch_upsert)
    await sync_ticket_source(_SOURCE)


async def test_a_reconcile_that_stamped_fewer_nodes_than_records_warns(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING, logger=mod.__name__):
        await _reconcile(monkeypatch, existing=("proj-1::ticket/redmine/a",))

    (warning,) = [r.getMessage() for r in caplog.records if _FOUND_NOTHING in r.getMessage()]
    assert "1 of 2 distilled tickets" in warning
    assert _SOURCE.source_id in warning


async def test_control_a_reconcile_that_found_every_node_is_quiet(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING, logger=mod.__name__):
        await _reconcile(
            monkeypatch, existing=("proj-1::ticket/redmine/a", "proj-1::ticket/redmine/b"),
        )

    assert not [r for r in caplog.records if _FOUND_NOTHING in r.getMessage()]


async def _advance(monkeypatch: pytest.MonkeyPatch, existing: tuple[str, ...]) -> MagicMock:
    stub = MagicMock()
    stub.upsert_ticket_record = AsyncMock()
    stub.batch_upsert = AsyncMock(side_effect=GraphServer(existing=existing).batch_upsert)
    _patch_state_stub(monkeypatch, stub)
    await advance_ticket_distill(
        "bind-1", "101", "fp-101", "Fix login", 1700, "proj::ticket/redmine/101",
        "proj::knowledge/note/abc",
    )
    return stub


async def test_an_advance_whose_ticket_has_no_node_records_it_and_warns(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING, logger=mod.__name__):
        stub = await _advance(monkeypatch, existing=("proj::knowledge/note/abc",))

    # Postgres is the authority and still advances; the graph is the half that could not.
    assert stub.upsert_ticket_record.call_args.args[0].record.distill_status == "distilled"
    (warning,) = [r.getMessage() for r in caplog.records if _FOUND_NOTHING in r.getMessage()]
    assert "proj::ticket/redmine/101" in warning


async def test_control_an_advance_whose_ticket_has_its_node_is_quiet(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING, logger=mod.__name__):
        await _advance(
            monkeypatch, existing=("proj::ticket/redmine/101", "proj::knowledge/note/abc"),
        )

    assert not [r for r in caplog.records if _FOUND_NOTHING in r.getMessage()]
