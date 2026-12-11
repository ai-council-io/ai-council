"""The MCP tool roster, read the one way that is correct for a gate over ALL tools.

Not a test module — a shared reader, so that a gate written next month inherits the
correct population instead of re-deriving the wrong one. Two gates had already derived
it wrongly, independently, and the second was written by an author who documented that
file's other blind spots in unusual detail. Care did not prevent it, because the wrong
form LOOKS like a read:

    from mcp_server.server import mcp
    mcp._tool_manager._tools          # <- 51 of 57, silently

## Why an in-process import is the wrong population

1. **It is a filtered mutation, not a read.** Importing `mcp_server.server` runs
   `apply_profile()`, which calls `remove_tool()` for everything the active profile
   excludes. Under the default `dev` profile that leaves 51 of 57. The five it drops
   are excluded on purpose — `HookDelivered` (a hook guarantees their function) and Ops
   backup tools — so the profile is RIGHT; a gate that borrows it is asking what an
   AGENT SEES when it needs to know what the SERVER CAN REGISTER. Both questions are
   legitimate; the answers differ; a hidden tool still runs and still emits telemetry.
2. **`switch_mode` is registered by `main()`**, not by importing `server`, so a plain
   import never sees it at all — measured, 56 without the module sweep and 57 with.
3. **The import leaves damage behind.** The profile-crippled registry persists for
   every later test in the same pytest session.

A subprocess under `AI_COUNCIL_MCP_TOOL_PROFILE=all` answers all three at once.

## What this is NOT

It says nothing about a schema cached inside a client session — that copy dies with the
session, never with a commit, and no repository-side check can reach it.
"""

from __future__ import annotations

import functools
import json
import os
import subprocess
import sys
from dataclasses import dataclass
from typing import Any

#: Runs in the subprocess. Modules are discovered with `pkgutil` rather than listed:
#: the list this replaced named 12 of the 24 modules on disk and passed only because
#: `server.py` imported the rest — a hand-maintained registry whose gap is invisible
#: for exactly as long as it happens to work.
_PROBE = """
import inspect, json, importlib, pkgutil
import mcp_server.server as s
import mcp_server.tools as tools_pkg

for m in pkgutil.iter_modules(tools_pkg.__path__):
    importlib.import_module("mcp_server.tools." + m.name)

out = {}
for name, tool in s.mcp._tool_manager._tools.items():
    fn = getattr(tool, "fn", tool)
    fn = getattr(fn, "__wrapped__", fn)
    if not callable(fn):
        continue
    try:
        out[name] = sorted(inspect.signature(fn).parameters)
    except (TypeError, ValueError):
        out[name] = []

print(json.dumps(out))
"""

#: **What this floor does NOT catch, measured rather than reasoned.** It is not the
#: guard against the profile defect discussed above, and its placement here invites
#: that reading. Mutating `profile="all"` back to `"dev"` — the historical defect
#: exactly — makes this reader return **52**, which sails over the floor in silence:
#:
#:     import server alone, dev profile        51    the ORIGINAL defective gate
#:     import server alone, all profile        56    no module sweep
#:     this reader, mutated to dev             52    profile drops 5, sweep restores switch_mode
#:     this reader as written                  57
#:
#: What actually catches that regression is the pair of DERIVED tests, each red by
#: name under the mutation above: `test_the_gate_covers_tools_the_dev_profile_hides`
#: and `test_the_roster_contains_every_tool_the_config_declares`. Raising the number
#: would not fix the class — a floor answers "did the probe collapse", never "did it
#: read the right population", and a floor tight enough to catch 52 would break on
#: the first three tools retired.
#:
#: So the floor's honest range is narrow: a probe that SUCCEEDED, printed valid JSON,
#: and returned almost nothing. An empty stdout raises IndexError one line above and
#: never reaches here.
#:
#: Measured 2026-09-01: 57. Deliberately below it, so growth never forces an edit —
#: this exists to catch a probe that returned nothing, which would make every
#: assertion built on it pass over an empty set.
_MIN_TOOLS = 50


