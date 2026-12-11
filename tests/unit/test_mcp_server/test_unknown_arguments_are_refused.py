"""Every MCP tool refuses an argument name this server does not know (AF-373).

The defect: JSON Schema permits unknown properties by default and pydantic drops them, so a
misspelled parameter produced the same successful answer as a correct one — measured live,
`list_knowledge(..., zzz_probe_key=…)` returned 947 characters and `isError=False`.

## Why this runs in a subprocess

Importing `mcp_server.server` MUTATES the registry: `apply_profile()` runs at import time and
`remove_tool()`s everything the active profile excludes, leaving 46 of 52 under `dev` — and
that crippled server then leaks into every later test in the same pytest session. The roster
has to be read under `AI_COUNCIL_MCP_TOOL_PROFILE=all`, in a process that cannot contaminate
this one. Same reason and same shape as `gen_skill_sections.py --dump-registry`.

## What the child asserts, and why each half is needed

    every tool refuses an unknown key, NAMING it   the refusal has to be actionable
    every tool's schema says additionalProperties  a client learns the rule before calling
    a correct call still validates                 CONTROL: otherwise the fix is a brick
    a tool registered AFTER the sweep is strict    CONTROL: the seal, not just the sweep

The population is discovered by walking `mcp_server.tools` with pkgutil rather than listing
module names — a hand-written list is the registry this project's own convention forbids, and
`test_pii_gate.py` carries one today that would not notice a new tools module at all.
"""
from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[3]

# A floor, not the check. It separates "the walk found nothing" from "the walk found
# everything and every one passed" — a gate whose population collapsed to zero otherwise
# reports a green that means nothing. The real check is the per-tool verdict below.
_MIN_TOOLS = 40

_CHILD = '''
import json, pkgutil, importlib, sys

import mcp_server.tools
for m in pkgutil.iter_modules(mcp_server.tools.__path__):
    try:
        importlib.import_module(f"mcp_server.tools.{m.name}")
    except Exception:                       # a feature-flagged module may refuse to load
        pass

# The PRODUCTION bootstrap, not the underlying function: calling
# forbid_unknown_arguments directly would keep passing on a tree where server.py had
# stopped calling it — a capability that is built and unreachable.
from mcp_server.server import _bootstrap_strict_arguments, mcp

_bootstrap_strict_arguments()

UNKNOWN = "zzz_argument_this_server_does_not_know"
report = {"tools": {}, "control": {}}

for name, tool in mcp._tool_manager._tools.items():
    model = tool.fn_metadata.arg_model
    try:
        model.model_validate({UNKNOWN: 1})
        names_it = False
        refused = False
    except Exception as exc:
        refused = True
        names_it = UNKNOWN in str(exc)
    report["tools"][name] = {
        "refused": refused,
        "names_the_key": names_it,
        "schema_forbids": tool.parameters.get("additionalProperties") is False,
    }

# CONTROL 1 — a correct call must still validate, or the fix is a brick.
probe = mcp._tool_manager._tools.get("list_knowledge")
if probe is not None:
    try:
        probe.fn_metadata.arg_model.model_validate({"project": "ai_council"})
        report["control"]["correct_call_ok"] = True
    except Exception as exc:
        report["control"]["correct_call_ok"] = False
        report["control"]["correct_call_error"] = str(exc)[:200]

# CONTROL 2 — the SEAL: a tool registered after the sweep must be strict too. This is the
# case that actually happens (`switch_mode` is imported after the bootstrap on purpose).
@mcp.tool()
async def zzz_late_registered_probe(only_field: str) -> str:
    return only_field

late = mcp._tool_manager._tools["zzz_late_registered_probe"]
try:
    late.fn_metadata.arg_model.model_validate({"only_field": "x", UNKNOWN: 1})
    report["control"]["late_tool_strict"] = False
except Exception:
    report["control"]["late_tool_strict"] = True
report["control"]["late_tool_schema_forbids"] = (
    late.parameters.get("additionalProperties") is False
)

print(json.dumps(report))
'''


