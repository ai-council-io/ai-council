"""Tests for the ``exec`` handler (T4.5, ADR-025).

Coverage layers:

* **Validation** — empty fields, bad task_id chars, command not on
  whitelist, parser errors. No subprocess spawn.
* **Real-subprocess happy paths** — ``git status`` against a tmp git
  repo, multi-line ``git log`` to verify line-by-line streaming.
* **Mocked subprocess** — timeout-fired SIGTERM path uses an injected
  fake Process so the test doesn't have to wait real seconds.
* **Stream framing** — assert ExecLogLine frames carry the request_id,
  the matching LogStream enum, and the trailing newline stripped.
"""
from __future__ import annotations

import asyncio
import os
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest
from ai_council_proto.ai_council.agent.v1 import (
    AgentMessage,
    ExecRequest,
    LogStream,
)
from council_agent.handlers.exec import ExecOutcome, exec_command

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _run_git(cwd: Path, *args: str) -> None:
    """Synchronous git helper for fixture setup."""
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "t@example.test",
        "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "t@example.test",
        "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null",
    }
    result = subprocess.run(
        ["git", *args], cwd=str(cwd), capture_output=True, text=True,
        check=False, env=env,
    )
    assert result.returncode == 0, (
        f"git {args} failed: {result.stdout!r} {result.stderr!r}"
    )


@pytest.fixture
def task_repo(tmp_path: Path) -> Iterator[tuple[Path, Path]]:
    """Build a work_dir + task-X dir that is itself a tiny git repo.

    Returns ``(work_dir, task_dir)``. The handler builds task_dir as
    ``<work_dir>/task-<task_id>`` so the fixture matches the convention
    with ``task_id="abc"`` (yielding ``task-abc``).
    """
    work_dir = tmp_path / "work"
    task_dir = work_dir / "task-abc"
    task_dir.mkdir(parents=True)
    _run_git(task_dir, "init", "--initial-branch=main")
    (task_dir / "README.md").write_text("hello\n")
    _run_git(task_dir, "add", "README.md")
    _run_git(task_dir, "commit", "-m", "first")
    (task_dir / "extra.txt").write_text("two\n")
    _run_git(task_dir, "add", "extra.txt")
    _run_git(task_dir, "commit", "-m", "second")
    yield work_dir, task_dir


class _SendCapture:
    def __init__(self) -> None:
        self.sent: list[AgentMessage] = []

    async def __call__(self, msg: AgentMessage) -> None:
        self.sent.append(msg)


# ---------------------------------------------------------------------------
# Validation — these short-circuit before subprocess spawn
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestValidation:
    async def test_empty_task_id_rejected(self, tmp_path: Path) -> None:
        send = _SendCapture()
        out = await exec_command(
            ExecRequest(command="git status"),
            work_dir=tmp_path, send=send, request_id="r1",
        )
        assert isinstance(out, ExecOutcome)
        assert "task_id" in out.error
        assert send.sent == []  # nothing streamed pre-spawn

    async def test_disallowed_task_id_rejected(self, tmp_path: Path) -> None:
        send = _SendCapture()
        out = await exec_command(
            ExecRequest(task_id="../etc", command="git status"),
            work_dir=tmp_path, send=send, request_id="r1",
        )
        assert "disallowed" in out.error.lower()
        assert send.sent == []

    async def test_empty_command_rejected(self, tmp_path: Path) -> None:
        send = _SendCapture()
        out = await exec_command(
            ExecRequest(task_id="abc", command="   "),
            work_dir=tmp_path, send=send, request_id="r1",
        )
        assert "command is required" in out.error
        assert send.sent == []

    async def test_command_not_whitelisted_rejected(
        self, tmp_path: Path,
    ) -> None:
        send = _SendCapture()
        out = await exec_command(
            ExecRequest(task_id="abc", command="rm -rf /"),
            work_dir=tmp_path, send=send, request_id="r1",
        )
        assert "not allowed" in out.error.lower()
        assert send.sent == []

    async def test_unparseable_command_rejected(
        self, tmp_path: Path,
    ) -> None:
        send = _SendCapture()
        # Unbalanced quote → shlex.split raises.
        out = await exec_command(
            ExecRequest(
                task_id="abc",
                command='git status "unbalanced',
            ),
            work_dir=tmp_path, send=send, request_id="r1",
        )
        assert "failed to parse" in out.error
        assert send.sent == []

    async def test_missing_task_dir_rejected(
        self, tmp_path: Path,
    ) -> None:
        send = _SendCapture()
        out = await exec_command(
            ExecRequest(task_id="abc", command="git status"),
            work_dir=tmp_path, send=send, request_id="r1",
        )
        assert "task directory does not exist" in out.error
        assert send.sent == []

    async def test_extra_whitelist_param_extends_allowed_set(
        self, tmp_path: Path, task_repo: tuple[Path, Path],
    ) -> None:
        # ``echo`` is not in the default whitelist; passing it via
        # extra_whitelist allows the call to proceed (and succeed).
        work_dir, _task_dir = task_repo
        send = _SendCapture()
        out = await exec_command(
            ExecRequest(task_id="abc", command="echo hi"),
            work_dir=work_dir, send=send, request_id="r1",
            extra_whitelist=[r"^echo\s+\S.*$"],
        )
        assert out.error == ""
        assert out.response.exit_code == 0


