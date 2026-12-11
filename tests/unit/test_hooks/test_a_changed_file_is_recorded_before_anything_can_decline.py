"""The changed-file list is a fact about the session, not a consequence of a POST.

AF-80 was filed as a race: with the reanalyze hook async, its append to the project's
changed-file list (``council-hooks place project-changed``) is no longer ordered against the Stop
hook (``council-hooks finish-analysis``). The premise is wrong twice over — the append is
SYNCHRONOUS (only the request is detached), and the race is the smallest of three losses. The
other two are deterministic:

    no token       the hook exits before the append, for as long as the token is missing.
                   Reachable from a broken ``config.json`` leaving ``api_token`` empty
                   (AF-357), which is hours, not milliseconds.
    dedup, 10 s    a file edited twice inside the window with a Stop in between: the second
                   edit never reaches the append, and the first was already consumed.

The Stop hook unions the list with ``git diff``, which does not see what was committed in the
same turn — so the fallback cannot cover either hole.

These tests drive the REAL hook — the hook program's ``reanalyze``, beside an isolated copy of the
package with its own ``config.json``, as an install lays them out: the live config and the live
tree are never touched, and the list and the dedup live under the test's private state root
(ADR-123), which no running session reads.

Against the order "append after the two exits", branch B writes no file at all and branch C only
the first path.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
import uuid
from pathlib import Path

import pytest

from tests.council_hooks_program import CRATE, program
from tests.unit.test_hooks.program_place import place
from tests.waiting import file_text, wait_until_blocking

REPO = Path(__file__).resolve().parents[3]
HOOKS = REPO / "scripts" / "hooks" / "ai-council-conventions"


def _seen_dir_name() -> str:
    """The directory of the shared project state where the reanalyze hook keeps its per-file dedup
    markers, as `council-hooks/src/hooks/reanalyze.rs` names it."""
    source = (CRATE / "src" / "hooks" / "reanalyze.rs").read_text(encoding="utf-8")
    found = re.search(r'let seen = projects\.join\("([^"]+)"\);', source)
    assert found, "council-hooks/src/hooks/reanalyze.rs no longer names its dedup directory where this test reads it"
    return found.group(1)


@pytest.fixture()
def stand(tmp_path: Path):
    """An isolated copy of the hooks, a config that resolves offline, and a project dir."""
    hooks = tmp_path / "ai-council-conventions"
    shutil.copytree(HOOKS, hooks)
    # The program reads the config beside it, `<hooks root>/ai-council-conventions/config.json`:
    # a copy, not a link — it finds that directory from its own resolved path.
    beside = tmp_path / "ai-council-bin" / "council-hooks"
    beside.parent.mkdir()
    shutil.copy2(program(), beside)

    project_id = str(uuid.uuid4())
    project_name = f"aicouncil-af80-{project_id[:8]}"
    project_dir = tmp_path / project_name
    (project_dir / "pkg").mkdir(parents=True)
    (project_dir / "pkg" / "mod.py").write_text("x = 1\n", encoding="utf-8")

    # No api_token: the hook reads the token from env, then from this file, and neither has one.
    # A dead port for api_url so nothing in the path can reach a live Council.
    (hooks / "config.json").write_text(
        json.dumps(
            {
                "api_url": "http://127.0.0.1:1",
                "timeout": 1,
                "connect_timeout": 1,
                "retries": 1,
                "retry_delay": 1,
                "projects": {project_name: project_id},
            },
        ),
        encoding="utf-8",
    )

    # Asked of the program rather than spelt here: a spelt copy of a path is what eight tests
    # carried when per-project state moved under the state root.
    session_file = place("project-changed", project_id)
    dedup_dir = place("project-state") / _seen_dir_name()

    def run(*, token: str | None, dedup_seconds: str | None = None, script: str = "reanalyze",
            extra: dict[str, str] | None = None) -> None:
        env = dict(os.environ)
        env.pop("AI_COUNCIL_API_TOKEN", None)
        env.pop("AI_COUNCIL_TOKEN", None)
        env.pop("AI_COUNCIL_PROJECT_NAME", None)
        env.pop("AI_COUNCIL_PROJECT_ID", None)
        if token is not None:
            env["AI_COUNCIL_API_TOKEN"] = token
        if dedup_seconds is not None:
            env["AI_COUNCIL_REANALYZE_DEDUP"] = dedup_seconds
        env.update(extra or {})
        env["CLAUDE_PROJECT_DIR"] = str(project_dir)
        env["HOME"] = str(tmp_path / "home")
        Path(env["HOME"]).mkdir(exist_ok=True)
        payload = json.dumps(
            {
                # Named as Claude Code names it: the program acts on the moment the event is.
                "hook_event_name": "Stop" if script == "finish-analysis" else "PostToolUse",
                "session_id": f"af80-{uuid.uuid4()}",
                "tool_name": "Edit",
                "tool_input": {"file_path": str(project_dir / "pkg" / "mod.py")},
            },
        )
        proc = subprocess.run(  # noqa: S603
            [str(beside), "--agent", "claude-code", script],
            input=payload,
            capture_output=True,
            text=True,
            env=env,
            timeout=30,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr

    def dedup_marker(rel: str) -> Path:
        # The stand edits one file, so the dedup directory holds that file's marker and nothing
        # else: it is read off the directory rather than keyed here, because a copy of the hook's
        # formula keeps agreeing with itself after the hook has moved on.
        assert rel == "pkg/mod.py", "the stand edits one file"
        markers = sorted(dedup_dir.iterdir()) if dedup_dir.is_dir() else []
        assert len(markers) <= 1, f"one edited file left {len(markers)} dedup markers: {markers}"
        return markers[0] if markers else dedup_dir / "no-marker-was-written"

    return run, session_file, project_id, dedup_marker


class TestTheListDoesNotDependOnDelivery:
    def test_a_file_is_recorded_when_there_is_no_token(self, stand) -> None:
        """Branch B: the deterministic hole, and the one AF-357 opens from a broken config."""
        run, session_file, _, _ = stand

        run(token=None)

        assert session_file.exists(), (
            "no token => the changed file was never recorded. The Stop hook then falls "
            "back to `git diff`, which does not see what was committed in the same turn."
        )
        assert "pkg/mod.py" in session_file.read_text(encoding="utf-8")

    def test_a_second_edit_inside_the_dedup_window_is_still_recorded(self, stand) -> None:
        """Branch C: the dedup governs the POST, and used to govern the list with it."""
        run, session_file, _, _ = stand

        run(token="t")
        first = session_file.read_text(encoding="utf-8")
        session_file.unlink()          # the Stop that consumes the list between the two edits
        run(token="t")

        assert "pkg/mod.py" in first
        assert session_file.exists(), (
            "the second edit landed inside the 10 s dedup window and was not recorded: "
            "the file's later state is invisible to the L4-L10 batch."
        )
        assert "pkg/mod.py" in session_file.read_text(encoding="utf-8")


class TestTheDedupWindowCanActuallyFire:
    """The 10-second per-file dedup fires: a second edit inside the window does not re-post.

    A dedup whose window check silently reads false lets every Write/Edit POST, and nothing
    says so. The observable here needs no log: the hook touches the file's marker only on the
    non-deduped path, so a marker whose mtime does NOT move is a dedup that fired. The control is
    the same call with the window set to zero, which must move it.
    """

    def test_a_second_edit_inside_the_window_does_not_re_post(self, stand) -> None:
        run, _session_file, _pid, dedup_marker = stand

        run(token="t")
        marker = dedup_marker("pkg/mod.py")
        assert marker.exists(), "the first call must leave a dedup marker"
        first = marker.stat().st_mtime_ns

        time.sleep(1.1)          # a full second, so a moved mtime is unambiguous
        run(token="t")

        assert marker.stat().st_mtime_ns == first, (
            "the marker moved => the hook did not dedup: the window check read false inside the "
            "window."
        )

    def test_the_control_moves_the_marker(self, stand) -> None:
        """Without this row the test above passes on a hook that never touches the marker."""
        run, _session_file, _pid, dedup_marker = stand

        run(token="t")
        marker = dedup_marker("pkg/mod.py")
        first = marker.stat().st_mtime_ns

        time.sleep(1.1)
        run(token="t", dedup_seconds="0")

        assert marker.stat().st_mtime_ns > first, (
            "with a zero window the hook must NOT dedup — if the marker still does not move, "
            "the observable is measuring nothing and the test above is decorative."
        )


class TestAHookTriggeredAnalysisCanBeSwitchedOff:
    """`AI_COUNCIL_REANALYZE_ENABLED=false` (or `reanalyze_enabled: false` in config.json) stops every
    analysis a hook would trigger: the per-file one on a write and the L4-L10 batch on Stop.

    What it is for: a benchmark run (ADR-178, stage 5) edits a fixture project on the stand, and a
    graph that grows with every run is a different stand for every run. The stand's own
    kill-switch (`AI_COUNCIL_AUTO_REANALYSIS_ENABLED`) ignores both roads since 2026-10-30, but it is
    the stand's, for every client at once; this one is one process's or one machine's.
    """

    def test_a_write_triggers_nothing(self, stand) -> None:
        run, session_file, project_id, dedup_marker = stand
        run(token="t", extra={"AI_COUNCIL_REANALYZE_ENABLED": "false"})
        assert not session_file.exists(), "the write was recorded for a batch that must not run"
        assert not dedup_marker("pkg/mod.py").exists(), "the hook reached the per-file request"
        run(token="t")
        assert session_file.exists() and dedup_marker("pkg/mod.py").exists(), (
            "control: with the switch at its default the same write is recorded and requested"
        )

    def test_stop_sends_no_batch(self, stand) -> None:
        run, session_file, _, _ = stand
        session_file.parent.mkdir(parents=True, exist_ok=True)
        session_file.write_text("pkg/mod.py\n", encoding="utf-8")
        # The Stop hook hands the turn to a detached copy and exits, so the list is consumed (or
        # kept) after the hook returns: a quiet window, then one reading.
        run(token="t", script="finish-analysis", extra={"AI_COUNCIL_REANALYZE_ENABLED": "false"})
        time.sleep(1.5)
        assert session_file.read_text(encoding="utf-8") == "pkg/mod.py\n", (
            "the Stop hook consumed the list — it went on to send the batch"
        )
        run(token="t", script="finish-analysis", extra={"AI_COUNCIL_BATCH_DEBOUNCE": "1"})
        wait_until_blocking(
            lambda: file_text(session_file) == "",
            "control: with the switch at its default the Stop hook consumes the list and sends",
        )
