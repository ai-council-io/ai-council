"""Two tickets, one note: the sweep re-arms both instead of maintaining the lie (AF-147).

Postgres is authoritative for distillation state, and two ``ticket_record`` rows carrying
the same ``knowledge_fqn`` is a provable statement that one ticket's distillation
overwrote another's — the live 10599/10622 pair. Until this ran, the sweep read those two
rows and dutifully re-asserted BOTH ``DISTILLED_FROM`` edges every pass, so the
contradiction was not decaying, it was being maintained.

Both rows are re-armed. Which of them owns the surviving body cannot be told from here —
the title says one ticket and the tags say another, and one model wrote both in one pass.
Re-distilling both costs two agent runs; picking a winner destroys the loser a second
time. The write path now keeps them in separate slots, so the retry cannot repeat it.

``knowledge_fqn`` is cleared with the status, and that is the load-bearing half: leaving
it would let the reconcile immediately re-assert the edge this is undoing. The reconcile reads
its records from state-service AFTER this runs, so it finds them ``pending``; that ordering is
pinned end to end in ``test_a_ticket_sweep_is_bounded.py``.

Which records share a note is state-service's answer (``ListSharedDistillNotes``, one
``GROUP BY`` — ADR-174), so the cases "not distilled" and "no note at all" are its to exclude,
and they are pinned on PostgreSQL in
``tests/integration/test_a_ticket_source_is_read_by_slices_postgres.py``.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from ai_council_proto.ai_council.state.v1 import TicketRecord
from grpclib import GRPCError, Status
from orchestrator_service.activities.ticket_source_poll import (
    TicketSourceToPoll,
    _rearm_shared_distill_notes,
)


def _source() -> TicketSourceToPoll:
    return TicketSourceToPoll(
        source_id="s1", project_id="p1", owner_id="u1", provider="redmine",
        base_url="http://redmine", project_identifier="corefy",
    )


def _record(external_id: str, knowledge_fqn: str, status: str = "distilled") -> TicketRecord:
    return TicketRecord(
        source_id="s1",
        external_id=external_id,
        fingerprint=f"fp-{external_id}",
        subject=f"subject {external_id}",
        distill_status=status,
        knowledge_fqn=knowledge_fqn,
        graph_fqn=f"ticket/redmine/{external_id}",
    )


def _written(stub: Any) -> list[TicketRecord]:  # noqa: ANN401 — the AsyncMock stub
    return [call.args[0].record for call in stub.upsert_ticket_record.await_args_list]


def _state(*shared: TicketRecord, error: Exception | None = None) -> AsyncMock:
    """state-service answering ``ListSharedDistillNotes`` with ``shared``."""
    stub = AsyncMock()
    stub.list_shared_distill_notes = AsyncMock(
        side_effect=error, return_value=SimpleNamespace(records=list(shared)),
    )
    return stub


@pytest.mark.asyncio
class TestTheLivePair:
    async def test_both_tickets_are_re_armed(self) -> None:
        stub = _state(
            _record("10599", "p::knowledge/note/shared"),
            _record("10622", "p::knowledge/note/shared"),
        )

        rearmed = await _rearm_shared_distill_notes(_source(), stub)

        assert sorted(rearmed) == ["10599", "10622"]
        assert [r.distill_status for r in _written(stub)] == ["pending", "pending"]

    async def test_the_shared_entry_is_unhooked_from_both_records(self) -> None:
        """The load-bearing half: leaving the FQN lets the reconcile re-assert the edge."""
        stub = _state(
            _record("10599", "p::knowledge/note/shared"),
            _record("10622", "p::knowledge/note/shared"),
        )

        await _rearm_shared_distill_notes(_source(), stub)

        assert all(not r.knowledge_fqn for r in _written(stub))

    async def test_the_watermark_survives_the_re_arm(self) -> None:
        """`UpsertTicketRecord` REPLACES the row — a partial write loses the sync state."""
        records = [_record("1", "shared"), _record("2", "shared")]
        stub = _state(*records)

        await _rearm_shared_distill_notes(_source(), stub)

        for written, original in zip(_written(stub), records, strict=True):
            assert written.fingerprint == original.fingerprint
            assert written.graph_fqn == original.graph_fqn
            assert written.subject == original.subject

    async def test_the_reason_names_the_other_ticket(self) -> None:
        stub = _state(_record("10599", "shared"), _record("10622", "shared"))
        await _rearm_shared_distill_notes(_source(), stub)

        errors = [r.distill_error for r in _written(stub)]
        assert "10622" in errors[0] and "10599" in errors[1]


@pytest.mark.asyncio
class TestWhatMustNotBeTouched:
    async def test_a_healthy_base_writes_nothing(self) -> None:
        """The control case — the sweep runs on every binding, every pass."""
        stub = _state()

        assert await _rearm_shared_distill_notes(_source(), stub) == []
        stub.upsert_ticket_record.assert_not_awaited()

    async def test_a_question_state_service_could_not_answer_changes_nothing(self) -> None:
        """Best-effort like the rest of the advisory tail: the next sweep asks again."""
        stub = _state(error=GRPCError(Status.UNAVAILABLE, "state-service is down"))

        assert await _rearm_shared_distill_notes(_source(), stub) == []
        stub.upsert_ticket_record.assert_not_awaited()
