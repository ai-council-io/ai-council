"""The ``run_suggest_branch_name`` Temporal activity.

The third service job on the host ``agent-job-worker`` (ADR-055), added with a
single new module and ZERO edits to any shared worker file (``main.py`` /
``registry.py`` / ``config.py``) — the extension recipe from the handoff note
``knowledge/note/981413ba6a1e4857b4b5c26d3db9da70``.

It is DIFFERENT in shape from the first two jobs (document ingest, ticket
distill): those are background batch jobs that write to the knowledge base via
MCP and need an owner token + a tool allowlist. This one is a synchronous
ONE-SHOT text generation behind the New Task dialog's «suggest branch name»
button — the orchestrator's ``SuggestBranchNameWorkflow`` dispatches it BY NAME
onto the dedicated ``ai-council-agent-jobs`` queue and WAITS for the string.

Because it is pure generation (no repo, no KB, no MCP, no secrets) the runner is
invoked in the no-tools posture: no ``--allowedTools`` (the CLI defaults to a
no-tools surface when the flag is absent), ``--strict-mcp-config`` with no config
(zero MCP servers), and no owner token — the host holds nothing for this job.

The activity RAISES on failure (spawn/timeout, empty or garbled output) rather
than returning a failed-item list: there is exactly one item, the caller is
waiting synchronously, and a raised activity error is what lets the orchestrator
surface a real cause in the dialog instead of a silent empty field.
"""
from __future__ import annotations

import logging
import shutil
import tempfile

from ai_council_shared.agent_budgets import SUGGEST_BRANCH_NAME_BUDGET_SECONDS
from ai_council_shared.agent_job_contract import BranchNameInput
from claude_bridge.llm_output import looks_like_refusal
from temporalio import activity

from agent_job_worker import agent_runner
from agent_job_worker.config import settings
from agent_job_worker.contract import require_contract
from agent_job_worker.registry import register_host_activity

logger = logging.getLogger(__name__)

# The agent's own wall-clock allowance for the one-shot — the INNERMOST clock of
# the op, and the one every outer layer derives from: the workflow's
# ``start_to_close_timeout`` sits a margin above it and the route's transport
# deadline above that (``ai_council_shared.agent_budgets`` documents the rule).
# Re-exported under the local name the callers here already use.
BRANCH_NAME_TIMEOUT_SECONDS = SUGGEST_BRANCH_NAME_BUDGET_SECONDS

# Task-title length cap for the embedded prompt input. The dialog's own
# maxLength is 200; anything beyond the first 200 characters is noise for
# branch-name derivation, so slice rather than inflate the prompt.
_MAX_TITLE_CHARS = 200


class BranchNameError(RuntimeError):
    """Raised when the one-shot cannot produce a branch name.

    Cases: the runner could not be run at all (spawn failure / timeout), or
    the model produced no usable non-empty line. The message names the cause —
    it travels back through Temporal into the dialog's error banner.
    """


_BRANCH_NAME_INSTRUCTION = (
    "Suggest a git branch name for the task described below.\n"
    "\n"
    "Output ONLY the branch name — no preface, no explanation, no code "
    "fence, no trailing punctuation.\n"
    "\n"
    "Rules:\n"
    "  • Start with exactly one type prefix that fits the task: "
    "feature/, fix/, chore/, docs/, refactor/, test/, or perf/.\n"
    "  • After the prefix, use lowercase kebab-case words joined by "
    "single hyphens, e.g. feature/add-oauth-login.\n"
    "  • 3–6 words after the prefix, in English, capturing the essence "
    "of the task.\n"
    "  • Only the characters a-z, 0-9, hyphen and slash. No spaces, no "
    "uppercase, no underscores, no dots, no leading or trailing "
    "slash/hyphen, no double slashes.\n"
    "  • At most 50 characters total."
)


def build_branch_name_prompt(task_title: str) -> str:
    """Assemble the one-shot prompt from the operator's task title.

    Raises ``BranchNameError`` on an empty / whitespace-only title — there is
    nothing to derive a name from (the orchestrator validates too; this is the
    last-line guard before spending an LLM run).
    """
    title = task_title.strip()
    if not title:
        msg = "task_title must be non-empty (nothing to derive a branch name from)"
        raise BranchNameError(msg)
    return "\n\n".join(
        [_BRANCH_NAME_INSTRUCTION, "Task title:\n" + title[:_MAX_TITLE_CHARS]],
    )


def _strip_wrapping_fence(text: str) -> str:
    """Strip a single outer ``` fence (with optional language tag).

    Leaves inline backticks alone. Only acts when the text starts with ``` on
    its own line and ends with ``` on its own line; anything else is returned
    unchanged so we don't accidentally eat real content. (Same shape as
    ``claude_bridge.commit_message._strip_wrapping_fence``.)
    """
    if not text.startswith("```"):
        return text
    first_newline = text.find("\n")
    if first_newline == -1:
        return text
    body = text[first_newline + 1 :]
    if not body.rstrip().endswith("```"):
        return text
    closing_idx = body.rstrip().rfind("```")
    return body[:closing_idx].rstrip()


