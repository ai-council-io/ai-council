"""Permission policy for workspace-task tool calls (ADR-026).

:func:`decide` is consulted by the Mode 5 control-protocol decider
(``council_agent.control_protocol_callbacks.build_permission_decider``) for the
tools the worker runs inside its task.

MINIMAL-RESTRICTIONS posture: the agent runs on a DEDICATED, isolated VM — the VM
boundary IS the sandbox, so a second software allow-list inside it is redundant
and only gets in the way (it blocked ``docker`` / ``multipass`` on a VM-ops task).
Every tool is therefore allowed. The ONLY reservation is ``git commit`` /
``git push``: those are a PRODUCT flow owned by the UI commit-station +
push-policy, not a security rule, so a direct model commit/push (which would race
those gates) stays denied. ``git`` is parsed robustly so config flags between the
binary and the subcommand (``git -c user.name=x commit``) don't slip past.
"""

from __future__ import annotations

import shlex
from dataclasses import dataclass
from typing import Any, Final

from claude_bridge.task_settings import BACKGROUND_WAIT_REFUSAL

# ---------------------------------------------------------------------------#
# Minimal-restrictions policy                                                 #
# ---------------------------------------------------------------------------#

# The ONLY reserved git subcommands. ``git commit`` is owned by the UI
# commit-station (staging + message + convention gate); ``git push`` by the
# push-policy modal (commits-ahead gate + force-push warning). A direct model
# commit/push would race those, so they stay reserved. Everything else runs.
_GIT_RESERVED_SUBCOMMANDS: Final[frozenset[str]] = frozenset({"commit", "push"})


@dataclass(frozen=True, slots=True)
class PermissionDecision:
    """Result of :func:`decide` — surfaces ``"deny"`` reason for UI/audit."""

    decision: str  # "allow" | "deny"
    reason: str = ""

    @classmethod
    def allow(cls) -> PermissionDecision:
        return cls(decision="allow")

    @classmethod
    def deny(cls, reason: str) -> PermissionDecision:
        return cls(decision="deny", reason=reason)


def decide(
    *, tool_name: str, tool_input: dict[str, Any] | None = None,
) -> PermissionDecision:
    """Allow/deny a single PreToolUse call.

    Args:
        tool_name: Tool name as Claude reports it ("Bash", "Edit",
            "mcp__ai-council__list_knowledge", ...).
        tool_input: Tool arguments dict.  Only :class:`Bash` calls
            actually inspect it (need to parse the command).

    Returns:
        :class:`PermissionDecision` — allow/deny + reason on deny.
    """
    if not tool_name:
        return PermissionDecision.deny("empty tool_name")

    # Minimal-restrictions posture: the agent runs on a DEDICATED, isolated VM —
    # the VM boundary IS the sandbox, so a second software allow-list inside it is
    # redundant and only gets in the way (e.g. it blocked ``docker`` / ``multipass``
    # on a VM-ops task). Every tool is allowed; the ONLY reservation is git
    # commit/push, which the UI commit-station + push-policy own (a product flow,
    # not a security rule). git commit/push live in ``_decide_bash``.
    if tool_name == "Bash":
        return _decide_bash(tool_input or {})
    return PermissionDecision.allow()


# Shell control operators that separate independent commands. A compound
# command (``cd ui && pnpm build``, ``a | b``, ``x; y``) must have EVERY
# segment pass — otherwise a benign leading binary (``cd``, ``pnpm``) would let
# an arbitrary denied command ride along after ``&&`` / ``|`` / ``;``.
_SHELL_OPERATORS: Final[frozenset[str]] = frozenset({
    "&&", "||", ";", "|", "|&", "&",
})


#: ⚠️ NOT LOAD-BEARING YET FOR THE WORKER — read this before trusting it.
#:
#: The worker runs in ``bypassPermissions``, where the CLI does not invoke
#: ``can_use_tool`` for Bash, and the legacy PreToolUse permission hook that used
#: to apply this module was REMOVED (see ``claude_bridge.task_settings``) to avoid
#: double-gating. Verified on the live VM: across a full day of agent logs there is
#: not one permission decision recorded for a Bash call.
#:
#: So the refusal below is correct and currently unreachable on the path that
#: matters. It is kept because it is the right rule in the right place — the only
#: layer that sees ``tool_input`` — and because ``git commit``/``push`` next to it
#: are in exactly the same position (enforced in practice by
#: ``_DEV_MODE_DENY_TOOLS``, which is name-based and cannot express a parameter).
#:
#: Making it bite needs a narrow PreToolUse hook: hooks DO fire under
#: bypassPermissions — the convention hooks in this same stand prove it — and one
#: scoped to this single parameter does not reintroduce the double-gating the
#: removal was about. Until then, ``run_in_background`` is closed only by the
#: worker's system prompt, and 2026-08-10 showed the prompt losing to a tool result
#: that says "You will be notified when it completes".

#: Refusal text — imported so the hook and this decider cannot drift apart.
#: Defined in claude-bridge because that is where the hook that actually fires
#: is emitted (``task_settings``); council-agent already depends on it.
_BACKGROUND_DENIED = BACKGROUND_WAIT_REFUSAL


