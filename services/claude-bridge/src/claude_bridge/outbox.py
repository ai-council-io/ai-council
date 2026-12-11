"""Durable persistence outbox for conversation rows (rock-solid tokens, phase 2).

The claude-bridge used to persist chat history best-effort: a single failed
HTTP call dropped the row silently. This module makes persistence **durable and
at-least-once** so a turn is never silently lost:

* Every row is written to a local SQLite queue with ``synchronous=FULL`` (fsync
  on commit) BEFORE it is considered accepted — it survives a bridge crash.
* A background :class:`OutboxWriter` drains the queue in FIFO order, retrying
  transient failures with backoff until the api-gateway confirms the write.
* A row leaves the queue only on a confirmed success or a *terminal* rejection
  (a conversation that no longer exists / a malformed row) — and a terminal drop
  is always surfaced loudly, never silent.
* Idempotency (state-service migration 031, keyed on conversation_id +
  prompt_request_id + kind + turn_seq) makes a re-send after a crash-between-
  send-and-ack exactly-once.

The credential is NEVER persisted: the writer mints a fresh token per delivery
attempt. The outbox stores the row and WHO it is written as — the user, their active
company and their platform role, identity rather than credential. All three are needed:
the gateway reads the tenant and the role off the token, and a token minted from
``user_id`` alone reads as a member of no company, which every tenant-scoped gate
refuses (ADR-120; measured 2026-09-21 — every row of a member's turn was dropped).
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import sqlite3
import threading
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any


# Sent by the bridge-provided delivery callable to tell the writer how to react.
class TransientPersistError(Exception):
    """Delivery failed but may succeed later (network outage, 502/503/504,
    gateway restart, auth blip). The row stays queued and is retried with
    backoff until it lands — never lost, never advanced past."""


class ProcessingPersistError(TransientPersistError):
    """The gateway is REACHABLE but returned a definitive server error (500)
    while processing THIS row.

    Distinct from a plain transient outage: a transient state-service blip
    recovers within a few retries, but a *poison* row (content PostgreSQL can
    never store — e.g. a tool result that inlined binary with a U+0000 byte)
    will fail forever. Retried a bounded number of times (``quarantine_after``);
    once exhausted the row is moved to the dead-letter table and the queue
    ADVANCES, so one poison row can never wedge the strict-FIFO backlog and
    freeze persistence for every conversation behind it. The data is preserved
    in ``dead_rows`` (never silently lost) and the quarantine is logged loudly.

    Subclasses :class:`TransientPersistError` so any handler that does not care
    about the distinction still treats it as retryable."""


class TerminalPersistError(Exception):
    """Delivery can never succeed for this row (the conversation no longer
    exists, or the row is malformed). Retrying is pointless; the row is dropped
    AND the drop is surfaced loudly — never a silent loss."""


@dataclass(frozen=True)
class OutboxRecord:
    """One conversation row awaiting durable delivery."""

    id: int
    conversation_id: str
    user_id: str
    # Who the row is written as, besides ``user_id`` (see the module docstring). ``role`` below
    # is the MESSAGE's role (user / assistant); ``writer_role`` is the writer's platform role.
    company_id: str
    writer_role: str
    role: str
    kind: str
    content: str
    payload: dict[str, Any] | None
    attachments: list[Any] | None
    prompt_request_id: str
    turn_seq: int
    attempts: int


_SCHEMA = """
CREATE TABLE IF NOT EXISTS pending_rows (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id   TEXT NOT NULL,
    user_id           TEXT NOT NULL,
    role              TEXT NOT NULL,
    kind              TEXT NOT NULL,
    content           TEXT NOT NULL DEFAULT '',
    payload_json      TEXT,
    attachments_json  TEXT,
    prompt_request_id TEXT NOT NULL,
    turn_seq          INTEGER NOT NULL,
    attempts          INTEGER NOT NULL DEFAULT 0,
    company_id        TEXT NOT NULL DEFAULT '',
    writer_role       TEXT NOT NULL DEFAULT 'user'
);
-- Dead-letter: a row that kept failing with a definitive server error (a
-- poison row the gateway can never persist) is moved here so it stops wedging
-- the live FIFO. Preserved verbatim (never silently lost) for inspection /
-- manual replay; ``reason`` and ``dead_at`` record why and when.
CREATE TABLE IF NOT EXISTS dead_rows (
    id                INTEGER PRIMARY KEY,
    conversation_id   TEXT NOT NULL,
    user_id           TEXT NOT NULL,
    role              TEXT NOT NULL,
    kind              TEXT NOT NULL,
    content           TEXT NOT NULL DEFAULT '',
    payload_json      TEXT,
    attachments_json  TEXT,
    prompt_request_id TEXT NOT NULL,
    turn_seq          INTEGER NOT NULL,
    attempts          INTEGER NOT NULL,
    reason            TEXT,
    dead_at           TEXT NOT NULL DEFAULT (datetime('now')),
    company_id        TEXT NOT NULL DEFAULT '',
    writer_role       TEXT NOT NULL DEFAULT 'user'
);
"""

# Columns added after the first release of the queue. ``CREATE TABLE IF NOT EXISTS`` leaves an
# existing file's tables as they were, so an outbox written by an older bridge gets them here —
# its queued rows read back with no tenant and the plain-member role, which is what they were
# delivered as before.
_ADDED_COLUMNS = (
    ("company_id", "TEXT NOT NULL DEFAULT ''"),
    ("writer_role", "TEXT NOT NULL DEFAULT 'user'"),
)


def _add_missing_columns(conn: sqlite3.Connection) -> None:
    for table in ("pending_rows", "dead_rows"):
        have = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        for name, declaration in _ADDED_COLUMNS:
            if name not in have:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {declaration}")


class PersistenceOutbox:
    """A durable, FIFO, fsync-on-commit local queue of conversation rows.

    SQLite IS the write-ahead log: ``synchronous=FULL`` guarantees a committed
    row survives a crash; the autoincrement ``id`` preserves enqueue order;
    delete-on-ack is a single transactional statement. Crash recovery is
    implicit — on restart the pending rows are simply still here.

    Connection is shared across the enqueue path (stream loop) and the drain
    path (writer task); a lock serialises access and every blocking call is run
    off the event loop via :func:`asyncio.to_thread`.
    """

    def __init__(self, db_path: str | Path) -> None:
        path = Path(db_path)
        self._lock = threading.Lock()
        try:
            if str(path) != ":memory:":
                path.parent.mkdir(parents=True, exist_ok=True)
            self._conn = sqlite3.connect(str(path), check_same_thread=False)
            # WAL journal + FULL sync: durable (fsync at each commit) without the
            # rollback-journal's double-write cost. Row volume is low (a few per
            # turn), so fsync-per-commit is comfortably affordable.
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=FULL")
            self._conn.executescript(_SCHEMA)
            _add_missing_columns(self._conn)
            self._conn.commit()
            if str(path) != ":memory:":
                # Chat content sits here at rest until delivered — restrict to the
                # owner (files are created with the process umask, often 0644).
                # Done after the schema commit so the -wal/-shm sidecars exist.
                for p in (path, Path(f"{path}-wal"), Path(f"{path}-shm")):
                    with contextlib.suppress(OSError):
                        if p.exists():
                            p.chmod(0o600)
        except (OSError, sqlite3.Error) as exc:
            # Turn a raw "unable to open database file" into an actionable error:
            # the most common cause is a non-writable default dir (e.g. a
            # root-owned ~/.ai-council from Docker mounts). Never a bare traceback.
            msg = (
                f"cannot open the persistence outbox at {path!s}: {exc}. "
                "Set AI_COUNCIL_BRIDGE_WAL_PATH to a writable, durable path "
                "(the bridge runs as the host user, so the directory must be "
                "user-owned — not a root-owned Docker mount)."
            )
            raise RuntimeError(msg) from exc

    # -- sync core (always called under the lock, off-loop) -------------------

    def _enqueue(  # noqa: PLR0913 — one keyword per column of the row
        self, *, conversation_id: str, user_id: str, company_id: str, writer_role: str,
        role: str, kind: str, content: str, payload: dict[str, Any] | None,
        attachments: list[Any] | None, prompt_request_id: str, turn_seq: int,
    ) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO pending_rows (conversation_id, user_id, company_id, "
                "writer_role, role, kind, content, payload_json, attachments_json, "
                "prompt_request_id, turn_seq) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    conversation_id, user_id, company_id, writer_role, role, kind, content,
                    json.dumps(payload) if payload is not None else None,
                    json.dumps(attachments) if attachments is not None else None,
                    prompt_request_id, turn_seq,
                ),
            )
            self._conn.commit()

    def _peek(self, limit: int) -> list[OutboxRecord]:
        with self._lock:
            cur = self._conn.execute(
                "SELECT id, conversation_id, user_id, role, kind, content, "
                "payload_json, attachments_json, prompt_request_id, turn_seq, attempts, "
                "company_id, writer_role FROM pending_rows ORDER BY id ASC LIMIT ?",
                (limit,),
            )
            rows = cur.fetchall()
        return [
            OutboxRecord(
                id=r[0], conversation_id=r[1], user_id=r[2], role=r[3], kind=r[4],
                content=r[5],
                payload=json.loads(r[6]) if r[6] is not None else None,
                attachments=json.loads(r[7]) if r[7] is not None else None,
                prompt_request_id=r[8], turn_seq=r[9], attempts=r[10],
                company_id=r[11], writer_role=r[12],
            )
            for r in rows
        ]

    def _ack(self, row_id: int) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM pending_rows WHERE id = ?", (row_id,))
            self._conn.commit()

    def _bump(self, row_id: int) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE pending_rows SET attempts = attempts + 1 WHERE id = ?",
                (row_id,),
            )
            self._conn.commit()

    def _count(self) -> int:
        with self._lock:
            cur = self._conn.execute("SELECT COUNT(*) FROM pending_rows")
            return int(cur.fetchone()[0])

    def _quarantine(self, row_id: int, reason: str) -> None:
        # Move the row from the live queue to the dead-letter table in one
        # transaction: copy then delete, so a crash mid-quarantine never both
        # loses it from pending_rows AND fails to record it in dead_rows.
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO dead_rows (id, conversation_id, user_id, "
                "company_id, writer_role, role, kind, content, payload_json, "
                "attachments_json, prompt_request_id, turn_seq, attempts, reason) "
                "SELECT id, conversation_id, user_id, company_id, writer_role, role, kind, "
                "content, payload_json, attachments_json, prompt_request_id, turn_seq, "
                "attempts, ? FROM pending_rows WHERE id = ?",
                (reason, row_id),
            )
            self._conn.execute("DELETE FROM pending_rows WHERE id = ?", (row_id,))
            self._conn.commit()

    def _dead_count(self) -> int:
        with self._lock:
            cur = self._conn.execute("SELECT COUNT(*) FROM dead_rows")
            return int(cur.fetchone()[0])

    def _close(self) -> None:
        with self._lock:
            self._conn.close()

    # -- async surface --------------------------------------------------------

    async def enqueue(  # noqa: PLR0913 — one keyword per column of the row
        self, *, conversation_id: str, user_id: str, company_id: str, writer_role: str,
        role: str, kind: str, content: str = "", payload: dict[str, Any] | None = None,
        attachments: list[Any] | None = None, prompt_request_id: str,
        turn_seq: int,
    ) -> None:
        """Durably record one row (fsync). Returns only once it is on disk.

        ``company_id`` and ``writer_role`` have no defaults on purpose: a producer that forgot
        them would queue a row the gateway later refuses, one delivery attempt away from here.
        """
        await asyncio.to_thread(
            self._enqueue,
            conversation_id=conversation_id, user_id=user_id, company_id=company_id,
            writer_role=writer_role, role=role, kind=kind,
            content=content, payload=payload, attachments=attachments,
            prompt_request_id=prompt_request_id, turn_seq=turn_seq,
        )

    async def peek(self, limit: int = 64) -> list[OutboxRecord]:
        return await asyncio.to_thread(self._peek, limit)

    async def ack(self, row_id: int) -> None:
        await asyncio.to_thread(self._ack, row_id)

    async def bump(self, row_id: int) -> None:
        await asyncio.to_thread(self._bump, row_id)

    async def count(self) -> int:
        return await asyncio.to_thread(self._count)

    async def quarantine(self, row_id: int, reason: str) -> None:
        """Move a poison row to the dead-letter table (preserved, not lost)."""
        await asyncio.to_thread(self._quarantine, row_id, reason)

    async def dead_count(self) -> int:
        return await asyncio.to_thread(self._dead_count)

    async def close(self) -> None:
        await asyncio.to_thread(self._close)


# Delivery callable: send one record (raises Transient/TerminalPersistError).
DeliverFn = Callable[[OutboxRecord], Awaitable[None]]
# Loud-failure sink for terminal drops: (record, reason).
DropFn = Callable[[OutboxRecord, str], None]


class OutboxWriter:
    """Background drainer: delivers queued rows in FIFO order, durably.

    Strict global FIFO with head retry: a transient failure (gateway down)
    blocks the head and everything behind it waits — correct, because during an
    outage nothing can be persisted anyway; when the gateway recovers, the whole
    backlog drains in order. A terminal failure at the head is dropped (loudly)
    so it can never wedge the queue.

    The head-of-line block is correct ONLY for a transient outage (every row
    would fail). A *poison* row — one the reachable gateway keeps rejecting with
    a definitive server error (500), e.g. content PostgreSQL can never store —
    must NOT block forever, or it freezes persistence for every conversation
    behind it. Such a row (signalled by :class:`ProcessingPersistError`) is
    retried up to ``quarantine_after`` times, then moved to the dead-letter
    table and the queue advances. The data is never silently lost: it is
    delivered, dropped terminally (``on_drop``), or quarantined (``on_quarantine``
    + a loud ERROR), preserved in ``dead_rows`` for inspection / manual replay.
    """

    def __init__(
        self,
        outbox: PersistenceOutbox,
        deliver: DeliverFn,
        *,
        on_drop: DropFn | None = None,
        on_quarantine: DropFn | None = None,
        log: Any = None,  # noqa: ANN401 — structlog/stdlib logger
        idle_sleep: float = 1.0,
        base_backoff: float = 0.5,
        max_backoff: float = 30.0,
        batch: int = 64,
        escalate_after: int = 5,
        quarantine_after: int = 25,
    ) -> None:
        self._outbox = outbox
        self._deliver = deliver
        self._on_drop = on_drop
        self._on_quarantine = on_quarantine
        self._log = log
        self._idle_sleep = idle_sleep
        self._base_backoff = base_backoff
        self._max_backoff = max_backoff
        self._batch = batch
        # Once the head row has failed this many times, the backlog is clearly
        # stuck (gateway unreachable for a while / a jwt_secret mismatch that
        # slipped past the readiness probe). Escalate from WARNING to ERROR so
        # it's alertable — the rows stay durably queued (never lost), but an
        # operator is told instead of a quiet retry loop hiding the problem.
        self._escalate_after = escalate_after
        # A row that keeps getting a definitive server error (500) from a
        # REACHABLE gateway this many times is poison: quarantined to the
        # dead-letter table so it can't wedge the FIFO. Sized well above a
        # genuine transient state-service blip (which recovers in a few tries).
        self._quarantine_after = quarantine_after
        self._wake = asyncio.Event()
        self._stop = False

    def notify(self) -> None:
        """Wake the writer immediately (called after an enqueue)."""
        self._wake.set()

    async def run(self) -> None:
        """Drain loop. Runs until cancelled / :meth:`stop`."""
        while not self._stop:
            drained_any = await self._drain_once()
            if drained_any:
                continue  # keep going while there is work
            # Idle: wait for a notify or a periodic re-check (retry backlog).
            self._wake.clear()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._wake.wait(), timeout=self._idle_sleep)

    async def _drain_once(self) -> bool:
        """Attempt the current backlog head-first. Returns True if it made
        progress (delivered or dropped at least one row)."""
        records = await self._outbox.peek(self._batch)
        if not records:
            return False
        progressed = False
        for rec in records:
            try:
                await self._deliver(rec)
            except TerminalPersistError as exc:
                self._drop(rec, str(exc))
                await self._outbox.ack(rec.id)
                progressed = True
                continue
            except ProcessingPersistError as exc:
                # The gateway is reachable but returned a definitive server error
                # (500) for THIS row. A transient state-service blip clears in a
                # few retries; a poison row never does. Bound the retries, then
                # quarantine to the dead-letter table and ADVANCE — so one
                # un-storable row can't wedge the FIFO and freeze persistence for
                # every conversation behind it. (Must precede the transient
                # handler below: ProcessingPersistError subclasses it.)
                attempt = rec.attempts + 1
                if attempt >= self._quarantine_after:
                    await self._outbox.quarantine(rec.id, str(exc))
                    self._quarantined(rec, attempt, str(exc))
                    progressed = True
                    continue
                await self._outbox.bump(rec.id)
                if self._log is not None:
                    self._log.warning(
                        "outbox processing error (attempt=%d/%d, kind=%s) — "
                        "quarantines if it persists: %s",
                        attempt, self._quarantine_after, rec.kind, exc,
                    )
                await asyncio.sleep(self._backoff(attempt))
                return progressed
            except (TransientPersistError, Exception) as exc:  # noqa: BLE001
                # Transient (or any unexpected error): retry the head later with
                # backoff. Do NOT advance past it — preserve per-conversation
                # ordering. The row stays durably queued; nothing is lost.
                await self._outbox.bump(rec.id)
                attempt = rec.attempts + 1
                if self._log is not None:
                    if attempt >= self._escalate_after:
                        # Loud + alertable: the backlog is not draining. Data is
                        # durably queued (not lost), but persistence is stuck.
                        self._log.error(
                            "outbox NOT draining — head row stuck after %d "
                            "attempts (kind=%s, queued=%d). Rows are durably "
                            "queued but undelivered; check api-gateway "
                            "reachability and AI_COUNCIL_BRIDGE_JWT_SECRET: %s",
                            attempt, rec.kind, await self._outbox.count(), exc,
                        )
                    else:
                        self._log.warning(
                            "outbox delivery deferred (attempt=%d, kind=%s): %s",
                            attempt, rec.kind, exc,
                        )
                await asyncio.sleep(self._backoff(attempt))
                return progressed
            else:
                await self._outbox.ack(rec.id)
                progressed = True
        return progressed

    def _backoff(self, attempts: int) -> float:
        return min(self._base_backoff * (2 ** (attempts - 1)), self._max_backoff)

    def _drop(self, rec: OutboxRecord, reason: str) -> None:
        if self._log is not None:
            self._log.error(
                "outbox dropped row terminally (conversation=%s kind=%s turn_seq=%d): %s",
                rec.conversation_id, rec.kind, rec.turn_seq, reason,
            )
        if self._on_drop is not None:
            self._on_drop(rec, reason)

    def _quarantined(self, rec: OutboxRecord, attempt: int, reason: str) -> None:
        # Loud + alertable, but NOT a loss: the row is preserved in dead_rows.
        # Advancing past it unblocks every other conversation in the backlog.
        if self._log is not None:
            self._log.error(
                "outbox QUARANTINED a poison row to dead-letter after %d "
                "attempts (conversation=%s kind=%s turn_seq=%d). The queue "
                "advances so other chats keep persisting; the row is preserved "
                "in dead_rows, NOT lost: %s",
                attempt, rec.conversation_id, rec.kind, rec.turn_seq, reason,
            )
        if self._on_quarantine is not None:
            self._on_quarantine(rec, reason)

    async def stop(self) -> None:
        self._stop = True
        self._wake.set()
