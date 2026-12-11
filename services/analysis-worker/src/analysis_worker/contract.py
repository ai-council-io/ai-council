"""Refuse work this build cannot honour in full.

Every activity on this queue now receives one dataclass rather than a positional list
(``ai_council_shared.analysis_contract``), which is what makes adding a parameter a
backward-compatible change. It also removes the accident that used to catch a stale worker:
arity. Temporal's JSON converter **silently ignores unknown fields**, so a worker one release
behind would drop, say, ``base_branch`` without a word and compute an overlay against the
wrong base — a wrong answer instead of a failed one, which is the worse of the two.

So the version is checked where the work is done, on the side that knows what it can honour.
The same check exists on the scan queue for the same reason
(``scan_service.activities.sonarqube_scan.reject_newer_contract``); the difference is that
this queue has no pre-flight probe in front of it, deliberately — see the analysis contract's
module docstring — so this IS the check rather than a repeat of one.

Non-retryable on purpose: no number of retries makes an old build newer, and a retrying
refusal buries the sentence that says which half of the stack to rebuild.

## The refusal states what it MEASURED, and nothing else

It used to say "this worker's image predates the current release". That is a DIAGNOSIS, and
this process cannot make it: on a stand whose container mounts the source tree, the image is
irrelevant — the code on disk is already current and only the running process is old, so a
restart is the whole fix. Measured 2026-09-02: the file inside the container read
``ANALYSIS_CONTRACT_VERSION = 2`` while the process refused v2, having started 33 hours before
that edit. The sentence sent an operator to rebuild an image that was not the problem.

The neighbouring guard on the scan queue keeps the word "image" and is CORRECT to: no scan
worker mounts the source tree in either world — the Windows one is loaded from a release
archive, and the overlay flavors bake their code into the image — so there is no second world
to be in. Its remedy still depends on WHICH kind of worker it is, and the route of the source
that runs the scan says so. Do not "fix" it to match this one.

What this process can honestly say is the pair of versions and when it started; which of the
two worlds it is in is a question for the container's labels, which it cannot read. So
:data:`WORKER_UPDATE_HINT` leads with the remedy that works in both and names the condition
under which the cheaper one applies.
"""

from __future__ import annotations

from datetime import UTC, datetime

from ai_council_shared.analysis_contract import (
    ANALYSIS_CONTRACT_VERSION,
    ANALYSIS_WORKER_QUEUE,
    WORKER_UPDATE_HINT,
)
from temporalio.exceptions import ApplicationError

#: When this process read its own contract module — i.e. when the worker started.
#:
#: Carried into the refusal because it is the one number that lets a reader place the failure
#: against their own history: an edit or a build made AFTER this instant has not reached the
#: process that is refusing. It is a fact this process can measure about itself, unlike the
#: cause the message used to assert.
_LOADED_AT = datetime.now(UTC)


def require_contract(requested: int, *, activity: str) -> None:
    """Raise unless this worker can honour every field the caller sent."""
    if requested > ANALYSIS_CONTRACT_VERSION:
        raise ApplicationError(
            f"analysis worker (queue={ANALYSIS_WORKER_QUEUE}) speaks analysis contract "
            f"v{ANALYSIS_CONTRACT_VERSION} but the orchestrator sent v{requested} for "
            f"{activity} — this worker would ignore part of the request. This process "
            f"loaded its contract at {_LOADED_AT.isoformat(timespec='seconds')}; anything "
            f"built or edited after that has not reached it. {WORKER_UPDATE_HINT}",
            type="AnalysisContractTooNew",
            non_retryable=True,
        )
