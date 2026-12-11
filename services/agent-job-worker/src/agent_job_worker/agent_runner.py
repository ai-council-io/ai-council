"""Generic headless ``claude -p`` runner for host service jobs (ADR-055).

The reusable core shared by every agent-job-worker job (document ingest, ticket
distillation, …): build the argv, spawn ``claude`` with a job-supplied prompt +
tight tool allowlist, and expose helpers to read the stream-json output and pull
out the job's final JSON summary. No job-specific knowledge lives here — each job
provides its own prompt, ``allowed_tools``, and summary schema; the one paragraph
every job's prompt shares, about the complaint channel, is
:func:`report_impediment_paragraph`.

The host-runner summary convention: a job's agent ENDS its turn with one JSON
object ``{"<key>": [ {...}, ... ]}`` (``key`` is the job's choice, e.g.
``results``). :func:`find_summary` returns that array; the job maps it to its own
result type.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from ai_council_shared.agent_job_contract import ACCOUNT_LIMIT_ERROR_TYPE, account_limit_lifts
from ai_council_shared.claude_cli_calls import ClaudeCallMeter
from ai_council_shared.host_claude import read_host_claude_settings
from ai_council_shared.self_correct import (
    Attempt,
    CorrectedResult,
    Correction,
    Validator,
    correction_prompt,
    run_with_self_correction,
)
from ai_council_shared.subprocess_reap import reaped
from claude_bridge.cli_limits import account_limit, limit_resets_at
from claude_bridge.llm_output import REFUSED_REASON, find_array_under, looks_like_refusal
from temporalio.exceptions import ApplicationError, ApplicationErrorCategory

logger = logging.getLogger(__name__)


@dataclass
class AgentOutcome:
    """Result of one ``claude -p`` run.

    ``ok`` is False ONLY when the agent could not be run at all (spawn failure /
    timeout / the CLI exiting non-zero before the model said anything, e.g. an
    argv it refused) — the job then treats every item as failed. A non-zero exit
    after the model produced output is still ``ok=True``: the job's summary parser
    decides per item.

    ``refused_tools`` names every tool the agent REACHED FOR and did not get. It
    exists because closing the tool surface without it trades one failure mode for
    a quieter one: an agent that cannot do its job improvises, and with the surface
    open it improvises on the operator's disk, while with the surface closed it
    improvises with nothing and returns a worse answer that looks like an ordinary
    one. This is the difference between those two states being visible.

    A name here is a REQUEST, not a fault: it says an unattended job wanted a
    capability its allowlist does not grant. The right answer is sometimes to add
    it to that job's list deliberately, and sometimes to leave it — but it can only
    be answered by someone who knows it happened.
    """

    ok: bool
    stdout: str = ""
    error: str = ""
    refused_tools: tuple[str, ...] = ()
    #: The models the CLI's endpoint said answered this run (`answering_models`) — on an
    #: installation with its own gateway, not necessarily the one ``--model`` asked for.
    answered_by: tuple[str, ...] = ()
    #: How the run ended, in `ai_council_shared.claude_cli_calls.OUTCOMES` words. The default is the
    #: run that never reached an answer; only the reading of a finished stream says otherwise.
    ended: str = "cli_failed"


#: Built-in tools no host job may use, removed from the surface outright.
#:
#: This is NOT what makes the allowlist hold — the permission MODE is (see
#: :func:`build_agent_argv`). Read it as a budget measure with a security
#: side-effect, never the other way round: a reader who mistakes this list for
#: the guarantee will feel free to put ``bypassPermissions`` back beside it,
#: which is the exact state it was written to leave.
#:
#: What it buys, measured: a DENIED tool is still offered to the model and the
#: model retries it — in the probe that settled this, one denied call was
#: attempted four times before the agent gave up. A tool removed with this flag
#: answers "No such tool available … in subagents as well as here" once, and the
#: agent moves on.
#:
#: ## Since subagents came back, this list is LOAD-BEARING and not just a budget
#:
#: The sentence above used to end "what this list does not name, the closed world
#: still refuses". That is true of the agent itself and **only partly true of a
#: subagent**. Two probes on claude 2.1.266, same argv shape, opposite answers —
#: and the disagreement is the finding, since two agreeing probes would only have
#: shown a shared blind spot:
#:
#:     parent: --permission-mode default --allowedTools "Task,Read"
#:     subagent calls Glob                     (built-in, NOT in the list)  -> RAN
#:     subagent calls mcp__probe__forbidden…   (MCP,      NOT in the list)  -> permission_denied
#:
#: The MCP half was observed on DISK, not taken from the model's prose: each probe
#: tool wrote a marker file, and only the allowed one's marker exists. So:
#:
#:     --allowedTools    binds the parent for everything;
#:                       binds a subagent for MCP tools;
#:                       does NOT bind a subagent for at least some built-ins.
#:     --disallowedTools binds both, everywhere.
#:
#: That is why the destructive MCP tools this job withholds (`delete_knowledge`,
#: merge/curate) stay withheld from a subagent by the allowlist alone — and why
#: every BUILT-IN whose effect outlives the run has to be named here instead.
#:
#: The population below is not remembered, it was read off the CLI's own
#: `system/init` event (26 built-ins on 2.1.266). Re-measure it when the CLI moves:
#: a release that adds a built-in adds it to a subagent's reach, and no test in this
#: repository can derive a vendor's tool list. That is the standing cost of having
#: subagents at all, and it is stated here rather than in a report.
DENIED_TOOLS = ",".join((
    "Bash", "BashOutput", "KillShell",
    "Write", "Edit", "MultiEdit", "NotebookEdit",
    # Effects that OUTLIVE the run or leave the host. Denied because a subagent
    # can reach any built-in the allowlist does not bind, so for these the deny
    # list is the only lever. Read off the init enumeration above, not invented:
    # schedules and triggers that fire after the job is gone, notifications that
    # leave, worktrees that appear on the operator's disk, and a fan-out that
    # spawns agents of its own.
    "CronCreate", "CronDelete", "RemoteTrigger", "PushNotification",
    "ScheduleWakeup", "EnterWorktree", "ExitWorktree", "Workflow",
    # WebSearch only. `WebFetch` was removed from here on 2026-09-09 and declared
    # by the job that needs it: the ticket distiller was OBSERVED using it for real
    # work — checking what a forge commit actually changed — and the parent agent's
    # calls ARE bound by `--allowedTools`, so naming it in one job's list gives it
    # to that job and to nobody else. WebSearch stays denied: no host job has been
    # seen needing the open web, and it is the wider surface of the two.
    "WebSearch",
    # Cross-session messaging. A batch job has nobody to talk to, and a distill
    # run was observed messaging a developer's interactive session.
    "SendMessage",
))

#: Spelled both ways because the CLI does: a transcript records the spawn as
#: `Agent`, the tool is called `Task`. A job that wants subagents declares BOTH,
#: or it declares a surface it will not get.
SUBAGENT_TOOLS = ("Task", "Agent")


def _denied_for(allowed_tools: str) -> str:
    """The deny list of one job: :data:`DENIED_TOOLS`, plus the spawn when the job did not ask for it.

    ``--allowedTools`` does NOT keep a parent from spawning: the knowledge reviewer never declared
    ``Task`` or ``Agent``, and in the 14 days to 2026-10-23 its runs called ``Agent`` 531 times —
    530 ran, starting 397 subagents that made 12 392 tool calls of their own (claude 2.1.309,
    counted from the run transcripts). ``--disallowedTools`` binds the parent and its children both,
    so the spawn is withheld there, for every job that did not declare it.
    """
    declared = {tool.strip() for tool in allowed_tools.split(",")}
    if set(SUBAGENT_TOOLS) <= declared:
        return DENIED_TOOLS
    return ",".join((DENIED_TOOLS, *SUBAGENT_TOOLS))


def build_agent_argv(
    *,
    claude_binary: str,
    model: str,
    mcp_config_path: str = "",
    allowed_tools: str = "",
    json_schema: str = "",
) -> list[str]:
    """Headless invocation. Prompt is fed on stdin (avoids ARG_MAX).

    Two postures, and in both the tool surface is CLOSED — a tool the job did not
    ask for is refused, not merely undeclared:

    * **Job with tools** (``allowed_tools`` non-empty): the DEFAULT permission
      mode plus ``--allowedTools``. Headless has nobody to prompt, so anything
      outside the list is denied.
    * **One-shot text generation** (``allowed_tools`` empty): no ``--allowedTools``
      and no MCP servers (``--strict-mcp-config`` with no config). The model gets
      the prompt-and-respond surface only — the right posture for drafting a
      single string, where any tool call is noise (mirrors the claude-bridge
      oneshot).

    ## Why ``bypassPermissions`` is gone, and must not come back

    Until 2026-09-09 the first posture passed ``--permission-mode
    bypassPermissions`` and trusted ``--allowedTools`` to keep the agent
    harmless. Three comments in this service, ADR-055's "invariant 3" and a
    knowledge entry all said a narrow allowlist made the bypass safe. **It did
    not:** under ``bypassPermissions`` the allowlist constrains nothing, because
    that mode's whole meaning is that no tool call is checked against anything.

    Measured with one probe in both modes, one MCP tool named in
    ``--allowedTools`` and one not::

        --permission-mode default            allowed: ran   not allowed: permission_denied
        --permission-mode bypassPermissions  allowed: ran   not allowed: RAN

    The control carries as much as the result: the allowed tool ran in BOTH
    cells, so "denied" is a fact about the allowlist and not about a broken
    probe. The neighbouring entry that closed ``--setting-sources`` left exactly
    this question open in writing ("does ambient permissions.allow widen
    --allowedTools under bypassPermissions — NOT MEASURED"); this is its answer,
    and it is worse than the guess: nothing ambient was needed.

    What the belief cost while it held: across 67 ticket-distill runs the agents
    made 120 Bash calls, 20 Edits, 11 Writes, 4 subagent spawns, 3 cross-session
    messages and one ``delete_knowledge`` — not one of them in any allowlist. One
    run left a scratch file inside an unrelated repository on the operator's
    disk; another read the operator's ``~/.claude``, then hand-built an
    authenticated request with the token it had been handed.

    The lesson outlives the flag: an allowlist is a statement of intent, and only
    a MODE makes it a constraint. When a job needs another tool, add it to that
    job's list — never widen the mode.
    """
    cmd = [
        claude_binary, "-p",
        "--output-format", "stream-json", "--verbose",
        "--model", model,
        # Load NO ambient settings files. Without this the CLI reads the host
        # user's ``~/.claude/settings.json`` (or ``$CLAUDE_CONFIG_DIR``), its
        # ``settings.local.json``, AND the project-level ``.claude`` files in
        # the CWD — so the operator's own hooks, which are arbitrary shell
        # commands, run inside a Council job. claude-bridge measured the
        # neighbouring half empirically: an ambient ``permissions.allow``
        # pre-approves a tool BEFORE that runner's own gate.
        #
        # Every job today runs in a fresh ``mkdtemp`` or the staging dir, so no
        # ANALYSED repository's settings reach one. The review job is the one
        # that changes that — its CWD must be a clone — and closing the sources
        # before it exists beats doing it under pressure on a live path.
        #
        # Nothing here needs those files: MCP comes from ``--mcp-config``, the
        # model from ``--model``, the tool surface from ``--allowedTools``. The
        # chat re-injects hooks through a controlled ``--settings`` because it
        # depends on them; these jobs do not, so they simply stop reading.
        "--setting-sources", "",
        # Carried by BOTH postures, so the destructive surface is gone even from
        # the no-tools one, where it is only a default rather than a decision.
        "--disallowedTools", _denied_for(allowed_tools),
    ]
    if allowed_tools:
        # No `--permission-mode`: the default one is what makes `--allowedTools`
        # a gate rather than a note. See the docstring for the measurement.
        if mcp_config_path:
            cmd += ["--mcp-config", mcp_config_path]
        cmd += ["--strict-mcp-config", "--allowedTools", allowed_tools]
    else:
        # No tools, no MCP servers — pure text generation.
        cmd += ["--strict-mcp-config"]
    if json_schema:
        # The answer as an OBJECT the CLI validated, delivered in the result event's
        # `structured_output` whatever prose the model writes around it (read it with
        # `schema_answer`). The CLI implements it as its own `StructuredOutput`
        # tool, which `--allowedTools` does not gate — measured on 2.1.280: called
        # under a Read/Grep/Glob allowlist, `permission_denials: []`. Only a job that
        # declares a schema gets one; the others keep reading their text.
        cmd += ["--json-schema", json_schema]
    return cmd


async def _spawn_agent(
    *,
    claude_binary: str,
    model: str,
    cwd: str,
    prompt: str,
    timeout_seconds: int,
    mcp_config_path: str = "",
    allowed_tools: str = "",
    json_schema: str = "",
    label: str = "",
) -> AgentOutcome:
    """Spawn ``claude -p`` in ``cwd`` with ``prompt`` on stdin; capture stdout.

    Private on purpose. The public entry point is :func:`run_agent`, which requires a validator
    — so a job cannot reach the raw, unvalidated stdout without saying that is what it wants.
    """
    argv = build_agent_argv(
        claude_binary=claude_binary, model=model,
        mcp_config_path=mcp_config_path, allowed_tools=allowed_tools,
        json_schema=json_schema,
    )
    # The CLI's own configuration — the model gateway, its credential and the model
    # names — comes from the operator's ``~/.claude/settings.json`` by READING ITS
    # ``env`` BLOCK, not by letting the CLI load the file: `--setting-sources ""`
    # keeps its hooks and permission rules out of the job, and that decision stands.
    # Read per spawn, so a changed gateway or token is used by the next job without
    # restarting the worker. Council's own keys from that block are dropped by
    # `child_environment` — a job carries its own scoped credential.
    env = read_host_claude_settings().child_environment()
    started = await _start_cli(argv, cwd=cwd, env=env, label=label)
    if isinstance(started, AgentOutcome):
        return _counted(started, env)
    proc = started
    # ``reaped`` rather than ``proc.kill()``, and the block covers cancellation as
    # well as the timeout. Both halves are the 436-zombie incident (2026-08-10):
    #
    #   SIGKILL cannot be trapped, so ``claude`` never reaps ITS children — an
    #   MCP server spawned under ``--mcp-config`` survives with a dead parent and
    #   is re-parented to PID 1 of whatever namespace it is in.
    #
    #   ``wait_for`` raises ``CancelledError`` as well as ``TimeoutError``, and a
    #   cancelled Temporal activity is the ordinary way that happens. Handling
    #   only the timeout left the CLI running with nobody to stop it.
    #
    # That incident's fix converted ten sites and deliberately skipped this
    # service, saying each call site needed its own reading. This one is a
    # ONE-SHOT spawn bounded by ``wait_for``; it holds nothing alive on purpose,
    # so it belongs in the converted class.
    try:
        async with reaped(proc):
            stdout_b, stderr_b = await asyncio.wait_for(
                proc.communicate(prompt.encode()), timeout=timeout_seconds,
            )
    except TimeoutError:
        logger.warning(
            "agent_runner: claude timed out after %ds%s", timeout_seconds, _for(label),
        )
        return _counted(AgentOutcome(ok=False, error="agent run timed out"), env)
    return _counted(_judged_run(proc.returncode, stdout_b, stderr_b, label=label), env)


def _judged_run(
    returncode: int | None, stdout_b: bytes, stderr_b: bytes, *, label: str,
) -> AgentOutcome:
    """What a finished CLI run produced: the answer, the error result, or why there is neither."""
    if returncode != 0:
        logger.warning(
            "agent_runner: claude exited %s: %s",
            returncode, stderr_b.decode(errors="replace")[:500],
        )
    stdout = stdout_b.decode(errors="replace")
    logger.info("agent_runner: claude %s%s", run_spend(stdout), _for(label))
    _stop_on_the_accounts_limit(stdout, label)
    refused = _refusals_said(stdout)
    result_error = _result_event_error(stdout)
    if result_error:
        logger.warning("agent_runner: claude reported an error result")
        return AgentOutcome(
            ok=False, error=result_error, refused_tools=refused,
            answered_by=answering_models(stdout), ended="error_result",
        )
    if returncode != 0 and not _the_model_spoke(stdout):
        return _died_before_the_model(returncode, stderr_b, refused)
    return AgentOutcome(
        ok=True, stdout=stdout, refused_tools=refused, answered_by=answering_models(stdout),
        ended="answered" if _a_model_wrote(stdout) else "cli_failed",
    )


def _stop_on_the_accounts_limit(stdout: str, label: str) -> None:
    """Raise the account-limit refusal when the run ended on the account's limit.

    A run that ended on the account's limit did not run the task. Read where the stream still
    is, before the error-result reading turns the limit's words into an "error" every job's
    validator would file as an unusable answer (`claude_bridge.cli_limits`).
    """
    said = account_limit(stdout.splitlines())
    if not said:
        return
    logger.warning("agent_runner: the account is at its limit%s: %s", _for(label), said)
    if _call_meter is not None:
        _call_meter.record("account_limit", reason=said)
    raise account_limit_error(said, limit_resets_at(stdout.splitlines()))


def _refusals_said(stdout: str) -> tuple[str, ...]:
    """The tools the agent was refused, said in the log.

    Read on BOTH exits of a run: a run that ends in an error is exactly where a missing
    capability is most likely to be the cause, so computing this only on the happy path would
    hide it in the case that matters most. WARNING, not INFO: an unattended job is saying it
    needed something it was not given. Nobody watches this log, which is why the value also
    travels in the outcome — but a host operator reading journalctl after a thin batch should
    find the reason here rather than reconstruct it from a transcript.
    """
    refused = refused_tools(stdout)
    if refused:
        logger.warning(
            "agent_runner: the agent was refused %d tool(s) it reached for: %s — "
            "either its job's allowed_tools should grant one deliberately, or its "
            "prompt should stop asking for it",
            len(refused), ", ".join(refused),
        )
    return refused


def _died_before_the_model(
    returncode: int | None, stderr_b: bytes, refused: tuple[str, ...],
) -> AgentOutcome:
    """A run whose CLI died before the model produced anything, named by its stderr.

    Measured on 2.1.280: an option it does not know exits 1 with stdout EMPTY and the refusal on
    stderr. stderr is then the only cause there is; handed on as an empty run it reached every
    job's validator as "the model returned no text".
    """
    said = stderr_b.decode(errors="replace").strip()
    return AgentOutcome(
        ok=False,
        error=(
            f"claude exited {returncode} before the model said anything: "
            + (said[:500] if said else "and printed nothing on stderr")
        ),
        refused_tools=refused,
    )


#: The worker's meter for its CLI runs (RN-1.0). Installed by `main` when the worker starts; a test
#: or a tool that imports this module without starting a worker counts nothing.
_call_meter: ClaudeCallMeter | None = None


def count_calls_with(meter: ClaudeCallMeter) -> None:
    """Count every CLI run of this process on ``meter`` from now on."""
    global _call_meter
    _call_meter = meter


def _counted(outcome: AgentOutcome, env: Mapping[str, str]) -> AgentOutcome:
    """Count ``outcome`` on the worker's meter and hand it on unchanged."""
    if _call_meter is not None:
        _call_meter.record(
            outcome.ended,
            reason=outcome.error or _why_no_model_answered(outcome.stdout),
            answered_by=outcome.answered_by,
            base_url=env.get("ANTHROPIC_BASE_URL", ""),
        )
    return outcome


def _why_no_model_answered(stdout: str) -> str:
    """The words of a run that ended without an error and without a model: the CLI's own, when it
    left any in its final ``result`` event."""
    last = _last_result_event(stdout)
    said = last.get("result") if last else None
    if isinstance(said, str) and said.strip():
        return f"no model answered; the CLI said: {said.strip()}"
    return "claude ended without printing a stream"


async def _start_cli(
    argv: list[str], *, cwd: str, env: dict[str, str], label: str,
) -> asyncio.subprocess.Process | AgentOutcome:
    """Start the CLI, or say in ONE line why it cannot start.

    The failed starts this runner can tell apart — the working directory is gone, the binary is not
    there, the binary will not execute — are facts with an owner (the run that removed the
    directory, the operator's install) and get their sentence. An ``OSError`` none of them explains
    keeps its traceback: that is the case a traceback is for. Measured 2026-10-23: a correction
    spawned in the checkout its workflow had just removed logged the whole ``FileNotFoundError``
    stack for a cause one line names.
    """
    if not os.path.isdir(cwd):
        return _cannot_start(label, _gone(cwd))
    # A session of its own, so a stop meant for the WORKER reaches only the worker. A terminal sends
    # Ctrl+C to its whole foreground process group: a CLI in the worker's group died of it before the
    # worker began to stop, and its job read as failed ("claude exited -2"), an attempt spent — 12
    # knowledge-review requests on one Ctrl+C, 2026-10-13. Here the worker's own shutdown cancels
    # the activity, `reaped` in `_spawn_agent` stops the CLI, and the job reads as cut by the
    # worker's stop. Under systemd nothing escapes: the unit's cgroup holds the CLI whatever its
    # session.
    try:
        return await asyncio.create_subprocess_exec(
            *argv,
            cwd=cwd,
            env=env,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
        )
    except OSError as exc:
        said = _named_start_failure(exc, binary=argv[0], cwd=cwd)
        if said:
            return _cannot_start(label, said)
        logger.warning("agent_runner: failed to spawn claude%s", _for(label), exc_info=exc)
        return AgentOutcome(ok=False, error=f"spawn failed: {exc}")


def _gone(cwd: str) -> str:
    return f"the working directory {cwd} does not exist — the run that prepared it has ended or removed it"


def _named_start_failure(exc: OSError, *, binary: str, cwd: str) -> str:
    """The cause of a failed start in words, or "" when it is none this runner can name."""
    if isinstance(exc, FileNotFoundError):
        # The directory can go between the check above and the start: the error then names it.
        return _gone(cwd) if exc.filename == cwd else f"the claude binary {binary} was not found"
    if isinstance(exc, PermissionError):
        return f"{binary} cannot be executed (permission denied)"
    return ""


def _cannot_start(label: str, said: str) -> AgentOutcome:
    logger.warning("agent_runner: cannot start claude%s: %s", _for(label), said)
    return AgentOutcome(ok=False, error=f"spawn failed: {said}")


def answering_models(stdout: str) -> tuple[str, ...]:
    """The models the CLI's endpoint said ANSWERED this run, sorted and distinct.

    Read from ``message.model`` of the ``assistant`` events, because that is the one place
    the endpoint's own word appears. Measured on claude 2.1.281 against a recording gateway
    that answers as ``capprobe`` while ``--model claude-sonnet-5`` was asked for::

        init.model               claude-sonnet-5   the request, echoed
        result.modelUsage keys   claude-sonnet-5   the request, echoed
        assistant message.model  capprobe          the gateway's word

    On Anthropic's API the two agree — five ids measured the same day, each named itself.

    **What it does NOT do.** It cannot see past the endpoint: a gateway that repeats the
    requested name while running another model is invisible here and anywhere else a
    client stands. And it skips the messages the CLI writes ITSELF — an unknown model, a
    refused request — which it names ``<synthetic>`` (measured on the same version): no
    model answered those.
    """
    seen: set[str] = set()
    for raw_line in stdout.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(event, dict) or event.get("type") != "assistant":
            continue
        message = event.get("message")
        model = message.get("model") if isinstance(message, dict) else None
        if isinstance(model, str) and model.strip() and not model.startswith("<"):
            seen.add(model.strip())
    return tuple(sorted(seen))


def _a_model_wrote(stdout: str) -> bool:
    """Whether an ``assistant`` event carries a message the endpoint wrote — the run's only proof
    that a model answered.

    Narrower than :func:`_the_model_spoke` on purpose: that one decides whose output a job's parser
    judges, and a ``result`` or a ``<synthetic>`` message (the CLI writing in the model's place —
    an unknown model, a refused request) is still output to judge. Counted as an answer, the same
    stream would read on System health as «the model answered» for a model nobody reached. An
    assistant event that names no model at all still counts: a gateway may leave the field out,
    and the CLI marks its own messages rather than leaving them unnamed.
    """
    for raw_line in stdout.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(event, dict) or event.get("type") != "assistant":
            continue
        message = event.get("message")
        model = message.get("model") if isinstance(message, dict) else None
        if not (isinstance(model, str) and model.startswith("<")):
            return True
    return False


def _the_model_spoke(stdout: str) -> bool:
    """Whether the stream carries any ``assistant`` or ``result`` event.

    A run with either reached the model, and its output is the job parser's to
    judge whatever the exit code; a run with neither never did.
    """
    for raw_line in stdout.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(event, dict) and event.get("type") in ("assistant", "result"):
            return True
    return False


def _last_result_event(stdout: str) -> dict[str, Any] | None:
    """The run's final ``result`` event, or ``None`` when it produced none.

    Every reader of the run's OUTCOME goes through here — its error, its structured answer, its
    spend — so "the last one decides" is one rule rather than three loops that agree by accident.
    They did not: the error reader remembered the last ERROR, so a run whose final event was a
    success read as failed while the schema reader read the same success as the answer.
    """
    last: dict[str, Any] | None = None
    for raw_line in stdout.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(event, dict) and event.get("type") == "result":
            last = event
    return last


def _result_event_error(stdout: str) -> str:
    """The LAST ``result`` event's error sentence when ``is_error`` is true.

    The CLI exits 0 even when the MODEL call failed — it reports the error in-band as a
    ``{"type": "result", "is_error": true, …}`` event whose ``result`` text carries the API's
    sentence (e.g. "API Error: 400 … Model not exist."). Without this reading the error text
    would be parsed as if it were the job's output; it is surfaced as the cause instead.

    Returns ``""`` when there is no result event or the run ended cleanly.
    The sentence is truncated — it rides error banners, not log files.
    """
    event = _last_result_event(stdout)
    if event is None or not event.get("is_error"):
        return ""
    text = str(event.get("result") or "").strip()
    status = event.get("api_error_status")
    return (text or (f"model API error (status {status})" if status else ""))[:500]


def _for(label: str) -> str:
    """The log suffix naming what a run was for — empty when the caller named nothing."""
    return f" — for {label}" if label else ""


#: A model's kinds in the run's ``modelUsage``, as the log line names them.
_SPEND_KINDS = (
    ("inputTokens", "in"),
    ("outputTokens", "out"),
    ("cacheReadInputTokens", "cache read"),
    ("cacheCreationInputTokens", "cache write"),
)


def _model_spend(model: str, usage: object) -> str:
    counts = usage if isinstance(usage, dict) else {}
    kinds = (
        f"{label} {counts[key]:,}" if isinstance(counts.get(key), int) else f"{label} unknown"
        for key, label in _SPEND_KINDS
    )
    return f"{model}: {', '.join(kinds)}"


def run_spend(stdout: str) -> str:
    """What the run's final ``result`` event says it spent: wall time, turns, tokens by model and kind.

    The CLI's own numbers, logged for every run of every job so that a budget is set from a
    measurement that already exists (the review group budget is block 3's case). A worker run is one
    ``claude -p`` process, so the last result event's ``modelUsage`` is the whole run, subagents
    included. No price: the product keeps none (owner decision 2026-10-28). A run that left no result
    event is named as unmeasured — never as zeros, because "0 s, 0 tokens" reads as the cheapest run
    ever made rather than as one nobody measured; a single absent field reads "unknown" for the same
    reason.
    """
    event = _last_result_event(stdout)
    if event is None:
        return "left no result event, so its duration, turns and tokens were not measured"
    duration, turns, usage = event.get("duration_ms"), event.get("num_turns"), event.get("modelUsage")
    took = f"{duration / 1000:.1f} s" if isinstance(duration, int | float) else "an unknown time"
    over = f"{turns} turn(s)" if isinstance(turns, int) else "an unknown number of turns"
    spent = (
        "; ".join(_model_spend(str(model), counts) for model, counts in usage.items())
        if isinstance(usage, dict) and usage else "tokens unknown"
    )
    return f"took {took} over {over}, {spent}"


#: The sentence the CLI puts in a tool_result when `--disallowedTools` removed the
#: tool. Measured verbatim 2026-09-09; the rest of that sentence reads
#: "<Tool> is disabled for this session, in subagents as well as here."
_REMOVED_TOOL_PREFIX = "No such tool available: "

#: What a tool name is made of: the Messages API holds names to `[a-zA-Z0-9_-]`. The
#: name after the prefix ends at the first character outside it — the "." of the
#: sentence that goes on, or, for a name the agent made up itself, the closing tag:
#: `No such tool available: mcp__ai-council</tool_use_error>` (a ticket-distill run,
#: 2026-09-28), which put `mcp__ai-council</tool_use_error>` on the panel five times
#: while the name was read up to the first ".".
_TOOL_NAME = re.compile(r"[A-Za-z0-9_-]+")


def refused_tools(stdout: str) -> tuple[str, ...]:
    """Every tool the agent reached for and did not get, in the order first seen.

    ## Why a job wants this at all

    Closing the tool surface stops an agent improvising on the operator's disk. It
    does not stop it NEEDING something — and an agent that cannot do its work and
    cannot improvise returns a thinner answer that looks exactly like a good one.
    So the refusal has to leave the host: it is the only signal that separates
    "this job is fine" from "this job has been quietly degraded for weeks".

    Each name is a REQUEST, not an accusation. Sometimes the answer is to add the
    tool to that job's allowlist deliberately; sometimes it is to leave it and fix
    the prompt. Neither is possible while the fact stays in a transcript on a host
    nobody reads.

    ## Two shapes, and reading one of them is being blind to the other

    Measured on claude 2.1.266, both cells of the same probe::

        denied by the permission mode   {"type":"system","subtype":"permission_denied",
                                         "tool_name":"…"}          structured event
        removed by --disallowedTools    an is_error tool_result reading
                                        "No such tool available: X…"  NO system event

    The second emits no system event at all — `system` subtypes in that cell were
    `['init']` and nothing else. A detector reading only the structured event would
    therefore be blind to exactly the tools this service denies on purpose, which
    are the ones an unattended agent reaches for hardest. Hence both readers.
    """
    seen: dict[str, None] = {}
    for raw_line in stdout.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if event.get("type") == "system" and event.get("subtype") == "permission_denied":
            name = str(event.get("tool_name") or "").strip()
            if name:
                seen.setdefault(name, None)
            continue
        for block in event.get("message", {}).get("content", []):
            if not isinstance(block, dict) or block.get("type") != "tool_result":
                continue
            if block.get("is_error") is not True:
                # A successful result is never a refusal, whatever it says: measured
                # 2026-09-23, a reviewer that Read this module got its source back as a
                # plain STRING — the same shape as the removal — carrying the sentence
                # below, and was reported as refused a "tool" made of line numbers.
                continue
            content = block.get("content")
            text = (
                " ".join(
                    str(part.get("text", ""))
                    for part in content
                    if isinstance(part, dict)
                )
                if isinstance(content, list)
                else str(content)
            )
            _, sep, tail = text.partition(_REMOVED_TOOL_PREFIX)
            if sep:
                name = _TOOL_NAME.match(tail.lstrip())
                if name:
                    seen.setdefault(name.group(0), None)
    return tuple(seen)


#: How much of a failed call's arguments and answer is kept — enough to find the call again,
#: never a transcript.
_FAILED_CALL_EXCERPT = 300


@dataclass(frozen=True)
class FailedToolCall:
    """An MCP tool the agent was GIVEN that answered with an error (R-KR-12).

    ``arguments`` is the call's input as JSON and ``error`` what the tool answered, both cut to an
    excerpt: this travels to a journal a person reads, not to a transcript.
    """

    tool: str
    arguments: str
    error: str


def _block_text(content: object) -> str:
    if isinstance(content, list):
        return " ".join(str(part.get("text", "")) for part in content if isinstance(part, dict))
    return str(content)


def failed_tool_calls(stdout: str, *, prefix: str = "mcp__") -> tuple[FailedToolCall, ...]:
    """Every call of a tool named ``prefix…`` that came back ``is_error: true``, in order.

    A defect of the TOOL, not a request for one: a tool the agent was never given answers "No such
    tool available", and that is `refused_tools`' to report, not this. Built-in tools are left out
    by the prefix — a ``Read`` of a file that is not there is the agent's mistake, not a search
    that failed it. The call is found by its ``tool_use_id``; a result whose call the stream never
    showed is skipped rather than guessed at.
    """
    calls: dict[str, tuple[str, str]] = {}
    failed: list[FailedToolCall] = []
    for raw_line in stdout.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        message = event.get("message") if isinstance(event, dict) else None
        for block in (message or {}).get("content", []) if isinstance(message, dict) else []:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "tool_use" and str(block.get("name", "")).startswith(prefix):
                arguments = json.dumps(block.get("input", {}), ensure_ascii=False, sort_keys=True)
                calls[str(block.get("id", ""))] = (str(block["name"]), arguments)
            elif block.get("type") == "tool_result" and block.get("is_error") is True:
                call = calls.get(str(block.get("tool_use_id", "")))
                text = _block_text(block.get("content"))
                if call is None or _REMOVED_TOOL_PREFIX in text:
                    continue
                failed.append(FailedToolCall(
                    tool=call[0], arguments=call[1][:_FAILED_CALL_EXCERPT],
                    error=text.strip()[:_FAILED_CALL_EXCERPT],
                ))
    return tuple(failed)


def report_impediment_paragraph(project_id: str, walls: str) -> str:
    """The paragraph every host job's prompt gives its agent about the complaint channel.

    **What it cannot do:** it is an instruction, and a model can still call the tool
    to say that nothing stopped it. That case is refused by `report_impediment`
    itself, on the report's own words (ADR-182, amended 2026-09-29); this paragraph
    only says what the channel is for.

    It gives NO instruction for a run that nothing stopped, on purpose. The one it
    had — "do NOT call it when nothing stopped you" — was answered, in 15 of the 21
    reports that followed it, by a call saying exactly that. It still asks for the
    wall when the workaround worked (ADR-055: "it worked anyway" is what nothing else
    surfaces), and says right after what is not a wall, because that request alone
    was read as "report every workaround, including your own slips".

    One paragraph for every job, so the definition cannot drift: the two jobs that
    once wrote their own disagreed about the project and about what is not a wall.
    *walls* is the part that differs — the job's own examples. That every job
    carrying the tool builds its prompt with this is held by
    `test_an_unattended_job_can_say_what_it_could_not_do.py`.
    """
    return (
        f"WHEN A WALL OUTSIDE YOU STOPS YOU FROM DOING YOUR WORK PROPERLY — {walls} — "
        f"call mcp__ai-council__report_impediment (project `{project_id}`) BEFORE "
        "you improvise: in could_not say what you could not do, in worked_around "
        "what you are doing instead, in would_unblock what was missing. Then carry "
        "on; it does not stop you. Nobody is watching this run, so a workaround you "
        "do not report reaches the next reader as if it were the way this job is "
        "meant to work — report the wall even when your workaround then works. A "
        "mistake of your own that you corrected is not a wall, and neither is a "
        "warning you handled the way these instructions say."
    )


def _structured_output(stdout: str) -> Any:  # noqa: ANN401 — whatever JSON the schema held
    """The RAW object the LAST ``result`` event carries under ``structured_output``, or ``None``.

    Private because it judges nothing, and a raw object is exactly where a refusal hides: a
    declining model under a schema can only emit the EMPTY object. Jobs read their answer
    through `schema_answer`; the one other reader here, `_regenerate_prompt`, only SHOWS a
    rejected object back to the model. The model-output boundary gate enumerates this name.

    Present only on a run started with ``--json-schema`` (`build_agent_argv`), and then
    it is the answer: measured on claude 2.1.280, a model asked for prose first wrote
    prose AND called the CLI's ``StructuredOutput`` tool, and this field held the
    schema-valid object while the assistant TEXT held no JSON at all. So a job with a
    schema reads this, never a search of the text — the text search would report "no
    JSON object" on a perfect answer. Both tool postures are measured: with the reviewer's
    ``--allowedTools Read,Grep,Glob`` (probe), and with no allowlist at all (the live second
    pass of 2026-09-23, answered in one attempt) — ``StructuredOutput`` needs no grant.

    ``None`` means the run delivered no object: the key absent, or JSON ``null``. The
    LAST result event decides — `_last_result_event`, the one reader every outcome shares.
    """
    event = _last_result_event(stdout)
    return None if event is None else event.get("structured_output")


@dataclass(frozen=True)
class SchemaAnswer:
    """What a ``--json-schema`` run answered, JUDGED where the stream is read.

    ``value`` is the object the run delivered (``None`` when it delivered none), ``words``
    the model's text around it — what a correction shows and a refusal is judged on.
    ``problem`` is empty exactly when ``value`` is an answer; otherwise it says why not.
    ``refused`` marks the one problem a job usually wants to name in its own words
    (``problem`` already carries the shared sentence, so a job that does not is still right).
    """

    value: Any
    words: str
    refused: bool
    problem: str


def schema_answer(stdout: str, *, array_key: str) -> SchemaAnswer:
    """Read a ``--json-schema`` run's answer and judge it in the same call.

    What it does NOT do: judge the ITEMS. It knows whether the schema's array is there and
    whether the model declined; whether a finding's quote exists in the diff, or a verdict
    names a real comment, is the reading side's question (`review_service` places and reads
    them), because only it holds the material the items are about.

    **The refusal is judged by the model's WORDS, beside the object.** Under a schema a
    declining model still has to emit a schema-valid object, and the only one it can emit is
    the empty one — for a reviewer "checked, nothing wrong", for a second pass "nothing
    refuted", which authorises publishing without a person. So declining words with an EMPTY
    array are a refusal; the same words beside items are not, because the items are work the
    model did. The judgement lives here, at the one reader of the object, so a job cannot
    receive the object without it — it used to live in each validator, and the live review of
    that shape named the third job that would have skipped it (2026-09-23).

    An EMPTY array without declining words is the ordinary clean answer, never a problem:
    treating it as one would spend a correction asking the model to find something, which is
    how a review starts inventing.

    ``array_key`` is the one field every schema here is built around (``findings``,
    ``refuted``); a job with a different shape adds its own reader beside this one rather than
    widening this one's idea of "empty".
    """
    words = collect_assistant_text(stdout).strip()
    value = _structured_output(stdout)
    items = value.get(array_key) if isinstance(value, dict) else None
    if looks_like_refusal(words) and not items:
        return SchemaAnswer(value=value, words=words, refused=True, problem=REFUSED_REASON)
    if value is None:
        return SchemaAnswer(value=None, words=words, refused=False, problem=(
            f'the run delivered no structured object with a "{array_key}" array — the model '
            f"never answered through the structured output"
            + ("" if words else ", and it returned no text either")
        ))
    if not isinstance(items, list):
        return SchemaAnswer(value=value, words=words, refused=False, problem=(
            f'the structured object carries no "{array_key}" array; answer with exactly that '
            f"object"
        ))
    return SchemaAnswer(value=value, words=words, refused=False, problem="")


def collect_assistant_text(stdout: str) -> str:
    """Concatenate the text of every assistant message in a stream-json stdout."""
    parts: list[str] = []
    for raw_line in stdout.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if event.get("type") != "assistant":
            continue
        for block in event.get("message", {}).get("content", []):
            if isinstance(block, dict) and block.get("type") == "text":
                parts.append(str(block.get("text", "")))
    return "\n".join(parts)


def find_summary(stdout: str, key: str) -> list[dict[str, Any]] | None:
    """Return the array under ``{"<key>": [...]}`` from the LAST such object in
    the agent's assistant text, or ``None`` if absent/garbled.

    Thin by construction: this function's whole content is ``collect_assistant_text``,
    because the SEARCH now lives in :func:`claude_bridge.llm_output.find_array_under`
    beside the scanner it uses. It was moved there when review-service needed the same
    answer from a different input — it holds the activity's returned TEXT, never the
    runner's stdout — and a second copy would have been a second reader of one model
    answer, which is the failure this whole boundary exists to prevent.

    The regex the scanner replaced required ``[^{}]*`` between the opening brace and the
    key, so a sibling field holding an object — or a brace inside a string — made the
    summary unfindable and the job reported that the run had produced nothing. That lost
    the WHOLE batch, not one row.
    """
    return find_array_under(collect_assistant_text(stdout), key)


@dataclass(frozen=True)
class CorrectionPolicy:
    """How a job corrects a rejected answer — including the TOOL posture of the retry.

    ``keep_tools`` is the load-bearing field. The batch jobs' agents hold knowledge-WRITE tools
    (``store_knowledge``, ``batch_store_knowledge``, ``update_knowledge``, ``merge_knowledge``),
    so a correction that kept them could write the same entries a second time. Their retry runs
    with no tools at all; only a job whose agent writes NOTHING may keep them.

    ``schema_aware`` says whether the retry can repair an answer that lives in an OBJECT. A job
    run with a ``json_schema`` is judged on the object, so a policy that asks for the answer as
    text would ask for something its validator never reads — and `run_agent` refuses that
    pairing at the call rather than letting both halves stay silent. No default, so a new policy
    cannot be built without answering.
    """

    prompt_for: Callable[[str, str, str], str]
    keep_tools: bool
    schema_aware: bool


def _regenerate_prompt(original_request: str, sent: str, problem: str) -> str:
    """The generic correction: ask again, with the three things attached.

    ``sent`` arrives as a stream-json transcript. The model must be shown what it SAID, not the
    protocol that carried it — otherwise "what you sent" is a wall of JSON envelopes and the
    correction is spent explaining our own transport.

    Under ``--json-schema`` what it said is not its answer: the answer is the object the run's
    ``result`` event carries (`structured_output`), and the text around it is commentary the
    validator never read. A rejected object is therefore shown as itself, beside the words.
    """
    said = collect_assistant_text(sent).strip()
    answer = _structured_output(sent)
    if answer is not None:
        shown = json.dumps(answer, ensure_ascii=False)
        said = f"{said}\n\nThe structured object: {shown}" if said else shown
    return correction_prompt(original_request, said, problem)


#: Ask again from scratch with the problem attached. Safe ONLY for a job whose agent has no
#: tools, because a second full run repeats whatever the first run did. It shows a rejected
#: OBJECT back to the model, so it is the correction for a job run with a schema.
REGENERATE = CorrectionPolicy(prompt_for=_regenerate_prompt, keep_tools=True, schema_aware=True)

#: How much of the first pass's transcript the restatement carries. The summary is emitted last,
#: so the TAIL is the part that matters; a whole ingest transcript would otherwise spend the
#: remaining budget on protocol noise.
_RESTATE_TAIL_CHARS = 6000


def restate_summary(key: str) -> CorrectionPolicy:
    """Correct the ENVELOPE without redoing the work.

    The batch jobs fail in one specific way: the agent did everything — read the tickets, wrote
    the knowledge — and then malformed the single JSON object that reports it. Re-running would
    repeat every write, so the correction shows the model its own transcript and asks for the
    summary alone, with no tools to repeat anything with.

    TEXT-ONLY: it asks for the summary as text, so it is not for a job run with a
    ``json_schema`` — that job's validator reads the object (`schema_answer`), and a summary
    restated in text is one it never looks at. ``schema_aware=False`` makes `run_agent` refuse
    the pairing; the schema-aware correction is `REGENERATE`.
    """

    def _prompt(original_request: str, sent: str, problem: str) -> str:  # noqa: ARG001
        transcript = collect_assistant_text(sent)[-_RESTATE_TAIL_CHARS:]
        return (
            "Below is the transcript of work you have ALREADY completed.\n\n"
            f"{transcript}\n\n"
            "---\n"
            f"Your final summary was rejected: {problem}\n\n"
            "Do NOT repeat any of the work — every action above has already been performed, "
            "and doing it again would duplicate it. Report only what the transcript shows.\n\n"
            f'Reply with ONLY this JSON object and nothing else: {{"{key}": [ ... ]}}'
        )

    return CorrectionPolicy(prompt_for=_prompt, keep_tools=False, schema_aware=False)


#: The FLOOR below which a correction is not started. It is not the whole rule: what a
#: correction needs is at least as long as the attempt it repeats, and this number only
#: covers an attempt that cost almost nothing (a refusal the CLI returns in a moment).
#: An attempt that gets killed halfway is worse than a named skip: it costs the time AND
#: reports nothing. Measured 2026-10-21 on the live stand: a 221 s short call of a
#: knowledge review left 19 s, cleared this floor, and timed out after 16.
MIN_CORRECTION_SECONDS = 15

#: Indirected so tests can drive the budget arithmetic without sleeping.
_now = time.monotonic


def account_limit_error(said: str, resets_at: int = 0) -> ApplicationError:
    """What every host job fails with when the Claude account it runs under is at its limit.

    Raised from `run_agent` rather than returned as a failed attempt: the task did not run, so no
    job may file it as an answer it could not use, and a correction would end on the same limit.
    Typed and not retryable, because asking again before the limit lifts changes nothing — the
    caller that counts attempts waits instead (`ACCOUNT_LIMIT_ERROR_TYPE`), until the moment its
    first detail names (`account_limit_lifts` of the client's `resetsAt`; "" when none was named).
    BENIGN: the worker logs it in one line of its own, not as a failed activity with a traceback.
    """
    lifts = account_limit_lifts(resets_at)
    when = f" at {lifts}" if lifts else ""
    return ApplicationError(
        f"the Claude account the agent-job-worker runs under is at its limit ({said}); the job did "
        f"not run, and asking again before the limit lifts{when} changes nothing",
        lifts,
        type=ACCOUNT_LIMIT_ERROR_TYPE,
        non_retryable=True,
        category=ApplicationErrorCategory.BENIGN,
    )


def _gather(
    outcome: AgentOutcome,
    refusals_out: list[str] | None,
    answered_by_out: list[str] | None,
    failed_calls_out: list[FailedToolCall] | None,
) -> None:
    """Add what one attempt said besides its answer to the lists `run_agent`'s caller passed —
    across attempts, first-seen order, no duplicates; a list not passed is not kept."""
    if refusals_out is not None:
        # Accumulated across attempts rather than taken from the last one: a
        # correction runs with the tools dropped (see `CorrectionPolicy`), so the
        # final pass is precisely the one that cannot have been refused anything.
        for name in outcome.refused_tools:
            if name not in refusals_out:
                refusals_out.append(name)
    if answered_by_out is not None:
        for answering in outcome.answered_by:
            if answering not in answered_by_out:
                answered_by_out.append(answering)
    if failed_calls_out is not None:
        # Every attempt's: a search that failed the first pass is a defect whether or not the
        # correction got its answer another way.
        failed_calls_out.extend(failed_tool_calls(outcome.stdout))


async def run_agent(
    *,
    claude_binary: str,
    model: str,
    cwd: str,
    prompt: str,
    timeout_seconds: int,
    validate: Validator,
    correct: CorrectionPolicy | None,
    mcp_config_path: str = "",
    allowed_tools: str = "",
    refusals_out: list[str] | None = None,
    answered_by_out: list[str] | None = None,
    json_schema: str = "",
    label: str = "",
    failed_calls_out: list[FailedToolCall] | None = None,
) -> CorrectedResult:
    """Run the agent, validate what it produced, and correct it once if it was unusable.

    ``validate`` and ``correct`` are REQUIRED keyword arguments with no defaults, and the return
    value is the PARSED result rather than raw stdout. Together that means a new job cannot be
    written without deciding what a usable answer is and whether a bad one is worth a second
    attempt — the guarantee travels with the code instead of living in a list somebody must
    remember to extend. Pass ``correct=None`` to decline corrections; the outcome then says so
    rather than looking like a retry that failed.

    ``refusals_out``, when given, collects the tools the agent reached for and did not
    get — across every attempt, first-seen order, no duplicates. It is an out-parameter
    rather than part of the return value on purpose: the return type is
    :class:`CorrectedResult`, shared with rag-service's self-correction, and a refused
    tool is a fact about the CLI's tool surface rather than about correcting an answer.
    Putting it there would make every reader of that type carry a concept from a layer
    it does not belong to. Only the two jobs with a journal to write it into pass one.

    ``answered_by_out``, when given, collects the models the CLI's endpoint said answered
    (`answering_models`) — across every attempt, first-seen order, no duplicates. Every
    attempt, because a correction is shown the rejected answer and so both wrote the
    result. An out-parameter for the same reason as ``refusals_out``: it is a fact about
    the endpoint, not about correcting an answer. The review job passes one (ADR-166).

    ``json_schema``, when given, rides EVERY attempt, the correction included: the object is the
    answer the job's validator reads (`schema_answer`), and a correcting pass without the
    schema could only answer in the text the validator no longer reads. For the same reason a
    correction policy that is not ``schema_aware`` is refused here, before anything runs.

    ``failed_calls_out``, when given, collects every MCP call that answered with an error
    (`failed_tool_calls`) across every attempt — a search that failed the agent is a defect of the
    tool (R-KR-12), and only the stream can say so honestly.

    ``label`` names what this run is FOR in the worker's log ("2 unit(s) under 'svc'"). Jobs
    that run several calls at once need it: the cost line of a run that does not say which call
    it closes cannot be tied back to the work it measured.

    ``timeout_seconds`` is the budget for the WHOLE call, including any correction; each attempt
    gets what is left. So adding a correction can never push a job past a deadline its callers
    already derive from — for a job that spends the lot on its first pass the behaviour is
    exactly what it was before, plus a named reason for the skip.

    A correction is started only when what is left could hold ANOTHER attempt the size of the one
    that just failed (floor: ``MIN_CORRECTION_SECONDS``). Measured 2026-10-21: without that rule a
    221 s call of a 240 s budget cleared the 15 s floor on its 19 s remainder and was killed after
    16 — the time spent twice and nothing reported either time.
    """
    if json_schema and correct is not None and not correct.schema_aware:
        msg = (
            "a job run with a json_schema is judged on the structured object, and this "
            "correction asks for its answer as text, which the validator never reads; pass "
            "agent_runner.REGENERATE, or correct=None to decline corrections"
        )
        raise ValueError(msg)
    started = _now()
    # What the attempt that just ran took. A correction re-asks the SAME question on a prompt
    # that also carries the rejected answer, so the attempt just measured is the best estimate
    # of what the next one needs — and the only estimate this call has.
    spent_on_last_attempt = 0.0

    def _remaining() -> float:
        return timeout_seconds - (_now() - started)

    async def _ask(attempt_prompt: str, /, *, correcting: bool) -> Attempt:
        nonlocal spent_on_last_attempt
        left = _remaining()
        if left <= 0:
            return Attempt(failure="the time budget was exhausted before the run started")
        # A correcting pass may drop the job's tools entirely — see `CorrectionPolicy`.
        with_tools = not correcting or (correct is not None and correct.keep_tools)
        began = _now()
        outcome = await _spawn_agent(
            claude_binary=claude_binary,
            model=model,
            cwd=cwd,
            prompt=attempt_prompt,
            timeout_seconds=int(left),
            mcp_config_path=mcp_config_path if with_tools else "",
            allowed_tools=allowed_tools if with_tools else "",
            json_schema=json_schema,
            label=label,
        )
        spent_on_last_attempt = _now() - began
        _gather(outcome, refusals_out, answered_by_out, failed_calls_out)
        if not outcome.ok:
            return Attempt(failure=outcome.error)
        return Attempt(text=outcome.stdout)

    def _correct(original: str, sent: str, problem: str) -> Correction:
        left = _remaining()
        needs = max(float(MIN_CORRECTION_SECONDS), spent_on_last_attempt)
        if left < needs:
            return Correction(
                declined=(
                    f"only {max(0, int(left))}s of the {timeout_seconds}s budget remained, "
                    f"and a correction re-asks a question whose attempt took "
                    f"{int(spent_on_last_attempt)}s (never under {MIN_CORRECTION_SECONDS}s)"
                ),
            )
        assert correct is not None  # noqa: S101 — unreachable: the core skips when correct is None
        return Correction(prompt=correct.prompt_for(original, sent, problem))

    return await run_with_self_correction(
        _ask, prompt, validate, correct=None if correct is None else _correct,
    )


__all__ = [
    "DENIED_TOOLS",
    "MIN_CORRECTION_SECONDS",
    "REGENERATE",
    "AgentOutcome",
    "CorrectedResult",
    "CorrectionPolicy",
    "FailedToolCall",
    "account_limit_error",
    "answering_models",
    "build_agent_argv",
    "collect_assistant_text",
    "failed_tool_calls",
    "find_summary",
    "restate_summary",
    "run_agent",
    "SchemaAnswer",
    "schema_answer",
]