# ---------------------------------------------------------------------------
# Happy path — real subprocess
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestRealSubprocess:
    async def test_git_status_streams_lines(
        self, task_repo: tuple[Path, Path],
    ) -> None:
        work_dir, _task_dir = task_repo
        send = _SendCapture()
        out = await exec_command(
            ExecRequest(task_id="abc", command="git status --short"),
            work_dir=work_dir, send=send, request_id="req-status",
        )
        assert out.error == ""
        assert out.response.exit_code == 0
        assert out.response.signalled is False
        assert out.response.duration_nanos > 0

        # ``git status --short`` on a clean repo emits no lines, so the
        # only frames we get back are the terminal RpcResponse — emitted
        # by the dispatcher, not the handler. Handler streams only logs.
        # An empty exec is therefore a valid happy path.
        log_frames = [m for m in send.sent if m.exec_log is not None]
        # No assertion on count — just that any frames are well-shaped.
        for frame in log_frames:
            assert frame.exec_log is not None
            assert frame.exec_log.request_id == "req-status"

    async def test_git_log_streams_multiple_lines(
        self, task_repo: tuple[Path, Path],
    ) -> None:
        work_dir, _task_dir = task_repo
        send = _SendCapture()
        out = await exec_command(
            ExecRequest(
                task_id="abc",
                command="git log --oneline --no-decorate",
            ),
            work_dir=work_dir, send=send, request_id="req-log",
        )
        assert out.error == ""
        assert out.response.exit_code == 0

        stdout_frames = [
            m.exec_log for m in send.sent
            if m.exec_log is not None
            and m.exec_log.stream == LogStream.STDOUT
        ]
        # Two commits in fixture → two oneline entries.
        assert len(stdout_frames) == 2
        for frame in stdout_frames:
            assert frame is not None
            assert frame.request_id == "req-log"
            # Trailing newline stripped.
            assert not frame.line.endswith("\n")
            assert frame.at_unix_nanos > 0

    async def test_nonzero_exit_reports_exit_code(
        self, task_repo: tuple[Path, Path],
    ) -> None:
        work_dir, _task_dir = task_repo
        send = _SendCapture()
        out = await exec_command(
            ExecRequest(
                task_id="abc",
                command="git rev-parse no-such-ref",
            ),
            work_dir=work_dir, send=send, request_id="req-bad-ref",
        )
        assert out.error == ""  # subprocess ran, just exited non-zero
        assert out.response.exit_code != 0
        assert out.response.signalled is False
        # stderr emits a fatal: line
        stderr_frames = [
            m.exec_log for m in send.sent
            if m.exec_log is not None
            and m.exec_log.stream == LogStream.STDERR
        ]
        assert len(stderr_frames) >= 1


# ---------------------------------------------------------------------------
# Timeout / signal path — mocked subprocess to avoid real-time waits
# ---------------------------------------------------------------------------


