"""A leg must be sourced before the line that reaches it, or the gate dies mid-sentence.

Measured 2026-09-15. `stand-sweep-leg.sh` was sourced with the other section-level legs near
the bottom of `e2e-smoke.sh`, and called from INSIDE `workspace_answer_leg` — a function that
runs long before those lines. The result:

    scripts/internal/e2e-smoke.sh: line 1317: stand_sweep_leg: command not found

127 under `set -euo pipefail`, so the gate ENDED THERE. Sections 16i through 16r never ran and
the summary was never printed. Every leg in this repository is written to never return
non-zero for exactly this reason — and a leg that was never defined skips that discipline
entirely, because the shell refuses the call before any of the leg's own code exists.

`bash -n` cannot see it: the script is syntactically perfect. Nor can the switch gate — a
missing function has no switch to read. Nor does it fail in the offline fixture, whose
`SMOKE_WORKSPACE_LEG=0` means the call site is never reached at all. It only appears on a live
run, after the ten minutes it takes to get there.

## What is derived

Both sides. The population is `scripts/internal/*-leg.sh`; the ORDER is read off the script:
for a call inside a function body, the line that matters is where that FUNCTION is called at
top level, not where the call is written. That distinction is the whole gate — a nested call
can sit thousands of lines below its own `source` and still be fine, or thousands of lines
above it and be fatal.

## The blind spot, stated where it is read

A function called from another function called from a third is followed one level: the walk
resolves an enclosing function to its top-level call site, and if that call is ITSELF nested
the gate falls back to the call's own line, which is the conservative direction (it can
demand an earlier source than strictly necessary — a false red — rather than miss a late
one). No such chain exists in the smoke today; `TestTheWalkSeesNesting` keeps the
two-level case honest.
"""
from __future__ import annotations

import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
LEGS = REPO / "scripts" / "internal"
SMOKE = LEGS / "e2e-smoke.sh"

_COMMENT = re.compile(r"^\s*#")
_DEF = re.compile(r"^([a-z_]+)\(\)\s*\{")


def _bodies(lines: list[str]) -> list[tuple[str, int, int]]:
    """`(name, first, last)` for every `name() { … }` at column 0."""
    found: list[tuple[str, int, int]] = []
    name: str | None = None
    start = 0
    for index, line in enumerate(lines):
        match = _DEF.match(line)
        if match:
            name, start = match.group(1), index
        elif name is not None and line.startswith("}"):
            found.append((name, start, index))
            name = None
    return found


def _calls(lines: list[str], function: str) -> list[int]:
    pattern = re.compile(rf"(^|\s){re.escape(function)}(\s|$)")
    return [
        index for index, line in enumerate(lines)
        if not _COMMENT.match(line) and pattern.search(line)
    ]


def _source_line(lines: list[str], leg_file: str) -> int | None:
    needle = f'source "$SCRIPT_DIR/{leg_file}"'
    for index, line in enumerate(lines):
        if line.strip() == needle:
            return index
    return None


def _reached_at(lines: list[str], call: int, bodies: list[tuple[str, int, int]]) -> int:
    """The line at which `call` actually EXECUTES — the enclosing function's call site."""
    for name, first, last in bodies:
        if first <= call <= last:
            outer = [
                index for index in _calls(lines, name)
                if not (first <= index <= last)
                and not any(b <= index <= e for _, b, e in bodies)
            ]
            # See the module docstring: no top-level call found (a deeper chain) falls back
            # to the call's own line, which over-demands rather than under-demands.
            return min(outer) if outer else call
    return call


def late_legs(lines: list[str], legs: list[str]) -> list[str]:
    """Legs whose `source` comes after a line that reaches them, worst first."""
    bodies = _bodies(lines)
    late: list[str] = []
    for leg_file in legs:
        source = _source_line(lines, leg_file)
        if source is None:
            continue
        function = Path(leg_file).stem.replace("-", "_")
        for call in _calls(lines, function):
            if call == source:
                continue
            reached = _reached_at(lines, call, bodies)
            if reached < source:
                late.append(
                    f"{leg_file}: sourced at line {source + 1}, reached at line "
                    f"{reached + 1} (call written at line {call + 1})",
                )
                break
    return sorted(late)


def _smoke_lines() -> list[str]:
    return SMOKE.read_text(encoding="utf-8").splitlines()


def _leg_files() -> list[str]:
    legs = sorted(path.name for path in LEGS.glob("*-leg.sh"))
    assert legs, "no legs found; this test is measuring the wrong directory"
    return legs


class TestTheWalkSeesNesting:
    """Controls. Everything below is worthless if the walk cannot read the two shapes."""

    def test_a_nested_call_resolves_to_its_callers_line(self) -> None:
        lines = [
            'source "$SCRIPT_DIR/inner-leg.sh"',
            "outer() {",
            "  inner_leg a b",
            "}",
            "outer",
        ]
        assert _reached_at(lines, 2, _bodies(lines)) == 4

    def test_a_top_level_call_resolves_to_itself(self) -> None:
        lines = ['source "$SCRIPT_DIR/inner-leg.sh"', "inner_leg a b"]
        assert _reached_at(lines, 1, _bodies(lines)) == 1

    def test_the_real_smoke_has_both_shapes(self) -> None:
        lines = _smoke_lines()
        bodies = _bodies(lines)
        assert bodies, "no function bodies found in the smoke — the walk is broken"
        nested = [
            leg for leg in _leg_files()
            if any(
                any(first <= call <= last for _, first, last in bodies)
                for call in _calls(lines, Path(leg).stem.replace("-", "_"))
            )
        ]
        assert nested, (
            "no leg is called from inside another function, but commit-timeline and "
            "stand-sweep are — the nesting walk has stopped working"
        )


class TestTheOrderIsRight:
    def test_the_defect_is_caught_on_a_planted_script(self) -> None:
        """The mutation: the exact shape of 2026-09-15, on a synthetic script.

        Planted rather than made in `e2e-smoke.sh`: several sessions share this checkout and
        a production file rewritten mid-run breaks whoever is reading it.
        """
        late = [
            "workspace() {",
            "  planted_leg x",
            "}",
            "workspace",
            'source "$SCRIPT_DIR/planted-leg.sh"',
        ]
        assert late_legs(late, ["planted-leg.sh"]) == [
            "planted-leg.sh: sourced at line 5, reached at line 4 (call written at line 2)",
        ]

        # The control: the same script with the source first is clean, so the red above is
        # the ORDER and not the shape.
        early = [late[-1], *late[:-1]]
        assert late_legs(early, ["planted-leg.sh"]) == []

    def test_every_leg_the_smoke_calls_is_sourced_first(self) -> None:
        late = late_legs(_smoke_lines(), _leg_files())

        assert not late, (
            "these legs are sourced after the line that reaches them, so the live gate dies "
            f"with `command not found` (127) the moment it gets there: {late}. Move the "
            "`source` above the caller — for a leg called from inside the workspace section, "
            "that is the block next to commit-timeline-leg.sh."
        )
