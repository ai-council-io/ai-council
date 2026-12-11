"""Tests for the durable persistence outbox (rock-solid tokens, phase 2).

Cover the two halves of the durability guarantee:
* :class:`PersistenceOutbox` — fsync-durable FIFO queue that survives a reopen
  (crash recovery), with delete-on-ack.
* :class:`OutboxWriter` — drains in FIFO order; retries transient failures
  without loss; drops terminal failures loudly; never silently loses a row.
"""
from __future__ import annotations

from typing import Any

import pytest
from claude_bridge.outbox import (
    OutboxRecord,
    OutboxWriter,
    PersistenceOutbox,
    ProcessingPersistError,
    TerminalPersistError,
    TransientPersistError,
)


def _make(tmp_path: Any) -> PersistenceOutbox:  # noqa: ANN401
    return PersistenceOutbox(tmp_path / "outbox.db")


async def _enq(outbox: PersistenceOutbox, kind: str, turn_seq: int) -> None:
    await outbox.enqueue(
        conversation_id="c1", user_id="u1", company_id="co-1", writer_role="user",
        role="assistant", kind=kind, content=kind, prompt_request_id="req-1", turn_seq=turn_seq,
    )


# --------------------------------------------------------------------------- #
# PersistenceOutbox                                                            #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_enqueue_peek_fifo_and_ack(tmp_path: Any) -> None:  # noqa: ANN401
    ob = _make(tmp_path)
    await _enq(ob, "user_message", 0)
    await _enq(ob, "assistant_text", 1)
    rows = await ob.peek()
    assert [r.kind for r in rows] == ["user_message", "assistant_text"]
    assert await ob.count() == 2
    await ob.ack(rows[0].id)
    assert [r.kind for r in await ob.peek()] == ["assistant_text"]
    await ob.close()


@pytest.mark.asyncio
async def test_payload_and_attachments_roundtrip(tmp_path: Any) -> None:  # noqa: ANN401
    ob = _make(tmp_path)
    await ob.enqueue(
        conversation_id="c1", user_id="u1", company_id="co-1", writer_role="user",
        role="assistant", kind="tool_start",
        payload={"tool": "Read", "input": {"path": "x"}},
        attachments=[{"name": "a.png"}], prompt_request_id="req-1", turn_seq=2,
    )
    (row,) = await ob.peek()
    assert row.payload == {"tool": "Read", "input": {"path": "x"}}
    assert row.attachments == [{"name": "a.png"}]
    await ob.close()


def test_unopenable_path_raises_clear_actionable_error() -> None:
    # A non-writable location must surface an actionable RuntimeError (pointing
    # at AI_COUNCIL_BRIDGE_WAL_PATH), NOT a raw sqlite "unable to open" traceback
    # that crashes bridge startup (the regression that broke a real launch).
    with pytest.raises(RuntimeError, match="AI_COUNCIL_BRIDGE_WAL_PATH"):
        PersistenceOutbox("/this-dir-cannot-be-created-by-an-unprivileged-user/outbox.db")


def test_outbox_file_is_owner_only(tmp_path: Any) -> None:  # noqa: ANN401
    # Chat content rests in the WAL until delivered — it must not be world/group
    # readable on a shared host.
    db = tmp_path / "outbox.db"
    PersistenceOutbox(db)
    assert (db.stat().st_mode & 0o077) == 0, oct(db.stat().st_mode)


@pytest.mark.asyncio
async def test_durable_across_reopen_crash_recovery(tmp_path: Any) -> None:  # noqa: ANN401
    ob = _make(tmp_path)
    await _enq(ob, "user_message", 0)
    await _enq(ob, "assistant_text", 1)
    await ob.close()  # simulate process exit

    reopened = PersistenceOutbox(tmp_path / "outbox.db")
    rows = await reopened.peek()
    assert [r.kind for r in rows] == ["user_message", "assistant_text"]
    await reopened.close()


# --------------------------------------------------------------------------- #
# OutboxWriter                                                                 #
# --------------------------------------------------------------------------- #


class _Deliver:
    """Programmable delivery double: records sends; can fail by record id seq."""

    def __init__(self) -> None:
        self.delivered: list[OutboxRecord] = []
        self._fail_transient_times: dict[str, int] = {}
        self._fail_processing_times: dict[str, int] = {}
        self._terminal_kinds: set[str] = set()

    def fail_transient(self, kind: str, times: int) -> None:
        self._fail_transient_times[kind] = times

    def fail_processing(self, kind: str, times: int) -> None:
        # Simulate a gateway 500 (reachable but errored on this row) `times`.
        self._fail_processing_times[kind] = times

    def terminal(self, kind: str) -> None:
        self._terminal_kinds.add(kind)

    async def __call__(self, rec: OutboxRecord) -> None:
        if rec.kind in self._terminal_kinds:
            raise TerminalPersistError(f"gone: {rec.kind}")
        proc_remaining = self._fail_processing_times.get(rec.kind, 0)
        if proc_remaining > 0:
            self._fail_processing_times[rec.kind] = proc_remaining - 1
            raise ProcessingPersistError(f"gateway 500: {rec.kind}")
        remaining = self._fail_transient_times.get(rec.kind, 0)
        if remaining > 0:
            self._fail_transient_times[rec.kind] = remaining - 1
            raise TransientPersistError(f"blip: {rec.kind}")
        self.delivered.append(rec)