class _FakeStreamReader:
    """Minimal ``asyncio.StreamReader``-like object emitting fixed lines."""

    def __init__(self, lines: list[bytes]) -> None:
        self._lines = list(lines)

    async def readline(self) -> bytes:
        if not self._lines:
            return b""
        return self._lines.pop(0)

    async def read(self, n: int) -> bytes:
        # Defensive — shouldn't be called on the happy fake path.
        _ = n
        return b""


class _FakeProcess:
    """Mimics ``asyncio.subprocess.Process`` enough for the handler."""

    def __init__(
        self, *, stdout_lines: list[bytes], stderr_lines: list[bytes],
        wait_seconds: float, exit_code: int = 0,
        pid: int = 99999,
    ) -> None:
        self.stdout = _FakeStreamReader(stdout_lines)
        self.stderr = _FakeStreamReader(stderr_lines)
        self.pid = pid
        self.returncode: int | None = None
        self._wait_seconds = wait_seconds
        self._exit_code = exit_code
        self._terminated = asyncio.Event()

    async def wait(self) -> int:
        # If terminated externally (handler called killpg), exit fast
        # with the stub-set code.
        try:
            await asyncio.wait_for(
                self._terminated.wait(), timeout=self._wait_seconds,
            )
            self.returncode = self._exit_code
            return self._exit_code
        except TimeoutError:
            self.returncode = self._exit_code
            return self._exit_code


@pytest.mark.asyncio
class TestTimeoutPath:
    async def test_timeout_terminates_process_group_and_marks_signalled(
        self, task_repo: tuple[Path, Path],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        work_dir, _task_dir = task_repo

        # A fake process whose wait() blocks for "10 seconds" of virtual
        # time — longer than the request's 1-second timeout, so the
        # handler will trip the asyncio.wait_for timeout and signal it.
        fake_proc = _FakeProcess(
            stdout_lines=[b"hello\n"],
            stderr_lines=[],
            wait_seconds=10.0,
            exit_code=-15,  # subprocess vocab: SIGTERM
        )

        async def _fake_create(*args, **kwargs):  # noqa: ANN002, ANN003, ANN202
            _ = args, kwargs
            return fake_proc

        killpg_calls: list[tuple[int, int]] = []

        def _fake_killpg(pid: int, sig: int) -> None:
            killpg_calls.append((pid, sig))
            # Unblock the fake wait so the handler proceeds to the
            # finalisation path quickly.
            fake_proc._terminated.set()  # noqa: SLF001 — test fake

        monkeypatch.setattr(
            "council_agent.handlers.exec.asyncio.create_subprocess_exec",
            _fake_create,
        )
        monkeypatch.setattr(
            "council_agent.handlers.exec.os.killpg", _fake_killpg,
        )

        send = _SendCapture()
        out = await exec_command(
            ExecRequest(
                task_id="abc",
                command="git status --long",
                timeout_seconds=1,
            ),
            work_dir=work_dir, send=send, request_id="req-timeout",
        )

        assert out.response.signalled is True
        # Subprocess returned -15 (SIGTERM) → handler reports 128+15.
        assert out.response.exit_code == 143
        assert out.response.duration_nanos > 0
        # Handler called killpg with SIGTERM at minimum.
        assert killpg_calls, "expected killpg to be invoked"
        first_pid, first_sig = killpg_calls[0]
        assert first_pid == fake_proc.pid
        # signal numbers vary by platform but SIGTERM is universally 15.
        import signal as _sig
        assert first_sig == _sig.SIGTERM


# ---------------------------------------------------------------------------
# Stream framing details
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestStreamFraming:
    async def test_log_lines_strip_trailing_newline_and_carry_request_id(
        self, task_repo: tuple[Path, Path],
    ) -> None:
        work_dir, _task_dir = task_repo
        send = _SendCapture()
        await exec_command(
            ExecRequest(
                task_id="abc",
                command="git log --oneline --no-decorate",
            ),
            work_dir=work_dir, send=send, request_id="req-X",
        )
        # Pull only ExecLogLine frames.
        frames = [m.exec_log for m in send.sent if m.exec_log is not None]
        assert frames
        for frame in frames:
            assert frame is not None
            assert frame.request_id == "req-X"
            assert "\n" not in frame.line
            assert "\r" not in frame.line
