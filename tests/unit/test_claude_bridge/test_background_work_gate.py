"""A chat turn must not end while the work it started is still running.

The 2026-08-27 incident: the model launched background subagents, its harness
told it "you will be notified automatically when it completes", it reported that
to the user and stopped. A chat turn is a ONE-SHOT process torn down at
end-of-turn, so nothing was ever going to notify it. Two turns closed with a
clean ``turn_complete``, zero errors, ~$3.59, and no answer.

The gate is a Stop hook reading ``background_tasks`` off the payload — the field
the CLI publishes so a hook can tell "the session is done" from "the session is
paused waiting for background work to wake it".

These tests EXECUTE the hook command through a real shell rather than matching
its source. That is not stylistic: ``task_settings`` shipped a refusal whose own
backticks executed themselves, and a source-matching test passed on it.
"""

from __future__ import annotations

import json
import shutil
import subprocess

import pytest
from claude_bridge.chat_settings_isolation import (
    BACKGROUND_WORK_UNFINISHED,
    _with_background_work_gate,
    sanitized_chat_settings,
)

pytestmark = pytest.mark.skipif(
    shutil.which("jq") is None,
    reason="the hook is an inline jq filter; without jq there is nothing to execute",
)


def _hook_command() -> str:
    doc = _with_background_work_gate({})
    entries = doc["hooks"]["Stop"]
    return entries[-1]["hooks"][0]["command"]


def _run_hook(payload: dict) -> str:
    """Feed a Stop payload to the real command and return its stdout."""
    done = subprocess.run(  # noqa: S602 - executing the shipped hook IS the test
        _hook_command(),
        shell=True,
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert done.returncode == 0, (
        "the hook must always exit 0; a non-zero exit is the CLI's 'block' "
        f"protocol for OTHER hook events and would misfire here. stderr={done.stderr}"
    )
    return done.stdout.strip()


class TestItHoldsTheTurnOpen:
    def test_a_live_background_task_blocks_the_stop(self) -> None:
        """THE regression bar for the incident.

        One running task, the CLI is not already continuing because of us — the
        turn must not be allowed to end.
        """
        out = _run_hook({
            "stop_hook_active": False,
            "background_tasks": [
                {"id": "t1", "type": "shell", "status": "running",
                 "description": "sleep 120", "command": "sleep 120"},
            ],
        })

        assert out, "no output means 'let the turn end' — the defect"
        assert json.loads(out)["decision"] == "block"

    def test_the_reason_tells_the_model_what_to_do_instead(self) -> None:
        """A bare refusal is what let the class recur: shutting one door sent the
        model to the next thing that looked like it worked. The reason has to name
        the sanctioned path, not only say no."""
        out = _run_hook({
            "stop_hook_active": False,
            "background_tasks": [{"id": "t1"}],
        })

        assert json.loads(out)["reason"] == BACKGROUND_WORK_UNFINISHED

    def test_many_tasks_still_block(self) -> None:
        out = _run_hook({
            "stop_hook_active": False,
            "background_tasks": [{"id": "a"}, {"id": "b"}, {"id": "c"}],
        })

        assert json.loads(out)["decision"] == "block"


class TestItLetsTheTurnEnd:
    def test_nothing_in_flight_does_not_block(self) -> None:
        """The overwhelmingly common case. A gate that fires here would make every
        ordinary chat turn unable to finish."""
        assert _run_hook({"stop_hook_active": False, "background_tasks": []}) == ""

    def test_stop_hook_active_is_the_loop_guard_and_is_honoured(self) -> None:
        """What BOUNDS this — and it is the CLI's own signal, not a counter of ours.

        ``stop_hook_active`` is true when the CLI is already continuing BECAUSE of
        a stop hook. Ignoring it would hold the turn open forever, which is a worse
        failure than the one being fixed: the user could never get an answer at all.

        Measured live 2026-08-27 (claude 2.1.247): first Stop call arrives
        ``stop_hook_active=false`` with one live task, the second ``true``.
        """
        assert _run_hook({
            "stop_hook_active": True,
            "background_tasks": [{"id": "t1"}, {"id": "t2"}],
        }) == ""

    def test_absent_fields_read_as_nothing_in_flight(self) -> None:
        """An older CLI that sends neither field must not be treated as an error.

        Fail-open is the deliberate direction here: a broken or unknown payload
        lets the turn end, exactly as it did before this gate existed. Blocking on
        confusion would wedge every chat turn on the install.
        """
        assert _run_hook({}) == ""

    def test_garbage_on_stdin_lets_the_turn_end(self) -> None:
        """Fail-open, proven against input jq cannot parse at all."""
        done = subprocess.run(  # noqa: S602 - executing the shipped hook IS the test
            _hook_command(),
            shell=True,
            input="}{ not json",
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )

        assert done.returncode == 0
        assert done.stdout.strip() == ""


class TestItIsWiredWithoutDisplacingAnything:
    def test_the_gate_is_appended_to_the_users_own_stop_hooks(self) -> None:
        """The ambient settings are the user's; ours is added, never substituted."""
        theirs = {"matcher": "", "hooks": [{"type": "command", "command": "true"}]}

        doc = _with_background_work_gate({"hooks": {"Stop": [theirs]}})

        assert doc["hooks"]["Stop"][0] == theirs
        assert len(doc["hooks"]["Stop"]) == 2

    def test_other_hook_events_are_untouched(self) -> None:
        doc = _with_background_work_gate(
            {"hooks": {"UserPromptSubmit": [{"matcher": "", "hooks": []}]}},
        )

        assert doc["hooks"]["UserPromptSubmit"] == [{"matcher": "", "hooks": []}]
        assert "Stop" in doc["hooks"]

    def test_the_input_document_is_not_mutated(self) -> None:
        original = {"hooks": {"Stop": []}}

        _with_background_work_gate(original)

        assert original == {"hooks": {"Stop": []}}

    def test_the_permission_strip_still_happens_alongside_it(self) -> None:
        """The gate must not have re-opened the canUseTool bypass it sits next to."""
        doc = _with_background_work_gate(
            sanitized_chat_settings({"permissions": {"allow": ["Bash(rm:*)"]}}),
        )

        assert "permissions" not in doc
        assert doc["hooks"]["Stop"]
