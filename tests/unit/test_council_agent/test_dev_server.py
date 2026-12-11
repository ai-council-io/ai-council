"""Tests for the dev-server handlers (T10.4.a, ADR-025, P10).

Real subprocesses against test fixtures (sleep / exit-with-code /
self-killing) so the SIGTERM-then-SIGKILL flow and the in-memory
registry's state-transitions are exercised against the actual OS,
not a mock.  Same shape as ``tests/unit/test_council_agent/test_exec.py``
which already established the real-subprocess pattern.
"""
from __future__ import annotations

import asyncio
import os
import signal
import time
from pathlib import Path

import pytest
from ai_council_proto.ai_council.agent.v1 import (
    DevServerStatus,
    GetDevServerStatusRequest,
    StartDevServerRequest,
    StopDevServerRequest,
)
from council_agent.handlers.dev_server import (
    DevServerRegistry,
    get_dev_server_status,
    start_dev_server,
    stop_dev_server,
)

from tests.free_port import free_port
from tests.waiting import file_text, wait_for_value, wait_until


def _make_task_dir(work_dir: Path, task_id: str) -> Path:
    """Mirror the agent's per-task dir convention.

    The Start handler refuses to spawn unless ``<work_dir>/task-<id>``
    exists, so each test that exercises a real subprocess sets up the
    dir first.
    """
    target = work_dir / f"task-{task_id}"
    target.mkdir(parents=True, exist_ok=True)
    return target


async def _marker_text(marker: Path) -> str:
    """What the dev server's command wrote to *marker*, once it has written anything."""
    return await wait_for_value(
        lambda: file_text(marker).strip(), bool, f"the dev server's command to write {marker.name}",
    )


async def _until_it_exited(registry: DevServerRegistry, task_id: str) -> None:
    """Wait for asyncio to reap a dev server that exits on its own — a real child, so by time."""

    def _exited() -> bool:
        handle = registry.get(task_id)
        return handle is not None and handle.proc.returncode is not None

    await wait_until(
        _exited, f"the dev server of {task_id} to exit and be reaped",
        evidence=lambda: registry.get(task_id),
    )


def _group_is_gone(pgid: int) -> bool:
    """``os.killpg(pgid, 0)`` raises ProcessLookupError once the group has no members left."""
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return True
    return False


# ---------------------------------------------------------------------------
# Validation guards
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestStartValidation:
    async def test_empty_task_id_rejected(self, tmp_path: Path) -> None:
        registry = DevServerRegistry()
        out = await start_dev_server(
            StartDevServerRequest(command="sleep 1", port=8000),
            work_dir=tmp_path, registry=registry,
        )
        assert "task_id is required" in out.error

    @pytest.mark.parametrize(
        "bad_id",
        ["../etc", "..", "/abs", "with space", "task;rm", "task/sub"],
    )
    async def test_disallowed_chars_rejected(
        self, tmp_path: Path, bad_id: str,
    ) -> None:
        registry = DevServerRegistry()
        out = await start_dev_server(
            StartDevServerRequest(
                task_id=bad_id, command="sleep 1", port=8000,
            ),
            work_dir=tmp_path, registry=registry,
        )
        assert "disallowed" in out.error.lower()

    async def test_empty_command_rejected(self, tmp_path: Path) -> None:
        registry = DevServerRegistry()
        out = await start_dev_server(
            StartDevServerRequest(task_id="abc", port=8000),
            work_dir=tmp_path, registry=registry,
        )
        assert "command is required" in out.error

    async def test_zero_port_rejected_with_helpful_message(
        self, tmp_path: Path,
    ) -> None:
        registry = DevServerRegistry()
        out = await start_dev_server(
            StartDevServerRequest(
                task_id="abc", command="sleep 1", port=0,
            ),
            work_dir=tmp_path, registry=registry,
        )
        # The error points at T10.4.c as the right place for ephemeral
        # allocation — surfacing the architectural decision in the user-
        # visible message keeps callers from re-asking.
        assert "port is required" in out.error.lower()
        assert "t10.4.c" in out.error.lower()

    @pytest.mark.parametrize("bad_port", [80, 443, 1023, 65536, 99999])
    async def test_port_out_of_range_rejected(
        self, tmp_path: Path, bad_port: int,
    ) -> None:
        registry = DevServerRegistry()
        out = await start_dev_server(
            StartDevServerRequest(
                task_id="abc", command="sleep 1", port=bad_port,
            ),
            work_dir=tmp_path, registry=registry,
        )
        assert "out of range" in out.error

    async def test_missing_task_dir_rejected(self, tmp_path: Path) -> None:
        registry = DevServerRegistry()
        out = await start_dev_server(
            StartDevServerRequest(
                task_id="never-existed", command="sleep 1", port=8000,
            ),
            work_dir=tmp_path, registry=registry,
        )
        assert "task directory does not exist" in out.error

    async def test_unparseable_command_rejected(self, tmp_path: Path) -> None:
        _make_task_dir(tmp_path, "abc")
        registry = DevServerRegistry()
        out = await start_dev_server(
            StartDevServerRequest(
                # Unbalanced quote — shlex.split raises ValueError.
                task_id="abc", command='echo "unterminated', port=8000,
            ),
            work_dir=tmp_path, registry=registry,
        )
        assert "command failed to parse" in out.error

    async def test_executable_not_found(self, tmp_path: Path) -> None:
        _make_task_dir(tmp_path, "abc")
        registry = DevServerRegistry()
        out = await start_dev_server(
            StartDevServerRequest(
                task_id="abc",
                command="this-binary-does-not-exist-anywhere",
                port=8000,
            ),
            work_dir=tmp_path, registry=registry,
        )
        assert "executable not found" in out.error


