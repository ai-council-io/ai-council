"""The gate that actually fires: a PreToolUse hook refusing `run_in_background`.

A workspace turn ENDS when the worker stops; nothing re-invokes it. But
`Bash(run_in_background=true)` answers "You will be notified when it completes",
and a worker that believes it does the rational thing — it stops and waits.

Twice now, the second time through the door the first fix left open:

* 2026-08-01 (task 6422e11a) — `ScheduleWakeup` PLUS a background health-waiter.
  Only ScheduleWakeup was denied afterwards.
* 2026-08-10 (task 55ece313) — the same abandoned task using the background waiter
  ALONE: "Both the build and my readiness poll are running in the background […]
  Standing by for the completion notification." The turn ended, the build finished
  (34 images), the stack was never started, nobody came back.

Why a HOOK and not the two gates that already exist:

* `--disallowedTools` is name-based. `run_in_background` is a PARAMETER of an
  allowed tool, so it cannot be expressed there.
* `can_use_tool` sees `tool_input`, but the worker runs in `bypassPermissions`
  where the CLI does not invoke it for Bash. Verified on the live VM: across a
  full day of agent logs there is not one permission decision for a Bash call.
  `council_agent.permission_policy` therefore carries the rule but is unreachable
  on this path.

Hooks fire regardless of permission mode — the convention hooks in this same stand
prove it — so this is the one layer that both SEES the parameter and RUNS.

The command is tested by EXECUTING it against the hook's real stdin contract, not
by matching its source: a shell one-liner that looks right and exits 0 is exactly
the class of failure this whole incident is about.
"""
from __future__ import annotations

import json
import shutil
import subprocess

import pytest
from claude_bridge.task_settings import (
    BACKGROUND_WAIT_REFUSAL,
    build_task_settings_json,
)

pytestmark = pytest.mark.skipif(
    shutil.which("jq") is None, reason="hook command needs jq (present in the stand)"
)


def _hook_command() -> str:
    """The Bash PreToolUse command as it is written into settings.json."""
    settings = build_task_settings_json(project_name="p")
    for entry in settings["hooks"]["PreToolUse"]:
        if entry["matcher"] == "Bash":
            return entry["hooks"][0]["command"]
    msg = "no Bash PreToolUse hook registered"
    raise AssertionError(msg)


def _run(payload: dict) -> subprocess.CompletedProcess[str]:
    """Feed the hook its real stdin: the PreToolUse JSON envelope."""
    return subprocess.run(  # noqa: S602 — the command under test IS a shell string
        _hook_command(),
        shell=True,
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        timeout=30,
    )


def _bash(**tool_input: object) -> dict:
    return {"tool_name": "Bash", "tool_input": {"command": "sleep 5", **tool_input}}


class TestItBlocksBackgrounding:
    def test_a_backgrounded_call_exits_two(self) -> None:
        """Exit 2 is the PreToolUse block protocol: the call is refused and stderr
        is fed back to the model."""
        result = _run(_bash(run_in_background=True))

        assert result.returncode == 2

    def test_the_refusal_teaches_the_foreground_wait(self) -> None:
        """A bare "no" is how the first fix produced the second incident — the
        worker just reached for the next thing that looked like it worked."""
        result = _run(_bash(run_in_background=True))

        assert "foreground" in result.stderr.lower()
        assert "workspace-env wait" in result.stderr

    @pytest.mark.parametrize("truthy", [True, "true", "True", "1", "yes"])
    def test_a_truthy_flag_in_any_json_shape_is_blocked(self, truthy: object) -> None:
        """The value arrives as JSON off the CLI; a check that only matched a real
        bool would wave the string form straight through."""
        assert _run(_bash(run_in_background=truthy)).returncode == 2


class TestItStaysOutOfTheWayOtherwise:
    def test_a_foreground_call_passes(self) -> None:
        result = _run(_bash())

        assert result.returncode == 0
        assert result.stderr == ""

    @pytest.mark.parametrize("falsy", [False, "false", "", 0, None])
    def test_an_explicitly_false_flag_passes(self, falsy: object) -> None:
        assert _run(_bash(run_in_background=falsy)).returncode == 0

    def test_a_non_bash_envelope_passes(self) -> None:
        """The matcher scopes it to Bash, but the command must not misfire if the
        CLI ever hands it something else."""
        result = _run({"tool_name": "Read", "tool_input": {"file_path": "/x"}})

        assert result.returncode == 0

    def test_malformed_stdin_fails_open_not_closed(self) -> None:
        """A broken hook must not wedge every Bash call in every task. Failing
        closed here would trade an abandoned turn for a dead one."""
        result = subprocess.run(  # noqa: S602
            _hook_command(), shell=True, input="not json at all",
            capture_output=True, text=True, timeout=30,
        )

        assert result.returncode == 0

    def test_empty_stdin_fails_open(self) -> None:
        result = subprocess.run(  # noqa: S602
            _hook_command(), shell=True, input="",
            capture_output=True, text=True, timeout=30,
        )

        assert result.returncode == 0


class TestItIsRegisteredUnconditionally:
    def test_the_hook_ships_without_the_conventions_package(self) -> None:
        """The convention hooks are optional — a VM without that package degrades
        to none. This one is a bridge invariant about how a turn ends, so it must
        not inherit that optionality."""
        settings = build_task_settings_json(project_name="p")

        matchers = [e["matcher"] for e in settings["hooks"]["PreToolUse"]]
        assert "Bash" in matchers

    def test_it_ships_with_no_arguments_at_all(self) -> None:
        """Even the settings-less case: `{}` used to be a valid return, and a
        worker with no project name still ends its turn the same way."""
        settings = build_task_settings_json()

        matchers = [e["matcher"] for e in settings["hooks"]["PreToolUse"]]
        assert "Bash" in matchers

    def test_the_conventions_hooks_still_register_alongside_it(self, tmp_path) -> None:  # noqa: ANN001
        """Adding this must not displace the package's hooks."""
        conv = tmp_path / "ai-council-conventions"
        conv.mkdir()
        # The delivery hook runs on the program, which a task takes only when it is beside the package.
        program = tmp_path / "ai-council-bin" / "council-hooks"
        program.parent.mkdir()
        program.write_text("#!/bin/sh\n", encoding="utf-8")
        program.chmod(0o755)
        settings = build_task_settings_json(
            project_name="p", conventions_hooks_dir=str(conv),
        )

        pre = settings["hooks"]["PreToolUse"]
        commands = [h["command"] for e in pre for h in e["hooks"]]
        delivery = [h for e in pre for h in e["hooks"] if h.get("args", [])[-1:] == ["deliver-to-agent"]]
        assert [h["command"] for h in delivery] == [str(program)], "the delivery hook was displaced"
        assert any(c.startswith("if jq") for c in commands), "the backgrounding refusal was displaced"
        assert "PostToolUse" in settings["hooks"]

    def test_one_refusal_text_serves_both_gates(self) -> None:
        """`permission_policy` carries the same rule for the day `can_use_tool`
        does see Bash. Two copies of this wording would drift."""
        from council_agent.permission_policy import _BACKGROUND_DENIED

        assert _BACKGROUND_DENIED == BACKGROUND_WAIT_REFUSAL
