"""Tests for the agent-side filesystem push watcher (T-WD-010, ADR-034).

The watcher is the missing PUSH half of the diff channel — it notices
file mutations inside ``<work_dir>/task-*/`` directories and fires
``AgentRpcRequest.task_diff_changed`` so Council can invalidate cached
diffs without polling.

Scope of these tests:

* Identity diff drives the emit, not raw file events — the same mutation
  hashed twice produces one emit, not two.
* Errors don't tear down the loop: corrupt repos, dispatcher failures,
  and missing work-dirs are all log-and-continue.
* The dispatcher provider is consulted on every emit — a stale capture
  would silently break the watcher after a stream reconnect.

The reactive ``watchfiles`` backend is hard to drive deterministically
in unit tests (real inotify, real timing).  We exercise the periodic
scan directly via ``_scan_one`` / ``_scan_all`` instead — they are the
common code path both inner loops funnel into, so coverage of that
seam is the load-bearing surface.
"""
from __future__ import annotations

import asyncio
import os
import subprocess
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_proto.ai_council.agent.v1 import (
    AgentRpcResponse,
    TaskDiffChangedResponse,
)
from council_agent.agent_rpc_dispatcher import (
    AgentRpcError,
    AgentRpcTimeoutError,
)
from council_agent.file_watcher import FileWatcher

# ---------------------------------------------------------------------------
# Repo fixture — same shape as test_git_identity / test_get_diff
# ---------------------------------------------------------------------------


def _run_git(cwd: Path, *args: str) -> str:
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
        f"git {args} failed: stdout={result.stdout!r} stderr={result.stderr!r}"
    )
    return result.stdout.strip()


@pytest.fixture
def workspace(tmp_path: Path) -> Iterator[tuple[Path, Path, Path]]:
    """Build a work_dir with two task repos, each with one initial commit.

    Returns ``(work_dir, task_alpha, task_beta)`` so tests can mutate
    each independently.
    """
    work_dir = tmp_path / "work"
    task_alpha = work_dir / "task-alpha"
    task_beta = work_dir / "task-beta"
    for task_dir in (task_alpha, task_beta):
        task_dir.mkdir(parents=True)
        _run_git(task_dir, "init", "--initial-branch=main")
        (task_dir / "README.md").write_text("hello\n")
        _run_git(task_dir, "add", "README.md")
        _run_git(task_dir, "commit", "-m", "initial")
    yield work_dir, task_alpha, task_beta


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _ok_dispatcher() -> MagicMock:
    """Mock dispatcher whose ``.call`` returns an empty success ack."""
    dispatcher = MagicMock()
    dispatcher.call = AsyncMock(
        return_value=AgentRpcResponse(
            request_id="x",
            error="",
            task_diff_changed=TaskDiffChangedResponse(),
        ),
    )
    return dispatcher


# ---------------------------------------------------------------------------
# Identity-diff drives the emit
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_initial_scan_does_not_emit_for_clean_workspaces(
    workspace: tuple[Path, Path, Path],
) -> None:
    """The seed scan establishes a baseline; no emit fires for tasks
    that are already in their resting state.  Anything else would
    flood Council with bogus 'changed' notifications on every agent
    restart."""
    work_dir, _alpha, _beta = workspace
    dispatcher = _ok_dispatcher()
    watcher = FileWatcher(
        work_dir=work_dir,
        dispatcher_provider=lambda: dispatcher,
    )

    await watcher._scan_all()  # noqa: SLF001 — exercising the seam under test

    dispatcher.call.assert_not_awaited()


