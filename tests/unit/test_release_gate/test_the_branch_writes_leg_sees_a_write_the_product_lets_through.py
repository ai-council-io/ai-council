"""Smoke leg 16zze, driven offline: green on a product that keeps a write inside its writer's line, red
on each way the product can let one out, and red on the working product when the writer states the
entry's own line (the leg's own `SMOKE_BRANCH_WRITES_LINE`).

The leg is sourced for real and builds its two sibling branches with real git in a temporary
directory. Only the stand is a stand-in (`branch_writes_leg_stand.py`).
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
LEG = REPO / "scripts" / "internal" / "branch-writes-leg.sh"
STAND = Path(__file__).with_name("branch_writes_leg_stand.py")

REFUSED = "branch-writes[unseen-edit-refused]"
KEPT = "branch-writes[namesake-kept]"


def _run(tmp_path: Path, mode: str = "works", *, env: dict[str, str] | None = None, host: Path | None = None) -> str:
    """Source the real leg against the stand-in; return what it printed."""
    host = host if host is not None else tmp_path / "host"
    host.mkdir(exist_ok=True)
    state = tmp_path / "stand.json"
    state.write_text(json.dumps({"mode": mode, "repo": str(host), "entries": []}), encoding="utf-8")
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
        branch_writes_leg
        echo "TOTALS pass=$PASS fail=$FAIL warn=$WARN"
    """)
    environment = {k: v for k, v in os.environ.items() if not k.startswith("SMOKE_")}
    environment.update({
        "SMOKE_BRANCH_WRITES_HOST_PATH": str(host), "SMOKE_BRANCH_WRITES_REPO_PATH": "/projects/bw",
        "SMOKE_BRANCH_WRITES_POLL": "0", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
    })
    environment.update(env or {})
    proc = subprocess.run(
        ["bash", "-c", driver], cwd=str(REPO), env=environment,
        capture_output=True, text=True, timeout=120, check=False,
    )
    return proc.stdout + proc.stderr + f"\nexit={proc.returncode}"


def test_a_product_that_keeps_writes_in_their_line_passes_both(tmp_path: Path) -> None:
    """The control: without it, every red below could come from a leg that fails always."""
    out = _run(tmp_path)

    assert f"PASS  {REFUSED}" in out, out
    assert f"PASS  {KEPT}" in out, out
    assert "TOTALS pass=2 fail=0 warn=0" in out, out
    assert "OWNED p-bw smoke-branch-writes-" in out, "the project the leg makes is owned until it is gone"
    assert "exit=0" in out, out


def test_a_product_that_does_not_judge_an_edit_fails_the_refusal_marker(tmp_path: Path) -> None:
    """BR-1.2's check removed: the edit lands on the sibling's entry."""
    out = _run(tmp_path, "edit-unchecked")

    assert "FAIL  branch-writes[unseen-edit-refused]" in out, out
    assert "now reads 'Rewritten from smoke/write-x.'" in out, out
    assert f"PASS  {KEPT}" in out, "the neighbour stays green: red from it would read the same"
    assert "exit=0" in out, "a red marker must not end the gate"


def test_a_product_that_refuses_every_edit_fails_the_refusal_marker(tmp_path: Path) -> None:
    """A refusal proves the rule only beside an edit the same line is allowed to make."""
    out = _run(tmp_path, "refuses-everything")

    assert "FAIL  branch-writes[unseen-edit-refused]" in out, out
    assert "refuses edits, not edits out of sight" in out, out


def test_a_store_that_searches_the_whole_project_fails_the_namesake_marker(tmp_path: Path) -> None:
    """BR-1.3's narrowing removed: the store by title rewrites the sibling's entry."""
    out = _run(tmp_path, "title-unscoped")

    assert f"PASS  {REFUSED}" in out, out
    assert "FAIL  branch-writes[namesake-kept]" in out, out
    assert "rewrote the entry on smoke/write-y" in out, out


def test_a_store_that_does_not_name_what_it_left_alone_fails_the_namesake_marker(tmp_path: Path) -> None:
    out = _run(tmp_path, "unseen-unnamed")

    assert f"PASS  {REFUSED}" in out, out
    assert "FAIL  branch-writes[namesake-kept]" in out, out
    assert "does not name" in out, out


def test_a_sibling_that_sees_the_other_s_knowledge_judges_neither_marker(tmp_path: Path) -> None:
    """With the control read failing, a refusal and its absence mean nothing — the leg says so."""
    out = _run(tmp_path, "sibling-visible")

    assert "FAIL  branch-writes[unseen-edit-refused]" in out, out
    assert "a refused write then proves nothing" in out, out
    assert "FAIL  branch-writes[namesake-kept] — not judged" in out, out


def test_writing_from_the_entry_s_own_line_reddens_the_working_product(tmp_path: Path) -> None:
    """The leg's own knob: from the entry's own line a product that is right lets both writes through."""
    out = _run(tmp_path, env={"SMOKE_BRANCH_WRITES_LINE": "smoke/write-y"})

    assert "FAIL  branch-writes[unseen-edit-refused]" in out, out
    assert "FAIL  branch-writes[namesake-kept]" in out, out
    assert "exit=0" in out, out


@pytest.mark.parametrize(
    ("env", "said"),
    [
        ({"SMOKE_BRANCH_WRITES_LEG": "0"}, "SKIP  branch-writes leg (SMOKE_BRANCH_WRITES_LEG=0)"),
        ({"SMOKE_BRANCH_WRITES_HOST_PATH": ""}, "SMOKE_BRANCH_WRITES_HOST_PATH is unset"),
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

    assert "FAIL  branch-writes[unseen-edit-refused]" in out, out
    assert "is not an empty directory" in out, out
    assert keep.read_text(encoding="utf-8") == "kept"
