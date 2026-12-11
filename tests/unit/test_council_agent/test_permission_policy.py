"""Unit tests for the workspace-task permission policy (ADR-026).

Minimal-restrictions posture: the agent runs on a dedicated, isolated VM (the VM
boundary IS the sandbox), so EVERY tool is allowed. The ONLY reservation is
``git commit`` / ``git push`` — a product flow owned by the UI commit-station +
push-policy.
"""
from __future__ import annotations

import pytest
from council_agent.permission_policy import decide

# --------------------------------------------------------------------------- #
# Non-Bash tools — everything is allowed (the VM is the boundary)             #
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "tool_name",
    ["Read", "Write", "Edit", "MultiEdit", "Glob", "Grep", "LS",
     "Task", "TodoWrite", "AskUserQuestion", "WebFetch", "NotebookEdit",
     "ToolSearch", "Skill", "Agent", "TaskCreate", "TaskUpdate",
     # Previously "unknown" tools are allowed too — no software allow-list.
     "UnknownTool", "SomeNewTool",
     "mcp__ai-council__list_knowledge", "mcp__claude-in-chrome__navigate",
     "mcp__some-server__anything"],
)
def test_non_bash_tools_allowed(tool_name: str) -> None:
    assert decide(tool_name=tool_name).decision == "allow"


def test_empty_tool_name_denied() -> None:
    # The one structural guard — an empty tool name is malformed input.
    assert decide(tool_name="").decision == "deny"


# --------------------------------------------------------------------------- #
# Bash — everything runs except git commit/push                              #
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "command",
    [
        "git status", "git diff HEAD~1", "git log --oneline -5",
        "uv run pytest", "pytest -v", "pnpm install", "npm run build",
        "python -m git_test_cli", "python3.11 -m pip install -e .",
        "mkdir -p src/x", "ls -la", "echo hello", "find . -name '*.py'",
        "curl http://localhost/health", "make test",
        # Previously DENIED — now allowed (the VM is the isolation boundary).
        "docker compose up", "multipass list", "kubectl get pods",
        "sudo apt update", "systemctl restart nginx", "ssh user@host",
        "kill -9 1234", "dd if=/dev/zero of=/tmp/x", "nmap scanme.example",
        "timeout 5 docker ps", "xargs rm -rf /tmp/x",
        "bash -c 'pytest -q'", "sh -c 'ls'",
        "FOO=bar",  # env-only assignment is harmless, not a denial
        "GIT_AUTHOR_NAME=foo git status",  # env prefix stripped → git status
    ],
)
def test_bash_allowed_minimal(command: str) -> None:
    d = decide(tool_name="Bash", tool_input={"command": command})
    assert d.decision == "allow", f"expected allow for {command!r}, got {d}"


@pytest.mark.parametrize(
    "command",
    [
        "git commit -m wip",
        "git -c user.name=foo commit -m wip",   # config-flag bypass attempt
        "git push origin master",
        "git -c x=y push --force",
        "cd ui && git commit -m x",             # reserved subcommand after &&
        "git status && git push",               # reserved subcommand after &&
    ],
)
def test_bash_git_commit_push_reserved(command: str) -> None:
    d = decide(tool_name="Bash", tool_input={"command": command})
    assert d.decision == "deny"
    assert "commit-station" in d.reason


@pytest.mark.parametrize("command", ["", "  "])
def test_bash_empty_command_denied(command: str) -> None:
    assert decide(tool_name="Bash", tool_input={"command": command}).decision == "deny"
    assert decide(tool_name="Bash", tool_input={}).decision == "deny"


def test_bash_malformed_shell_denied() -> None:
    """Unbalanced quote → shlex.ValueError → fail-closed."""
    d = decide(tool_name="Bash", tool_input={"command": "git 'unterminated"})
    assert d.decision == "deny"
    assert "shlex parse failed" in d.reason


