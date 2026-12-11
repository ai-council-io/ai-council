"""``SuggestCommitMessage`` op handler (T8.2.a, ADR-026 multi-runner).

Council assembles the one-shot prompt server-side via
``claude_bridge.commit_message.build_commit_message_prompt`` (staged
diff + project ``commit-message-format`` convention + recent commits)
and ships it down here.  This handler picks the runner matching the
task's configured backend, spawns it once against the task's stand
directory, drains the resulting event stream into the final commit
text via ``extract_commit_message_from_events``, and returns it to
Council.

Why the prompt assembly is on the Council side, not here
--------------------------------------------------------

The convention text lives in Neo4j (graph-service); Council is the
side that owns the graph round-trip.  The agent already has the
staged diff under its working directory and could inline a `git diff
--staged` call, but that splits prompt assembly across two processes
and complicates the fallback (graph-service unreachable → use the
bridge's ``_FALLBACK_CONVENTION``).  Keeping all prompt assembly on
Council's side puts a single ``RpcResponse.error`` between Council
and the LLM call — clean failure model.

LLM API keys, vendor CLI binaries, and per-task model selection all
stay on the VM.  Council never sees them; this handler only forwards
what the operator already configured (`provider` + `model` per task).
"""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import structlog
from ai_council_proto.ai_council.agent.v1 import (
    SuggestCommitMessageRequest,
    SuggestCommitMessageResponse,
)
from claude_bridge.claude_code_runner import ClaudeCodeRunner
from claude_bridge.codex_runner import CodexRunner
from claude_bridge.commit_message import (
    CommitMessageGenerationError,
    extract_commit_message_from_events,
)
from claude_bridge.config import BridgeSettings
from claude_bridge.gemini_runner import GeminiCLIRunner

from council_agent.task_id_validation import validate_task_id

logger = structlog.get_logger(__name__)


# Provider → (runner factory, BridgeSettings field name for model
# override).  Keyed by the public ``provider`` strings the UI's task
# creation modal emits and that ADR-026 §3 names.  The factory signature
# is `(settings: BridgeSettings, *, log: structlog.BoundLogger | None,
# dev_mode: bool) -> Runner` — same across all three runners.
RunnerFactory = Callable[..., Any]
_RUNNER_FACTORIES: dict[str, RunnerFactory] = {
    "claude-code": ClaudeCodeRunner,
    "codex": CodexRunner,
    "gemini": GeminiCLIRunner,
}
# ``claude-code`` is absent on purpose: its model is a runner constructor argument
# (a turn input). BridgeSettings has no chat/CLI model field any more — the AI chat's
# model is a PROJECT setting, and a workspace task names its own.
_PROVIDER_MODEL_FIELD: dict[str, str] = {
    "codex": "codex_model",
    "gemini": "gemini_model",
}

# Agent-side fallback budget for the op, in seconds. Mirrors Council's
# ``ai_council_shared.agent_budgets.SUGGEST_COMMIT_MESSAGE_BUDGET_SECONDS``
# — kept as a LOCAL constant because the VM bundle deliberately has no
# ai-council-shared dependency (see this package's pyproject comment).
# Used only when Council does not send ``timeout_seconds`` (mixed-version
# deploy); when the field is set, the request value wins.
_DEFAULT_TIMEOUT_SECONDS = 300
# Enforcement fires this far BELOW the budget so the agent's honest error
# response wins the race against the gateway's ``wait_for(budget)``
# DEADLINE_EXCEEDED — the caller must see the reason, not the transport
# status (incident 2026-08-07: a runner stuck in an agentic tool loop
# outlived every Council-side deadline with no bound on the VM).
_GRACE_SECONDS = 15.0


@dataclass
class SuggestCommitMessageOutcome:
    """Internal handler return type — dispatcher wraps into RpcResponse."""

    response: SuggestCommitMessageResponse
    error: str = ""


def _make_outcome(error: str) -> SuggestCommitMessageOutcome:
    """Failure outcome with empty response payload + the given error."""
    return SuggestCommitMessageOutcome(SuggestCommitMessageResponse(), error=error)


