"""A running gate is not cut short, or changed, by an edit saved to its own file.

WHAT THIS DOES NOT COVER. The release build runs this gate and then builds for about an
hour, and it is NOT in the population below, which is the gate's own processes only:
`run-tests.sh` and every script it runs with `bash`. That is a decision, not an oversight
(ADR-119 p.2, the owner's, 2026-09-21): a release is cut by a person on a tree nobody is
editing, so starting one in the middle of work is excluded by the process rather than by a
wrapper. Files the gate SOURCES are not in the population either, and need not be: `source`
reads a file whole before running any of it, so an edit to a leg lands on the next run or
not at all.

bash reads a script FILE lazily: it parses one command, runs it, and only then reads the
next one, from the byte offset where the previous one ended. Save the file mid-run (in
place, as an editor or an agent's edit tool does) and bash resumes at the old offset in the
NEW text — a torn line, a syntax error, or code that did not exist when the run started.
Measured 2026-09-21: an edit of `e2e-smoke.sh` saved while a peer's gate was running killed
that run at line 1822 of 2 269 with a syntax error. Several sessions edit these files every
day, and a gate run takes 35-40 minutes.

The remedy is a shape, not a rule about when to edit: the whole body is ONE compound command
(`{ … }`) closed on the same line as `exit`. bash parses a compound command completely before
running any of it, and the `exit` on the closing line stops it from reading past the end.

The property is measured, not matched: bash's own read offset on the script file
(`/proc/<pid>/fdinfo/<fd>`), taken at the script's FIRST command, must already be the end of
the file. The control scripts show the instrument answering both ways.
"""

from __future__ import annotations

import os
import re
import subprocess
import textwrap
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
ENTRY = REPO / "scripts" / "run-tests.sh"

# Sourced into the probed bash before it reads the script (BASH_ENV). Every gate script's
# first command is `set -euo pipefail`; a FUNCTION named `set` runs in its place, records how
# far bash has parsed the script's file, and ends the run, so nothing the script would do is
# ever done. The fd is found by what it points at rather than assumed to be 255.
#
# Why a function and not a DEBUG trap, which was the first version: bash reads a script in
# 8 KB chunks and seeks the descriptor back to where its parser stopped only when it forks
# (`make_child` syncs the buffer). Inside a trap the buffer is detached and the seek never
# happens, so the offset read there is where the last CHUNK ended — a 74-byte script without
# a group read as fully consumed, and the check was blind to every script under 8 KB. A fork
# from an ordinary function does sync, and the offset is then exact.
_PROBE = textwrap.dedent(
    """\
    set() {
      local fd pos=""
      for fd in /proc/$$/fd/*; do
        if [ "$(readlink "$fd")" = "$GATE_PROBE_SCRIPT" ]; then
          pos=$(awk '$1 == "pos:" {print $2}' "/proc/$$/fdinfo/${fd##*/}")
          break
        fi
      done
      printf '%s\\n' "$pos" > "$GATE_PROBE_OUT"
      exit 0
    }
    """
)

# How the gate starts a child script: the two spellings in use. A child started any other
# way is missing from the population, and only a missing e2e-smoke.sh fails the
# known-member test below — the blind spot is a new spelling, not a new child.
_CHILD = re.compile(r'\bbash\s+"(?:\$\(dirname "\$0"\)|\$SCRIPT_DIR)/([^"]+\.sh)"')


def _gate_scripts() -> list[Path]:
    """`run-tests.sh` and every script it runs with `bash`, followed transitively."""
    found: list[Path] = []
    queue = [ENTRY]
    while queue:
        script = queue.pop()
        if script in found:
            continue
        found.append(script)
        queue.extend((script.parent / rel).resolve() for rel in _CHILD.findall(script.read_text()))
    return found