@pytest.mark.asyncio
async def test_unstaged_edit_triggers_one_emit(
    workspace: tuple[Path, Path, Path],
) -> None:
    """A single file edit produces exactly one
    ``TaskDiffChangedRequest`` — the contract the UI relies on."""
    work_dir, alpha, _beta = workspace
    dispatcher = _ok_dispatcher()
    watcher = FileWatcher(
        work_dir=work_dir,
        dispatcher_provider=lambda: dispatcher,
    )
    await watcher._scan_all()  # noqa: SLF001 — seed baseline

    (alpha / "README.md").write_text("edited\n")
    await watcher._scan_all()  # noqa: SLF001

    assert dispatcher.call.await_count == 1
    kwargs = dispatcher.call.await_args.kwargs
    assert "task_diff_changed" in kwargs
    payload = kwargs["task_diff_changed"]
    assert payload.task_id == "alpha"
    assert len(payload.head_sha) == 40
    assert len(payload.working_tree_hash) == 64
    # Regression guard for the silent ``at=Timestamp(...)`` vs
    # ``at_unix_nanos=int`` proto-field mismatch fixed 2026-05-02:
    # betterproto silently drops unknown kwargs, so a wrong field
    # name yielded ``at_unix_nanos == 0`` on every emit.  The watcher
    # MUST ship a real wall-clock unix nanos value.
    assert payload.at_unix_nanos > 0


@pytest.mark.asyncio
async def test_repeated_scan_with_no_change_does_not_emit(
    workspace: tuple[Path, Path, Path],
) -> None:
    """Identity-diff means scanning a stable workspace 100 times still
    produces zero emits — cuts cross-network noise during idle periods."""
    work_dir, alpha, _beta = workspace
    dispatcher = _ok_dispatcher()
    watcher = FileWatcher(
        work_dir=work_dir,
        dispatcher_provider=lambda: dispatcher,
    )
    await watcher._scan_all()  # noqa: SLF001 — seed
    (alpha / "README.md").write_text("edited\n")
    await watcher._scan_all()  # noqa: SLF001 — fires once
    await watcher._scan_all()  # noqa: SLF001 — should NOT fire again

    assert dispatcher.call.await_count == 1


@pytest.mark.asyncio
async def test_multiple_task_dirs_emit_independently(
    workspace: tuple[Path, Path, Path],
) -> None:
    """Each task carries its own identity baseline — editing one
    doesn't trigger emits on its sibling."""
    work_dir, alpha, beta = workspace
    dispatcher = _ok_dispatcher()
    watcher = FileWatcher(
        work_dir=work_dir,
        dispatcher_provider=lambda: dispatcher,
    )
    await watcher._scan_all()  # noqa: SLF001

    (alpha / "README.md").write_text("alpha edit\n")
    (beta / "README.md").write_text("beta edit\n")
    await watcher._scan_all()  # noqa: SLF001

    assert dispatcher.call.await_count == 2
    task_ids = {
        c.kwargs["task_diff_changed"].task_id
        for c in dispatcher.call.await_args_list
    }
    assert task_ids == {"alpha", "beta"}


@pytest.mark.asyncio
async def test_brand_new_task_dir_seeds_without_emitting(
    workspace: tuple[Path, Path, Path],
) -> None:
    """A task dir that didn't exist on the previous scan establishes
    its own baseline silently — only subsequent edits emit."""
    work_dir, _alpha, _beta = workspace
    dispatcher = _ok_dispatcher()
    watcher = FileWatcher(
        work_dir=work_dir,
        dispatcher_provider=lambda: dispatcher,
    )
    await watcher._scan_all()  # noqa: SLF001

    new_dir = work_dir / "task-gamma"
    new_dir.mkdir()
    _run_git(new_dir, "init", "--initial-branch=main")
    (new_dir / "x.py").write_text("x\n")
    _run_git(new_dir, "add", "x.py")
    _run_git(new_dir, "commit", "-m", "x")

    await watcher._scan_all()  # noqa: SLF001 — seeds gamma silently

    assert dispatcher.call.await_count == 0


# ---------------------------------------------------------------------------
# Failure tolerance
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_corrupt_task_dir_is_logged_not_raised(
    workspace: tuple[Path, Path, Path],
) -> None:
    """A non-git directory in the work_dir glob shouldn't kill the loop —
    operators may have stale folders that aren't valid task workspaces."""
    work_dir, _alpha, _beta = workspace
    bogus = work_dir / "task-bogus"
    bogus.mkdir()  # no `git init` — `git rev-parse` will exit non-zero

    dispatcher = _ok_dispatcher()
    watcher = FileWatcher(
        work_dir=work_dir,
        dispatcher_provider=lambda: dispatcher,
    )
    # Should not raise.
    await watcher._scan_all()  # noqa: SLF001
    # Bogus dir contributes no emit; healthy siblings still seed.
    dispatcher.call.assert_not_awaited()


