"""Leg 16v hands every hook it runs the stand's mcp-server, because the hooks render there (HK-1.2).

The Read hook (`context.sh`) and the rulebook (`deliver-to-agent.sh`) are rendered by mcp-server. A
hook given no address falls back to the machine's own (`hook_mcp_endpoint`), so a gate aimed at
another stand would read this machine's server — an outage, or somebody else's answer — and every
cell would take either for a suppression. The leg decides the address once, in `agent_state_leg`,
and `_agent_state_run` hands it to each hook it runs. Mutation that turns this red: drop the
`AI_COUNCIL_MCP_URL=` line from `_agent_state_run`.

Not reached here: the leg's decision to declare its render cells UNVERIFIED when there is no address
lives in `agent_state_leg`, which needs a stand to run.
"""
from __future__ import annotations

import subprocess
import textwrap
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
LEG = REPO / "scripts" / "internal" / "agent-state-leg.sh"


@pytest.mark.parametrize("address", ["http://stand-a.test:8090/mcp", "https://stand-b.test/mcp"])
def test_the_hook_is_told_the_address_the_leg_chose(tmp_path: Path, address: str) -> None:
    hooks = tmp_path / "root" / "scripts" / "hooks" / "ai-council-conventions"
    hooks.mkdir(parents=True)
    (hooks / "probe.sh").write_text('printf "mcp=%s\\n" "${AI_COUNCIL_MCP_URL-unset}"\n', encoding="utf-8")
    out = tmp_path / "out"
    driver = tmp_path / "driver.sh"
    driver.write_text(textwrap.dedent(f"""\
        set -euo pipefail
        source {LEG}
        leg() {{
          local agent_state_mcp_url="{address}"
          _agent_state_run "{tmp_path / 'root'}" "{tmp_path}" smoke-session token a.py \\
            probe.sh PreToolUse Read "" "{out}"
        }}
        leg
    """), encoding="utf-8")

    done = subprocess.run(  # noqa: S603 — fixed argv, no shell
        ["bash", str(driver)], capture_output=True, text=True, timeout=60, check=False,
        env={"PATH": "/usr/bin:/bin"},
    )

    assert done.returncode == 0, done.stdout + done.stderr
    assert out.read_text(encoding="utf-8") == f"mcp={address}\n", (
        "the hook was not handed the stand's mcp-server, so it would render on whatever this "
        f"machine names:\n{out.read_text(encoding='utf-8')}{(tmp_path / 'out.err').read_text(encoding='utf-8')}"
    )
