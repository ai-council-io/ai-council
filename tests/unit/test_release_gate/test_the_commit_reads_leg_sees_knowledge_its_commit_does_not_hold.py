"""Smoke leg 16zzl, driven offline: green on a product that reads a branch's default branch as of the
commit it stands on, red on each way the product can read it otherwise, and red on the working product
when the newer entry's tree is reported at the older commit (the leg's own `SMOKE_COMMIT_READS_OVER`).

The leg is sourced for real and builds, moves and rebases its history with real git in a temporary
directory. Only the stand is a stand-in (`commit_reads_leg_stand.py`).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
LEG = REPO / "scripts" / "internal" / "commit-reads-leg.sh"
STAND = Path(__file__).with_name("commit_reads_leg_stand.py")

MARKERS = ("commit-reads[older-seen]", "commit-reads[newer-unseen]", "commit-reads[base-holds]",
           "commit-reads[rebased-sees]")


def _run(tmp_path: Path, mode: str = "works", *, env: dict[str, str] | None = None, host: Path | None = None) -> str:
    """Source the real leg against the stand-in; return what it printed."""
    host = host if host is not None else tmp_path / "host"
    host.mkdir(exist_ok=True)
    state = tmp_path / "stand.json"
    state.write_text(json.dumps({"mode": mode, "repo": str(host), "journal": [], "forks": {}, "entries": []}),
                     encoding="utf-8")
    driver = textwrap.dedent(f"""\
        set -euo pipefail
        PASS=0; FAIL=0; WARN=0; ERRORS=""; WARNINGS=""; BASE=http://stand
        c() {{ shift; echo "$*"; }}
        smoke_curl() {{
          local args=()
          while [ $# -gt 0 ]; do
            case "$1" in -s) ;; *) args+=("$1") ;; esac
            shift
          done
          "{sys.executable}" "{STAND}" "{state}" "${{args[@]}}"
        }}
        source {LEG}
        smoke_own_project() {{ echo "OWNED $1 $2"; }}
        commit_reads_leg
        echo "TOTALS pass=$PASS fail=$FAIL warn=$WARN"
    """)
    environment = {k: v for k, v in os.environ.items() if not k.startswith("SMOKE_")}
    environment.update({
        "SMOKE_COMMIT_READS_HOST_PATH": str(host), "SMOKE_COMMIT_READS_REPO_PATH": "/projects/cr",
        "SMOKE_COMMIT_READS_POLL": "0", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
    })
    environment.update(env or {})
    proc = subprocess.run(
        ["bash", "-c", driver], cwd=str(REPO), env=environment,
        capture_output=True, text=True, timeout=120, check=False,
    )
    return proc.stdout + proc.stderr + f"\nexit={proc.returncode}"


def test_a_product_that_reads_by_commit_passes_every_marker(tmp_path: Path) -> None:
    """The control: without it, every red below could come from a leg that fails always."""
    out = _run(tmp_path)

    for marker in MARKERS:
        assert f"PASS  {marker}" in out, out
    assert "TOTALS pass=4 fail=0 warn=0" in out, out
    assert "OWNED p-cr smoke-commit-reads-" in out, "the project the leg makes is owned until it is gone"
    assert "exit=0" in out, out


def test_the_history_the_leg_builds_is_the_one_it_describes(tmp_path: Path) -> None:
    """main at A then B; smoke/cut cut from A, then rebased onto B — read back from the real repository."""
    _run(tmp_path)
    host = str(tmp_path / "host")

    def git(*args: str) -> str:
        return subprocess.run(["git", "-C", host, *args], check=True, capture_output=True, text=True).stdout.strip()

    assert git("rev-list", "--count", "main") == "2"
    assert git("merge-base", "smoke/cut", "main") == git("rev-parse", "main"), "the cut is rebased onto B"
    assert git("rev-parse", "--abbrev-ref", "HEAD") == "main", "the clone's default branch stays main"
    assert "smoke/unpushed" not in git("for-each-ref", "refs/heads"), "the unpushed reader has no line"


def test_a_product_that_ignores_the_cutoff_fails_the_newer_marker(tmp_path: Path) -> None:
    """The cutoff removed: the branch is given what main wrote after it was cut."""
    out = _run(tmp_path, "cut-ignored")

    assert "PASS  commit-reads[older-seen]" in out, "the neighbour stays green: red from it would read the same"
    assert "FAIL  commit-reads[newer-unseen]" in out, out
    assert "FAIL  commit-reads[base-holds]" in out, out
    assert "not judged: smoke/cut was given the newer entry before the rebase too" in out, out
    assert "exit=0" in out, "a red marker must not end the gate"


def test_a_base_that_never_reaches_the_rule_fails_the_base_marker(tmp_path: Path) -> None:
    out = _run(tmp_path, "base-dropped")

    assert "FAIL  commit-reads[base-holds]" in out, out
    assert "standing on A was given '1' entries written at A (1 is right) and '1' written at B (0 is right)" in out, out
    for marker in ("commit-reads[older-seen]", "commit-reads[newer-unseen]", "commit-reads[rebased-sees]"):
        assert f"PASS  {marker}" in out, out


def test_a_fork_at_a_tip_read_as_before_it_fails_the_older_marker(tmp_path: Path) -> None:
    """is_tip unread: knowledge written at the very commit the branch was cut from goes missing."""
    out = _run(tmp_path, "tip-unread")

    assert "FAIL  commit-reads[older-seen]" in out, out
    assert "FAIL  commit-reads[rebased-sees]" in out, out


def test_an_entry_put_at_the_pass_rather_than_at_its_commit_fails_the_older_marker(tmp_path: Path) -> None:
    """Defect 4993b573's shape: the point is the tip the pass saw, so an entry at A reads as written at B."""
    out = _run(tmp_path, "point-at-tip")

    assert "FAIL  commit-reads[older-seen]" in out, out
    assert "FAIL  commit-reads[base-holds]" in out, out


