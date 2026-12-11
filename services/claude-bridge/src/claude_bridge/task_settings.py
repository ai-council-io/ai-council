"""Workspace-task `.claude/settings.json` generator (ADR-026).

Writes the `.claude/settings.json` the Claude CLI auto-loads from the task
workspace root when the runner spawns. Its sole remaining job is to wire the
**AI Council hooks** a task takes (+ a project ``env``). The agent's user has no
global registration (ADR-223), so :data:`TASK_HOOKS` is every Council hook a task
gets, each in the shape ``council-hooks/hook-registrations.json`` gives it —
held there by ``test_a_task_takes_its_hooks_as_the_installer_registers_them.py``.

Permission gating is NO LONGER done here: workspace (dev_mode) turns run over the
bidirectional control protocol (``--permission-prompt-tool stdio``), which gates
every tool via ``can_use_tool`` (see ``control_protocol.py`` /
``can_use_tool_dispatch.py``). The legacy PreToolUse permission hook + Unix
socket + PermissionServer were removed — keeping both would double-gate every
tool call.

Pure builder (:func:`build_task_settings_json`) + I/O wrapper
(:func:`write_task_settings_file`) so the unit surface stays in-memory.
"""

from __future__ import annotations

import json
import shlex
from dataclasses import dataclass
from pathlib import Path
from typing import Any

#: The env var through which a hook names the run that spawned its CLI to Council
#: (``ai_council_shared.mcp_config.SPAWNER_SESSION_ENV``). The runner core carries no
#: ``ai-council-shared`` dependency, so the name is spelled here and held to the shared
#: constant by a test rather than imported.
SPAWNER_SESSION_ENV = "AI_COUNCIL_SPAWNER_SESSION_ID"

#: Why a backgrounded Bash call is refused, in the words the worker reads.
#:
#: Names the sanctioned wait rather than just saying no. A bare refusal is what
#: produced the second incident: once ``ScheduleWakeup`` was denied the worker
#: simply reached for the next thing that looked like it worked. What has to change
#: is its model of WHERE waiting happens, not the count of doors that are shut.
#:
#: Single source of truth for both enforcement points — this hook (which fires) and
#: ``council_agent.permission_policy`` (which will, if ``can_use_tool`` ever sees
#: Bash). Two copies of this wording would drift.
BACKGROUND_WAIT_REFUSAL = (
    "run_in_background is not available in a workspace turn. The turn ENDS when "
    "you stop, and nothing re-invokes it — no completion notification can ever "
    "reach you, so a backgrounded command is abandoned, not awaited. Wait in the "
    "FOREGROUND instead, inside this turn, where the wait is visible as a running "
    "step: `workspace-env wait` for a stack coming up, or a blocking poll such as "
    "`until curl -sf localhost/health/ready; do sleep 5; done`."
)

#: Truthiness per JSON type, spelled out instead of leaning on jq's own rules.
#:
#: jq disagrees with every other language here: `0` and `""` are TRUTHY to it, so a
#: bare `if $v then` blocked `run_in_background: 0`. Types are therefore handled
#: one at a time, matching ``permission_policy._is_truthy``.
_BACKGROUND_FLAG_FILTER = (
    "(.tool_input.run_in_background // false) as $v "
    '| ($v | type) as $t '
    '| if $t == "boolean" then $v '
    'elif $t == "number" then ($v != 0) '
    'elif $t == "string" then (($v | ascii_downcase) as $s '
    '| $s == "true" or $s == "1" or $s == "yes") '
    "else false end"
)

#: PreToolUse command that refuses a backgrounded Bash call.
#:
#: Inline rather than a shipped script: nothing extra has to reach the per-task
#: container, and it cannot drift out of sync with the settings that reference it.
#: Exit 2 is the block protocol (stderr goes back to the model). Anything jq
#: cannot parse leaves the ``if`` false and the call proceeds — a broken hook must
#: not wedge every Bash call in every task, which would trade an abandoned turn
#: for a dead one.
#:
#: The message is shell-QUOTED, never interpolated.
#:
#: It contains backticks (``workspace-env wait``, and a shell example), and inside
#: double quotes those are COMMAND SUBSTITUTION: the first version of this hook
#: executed the ``curl`` from its own refusal text and printed the UI's HTML to
#: stderr instead of the message. Caught because the test RUNS the command rather
#: than matching its source. ``shlex.quote`` also keeps the next editor safe — an
#: apostrophe in "don't" would otherwise break the quoting.
_BACKGROUND_WAIT_HOOK_COMMAND = (
    f"if jq -e {shlex.quote(_BACKGROUND_FLAG_FILTER)} >/dev/null 2>&1; "
    f"then printf %s {shlex.quote(BACKGROUND_WAIT_REFUSAL)} >&2; exit 2; fi; exit 0"
)


@dataclass(frozen=True)
class HookEndpoints:
    """Where a task's hooks reach Council when their config.json would point elsewhere.

    ``api_url`` is stamped as ``AI_COUNCIL_URL`` (the gateway); ``mcp_url`` as ``AI_COUNCIL_MCP_URL``,
    the endpoint the task's worker dials, where the hooks have the project rules rendered (HK-1.2).
    Empty: not stamped, and the hooks keep their config.json.
    """

    api_url: str = ""
    mcp_url: str = ""


