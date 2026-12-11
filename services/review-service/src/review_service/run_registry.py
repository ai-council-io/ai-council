"""Where a dispatched review run lives while it runs.

A review run may call a model many times, so its cost has no ceiling
(`review_run_budget_seconds` grows with the change, without a bound), and carrying its answer back
on the request's own connection put a cap on it in every layer of the path. So the run is
dispatched, and this module is what the caller polls instead. The registry itself — dispatch,
re-attach, finish, retention, the four states — is `ai_council_shared.run_registry`, shared with
rag-service's knowledge import since ADR-215; what lives here is what only a REVIEW run carries.

## What a restart costs a review

The registry does not survive the process (see the shared module). What a restart costs is
bounded by the writer, not by anything here: a caller that reads UNKNOWN re-posts, lands on the
same content-derived id, and the reconciliation reuses every unit whose fingerprint still matches.
That is usually the units the dead run had already stored — but it is not guaranteed, and the
exception is named rather than assumed away. The overlay watermark is part of a unit's fingerprint
and the branch sweep can move it at any moment, serialised with nothing
(`knowledge/decision/a951e358a36c41a6abd60b08fc70f038`). A sweep landing between the dead run and
the repost therefore changes every fingerprint, and the repost pays for the whole review rather
than for the tail. Raised by the peer session `ai-council-4f`.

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

## Why the id is derived from the request

A caller whose read timed out retries. Were the id minted fresh each time, that retry would start
a SECOND paid pass over the same diff while the first was still running, and the graph would end
up holding both. So the id is a digest of the request's own bytes — derived from ``bytes(request)``
rather than from a hand-listed field set, so a field added to the request later changes the id
without anybody remembering to add it here.
"""

from __future__ import annotations

import hashlib
import time
from collections.abc import Callable, Coroutine
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Generic, TypeVar

from ai_council_shared import run_registry as shared
from ai_council_shared.run_registry import (
    DEFAULT_RETAIN_SECONDS,
    RunState,
    RunUndeterminedError,
)

from review_service.run_progress import RunProgress, context_for

if TYPE_CHECKING:
    from review_service.domain.review_settings import ReviewSettings

_Result = TypeVar("_Result")


@dataclass
class RunRecord(shared.RunRecord[_Result]):
    """One dispatched review run: the shared record, and what only a review carries."""

    #: How far the run has got, in model calls (ADR-169) — current inside the run's own task
    #: (`run_progress.context_for`), where the judges report to it.
    progress: RunProgress = field(default_factory=RunProgress)
    #: The line a BRANCH-road run reviews, as (repo_id, branch); `None` for a road with no line
    #: (a supplied diff). What lets a page that reloaded find the run going for its line (ADR-184)
    #: — the id is a digest nobody can recompute in a browser.
    line: tuple[str, str] | None = None


def review_run_id(road: str, request: object, *, settings: ReviewSettings) -> str:
    """The id of the run this request asks for.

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
    ) -> None:
        super().__init__(noun="review run", retain_seconds=retain_seconds, clock=clock)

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


__all__ = [
    "DEFAULT_RETAIN_SECONDS",
    "ReviewRunRegistry",
    "RunRecord",
    "RunState",
    "RunUndeterminedError",
    "review_run_id",
]