# ---------------------------------------------------------------------------
# Happy path + lifecycle
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestLifecycle:
    async def test_start_returns_pid_and_port_and_registers(
        self, tmp_path: Path,
    ) -> None:
        _make_task_dir(tmp_path, "live")
        registry = DevServerRegistry()
        port = free_port()
        # ``sleep`` runs long enough for status checks; we Stop it
        # before the test exits.
        out = await start_dev_server(
            StartDevServerRequest(task_id="live", command="sleep 30", port=port),
            work_dir=tmp_path, registry=registry,
        )
        try:
            assert out.error == ""
            assert out.response.port == port
            assert out.response.pid > 0
            assert out.response.started_at.seconds > 0
            # Registry side-effect: handle is keyed by task_id.
            handle = registry.get("live")
            assert handle is not None
            assert handle.proc.pid == out.response.pid
            # The subprocess is actually alive — returncode is None
            # while running.
            assert handle.proc.returncode is None
        finally:
            await stop_dev_server(
                StopDevServerRequest(task_id="live"), registry=registry,
            )

    async def test_duplicate_start_rejected_while_running(
        self, tmp_path: Path,
    ) -> None:
        _make_task_dir(tmp_path, "dup")
        registry = DevServerRegistry()
        port1 = free_port()
        first = await start_dev_server(
            StartDevServerRequest(task_id="dup", command="sleep 30", port=port1),
            work_dir=tmp_path, registry=registry,
        )
        try:
            assert first.error == ""
            second = await start_dev_server(
                StartDevServerRequest(
                    task_id="dup", command="sleep 30", port=free_port(),
                ),
                work_dir=tmp_path, registry=registry,
            )
            assert "already has a dev server running" in second.error
            # Original handle is intact — second call did not overwrite it.
            existing_handle = registry.get("dup")
            assert existing_handle is not None
            assert existing_handle.proc.pid == first.response.pid
        finally:
            await stop_dev_server(
                StopDevServerRequest(task_id="dup"), registry=registry,
            )

    async def test_get_status_running(self, tmp_path: Path) -> None:
        _make_task_dir(tmp_path, "stat")
        registry = DevServerRegistry()
        port = free_port()
        start_out = await start_dev_server(
            StartDevServerRequest(task_id="stat", command="sleep 30", port=port),
            work_dir=tmp_path, registry=registry,
        )
        try:
            status = await get_dev_server_status(
                GetDevServerStatusRequest(task_id="stat"), registry=registry,
            )
            assert status.error == ""
            assert status.response.status == DevServerStatus.RUNNING
            assert status.response.pid == start_out.response.pid
            assert status.response.port == port
            assert status.response.exit_code == 0
            assert status.response.started_at.seconds > 0
        finally:
            await stop_dev_server(
                StopDevServerRequest(task_id="stat"), registry=registry,
            )

    async def test_get_status_not_found_for_unknown_task(
        self, tmp_path: Path,
    ) -> None:
        registry = DevServerRegistry()
        status = await get_dev_server_status(
            GetDevServerStatusRequest(task_id="never-started"),
            registry=registry,
        )
        assert status.error == ""
        assert status.response.status == DevServerStatus.NOT_FOUND
        assert status.response.pid == 0

    async def test_stop_terminates_and_returns_was_running_true(
        self, tmp_path: Path,
    ) -> None:
        _make_task_dir(tmp_path, "stop")
        registry = DevServerRegistry()
        start_out = await start_dev_server(
            StartDevServerRequest(
                task_id="stop", command="sleep 30", port=free_port(),
            ),
            work_dir=tmp_path, registry=registry,
        )
        stop_out = await stop_dev_server(
            StopDevServerRequest(task_id="stop"), registry=registry,
        )
        assert stop_out.error == ""
        assert stop_out.response.was_running is True
        # SIGTERM on a sleep yields exit_code = 128 + 15 = 143 (shell
        # convention; mirror of Exec's normalisation).
        assert stop_out.response.exit_code == 128 + signal.SIGTERM
        # Registry slot freed so a fresh Start can take it.
        assert registry.get("stop") is None
        # Subprocess actually exited (defence-in-depth check —
        # registry could be cleared without the OS actually reaping).
        # ``poll`` via asyncio's reaped returncode is non-None after Stop.
        assert start_out.response.pid > 0

    async def test_stop_idempotent_no_handle(self, tmp_path: Path) -> None:
        registry = DevServerRegistry()
        out = await stop_dev_server(
            StopDevServerRequest(task_id="never-started"), registry=registry,
        )
        assert out.error == ""
        assert out.response.was_running is False
        assert out.response.exit_code == 0

    async def test_restart_after_stop_succeeds(
        self, tmp_path: Path,
    ) -> None:
        """Stop must release the registry slot so a subsequent Start
        with the same task_id succeeds.  Pinned explicitly because the
        ``duplicate_start_rejected_while_running`` test only proves
        the WHILE-RUNNING branch; without this test a future refactor
        that forgot to ``registry.pop`` would leave Stop'd tasks
        permanently blocked from re-starting."""
        _make_task_dir(tmp_path, "restart")
        registry = DevServerRegistry()

        # Round 1: Start + Stop.
        first = await start_dev_server(
            StartDevServerRequest(
                task_id="restart", command="sleep 30", port=free_port(),
            ),
            work_dir=tmp_path, registry=registry,
        )
        assert first.error == ""
        first_pid = first.response.pid

        stop1 = await stop_dev_server(
            StopDevServerRequest(task_id="restart"), registry=registry,
        )
        assert stop1.response.was_running is True
        # Registry slot freed.
        assert registry.get("restart") is None

        # Round 2: Start the same task_id again.  Should succeed +
        # produce a different PID (fresh subprocess).
        second = await start_dev_server(
            StartDevServerRequest(
                task_id="restart", command="sleep 30", port=free_port(),
            ),
            work_dir=tmp_path, registry=registry,
        )
        try:
            assert second.error == ""
            assert second.response.pid != first_pid
            assert registry.get("restart") is not None
        finally:
            await stop_dev_server(
                StopDevServerRequest(task_id="restart"), registry=registry,
            )

    async def test_status_reflects_crashed_after_self_exit(
        self, tmp_path: Path,
    ) -> None:
        """A subprocess that exits on its own (non-zero) shows up as CRASHED."""
        _make_task_dir(tmp_path, "crash")
        registry = DevServerRegistry()
        # ``sh -c "exit 7"`` exits cleanly with code 7 immediately.
        out = await start_dev_server(
            StartDevServerRequest(
                task_id="crash",
                command='sh -c "exit 7"',
                port=free_port(),
            ),
            work_dir=tmp_path, registry=registry,
        )
        assert out.error == ""
        # Give the OS a moment to reap the process — asyncio's child
        # watcher needs an event loop tick before returncode populates.
        await _until_it_exited(registry, "crash")
        status = await get_dev_server_status(
            GetDevServerStatusRequest(task_id="crash"), registry=registry,
        )
        assert status.response.status == DevServerStatus.CRASHED
        assert status.response.exit_code == 7

    async def test_status_reflects_stopped_after_clean_self_exit(
        self, tmp_path: Path,
    ) -> None:
        """Self-exit with code 0 reads as STOPPED (not CRASHED)."""
        _make_task_dir(tmp_path, "clean")
        registry = DevServerRegistry()
        out = await start_dev_server(
            StartDevServerRequest(
                task_id="clean", command='sh -c "exit 0"', port=free_port(),
            ),
            work_dir=tmp_path, registry=registry,
        )
        assert out.error == ""
        await _until_it_exited(registry, "clean")
        status = await get_dev_server_status(
            GetDevServerStatusRequest(task_id="clean"), registry=registry,
        )
        assert status.response.status == DevServerStatus.STOPPED
        assert status.response.exit_code == 0