async def suggest_commit_message(
    request: SuggestCommitMessageRequest,
    *,
    work_dir: Path,
    runner_factories: dict[str, RunnerFactory] | None = None,
    settings_factory: Callable[[], BridgeSettings] | None = None,
) -> SuggestCommitMessageOutcome:
    """Run a one-shot LLM call to produce a commit message draft.

    ``runner_factories`` defaults to module-level ``_RUNNER_FACTORIES`` —
    tests inject stubs by passing this argument or by patching the
    module-level dict via ``monkeypatch.setitem``.

    ``settings_factory`` defaults to ``BridgeSettings()`` — wires in the
    operator's environment configuration.  Tests can supply a stub
    returning a deterministic settings object.
    """
    factories = runner_factories or _RUNNER_FACTORIES

    task_id_err = validate_task_id(request.task_id)
    if task_id_err is not None:
        return _make_outcome(task_id_err)

    if not request.prompt or not request.prompt.strip():
        return _make_outcome("prompt is required")

    provider = request.provider
    if provider not in factories:
        accepted = ", ".join(sorted(factories.keys()))
        return _make_outcome(
            f"unknown provider: {provider!r} — accepted: {accepted}"
        )

    target_dir = (work_dir / f"task-{request.task_id}").resolve()
    work_dir_resolved = work_dir.resolve()
    try:
        target_dir.relative_to(work_dir_resolved)
    except ValueError:
        return _make_outcome(
            f"refusing to spawn runner: target path {target_dir} resolved "
            f"outside work_dir {work_dir_resolved}"
        )
    if not target_dir.exists():
        return _make_outcome(f"task directory does not exist: {target_dir}")

    # Build runner-specific settings: load defaults from env, then apply
    # the per-task model override only when one was supplied (empty
    # string means "use the runner's built-in default").
    settings = (settings_factory or _build_settings)()
    claude_model = ""
    if request.model:
        if provider == "claude-code":
            # A turn input, not a setting (BridgeSettings no longer has one): the
            # runner takes it in its constructor.
            claude_model = request.model
        else:
            field_name = _PROVIDER_MODEL_FIELD[provider]
            # BridgeSettings is a pydantic-settings model — use ``setattr``
            # with the matching field name.  Field validation runs on assign.
            try:
                setattr(settings, field_name, request.model)
            except (ValueError, TypeError) as exc:  # pragma: no cover — pydantic
                return _make_outcome(
                    f"invalid model {request.model!r} for provider {provider!r}: {exc}"
                )

    runner_cls = factories[provider]
    # Council-side prompt assembly already followed Conventional Commits
    # rules (or whatever the project convention dictated) — this is a
    # one-shot, not a full workspace task session that needs editing
    # permissions.
    #
    # ``oneshot=True`` (Claude only — the flag was added to that runner
    # in the same fix that introduced this docstring) suppresses three
    # things that were silently truncating or poisoning the output:
    #
    #   1. The «you are analyzing this project, use MCP tools» analyst
    #      system prompt — it framed commit-message generation as
    #      exploration, so the model spent its turn on Bash(git diff) /
    #      Read tool calls.
    #   2. The ``--allowedTools`` whitelist — the same tools used to
    #      land in the runner's event stream as ``tool_start`` /
    #      ``tool_result`` events, which the one-shot extractor (only
    #      consumes ``text_delta``) discarded. The body of the commit
    #      message went out as tool output and got dropped, leaving
    #      only a short text-delta tail summary. (Since incident
    #      2026-08-07 the runner passes ``--tools ""`` — the CLI's
    #      explicit all-tools-off switch.)
    #   3. The stand project's settings sources — the stand is a clone
    #      of the analyzed repo and its ``.claude/settings.json`` hooks
    #      (UserPromptSubmit doc-reminder / project-conventions) fired
    #      on the one-shot prompt, injecting «store knowledge» text +
    #      a ~60 KB attachment into the tools-off run. The runner now
    #      passes ``--setting-sources user``: project + local sources
    #      dropped, user env (the VM's gateway config) kept.
    #
    # Codex / Gemini runners don't (yet) have the same flag — their
    # one-shot behavior is still TBD; this handler can pick it up the
    # same way once they do.
    runner_kwargs: dict[str, Any] = {"log": logger, "dev_mode": False}
    if provider == "claude-code":
        runner_kwargs["oneshot"] = True
        runner_kwargs["model"] = claude_model
    runner = runner_cls(settings, **runner_kwargs)

    logger.info(
        "SuggestCommitMessage: spawning runner",
        task_id=request.task_id, provider=provider,
        model=request.model or "(default)",
        prompt_length=len(request.prompt),
    )

    # Budget enforcement. Council sends its application budget in
    # ``request.timeout_seconds`` (0 on old Councils → local default).
    # Nothing else on the VM bounds this op: the dispatcher awaits the
    # handler unbounded, and the runner's own guards (stdout-idle
    # watchdog) never fire while the model keeps streaming tool output —
    # incident 2026-08-07 ran >11 min and outlived the gateway deadline,
    # then kept burning tokens after the caller had given up.
    timeout = float(request.timeout_seconds or _DEFAULT_TIMEOUT_SECONDS)
    enforced = max(timeout - _GRACE_SECONDS, 1.0)

    async def _generate() -> str:
        # ``run_turn`` is an async-generator function — calling it
        # returns the AsyncIterator immediately; ``await`` on the call
        # itself is wrong (raises ``TypeError: object async_generator
        # can't be used in 'await' expression``). The extractor below
        # drives the iterator with ``async for`` internally.
        events = runner.run_turn(
            message=request.prompt,
            project_path=str(target_dir),
            session_id=None,
            mcp_config_path="",
            attachment_paths=None,
        )
        return await extract_commit_message_from_events(events)

    try:
        commit_text = await asyncio.wait_for(_generate(), timeout=enforced)
    except TimeoutError:  # asyncio.wait_for raises builtin TimeoutError (3.11+)
        logger.warning(
            "SuggestCommitMessage: budget exceeded",
            task_id=request.task_id, provider=provider,
            timeout_seconds=int(timeout),
        )
        return _make_outcome(
            f"commit message generation timed out after {int(timeout)}s "
            "on the developer VM — no draft was produced; retry the "
            "generation"
        )
    except CommitMessageGenerationError as exc:
        logger.warning(
            "SuggestCommitMessage: extractor refused",
            task_id=request.task_id, provider=provider, error=str(exc),
        )
        return _make_outcome(str(exc))
    finally:
        # Cleanup — runner.cancel() is idempotent and cheap when no
        # subprocess is in flight. On the timeout path this is what
        # kills the runner subprocess so a cancelled draft stops
        # consuming vendor tokens.
        try:
            await runner.cancel()
        except Exception as exc:  # noqa: BLE001 — defensive
            logger.warning(
                "SuggestCommitMessage: runner.cancel() raised",
                task_id=request.task_id, error=str(exc),
            )

    logger.info(
        "SuggestCommitMessage: completed",
        task_id=request.task_id, provider=provider,
        message_length=len(commit_text),
    )
    return SuggestCommitMessageOutcome(
        SuggestCommitMessageResponse(commit_message=commit_text),
    )


def _build_settings() -> BridgeSettings:
    """Construct a BridgeSettings from the environment.

    Wrapped so tests can swap it out cheaply via ``settings_factory``
    without touching env vars during a unit run.
    """
    return BridgeSettings()


# Re-exported so callers can ignore the underscore prefix on the
# module-level lookup table when patching from tests.
RUNNER_FACTORIES = _RUNNER_FACTORIES
PROVIDER_MODEL_FIELD = _PROVIDER_MODEL_FIELD


# Type alias re-exported for the dispatcher / orchestrator integration.
SendCallback = Callable[[Any], Awaitable[None]]