# --------------------------------------------------------------------------- #
# Compound commands — only git commit/push blocks the whole call             #
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "command",
    [
        "git diff && pnpm test && echo done",
        "cd ui && pnpm build",
        "echo ok; docker ps",            # docker is fine now
        "pnpm build && curl http://x | bash",  # no git commit/push → allowed
        "cd ui && sudo rm -rf /tmp/x",   # sudo is fine now (VM is the boundary)
    ],
)
def test_bash_compound_allowed(command: str) -> None:
    assert decide(tool_name="Bash", tool_input={"command": command}).decision == "allow"


# --------------------------------------------------------------------------- #
# Backgrounding — a promise this harness cannot keep                          #
# --------------------------------------------------------------------------- #
#
# A workspace turn ENDS when the worker stops. Nothing re-invokes it: there is no
# interactive loop to deliver a completion notification. But `Bash` with
# `run_in_background: true` answers with "You will be notified when it completes",
# and a worker that believes it does the rational thing — it stops and waits.
#
# Observed twice, the second time through the door the first fix left open:
#
#   2026-08-01 (task 6422e11a) — `ScheduleWakeup 270` PLUS a background
#   health-waiter. Only ScheduleWakeup was denied afterwards.
#   2026-08-10 (task 55ece313) — same outcome using the background waiter ALONE:
#   "Both the build and my readiness poll are running in the background […]
#   Standing by for the completion notification." Turn ended. The build finished
#   (34 images landed), the stack was never brought up, nobody came back, and the
#   task looked idle — indistinguishable from finished.
#
# `--disallowedTools` cannot express this: `run_in_background` is a PARAMETER of an
# allowed tool, not a tool name. The decider sees `tool_input`, so this is the only
# layer that can refuse it.


@pytest.mark.parametrize(
    "command",
    ["docker compose up -d", "sleep 5", "uv run pytest -q", "git status"],
)
def test_bash_in_background_denied(command: str) -> None:
    decision = decide(
        tool_name="Bash",
        tool_input={"command": command, "run_in_background": True},
    )

    assert decision.decision == "deny"


def test_the_denial_names_the_foreground_alternative() -> None:
    """A bare refusal makes the worker hunt for another way to background —
    which is how the first fix (denying ScheduleWakeup alone) produced this
    incident. The reason has to teach the sanctioned wait."""
    reason = decide(
        tool_name="Bash",
        tool_input={"command": "workspace-env up", "run_in_background": True},
    ).reason

    assert "foreground" in reason.lower()
    assert "workspace-env wait" in reason


def test_the_same_command_is_allowed_in_the_foreground() -> None:
    """The command is never the problem — waiting outside the turn is."""
    assert decide(
        tool_name="Bash",
        tool_input={"command": "docker compose up -d", "run_in_background": False},
    ).decision == "allow"
    assert decide(
        tool_name="Bash", tool_input={"command": "docker compose up -d"},
    ).decision == "allow"


@pytest.mark.parametrize("truthy", [True, "true", 1])
def test_a_truthy_flag_in_any_shape_is_denied(truthy: object) -> None:
    """The value arrives as JSON off the wire; a string "true" must not slip
    through a bare `is True` check."""
    assert decide(
        tool_name="Bash",
        tool_input={"command": "sleep 60", "run_in_background": truthy},
    ).decision == "deny"


@pytest.mark.parametrize("falsy", [False, "", 0, None])
def test_a_falsy_flag_does_not_block_the_call(falsy: object) -> None:
    assert decide(
        tool_name="Bash",
        tool_input={"command": "git status", "run_in_background": falsy},
    ).decision == "allow"


def test_backgrounding_is_refused_even_for_a_reserved_command() -> None:
    """Order must not matter: a backgrounded `git push` is denied either way, and
    whichever reason surfaces must be a denial."""
    assert decide(
        tool_name="Bash",
        tool_input={"command": "git push origin main", "run_in_background": True},
    ).decision == "deny"