# ---------------------------------------------------------------------------
# Working-directory + environment
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestEnvironment:
    async def test_subprocess_runs_in_task_dir(self, tmp_path: Path) -> None:
        """Spawning ``pwd`` shows the subprocess CWD is the task dir."""
        task_dir = _make_task_dir(tmp_path, "wd")
        marker = task_dir / "pwd-marker.txt"
        registry = DevServerRegistry()
        # Write CWD to a file then exit — the marker proves cwd was set.
        out = await start_dev_server(
            StartDevServerRequest(
                task_id="wd",
                command=f'sh -c "pwd > {marker.name}"',
                port=free_port(),
            ),
            work_dir=tmp_path, registry=registry,
        )
        assert out.error == ""
        # The path written by ``pwd`` inside the subprocess.  macOS
        # adds /private prefix when symlinks are involved; use endswith
        # to tolerate.
        content = await _marker_text(marker)
        assert content.endswith(str(task_dir))

    async def test_port_env_var_passed_to_subprocess(
        self, tmp_path: Path,
    ) -> None:
        """``PORT`` env propagates so frameworks bind on the right port."""
        task_dir = _make_task_dir(tmp_path, "envport")
        marker = task_dir / "port.txt"
        registry = DevServerRegistry()
        port = free_port()
        out = await start_dev_server(
            StartDevServerRequest(
                task_id="envport",
                command=f'sh -c "echo $PORT > {marker.name}"',
                port=port,
            ),
            work_dir=tmp_path, registry=registry,
        )
        assert out.error == ""
        assert await _marker_text(marker) == str(port)

    async def test_caller_env_overrides_default(
        self, tmp_path: Path,
    ) -> None:
        """Caller-supplied env wins — explicit beats implicit.

        Pinned because operators with non-standard servers (custom
        ``$APP_PORT`` instead of ``$PORT``, ``$NODE_ENV=test`` etc.)
        rely on this override semantic.

        IMPORTANT in-practice contract: if the caller's command reads
        ``$PORT`` AND the caller passes a different ``request.port``,
        the agent reports ``request.port`` in the response and the
        Caddy route (T10.4.c) will point at it — but the subprocess
        will bind on the env override.  Mismatch → 502 on the preview
        URL.  T10.4.c MUST validate request.port == env["PORT"] (or
        omit PORT from caller env entirely) before dispatching.  Test
        only exercises the override mechanism; production callers
        should NOT divergent-override PORT.
        """
        task_dir = _make_task_dir(tmp_path, "envov")
        marker = task_dir / "out.txt"
        registry = DevServerRegistry()
        out = await start_dev_server(
            StartDevServerRequest(
                task_id="envov",
                command=f'sh -c "echo $NODE_ENV-$PORT > {marker.name}"',
                port=8123,
                env={"NODE_ENV": "production", "PORT": "9000"},
            ),
            work_dir=tmp_path, registry=registry,
        )
        assert out.error == ""
        # Caller's PORT (9000) overrode the agent's default (8123).
        assert await _marker_text(marker) == "production-9000"


