"""The contract of ``SecondPassWorkflow`` — its outcome type.

Here rather than in the orchestrator for the reason already written down for
`review_groups`: TWO services must agree on it and neither may import the other.
The orchestrator declares and runs the workflow; review-service starts it BY NAME
and decodes its result. A structurally-equal copy on each side would be two
dataclasses obliged to agree, and Temporal decodes by FIELD NAME — so the day
they diverge the workflow does not raise. It fails to ACTIVATE, and Temporal
retries that task about once a minute forever, which reads as "the run is taking
a while" rather than as an error.

The INPUT is `ai_council_shared.agent_job_contract.SecondPassInput` itself rather
than a workflow-shaped wrapper. `ReviewGroupsWorkflow` needs a wrapper because it
takes MANY groups while one activity takes one; this workflow is one call over
one ask, so a wrapper would be a second dataclass whose entire content is a
rename — and a third place the same fields would have to agree.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class SecondPassOutcome:
    """What the pass produced — a reply or a named failure, never neither.

    ``reason`` is non-empty exactly when no reply was produced, and ``reply`` is
    then empty. Two fields rather than one because the caller does different
    things with them, mirroring `ReviewGroupOutcome` deliberately.

    The distinction is sharper here than for the first pass. An empty REPLY read
    as an empty VERDICT means "the second pass ran and found nothing to remove" —
    the one state that lets a run be published into somebody else's merge request
    without a person confirming each comment. So the type makes "no answer"
    impossible to spell as "an answer that removed nothing".
    """

    reply: str = ""
    reason: str = ""

    @property
    def judged(self) -> bool:
        """Whether the pass produced something to read.

        Reads the REASON, not ``bool(self.reply)``: the two halves must not be
        able to disagree, and a reply that is an empty string judged nothing.
        """
        return not self.reason


__all__ = ["SecondPassOutcome"]
