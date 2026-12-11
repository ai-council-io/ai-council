"""How far a dispatched review run has got, in model calls (ADR-169).

A review at ten times big-crm's largest run is some ninety dispatches of reviewer calls and two
hundred asks of the second pass — hours, not minutes — and the screen could only say "running for
41:10", which reads the same for a healthy run and a stuck one. So every run carries a
`RunProgress`: the calls planned so far and the calls answered so far, which `GetReviewRun`
hands to whoever polls.

**How the counters reach the code that knows them.** The run registry creates one per run and
starts the run's own asyncio task in a context where it is CURRENT (`context_for`), the way a
tracing span is current: the judges read it with `current_progress()` and report as they go. A context
variable rather than a parameter because the runner and the domain between the registry and the
judges have no opinion about progress, and threading one through them would make every judge
double in the test suite grow a parameter it never reads. Each task runs in a copy of the context
it was created in, so two runs in flight never see each other's counters.

**What it does NOT do.** It counts CALLS, not files or time: a call can take seconds or twenty
minutes. It is held in this process only — a restarted review-service forgets it with the run.
And outside a run (a test calling a judge directly) there is no current progress, and reporting
is a no-op.
"""

from __future__ import annotations

from contextvars import Context, ContextVar, copy_context
from dataclasses import dataclass


@dataclass
class RunProgress:
    """Model calls planned and answered so far, over every phase of one run."""

    calls_done: int = 0
    calls_total: int = 0

    def planned(self, calls: int) -> None:
        """*calls* more calls will be made — a phase's calls, the moment it knows them."""
        self.calls_total += calls

    def answered(self, calls: int) -> None:
        """*calls* of the planned calls came back — answered, refused or failed alike."""
        self.calls_done = min(self.calls_total, self.calls_done + calls)


_CURRENT: ContextVar[RunProgress | None] = ContextVar("review_run_progress", default=None)


def current_progress() -> RunProgress | None:
    """The progress of the run this code is executing in, or ``None`` outside one."""
    return _CURRENT.get()


def context_for(progress: RunProgress) -> Context:
    """A copy of the current context in which *progress* is current, to start one run's task in.

    A context rather than a block entered inside the task, so that the caller can still create
    the coroutine itself and see a synchronous failure of the work factory where it dispatched
    it (`run_registry.dispatch` publishes no record for a run that never started).
    """
    context = copy_context()
    context.run(_CURRENT.set, progress)
    return context


__all__ = ["RunProgress", "context_for", "current_progress"]