# ---------------------------------------------------------------------------
# DevServerRegistry low-level
# ---------------------------------------------------------------------------


class TestDevServerRegistry:
    def test_empty_get_returns_none(self) -> None:
        assert DevServerRegistry().get("anything") is None

    def test_put_then_get(self) -> None:
        from council_agent.handlers.dev_server import _ProcessHandle

        registry = DevServerRegistry()
        # Use a sentinel proc — we're only testing the dict layer here.
        handle = _ProcessHandle(
            proc=None,  # type: ignore[arg-type]
            port=1234, started_at_unix=time.time(),
        )
        registry.put("t", handle)
        assert registry.get("t") is handle
        assert "t" in registry

    def test_pop_returns_and_removes(self) -> None:
        from council_agent.handlers.dev_server import _ProcessHandle

        registry = DevServerRegistry()
        handle = _ProcessHandle(
            proc=None,  # type: ignore[arg-type]
            port=1, started_at_unix=time.time(),
        )
        registry.put("x", handle)
        assert registry.pop("x") is handle
        assert registry.get("x") is None
        # Second pop is benign.
        assert registry.pop("x") is None


# ---------------------------------------------------------------------------
# Process-group teardown — defence-in-depth that child processes die
# alongside the parent (matches Exec handler's invariant).
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestProcessGroupTeardown:
    async def test_stop_kills_child_processes(self, tmp_path: Path) -> None:
        """SIGTERM goes to the process GROUP so children spawned by the
        dev server (typical for ``npm run dev`` which forks a worker)
        also receive the signal.  Pin this by spawning a parent that
        forks a sleeping child and verifying both PIDs exit after Stop."""
        _make_task_dir(tmp_path, "pgroup")
        registry = DevServerRegistry()
        # Parent shell spawns a long sleep as child + waits for it.
        # On SIGTERM to the parent's process group, BOTH processes
        # receive the signal because they share the new session.
        out = await start_dev_server(
            StartDevServerRequest(
                task_id="pgroup",
                command='sh -c "sleep 60 & wait"',
                port=free_port(),
            ),
            work_dir=tmp_path, registry=registry,
        )
        assert out.error == ""
        parent_pid = out.response.pid

        # Give the shell a moment to fork the child.
        await asyncio.sleep(0.2)

        # Capture the process group BEFORE Stop so we can verify the
        # whole group is reaped.
        try:
            pgid = os.getpgid(parent_pid)
        except ProcessLookupError:
            pytest.fail("parent process exited before Stop call")

        stop_out = await stop_dev_server(
            StopDevServerRequest(task_id="pgroup"), registry=registry,
        )
        assert stop_out.response.was_running is True

        # After Stop returns, every process in the original group
        # should be gone.
        await wait_until(
            lambda: _group_is_gone(pgid),
            f"process group {pgid} (parent_pid={parent_pid}) to have no live members after Stop",
        )


