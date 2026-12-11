"""Hook discipline is enforced, not just documented (AM-1.5.b, audit AF-11…AF-13, HK-3.5).

Claude Code runs our hooks at the boundaries of the agent's turn, and there are
exactly two kinds:

* **injecting** — the agent waits for it, because its output or its exit code
  changes what happens next (conventions delivery, the KB-first gate, the
  completion checkpoint). It is awaited, so it must be bounded: a timeout in
  ``hook-registrations.json`` and an allowance of its own inside that timeout.
* **fire-and-forget** — nothing downstream depends on it, so it must hand its work
  off and return: ``"async": true`` in ``hook-registrations.json`` and a short executor timeout.

Every hook is a subcommand of the hook program (HK-3.5): the mode and the allowance are what
the program built from this tree says in ``describe``, read off the table it dispatches from
(``council-hooks/src/cli.rs``), and how a detached hook leaves its tree is held by the crate's
own tests (``council-hooks/tests/detach.rs``). Everything here is derived from ``hook-registrations.json`` and
from the program — there is no list of hook names in this file to keep in sync.

Until HK-3.5 this file also read the bash hooks themselves: ``hook_detached nohup … & disown``
at every backgrounding site, no backtick in a detached block, no background job in a shared
library, an explicit ``exit 0``, ``bash -n``, a bounded curl, ``hook_budget`` under the timeout.
Their subject is gone with the last bash hook; ``test_the_table_registers_no_bash_hook`` keeps
it gone, and the allowance check is carried over to the program.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from dataclasses import dataclass
from functools import cache, lru_cache
from pathlib import Path

from tests.council_hooks_program import program
from tests.hook_table import PROGRAM, TABLE, hook_defs, split_command

#: Conventions this file ENFORCES — the reverse pointer, machine-readable.
#:
#: Two instruments were built on 2026-08-23 to answer "which rules are enforced?" and
#: BOTH produced false hits and false misses, in both directions, because a gate and
#: its rule were linked only by a human having read two pieces of English and noticed
#: they agreed. A real gate for `an-empty-result-is-a-fact` was missed by both; a gate
#: covering one instance was credited with a whole class. The true count is unknown.
#:
#: One line, written by the person who already knows why the test exists, removes that
#: dependency. Slugs are the convention FQN tail — the identity the graph uses.
ENFORCES = (
    "a-hook-is-either-injected-or-fire-and-forget-never-half-of-each",
)


ROOT = Path(__file__).resolve().parents[3]
HOOKS_DIR = ROOT / "scripts" / "hooks"

# Every row of the table names its hook as `"hook": "<subcommand>"`, and nothing else in the file
# uses that key. Counting these over the WHOLE file is the independent side of the seam: the table
# is parsed below, but a reader that dropped rows — or a row written some other way — would be
# invisible without a count arrived at differently.
_COMMAND_RE = re.compile(r'"hook":\s*"([\w\-]+)"')



@dataclass(frozen=True)
class Registration:
    """One row of ``hook-registrations.json``: the same hook may have several. ``path`` is the file the command
    runs, ``agent`` the agent a hook on the program names (``--agent``), ``args`` what follows —
    a subcommand of the hook program (``tests/hook_table.py``)."""

    event: str
    matcher: str
    path: Path
    timeout: int
    is_async: bool
    args: tuple[str, ...] = ()
    agent: str = ""

    @property
    def script(self) -> str:
        """The hook's name as the installer tells registrations apart."""
        return " ".join((self.path.name, *self.args))

    @property
    def on_program(self) -> bool:
        return self.path.name == PROGRAM


@cache
def _read(path: Path) -> str:
    """A file's text, read once — for this module and the gates that import it."""
    return path.read_text(encoding="utf-8")


@lru_cache(maxsize=1)
def _table_source() -> str:
    return TABLE.read_text(encoding="utf-8")


@lru_cache(maxsize=1)
def _registrations() -> tuple[Registration, ...]:
    """The table of registrations, as ``tests/hook_table.py`` reads it — a regex reading the
    installer's table is how ``kb-marker.sh`` once fell out of every check here."""
    rows = []
    for event, matcher, command, timeout, extra in hook_defs(TABLE, HOOKS_DIR):
        path, agent, args = split_command(command)
        rows.append(Registration(event, matcher, path, timeout, bool(extra.get("async")), args, agent))
    return tuple(rows)


# --------------------------------------------------------------------------- #
# The table itself
# --------------------------------------------------------------------------- #


