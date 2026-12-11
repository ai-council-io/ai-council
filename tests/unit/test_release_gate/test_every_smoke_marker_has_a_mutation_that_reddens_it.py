"""Every promise the smoke prints must have a mutation that reddens exactly it.

The smoke's own coverage was ESTABLISHED this way once, as a measurement:
20 markers printed by the legs, 20 reddened by
`test_the_smoke_fails_when_the_product_is_broken`, both directions clean. A
measurement is a reading of a moment, and the next marker somebody adds is not in
it — so the reading is turned into a gate here.

## Why a list would not do, and this is the project's own rule

An enumeration of markers is written by the same person who forgot one, so it
forgets the same one. Both sides are DERIVED instead:

    population   what the legs PRINT      regex over scripts/internal/*.sh
    coverage     what the gate REDDENS    "FAIL <marker>" in the gate module

and compared in BOTH directions, because the reverse is not a pedantry: a marker
the gate reddens and no leg prints is a report about a BROKEN INSTRUMENT, not a
surplus test.

## Coverage is read from EVERY gate module, and that is a correction

Until 2026-09-15 the coverage side read one file —
`test_the_smoke_fails_when_the_product_is_broken.py` — because when this gate was
written that file held every mutation. It does not: a leg that runs only inside
the smoke's WORKSPACE section cannot be mutated from that file at all, since its
fixture is a stub HTTP API with `SMOKE_WORKSPACE_LEG=0` and the leg never
executes there. Such legs are mutated by a sibling module that sources the leg
directly, and `test_commit_timeline_leg_reads_a_real_handler.py` has done exactly
that since 2026-09-09 — invisibly to this gate, because that leg prints no
`family[case]` marker at all.

So a one-file reading demanded proof in the one place the proof could not be
written, which is the shape that gets a gate switched off. The coverage side now
reads every `test_*.py` in this directory, and `_CONTROL_MODULE` keeps a broken
glob from reading zero and calling it clean.

## The floor is necessary and NOT sufficient

`len(printed) >= N` separates "nothing" from "something" and is blind to "five
sevenths" — this repository has measured exactly that on a walk that found five
of seven trackers while its floor of five passed. So the floor stays as the
degenerate case where BOTH derivations can fail together, demoted from the main
control, and the set comparison is what answers completeness.

## The known-answer row, and why this instrument in particular needs one

The extractor family behind this measurement has under-reported FIVE times, each
time with a plausible number: it counted only `assert_status`; it searched legs by
function name; it matched section headers at line start; it read a page limit as a
population size; it knew two assert helpers out of three. Every one was caught by
a control rather than by care.

So a marker whose presence is known in advance is planted in the population below.
If the walk cannot find that one, its zero says nothing about anything.
"""

from __future__ import annotations

import pathlib
import re

REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]
LEGS = REPO_ROOT / "scripts" / "internal"
GATES = REPO_ROOT / "tests" / "unit" / "test_release_gate"

#: The module that carries the mutations for every leg reachable from the offline
#: stub fixture — still the bulk of them. Named as the control for the walk below:
#: a glob that stops finding it is reading the wrong directory, and its zero would
#: otherwise look like a repository with no proof anywhere.
_CONTROL_MODULE = "test_the_smoke_fails_when_the_product_is_broken.py"

#: A marker shaped `family[case]`. Deliberately matched on the SHAPE rather than
#: on a helper name: the fifth under-report by this instrument family came from
#: knowing `assert_status` and the PASS/FAIL literals while missing `assert_json`,
#: and the repair was to stop enumerating helpers.
_MARKER = r"([a-z0-9-]+\[[a-z0-9-]+\])"
_PRINTED = (
    re.compile(r'assert_\w+\s+"' + _MARKER),
    re.compile(r"(?:PASS|FAIL)\s+" + _MARKER),
    # A quoted argument that OPENS with a marker: the shape of any leg-local helper
    # (`_cd_pass "limits[stored] …"`). The sixth under-report of this family, 2026-09-23:
    # the context-delivery leg (16za) printed four markers through its own pass/fail
    # helpers, and the two shapes above saw none of them — so the gate passed a leg
    # nobody had seen fail. Measured when added: 96 markers before, 100 after, the four
    # new ones exactly that leg's and nothing else — no false hit anywhere in the legs.
    re.compile(r'"' + _MARKER),
    # A row of a TABLE-DRIVEN leg (`"id|workflow|switch|backstop[queue-armed]|…"`), printed
    # through a variable. The seventh under-report, 2026-09-24: the lifecycle backstop leg (17b)
    # judges two schedules from one table, and only the first marker entered the population —
    # through a WARN line that happens to open with it. Measured when added: 126 markers before,
    # 127 after, the new one exactly `backstop[queue-armed]` and no false hit in any other leg.
    re.compile(r"\|" + _MARKER + r"\|"),
)
_REDDENED = re.compile(r'"FAIL\s+' + _MARKER)

