"""The reverse pointer from a gate to the rule it enforces, and the ways it can rot.

Two instruments built on 2026-08-23 to answer "which conventions are enforced?" both failed
in both directions — false credit and false misses — because a gate and its rule were linked
only by somebody having read two pieces of English and noticed they agreed. Both also missed
the strongest gate in the repository, `kb-gate.sh`, because both searched `tests/` and that
gate refuses a tool call rather than asserting anything.

`scripts/convention_gates.py` replaces the reading with a declaration the gate makes about
itself. This file guards the declaration: a slug that is malformed, or that names no live
convention, turns an honest "we do not know" into a confident wrong answer, which is worse
than the state it replaced.

Verified non-decorative — each guard broken on purpose and the file re-run:

    an upper-case slug in one declaration     1 failed, 4 passed  (slug shape)
    SEARCH narrowed back to tests/ only       1 failed, 4 passed  (where it looks)
    the declaration patterns made to match
      nothing at all                          3 failed, 2 passed

The first two move exactly one test each. The third moves three, and that is right rather
than sloppy: with nothing discoverable, "it reaches outside tests/" and "it reads without
importing" have no material to be true about. The anti-vacuity test is the one that names
the cause; the other two are its consequences.
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

REPO = Path(__file__).resolve().parents[3]


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "convention_gates", REPO / "scripts" / "convention_gates.py",
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["convention_gates"] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def gates() -> ModuleType:
    return _load()


def test_the_scan_finds_something(gates: ModuleType) -> None:
    """Anti-vacuity. Every assertion below is trivially true over an empty result, so a
    scanner that silently stopped matching would make this whole file green and useless —
    the exact failure mode the instruments it replaces suffered from."""
    assert gates.discover(), "no gate declares a convention; the scanner is broken"


def test_the_scan_reaches_outside_tests(gates: ModuleType) -> None:
    """The blind spot that made both earlier instruments wrong, pinned as a requirement.

    A test runs after the line is written; a hook that refuses runs at the moment of the
    action, and for rules about behaviour only the second can work. A scanner that looks
    only in `tests/` cannot see the second kind, and would report the project's strongest
    gate as absent.
    """
    found = gates.discover()
    outside = {g for gs in found.values() for g in gs if not g.startswith("tests/")}

    assert outside, (
        "every declaration found lives under tests/ — either the shell form stopped being "
        "scanned, or a refusing gate lost its declaration"
    )


def test_every_declared_slug_is_well_formed(gates: ModuleType) -> None:
    """A slug is a convention FQN tail: lower-case, hyphen-separated.

    Checked because a typo produces a declaration that matches no convention, and an
    unmatched declaration reads to a coverage report exactly like a rule nobody guards.
    """
    bad = sorted(s for s in gates.discover() if not gates.SLUG_OK.match(s))

    assert not bad, f"malformed convention slugs declared: {bad}"


def test_no_gate_declares_the_same_slug_twice(gates: ModuleType) -> None:
    """Duplicates inside one file inflate any count derived from this — the same defect
    the forward instrument had when one gate covering one instance was credited with a
    whole class."""
    for slug, gate_files in gates.discover().items():
        assert len(gate_files) == len(set(gate_files)), (
            f"{slug} is declared more than once by the same file"
        )


def test_a_declaration_is_read_without_importing_the_module(
    gates: ModuleType, tmp_path: Path,
) -> None:
    """Parsed, never imported.

    Importing a test module runs its imports, and this repository has a standing example of
    an import that MUTATES global state: `mcp_server.server` strips tools from the registry
    at import time. A tool that reports on the repository must not change it — so the check
    is that a module which would EXPLODE on import still yields its declaration.
    """
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_boom.py").write_text(
        'ENFORCES = ("some-rule",)\n\nraise RuntimeError("importing me is a side effect")\n',
        encoding="utf-8",
    )
    (tmp_path / "scripts").mkdir()

    found = gates.discover(tmp_path)

    assert found == {"some-rule": ["tests/test_boom.py"]}