def _writer(ob: PersistenceOutbox, deliver: _Deliver, **kw: Any) -> OutboxWriter:  # noqa: ANN401
    return OutboxWriter(ob, deliver, base_backoff=0.001, max_backoff=0.005, **kw)


@pytest.mark.asyncio
async def test_writer_drains_all_in_order(tmp_path: Any) -> None:  # noqa: ANN401
    ob = _make(tmp_path)
    await _enq(ob, "user_message", 0)
    await _enq(ob, "assistant_text", 1)
    await _enq(ob, "turn_complete", 2)
    deliver = _Deliver()
    writer = _writer(ob, deliver)
    while await ob.count() > 0:
        await writer._drain_once()  # noqa: SLF001
    assert [r.turn_seq for r in deliver.delivered] == [0, 1, 2]
    assert await ob.count() == 0
    await ob.close()


@pytest.mark.asyncio
async def test_writer_retries_transient_without_loss(tmp_path: Any) -> None:  # noqa: ANN401
    ob = _make(tmp_path)
    await _enq(ob, "assistant_text", 1)
    deliver = _Deliver()
    deliver.fail_transient("assistant_text", times=3)  # fail 3x then succeed
    writer = _writer(ob, deliver)
    # Each _drain_once on a transient head bumps + returns; loop until delivered.
    for _ in range(10):
        await writer._drain_once()  # noqa: SLF001
        if await ob.count() == 0:
            break
    assert [r.kind for r in deliver.delivered] == ["assistant_text"]
    assert await ob.count() == 0  # delivered, removed — never lost
    await ob.close()


@pytest.mark.asyncio
async def test_writer_drops_terminal_loudly_and_continues(tmp_path: Any) -> None:  # noqa: ANN401
    ob = _make(tmp_path)
    await _enq(ob, "user_message", 0)      # terminal (conversation gone)
    await _enq(ob, "assistant_text", 1)    # should still deliver after the drop
    deliver = _Deliver()
    deliver.terminal("user_message")
    dropped: list[tuple[str, str]] = []
    writer = _writer(ob, deliver, on_drop=lambda r, why: dropped.append((r.kind, why)))
    while await ob.count() > 0:
        await writer._drain_once()  # noqa: SLF001
    assert dropped == [("user_message", "gone: user_message")]  # loud, not silent
    assert [r.kind for r in deliver.delivered] == ["assistant_text"]
    assert await ob.count() == 0
    await ob.close()


@pytest.mark.asyncio
async def test_transient_head_blocks_ordering(tmp_path: Any) -> None:  # noqa: ANN401
    # A transient failure on the head must NOT let later rows jump ahead.
    ob = _make(tmp_path)
    await _enq(ob, "user_message", 0)
    await _enq(ob, "assistant_text", 1)
    deliver = _Deliver()
    deliver.fail_transient("user_message", times=2)
    writer = _writer(ob, deliver)
    await writer._drain_once()  # noqa: SLF001 — head fails, returns, nothing delivered
    assert deliver.delivered == []
    while await ob.count() > 0:
        await writer._drain_once()  # noqa: SLF001
    # Once the head clears, order is preserved.
    assert [r.turn_seq for r in deliver.delivered] == [0, 1]
    await ob.close()


@pytest.mark.asyncio
async def test_resend_after_crash_between_send_and_ack(tmp_path: Any) -> None:  # noqa: ANN401
    # Simulate: deliver succeeded but the process died before ack. On restart
    # the row is still queued and is re-delivered (state-service idempotency
    # makes the duplicate a no-op — covered by the integration test).
    ob = _make(tmp_path)
    await _enq(ob, "assistant_text", 1)
    (rec,) = await ob.peek()
    # "deliver succeeded" but we crash before ack → reopen, row persists.
    await ob.close()
    reopened = PersistenceOutbox(tmp_path / "outbox.db")
    deliver = _Deliver()
    writer = _writer(reopened, deliver)
    await writer._drain_once()  # noqa: SLF001
    assert [r.turn_seq for r in deliver.delivered] == [1]  # re-delivered, not lost
    await reopened.close()


