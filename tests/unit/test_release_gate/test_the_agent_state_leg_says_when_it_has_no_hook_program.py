"""Leg 16v names a missing hook program as its own FAIL, once, instead of reading the hook's silence.

Since HK-3.2 the leg runs the Read hook as `council-hooks context`. With no program to run it with,
every cell that reads a render would see an empty answer — and an empty answer is what a suppression
looks like, so the leg would report the hook as having withheld something it never ran. The leg says
so once, as `agent-state[read-hook]`, before the cells.

The cells themselves need a stand (the gateway, mcp-server, telemetry); here the leg runs offline with
its hook runner replaced, so only its own judgement of the program is under test.

Mutation that turns the first test red: drop the `FAIL agent-state[read-hook]` branch from
`agent_state_leg`, or let it accept a path that is not an executable file.
"""
from __future__ import annotations

import os
import subprocess
import textwrap
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
LEG = REPO / "scripts" / "internal" / "agent-state-leg.sh"


def _run(tmp_path: Path, program: Path) -> tuple[str, int, str]:
    """Run the whole leg with the given hook program; returns its output, FAIL count and ERRORS."""
    driver = tmp_path / "driver.sh"
    driver.write_text(textwrap.dedent(f"""\
        set -euo pipefail
        export AI_COUNCIL_STATE_ROOT="{tmp_path / 'root'}"
        c() {{ shift; echo "$*"; }}
        warn() {{ echo "WARN $1 — $2"; }}
        PASS=0; FAIL=0; ERRORS=""
        source {LEG}
        # No hook runs here: each run answers nothing, which every cell reads as UNVERIFIED.
        _agent_state_run() {{ : > "${{10}}"; : > "${{10}}.err"; }}
        _agent_state_forget_project_name() {{ :; }}
        TOKEN="tok"
        SMOKE_PROJECT_NAME="smoke-test"
        SMOKE_HOOK_PROGRAM="{program}"
        agent_state_leg
        echo "fail-count=$FAIL"
        printf 'errors=%b\\n' "$ERRORS"
    """), encoding="utf-8")
    env = {key: value for key, value in os.environ.items() if not key.startswith(("SMOKE_", "AI_COUNCIL_"))}
    env.pop("BASE", None)
    proc = subprocess.run(  # noqa: S603 — fixed argv, no shell
        ["bash", str(driver)], capture_output=True, text=True, timeout=60, check=False, env=env,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    out = " ".join(proc.stdout.split())
    count = int(out.rsplit("fail-count=", 1)[1].split()[0])
    return out, count, out.rsplit("errors=", 1)[1]


def test_without_a_hook_program_the_leg_says_the_read_hook_cannot_run(tmp_path: Path) -> None:
    out, failed, errors = _run(tmp_path, tmp_path / "no-such-program")

    assert "FAIL agent-state[read-hook]" in out, out
    assert "no hook program to run the Read hook with" in out, out
    assert failed == 1, f"the missing program must be one FAIL, not none and not one per cell: {out}"
    assert "agent-state[read-hook]: no hook program" in errors, errors


def test_a_path_that_is_not_an_executable_is_no_program(tmp_path: Path) -> None:
    """A file the leg cannot run is as missing as no file: the hook would exit 126 on every cell."""
    plain = tmp_path / "council-hooks"
    plain.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    plain.chmod(0o644)

    out, failed, _ = _run(tmp_path, plain)

    assert "agent-state[read-hook]" in out, out
    assert failed == 1, out


def test_with_a_program_the_leg_raises_nothing_of_its_own(tmp_path: Path) -> None:
    """The control: the same offline run with a program present fails nothing, so the FAIL above is
    the missing program's and not the offline stand's."""
    program = tmp_path / "council-hooks"
    program.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    program.chmod(0o755)

    out, failed, errors = _run(tmp_path, program)

    assert "agent-state[read-hook]" not in out, out
    assert failed == 0, out
    assert errors.strip() == "", errors
    assert "UNVERIFIED" in out, "control: the cells ran and declared what the offline stand could not show"