@pytest.mark.asyncio
async def test_emit_failure_does_not_tear_down_watcher(
    workspace: tuple[Path, Path, Path],
) -> None:
    """A dispatcher failure is logged, the registry stays current
    (so we don't loop forever on the same identity), and subsequent
    scans for OTHER tasks still work."""
    work_dir, alpha, beta = workspace
    dispatcher = MagicMock()
    dispatcher.call = AsyncMock(
        side_effect=AgentRpcTimeoutError("Council unreachable"),
    )
    watcher = FileWatcher(
        work_dir=work_dir,
        dispatcher_provider=lambda: dispatcher,
    )
    await watcher._scan_all()  # noqa: SLF001 — seed

    (alpha / "README.md").write_text("edit\n")
    await watcher._scan_all()  # noqa: SLF001 — alpha emit fails silently

    # Now the alpha registry is updated to the post-edit identity, so
    # a second scan against the same on-disk state must NOT re-emit.
    await watcher._scan_all()  # noqa: SLF001
    assert dispatcher.call.await_count == 1

    # Editing beta still tries to emit — failure on alpha doesn't lock
    # the watcher.  Switch dispatcher to success for clarity.
    dispatcher.call.side_effect = None
    dispatcher.call.return_value = AgentRpcResponse(
        request_id="r",
        error="",
        task_diff_changed=TaskDiffChangedResponse(),
    )
    (beta / "README.md").write_text("beta edit\n")
    await watcher._scan_all()  # noqa: SLF001
    assert dispatcher.call.await_count == 2


@pytest.mark.asyncio
async def test_agent_rpc_error_is_swallowed(
    workspace: tuple[Path, Path, Path],
) -> None:
    """Council-side rejection (``AgentRpcError``) is logged, the
    registry stays current — same shape as the timeout case."""
    work_dir, alpha, _beta = workspace
    dispatcher = MagicMock()
    dispatcher.call = AsyncMock(side_effect=AgentRpcError("rejected"))
    watcher = FileWatcher(
        work_dir=work_dir,
        dispatcher_provider=lambda: dispatcher,
    )
    await watcher._scan_all()  # noqa: SLF001
    (alpha / "README.md").write_text("edit\n")
    # Should NOT raise.
    await watcher._scan_all()  # noqa: SLF001


@pytest.mark.asyncio
async def test_no_dispatcher_skips_emit_silently(
    workspace: tuple[Path, Path, Path],
) -> None:
    """Stream reconnecting → ``current_dispatcher`` is None.  The
    watcher must not try to emit (would crash on .call) and must not
    raise — just skip.  Next scan retries via the same provider."""
    work_dir, alpha, _beta = workspace
    watcher = FileWatcher(
        work_dir=work_dir,
        dispatcher_provider=lambda: None,
    )
    await watcher._scan_all()  # noqa: SLF001 — seed
    (alpha / "README.md").write_text("edit\n")
    await watcher._scan_all()  # noqa: SLF001 — should NOT raise


@pytest.mark.asyncio
async def test_dispatcher_provider_called_on_every_emit(
    workspace: tuple[Path, Path, Path],
) -> None:
    """The provider is consulted on every emit, not captured once at
    construction.  Stream reconnect rebuilds the dispatcher; a stale
    capture would silently break the watcher."""
    work_dir, alpha, _beta = workspace
    dispatcher_first = _ok_dispatcher()
    dispatcher_second = _ok_dispatcher()
    queue = [dispatcher_first, dispatcher_second]

    def provider() -> object:
        return queue.pop(0) if queue else dispatcher_second

    watcher = FileWatcher(
        work_dir=work_dir,
        dispatcher_provider=provider,  # type: ignore[arg-type]
    )
    await watcher._scan_all()  # noqa: SLF001

    # Each edit must change the porcelain output (and therefore the
    # working_tree_hash) so the watcher emits.  Touching the SAME
    # untracked file twice doesn't change the porcelain output (it
    # just stays ``?? a.py``), so we use two distinct filenames.
    (alpha / "first.py").write_text("a\n")
    await watcher._scan_all()  # noqa: SLF001 — uses first
    (alpha / "second.py").write_text("b\n")
    await watcher._scan_all()  # noqa: SLF001 — uses second

    dispatcher_first.call.assert_awaited_once()
    dispatcher_second.call.assert_awaited_once()


