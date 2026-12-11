"""Every leg the smoke runs at top level has its switch DECIDED in the offline fixture.

`test_every_browser_leg_is_switched_off_in_this_fixture` states the subject exactly right —
"the switches this fixture sets keep up with the legs that exist" — and then derives its
population from `browser-*-leg.sh`. A leg that needs the same protection under another name
is invisible to it, and that has now happened three times:

    16g  browser-overflow-leg          a real browser inside an offline suite, 26 minutes
    16h  browser-knowledge-search-leg   38s -> 96s, and a leaked warning
    16k  mcp-attribution-leg            three `claude -p` runs, over nine minutes, killed
                                        before pytest printed a summary

Each was repaired by hand, by an author who had to know the fixture line existed.

## Why the population is not `*-leg.sh` and the switch is not "a SMOKE_ var in the file"

Both halves were measured before this assertion was written, because the naive form of each
turns three healthy legs red:

    leg                            switch lives...          what a file-only scan finds
    claude-home-isolation-leg.sh   at the CALL SITE          SMOKE_WORKSPACE_IMAGE  (config)
    mcp-attribution-leg.sh         at the CALL SITE          SMOKE_MCP_URL          (config)
    the GitLab push leg (gone)     at the CALL SITE          SMOKE_AGENT_GATEWAY    (config)

Three of eight, each advised to set a URL or an image name to "0". A gate that fires where
nothing is wrong gets switched off, and then it is not guarding the case that is.

So both predicates are derived rather than assumed:

* **a switch is a COMPARISON**, `"${SMOKE_X:-…}" = "0"`, never a bare expansion — that is what
  separates a switch from configuration, in the leg file or at the call site;
* **the call site's guard is the nearest `if` still OPEN on that line**, tracked as a stack. A
  fixed lookback window cannot see `fi`, so a call written after a guarded section borrows that
  section's switch — and one borrowed switch satisfies `switches & decided` by itself, turning
  both assertions below green on a leg that has no switch anywhere;
* **nesting comes from the smoke's own function bodies**, not from a call's arity. A leg called
  from inside another leg already has that leg's switch in front of it and must NOT be
  required to carry its own.

## Mutations run against this file

    fixture without SMOKE_MCP_ATTRIBUTION_LEG   -> red, naming mcp-attribution-leg.sh
    nesting predicate collapsed to "all top"    -> red on the nested-population floor
    a leg with no switch, called right after a
      closed `if`                               -> red, naming it (GREEN under a window)
"""

from __future__ import annotations

import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
LEGS_DIR = REPO / "scripts" / "internal"
SMOKE = LEGS_DIR / "e2e-smoke.sh"
FIXTURE = Path(__file__).with_name("test_the_smoke_fails_when_the_product_is_broken.py")

#: A SWITCH is compared against "0"/"1". A bare `${SMOKE_MCP_URL}` is configuration, and
#: reading it as a switch is what produced three false reds in the first attempt at this gate.
_SWITCH = re.compile(r'"\$\{(SMOKE_[A-Z_]+)(?::-[^}]*)?\}"\s*=\s*"[01]"')

#: A line that is only a comment is not a call site. `# push_leg is called above` would
#: otherwise make a leg look invoked where it is not — no such comment exists today, which is
#: what makes it a mine rather than a finding.
_COMMENT = re.compile(r"^\s*#")


def _smoke_lines() -> list[str]:
    return SMOKE.read_text(encoding="utf-8").splitlines()


def _guards_per_line(lines: list[str]) -> list[set[str]]:
    """For each line, the switches of every `if` block still OPEN at it.

    Depth, not distance. The first version of this file looked back a fixed six lines, which
    cannot express "the block closed": a call written directly after a guarded section — the
    ordinary way a new section arrives — borrowed the PREVIOUS leg's switch. Measured on a
    planted leg carrying no switch of its own: the gate attributed `SMOKE_PUSH_LEG` to it, the
    fixture decides that one, and BOTH assertions below went green on a leg that launches a
    browser unconditionally. No window size repairs this — a shorter one only moves the
    landing spot — because what was invisible is `fi`.

    `elif`/`else` merge into the current frame: three legs are invoked in the `else` branch of
    their own guard, and dropping the frame there would lose them.
    """
    stack: list[set[str]] = []
    guards: list[set[str]] = []
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("if "):
            stack.append(set(_SWITCH.findall(line)))
        elif stripped.startswith(("elif ", "else")) and stack:
            stack[-1] |= set(_SWITCH.findall(line))
        # Recorded AFTER the push and BEFORE the pop, so a call inside the block sees it and
        # the `fi` line itself no longer does.
        guards.append(set().union(*stack) if stack else set())
        if (stripped == "fi" or stripped.endswith("; fi")) and stack:
            stack.pop()
    return guards


