"""The ``run_second_pass`` Temporal activity — block B6's model half.

The sixth service job on the host ``agent-job-worker``, added as one module with
no edits to any shared worker file, per the same extension recipe as
``activities/review.py``.

## What makes this job different from every other one here

Every other agent job on this worker PRODUCES something — a summary, a branch
name, a review comment. This one REMOVES. Its output deletes review comments that
a first model pass already produced, so its errors are not noise: each one is a
defect that ships with nobody left to notice.

Everything below follows from that asymmetry:

* the question is narrow to the point of being mechanical — does a line of the
  diff **directly refute** this comment — and explicitly not "is it important",
  "is it well written", or "would I have said it";
* the judge must copy the refuting line out VERBATIM, and review-service checks
  that quote against the change before honouring the refutation
  (`domain.anchoring.appears_in_change`). A refutation with invented evidence is
  discarded and its comment KEPT;
* `severity` is deliberately not shown. A judge told a comment is "info" starts
  refuting trivia to be helpful, which is a filter deciding what deserves a
  person's attention — the reader's job, not this pass's.

## Posture: no tools, no MCP, no token, the diff comes IN the prompt

Identical to `run_review_group`, and for a sharper version of the same reason.
Give the judge a checkout and it can quote any line in the repository as its
evidence, at which point the grounding check has nothing left to check against.
The quote must come from the material it was shown.

## The answer is returned RAW

`review_service.domain.second_pass_reply` judges the reply through the project's
one refusal detector and then reads it. Parsing here would put a second reader
beside that one, and two readers of one answer drift — measured on this very
contract: a prompt asking for `file`/`quote` against a reader wanting
`file_path`/`fragment` dropped every item and reported a clean review.
"""

from __future__ import annotations

import json
import logging
import shutil
import tempfile

from ai_council_shared.agent_budgets import SECOND_PASS_BUDGET_SECONDS
from ai_council_shared.agent_job_contract import (
    SECOND_PASS_INSTRUCTION,
    SECOND_PASS_REFUTED_KEY,
    SecondPassInput,
    second_pass_output_schema,
)
from temporalio import activity

from agent_job_worker import agent_runner
from agent_job_worker.config import settings
from agent_job_worker.contract import require_contract
from agent_job_worker.registry import register_host_activity

logger = logging.getLogger(__name__)

#: The agent's own wall-clock allowance — the innermost clock, from which the
#: dispatching workflow's ``start_to_close`` derives (see `agent_budgets`).
SECOND_PASS_TIMEOUT_SECONDS = SECOND_PASS_BUDGET_SECONDS

#: The key the judge must put its refutations under — READ from the shared
#: contract, never declared here. This module puts it in the prompt and validates
#: the reply against it; `review_service.domain.second_pass_reply` reads the array
#: back out. Two literals agree until one is edited, and the failure is silent.
REFUTED_KEY = SECOND_PASS_REFUTED_KEY

#: The instruction is READ from the shared contract, never declared here.
_INSTRUCTION = SECOND_PASS_INSTRUCTION


class SecondPassError(RuntimeError):
    """Raised when the pass cannot produce a reply at all.

    A judge that answered and refuted nothing is NOT this. "I looked and nothing
    in the diff contradicts these comments" is the EXPECTED answer — filing it as
    a failure would make the ordinary case indistinguishable from a judge that
    never ran, and that distinction is the entire point of block B6.
    """


def build_second_pass_prompt(job: SecondPassInput) -> str:
    """Assemble the judge's prompt from the comments and the change.

    Raises ``SecondPassError`` on an empty comment list. Nothing to re-check is
    not a degenerate case to handle gracefully — it means the caller dispatched a
    model run to be told there was no work, and the caller already knows how many
    findings it holds.

    A change with no hunks is refused for the harder reason: the judge's ONLY
    ground is a line of the diff, so with no diff every honest answer is the
    empty one, and asking would spend a model run to manufacture a `PERFORMED`
    verdict that checked nothing. That verdict is what lets a run publish itself
    unconfirmed, so it must not be obtainable by asking an empty question.
    """
    if not job.findings:
        msg = "a second pass needs at least one comment to re-check"
        raise SecondPassError(msg)
    if not job.hunks.strip():
        msg = (
            "a second pass needs the change: its only ground is a line of the "
            "diff, so with no diff a PERFORMED verdict would mean nothing"
        )
        raise SecondPassError(msg)

    comments = "\n\n".join(
        "\n".join([
            f"  [{f.number}] {f.location}",
            f"      says: {f.comment}",
            *([f"      because: {f.reasoning}"] if f.reasoning.strip() else []),
        ])
        for f in job.findings
    )
    return "\n\n".join([
        _INSTRUCTION,
        "Comments to re-check:\n" + comments,
        "Diff:\n" + job.hunks,
    ])