# ---------------------------------------------------------------------------
# Lifecycle
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_run_returns_when_stop_event_is_set(
    workspace: tuple[Path, Path, Path],
) -> None:
    """``run`` is a long-running coroutine; toggling ``stop_event``
    must let it return promptly so systemd shutdown is clean."""
    work_dir, _alpha, _beta = workspace
    dispatcher = _ok_dispatcher()
    watcher = FileWatcher(
        work_dir=work_dir,
        dispatcher_provider=lambda: dispatcher,
        periodic_scan_seconds=0.05,
    )
    stop_event = asyncio.Event()

    async def _stopper() -> None:
        await asyncio.sleep(0.1)
        stop_event.set()

    await asyncio.gather(
        watcher.run(stop_event=stop_event),
        _stopper(),
    )


@pytest.mark.asyncio
async def test_missing_work_dir_sleeps_until_stop(tmp_path: Path) -> None:
    """A missing work_dir (rare — operator misconfiguration) doesn't
    crash; the watcher logs a warning and waits for shutdown so the
    daemon as a whole still exits cleanly."""
    work_dir = tmp_path / "does-not-exist"
    dispatcher = _ok_dispatcher()
    watcher = FileWatcher(
        work_dir=work_dir,
        dispatcher_provider=lambda: dispatcher,
    )
    stop_event = asyncio.Event()

    async def _stopper() -> None:
        await asyncio.sleep(0.05)
        stop_event.set()

    await asyncio.gather(
        watcher.run(stop_event=stop_event),
        _stopper(),
    )
    dispatcher.call.assert_not_awaited()


