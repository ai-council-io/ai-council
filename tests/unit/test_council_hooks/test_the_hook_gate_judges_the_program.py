"""The hook gate holds a test that runs the hook program to the rules it holds a bash hook to.

Driven through a REAL pytest run of synthetic tests, with the gate's own fixtures as their
conftest — the harness of `tests/unit/test_hooks/test_the_hook_gate_holds_tests_to_reality.py`,
for the same reason: the verdict is a property of pytest's fixture machinery.

What it does not see: a hook subcommand's payload rule — the program has no hook subcommand yet
(HK-2 plan, step 4 moves the first one, and this file grows the case then).
"""
from __future__ import annotations

from pathlib import Path

from tests.council_hooks_program import program
from tests.unit.test_hooks.test_the_hook_gate_holds_tests_to_reality import _CONFTEST, _run_synthetic_suite

_TESTS = '''
import os
import subprocess

import pytest

PROGRAM = {program!r}
#: A stand-in carrying the program's NAME, which declares a place no bash hook declares.
STAND_IN = {stand_in!r}


def _bare_env():
    return {{"PATH": os.environ["PATH"]}}


def test_the_program_under_the_real_root():
    subprocess.run([PROGRAM, "places"], env=_bare_env(), capture_output=True, check=True)


def test_the_program_under_this_tests_places_and_the_real_home():
    subprocess.run([PROGRAM, "places"], capture_output=True, check=True)


def test_the_program_under_this_tests_places_and_a_home_of_its_own(tmp_path):
    env = {{**os.environ, "HOME": str(tmp_path)}}
    subprocess.run([PROGRAM, "places"], env=env, capture_output=True, check=True)


@pytest.mark.hook_reads_a_shared_default
def test_the_program_asked_for_a_default_on_purpose():
    subprocess.run([PROGRAM, "places"], env=_bare_env(), capture_output=True, check=True)


def test_a_program_that_keeps_a_place_no_bash_hook_declares():
    subprocess.run([STAND_IN, "places"], capture_output=True, check=True)
'''

#: Answers `places` and `describe` the way the program does, with one place of its own.
_STAND_IN = """#!/usr/bin/env python3
import json, sys
command = sys.argv[1] if len(sys.argv) > 1 else ""
if command == "places":
    print(json.dumps({"defaults": {"AI_COUNCIL_ONLY_THE_PROGRAM": "/tmp/only"}, "resolved": {}}))
elif command == "describe":
    print(json.dumps({"hooks": []}))
"""

_EXPECTED = {
    "test_the_program_under_the_real_root": ("error", "SHARED AI_COUNCIL_STATE_ROOT"),
    # The program reads every place it declares, the hooks' install root among them, which
    # follows HOME — so a test that runs it gives it a HOME of its own, as for a bash hook that
    # reads that root.
    "test_the_program_under_this_tests_places_and_the_real_home": ("error", "SHARED AI_COUNCIL_HOOKS_ROOT"),
    "test_the_program_under_this_tests_places_and_a_home_of_its_own": ("passed", ""),
    "test_the_program_asked_for_a_default_on_purpose": ("passed", ""),
    "test_a_program_that_keeps_a_place_no_bash_hook_declares": (
        "failed", "which this tree's council-hooks does not declare",
    ),
}


def test_the_gate_answers_each_way_a_test_can_run_the_program(tmp_path: Path) -> None:
    stand_in = tmp_path / "stand-in" / "council-hooks"
    stand_in.parent.mkdir()
    stand_in.write_text(_STAND_IN, encoding="utf-8")
    stand_in.chmod(0o755)
    tests = _TESTS.format(program=str(program()), stand_in=str(stand_in))
    outcomes = _run_synthetic_suite(tmp_path, _CONFTEST, tests)
    assert set(outcomes) == set(_EXPECTED), f"the synthetic suite did not run as written: {sorted(outcomes)}"
    wrong = []
    for name, (verdict, words) in _EXPECTED.items():
        got, text = outcomes[name]
        if got != verdict or words not in text:
            wrong.append(f"{name}: expected {verdict} naming {words!r}, got {got}: {text.strip()[:300]}")
    assert not wrong, "\n".join(wrong)
