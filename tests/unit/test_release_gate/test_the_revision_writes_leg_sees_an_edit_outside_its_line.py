"""Smoke leg 16zzq, driven offline: green on a product that records an edit as a text on the writer's
line, red on each way it can be written somewhere else, and red on the working product when the branch
edit states the default branch's line (the leg's own `SMOKE_REVISION_WRITES_FROM`).

The leg is sourced for real and builds, advances and merges its history with real git in a temporary
directory. Only the stand is a stand-in (`revision_writes_leg_stand.py`).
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
LEG = REPO / "scripts" / "internal" / "revision-writes-leg.sh"
STAND = Path(__file__).with_name("revision_writes_leg_stand.py")

PRIOR = "revision-writes[cut-sees-prior-text]"
UNSEEN = "revision-writes[branch-edit-unseen]"
MERGED = "revision-writes[merged-seen]"
CONFLICT = "revision-writes[conflict-pair]"
VECTOR = "revision-writes[vector-unseen]"
MARKERS = (PRIOR, UNSEEN, MERGED, CONFLICT, VECTOR)


def _run(tmp_path: Path, mode: str = "works", *, env: dict[str, str] | None = None, host: Path | None = None) -> str:
    """Source the real leg against the stand-in; return what it printed."""
    host = host if host is not None else tmp_path / "host"
    host.mkdir(exist_ok=True)
    state = tmp_path / "stand.json"
    state.write_text(json.dumps({"mode": mode, "repo": str(host), "seq": 0, "journal": {}, "forks": {},
                                 "merged": {}, "raised": [], "entries": []}), encoding="utf-8")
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
        _rw_sweep() {{ smoke_curl -s -X POST http://stand/sweep >/dev/null; printf ''; }}
        revision_writes_leg
        echo "TOTALS pass=$PASS fail=$FAIL warn=$WARN"
    """)
    environment = {k: v for k, v in os.environ.items() if not k.startswith("SMOKE_")}
    environment.update({
        "SMOKE_REVISION_WRITES_HOST_PATH": str(host), "SMOKE_REVISION_WRITES_REPO_PATH": "/projects/rw",
        "SMOKE_REVISION_WRITES_POLL": "0", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
    })
    environment.update(env or {})
    proc = subprocess.run(
        ["bash", "-c", driver], cwd=str(REPO), env=environment,
        capture_output=True, text=True, timeout=120, check=False,
    )
    return proc.stdout + proc.stderr + f"\nexit={proc.returncode}"


def test_a_product_that_records_an_edit_on_its_line_passes_every_marker(tmp_path: Path) -> None:
    """The control: without it, every red below could come from a leg that fails always."""
    out = _run(tmp_path)

    for marker in MARKERS:
        assert f"PASS  {marker}" in out, out
    assert "TOTALS pass=5 fail=0 warn=0" in out, out
    assert "OWNED p-rw smoke-revision-writes-" in out, "the project the leg makes is owned until it is gone"
    assert "exit=0" in out, out


def test_the_history_the_leg_builds_is_the_one_it_describes(tmp_path: Path) -> None:
    """main holds A, B and a merge of each of two branches; smoke/cut is still where it was cut — real git."""
    _run(tmp_path)
    host = str(tmp_path / "host")

    def git(*args: str) -> str:
        return subprocess.run(["git", "-C", host, *args], check=True, capture_output=True, text=True).stdout.strip()

    assert git("rev-list", "--count", "main") == "6", "A, B, the two branch commits, the two merges and nothing else"
    for branch in ("smoke/topic", "smoke/other"):
        assert subprocess.run(["git", "-C", host, "merge-base", "--is-ancestor", branch, "main"],
                              check=False).returncode == 0, f"{branch} is merged into main"
    assert git("merge-base", "smoke/cut", "main") != git("rev-parse", "main"), "smoke/cut never moved"
    assert git("rev-parse", "--abbrev-ref", "HEAD") == "main", "the clone's default branch stays main"