@dataclass(frozen=True)
class TaskHook:
    """One registration of a hook from the package, in the shape ``hook-registrations.json`` gives it."""

    event: str
    matcher: str
    script: str
    timeout: int
    is_async: bool = False


#: The Council hooks a task takes: the delivery of knowledge and rules, what that delivery
#: needs to work — the drain of its queue (``council-hooks deliver-to-agent``), the record of what an MCP
#: read showed whole, the render reports, the clean-up of its state — and the task's working
#: note (AM-12.2). Chosen by the owner on 2026-11-12
#: (``knowledge/note/57064792b4d74f29bd652c2d94af208c``).
TASK_HOOKS: tuple[TaskHook, ...] = (
    TaskHook("SessionStart", "", "council-hooks cleanup-dedup", 5),
    TaskHook("SessionStart", "", "council-hooks task-note", 10),
    TaskHook("SessionEnd", "", "council-hooks cleanup-dedup", 5),
    TaskHook("UserPromptSubmit", "", "council-hooks project-conventions", 35),
    TaskHook("UserPromptSubmit", "", "council-hooks doc-reminder", 5),
    TaskHook("PreToolUse", "Write|Edit|MultiEdit|Bash|Read", "council-hooks context", 35),
    TaskHook("PreToolUse", "Write|Edit|MultiEdit|Bash|Read", "council-hooks deliver-to-agent", 20),
    TaskHook("PostToolUse", "Write|Edit|MultiEdit|Bash", "council-hooks reanalyze", 10, is_async=True),
    TaskHook("PostToolUse", "Bash", "council-hooks workspace-env-urls", 20),
    TaskHook("PostToolUse", "mcp__ai-council__get_knowledge|mcp__ai-council__brief_me_on",
             "council-hooks knowledge-read", 5),
    TaskHook("Stop", "", "council-hooks knowledge-render-report", 10, is_async=True),
)

_NOT_CHOSEN = "not taken by tasks: the owner's choice of 2026-11-12"

#: Every other script ``hook-registrations.json`` registers, and why a task does not take it.
NOT_TAKEN_BY_TASKS: dict[str, str] = {
    "council-hooks self-update": "the agent keeps the hooks package itself (council_agent.hooks_package, ADR-223)",
    "council-hooks install-status": "it tells a person what the hooks install and self-update left; "
                                    "the agent keeps the package itself and reports its own install "
                                    "(ADR-223)",
    "council-hooks update-notice": "reports what a self-update replaced, and a task never self-updates",
    "council-hooks session-marker": "publishes the session for the stdio MCP bridge; a task reaches MCP over http "
                         "with a config of its own, without the bridge",
    "council-hooks kb-gate": _NOT_CHOSEN,
    "council-hooks kb-marker": f"{_NOT_CHOSEN}; it opens the knowledge-base gate, which a task does not take",
    "council-hooks recall-trigger": _NOT_CHOSEN,
    "council-hooks completion-check": _NOT_CHOSEN,
    "council-hooks finish-analysis": _NOT_CHOSEN,
    "council-hooks knowledge-provenance": _NOT_CHOSEN,
    "council-hooks knowledge-tree": _NOT_CHOSEN,
    "council-hooks session-link": _NOT_CHOSEN,
    "council-hooks agent-telemetry": _NOT_CHOSEN,
}


#: The hook program beside the package — ``<hooks root>/ai-council-bin/council-hooks``, where the agent
#: keeps it (``council_agent.hooks_package.PROGRAM_DIR``) and from where the task's container mounts it
#: at the same path (``council_agent.workspace_container.build_mounts``).
PROGRAM_DIR = "ai-council-bin"
PROGRAM = "council-hooks"


def _command(conventions_dir: str, hook: TaskHook) -> dict[str, Any] | None:
    """The settings entry of one hook: a package script by its path; a hook on the program as the
    installer registers it for Claude Code (``command`` + ``args``, no shell, HK-D7) — or None when
    the program is not beside the package, so the task runs without that hook rather than failing it
    on every call."""
    name, _, subcommand = hook.script.partition(" ")
    if name != PROGRAM:
        return {"type": "command", "command": f"{conventions_dir}/{hook.script}", "timeout": hook.timeout}
    program = Path(conventions_dir).parent / PROGRAM_DIR / PROGRAM
    if not program.is_file():
        return None
    return {"type": "command", "command": str(program), "args": ["--agent", "claude-code", subcommand],
            "timeout": hook.timeout}


def _package_hooks(conventions_dir: str) -> dict[str, list[dict[str, Any]]]:
    """The settings ``hooks`` groups for :data:`TASK_HOOKS`, per event."""
    groups: dict[str, list[dict[str, Any]]] = {}
    for hook in TASK_HOOKS:
        command = _command(conventions_dir, hook)
        if command is None:
            continue
        if hook.is_async:
            command["async"] = True
        group: dict[str, Any] = {"matcher": hook.matcher} if hook.matcher else {}
        group["hooks"] = [command]
        groups.setdefault(hook.event, []).append(group)
    return groups


