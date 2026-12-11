"""Runner factory for workspace ``RunPrompt`` ops (P6.5, T6.10.b).

Maps ``provider`` strings emitted by the UI's task-creation modal +
``RunPromptRequest.provider`` field to a concrete ``Runner`` instance
under the :class:`Runner` protocol from claude-bridge runner-core.

Why a factory and not direct instantiation in ``handlers/run_prompt``:

* All three runners share the same ``(BridgeSettings, *, log, dev_mode)``
  constructor surface, but ClaudeCodeRunner additionally takes an
  optional ``permission_router``.  Centralising construction here keeps
  the run_prompt handler focused on the streaming / runner_registry
  life-cycle.

* Tests inject custom factories via the ``runner_factories`` parameter
  on the run_prompt handler — the same dependency-injection pattern
  ``handlers/suggest_commit_message`` already uses.

PermissionRouter ownership
--------------------------

ClaudeCodeRunner in ``dev_mode=True`` (workspace task posture) needs a
:class:`PermissionRouter` instance to bridge PreToolUse hook decisions
into ``runner.answer_permission`` calls (T7.2.f).  The factory creates
a fresh router per turn and hands it to the runner; both die together
when the turn cleanup drops the runner from ``_runner_registry``.

Codex / Gemini runners do not have an in-stream approval channel
(ADR-026 §3 divergence) — sandbox / yolo mode is the only safety net.
They ignore ``permission_router``; the factory does not pass one to
them.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Protocol

import structlog
from claude_bridge.claude_code_runner import ClaudeCodeRunner
from claude_bridge.codex_runner import CodexRunner
from claude_bridge.config import BridgeSettings
from claude_bridge.gemini_runner import GeminiCLIRunner
from claude_bridge.permission_router import PermissionRouter
from claude_bridge.question_router import QuestionRouter
from claude_bridge.runner_protocol import Runner

from council_agent.control_protocol_callbacks import (
    MentorTriage,
    build_permission_decider,
    build_plan_reviewer,
)
from council_agent.task_identity import TaskProcess

logger = structlog.get_logger(__name__)


class _RunnerWithRouter(Protocol):
    """Internal type for the ``(runner, permission_router | None)`` tuple."""

    permission_router: PermissionRouter | None


#: A runner started without a task's process runs claude on the host, in this agent's environment.
_ON_THE_HOST = TaskProcess()


# Public providers vocabulary — matches ADR-026 §3 + UI task creation
# modal (T7.7) + ``RunPromptRequest.provider`` field validation.
SUPPORTED_PROVIDERS: frozenset[str] = frozenset({"claude-code", "codex", "gemini"})


# Per-provider field on BridgeSettings holding the model id.  Mirrors
# ``handlers/suggest_commit_message._PROVIDER_MODEL_FIELD``.
_PROVIDER_MODEL_FIELD: dict[str, str] = {
    "claude-code": "claude_model",
    "codex": "codex_model",
    "gemini": "gemini_model",
}


# Factory signature exposed for test injection.  All three runners
# accept ``(settings, *, log, dev_mode)``; ClaudeCodeRunner additionally
# accepts ``permission_router``.  We keep the public typing wide
# (``Callable[..., Runner]``) so test stubs can supply any matching
# constructor without re-declaring keyword args.
RunnerCtor = Callable[..., Runner]


# Module-level default registry.  Tests can patch via monkeypatch or
# pass an alternate dict to :func:`build_runner_for_workspace`.
DEFAULT_RUNNER_CTORS: dict[str, RunnerCtor] = {
    "claude-code": ClaudeCodeRunner,
    "codex": CodexRunner,
    "gemini": GeminiCLIRunner,
}


class UnknownProviderError(ValueError):
    """Raised when ``provider`` is not in :data:`SUPPORTED_PROVIDERS`."""


def build_runner_for_workspace(
    *,
    provider: str,
    model: str,
    settings: BridgeSettings,
    log: structlog.BoundLogger | None = None,
    runner_ctors: dict[str, RunnerCtor] | None = None,
    dev_mode: bool = True,
    mentor_triage: MentorTriage | None = None,
    process: TaskProcess = _ON_THE_HOST,
) -> tuple[Runner, PermissionRouter | None]:
    """Construct a workspace-task runner under the :class:`Runner` protocol.

    Always passes ``dev_mode=True`` — workspace tasks need editing
    permissions, which is what ``dev_mode`` flips on.

    Args:
        provider: One of ``SUPPORTED_PROVIDERS``.  Anything else raises
            :exc:`UnknownProviderError`.
        model: Model id within the chosen provider (e.g. ``"sonnet"``,
            ``"gpt-5"``, ``"gemini-2.5-pro"``).  Empty string leaves the
            runner's built-in default in place.
        settings: Base :class:`BridgeSettings`.  The factory mutates a
            single field (the per-provider model attribute) when
            ``model`` is non-empty.  Caller owns the settings instance —
            pass a freshly-loaded one per call to avoid cross-task
            interference.
        log: Optional structlog logger threaded into the runner.
        runner_ctors: Test override.  Defaults to
            :data:`DEFAULT_RUNNER_CTORS`.
        process: Where a claude-code runner starts claude (a Model B container, or the
            host) and the environment that makes it act as the task's owner. The host and
            the agent's own environment by default.

    Returns:
        ``(runner, permission_router)`` — ``permission_router`` is non-
        ``None`` only for the ``"claude-code"`` provider (the only
        runner with an in-stream approval channel).

    Raises:
        UnknownProviderError: ``provider`` not supported.
    """
    ctors = runner_ctors or DEFAULT_RUNNER_CTORS

    if provider not in ctors:
        accepted = ", ".join(sorted(ctors.keys()))
        msg = (
            f"unknown provider: {provider!r} — accepted: {accepted}"
        )
        raise UnknownProviderError(msg)

    # Claude's model travels as a constructor argument (a turn input). Codex/Gemini
    # still carry a default on the settings object, so their per-task override is an
    # assignment.
    claude_model = ""
    if model:
        if provider == "claude-code":
            claude_model = model
        else:
            field_name = _PROVIDER_MODEL_FIELD.get(provider)
            if field_name is None:
                # Should not happen — keys of _PROVIDER_MODEL_FIELD must
                # match SUPPORTED_PROVIDERS — but defend so a future
                # provider addition that forgets to update this map fails
                # loudly rather than silently dropping the model override.
                msg_field = (
                    f"provider {provider!r} has no model-field mapping in "
                    "_PROVIDER_MODEL_FIELD — extend the registry"
                )
                raise UnknownProviderError(msg_field)
            # BridgeSettings is a pydantic-settings model — assignment
            # triggers field validation automatically.
            setattr(settings, field_name, model)

    ctor = ctors[provider]
    bound_log = log or logger

    if provider == "claude-code":
        # Mode 5 control protocol. Inject the question router + the static permission
        # policy (git commit/push reservation) + the mentor's advisory plan reviewer
        # (triage on ExitPlanMode) so the runner can drive the can_use_tool dispatcher.
        # The live mentor's per-action steer is NOT wired here: it watches the worker's
        # output stream and steers via a follow-up message (run_prompt), mode-independent.
        # PermissionRouter is retained for the (dormant) answer_permission seam.
        router = PermissionRouter()
        runner_obj = ctor(
            settings,
            log=bound_log,
            model=claude_model,
            dev_mode=dev_mode,
            permission_router=router,
            question_router=QuestionRouter(),
            permission_decider=build_permission_decider(),
            plan_reviewer=build_plan_reviewer(mentor_triage),
            # Model B: the claude worker runs inside the task's sysbox container (host when None),
            # with the environment that makes it act as the task's owner (RN-3.1).
            exec_target=process.exec_target, child_environment=process.environment,
        )
    else:
        # Codex / Gemini ignore the permission router (sandbox / yolo
        # is the only safety net per ADR-026 §3 divergence).  Pass none.
        # The process (Model B container, owner environment) is claude-code-only for now.
        runner_obj = ctor(settings, log=bound_log, dev_mode=dev_mode)
        router = None

    # The Runner protocol is @runtime_checkable — assert here so that
    # boot-time misconfigurations (operator wired a non-conforming
    # class into the registry) surface with a clear message rather
    # than as an obscure attribute error during run_turn.
    if not isinstance(runner_obj, Runner):
        msg_runner = (
            f"runner constructor {ctor!r} returned a non-Runner "
            f"instance: {type(runner_obj).__name__}"
        )
        raise TypeError(msg_runner)

    return runner_obj, router


def build_settings() -> BridgeSettings:
    """Load fresh :class:`BridgeSettings` from environment.

    Module-level helper so callers don't import :class:`BridgeSettings`
    directly — keeps the factory the single seam for runner construction.
    Tests inject a stub via the ``settings_factory`` parameter on
    :func:`run_prompt_handler` (parallel to ``suggest_commit_message``).
    """
    return BridgeSettings()  # type: ignore[call-arg]  # pydantic-settings env load


__all__ = [
    "DEFAULT_RUNNER_CTORS",
    "SUPPORTED_PROVIDERS",
    "RunnerCtor",
    "UnknownProviderError",
    "build_runner_for_workspace",
    "build_settings",
]


# Silence unused-import warning on internal Protocol marker — used only
# for documentation / future optional runtime check.
_ = _RunnerWithRouter
_ = Any