def test_the_installer_table_is_read_whole() -> None:
    """A gate that silently reads part of the table is worse than no gate.

    Every check below iterates what ``_registrations()`` returns, so a table read
    that quietly drops rows takes all of them with it — which is what happened to
    ``kb-marker.sh``. The guard is not a threshold (``>= 10`` cannot notice one
    lost hook, audit AF-12) but an exact reconciliation with a count produced the
    other way: hook names matched over the whole table file. The two sides
    must agree on the NAMES and on the NUMBER of registrations, and the message
    names whatever they disagree about.
    """
    registrations = _registrations()
    declared = [
        f"{PROGRAM} {subcommand}" for subcommand in _COMMAND_RE.findall(_table_source())
    ]
    parsed = [reg.script for reg in registrations]

    assert declared, (
        f"no hook command paths found in {TABLE.name} at all — the independent "
        "count that guards this file just went blind; fix _COMMAND_RE before trusting "
        "anything else here"
    )

    unread = sorted(set(declared) - set(parsed))
    uncounted = sorted(set(parsed) - set(declared))
    assert not unread and not uncounted, (
        f"the table and the file disagree about which hooks exist. "
        f"Mentioned in {TABLE.name} but NOT read from the table: {unread} — either the "
        f"table slice stops short of them, or a hook is registered somewhere outside the table. "
        f"Read from the table but NOT mentioned: {uncounted} — their command path is written in "
        f"a shape _COMMAND_RE does not recognise, so the independent count no longer covers them. "
        f"Executing the table found {sorted(set(parsed))}."
    )
    assert len(parsed) == len(declared), (
        f"read {len(parsed)} registrations but the file mentions {len(declared)} command "
        f"paths — a hook registered for several events probably lost one of them. "
        f"Read: {sorted(parsed)}. Mentioned: {sorted(declared)}."
    )

    assert any(reg.is_async for reg in registrations), "no async hook read from the table"
    assert any(not reg.is_async for reg in registrations), "no awaited hook read from the table"


def test_every_hook_on_the_program_is_one_it_carries_in_its_mode(tmp_path: Path) -> None:
    """A registration that runs the hook program names a subcommand the program carries as a hook,
    in the mode the registration declares: ``async`` is fire-and-forget, anything else injected.
    The modes are what the program built from this tree answers to ``describe`` — read off the
    table it dispatches from (``council-hooks/src/cli.rs``), so the two cannot drift.

    And the other way round: every hook the program carries is registered. One nobody registers is
    code that never runs, and a registration of a hook the program dropped would answer "unknown
    subcommand" on every call — the installer prunes it (``retired``), this keeps the table honest.
    """
    answer = subprocess.run(  # noqa: S603 — the program built from this tree, asked about itself
        [str(program()), "describe"], capture_output=True, text=True, check=True, timeout=60,
        env={**os.environ, "HOME": str(tmp_path)},
    )
    described = {hook["name"]: hook["mode"] for hook in json.loads(answer.stdout)["hooks"]}
    rows = [reg for reg in _registrations() if reg.on_program]
    assert rows, "control: update-notice runs on the program since the HK-2 plan's step 4"
    wrong = []
    for reg in rows:
        expected = "fire-and-forget" if reg.is_async else "injected"
        said = described.get(reg.args[0] if len(reg.args) == 1 else " ".join(reg.args))
        if said != expected:
            wrong.append(f"{reg.event} {reg.script}: registered {expected}, the program says {said or 'no such hook'}")
        if reg.is_async and reg.timeout > 10:
            wrong.append(f"{reg.event} {reg.script}: async with a {reg.timeout}s timeout")
    assert not wrong, "\n".join(wrong)
    unregistered = sorted(set(described) - {" ".join(reg.args) for reg in rows})
    assert not unregistered, f"hooks the program carries and the table never registers: {unregistered}"


def test_the_table_registers_no_bash_hook() -> None:
    """One implementation of every hook (HK invariant 1): each registration runs the hook program.

    A bash hook here would be a second road the rest of this gate no longer reads — no check of
    its detach, its exit, its parse or its waits is left in this file.
    """
    scripts = sorted({reg.script for reg in _registrations() if not reg.on_program})
    assert not scripts, f"the table registers hooks that are not the program's: {scripts}"


def _described(tmp_path: Path) -> dict[str, dict[str, object]]:
    answer = subprocess.run(  # noqa: S603 — the program built from this tree, asked about itself
        [str(program()), "describe"], capture_output=True, text=True, check=True, timeout=60,
        env={**os.environ, "HOME": str(tmp_path)},
    )
    return {hook["name"]: hook for hook in json.loads(answer.stdout)["hooks"]}