def build_task_settings_json(
    *,
    task_id: str = "",
    project_name: str = "",
    conventions_hooks_dir: str | None = None,
    endpoints: HookEndpoints | None = None,
) -> dict[str, Any]:
    """Return a JSON-serialisable settings dict for Claude Code.

    Args:
        project_name: The state-service ``Project.name``. When non-empty it is
            stamped into the settings ``env`` block as ``AI_COUNCIL_PROJECT_NAME``
            — Claude Code exposes ``env`` to hook subprocesses, and the convention
            hooks resolve the project by name (the stand dir is ``task-<id>``,
            which they cannot resolve alone).
        conventions_hooks_dir: Absolute path to the installed
            ``ai-council-conventions`` hook package on the VM (typically
            ``~/.claude/hooks/ai-council-conventions``). When provided AND the
            directory exists, :data:`TASK_HOOKS` and the task-only hooks are
            registered. ``None`` or a missing dir → no hooks (graceful degradation
            when the package isn't installed).
        endpoints: Where the hooks reach Council (:class:`HookEndpoints`), stamped
            into the ``env`` block, which the hook program (``council-hooks``) honours
            before ``config.json``. ``None`` stamps neither.

    Returns:
        Settings dict. Never empty: the backgrounding refusal hook is
        unconditional, so the ``hooks`` block is always present.
    """
    # The backgrounding refusal is registered FIRST and UNCONDITIONALLY.
    #
    # Everything else in this file is optional by design: a VM without the
    # conventions package degrades to no hooks. This one is not a convention, it is
    # an invariant about how a workspace turn ends — a worker that backgrounds its
    # wait abandons the task on every VM, package or no package — so it must not
    # inherit that optionality, and `{}` is no longer a possible return.
    settings: dict[str, Any] = {
        "hooks": {
            "PreToolUse": [
                {
                    "matcher": "Bash",
                    "hooks": [
                        {
                            "type": "command",
                            "command": _BACKGROUND_WAIT_HOOK_COMMAND,
                            "timeout": 5,
                        },
                    ],
                },
            ],
        },
    }

    env = _settings_env(task_id, project_name, endpoints or HookEndpoints())
    if env:
        settings["env"] = env

    # Package hooks — only when the package is actually installed on this
    # host, so a VM without the hooks degrades gracefully to no hooks.
    conv = Path(conventions_hooks_dir) if conventions_hooks_dir else None
    if conv is not None and conv.is_dir():
        # Extend, never replace: the backgrounding refusal above is already in
        # ``PreToolUse`` and an assignment would silently drop it.
        for event, groups in _package_hooks(str(conv)).items():
            settings["hooks"].setdefault(event, []).extend(groups)

    return settings


def _settings_env(task_id: str, project_name: str, endpoints: HookEndpoints) -> dict[str, str]:
    """The ``env`` block, which Claude Code hands every hook subprocess (incl. headless ``claude -p``)."""
    env: dict[str, str] = {}
    if project_name:
        env["AI_COUNCIL_PROJECT_NAME"] = project_name
    # AM-12.2: the task's own id, so a hook can fetch the task's working note without
    # guessing. Deliberately NOT derived from the stand directory name or looked up by
    # `stand_path`: the id is known HERE, at the moment the stand is set up, and every
    # derivation downstream would be a second source of truth that can disagree.
    if task_id:
        env["AI_COUNCIL_TASK_ID"] = task_id
        # ADR-098: the task is the run its worker's hooks report under, beside the CLI's own
        # session id. The worker's MCP calls name the same id (the dispatcher's per-task MCP
        # config), so a knowledge write finds its own tree's branch reading by session instead
        # of falling through to the per-project bucket every task of the project writes into.
        env[SPAWNER_SESSION_ENV] = task_id
    if endpoints.api_url:
        env["AI_COUNCIL_URL"] = endpoints.api_url
    if endpoints.mcp_url:
        env["AI_COUNCIL_MCP_URL"] = endpoints.mcp_url
    return env


def write_task_settings_file(
    *,
    task_dir: Path,
    task_id: str = "",
    project_name: str = "",
    conventions_hooks_dir: str | None = None,
    endpoints: HookEndpoints | None = None,
) -> Path:
    """Write the settings dict to ``<task_dir>/.claude/settings.json``.

    Creates ``<task_dir>`` and ``<task_dir>/.claude`` if they don't exist.
    Overwrites an existing settings file (re-running task setup is normal).

    Returns:
        The absolute path to the written ``settings.json`` file.
    """
    settings = build_task_settings_json(
        task_id=task_id,
        project_name=project_name,
        conventions_hooks_dir=conventions_hooks_dir,
        endpoints=endpoints,
    )
    settings_dir = task_dir / ".claude"
    settings_dir.mkdir(parents=True, exist_ok=True)
    settings_path = settings_dir / "settings.json"
    settings_path.write_text(
        json.dumps(settings, indent=2) + "\n",
        encoding="utf-8",
    )
    return settings_path.resolve()