def test_an_edit_written_onto_the_head_fails_the_branch_marker(tmp_path: Path) -> None:
    """The line the writer stands on is not judged: the edit lands on the entry's own line."""
    out = _run(tmp_path, "edit-in-place")

    assert "FAIL  revision-writes[branch-edit-unseen]" in out, out
    assert f"PASS  {PRIOR}" in out, "the neighbour stays green: red from it would read the same"
    # The vector marker fails with it, and for the same reason seen from the index: the edit left no text of
    # its own line, so the branch's own search is handed nothing (its control, not its leak half).
    assert "FAIL  revision-writes[vector-unseen]" in out, out
    assert "exit=0" in out, "a red marker must not end the gate"


def test_an_edit_of_the_head_that_keeps_no_earlier_text_fails_the_prior_marker(tmp_path: Path) -> None:
    """A line cut under A reads nothing of the text A held, because the edit left no revision."""
    out = _run(tmp_path, "no-prior-text")

    assert "FAIL  revision-writes[cut-sees-prior-text]" in out, out
    assert "not the text the entry held at A" in out, out
    for marker in (UNSEEN, MERGED):
        assert f"PASS  {marker}" in out, out


def test_a_merge_that_never_reaches_the_default_line_fails_the_merge_marker(tmp_path: Path) -> None:
    """The merge is not read: main keeps its own text after the branch is merged into it."""
    out = _run(tmp_path, "merge-unread")

    assert "FAIL  revision-writes[merged-seen]" in out, out
    assert "not the merged branch's text" in out, out
    for marker in (PRIOR, UNSEEN):
        assert f"PASS  {marker}" in out, out


def test_two_branches_texts_read_without_a_rival_fail_the_conflict_marker(tmp_path: Path) -> None:
    """The reader is given one text and told nothing of the other: the conflict is silent on the line."""
    out = _run(tmp_path, "no-conflict")

    assert "FAIL  revision-writes[conflict-pair]" in out, out
    assert "is told its rival is 'nothing'" in out, out
    for marker in (PRIOR, UNSEEN, MERGED):
        assert f"PASS  {marker}" in out, out


def test_a_conflict_the_sweep_never_raises_a_review_about_fails_the_conflict_marker(tmp_path: Path) -> None:
    """The rival is named to the reader, and the queue is never asked: two edits reach main unreviewed."""
    out = _run(tmp_path, "pair-not-raised")

    assert "FAIL  revision-writes[conflict-pair]" in out, out
    assert "no review request for reason revision_conflict was raised" in out, out
    for marker in (PRIOR, UNSEEN, MERGED):
        assert f"PASS  {marker}" in out, out


def test_a_vector_search_that_hands_another_line_s_text_fails_the_vector_marker(tmp_path: Path) -> None:
    """The index answers a point per text and nobody asks which text the reader gets: the branch's body
    reaches a line that does not see it, by its body and its rank."""
    out = _run(tmp_path, "vector-leaks")

    assert "FAIL  revision-writes[vector-unseen]" in out, out
    assert "handed it to a reader on smoke/cut" in out, out
    for marker in (PRIOR, UNSEEN, MERGED, CONFLICT):
        assert f"PASS  {marker}" in out, out
    assert "exit=0" in out, out


def test_a_branch_edit_written_from_the_default_line_reddens_the_working_product(tmp_path: Path) -> None:
    """The leg's own knob: from main's own line a product that is right puts the edit on main."""
    out = _run(tmp_path, env={"SMOKE_REVISION_WRITES_FROM": "main"})

    assert f"PASS  {PRIOR}" in out, out
    assert "FAIL  revision-writes[branch-edit-unseen]" in out, out
    assert "exit=0" in out, out


@pytest.mark.parametrize(
    ("env", "said"),
    [
        ({"SMOKE_REVISION_WRITES_LEG": "0"}, "SKIP  revision-writes leg (SMOKE_REVISION_WRITES_LEG=0)"),
        ({"SMOKE_REVISION_WRITES_HOST_PATH": ""}, "SMOKE_REVISION_WRITES_HOST_PATH is unset"),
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

    assert "FAIL  revision-writes[cut-sees-prior-text]" in out, out
    assert "is not an empty directory" in out, out
    assert keep.read_text(encoding="utf-8") == "kept"
