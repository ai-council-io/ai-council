"""Where a dispatched review run lives while it runs.

A review run may call a model many times, so its cost has no ceiling
(`review_run_budget_seconds` grows with the change, without a bound), and carrying its answer back
on the request's own connection put a cap on it in every layer of the path. So the run is
dispatched, and this module is what the caller polls instead. The registry itself — dispatch,
re-attach, finish, retention, the four states — is `ai_council_shared.run_registry`, shared with
rag-service's knowledge import since ADR-215; what lives here is what only a REVIEW run carries.

Branch review receipts survive in the journal. Only the live registry can report RUNNING.

## One replica, held by a gate

The map is per-process, so review-service being single-replica is load-bearing;
`tests/unit/test_contracts/test_a_dispatched_review_can_be_polled_back.py` reads the compose files
and fails if a replica count is added. It asserts four things, of which only one is the property
and three are controls, because review-service carries no `deploy:` block at all: its single
replica is a compose RUNTIME DEFAULT, and a check for a key nothing anywhere sets is green whether
or not it can see one.

    1  ``analysis-worker`` still declares two    a replica count is READABLE
    2  review-service is in the base compose     a rename cannot pass by absence
    3  it is in a NON-base file too              the sweep REACHES the overlays
    4  no compose file gives it a count          the property

The request digest coalesces simultaneous equivalent asks. A journaled attempt has its own ID.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import sqlite3
import time
from collections.abc import Callable, Coroutine
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Generic, ParamSpec, TypeVar
from uuid import uuid4

from ai_council_shared import run_registry as shared
from ai_council_shared.run_registry import (
    DEFAULT_RETAIN_SECONDS,
    RunState,
    RunUndeterminedError,
)
from grpclib import GRPCError, Status

from review_service.run_journal import BranchRunJournal, BranchRunOutcome
from review_service.run_progress import RunProgress, context_for

if TYPE_CHECKING:
    from review_service.domain.review_settings import ReviewSettings

_Result = TypeVar("_Result")
_T = TypeVar("_T")
_P = ParamSpec("_P")
logger = logging.getLogger(__name__)


@dataclass
class RunRecord(shared.RunRecord[_Result]):
    """One dispatched review run: the shared record, and what only a review carries."""

    #: How far the run has got, in model calls (ADR-169) — current inside the run's own task
    #: (`run_progress.context_for`), where the judges report to it.
    progress: RunProgress = field(default_factory=RunProgress)
    #: The line a BRANCH-road run reviews, as (repo_id, branch); `None` for a road with no line
    #: (a supplied diff). What lets a page that reloaded find the run going for its line (ADR-184)
    #: The server supplies the ID to the browser.
    line: tuple[str, str] | None = None


def review_run_id(road: str, request: object, *, settings: ReviewSettings) -> str:
    """The key for coalescing equivalent review requests.

    `road` separates the two roads that review one line: they differ in who measures the
    material, so folding them onto one id would answer a branch review with a run over somebody's
    uncommitted working tree.

    `settings` is the reviewer the run will be signed by — the project's choice of model and
    language (ADR-165). It no longer travels in the request, so it is folded in here: a request
    made after the choice changed must start a run under the new reviewer rather than re-attach to
    one still judging under the old.

    Truncated to 32 hex characters — the same width the rest of this project uses for ids a person
    may have to paste, and 128 bits of a digest whose only job is to tell two asks apart.
    """
    body = bytes(request)  # type: ignore[call-overload]
    reviewer = f"{settings.model}\0{settings.language}".encode()
    digest = hashlib.sha256(
        b"review-run/v1\0" + road.encode() + b"\0" + reviewer + b"\0" + body,
    )
    return digest.hexdigest()[:32]


class ReviewRunRegistry(shared.RunRegistry[RunRecord[_Result]], Generic[_Result]):
    """The dispatched review runs of this process."""

    def __init__(
        self,
        *,
        retain_seconds: float = DEFAULT_RETAIN_SECONDS,
        clock: Callable[[], float] = time.monotonic,
        journal: BranchRunJournal[_Result] | None = None,
    ) -> None:
        super().__init__(noun="review run", retain_seconds=retain_seconds, clock=clock)
        self._journal = journal
        self._branch_dispatch = asyncio.Lock()
        self._active_branches: dict[tuple[str, str], RunRecord[_Result]] = {}
        self._writes: dict[str, asyncio.Task[None]] = {}

    def dispatch(
        self,
        *,
        run_id: str,
        project_id: str,
        work: Callable[[], Coroutine[Any, Any, _Result]],
        line: tuple[str, str] | None = None,
    ) -> RunRecord[_Result]:
        """Start `work` under `run_id`, or re-attach to the run already there (see `start`).

        The run's progress is current in the task's OWN context (ADR-169), so the judges it awaits
        can report to it and no other run sees it.
        """
        record: RunRecord[_Result] = RunRecord(
            run_id=run_id, project_id=project_id, state=RunState.RUNNING, line=line,
        )
        return self.start(record, work, context=context_for(record.progress))

    async def dispatch_branch(
        self, *, run_id: str, project_id: str, work: Callable[[], Coroutine[Any, Any, _Result]],
        line: tuple[str, str],
    ) -> RunRecord[_Result]:
        if self._journal is None:
            return self.dispatch(run_id=run_id, project_id=project_id, work=work, line=line)
        return await asyncio.shield(self._start_branch((project_id, run_id), work, line))

    async def _start_branch(
        self, key: tuple[str, str], work: Callable[[], Coroutine[Any, Any, _Result]],
        line: tuple[str, str],
    ) -> RunRecord[_Result]:
        journal = self._journal
        assert journal is not None
        async with self._branch_dispatch:
            active = self._active_branches.get(key)
            if active is not None and active.state is RunState.RUNNING:
                return active
            project_id, _ = key
            run_id = uuid4().hex
            await _journal_call(journal.begin, project_id, run_id, line)
            record = self.dispatch(run_id=run_id, project_id=project_id, work=work, line=line)
            self._active_branches[key] = record
            assert record.task is not None
            record.task.add_done_callback(lambda _: self._save_branch(key, record, journal))
            return record

    def _save_branch(
        self, key: tuple[str, str], record: RunRecord[_Result], journal: BranchRunJournal[_Result],
    ) -> None:
        if self._active_branches.get(key) is record:
            self._active_branches.pop(key)
        outcome = BranchRunOutcome(
            state=record.state, reason=record.failure_reason, result=record.result,
            calls_done=record.progress.calls_done, calls_total=record.progress.calls_total,
        )
        task = asyncio.create_task(self._finish_branch(journal, record, outcome))
        self._writes[record.run_id] = task
        task.add_done_callback(lambda _: self._writes.pop(record.run_id))

    async def _finish_branch(
        self, journal: BranchRunJournal[_Result], record: RunRecord[_Result],
        outcome: BranchRunOutcome[_Result],
    ) -> None:
        try:
            await asyncio.to_thread(journal.finish, record.project_id, record.run_id, outcome)
        except Exception:
            logger.exception("Could not save terminal outcome of branch review %s", record.run_id)

    async def lookup(self, run_id: str, *, project_id: str) -> RunRecord[_Result] | None:
        record = self.get(run_id, project_id=project_id)
        if record is not None:
            write = self._writes.get(run_id)
            if write is not None:
                await asyncio.shield(write)
            return record
        if self._journal is None:
            return None
        outcome = await _journal_call(self._journal.read, project_id, run_id)
        if outcome is None:
            return None
        return RunRecord(
            run_id=run_id, project_id=project_id, state=outcome.state, result=outcome.result,
            failure_reason=outcome.reason, progress=RunProgress(outcome.calls_done, outcome.calls_total),
        )

    async def incomplete_branch_run_id(self, project_id: str, line: tuple[str, str]) -> str | None:
        if self._journal is None:
            return None
        return await _journal_call(self._journal.incomplete_run_id, project_id, line)

    def running_for_line(
        self, *, project_id: str, repo_id: str, branch: str,
    ) -> RunRecord[_Result] | None:
        """The run going now for this line of this project, or `None` (ADR-184).

        Only a RUNNING run: a finished one is the stored state's to report, and naming it here
        would give the page two places to read one verdict.
        """
        for record in self.running_in_project(project_id):
            if record.line == (repo_id, branch):
                return record
        return None

    def running_in_project(self, project_id: str) -> list[RunRecord[_Result]]:
        """Every run of this project going now that reviews a line — what the list marks."""
        return [record for record in self.running(project_id) if record.line is not None]


async def _journal_call(call: Callable[_P, _T], *args: _P.args, **kwargs: _P.kwargs) -> _T:
    try:
        return await asyncio.to_thread(call, *args, **kwargs)
    except (OSError, sqlite3.Error) as exc:
        logger.exception("Could not access the branch review journal")
        raise GRPCError(Status.UNAVAILABLE, f"Could not access the branch review journal: {exc}") from exc


__all__ = [
    "DEFAULT_RETAIN_SECONDS",
    "ReviewRunRegistry",
    "RunRecord",
    "RunState",
    "RunUndeterminedError",
    "review_run_id",
]