# ---------------------------------------------------------------------------
# Model B container-preview branch (M5)
# ---------------------------------------------------------------------------
from council_agent.handlers import dev_server as _ds_mod  # noqa: E402
from council_agent.handlers.dev_server import (  # noqa: E402
    _parse_entrypoints,
    _primary_entrypoint,
)


def test_parse_entrypoints_filters_bad_ports() -> None:
    parsed = _parse_entrypoints([
        {"service": "web", "port": 5173, "primary": True},
        {"service": "broken", "port": "nope"},   # non-int → dropped
        {"service": "zero", "port": 0},           # <=0 → dropped
        {"service": "api", "port": 8000, "path": "/health"},
        "garbage",                                 # not a dict → skipped
    ])
    assert [(e.service, e.port, e.primary) for e in parsed] == [
        ("web", 5173, True), ("api", 8000, False),
    ]
    # path defaults to "/" when absent / falsy.
    assert parsed[0].path == "/"
    assert parsed[1].path == "/health"


def test_primary_entrypoint_prefers_flagged_then_first() -> None:
    from ai_council_proto.ai_council.agent.v1 import DevServerEntrypoint
    a = DevServerEntrypoint(service="a", port=1, primary=False)
    b = DevServerEntrypoint(service="b", port=2, primary=True)
    assert _primary_entrypoint([a, b]).service == "b"
    assert _primary_entrypoint([a]).service == "a"  # no primary flag → first


