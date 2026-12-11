"""The fake `claude` leaves a file behind only where the real CLI would write without asking.

A workspace task's worker runs the CLI in `bypassPermissions` (the runner's dev mode); the live
mentor and the AI Chat bridge run it in `default`, where a write asks first. A gate that reads a
task's diff needs the fake to change the stand the way a worker does — and nowhere else: a mentor
or a chat that wrote too would put the file in the diff whether or not the worker ever ran, and a
chat would write into the project the bridge keeps as its working directory.

Each case runs the real fake as the runner does — the `claude` shim, stream-json on its stdin.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

FAKE_CLAUDE = Path(__file__).resolve().parents[3] / "scripts" / "internal" / "fake-claude" / "claude"
WRITTEN = "OPEN_TREE_TASK.md"


def _turn(cwd: Path, mode: str, *, writes: str | None, transcript: Path) -> subprocess.CompletedProcess[str]:
    env = {key: value for key, value in os.environ.items() if not key.startswith("FAKE_CLAUDE_")}
    env["FAKE_CLAUDE_TRANSCRIPT"] = str(transcript)
    env["FAKE_CLAUDE_ONESHOT"] = "1"
    if writes is not None:
        env["FAKE_CLAUDE_WRITES"] = writes
    message = {"type": "user", "message": {"role": "user", "content": "open tree task mark-1"}}
    argv = [str(FAKE_CLAUDE), "-p", "--output-format", "stream-json", "--permission-mode", mode]
    return subprocess.run(
        argv,
        cwd=cwd,
        env=env,
        input=json.dumps(message) + "\n",
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )


def _recorded(transcript: Path) -> list[dict[str, object]]:
    return [json.loads(line) for line in transcript.read_text().splitlines() if line.strip()]


@pytest.mark.parametrize("mode", ["bypassPermissions", "acceptEdits"])
def test_a_worker_s_turn_writes_the_message_into_its_working_directory(tmp_path: Path, mode: str) -> None:
    transcript = tmp_path / "transcript.jsonl"

    done = _turn(tmp_path, mode, writes=WRITTEN, transcript=transcript)

    assert done.returncode == 0, done.stderr
    assert '"type": "result"' in done.stdout, "control: the turn ended as a turn"
    assert (tmp_path / WRITTEN).read_text() == "open tree task mark-1\n"
    assert {"kind": "wrote", "path": str(tmp_path / WRITTEN)} in _recorded(transcript)


def test_a_turn_in_a_mode_that_asks_before_writing_writes_nothing(tmp_path: Path) -> None:
    transcript = tmp_path / "transcript.jsonl"

    done = _turn(tmp_path, "default", writes=WRITTEN, transcript=transcript)

    assert done.returncode == 0, done.stderr
    assert not (tmp_path / WRITTEN).exists(), "a mentor or a chat would put the file in the task's diff"
    kinds = [entry["kind"] for entry in _recorded(transcript)]
    assert "user_message" in kinds, "control: the message reached the fake"
    assert "wrote" not in kinds


def test_without_the_knob_a_worker_s_turn_writes_nothing(tmp_path: Path) -> None:
    transcript = tmp_path / "transcript.jsonl"

    done = _turn(tmp_path, "bypassPermissions", writes=None, transcript=transcript)

    assert done.returncode == 0, done.stderr
    assert list(tmp_path.iterdir()) == [transcript], "every other test that runs the fake would get a file"


def test_a_path_that_leaves_the_working_directory_is_refused(tmp_path: Path) -> None:
    stand = tmp_path / "stand"
    stand.mkdir()
    transcript = tmp_path / "transcript.jsonl"

    done = _turn(stand, "bypassPermissions", writes="../escaped.md", transcript=transcript)

    assert done.returncode != 0
    assert "FAKE_CLAUDE_WRITES" in done.stderr
    assert not (tmp_path / "escaped.md").exists()