@dataclass(frozen=True)
class Roster:
    """Every tool the server can register, with the parameters each declares."""

    parameters: dict[str, list[str]]

    @property
    def names(self) -> frozenset[str]:
        return frozenset(self.parameters)

    def accepting(self, argument: str) -> list[str]:
        """Tools declaring `argument` — e.g. the branch-name ban."""
        return sorted(n for n, p in self.parameters.items() if argument in p)


#: Runs in the subprocess: the server as `main()` leaves it for a client. Every tool module is
#: imported, then the two bootstrap passes that REWRITE what `tools/list` answers run in
#: `main()`'s order (strict arguments, then the tool contract — the other passes wrap `Tool.fn`
#: and publish nothing), and the answer is read through the same `list_tools()` the server
#: answers `tools/list` with. Reading `tool.description` off the registry instead would test
#: the object, not what a client receives.
_SERVED_PROBE = """
import asyncio, importlib, json, pkgutil
import mcp_server.server as s
import mcp_server.tools as tools_pkg

for m in pkgutil.iter_modules(tools_pkg.__path__):
    importlib.import_module("mcp_server.tools." + m.name)

s._bootstrap_strict_arguments()
CONTRACT_PASS
served = asyncio.run(s.mcp.list_tools())

from mcp_server.tool_contract import STRAY_ATTR
stray = {
    name: getattr(tool, STRAY_ATTR, [])
    for name, tool in s.mcp._tool_manager._tools.items()
    if getattr(tool, STRAY_ATTR, [])
}
print(json.dumps({
    "served": [t.model_dump(mode="json", by_alias=True, exclude_none=True) for t in served],
    "stray": stray,
}))
"""


def _run_probe(probe: str, what: str) -> str:
    env = {
        **os.environ,
        "AI_COUNCIL_MCP_TOOL_PROFILE": "all",
        "AI_COUNCIL_API_TOKEN": "",
        "AI_COUNCIL_TELEMETRY_ENABLED": "false",
    }
    done = subprocess.run(
        [sys.executable, "-c", probe],
        capture_output=True, text=True, env=env, check=False,
    )
    if done.returncode != 0:
        msg = f"could not read {what}:\n{done.stderr[-2000:]}"
        raise AssertionError(msg)
    return done.stdout.strip().splitlines()[-1]


@functools.lru_cache(maxsize=2)
def _served_probe(*, contract: bool = True) -> dict[str, Any]:
    probe = _SERVED_PROBE.replace(
        "CONTRACT_PASS", "s._bootstrap_tool_contract()" if contract else "pass",
    )
    answer: dict[str, Any] = json.loads(_run_probe(probe, "the served MCP tool list"))
    if len(answer["served"]) < _MIN_TOOLS:
        msg = (
            f"the served-tools probe found {len(answer['served'])} tools, below the measured "
            f"floor of {_MIN_TOOLS} — it is not reading the registry"
        )
        raise AssertionError(msg)
    return answer


def served_tools(*, contract: bool = True) -> list[dict[str, Any]]:
    """Every tool as `tools/list` serves it — name, description, inputSchema. Cached (~2 s).

    `contract=False` is the same server with the tool-contract pass skipped: the listing a
    deployed image would publish if that pass stopped running, which is what the e2e leg 16d
    must tell apart from the real one.
    """
    return list(_served_probe(contract=contract)["served"])


def stray_documentation() -> dict[str, list[str]]:
    """Per tool, `Args:` entries naming a parameter the tool does not have."""
    # Spelled like `served_tools`' own call: the cache keys `()` and `(contract=True)` apart,
    # and a third key would evict one of the two probes this module exists to run once.
    return dict(_served_probe(contract=True)["stray"])


@functools.lru_cache(maxsize=1)
def full_roster() -> Roster:
    """The complete roster, read in a subprocess. Cached: the probe costs ~1.5 s."""
    parameters = json.loads(_run_probe(_PROBE, "the MCP tool roster"))
    if len(parameters) < _MIN_TOOLS:
        msg = (
            f"the roster probe found {len(parameters)} tools, below the measured "
            f"floor of {_MIN_TOOLS} — it is not reading the registry"
        )
        raise AssertionError(msg)
    return Roster(parameters=parameters)