def test_a_fork_not_found_again_after_the_rebase_fails_the_rebase_marker(tmp_path: Path) -> None:
    out = _run(tmp_path, "fork-stale")

    assert "FAIL  commit-reads[rebased-sees]" in out, out
    assert "after the rebase onto B a reader on smoke/cut was given '0' entries written at B, not 1" in out, out
    for marker in ("commit-reads[older-seen]", "commit-reads[newer-unseen]", "commit-reads[base-holds]"):
        assert f"PASS  {marker}" in out, out


def test_a_refused_reading_stops_the_leg_with_its_cause(tmp_path: Path) -> None:
    out = _run(tmp_path, "reading-refused")

    assert "FAIL  commit-reads[older-seen]" in out, out
    assert "an entry and its tree could not be written on main" in out, out
    assert "TOTALS pass=0 fail=1 warn=0" in out, out


def test_a_newer_entry_reported_at_the_older_commit_reddens_the_working_product(tmp_path: Path) -> None:
    """The leg's own knob: a product that is right puts that entry beside the older one."""
    out = _run(tmp_path, env={"SMOKE_COMMIT_READS_OVER": "older"})

    assert "PASS  commit-reads[older-seen]" in out, out
    assert "FAIL  commit-reads[newer-unseen]" in out, out
    assert "FAIL  commit-reads[base-holds]" in out, out
    assert "FAIL  commit-reads[rebased-sees] — not judged" in out, out
    assert "exit=0" in out, out


@pytest.mark.parametrize(
    ("env", "said"),
    [
        ({"SMOKE_COMMIT_READS_LEG": "0"}, "SKIP  commit-reads leg (SMOKE_COMMIT_READS_LEG=0)"),
        ({"SMOKE_COMMIT_READS_HOST_PATH": ""}, "SMOKE_COMMIT_READS_HOST_PATH is unset"),
    ],
    ids=["switched-off", "no-host-side"],
)
def test_a_leg_that_cannot_run_says_so_and_asserts_nothing(tmp_path: Path, env: dict[str, str], said: str) -> None:
    out = _run(tmp_path, env=env)

    assert said in out, out
    assert "TOTALS pass=0 fail=0 warn=0" in out, out


def test_a_directory_that_holds_something_is_refused_not_cleared(tmp_path: Path) -> None:
    host = tmp_path / "host"
    host.mkdir()
    keep = host / "somebody's.txt"
    keep.write_text("kept", encoding="utf-8")

    out = _run(tmp_path, host=host)

    assert "FAIL  commit-reads[older-seen]" in out, out
    assert "is not an empty directory" in out, out
    assert keep.read_text(encoding="utf-8") == "kept"
