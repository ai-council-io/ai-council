"""The hook program keeps what it remembers under ONE root, and a session cannot name its own places.

What this does NOT cover — read first:

- a place the program builds at RUN time from pieces none of which is a literal: the scan reads
  literals, so such a place is seen only if one of its pieces is;
- a place outside the program (`council-hooks/src`) is not a hook's place to this file.

Why (ADR-123). Beside ``AI_COUNCIL_STATE_ROOT`` the hooks once kept machine-wide places of their own,
written literally under /tmp: the project-name cache, the per-project list of changed files, the
reanalyze dedup, side logs. Two runs of the hook tests that the state-root gate called clean still
wrote about thirty files there, and a test resolving a live project's name to a stub's id would
have redirected every live session on the machine for ten minutes.

So the rule is structural:

1. a machine-wide place in the program is the default of an ``AI_COUNCIL_*`` override
   (``council-hooks/src/places.rs``) or derives from one — never a literal of its own. The overrides
   are what ``tests/hook_invocation_gate.py`` isolates for every test;
2. the program's own directories under the state root cannot be named by a session, so neither a
   purge nor the stale sweep reaches them.

Where a place is, the program says (``council-hooks place``); the tests ask it rather than spell it.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
from pathlib import Path

from tests import council_hooks_program
from tests.council_hooks_program import program
from tests.hook_invocation_gate import current_state_root, hook_isolation_env, isolation_population
from tests.unit.test_hooks.program_source import SOURCE, product_sources

PLACES = SOURCE / "places.rs"

#: A literal that names a place on the machine outside every override.
_MACHINE_WIDE = re.compile(r'"/tmp\b|temp_dir\(\)')
#: Machine-wide names the program may still carry, each with the reason it is not a place it keeps.
#: A new line here is a decision, and it must say why.
_NOT_A_PLACE_THE_HOOK_KEEPS = {
    ("hooks/self_update.rs", "env::temp_dir()"):
        "the downloaded installer, written to a temporary file named by the process id and removed "
        "as soon as it has run",
    ("install/run/uninstall.rs", "std::env::temp_dir()"):
        "Windows only: the running program moves itself out of Council's tree into %TEMP% under a name "
        "of its process id, because Windows does not let a running program delete itself; the person is "
        "told to delete that file — no hook keeps or reads anything there (HK-4.1)",
}


def _machine_wide_literals() -> list[str]:
    found = []
    for source, code in product_sources():
        if source == PLACES:
            continue
        relative = str(source.relative_to(SOURCE))
        lines = source.read_text(encoding="utf-8").splitlines()
        for number, line in enumerate(code.splitlines(), start=1):
            if not _MACHINE_WIDE.search(line):
                continue
            if any(relative == name and literal in line for name, literal in _NOT_A_PLACE_THE_HOOK_KEEPS):
                continue
            found.append(f"council-hooks/src/{relative}:{number}: {lines[number - 1].strip()}")
    return found


def _place(*what: str, env: dict[str, str] | None = None) -> Path:
    """Where the program keeps `what`, under this test's places (or `env`'s)."""
    environment = {
        **os.environ, **hook_isolation_env(),
        "AI_COUNCIL_HOOKS_ROOT": f"{current_state_root()}.hooks-root", **(env or {}),
    }
    out = subprocess.run(  # noqa: S603 — the program built from this tree
        [str(program()), "place", *what], capture_output=True, text=True, check=True, timeout=30,
        env=environment,
    ).stdout.strip()
    assert out, f"the program named no place for {what}"
    return Path(out)


def test_the_scan_finds_the_places_that_are_known_to_exist() -> None:
    """Known-answer rows: an instrument that cannot find these finds nothing, and its empty answer
    below would then read as a clean tree."""
    assert {"AI_COUNCIL_STATE_ROOT", "AI_COUNCIL_HOOK_LOG_FILE"} <= set(isolation_population())
    assert _MACHINE_WIDE.search(PLACES.read_text(encoding="utf-8")), (
        "places.rs keeps the defaults, and the scan is blind to them"
    )
    assert _MACHINE_WIDE.search('PathBuf::from("/tmp/.ai-council-changed")'), "the literal pattern is blind"


def test_no_module_names_a_machine_wide_place_of_its_own() -> None:
    found = _machine_wide_literals()
    assert not found, (
        "the hook program names a machine-wide place outside every override, so no test can move it "
        "and every test run writes into the one live sessions use. Derive it from `Places` "
        "(places.rs), or give it an AI_COUNCIL_* override there — tests/hook_invocation_gate.py then "
        "isolates it by itself:\n  " + "\n  ".join(found)
    )


def test_per_project_state_lives_under_the_state_root() -> None:
    root = current_state_root()
    for what in (
        ("project-state",),
        ("project-resolution", "/somewhere/some-project", "some-project"),
        ("project-changed", "11111111-2222-3333-4444-555555555555"),
    ):
        path = _place(*what)
        assert root in path.parents, f"{what[0]} keeps its state outside the state root: {path}"


def test_a_session_cannot_be_named_after_the_program_s_own_places() -> None:
    assert _place("session", "s-ordinary").name == "s-ordinary", "control"
    for name in ("_projects", "orphaned-render-outbox"):
        assert _place("session", name).name == "nosession", (
            f"a payload naming {name!r} as its session got the program's own directory to write into"
        )


def test_a_purge_in_the_name_of_shared_state_deletes_nothing() -> None:
    changed = _place("project-changed", "p-purge")
    changed.write_text("pkg/mod.py\n", encoding="utf-8")

    council_hooks_program.purge({**os.environ, **hook_isolation_env()}, changed.parent.name)

    assert changed.exists(), "SessionEnd for a session named like the per-project directory deleted it"


def test_the_stale_sweep_leaves_the_shared_state_alone() -> None:
    changed = _place("project-changed", "p-sweep")
    changed.write_text("pkg/mod.py\n", encoding="utf-8")
    abandoned = _place("session", "s-abandoned")
    three_hours_ago = time.time() - 3 * 3600
    for directory in (changed.parent, abandoned):
        os.utime(directory, (three_hours_ago, three_hours_ago))

    council_hooks_program.purge({**os.environ, **hook_isolation_env()}, "s-current")

    assert not abandoned.exists(), "control: an abandoned session must be swept, or this proves nothing"
    assert changed.exists(), "the stale sweep took the per-project state along with abandoned sessions"


def _a_hook_logging_into(log: Path, tmp_path: Path) -> subprocess.CompletedProcess[str]:
    """One run of a program hook that logs and needs nothing else: `doc-reminder` in a directory
    that is no repository."""
    plain = tmp_path / "plain"
    plain.mkdir(exist_ok=True)
    return subprocess.run(  # noqa: S603 — the program built from this tree
        [str(program()), "--agent", "claude-code", "doc-reminder"],
        input=json.dumps({"session_id": "s-log", "hook_event_name": "UserPromptSubmit", "prompt": "go"}),
        capture_output=True, text=True, check=False, timeout=60,
        env={**os.environ, **hook_isolation_env(), "HOME": str(tmp_path / "home"),
             "AI_COUNCIL_HOOKS_ROOT": str(tmp_path / "hooks-root"), "CLAUDE_PROJECT_DIR": str(plain),
             "GIT_CEILING_DIRECTORIES": str(tmp_path),
             "AI_COUNCIL_HOOK_LOG_FILE": str(log), "AI_COUNCIL_HOOK_LOG": "1"},
    )


def test_the_log_is_written_where_it_is_told_even_into_a_new_directory(tmp_path: Path) -> None:
    log = tmp_path / "not" / "yet" / "hooks.log"
    done = _a_hook_logging_into(log, tmp_path)

    assert done.returncode == 0, done.stderr
    assert log.is_file(), "the logger wrote nothing because its directory did not exist, and said nothing"
    assert "[doc-reminder:" in log.read_text(encoding="utf-8")


def test_side_logs_live_beside_the_hook_log(tmp_path: Path) -> None:
    log = tmp_path / "logs" / "hooks.log"
    side = _place("side-log", "probe", env={"AI_COUNCIL_HOOK_LOG_FILE": str(log)})

    assert side == log.parent / "ai-council-probe-hook.log", (
        "a detached copy's log would not follow the hook log the test moved"
    )


def test_a_log_that_cannot_be_opened_says_nothing_to_the_hook(tmp_path: Path) -> None:
    """The logger observes; a log it cannot write must not become output of the hook it observes —
    a gate that denies hands its stderr to the agent. The control: the same hook into a writable log
    lands its lines and prints nothing either."""
    blocked = tmp_path / "a-file"
    blocked.write_text("", encoding="utf-8")

    control = _a_hook_logging_into(tmp_path / "logs" / "hooks.log", tmp_path)
    silenced = _a_hook_logging_into(blocked / "hooks.log", tmp_path)

    assert control.stderr == "" and (tmp_path / "logs" / "hooks.log").is_file(), control
    assert silenced.returncode == 0, silenced
    assert silenced.stderr == "", f"the logger spoke on the hook's stderr: {silenced.stderr!r}"