def validate_second_pass_reply(stdout: str) -> tuple[str, str | None]:
    """The runner's REQUIRED validator: is this reply worth handing on?

    Returns ``(reply, problem)``. A problem asks `run_agent` for one correction;
    ``None`` hands ``reply`` on.

    The answer is the OBJECT the CLI delivered under ``--json-schema``
    (`second_pass_output_schema`) in the result event's ``structured_output`` — the
    same mechanism and the same measurement as the reviewer's
    (`review.validate_review_reply`): the text may be prose with no JSON at all.

    An EMPTY refutations array passes, and that is the load-bearing acceptance rather
    than a leniency: it is the expected answer, and treating it as a problem would
    spend a correction asking the model to refute something — which is how a filter
    starts removing correct comments. That is exactly why a refusal must still be
    judged by the model's words: a judge that declined emits `{"refuted": []}` under
    the schema, and an empty verdict AUTHORISES publishing unconfirmed. The judgement
    happens where the object is read (`agent_runner.schema_answer`); this validator
    only names it in the second pass's terms.
    """
    answer = agent_runner.schema_answer(stdout, array_key=REFUTED_KEY)
    if answer.refused:
        return answer.words, "the model refused rather than re-checking the comments"
    if answer.problem:
        return answer.words, answer.problem
    return json.dumps(answer.value, ensure_ascii=False), None


@register_host_activity
@activity.defn(name="run_second_pass")
async def run_second_pass(job: SecondPassInput) -> str:
    """Re-check one run's comments against its change, returning the RAW reply.

    Raw, not parsed: `review_service.domain.second_pass_reply` judges the reply
    and reads it, and a second reader here would drift from the one that decides
    what the verdict means.

    Pure judgement — no tools, no MCP servers, no token, throwaway cwd.
    """
    require_contract(job.contract_version, activity="run_second_pass")
    prompt = build_second_pass_prompt(job)
    cwd = tempfile.mkdtemp(prefix="second-pass-")
    logger.info(
        "run_second_pass: re-checking %d comment(s) against %d chars of diff",
        len(job.findings), len(job.hunks),
    )
    try:
        outcome = await agent_runner.run_agent(
            claude_binary=settings.claude_binary,
            model=settings.claude_model,
            cwd=cwd,
            prompt=prompt,
            # The budget covers the whole call INCLUDING the correction, so a
            # retry cannot push this past the workflow's start_to_close, which
            # derives from the same number.
            timeout_seconds=SECOND_PASS_TIMEOUT_SECONDS,
            validate=validate_second_pass_reply,
            # A full re-ask is safe here: this job writes NOTHING, so a second
            # pass over the same prompt cannot duplicate anything.
            correct=agent_runner.REGENERATE,
            # Explicit no-tools / no-MCP posture, stated rather than defaulted.
            mcp_config_path="",
            allowed_tools="",
            # The verdict as a validated OBJECT — see `validate_second_pass_reply`.
            json_schema=json.dumps(second_pass_output_schema()),
            label=f"second pass over {len(job.findings)} comment(s)",
        )
        if outcome.problem:
            raise SecondPassError(outcome.problem)
        if outcome.corrected:
            logger.info("run_second_pass: the retry earned its cost")
        reply = str(outcome.value)
        # Length, not a refutation count: counting here would be the second
        # reader this module's docstring promises does not exist, and it would
        # not even work — `outcome.value` is already-collected text and
        # `find_summary` re-collects, which yields nothing.
        logger.info("run_second_pass: reply of %d chars", len(reply))
        return reply
    finally:
        shutil.rmtree(cwd, ignore_errors=True)


__all__ = [
    "REFUTED_KEY",
    "SECOND_PASS_TIMEOUT_SECONDS",
    "SecondPassError",
    "build_second_pass_prompt",
    "run_second_pass",
    "validate_second_pass_reply",
]
