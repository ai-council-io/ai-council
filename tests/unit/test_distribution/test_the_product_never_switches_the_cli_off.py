"""The product never switches off a vendor CLI's own behaviour — its updates or its background traffic (RN-D16).

The owner, 2026-10-30: «There is no need to restrict the model in any way. And there is no need to switch off
automatic updates either. Otherwise we simply cut off those who have no restrictions.» And on measuring how a
CLI behaves offline: «That is not our concern. If they cannot update, they will not; if they can, they will update
without us.» A closed network is a property of the customer's environment; nothing the product ships,
installs, documents or spawns may decide it for every installation by switching the CLI off.

Population: every file the product is made of — `git ls-files` over services/, packages/,
infrastructure/ and scripts/ — minus the release gate's own harness (scripts/internal: its legs drive
the CLI as an instrument, where a quiet client is the point) and tests. The switches are the ones the
Claude Code documentation names for its updater and its non-essential traffic.

Until this gate, the switch stood in the three host-runtime units, start-bridge.sh, the installer, the
build, and both install guides — added with the distribution channel (b9706055, 2026-07-20) with no
decision behind it (knowledge/decision/da600c6de8e24eff96f7b63080d834cc).
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
PRODUCT_ROOTS = ("services", "packages", "infrastructure", "scripts")
HARNESS = "scripts/internal/"
SWITCHES = (
    "DISABLE_AUTOUPDATER",
    "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC",
    "DISABLE_TELEMETRY",
    "DISABLE_ERROR_REPORTING",
    "DISABLE_BUG_COMMAND",
    "DISABLE_NON_ESSENTIAL_MODEL_CALLS",
)
_SWITCH = re.compile(r"(?<![A-Za-z0-9_])(" + "|".join(SWITCHES) + r")(?![A-Za-z0-9_])")
#: Files the walk must reach, or its silence says nothing: each starts a host process that runs a
#: vendor CLI. The files of the offline bundle that carried the switch until 2026-10-30 are checked
#: where that bundle lives.
_KNOWN = (
    "scripts/start-bridge.sh",
    "scripts/start-agent-job-worker.sh",
    "scripts/start-council-agent.sh",
)


def _product_files() -> list[str]:
    listed = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "--", *PRODUCT_ROOTS],
        cwd=ROOT, capture_output=True, text=True, timeout=60, check=True).stdout.splitlines()
    return [
        path for path in listed
        if not path.startswith(HARNESS)
        and "/tests/" not in path and not path.startswith("tests/")
        and not Path(path).name.startswith("test_")
    ]


def _sites(paths: list[str]) -> list[str]:
    found = []
    for path in paths:
        target = ROOT / path
        if not target.is_file():
            continue
        try:
            text = target.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        for number, line in enumerate(text.splitlines(), 1):
            hit = _SWITCH.search(line)
            if hit:
                found.append(f"{path}:{number}: {hit.group(1)}")
    return found


def test_the_walk_reaches_the_files_that_carried_the_switch() -> None:
    """The control: a walk that misses these would report a clean product about nothing."""
    product = set(_product_files())

    missing = [path for path in _KNOWN if path not in product]
    assert not missing, missing
    assert not any(path.startswith(HARNESS) for path in product)


def test_the_matcher_sees_a_switch_however_it_is_written() -> None:
    planted = ["Environment=DISABLE_AUTOUPDATER=1", "export CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1",
               'env["DISABLE_TELEMETRY"] = "1"', "sudo -u x env DISABLE_ERROR_REPORTING=1 claude"]

    assert all(_SWITCH.search(line) for line in planted)
    assert not _SWITCH.search("AI_COUNCIL_DISABLE_AUTOUPDATER_X=1 MY_DISABLE_TELEMETRY_FLAG")


def test_nothing_the_product_ships_switches_the_cli_off() -> None:
    sites = _sites(_product_files())

    assert not sites, (
        "the product switches a vendor CLI off (RN-D16 forbids it — the CLI updates and talks as it "
        "does by itself, online or not):\n  " + "\n  ".join(sites))