@pytest.mark.asyncio
async def test_one_broken_stand_does_not_stop_watching_the_others(
    workspace: tuple[Path, Path, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The loop watches every task on the VM, so an exception escaping ONE stand
    ends change detection for all of them — and ends it silently, because the
    periodic loop simply finishes.

    Observed 2026-07-31 on a live VM: a root-owned directory inside one stand
    raised PermissionError out of the identity probe and the watcher was gone.
    The probe itself is fixed, but the isolation is the durable property — the
    next unreadable thing must cost one stand, not all of them.
    """
    work_dir, alpha, _beta = workspace
    dispatcher = _ok_dispatcher()
    watcher = FileWatcher(
        work_dir=work_dir,
        dispatcher_provider=lambda: dispatcher,
    )

    scanned: list[str] = []
    original = watcher._scan_one  # noqa: SLF001

    async def _boom_for_alpha(task_dir: Path) -> None:
        if task_dir == alpha:
            raise PermissionError(f"[Errno 13] Permission denied: {task_dir}/sub")
        scanned.append(task_dir.name)
        await original(task_dir)

    monkeypatch.setattr(watcher, "_scan_one", _boom_for_alpha)

    await watcher._scan_all()  # noqa: SLF001 — must not raise

    assert scanned, "the healthy stand was never scanned — the loop died on the bad one"


@pytest.mark.asyncio
async def test_the_reactive_loop_never_takes_the_agent_down(
    workspace: tuple[Path, Path, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A dead watcher is a degradation; a dead agent is an outage.

    The exception did not stay in the watcher: it ended the reactive task, then
    resurfaced when `run` awaited that task on shutdown, and propagated into the
    top-level TaskGroup in main.py — the whole council-agent process. Observed
    2026-07-31 on a live VM, caused by ONE root-owned directory inside ONE stand:

        RustNotify(...)
        PermissionError: Permission denied (os error 13) about [".../sub"]

    Only ``RuntimeError`` was caught here, for the watched root vanishing. The
    category that matters is "the watcher failed", not any one exception class.
    """
    work_dir, _alpha, _beta = workspace
    watcher = FileWatcher(
        work_dir=work_dir,
        dispatcher_provider=_ok_dispatcher,
    )

    def _boom(*_args: object, **_kwargs: object) -> object:
        raise PermissionError('Permission denied (os error 13) about ["/x/sub"]')

    monkeypatch.setattr("council_agent.file_watcher.awatch", _boom)

    # Must return, not raise: raising here is what killed the process.
    await watcher._reactive_loop(asyncio.Event())  # noqa: SLF001


@pytest.mark.asyncio
async def test_the_periodic_loop_survives_a_failing_scan(
    workspace: tuple[Path, Path, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Same path, same consequence: the task ends, `run` awaits it, the agent
    dies. A missed tick costs seconds."""
    work_dir, _alpha, _beta = workspace
    watcher = FileWatcher(
        work_dir=work_dir,
        dispatcher_provider=_ok_dispatcher,
        periodic_scan_seconds=0.01,
    )

    calls = 0

    async def _boom() -> None:
        nonlocal calls
        calls += 1
        raise PermissionError("no")

    monkeypatch.setattr(watcher, "_scan_all", _boom)

    stop = asyncio.Event()
    task = asyncio.create_task(watcher._periodic_loop(stop))  # noqa: SLF001
    await asyncio.sleep(0.08)
    stop.set()
    await asyncio.wait_for(task, timeout=2.0)

    assert calls >= 2, "the loop stopped after the first failure instead of retrying"


def test_the_watcher_skips_directories_it_cannot_read() -> None:
    """Setting up inotify walks the whole tree, and one unenterable directory
    aborts the walk before a single change is delivered — so a root-owned
    leftover in one stand stopped the agent watching every task."""
    import inspect

    source = inspect.getsource(FileWatcher._reactive_loop)  # noqa: SLF001
    assert "ignore_permission_denied=True" in source


class TestTheHomeIsNotTheTask:
    """A task's private agent home is a SIBLING of its stand (`task-<id>.claude`, ADR-084), and
    it exists so the agent's own plans and todos stay OUT of the diff a person reviews. The
    watcher read a write into it as a change to a task called `<id>.claude` — the id
    state-service refused 2344 times on production (2026-09-14), emitted from here on every
    turn, because the home is what a turn writes into."""

    def test_a_home_directory_yields_no_task_id(self, tmp_path: Path) -> None:
        from council_agent.file_watcher import _task_id_from_dir  # noqa: PLC0415
        from council_agent.work_dir_layout import (  # noqa: PLC0415
            stand_path,
            task_home_path,
        )

        assert _task_id_from_dir(stand_path(tmp_path, "abc")) == "abc"
        assert _task_id_from_dir(task_home_path(tmp_path, "abc")) == ""

    def test_a_write_into_the_home_affects_no_task(self, tmp_path: Path) -> None:
        from council_agent.file_watcher import FileWatcher  # noqa: PLC0415
        from council_agent.work_dir_layout import (  # noqa: PLC0415
            stand_path,
            task_home_path,
        )
        from watchfiles import Change  # noqa: PLC0415

        watcher = FileWatcher(work_dir=tmp_path, dispatcher_provider=lambda: None)
        in_the_stand = stand_path(tmp_path, "abc") / "src" / "main.py"
        in_the_home = task_home_path(tmp_path, "abc") / "projects" / "plan.md"

        affected = watcher._affected_task_dirs({  # noqa: SLF001
            (Change.modified, str(in_the_home)),
        })
        assert affected == set(), "a write to the agent's own notes is not a diff"

        affected = watcher._affected_task_dirs({  # noqa: SLF001
            (Change.modified, str(in_the_stand)),
            (Change.modified, str(in_the_home)),
        })
        assert affected == {stand_path(tmp_path, "abc")}
