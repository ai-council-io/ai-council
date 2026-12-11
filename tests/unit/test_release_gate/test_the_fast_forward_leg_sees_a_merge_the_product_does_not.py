"""Smoke leg 16zl, driven offline: green on a product that records a fast-forward on its witness, red
on each way the product can fail the promise, and red on the working product when the witness is
withheld (the leg's own `SMOKE_FAST_FORWARD_SEEN_AHEAD=0`).

The leg is sourced for real and builds its history with real git in a temporary directory. Only the
stand is a stand-in (`fast_forward_leg_stand.py`), and it judges every branch pass with the
orchestrator's own `branch_witness` functions over that same repository — so a red here is the leg
reading a product verdict, not the stand disagreeing with the product about the rule.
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
LEG = REPO / "scripts" / "internal" / "fast-forward-leg.sh"
STAND = Path(__file__).with_name("fast_forward_leg_stand.py")

AHEAD = "fast-forward[knowledge-reaches-the-default]"
UNPROVEN = "fast-forward[unproven-is-named]"


def _run(tmp_path: Path, mode: str = "works", *, env: dict[str, str] | None = None, host: Path | None = None) -> str:
    """Source the real leg against the stand-in; return what it printed."""
    host = host if host is not None else tmp_path / "host"
    host.mkdir(exist_ok=True)
    state = tmp_path / "stand.json"
    state.write_text(json.dumps({
        "mode": mode, "repo": str(host), "passes": 0, "entries": [], "witness": {}, "merged": [], "unproven": [],
    }), encoding="utf-8")
    driver = textwrap.dedent(f"""\
        set -euo pipefail
        PASS=0; FAIL=0; WARN=0; ERRORS=""; WARNINGS=""; BASE=http://stand
        c() {{ shift; echo "$*"; }}
        warn() {{ echo "WARN  $1 — $2"; WARN=$((WARN + 1)); }}
        smoke_curl() {{
          local args=()
          while [ $# -gt 0 ]; do
            case "$1" in -s) ;; -w) shift ;; *) args+=("$1") ;; esac
            shift
          done
          "{sys.executable}" "{STAND}" "{state}" "${{args[@]}}"
        }}
        source {LEG}
        smoke_own_project() {{ echo "OWNED $1 $2"; }}
        fast_forward_leg
        echo "TOTALS pass=$PASS fail=$FAIL warn=$WARN"
    """)
    environment = {k: v for k, v in os.environ.items() if not k.startswith("SMOKE_")}
    environment.update({
        "SMOKE_FAST_FORWARD_HOST_PATH": str(host), "SMOKE_FAST_FORWARD_REPO_PATH": "/projects/ff",
        "SMOKE_FAST_FORWARD_POLL": "0", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
    })
    environment.update(env or {})
    proc = subprocess.run(
        ["bash", "-c", driver], cwd=str(REPO), env=environment,
        capture_output=True, text=True, timeout=120, check=False,
    )
    return proc.stdout + proc.stderr + f"\nexit={proc.returncode}"


def test_a_product_that_records_the_fast_forward_passes_both(tmp_path: Path) -> None:
    """The control: without it, every red below could come from a leg that fails always."""
    out = _run(tmp_path)

    assert f"PASS  {AHEAD}" in out, out
    assert f"PASS  {UNPROVEN}" in out, out
    assert "TOTALS pass=2 fail=0 warn=0" in out, out
    assert "OWNED p-ff smoke-fast-forward-" in out, "the project the leg makes is owned until it is gone"
    assert "exit=0" in out, out


def test_a_product_that_never_records_the_merge_fails_the_knowledge_marker(tmp_path: Path) -> None:
    """The defect of 2026-10-28: the witness is there, the merge is not."""
    out = _run(tmp_path, "no-fast-forward")

    assert "FAIL  fast-forward[knowledge-reaches-the-default]" in out, out
    assert "the merge was not recorded" in out, out
    assert f"PASS  {UNPROVEN}" in out, "the neighbour stays green: red from it would read the same"
    assert "exit=0" in out, "a red marker must not end the gate"


def test_a_product_that_shows_the_knowledge_before_the_merge_fails_the_control(tmp_path: Path) -> None:
    """A read that finds the entry after the fast-forward proves nothing when it found it before too."""
    out = _run(tmp_path, "seen-ahead-is-visible")

    assert "FAIL  fast-forward[knowledge-reaches-the-default]" in out, out
    assert "BEFORE the fast-forward" in out, out
    assert f"PASS  {UNPROVEN}" in out, out


def test_a_product_that_merges_descent_fails_the_unproven_marker(tmp_path: Path) -> None:
    """D12 dropped: a branch never seen ahead is published to the default — the worst direction."""
    out = _run(tmp_path, "descent-is-merge")

    assert f"PASS  {AHEAD}" in out, out
    assert "FAIL  fast-forward[unproven-is-named]" in out, out


def test_a_product_that_does_not_name_the_unproven_branch_fails_the_unproven_marker(tmp_path: Path) -> None:
    out = _run(tmp_path, "unproven-unnamed")

    assert f"PASS  {AHEAD}" in out, out
    assert "FAIL  fast-forward[unproven-is-named]" in out, out


def test_a_first_pass_that_cannot_read_a_project_nobody_analysed_is_named(tmp_path: Path) -> None:
    """The leg's project is never analysed, so its first pass is the one that must prepare the project
    root (defect 973083ff). A product that does not answers "no directory" — the red must say that,
    under the first pass, not that a merge was missed."""
    out = _run(tmp_path, "root-unprepared")

    assert "FAIL  fast-forward[knowledge-reaches-the-default] — the first branch pass" in out, out
    assert "no directory at /clones/p-ff/ff" in out, out
    assert "fast-forward[unproven-is-named]" not in out, "nothing was asked after the first pass"


def test_withholding_the_sighting_reddens_the_working_product(tmp_path: Path) -> None:
    """The leg's own knob: the line pushed together with the fast-forward has no witness, so a product
    that is right must NOT merge it — the red the live gate shows when the knob is set."""
    out = _run(tmp_path, env={"SMOKE_FAST_FORWARD_SEEN_AHEAD": "0"})

    assert "FAIL  fast-forward[knowledge-reaches-the-default]" in out, out
    assert "the merge was not recorded" in out, out
    assert "exit=0" in out, out


@pytest.mark.parametrize(
    ("env", "said"),
    [
        ({"SMOKE_FAST_FORWARD_LEG": "0"}, "SKIP  fast-forward leg (SMOKE_FAST_FORWARD_LEG=0)"),
        ({"SMOKE_FAST_FORWARD_HOST_PATH": ""}, "SMOKE_FAST_FORWARD_HOST_PATH is unset"),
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

    assert "FAIL  fast-forward[knowledge-reaches-the-default]" in out, out
    assert "is not an empty directory" in out, out
    assert keep.read_text(encoding="utf-8") == "kept"