def extract_branch_name(stdout: str) -> str:
    """Reduce the runner's stream-json stdout to a single branch name.

    Concatenates assistant text, strips a wrapping code fence, then keeps the
    first line that could BE a name — the model both appends rationale and
    prefaces the answer, so position alone does not identify it. Raises
    ``BranchNameError`` when nothing usable remains.
    """
    raw = agent_runner.collect_assistant_text(stdout).strip()
    cleaned = _strip_wrapping_fence(raw).strip()
    if not cleaned:
        msg = "the model returned an empty branch name"
        raise BranchNameError(msg)
    # The first line that could BE a name, not merely the first non-empty one. A branch name
    # contains no whitespace and a sentence does, so this is what tells them apart. Measured
    # live: the model prefaces the answer ("Sure! Here you go:") often enough that taking the
    # first non-empty line silently returned the PREFACE and discarded the real name below it.
    for line in cleaned.splitlines():
        candidate = line.strip()
        if candidate and not any(ch.isspace() for ch in candidate):
            return candidate
    msg = (
        "the model answered in prose rather than with a branch name: "
        f"{cleaned.splitlines()[0][:120]!r}"
    )
    raise BranchNameError(msg)


def validate_branch_name(stdout: str) -> tuple[str | None, str | None]:
    """``(name, problem)`` — the validator `run_agent` requires for this job.

    Refusal is checked FIRST and separately from any length rule. A branch name is legitimately
    far shorter than a prose answer (measured: `feat/self-correct` is 17 characters), which is
    why `looks_like_refusal` is a function of its own rather than half of a bundled prose check:
    this caller needs that half alone, and the alternative is a second copy of the pattern.

    Why it matters here more than anywhere else: before this check a refusal became the branch
    name. The client-side sanitizer does not save it — it LAUNDERS it, turning
    "I'm sorry, I can't help with that." into the legal ref `i-m-sorry-i-can-t-help-with-that`,
    over which the dialog then reports «draft ready». Naming the refusal as the cause is what
    the "carry the cause into the user-visible failure record" rule asks for: the reader can act
    on "the model refused", not on a branch named after an apology.
    """
    text = agent_runner.collect_assistant_text(stdout).strip()
    if looks_like_refusal(text):
        return None, "the model refused rather than suggesting a branch name"
    try:
        return extract_branch_name(stdout), None
    except BranchNameError as exc:
        return None, str(exc)


@register_host_activity
@activity.defn(name="run_suggest_branch_name")
async def run_suggest_branch_name(job: BranchNameInput) -> str:
    """Draft a git branch name for ``job.task_title`` via a one-shot headless run.

    Pure generation: no tools, no MCP servers, no owner token, throwaway cwd.
    Returns the cleaned single-line name. Raises ``BranchNameError`` (carrying
    the cause) when the run fails or yields nothing.

    Took a bare ``str`` until AF-254. One argument, so the arity gate passed it — but a string
    has nowhere to carry a version, which is the check every other job on this queue makes.
    """
    require_contract(job.contract_version, activity="run_suggest_branch_name")
    task_title = job.task_title
    prompt = build_branch_name_prompt(task_title)
    cwd = tempfile.mkdtemp(prefix="branch-name-")
    logger.info("run_suggest_branch_name: one-shot branch-name generation")
    try:
        outcome = await agent_runner.run_agent(
            claude_binary=settings.claude_binary,
            model=settings.claude_model,
            cwd=cwd,
            prompt=prompt,
            # The budget covers the WHOLE call including a correction, so the retry cannot push
            # this past the workflow's start_to_close or the route's transport deadline — both
            # of which derive from this same number. Nothing in `agent_budgets` changes.
            timeout_seconds=BRANCH_NAME_TIMEOUT_SECONDS,
            validate=validate_branch_name,
            # A full regeneration is safe HERE and nowhere else in this worker: the one-shot
            # runs with no tools and writes nothing, so a second attempt repeats no side effect.
            correct=agent_runner.REGENERATE,
            # Explicit no-tools / no-MCP posture: pure one-shot generation.
            mcp_config_path="",
            allowed_tools="",
        )
        if outcome.problem:
            raise BranchNameError(outcome.problem)
        if outcome.corrected:
            logger.info("run_suggest_branch_name: the retry earned its cost")
        return str(outcome.value)
    finally:
        shutil.rmtree(cwd, ignore_errors=True)


__all__ = [
    "BRANCH_NAME_TIMEOUT_SECONDS",
    "BranchNameError",
    "build_branch_name_prompt",
    "extract_branch_name",
    "validate_branch_name",
    "run_suggest_branch_name",
]
