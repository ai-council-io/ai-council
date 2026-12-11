"""`session_id` becomes a path, so it must be one segment or nothing.

The program's purge of a session (`council-hooks cleanup-dedup` on SessionEnd) removes
`<state root>/<session_id>`, and `state::ensure_session_dir` names the directory every other hook
writes into. Both take the value straight from the hook payload, so the id is a PATH INPUT, and a
path input that is not constrained reaches wherever it likes. Measured 2026-09-09 on the hooks of
the time, before the guard: a purge of `../victim` deleted `$root/../victim`.

A safety that belongs to another tool is not this code's: `rm` refusing a path ending in `..` saved
the `evil/../..` probe and does nothing for `../victim`.

In practice the id is a uuid the client mints, so this is a latent hazard rather than a live one.
It is held anyway because the cost is one comparison and the failure is unbounded deletion.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from tests import council_hooks_program
from tests.hook_invocation_gate import hook_isolation_env


def _session_dir(root: Path, session_id: str) -> str:
    """What the program names (and creates) as the session's directory under `root`."""
    env = {"PATH": "/usr/bin:/bin", **hook_isolation_env(), "AI_COUNCIL_STATE_ROOT": str(root),
           "AI_COUNCIL_HOOKS_ROOT": f"{root}.hooks-root"}
    return subprocess.run(  # noqa: S603 — the program built from this tree
        [str(council_hooks_program.program()), "place", "session", session_id],
        env=env, capture_output=True, text=True, check=True, timeout=30,
    ).stdout.strip()


def _purge(root: Path, session_id: str) -> subprocess.CompletedProcess[str]:
    return council_hooks_program.purge(
        {"PATH": "/usr/bin:/bin", **hook_isolation_env(), "AI_COUNCIL_STATE_ROOT": str(root)}, session_id)


@pytest.mark.parametrize(
    "session_id",
    ["../victim", "a/../../victim", "sub/dir", "..", ".", "/abs"],
    ids=["climbs", "climbs-deeper", "nested", "dotdot", "dot", "absolute"],
)
def test_a_session_id_that_is_not_one_segment_deletes_nothing(
    tmp_path: Path, session_id: str,
) -> None:
    """The discriminating input: a value that resolves outside the root.

    A guard that only refused the literal `..` would pass `../victim`, which is
    the form that actually deleted something.
    """
    root = tmp_path / "state"
    (root / "mine").mkdir(parents=True)
    victim = tmp_path / "victim"
    victim.mkdir()
    (victim / "keep.txt").write_text("precious", encoding="utf-8")

    _purge(root, session_id)

    assert (victim / "keep.txt").exists(), (
        f"session_id {session_id!r} reached outside the state root and deleted "
        "a directory that is not this session's"
    )


def test_the_ordinary_session_id_is_still_purged(tmp_path: Path) -> None:
    """The control, and it is what stops the fix from being 'refuse everything'.

    Without it a guard that rejected every id would pass every case above while
    breaking the cleanup the function exists for.
    """
    root = tmp_path / "state"
    session = "b2dccae4-2f79-41df-ac69-aee331ed5c7e"
    (root / session / "seen").mkdir(parents=True)

    result = _purge(root, session)

    assert result.returncode == 0, result.stderr
    assert not (root / session).exists(), "a well-formed session is still dropped"


def test_a_traversing_id_does_not_get_a_directory_either(tmp_path: Path) -> None:
    """The session's directory is the other door on the same value.

    Guarding only the delete would leave every hook writing this session's state
    into someone else's directory — quieter, and it corrupts rather than removes.
    """
    root = tmp_path / "state"
    root.mkdir(parents=True)

    answer = _session_dir(root, "../elsewhere")

    assert not (tmp_path / "elsewhere").exists(), (
        "a traversing id was handed a directory outside the root"
    )
    assert answer.startswith(str(root)), (
        f"the program named {answer!r}, which is not under the state root"
    )