class _CapLog:
    def __init__(self) -> None:
        self.errors: list[str] = []
        self.warnings: list[str] = []

    def error(self, msg: str, *args: Any) -> None:  # noqa: ANN401
        self.errors.append(msg % args if args else msg)

    def warning(self, msg: str, *args: Any) -> None:  # noqa: ANN401
        self.warnings.append(msg % args if args else msg)


@pytest.mark.asyncio
async def test_stuck_backlog_escalates_to_error_without_losing_rows(tmp_path: Any) -> None:  # noqa: ANN401
    # A persistently-failing head (gateway down for a while / secret mismatch)
    # must become LOUD (alertable ERROR), not a quiet WARNING loop — while the
    # rows stay durably queued (never dropped).
    ob = _make(tmp_path)
    await _enq(ob, "assistant_text", 1)
    deliver = _Deliver()
    deliver.fail_transient("assistant_text", times=100)  # never succeeds
    log = _CapLog()
    writer = OutboxWriter(
        ob, deliver, base_backoff=0.001, max_backoff=0.005,
        escalate_after=3, log=log,
    )
    for _ in range(3):
        await writer._drain_once()  # noqa: SLF001
    assert any("NOT draining" in e for e in log.errors)  # escalated, alertable
    assert await ob.count() == 1  # durably queued — never lost
    await ob.close()


# --------------------------------------------------------------------------- #
# Poison-row quarantine (ProcessingPersistError → dead-letter)                 #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_poison_row_quarantined_after_n_and_queue_advances(tmp_path: Any) -> None:  # noqa: ANN401
    # The incident: a tool_result that inlined binary (U+0000) makes the gateway
    # return 500 forever. Under strict FIFO that one row froze persistence for
    # EVERY chat behind it. After quarantine_after tries it must be moved to the
    # dead-letter table and the queue must drain the rest.
    ob = _make(tmp_path)
    await _enq(ob, "tool_result", 1)     # poison head — 500s forever
    await _enq(ob, "assistant_text", 2)  # the real answer, stuck behind it
    deliver = _Deliver()
    deliver.fail_processing("tool_result", times=1000)  # never recovers
    log = _CapLog()
    quarantined: list[tuple[str, str]] = []
    writer = OutboxWriter(
        ob, deliver, base_backoff=0.001, max_backoff=0.005,
        quarantine_after=3, log=log,
        on_quarantine=lambda r, why: quarantined.append((r.kind, why)),
    )
    while await ob.count() > 0:
        await writer._drain_once()  # noqa: SLF001
    # Poison row quarantined (not delivered), real answer delivered after it.
    assert [r.kind for r in deliver.delivered] == ["assistant_text"]
    assert quarantined and quarantined[0][0] == "tool_result"
    assert any("QUARANTINED" in e for e in log.errors)  # loud + alertable
    # Preserved in dead-letter, NOT silently lost.
    assert await ob.dead_count() == 1
    await ob.close()


@pytest.mark.asyncio
async def test_processing_error_recovers_before_quarantine(tmp_path: Any) -> None:  # noqa: ANN401
    # A genuine transient state-service blip (a few 500s, then OK) must be
    # retried and delivered — NOT quarantined as poison.
    ob = _make(tmp_path)
    await _enq(ob, "assistant_text", 1)
    deliver = _Deliver()
    deliver.fail_processing("assistant_text", times=2)  # recovers on the 3rd try
    writer = OutboxWriter(
        ob, deliver, base_backoff=0.001, max_backoff=0.005, quarantine_after=5,
    )
    for _ in range(10):
        await writer._drain_once()  # noqa: SLF001
        if await ob.count() == 0:
            break
    assert [r.kind for r in deliver.delivered] == ["assistant_text"]
    assert await ob.dead_count() == 0  # never quarantined — it recovered
    await ob.close()


@pytest.mark.asyncio
async def test_plain_transient_is_never_quarantined(tmp_path: Any) -> None:  # noqa: ANN401
    # A pure outage (network/502/503/504 → TransientPersistError) is NOT poison:
    # nothing can persist during an outage, so the head must be retried forever,
    # never quarantined. Guards against quarantining the whole queue in an outage.
    ob = _make(tmp_path)
    await _enq(ob, "assistant_text", 1)
    deliver = _Deliver()
    deliver.fail_transient("assistant_text", times=1000)  # outage never clears
    writer = OutboxWriter(
        ob, deliver, base_backoff=0.001, max_backoff=0.005, quarantine_after=3,
    )
    for _ in range(10):
        await writer._drain_once()  # noqa: SLF001
    assert deliver.delivered == []
    assert await ob.dead_count() == 0   # outage ≠ poison — never dead-lettered
    assert await ob.count() == 1        # still durably queued, awaiting recovery
    await ob.close()


