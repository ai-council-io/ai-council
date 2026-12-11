"""The hook gate fails a test that runs a hook the way no Claude Code session ever does.

Driven through a REAL pytest run of synthetic tests in `tmp_path`, with the gate's own fixtures as
their conftest. The verdict is a property of pytest's fixture machinery — which fixtures run, in what
order, and what a teardown failure is reported as — so calling the gate's helpers directly would
measure the author's model of that machinery rather than the machinery
(`knowledge/note/f1e719067a674692a892fbb7c8794893`). The synthetic hook is a copy of the hook program,
which the gate recognises by name and asks for its places; its hook is `update-notice`, which with no
notice waiting does nothing, so the run is free of side effects.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import textwrap
import xml.etree.ElementTree as ET
from pathlib import Path

from tests.council_hooks_program import places, program
from tests.hook_invocation_gate import fixture_isolated, isolation_population

REPO = Path(__file__).resolve().parents[3]

_CONFTEST = f"""
import sys
sys.path.insert(0, {str(REPO)!r})
from tests.hook_invocation_gate import (  # noqa: F401 — fixtures are found by name
    hook_invocation_gate,
    hook_state_root,
    hook_state_root_session,
)
"""

_TESTS = '''
import json
import os
import subprocess
from pathlib import Path

import pytest

from tests.hook_invocation_gate import hook_isolation_env, isolation_population

HERE = Path(__file__).parent
PROGRAM = HERE / "hooks" / "council-hooks"
#: A hook of the program: every one of them reads the hooks root, which follows HOME.
HOOK = [str(PROGRAM), "--agent", "claude-code", "update-notice"]
#: A question to the program, not a hook: it names places and runs none of them.
QUESTION = [str(PROGRAM), "places"]
NAMED = json.dumps({"session_id": "s-1", "hook_event_name": "PostToolUse"})
NAMELESS = json.dumps({"hook_event_name": "PostToolUse"})
REAL_ROOT = min(isolation_population()["AI_COUNCIL_STATE_ROOT"])
SHARED_LOG = min(isolation_population()["AI_COUNCIL_HOOK_LOG_FILE"])


def _bare_env():
    return {"PATH": os.environ["PATH"]}


def _hooks_root():
    # The program reads the hooks root, which follows HOME: a test names its own, as the program's
    # tests do (tests/council_hooks_program.py, `<state root>.hooks-root`).
    return {"AI_COUNCIL_HOOKS_ROOT": os.environ["AI_COUNCIL_STATE_ROOT"] + ".hooks-root"}


def _own_hooks_root():
    return {**os.environ, **_hooks_root()}


def test_under_the_real_root():
    subprocess.run(HOOK, input=NAMED, text=True, env=_bare_env(), check=True)


def test_under_the_real_root_named_explicitly():
    env = {**_bare_env(), **hook_isolation_env(), **_hooks_root(), "AI_COUNCIL_STATE_ROOT": REAL_ROOT}
    subprocess.run(HOOK, input=NAMED, text=True, env=env, check=True)


def test_a_private_hooks_root_keeps_the_log_it_holds_private():
    # The log lies in the hooks root when nothing names it (HK-D17): a private root, a private log —
    # under the real HOME, where a gate that guessed the log from HOME would call it shared.
    env = _own_hooks_root()
    del env["AI_COUNCIL_HOOK_LOG_FILE"]
    subprocess.run(HOOK, input=NAMED, text=True, env=env, check=True)


def test_the_log_left_unnamed_under_the_real_home():
    env = {**os.environ}
    del env["AI_COUNCIL_HOOK_LOG_FILE"]
    subprocess.run(HOOK, input=NAMED, text=True, env=env, check=True)


def test_the_shared_log_named_explicitly():
    env = {**_bare_env(), **hook_isolation_env(), **_hooks_root(), "AI_COUNCIL_HOOK_LOG_FILE": SHARED_LOG}
    subprocess.run(HOOK, input=NAMED, text=True, env=env, check=True)


def test_a_log_switched_off_needs_no_file_of_its_own():
    env = {**_bare_env(), **hook_isolation_env(), **_hooks_root(), "AI_COUNCIL_HOOK_LOG": "0"}
    del env["AI_COUNCIL_HOOK_LOG_FILE"]
    subprocess.run(HOOK, input=NAMED, text=True, env=env, check=True)


def test_an_environment_built_from_scratch_with_the_helper():
    env = {**_bare_env(), **hook_isolation_env(), **_hooks_root()}
    subprocess.run(HOOK, input=NAMED, text=True, env=env, check=True)


def test_without_a_session():
    subprocess.run(HOOK, input=NAMELESS, text=True, env=_own_hooks_root(), check=True)


def test_with_an_empty_session():
    payload = json.dumps({"session_id": "", "hook_event_name": "Stop"})
    subprocess.run(HOOK, input=payload, text=True, env=_own_hooks_root(), check=True)


def test_no_stdin_under_the_real_root():
    subprocess.run(HOOK, stdin=subprocess.DEVNULL, env=_bare_env(), check=True)


@pytest.mark.hook_payload_without_session
def test_without_a_session_on_purpose():
    subprocess.run(HOOK, input=NAMELESS, text=True, env=_own_hooks_root(), check=True)


def test_the_way_claude_code_does_it():
    subprocess.run(HOOK, input=NAMED, text=True, env=_own_hooks_root(), check=True)


def test_input_that_is_not_json():
    subprocess.run(HOOK, input="{not json at all", text=True, env=_own_hooks_root(), check=True)


def test_a_program_that_is_not_a_hook():
    subprocess.run(["cat"], input=NAMELESS, text=True, env=_bare_env(), check=True)


def test_a_place_that_follows_home_under_the_real_home():
    subprocess.run(HOOK, input=NAMED, text=True, check=True)


def test_a_place_that_follows_home_under_a_home_of_its_own():
    env = {**os.environ, "HOME": str(HERE / "home")}
    subprocess.run(HOOK, input=NAMED, text=True, env=env, check=True)


def test_a_question_asked_under_the_real_root():
    subprocess.run(QUESTION, env=_bare_env(), capture_output=True, check=True)


def test_a_question_asked_under_this_tests_places():
    subprocess.run(QUESTION, env=_own_hooks_root(), capture_output=True, check=True)


@pytest.mark.hook_reads_a_shared_default
def test_a_question_about_a_default_on_purpose():
    subprocess.run(QUESTION, env=_bare_env(), capture_output=True, check=True)


def test_places_a():
    (HERE / "places-a.json").write_text(json.dumps(hook_isolation_env()))


def test_places_b():
    (HERE / "places-b.json").write_text(json.dumps(hook_isolation_env()))
'''

#: What the gate must answer for each synthetic test. "error" is how pytest reports a fixture that
#: fails in its teardown — the gate reads the launches after the test body, the pattern
#: `tests/unit/gateway_double.py` already uses.
_EXPECTED = {
    "test_under_the_real_root": ("error", "SHARED AI_COUNCIL_STATE_ROOT"),
    "test_under_the_real_root_named_explicitly": ("error", "SHARED AI_COUNCIL_STATE_ROOT"),
    "test_a_private_hooks_root_keeps_the_log_it_holds_private": ("passed", ""),
    "test_the_log_left_unnamed_under_the_real_home": ("error", "SHARED AI_COUNCIL_HOOK_LOG_FILE"),
    "test_the_shared_log_named_explicitly": ("error", "SHARED AI_COUNCIL_HOOK_LOG_FILE"),
    "test_a_log_switched_off_needs_no_file_of_its_own": ("passed", ""),
    "test_an_environment_built_from_scratch_with_the_helper": ("passed", ""),
    "test_without_a_session": ("error", "no session_id"),
    "test_with_an_empty_session": ("error", "no session_id"),
    "test_no_stdin_under_the_real_root": ("error", "SHARED AI_COUNCIL_STATE_ROOT"),
    "test_without_a_session_on_purpose": ("passed", ""),
    "test_the_way_claude_code_does_it": ("passed", ""),
    "test_input_that_is_not_json": ("passed", ""),
    "test_a_program_that_is_not_a_hook": ("passed", ""),
    "test_a_place_that_follows_home_under_the_real_home": ("error", "SHARED AI_COUNCIL_HOOKS_ROOT"),
    "test_a_place_that_follows_home_under_a_home_of_its_own": ("passed", ""),
    "test_a_question_asked_under_the_real_root": ("error", "SHARED AI_COUNCIL_STATE_ROOT"),
    "test_a_question_asked_under_this_tests_places": ("passed", ""),
    "test_a_question_about_a_default_on_purpose": ("passed", ""),
    "test_places_a": ("passed", ""),
    "test_places_b": ("passed", ""),
}

_CONFTEST_WITHOUT_THE_ROOT = f"""
import sys
sys.path.insert(0, {str(REPO)!r})
from tests.hook_invocation_gate import hook_invocation_gate  # noqa: F401 — the root fixtures left out on purpose
"""

_TESTS_WITHOUT_THE_ROOT = '''
import json
import subprocess
from pathlib import Path

PROGRAM = Path(__file__).parent / "hooks" / "council-hooks"


def test_inherits_an_environment_that_names_no_root():
    subprocess.run([str(PROGRAM), "--agent", "claude-code", "update-notice"],
                   input=json.dumps({"session_id": "s-1"}), text=True, check=True)
'''


def _run_synthetic_suite(
    tmp_path: Path, conftest: str = _CONFTEST, tests: str = _TESTS,
) -> dict[str, tuple[str, str]]:
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    shutil.copy2(program(), hooks / "council-hooks")
    (tmp_path / "conftest.py").write_text(textwrap.dedent(conftest), encoding="utf-8")
    (tmp_path / "test_synthetic.py").write_text(tests, encoding="utf-8")
    report = tmp_path / "report.xml"
    isolated = set(isolation_population()) | {"AI_COUNCIL_HOOK_LOG", "PYTEST_ADDOPTS"}
    env = {k: v for k, v in os.environ.items() if k not in isolated}
    run = subprocess.run(  # noqa: S603 — the interpreter running this very test
        [
            sys.executable, "-m", "pytest", str(tmp_path / "test_synthetic.py"),
            "-p", "no:cacheprovider", "-q",
            "-c", str(REPO / "pyproject.toml"), "--rootdir", str(tmp_path),
            f"--junitxml={report}",
        ],
        cwd=tmp_path, env=env, capture_output=True, text=True, timeout=120, check=False,
    )
    assert report.is_file(), f"the synthetic suite did not run:\n{run.stdout[-2000:]}\n{run.stderr[-2000:]}"
    outcomes: dict[str, tuple[str, str]] = {}
    for case in ET.parse(report).getroot().iter("testcase"):
        name = case.get("name", "")
        verdict, text = "passed", ""
        for child in case:
            if child.tag in {"failure", "error"}:
                verdict = child.tag if child.tag == "error" else "failed"
                text = f"{child.get('message', '')}\n{child.text or ''}"
        # A teardown error adds a second <testcase> entry with the same name in some pytest
        # versions and a nested <error> in others; the worst verdict wins either way.
        if outcomes.get(name, ("passed", ""))[0] == "passed":
            outcomes[name] = (verdict, text)
    return outcomes


def _wrong(outcomes: dict[str, tuple[str, str]], names: set[str] | frozenset[str]) -> list[str]:
    wrong = []
    for name in sorted(names):
        verdict, words = _EXPECTED[name]
        got, text = outcomes[name]
        if got != verdict or words not in text:
            wrong.append(f"{name}: expected {verdict} naming {words!r}, got {got}: {text.strip()[:300]}")
    return wrong


def test_the_gate_answers_each_way_a_test_can_run_a_hook(tmp_path: Path) -> None:
    outcomes = _run_synthetic_suite(tmp_path)
    assert set(outcomes) == set(_EXPECTED), f"the synthetic suite did not run as written: {sorted(outcomes)}"
    wrong = _wrong(outcomes, set(_EXPECTED))
    assert not wrong, "\n".join(wrong)


def test_a_suite_that_lost_the_root_fixture_is_still_held(tmp_path: Path) -> None:
    """The gate judges the launch, not the fixture that usually makes it right.

    Every other cell runs with `hook_state_root` in place, so an inheriting launch always carries
    private places there — and a gate that stopped reading inherited environments would pass them
    all. This is the run where the fixture is gone and the child inherits none at all.
    """
    outcomes = _run_synthetic_suite(tmp_path, _CONFTEST_WITHOUT_THE_ROOT, _TESTS_WITHOUT_THE_ROOT)

    verdict, text = outcomes["test_inherits_an_environment_that_names_no_root"]
    assert verdict == "error", f"a launch under the real root went unnamed: {verdict} {text.strip()[:300]}"
    asked = {**os.environ, "AI_COUNCIL_HOOKS_ROOT": str(tmp_path / "hooks-root")}
    kept = set(fixture_isolated()) & set(places(asked)["defaults"])
    assert "AI_COUNCIL_STATE_ROOT" in kept, f"known-answer row: the program keeps its state root ({kept})"
    for name in kept:
        assert f"names no {name}" in text, f"{name} went unnamed: {text.strip()[:600]}"


def test_every_test_gets_private_places_of_its_own(tmp_path: Path) -> None:
    _run_synthetic_suite(tmp_path)
    places_a = json.loads((tmp_path / "places-a.json").read_text(encoding="utf-8"))
    places_b = json.loads((tmp_path / "places-b.json").read_text(encoding="utf-8"))

    assert set(places_a) == set(fixture_isolated()), places_a
    assert "AI_COUNCIL_STATE_ROOT" in places_a, "known-answer row: the state root is always isolated"
    for name in fixture_isolated():
        defaults = isolation_population()[name]
        assert places_a[name] != places_b[name], f"two tests shared one {name}, so one can silence the other"
        assert {places_a[name], places_b[name]}.isdisjoint(defaults), f"a test ran with the shared {name}"