def test_every_awaited_hook_waits_less_than_its_registration_allows(tmp_path: Path) -> None:
    """Bounding each wait is not bounding the hook: what it may spend has to end before the executor
    gives up on it. A cancelled hook delivers nothing and logs no end — recall-trigger was cancelled
    318 times in a week while every wait in it had a limit (`knowledge/note/868c0a36262a412b8195e2df2d3c47c1`).

    The program says each hook's allowance (`waits_s`, the constant its module starts its budget
    from), and every registration's timeout must be strictly longer. That a hook which waits
    declares one is the crate's `every_hook_that_waits_says_how_long`.
    """
    described = _described(tmp_path)
    waiting = 0
    problems = []
    for reg in _registrations():
        waits = described.get(" ".join(reg.args), {}).get("waits_s")
        if waits is None:
            continue
        waiting += 1
        if not 1 <= int(str(waits)) < reg.timeout:
            problems.append(f"{reg.event} {reg.script}: waits {waits} s under a {reg.timeout} s timeout")
    assert waiting, "control: the context hook waits, and the program says how long"
    assert not problems, "awaited hooks that may outlive their executor timeout:\n  " + "\n  ".join(problems)


def test_every_tool_that_triggers_reanalysis_is_also_recorded_as_an_edit() -> None:
    """What re-analysis calls a write, provenance must see as a write.

    `cited-files` — the list a knowledge entry's provenance is filled from — is derived from
    `file_edit` telemetry events, and those are emitted by whatever the telemetry hook (the program's
    `agent-telemetry`) matches.
    So a file-writing tool the telemetry matcher omits is invisible to provenance: a session that
    edited through it looks like a session that edited nothing, and no layer says so.

    `MultiEdit` was omitted for exactly that long. The expectation here is DERIVED rather than
    listed: the reanalyze hook already carries the table's own answer to "which tools write files"
    (it exists to re-analyse what a write changed), so its matcher is the source of truth and
    this check reads it. Spelling the tools out here would restate the mistake — the hand that
    forgot MultiEdit in one matcher forgets it in the list too.
    """
    by_script: dict[str, set[str]] = {}
    for reg in _registrations():
        if reg.event != "PostToolUse":
            continue
        by_script.setdefault(reg.script, set()).update(
            part for part in reg.matcher.split("|") if part
        )

    writes = by_script.get("council-hooks reanalyze")
    recorded = by_script.get("council-hooks agent-telemetry")
    assert writes, "the reanalyze hook no longer has a PostToolUse row — this check lost its yardstick"
    assert recorded, "council-hooks agent-telemetry no longer has a PostToolUse row"

    missing = sorted(writes - recorded)
    assert not missing, (
        "these tools write files and are re-analysed, but emit no file_edit telemetry, so "
        f"provenance cannot see what they changed: {', '.join(missing)}"
    )


def _profile_tools(agent: str) -> set[str]:
    """The tool names the hook program reads for ``agent``, out of its adapter's own profile.

    The program decides what a tool call is per agent, in one table — `PROFILES` in
    `council-hooks/src/adapters/claude_profiles.rs`, each entry `("<tool>", Use::<how>)`. A tool not in it
    reads as `ToolKind::Other`, which the telemetry hook ignores. Reading that table is how this
    check learns what the hook can HANDLE, as opposed to what somebody remembered to write in a list.
    """
    text = (ROOT / "council-hooks" / "src" / "adapters" / "claude_profiles.rs").read_text(encoding="utf-8")
    start = text.index(f'agent: "{agent}"')
    block = text[start:text.index("turn_field", start)]
    return set(re.findall(r'\("([A-Za-z_]+)", Use::', block))


def test_the_telemetry_matcher_and_the_script_agree_about_which_tools_it_serves() -> None:
    """Routed but unhandled is a silent drop; handled but unrouted is dead code.

    Both halves have been real here. `MultiEdit` sat in the matcher for months while the bash
    script's `case` had no arm for it, so every MultiEdit reached the hook and left through
    the `*)` branch — matched, invoked, and recorded as nothing. Nothing failed, because a
    hook that decides not to emit looks exactly like a hook that was never called. The port to
    the program (HK-3.1) found it again: the Claude Code profile had no `MultiEdit`.

    The expectation is DERIVED from both sides of the seam rather than listed: the matcher
    says what arrives, the program's profile of Claude Code says what it can do with it, and
    they must be the same set. A list here would be a third place to forget the same tool.
    """
    routed: set[str] = set()
    for reg in _registrations():
        if reg.event == "PostToolUse" and reg.script == "council-hooks agent-telemetry":
            routed.update(part for part in reg.matcher.split("|") if part)
    handled = _profile_tools("claude-code")

    assert routed, "council-hooks agent-telemetry no longer has a PostToolUse row"
    assert handled, (
        "the Claude Code profile was not found — this check has stopped reading the program and "
        "would pass whatever the matcher said"
    )
    # If the reading ever goes blind to an entry, the failure direction is the safe one: a tool
    # it fails to see becomes a `routed - handled` difference and the assertion below goes RED.
    assert not routed - handled, (
        "these tools are routed to the telemetry hook and the program reads none of them, so "
        f"each one is invoked and silently produces nothing: {sorted(routed - handled)}"
    )
    assert not handled - routed, (
        "the program reads these tools but the matcher never sends them, so the code "
        f"is dead: {sorted(handled - routed)}"
    )