@pytest.mark.asyncio
async def test_dead_rows_survive_reopen(tmp_path: Any) -> None:  # noqa: ANN401
    # Quarantined rows are durable: a bridge restart must still find them in the
    # dead-letter table (for inspection / manual replay), never lose them.
    ob = _make(tmp_path)
    await _enq(ob, "tool_result", 1)
    deliver = _Deliver()
    deliver.fail_processing("tool_result", times=1000)
    writer = OutboxWriter(
        ob, deliver, base_backoff=0.001, max_backoff=0.005, quarantine_after=2,
    )
    while await ob.count() > 0:
        await writer._drain_once()  # noqa: SLF001
    assert await ob.dead_count() == 1
    await ob.close()

    reopened = PersistenceOutbox(tmp_path / "outbox.db")
    assert await reopened.dead_count() == 1  # durable across restart
    await reopened.close()


# --------------------------------------------------------------------------- #
# Who a row is written as (ADR-120)                                            #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_a_row_keeps_who_it_is_written_as(tmp_path: Any) -> None:  # noqa: ANN401
    """The tenant and the role are delivered with the row: the session that wrote it may be
    gone by the time it is sent, and a token without them reads as a member of no company."""
    ob = _make(tmp_path)
    await ob.enqueue(
        conversation_id="c1", user_id="u1", company_id="co-9", writer_role="admin",
        role="assistant", kind="assistant_text", prompt_request_id="r", turn_seq=1,
    )
    (row,) = await ob.peek()
    assert (row.user_id, row.company_id, row.writer_role, row.role) == ("u1", "co-9", "admin", "assistant")
    await ob.close()


@pytest.mark.asyncio
async def test_an_outbox_from_before_the_tenant_columns_opens_and_keeps_its_rows(tmp_path: Any) -> None:  # noqa: ANN401
    """A queue written by an older bridge is still on disk after the upgrade, rows and all."""
    import sqlite3

    path = tmp_path / "outbox.db"
    conn = sqlite3.connect(str(path))
    conn.executescript(
        "CREATE TABLE pending_rows (id INTEGER PRIMARY KEY AUTOINCREMENT, conversation_id TEXT NOT NULL,"
        " user_id TEXT NOT NULL, role TEXT NOT NULL, kind TEXT NOT NULL, content TEXT NOT NULL DEFAULT '',"
        " payload_json TEXT, attachments_json TEXT, prompt_request_id TEXT NOT NULL,"
        " turn_seq INTEGER NOT NULL, attempts INTEGER NOT NULL DEFAULT 0);"
        "CREATE TABLE dead_rows (id INTEGER PRIMARY KEY, conversation_id TEXT NOT NULL,"
        " user_id TEXT NOT NULL, role TEXT NOT NULL, kind TEXT NOT NULL, content TEXT NOT NULL DEFAULT '',"
        " payload_json TEXT, attachments_json TEXT, prompt_request_id TEXT NOT NULL,"
        " turn_seq INTEGER NOT NULL, attempts INTEGER NOT NULL, reason TEXT,"
        " dead_at TEXT NOT NULL DEFAULT (datetime('now')));"
        "INSERT INTO pending_rows (conversation_id, user_id, role, kind, prompt_request_id, turn_seq)"
        " VALUES ('c-old', 'u-old', 'user', 'user_message', 'r-old', 0);",
    )
    conn.commit()
    conn.close()

    ob = PersistenceOutbox(path)
    (old,) = await ob.peek()
    assert (old.conversation_id, old.company_id, old.writer_role) == ("c-old", "", "user")
    await ob.enqueue(
        conversation_id="c-new", user_id="u1", company_id="co-1", writer_role="user",
        role="user", kind="user_message", prompt_request_id="r-new", turn_seq=0,
    )
    assert [r.company_id for r in await ob.peek()] == ["", "co-1"]
    await ob.quarantine(old.id, "poison")
    assert await ob.dead_count() == 1
    await ob.close()


@pytest.mark.asyncio
async def test_a_quarantined_row_keeps_who_it_was_written_as(tmp_path: Any) -> None:  # noqa: ANN401
    import sqlite3

    ob = _make(tmp_path)
    await ob.enqueue(
        conversation_id="c1", user_id="u1", company_id="co-3", writer_role="admin",
        role="assistant", kind="assistant_text", prompt_request_id="r", turn_seq=1,
    )
    (row,) = await ob.peek()
    await ob.quarantine(row.id, "poison")
    await ob.close()
    conn = sqlite3.connect(str(tmp_path / "outbox.db"))
    assert conn.execute("SELECT company_id, writer_role FROM dead_rows").fetchall() == [("co-3", "admin")]
    conn.close()