@pytest.fixture(scope="module")
def registry_report() -> dict:
    env = {
        **os.environ,
        "AI_COUNCIL_MCP_TOOL_PROFILE": "all",
        "AI_COUNCIL_TELEMETRY_ENABLED": "false",
        "PYTHONPATH": os.pathsep.join(
            str(_REPO / "services" / svc / "src")
            for svc in ("mcp-server",)
        ) + os.pathsep + os.environ.get("PYTHONPATH", ""),
    }
    result = subprocess.run(
        [sys.executable, "-c", _CHILD],
        check=False, capture_output=True, text=True, env=env, cwd=str(_REPO), timeout=300,
    )
    if result.returncode != 0:
        pytest.fail(f"registry walk failed:\n{result.stderr[-3000:]}")
    return json.loads(result.stdout.strip().splitlines()[-1])


class TestEveryToolRefusesAnUnknownArgumentName:
    def test_the_walk_found_a_real_population(self, registry_report: dict) -> None:
        """Without this a broken walk and a clean server produce the same green."""
        assert len(registry_report["tools"]) >= _MIN_TOOLS, (
            f"only {len(registry_report['tools'])} tools discovered; the walk is broken, "
            "and every assertion below would pass vacuously"
        )

    def test_no_tool_accepts_an_unknown_key(self, registry_report: dict) -> None:
        accepting = sorted(n for n, v in registry_report["tools"].items() if not v["refused"])
        assert not accepting, (
            "these tools accept an argument name the server does not know, so a typo is "
            f"indistinguishable from a correct call: {accepting}"
        )

    def test_every_refusal_names_the_offending_key(self, registry_report: dict) -> None:
        """A refusal that does not name the key sends the caller hunting."""
        silent = sorted(
            n for n, v in registry_report["tools"].items()
            if v["refused"] and not v["names_the_key"]
        )
        assert not silent, f"refused without naming the unknown argument: {silent}"

    def test_every_schema_declares_the_rule(self, registry_report: dict) -> None:
        """The client reads the schema from this server; the rule has to be IN it."""
        undeclared = sorted(
            n for n, v in registry_report["tools"].items() if not v["schema_forbids"]
        )
        assert not undeclared, (
            f"tools whose published schema omits additionalProperties: false: {undeclared}"
        )


class TestTheControls:
    def test_a_correct_call_still_validates(self, registry_report: dict) -> None:
        """The other direction: strictness that refuses everything is not a fix."""
        assert registry_report["control"].get("correct_call_ok") is True, (
            registry_report["control"].get("correct_call_error", "list_knowledge missing")
        )

    def test_a_tool_registered_after_the_sweep_is_strict(self, registry_report: dict) -> None:
        """`switch_mode` is imported after the bootstrap, so this case is not hypothetical."""
        assert registry_report["control"]["late_tool_strict"] is True
        assert registry_report["control"]["late_tool_schema_forbids"] is True


class TestTheBootstrapIsActuallyWired:
    """The gate above drives `_bootstrap_strict_arguments` directly, so it stays green on a
    tree where `main()` has stopped calling it — measured: that mutation passed all six
    checks. This closes it, and closes it for EVERY bootstrap rather than for mine.

    The subject is derived from the module: every module-level `_bootstrap_*` / `_init_*`
    function must be called from `main()`. A test naming only `_bootstrap_strict_arguments`
    would be the hand-maintained registry this project's own convention forbids — and it
    would not notice the next bootstrap somebody writes and forgets to wire.
    """

    @staticmethod
    def _module() -> ast.Module:
        return ast.parse(
            (_REPO / "services/mcp-server/src/mcp_server/server.py").read_text(encoding="utf-8"),
        )

    def test_every_bootstrap_function_is_called_from_main(self) -> None:
        tree = self._module()
        defined = {
            node.name
            for node in tree.body
            if isinstance(node, ast.FunctionDef)
            and (node.name.startswith(("_bootstrap_", "_init_")))
        }
        assert defined, "no bootstrap functions found — the walk is broken, not the server"

        main = next(
            (n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "main"),
            None,
        )
        assert main is not None, "server.py has no main()"

        called = {
            node.func.id
            for node in ast.walk(main)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
        }
        unwired = sorted(defined - called)
        assert not unwired, (
            f"defined and never called from main(): {unwired} — built, and unreachable on "
            "the configuration the product ships"
        )
