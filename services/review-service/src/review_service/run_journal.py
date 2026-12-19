"""Durable branch review receipts for the single review-service process."""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Generic, TypeVar

from ai_council_proto.ai_council.review.v1 import RunReviewResponse
from ai_council_shared.run_registry import DEFAULT_RETAIN_SECONDS, RunState

logger = logging.getLogger(__name__)

_Result = TypeVar("_Result")
_INTERRUPTED = (
    "Review service restarted before recording the review's outcome. "
    "Start a new review to check this branch again."
)
_SCHEMA = """
CREATE TABLE IF NOT EXISTS branch_run (
    seq INTEGER PRIMARY KEY,
    project_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    repo_id TEXT NOT NULL,
    branch TEXT NOT NULL,
    state TEXT NOT NULL,
    finished_at REAL,
    failure_reason TEXT NOT NULL DEFAULT '',
    result BLOB,
    calls_done INTEGER NOT NULL DEFAULT 0,
    calls_total INTEGER NOT NULL DEFAULT 0,
    UNIQUE (project_id, run_id)
);
CREATE INDEX IF NOT EXISTS branch_run_line ON branch_run (project_id, repo_id, branch, seq);
CREATE INDEX IF NOT EXISTS branch_run_expiry ON branch_run (finished_at);
"""


@dataclass(frozen=True)
class BranchRunOutcome(Generic[_Result]):
    state: RunState
    reason: str
    result: _Result | None
    calls_done: int
    calls_total: int


class BranchRunJournal(Generic[_Result]):
    """Keep receipts until the same retention limit as the in-memory registry."""

    def __init__(
        self, path: Path, *, encode: Callable[[_Result], bytes], decode: Callable[[bytes], _Result],
    ) -> None:
        self._path = path
        self._encode = encode
        self._decode = decode
        self._init_lock = threading.Lock()
        self._ready = False

    def _initialize(self, db: sqlite3.Connection) -> None:
        """Only the live registry can own a RUNNING receipt."""
        with self._init_lock:
            if self._ready:
                return
            db.executescript(_SCHEMA)
            with db:
                recovered = db.execute(
                    """UPDATE branch_run SET state = ?, failure_reason = ?, finished_at = ?
                       WHERE finished_at IS NULL""",
                    (RunState.UNDETERMINED.value, _INTERRUPTED, time.time()),
                ).rowcount
            if recovered:
                logger.warning("Review service restarted with %d unfinished branch reviews", recovered)
            self._ready = True

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self._path)) as db:
            self._initialize(db)
            db.row_factory = sqlite3.Row
            with db:
                yield db

    def begin(self, project_id: str, run_id: str, line: tuple[str, str]) -> None:
        with self._connect() as db:
            db.execute("DELETE FROM branch_run WHERE finished_at < ?", (_retained_since(),))
            db.execute(
                """INSERT INTO branch_run (project_id, run_id, repo_id, branch, state)
                   VALUES (?, ?, ?, ?, ?)""",
                (project_id, run_id, *line, RunState.RUNNING.value),
            )

    def finish(
        self, project_id: str, run_id: str, outcome: BranchRunOutcome[_Result],
    ) -> None:
        result = self._encode(outcome.result) if outcome.result is not None else None
        with self._connect() as db:
            db.execute(
                """UPDATE branch_run SET state = ?, finished_at = ?, failure_reason = ?,
                   result = ?, calls_done = ?, calls_total = ?
                   WHERE project_id = ? AND run_id = ? AND finished_at IS NULL""",
                (outcome.state.value, time.time(), outcome.reason, result,
                 outcome.calls_done, outcome.calls_total, project_id, run_id),
            )

    def read(self, project_id: str, run_id: str) -> BranchRunOutcome[_Result] | None:
        with self._connect() as db:
            row = db.execute(
                """SELECT state, failure_reason, result, calls_done, calls_total FROM branch_run
                   WHERE project_id = ? AND run_id = ? AND finished_at >= ?""",
                (project_id, run_id, _retained_since()),
            ).fetchone()
        if row is None:
            return None
        return BranchRunOutcome(
            state=RunState(row["state"]), reason=row["failure_reason"],
            result=self._decode(row["result"]) if row["result"] is not None else None,
            calls_done=row["calls_done"], calls_total=row["calls_total"],
        )

    def incomplete_run_id(self, project_id: str, line: tuple[str, str]) -> str | None:
        with self._connect() as db:
            row = db.execute(
                """SELECT CASE WHEN state IN (?, ?) THEN run_id ELSE '' END AS incomplete_run_id FROM (
                       SELECT run_id, state, finished_at FROM branch_run
                       WHERE project_id = ? AND repo_id = ? AND branch = ? ORDER BY seq DESC LIMIT 1
                   ) WHERE finished_at IS NULL OR finished_at >= ?""",
                (RunState.FAILED.value, RunState.UNDETERMINED.value, project_id, *line, _retained_since()),
            ).fetchone()
        return str(row["incomplete_run_id"]) if row is not None else None


def _retained_since() -> float:
    return time.time() - DEFAULT_RETAIN_SECONDS


def branch_review_journal(path: Path) -> BranchRunJournal[RunReviewResponse]:
    return BranchRunJournal(path, encode=bytes, decode=lambda data: RunReviewResponse().parse(data))