#: The known-answer row. It is asserted to be in the population BEFORE the
#: comparison runs, so a broken walk reports itself rather than reporting a clean
#: repository. Chosen because it is printed through `assert_json` — the helper
#: whose omission produced the most recent under-report.
_CONTROL_MARKER = "review-supplied[never-covered]"

#: The degenerate floor. Well below the 20 measured on 2026-09-02, because its job
#: is to catch a walk that found NOTHING (a renamed directory, a moved package),
#: not to police the count.
_MIN_MARKERS = 12


def _printed() -> set[str]:
    found: set[str] = set()
    for script in sorted(LEGS.glob("*.sh")):
        text = script.read_text(encoding="utf-8")
        for pattern in _PRINTED:
            found |= set(pattern.findall(text))
    return found


def _gate_modules() -> list[pathlib.Path]:
    modules = sorted(GATES.glob("test_*.py"))
    assert any(module.name == _CONTROL_MODULE for module in modules), (
        f"the walk over {GATES} did not find {_CONTROL_MODULE}, which carries most of "
        "the mutations. Its coverage set therefore says nothing — fix the walk before "
        "reading any result below"
    )
    return modules


def _reddened() -> set[str]:
    found: set[str] = set()
    for module in _gate_modules():
        found |= set(_REDDENED.findall(module.read_text(encoding="utf-8")))
    return found


def test_the_walk_finds_the_marker_whose_presence_is_known() -> None:
    """The control, and it runs first because everything below leans on it."""
    printed = _printed()

    assert _CONTROL_MARKER in printed, (
        f"the walk over {LEGS} did not find {_CONTROL_MARKER!r}, which is printed "
        "there through `assert_json`. Its zero on every other marker therefore "
        "says nothing about the legs — fix the extractor before reading any "
        "count below"
    )
    assert len(printed) >= _MIN_MARKERS, (
        f"the walk found {len(printed)} markers. This is the degenerate case — a "
        "walk that found nothing — and it is NOT the completeness check; the set "
        "comparison below is"
    )


def test_every_marker_a_leg_prints_has_a_mutation_that_reddens_it() -> None:
    """A promise nobody has seen fail is a claim, not a check.

    An assertion whose red has never been observed cannot be told from one that
    matches something other than what its name says. The gate module makes each
    mutation on purpose and asserts the marker it reddens, so a marker missing
    from it is a promise with no proof.
    """
    unproven = sorted(_printed() - _reddened())

    assert not unproven, (
        f"{unproven} are printed by a smoke leg and no module under "
        f"{GATES.name}/ has been seen to redden them. Add a mutation that breaks "
        "exactly that promise, and assert BOTH that its marker fails and that "
        "its neighbours do not — red from an adjacent guard reads identically. A "
        "leg that only runs in the smoke's workspace section cannot be mutated "
        "from the stub fixture: source it directly in its own module, the way "
        "test_the_orphan_stand_sweep_leg_sees_its_own_defect.py does."
    )


def test_every_marker_the_gate_reddens_is_one_a_leg_actually_prints() -> None:
    """The reverse, and it reports a broken instrument rather than a surplus test.

    A marker the gate expects and no leg prints means the assertion was renamed,
    moved or deleted while its mutation stayed behind — and that mutation now
    passes over nothing while looking like coverage.
    """
    orphaned = sorted(_reddened() - _printed())

    assert not orphaned, (
        f"{orphaned} are expected to fail by a module under {GATES.name}/ and no "
        f"leg under {LEGS.name} prints them. Either the assertion was renamed and "
        "its mutation left behind, or the leg was removed — in both cases the test "
        "is now green over nothing."
    )