def _unread_at_first_command(script: Path, tmp_path: Path) -> bytes:
    """What bash had NOT yet read of ``script`` when the script's first command ran."""
    probe = tmp_path / "probe.bash"
    probe.write_text(_PROBE)
    out = tmp_path / "offset"
    env = {
        **os.environ,
        "BASH_ENV": str(probe),
        "GATE_PROBE_SCRIPT": str(script.resolve()),
        "GATE_PROBE_OUT": str(out),
    }
    subprocess.run(  # noqa: S603
        ["bash", str(script)],  # noqa: S607
        env=env, cwd=tmp_path, capture_output=True, timeout=60, check=False,
    )
    offset = out.read_text().strip() if out.exists() else ""
    assert offset, (
        f"the probe never recorded an offset for {script}: either its first command is not "
        "`set`, which the probe stands in for, or no descriptor was open on it"
    )
    return script.read_bytes()[int(offset):]


_UNGROUPED = "#!/usr/bin/env bash\nset -euo pipefail\necho started\nsleep 1.5\necho planned\n"
_GROUPED = "#!/usr/bin/env bash\n{\nset -euo pipefail\necho started\nsleep 1.5\necho planned\n}; exit\n"


def test_the_gate_population_is_found() -> None:
    """A derivation that stopped at the entry point would make every check below vacuous."""
    names = [p.relative_to(REPO).as_posix() for p in _gate_scripts()]
    assert "scripts/run-tests.sh" in names
    assert "scripts/internal/e2e-smoke.sh" in names, names


@pytest.mark.parametrize("script", _gate_scripts(), ids=lambda p: p.relative_to(REPO).as_posix())
def test_bash_has_read_the_whole_gate_before_running_any_of_it(script: Path, tmp_path: Path) -> None:
    unread = _unread_at_first_command(script, tmp_path)
    assert unread.strip() == b"", (
        f"{script.relative_to(REPO)}: bash starts running this file with "
        f"{len(unread)} bytes still unread, so an edit saved during a run is executed "
        "from a stale offset. Put the whole body in ONE `{ … }` group, closed on the "
        "same line as `exit` (`}; exit`) — see this module's docstring."
    )


def test_the_instrument_sees_a_script_bash_reads_as_it_goes(tmp_path: Path) -> None:
    """Control, the answer that must come back non-empty."""
    script = tmp_path / "ungrouped.sh"
    script.write_text(_UNGROUPED)
    assert _unread_at_first_command(script, tmp_path).startswith(b"echo started")


def test_the_instrument_sees_a_script_bash_read_whole(tmp_path: Path) -> None:
    """Control, the answer that must come back empty."""
    script = tmp_path / "grouped.sh"
    script.write_text(_GROUPED)
    assert _unread_at_first_command(script, tmp_path).strip() == b""


def _run_while_its_file_is_edited(tmp_path: Path, text: str) -> str:
    """Start ``text`` as a script, and while it sleeps, overwrite the file IN PLACE."""
    script = tmp_path / "gate.sh"
    script.write_text(text)
    proc = subprocess.Popen(  # noqa: S603
        ["bash", str(script)],  # noqa: S607
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
    )
    assert proc.stdout is not None
    first = proc.stdout.readline()
    # Same inode, same length: only the last line changes, so the offset bash resumes from
    # lands exactly on it. That is the benign-looking case — no syntax error, just code
    # that did not exist when the run started.
    with script.open("r+") as fh:
        fh.write(text.replace("echo planned", "echo EDITED!"))
        fh.truncate()
    rest, _ = proc.communicate(timeout=30)
    return first + rest


def test_an_edit_mid_run_changes_what_an_ungrouped_script_does(tmp_path: Path) -> None:
    """The failure itself, not a proxy for it."""
    assert _run_while_its_file_is_edited(tmp_path, _UNGROUPED).split() == ["started", "EDITED!"]


def test_an_edit_mid_run_does_not_reach_a_grouped_script(tmp_path: Path) -> None:
    assert _run_while_its_file_is_edited(tmp_path, _GROUPED).split() == ["started", "planned"]