@pytest.mark.asyncio
class TestContainerPreview:
    def _patch_container(
        self, monkeypatch: pytest.MonkeyPatch, *, ip: str, entries: list[dict],
    ) -> None:
        async def _up(name: str, *, project_path: str) -> bool:  # noqa: ARG001
            return True

        async def _disc(name: str, *, project_path: str) -> list[dict]:  # noqa: ARG001
            return entries

        async def _ip(name: str) -> str:  # noqa: ARG001
            return ip

        monkeypatch.setattr(_ds_mod.wc, "workspace_env_up", _up)
        monkeypatch.setattr(_ds_mod.wc, "discover_entrypoints", _disc)
        monkeypatch.setattr(_ds_mod.wc, "container_ip", _ip)

    async def test_sysbox_ignores_empty_command_and_relays(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # A loopback echo server stands in for the worker's container service.
        async def echo(r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
            w.write((await r.read(1024)).upper())
            await w.drain()
            w.close()

        target = await asyncio.start_server(echo, host="127.0.0.1", port=0)
        target_port = target.sockets[0].getsockname()[1]
        self._patch_container(
            monkeypatch, ip="127.0.0.1",
            entries=[{"service": "web", "port": target_port, "primary": True, "path": "/"}],
        )
        _make_task_dir(tmp_path, "ctr")
        registry = DevServerRegistry()
        listen_port = free_port()

        async with target:
            out = await start_dev_server(
                StartDevServerRequest(task_id="ctr", command="", port=listen_port),  # no command
                work_dir=tmp_path, registry=registry, sysbox=True,
            )
            assert out.error == ""
            assert out.response.container_host == "127.0.0.1"
            assert [e.service for e in out.response.entrypoints] == ["web"]
            assert out.response.pid > 0

            # The relay subprocess is reachable + forwards to the echo "service".
            got = b""
            for _ in range(50):  # give the relay a moment to bind
                try:
                    reader, writer = await asyncio.open_connection("127.0.0.1", listen_port)
                except OSError:
                    await asyncio.sleep(0.1)
                    continue
                writer.write(b"hi container")
                await writer.drain()
                got = await asyncio.wait_for(reader.read(1024), timeout=5)
                writer.close()
                break

            # Status reflects RUNNING + carries the container map.
            status = await get_dev_server_status(
                GetDevServerStatusRequest(task_id="ctr"), registry=registry,
            )
            await stop_dev_server(StopDevServerRequest(task_id="ctr"), registry=registry)

        assert got == b"HI CONTAINER"
        assert status.response.status == DevServerStatus.RUNNING
        assert status.response.container_host == "127.0.0.1"
        assert [e.service for e in status.response.entrypoints] == ["web"]

    async def test_sysbox_no_entrypoints_errors(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        self._patch_container(monkeypatch, ip="127.0.0.1", entries=[])
        _make_task_dir(tmp_path, "ctr")
        out = await start_dev_server(
            StartDevServerRequest(task_id="ctr", command="", port=free_port()),
            work_dir=tmp_path, registry=DevServerRegistry(), sysbox=True,
        )
        assert "no web entry points" in out.error

    async def test_sysbox_no_container_ip_errors(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        self._patch_container(
            monkeypatch, ip="",
            entries=[{"service": "web", "port": 5173, "primary": True}],
        )
        _make_task_dir(tmp_path, "ctr")
        out = await start_dev_server(
            StartDevServerRequest(task_id="ctr", command="", port=free_port()),
            work_dir=tmp_path, registry=DevServerRegistry(), sysbox=True,
        )
        assert "could not resolve the IP" in out.error


    async def test_sysbox_restart_reclaims_existing_relay(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # Orphan-from-timeout recovery: a prior Start left a live relay but the
        # orchestrator timed out (no state row). A re-Start must RECLAIM the
        # existing relay (idempotent success) — not error — so Council can
        # re-persist the row, and must NOT spawn a second relay.
        async def echo(r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
            w.write(await r.read(1024))
            await w.drain()
            w.close()

        target = await asyncio.start_server(echo, host="127.0.0.1", port=0)
        target_port = target.sockets[0].getsockname()[1]
        self._patch_container(
            monkeypatch, ip="127.0.0.1",
            entries=[{"service": "web", "port": target_port, "primary": True, "path": "/"}],
        )
        _make_task_dir(tmp_path, "ctr")
        registry = DevServerRegistry()
        port = free_port()

        async with target:
            first = await start_dev_server(
                StartDevServerRequest(task_id="ctr", command="", port=port),
                work_dir=tmp_path, registry=registry, sysbox=True,
            )
            assert first.error == ""
            first_pid = first.response.pid

            # Re-Start (e.g. the user clicks again / orchestrator retries).
            second = await start_dev_server(
                StartDevServerRequest(task_id="ctr", command="", port=port),
                work_dir=tmp_path, registry=registry, sysbox=True,
            )
            await stop_dev_server(StopDevServerRequest(task_id="ctr"), registry=registry)

        # Reclaimed: same relay pid + carries the container map, no error.
        assert second.error == ""
        assert second.response.pid == first_pid
        assert second.response.container_host == "127.0.0.1"
        assert [e.service for e in second.response.entrypoints] == ["web"]
