"""A computer's report names, per agent, every level Council did not put in AND every hook of the
program the agent cannot run (HK invariant 11) — the gateway must accept the longest such list.

Found 2026-11-23: the bound was 8, sized for the four levels; Hermes then lacked seven hooks plus two
levels, and the owner's install was answered 422 — Council was told nothing about the computer. The
population is the program's own: its hooks from `council-hooks describe`, the levels from the registry.
"""
from __future__ import annotations

import json
import os
import subprocess
import tempfile

from api_gateway.schemas.hook_machines import HookMachineAgentBody

from tests.council_hooks_program import program
from tests.hook_invocation_gate import hook_isolation_env

LEVELS = ("hooks", "mcp", "skill", "rules")


def _program_hooks() -> list[str]:
    with tempfile.TemporaryDirectory(prefix="describe-home-") as home:
        env = {**os.environ, **hook_isolation_env(), "HOME": home}
        out = subprocess.run(  # noqa: S603 — the program under test, by absolute path
            [str(program()), "describe"], capture_output=True, text=True, check=True, env=env,
        ).stdout
    hooks = [hook["name"] for hook in json.loads(out)["hooks"]]
    assert {"update-notice", "self-update"} <= set(hooks), f"control: the program's hooks were read: {hooks}"
    return hooks


def test_an_agent_that_lacks_every_level_and_every_hook_is_accepted() -> None:
    missing = [f"{level}: not established for this agent" for level in LEVELS]
    missing += [f"{hook} hook: the agent cannot run it" for hook in _program_hooks()]
    HookMachineAgentBody(id="an-agent", name="An Agent", installed=[], missing=missing)
