"""Refuse work this build cannot honour in full.

Every activity on this queue receives one dataclass rather than a positional list
(``ai_council_shared.agent_job_contract``), which is what makes adding a field a
backward-compatible change. It also removes the accident that used to catch a stale worker:
arity. Temporal's JSON converter **silently ignores unknown fields**, so a worker one release
behind would drop a new field without a word and do the WRONG thing rather than fail — the
worse of the two outcomes. This worker is installed on the host, outside the stack, so it can
lag by an arbitrary amount.

The same check exists on the analysis queue (``analysis_worker.contract``) and on the scan
queue for the same reason. This one lived as two identical copies — in ``activities/ingest``
and ``activities/ticket_distill`` — until the two remaining unversioned jobs needed it as
well (AF-254): three copies is where the shape of the defect stops being an accident.

Non-retryable on purpose: no number of retries makes an old install newer, and a retrying
refusal buries the sentence that says which half to update.
"""

from __future__ import annotations

from ai_council_shared.agent_job_contract import (
    AGENT_JOB_CONTRACT_TOO_NEW,
    AGENT_JOB_CONTRACT_VERSION,
    WORKER_UPDATE_HINT,
)
from temporalio.exceptions import ApplicationError


def require_contract(requested: int, *, activity: str) -> None:
    """Raise unless this worker can honour every field the caller sent."""
    if requested > AGENT_JOB_CONTRACT_VERSION:
        raise ApplicationError(
            f"agent-job worker speaks contract v{AGENT_JOB_CONTRACT_VERSION} but the "
            f"orchestrator sent v{requested} for {activity} — this worker predates the "
            f"current release and would ignore part of the request. {WORKER_UPDATE_HINT}",
            type=AGENT_JOB_CONTRACT_TOO_NEW,
            non_retryable=True,
        )