def _function_bodies(lines: list[str]) -> list[tuple[int, int]]:
    """Line ranges of `name() {` … `}` in the smoke — a call inside one is a nested call.

    Limit, stated because it decides which way this gate errs: a body closes at the first line
    starting with `}`, so a heredoc carrying JSON with a brace at column 0 would close it early
    and read the calls after it as top-level. That direction is a false RED — a switch demanded
    where none is needed — and a false red is what gets a gate deleted. No such heredoc exists
    in the smoke today; all eight bodies close where they should.
    """
    bodies: list[tuple[int, int]] = []
    start: int | None = None
    for index, line in enumerate(lines):
        if re.match(r"^[a-z_]+\(\)\s*\{", line):
            start = index
        elif start is not None and line.startswith("}"):
            bodies.append((start, index))
            start = None
    return bodies


def _legs() -> list[Path]:
    legs = sorted(LEGS_DIR.glob("*-leg.sh"))
    # An empty population makes every assertion below vacuous while the file reports green —
    # the exact failure this directory exists to catch.
    assert legs, "no legs found; this test is measuring the wrong directory"
    return legs


def _classify() -> tuple[dict[Path, set[str]], list[Path]]:
    """Return (switches per TOP-LEVEL leg, the nested legs) — both derived from the smoke."""
    lines = _smoke_lines()
    bodies = _function_bodies(lines)
    guards = _guards_per_line(lines)
    top: dict[Path, set[str]] = {}
    nested: list[Path] = []
    for leg in _legs():
        function = leg.stem.replace("-", "_")
        switches = set(_SWITCH.findall(leg.read_text(encoding="utf-8")))
        called_at_top = False
        for index, line in enumerate(lines):
            if _COMMENT.match(line) or not re.search(rf"(^|\s){function}(\s|$)", line):
                continue
            if any(begin <= index <= end for begin, end in bodies):
                continue
            called_at_top = True
            switches |= guards[index]
        if called_at_top:
            top[leg] = switches
        else:
            nested.append(leg)
    return top, nested


def _decided_in_fixture() -> set[str]:
    """Switches this fixture makes an explicit decision about — "0" or "1", both count."""
    text = FIXTURE.read_text(encoding="utf-8")
    return set(re.findall(r'"(SMOKE_[A-Z_]+)":\s*"[01]"', text))


def test_the_nesting_predicate_still_separates_the_two_kinds() -> None:
    """The control. With nesting broken, every leg looks top-level and this gate would demand
    a switch from legs whose caller already carries one — the false-red failure that gets a
    gate deleted. A floor on BOTH sides is what makes the classification falsifiable."""
    top, nested = _classify()
    assert top, "no leg is called at top level; check the smoke's call sites"
    assert nested, (
        "no leg is classified as called from inside another leg, but browser-transcript and "
        "commit-timeline are — the nesting predicate has stopped working"
    )


def test_every_top_level_leg_can_be_switched_off_at_all() -> None:
    top, _ = _classify()
    unswitchable = [leg.name for leg, switches in top.items() if not switches]
    assert not unswitchable, (
        "these legs run on every scenario with nothing able to turn them off — neither the "
        f"file nor its call site compares a SMOKE_* switch: {unswitchable}"
    )


def test_every_top_level_leg_switch_is_decided_in_this_fixture() -> None:
    """Decided, not merely off: a leg that SHOULD run here says "1" (rights, export, push).

    What the fixture may not do is stay silent, because silence is how a leg that needs a
    live browser, a live mcp-server or a vendor CLI ends up running inside an offline unit
    suite — and the author who would have added the line is the one who did not know it
    existed.
    """
    top, _ = _classify()
    decided = _decided_in_fixture()
    undecided = sorted(
        f"{leg.name} (one of {sorted(switches)})"
        for leg, switches in top.items()
        if not (switches & decided)
    )
    assert not undecided, (
        "these legs run at top level and this fixture decides nothing about them, so they "
        "will run for real inside the offline gate. Set one of their switches to '0' (or to "
        f"'1' if the leg genuinely belongs here) in {FIXTURE.name}: {undecided}"
    )
