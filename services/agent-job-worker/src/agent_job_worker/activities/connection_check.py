"""«Check now» on System health (RN-1.0): does the model answer through this worker's ``claude``.

One no-tools ``claude -p`` through `agent_runner.run_agent` — the road every host job takes, so the
check exercises the operation it vouches for rather than an adjacent one (the readiness-verdict
rule). The worker's meter counts it like any other call: after a check, the worker's row in
section 08 shows the same ending the button reported.

What it establishes:

* **the model answered** — the address returned a message a model wrote (`answering_models`). A
  refusal is an answer: the connection works. The CLI's own messages (``<synthetic>``) are not;
* **who answered** — the address's own word, ``message.model``;
* **the CLI version** — ``claude --version``, read on its own so a CLI that cannot reach the model
  still says which it is.

What it does not: tools, streaming and a structured answer — RN-1.3 grows the check to those. The
reply's TEXT is never read: nothing in the product acts on it, so it is not machine input.

The account's limit is a verdict here, not the error every other job fails with: the check's
question is whether the address and the CLI work, and at the limit both do.
"""
from __future__ import annotations

import asyncio
import logging
import shutil
import tempfile
import time

from ai_council_shared.agent_budgets import CONNECTION_CHECK_BUDGET_SECONDS
from ai_council_shared.agent_job_contract import (
    ACCOUNT_LIMIT_ERROR_TYPE,
    ConnectionCheckInput,
    ConnectionCheckResult,
)
from ai_council_shared.claude_cli_calls import shown_address
from ai_council_shared.host_claude import read_host_claude_settings
from ai_council_shared.subprocess_reap import reaped
from temporalio import activity
from temporalio.exceptions import ApplicationError

from agent_job_worker import agent_runner
from agent_job_worker.config import settings
from agent_job_worker.contract import require_contract
from agent_job_worker.registry import register_host_activity

logger = logging.getLogger(__name__)

#: What the model is asked. Any message it writes is the answer; this one only keeps it short.
CONNECTION_CHECK_PROMPT = "Reply with the single word OK."

#: How long ``claude --version`` may take. It reads no network, so seconds are already generous —
#: and the model call gets the rest of the shared budget, so the two together never outlive it.
VERSION_TIMEOUT_SECONDS = 10

_MODEL_CALL_SECONDS = CONNECTION_CHECK_BUDGET_SECONDS - VERSION_TIMEOUT_SECONDS


@register_host_activity
@activity.defn(name="run_claude_connection_check")
async def run_claude_connection_check(job: ConnectionCheckInput) -> ConnectionCheckResult:
    """Ask the model once through the host ``claude`` and say what came back."""
    require_contract(job.contract_version, activity="run_claude_connection_check")
    version, version_problem = await cli_version(settings.claude_binary)
    # The same read `_spawn_agent` makes for the run, so the address shown is the one it used.
    address = read_host_claude_settings().child_environment().get("ANTHROPIC_BASE_URL", "")
    began = time.monotonic()
    verdict, reason, answered_by = await _ask_the_model()
    seconds = time.monotonic() - began
    logger.info("run_claude_connection_check: %s in %.1fs", verdict, seconds)
    return ConnectionCheckResult(
        verdict=verdict, reason=reason, answered_by=answered_by,
        base_url=shown_address(address), cli_version=version,
        cli_version_problem=version_problem, seconds=seconds,
    )


async def _ask_the_model() -> tuple[str, str, list[str]]:
    """The verdict, the words that ended a run no model answered, and who answered."""
    cwd = tempfile.mkdtemp(prefix="connection-check-")
    answered_by: list[str] = []
    try:
        result = await agent_runner.run_agent(
            claude_binary=settings.claude_binary,
            model=settings.claude_model,
            cwd=cwd,
            prompt=CONNECTION_CHECK_PROMPT,
            timeout_seconds=_MODEL_CALL_SECONDS,
            validate=_a_model_wrote_it,
            # One call: a corrected check would report the second attempt, not the address.
            correct=None,
            mcp_config_path="",
            allowed_tools="",
            answered_by_out=answered_by,
            label="connection check",
        )
    except ApplicationError as exc:
        if exc.type != ACCOUNT_LIMIT_ERROR_TYPE:
            raise
        return "account_limit", exc.message, []
    finally:
        shutil.rmtree(cwd, ignore_errors=True)
    if result.problem:
        return "not_answered", result.problem, answered_by
    return "answered", "", answered_by


def _a_model_wrote_it(stdout: str) -> tuple[tuple[str, ...] | None, str | None]:
    """Accept any message a model wrote; refuse a stream only the CLI wrote in."""
    models = agent_runner.answering_models(stdout)
    if models:
        return models, None
    return None, (
        "the CLI finished, but no model wrote a message — every message in its stream was the "
        "CLI's own"
    )


async def cli_version(binary: str) -> tuple[str, str]:
    """The first line ``<binary> --version`` printed, or "" and why it could not be read."""
    try:
        proc = await asyncio.create_subprocess_exec(
            binary, "--version",
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
    except OSError as exc:
        return "", f"{binary} could not be started: {exc}"
    try:
        async with reaped(proc):
            out, err = await asyncio.wait_for(proc.communicate(), timeout=VERSION_TIMEOUT_SECONDS)
    except TimeoutError:
        return "", f"{binary} --version did not answer within {VERSION_TIMEOUT_SECONDS} s"
    said = out.decode(errors="replace").strip()
    if proc.returncode != 0 or not said:
        stderr = err.decode(errors="replace").strip() or "and printed nothing on stderr"
        return "", f"{binary} --version exited {proc.returncode}: {stderr[:300]}"
    return said.splitlines()[0][:100], ""


__all__ = [
    "CONNECTION_CHECK_PROMPT",
    "ConnectionCheckResult",
    "cli_version",
    "run_claude_connection_check",
]