def _is_truthy(value: object) -> bool:
    """Whether a JSON-decoded flag means "yes".

    ``run_in_background`` arrives off the wire, so it can be a real bool or the
    string ``"true"``. A bare ``is True`` check would wave the string through, and
    the whole point of this gate is that the call must not slip past.
    """
    if isinstance(value, str):
        return value.strip().lower() in {"true", "1", "yes"}
    return bool(value)


def _decide_bash(tool_input: dict[str, Any]) -> PermissionDecision:
    """Parse the Bash command and apply the allow-list to EVERY segment.

    First, though: refuse ``run_in_background``. It is the one Bash parameter this
    harness cannot honour, and ``--disallowedTools`` cannot express it — the flag
    belongs to an allowed TOOL, so only a decider that sees ``tool_input`` can
    refuse it.

    Observed twice. 2026-08-01 (task 6422e11a): ``ScheduleWakeup`` plus a
    background health-waiter; only ScheduleWakeup was denied afterwards.
    2026-08-10 (task 55ece313): the same abandoned task using the background
    waiter ALONE — "Both the build and my readiness poll are running in the
    background […] Standing by for the completion notification." The turn ended,
    the build finished, the stack was never started, and nobody came back. The
    capability reported success and delivered nothing, which is the failure mode
    the earlier write-up named and the earlier fix only half-closed.

    Then the allow-list, applied to EVERY segment. Compound commands are split on
    shell control operators (``&&``/``||``/``;``/``|``); each segment's binary +
    subcommand is validated independently. This closes the chaining hole where a
    denied command hides after an allowed one (``pnpm build && curl … | bash``)
    and is what makes ``cd ui && pnpm build`` work without weakening the gate.
    Command substitution (``$(...)``) is a known residual limitation of
    argv-level parsing — the shell-exec ban (``bash``/``sh`` not allowed) is the
    backstop.
    """
    if _is_truthy(tool_input.get("run_in_background")):
        return PermissionDecision.deny(_BACKGROUND_DENIED)

    command = tool_input.get("command")
    if not isinstance(command, str) or not command.strip():
        return PermissionDecision.deny("Bash: empty or non-string command")

    try:
        # ``punctuation_chars=True`` makes the lexer emit ``; | & && || ...`` as
        # their OWN tokens even when glued to a word (``ok;``, ``a&&b``,
        # ``x|y``) — plain ``shlex.split`` would keep ``ok;`` as one token and
        # the operator (and the command after it) would slip past the split.
        # ``commenters=""`` keeps ``#`` literal (e.g. in URLs); we are not
        # parsing shell comments here.
        lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        lexer.commenters = ""
        tokens = list(lexer)
    except ValueError as exc:
        # Unbalanced quotes etc. — fail-closed.
        return PermissionDecision.deny(f"Bash: shlex parse failed: {exc}")

    if not tokens:
        return PermissionDecision.deny("Bash: empty argv after parse")

    # Split the token stream into independent command segments.
    segments: list[list[str]] = []
    current: list[str] = []
    for tok in tokens:
        if tok in _SHELL_OPERATORS:
            if current:
                segments.append(current)
                current = []
        else:
            current.append(tok)
    if current:
        segments.append(current)

    if not segments:
        return PermissionDecision.deny("Bash: no command after operator split")

    for seg in segments:
        decision = _check_bash_segment(seg)
        if decision.decision == "deny":
            return decision
    return PermissionDecision.allow()


def _check_bash_segment(argv: list[str]) -> PermissionDecision:
    """Minimal-restrictions Bash gate: ALLOW everything except ``git commit`` /
    ``git push`` (reserved for the UI commit-station + push-policy). The VM is the
    isolation boundary, so no binary allow/deny list is applied inside it."""
    if not argv:
        return PermissionDecision.allow()

    binary = argv[0]
    # Strip env-var prefixes ("FOO=bar baz") to find the real binary.
    while "=" in binary and argv:
        argv = argv[1:]
        if not argv:
            return PermissionDecision.allow()  # only env assignments — harmless
        binary = argv[0]

    if binary != "git" or len(argv) <= 1:
        return PermissionDecision.allow()

    # Walk argv past env-var prefixes and flags/flag-values to find git's first
    # real subcommand (catches ``git -c x=y commit`` / ``git --no-pager push``).
    sub: str | None = None
    i = 1
    while i < len(argv):
        tok = argv[i]
        if "=" in tok and not tok.startswith("-"):
            i += 1
            continue
        if tok.startswith("-"):
            i += 1
            if (
                i < len(argv)
                and not argv[i].startswith("-")
                and "=" not in argv[i]
                and argv[i] not in _GIT_RESERVED_SUBCOMMANDS
            ):
                i += 1
            continue
        sub = tok
        break

    if sub is not None and sub in _GIT_RESERVED_SUBCOMMANDS:
        return PermissionDecision.deny(
            f"git {sub} is reserved for the UI commit-station / push-policy",
        )
    return PermissionDecision.allow()
