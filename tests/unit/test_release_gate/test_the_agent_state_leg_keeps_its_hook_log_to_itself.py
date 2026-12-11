"""Leg 16v's hooks write their log into the leg's own directory, never into the machine's.

A hook with no `AI_COUNCIL_HOOK_LOG_FILE` logs to the machine's own hook log (`council-hooks place log`) — the
file every live session on the machine writes and the one delivery is measured from (HK-1.1's phase probe,
`delivery_audit.py`). Measured 2026-11-16: one run of 16v put nine Read-hook runs of the smoke's
project into that file beside the live sessions'. The leg's other hook-running legs already keep
their own (16za `_cd_prompt`, 16p). Both of 16v's runners take the leg's `tmp` (a local of
`agent_state_leg`, read through bash's dynamic scope). The knowledge-read hook runs on the hook
program (HK-3.3), so its case hands the leg a stand-in program that says what log it was given.

Mutation that turns this red: drop the `AI_COUNCIL_HOOK_LOG_FILE=` line from either runner.
"""
from __future__ import annotations

import subprocess
import textwrap
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
LEG = REPO / "scripts" / "internal" / "agent-state-leg.sh"


_SAYS_ITS_LOG = 'printf "log=%s\\n" "${AI_COUNCIL_HOOK_LOG_FILE-unset}"\n'


@pytest.mark.parametrize(("runner", "hook"), [
    ('_agent_state_run "$root" "$root" smoke-session token a.py probe.sh PreToolUse Read "" "$out"', "probe.sh"),
    ('_agent_state_mcp_read "$root" "$root" smoke-session token get_knowledge "$root/answer" "$out"',
     "council-hooks knowledge-read"),
])
def test_each_hook_the_leg_runs_logs_into_the_leg_s_directory(tmp_path: Path, runner: str, hook: str) -> None:
    root = tmp_path / "root"
    hooks = root / "scripts" / "hooks" / "ai-council-conventions"
    hooks.mkdir(parents=True)
    program = tmp_path / "program"
    program.write_text("#!/bin/bash\n" + _SAYS_ITS_LOG, encoding="utf-8")
    program.chmod(0o755)
    if not hook.startswith("council-hooks "):
        (hooks / hook).write_text(_SAYS_ITS_LOG, encoding="utf-8")
    (root / "answer").write_text("an MCP answer", encoding="utf-8")
    leg_dir = tmp_path / "leg"
    leg_dir.mkdir()
    out = tmp_path / "out"
    driver = tmp_path / "driver.sh"
    driver.write_text(textwrap.dedent(f"""\
        set -euo pipefail
        source {LEG}
        leg() {{
          local tmp="{leg_dir}" root="{root}" out="{out}" agent_state_program="{program}"
          {runner}
        }}
        leg
    """), encoding="utf-8")

    done = subprocess.run(  # noqa: S603 — fixed argv, no shell
        ["bash", str(driver)], capture_output=True, text=True, timeout=60, check=False,
        env={"PATH": "/usr/bin:/bin"},
    )

    assert done.returncode == 0, done.stdout + done.stderr
    said = out.read_text(encoding="utf-8")
    assert said == f"log={leg_dir}/hooks.log\n", (
        f"{hook} was not handed a log of the leg's own, so it writes into the machine's "
        f"hook log beside the live sessions:\n{said}"
    )
