"""Unit tests for the per-task workspace container wrapper (Model B).

The single ``_docker`` seam is monkeypatched, so these run with no real docker.
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest
from claude_bridge import task_settings
from council_agent import hooks_package
from council_agent import workspace_container as wc


class _FakeDocker:
    """Records docker invocations and replays scripted ``(rc, out, err)``.

    ``responses`` maps a subcommand (argv[0]) to a list of results consumed in
    order; a missing key falls back to ``default``.
    """

    def __init__(
        self,
        responses: dict[str, list[tuple[int, str, str]]] | None = None,
        default: tuple[int, str, str] = (0, "", ""),
    ) -> None:
        self.calls: list[tuple[str, ...]] = []
        self._responses = {k: list(v) for k, v in (responses or {}).items()}
        self._default = default

    async def __call__(self, *args: str, timeout: float = 0.0) -> tuple[int, str, str]:  # noqa: ARG002
        self.calls.append(args)
        queue = self._responses.get(args[0])
        if queue:
            return queue.pop(0)
        return self._default

    def runs(self) -> list[tuple[str, ...]]:
        return [c for c in self.calls if c and c[0] == "run"]


@pytest.fixture
def fake_docker(monkeypatch: pytest.MonkeyPatch):  # noqa: ANN201
    def _install(fd: _FakeDocker) -> _FakeDocker:
        monkeypatch.setattr(wc, "_docker", fd)
        return fd
    return _install


def test_container_name_for() -> None:
    assert wc.container_name_for("abc-123") == "task-abc-123"


@pytest.mark.asyncio
async def test_ensure_creates_when_absent(fake_docker) -> None:  # noqa: ANN001
    # inspect → absent (rc 1); then run → ok.
    fd = fake_docker(_FakeDocker(responses={"inspect": [(1, "", "no such object")]}))
    name = await wc.ensure_task_container(
        "t1",
        image="ai-council-workspace:dev",
        mounts=[("/var/lib/council-agent/dev/task-t1", "/var/lib/council-agent/dev/task-t1", False),
                ("/host/creds.json", "/root/.claude/.credentials.json", False)],
        cpus="4", memory="6g", pids_limit=2048,
    )
    assert name == "task-t1"
    run = fd.runs()[0]
    # Unprivileged sysbox runtime + deterministic name + label.
    assert "--runtime=sysbox-runc" in run
    assert "--name" in run and "task-t1" in run
    assert "--label" in run and "ai-council.task=t1" in run
    # Mounts + caps present.
    assert "-v" in run
    assert "/var/lib/council-agent/dev/task-t1:/var/lib/council-agent/dev/task-t1" in run
    assert "/host/creds.json:/root/.claude/.credentials.json" in run
    assert "--cpus" in run and "4" in run
    assert "--memory" in run and "6g" in run
    assert "--pids-limit" in run and "2048" in run
    # Image is the last arg.
    assert run[-1] == "ai-council-workspace:dev"


@pytest.mark.asyncio
async def test_extra_hosts_land_in_the_run_argv(fake_docker) -> None:  # noqa: ANN001
    # The container's view of Council is fixed at CREATE time; without these the
    # worker resolves Council names with dockerd's upstreams instead of the VM's.
    fd = fake_docker(_FakeDocker(responses={"inspect": [(1, "", "no such object")]}))
    await wc.ensure_task_container(
        "t1",
        image="img",
        mounts=[("/w", "/w", False)],
        extra_hosts=["host.docker.internal:host-gateway", "council.example:10.0.0.7"],
    )
    run = fd.runs()[0]
    assert run.count("--add-host") == 2
    assert "host.docker.internal:host-gateway" in run
    assert "council.example:10.0.0.7" in run


@pytest.mark.asyncio
async def test_no_extra_hosts_means_no_add_host_flag(fake_docker) -> None:  # noqa: ANN001
    fd = fake_docker(_FakeDocker(responses={"inspect": [(1, "", "no such object")]}))
    await wc.ensure_task_container("t1", image="img", mounts=[("/w", "/w", False)])
    assert "--add-host" not in fd.runs()[0]


class TestProbeUrlFromContainer:
    """Separates 'Council answered' from 'the container never got there'."""

    @pytest.mark.asyncio
    async def test_any_http_status_counts_as_reachable(self, fake_docker) -> None:  # noqa: ANN001
        # A bare GET on the streamable-http endpoint answers 406 — still proof
        # that the packet arrived and Council replied.
        fake_docker(_FakeDocker(default=(0, "406", "")))
        assert await wc.probe_url_from_container("task-t1", "http://c/mcp") == "406"

    @pytest.mark.asyncio
    async def test_curl_000_means_no_http_response_at_all(self, fake_docker) -> None:  # noqa: ANN001
        fake_docker(_FakeDocker(default=(7, "000", "")))
        assert await wc.probe_url_from_container("task-t1", "http://c/mcp") == ""

    @pytest.mark.asyncio
    async def test_probe_asks_inside_the_container(self, fake_docker) -> None:  # noqa: ANN001
        fd = fake_docker(_FakeDocker(default=(0, "200", "")))
        await wc.probe_url_from_container("task-t1", "http://c/mcp")
        call = fd.calls[0]
        assert call[:3] == ("exec", "task-t1", "curl")
        assert "http://c/mcp" in call

    @pytest.mark.asyncio
    async def test_a_docker_failure_is_not_an_exception(self, fake_docker, monkeypatch) -> None:  # noqa: ANN001
        async def boom(*_args: str, timeout: float = 0.0) -> tuple[int, str, str]:  # noqa: ARG001
            raise TimeoutError

        fake_docker(_FakeDocker())
        monkeypatch.setattr(wc, "_docker", boom)
        assert await wc.probe_url_from_container("task-t1", "http://c/mcp") == ""


@pytest.mark.asyncio
async def test_ensure_reuses_running(fake_docker) -> None:  # noqa: ANN001
    fd = fake_docker(_FakeDocker(responses={"inspect": [(0, "running\n", "")]}))
    name = await wc.ensure_task_container("t1", image="img", mounts=[])
    assert name == "task-t1"
    assert fd.runs() == []  # no docker run — reused


@pytest.mark.asyncio
async def test_ensure_starts_stopped(fake_docker) -> None:  # noqa: ANN001
    fd = fake_docker(_FakeDocker(responses={"inspect": [(0, "exited\n", "")]}))
    await wc.ensure_task_container("t1", image="img", mounts=[])
    assert fd.runs() == []
    assert any(c[0] == "start" and "task-t1" in c for c in fd.calls)


@pytest.mark.asyncio
async def test_ensure_rejects_bad_task_id(fake_docker) -> None:  # noqa: ANN001
    fake_docker(_FakeDocker())
    with pytest.raises(ValueError, match="task_id"):
        await wc.ensure_task_container("bad;rm -rf", image="img", mounts=[])


@pytest.mark.asyncio
async def test_wait_inner_dockerd_ready_ok(fake_docker) -> None:  # noqa: ANN001
    fd = fake_docker(_FakeDocker(responses={"exec": [(0, "ok", "")]}))
    assert await wc.wait_inner_dockerd_ready("task-t1", timeout=5, interval=0.01) is True
    assert any(c[0] == "exec" and "info" in c for c in fd.calls)


@pytest.mark.asyncio
async def test_wait_inner_dockerd_ready_timeout(fake_docker) -> None:  # noqa: ANN001
    fake_docker(_FakeDocker(responses={"exec": [(1, "", "cannot connect")]} , default=(1, "", "x")))
    assert await wc.wait_inner_dockerd_ready("task-t1", timeout=0.05, interval=0.01) is False


@pytest.mark.asyncio
async def test_teardown_removes(fake_docker) -> None:  # noqa: ANN001
    fd = fake_docker(_FakeDocker(responses={"rm": [(0, "task-t1", "")]}))
    assert await wc.teardown_task_container("task-t1") is True
    assert fd.calls[0] == ("rm", "-f", "task-t1")


@pytest.mark.asyncio
async def test_teardown_idempotent_when_absent(fake_docker) -> None:  # noqa: ANN001
    fake_docker(_FakeDocker(responses={"rm": [(1, "", "Error: No such container: task-t1")]}))
    assert await wc.teardown_task_container("task-t1") is False  # nothing removed, no raise


@pytest.mark.asyncio
async def test_list_orphans_parses_names(fake_docker) -> None:  # noqa: ANN001
    fake_docker(_FakeDocker(responses={"ps": [(0, "task-a\ntask-b\n", "")]}))
    assert await wc.list_orphan_task_containers() == ["a", "b"]


def test_build_mounts_shape_and_rejects_colon() -> None:
    mounts = wc.build_mounts(
        worktree="/var/lib/council-agent/dev/task-x",
        claude_home_dir="/home/council-agent/.claude",
        task_claude_home_dir="/var/lib/council-agent/dev/task-x.claude",
        container_mcp_file="/var/lib/council-agent/mcp.container.json",
        mcp_mount_path="/var/lib/council-agent/mcp.json",
        hooks_dir="/home/council-agent/.claude/hooks/ai-council-conventions",
    )
    # worktree at same path (rw); the TASK'S OWN claude home → /root/.claude
    # (rw); the host home beside it at /root/.claude-host (rw) for credentials
    # only; rewritten mcp mounted OVER the agent's mcp path (ro); hooks dir at
    # same path (ro).
    assert ("/var/lib/council-agent/dev/task-x", "/var/lib/council-agent/dev/task-x", False) in mounts
    assert (
        "/var/lib/council-agent/dev/task-x.claude",
        "/root/.claude",
        False,
    ) in mounts
    assert (
        "/home/council-agent/.claude",
        "/root/.claude-host",
        False,
    ) in mounts
    # The host home is NOT the agent's home any more. This is the assertion
    # that fails if anyone restores the shared mount: on 2026-08-21 it let one
    # task read another's plan out of ~/.claude/plans and build its feature.
    assert all(
        src != "/home/council-agent/.claude" or dst == "/root/.claude-host"
        for src, dst, _ro in mounts
    )
    # The single-FILE creds mount is gone — a file mount pins the inode and
    # strands the worker on a stale token after the host refreshes via rename.
    assert wc.CLAUDE_HOME_MOUNT == "/root/.claude"
    assert all(dst != "/root/.claude/.credentials.json" for _src, dst, _ro in mounts)
    assert (
        "/var/lib/council-agent/mcp.container.json",
        "/var/lib/council-agent/mcp.json",
        True,
    ) in mounts
    assert any(
        src == dst and ro and src.endswith("ai-council-conventions")
        for src, dst, ro in mounts
    )
    with pytest.raises(ValueError, match="':'"):
        wc.build_mounts(
            worktree="/bad:path", claude_home_dir="/c",
            task_claude_home_dir="/tc",
            container_mcp_file="/cm", mcp_mount_path="/m", hooks_dir="/h",
        )


def test_build_mounts_without_a_private_home_falls_back_and_says_so() -> None:
    """A task that cannot get a private home still runs — loudly.

    Refusing to start would trade a rare disk error for a dead task. Sharing
    silently is what produced the incident. So: share, and warn.
    """
    mounts = wc.build_mounts(
        worktree="/w", claude_home_dir="/home/c/.claude",
        task_claude_home_dir="",
        container_mcp_file="", mcp_mount_path="", hooks_dir="",
    )
    assert ("/home/c/.claude", "/root/.claude", False) in mounts
    assert all(dst != "/root/.claude-host" for _src, dst, _ro in mounts)


def test_build_mounts_skips_what_the_caller_has_not_got() -> None:
    """An empty source is a docker error, not a degraded mount."""
    mounts = wc.build_mounts(
        worktree="/w", claude_home_dir="", task_claude_home_dir="",
        container_mcp_file="", mcp_mount_path="", hooks_dir="",
    )
    assert mounts == [("/w", "/w", False)]


def test_task_claude_home_is_a_sibling_of_the_stand() -> None:
    """Never INSIDE the worktree — it would land in the task's own git diff."""
    work = Path("/var/lib/council-agent/dev")
    home = wc.task_claude_home(work, "abc-123")
    stand = work / "task-abc-123"
    assert home.parent == work
    assert stand not in home.parents
    assert home != stand


def test_prepare_task_claude_home_isolates_and_links_credentials(
    tmp_path: Path,
) -> None:
    host = tmp_path / "host-claude"
    (host / "skills").mkdir(parents=True)
    (host / "skills" / "s.md").write_text("shared skill")
    (host / "settings.json").write_text('{"a": 1}')
    (host / ".credentials.json").write_text("host-token")
    # State that must NOT be shared — the namespace the incident lived in.
    (host / "plans").mkdir()
    (host / "plans" / "someone-elses.md").write_text("another task's plan")

    work = tmp_path / "work"
    work.mkdir()
    home = wc.prepare_task_claude_home(
        work_dir=work, task_id="t1", host_claude_home=host,
    )

    assert (home / "settings.json").read_text() == '{"a": 1}'
    assert (home / "skills" / "s.md").read_text() == "shared skill"
    # The neighbouring plan is NOT visible here. This is the whole fix.
    assert not (home / "plans").exists()

    link = home / ".credentials.json"
    assert link.is_symlink()
    assert os.readlink(link) == "/root/.claude-host/.credentials.json"


def test_prepare_task_claude_home_restores_a_replaced_credentials_link(
    tmp_path: Path,
) -> None:
    """If the CLI writes its own creds file, the next turn puts the link back.

    A copied token is a token frozen at the moment it was copied; the host
    rotates past it and the task 401s with no way to recover. Re-asserting the
    link each turn bounds that to a single turn.
    """
    host = tmp_path / "host-claude"
    host.mkdir()
    (host / ".credentials.json").write_text("host-token")
    work = tmp_path / "work"
    work.mkdir()

    home = wc.prepare_task_claude_home(
        work_dir=work, task_id="t1", host_claude_home=host,
    )
    (home / ".credentials.json").unlink()
    (home / ".credentials.json").write_text("stale copy the CLI wrote")

    wc.prepare_task_claude_home(
        work_dir=work, task_id="t1", host_claude_home=host,
    )
    assert (home / ".credentials.json").is_symlink()


def test_two_tasks_get_two_homes(tmp_path: Path) -> None:
    """The assertion the incident is named after."""
    host = tmp_path / "host-claude"
    host.mkdir()
    work = tmp_path / "work"
    work.mkdir()

    a = wc.prepare_task_claude_home(
        work_dir=work, task_id="task-a", host_claude_home=host,
    )
    b = wc.prepare_task_claude_home(
        work_dir=work, task_id="task-b", host_claude_home=host,
    )
    assert a != b
    (a / "plans").mkdir()
    (a / "plans" / "plan.md").write_text("A's plan")
    assert not (b / "plans").exists()


def test_atomic_rename_replaces_inode_so_file_mount_would_strand_worker(
    tmp_path: Path,
) -> None:
    """Pins the WHY behind the directory mount (the OAuth-refresh regression).

    The agent refreshes the OAuth token via ``os.replace`` (atomic rename),
    which swaps the file's inode. A single-FILE bind mount captures the inode at
    container-create time, so it would forever show the pre-refresh content,
    while resolving the path through the *directory* sees the new inode. This
    test reproduces that filesystem behaviour so a future "simplify back to a
    file mount" change trips here.
    """
    claude_home = tmp_path / ".claude"
    claude_home.mkdir()
    creds = claude_home / ".credentials.json"
    creds.write_text('{"token": "old"}')
    pinned_inode = creds.stat().st_ino  # what a single-FILE bind mount captures

    # Host-side refresh: write tmp + atomic rename (mirrors _refresh_oauth_token).
    tmp = creds.with_name(creds.name + ".tmp")
    tmp.write_text('{"token": "new"}')
    os.replace(tmp, creds)

    # Directory resolution (what the /root/.claude dir mount does) sees the new
    # content; the old inode the file mount pinned is a different inode now.
    assert (claude_home / ".credentials.json").read_text() == '{"token": "new"}'
    assert creds.stat().st_ino != pinned_inode


# --------------------------------------------------------------------------- #
# Model B preview container ops (M5)                                           #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_container_ip_returns_inspected_address(fake_docker) -> None:  # noqa: ANN001
    fd = fake_docker(_FakeDocker(responses={"inspect": [(0, "172.20.0.5\n", "")]}))
    ip = await wc.container_ip("task-t1")
    assert ip == "172.20.0.5"
    assert fd.calls[0][0] == "inspect"


@pytest.mark.asyncio
async def test_container_ip_empty_when_absent(fake_docker) -> None:  # noqa: ANN001
    fake_docker(_FakeDocker(responses={"inspect": [(1, "", "no such object")]}))
    assert await wc.container_ip("task-t1") == ""


@pytest.mark.asyncio
async def test_workspace_env_up_ok(fake_docker) -> None:  # noqa: ANN001
    fd = fake_docker(_FakeDocker(responses={"exec": [(0, "Entrypoints...", "")]}))
    ok = await wc.workspace_env_up("task-t1", project_path="/wt/task-t1")
    assert ok is True
    call = fd.calls[0]
    assert call[0] == "exec"
    assert "--workdir" in call and "/wt/task-t1" in call
    assert "workspace-env" in call and "up" in call


@pytest.mark.asyncio
async def test_workspace_env_up_failure_returns_false(fake_docker) -> None:  # noqa: ANN001
    fake_docker(_FakeDocker(responses={"exec": [(1, "", "compose failed")]}))
    assert await wc.workspace_env_up("task-t1", project_path="/wt/task-t1") is False


@pytest.mark.asyncio
async def test_discover_entrypoints_parses_json(fake_docker) -> None:  # noqa: ANN001
    payload = '[{"service": "web", "port": 5173, "primary": true, "path": "/"}]'
    fd = fake_docker(_FakeDocker(responses={"exec": [(0, payload, "")]}))
    entries = await wc.discover_entrypoints("task-t1", project_path="/wt/task-t1")
    assert entries == [{"service": "web", "port": 5173, "primary": True, "path": "/"}]
    # Runs the baked discovery module against the project path.
    call = fd.calls[0]
    assert call[0] == "exec" and "python3" in call and "/wt/task-t1" in call


@pytest.mark.asyncio
async def test_discover_entrypoints_empty_on_bad_json(fake_docker) -> None:  # noqa: ANN001
    fake_docker(_FakeDocker(responses={"exec": [(0, "not json", "")]}))
    assert await wc.discover_entrypoints("task-t1", project_path="/wt") == []


@pytest.mark.asyncio
async def test_discover_entrypoints_empty_on_exec_failure(fake_docker) -> None:  # noqa: ANN001
    fake_docker(_FakeDocker(responses={"exec": [(1, "", "no such container")]}))
    assert await wc.discover_entrypoints("task-t1", project_path="/wt") == []


# --------------------------------------------------------------------------- #
# sysbox runtime availability (gates the sysbox default → host fallback)       #
# --------------------------------------------------------------------------- #


@pytest.mark.asyncio
async def test_sysbox_runtime_available_true(fake_docker) -> None:  # noqa: ANN001
    fake_docker(_FakeDocker(responses={
        "info": [(0, '{"runc":{},"sysbox-runc":{"path":"/usr/bin/sysbox-runc"}}', "")],
        "image": [(0, "[{}]", "")],
    }))
    assert await wc.sysbox_runtime_available("ai-council-workspace:latest") is True


@pytest.mark.asyncio
async def test_sysbox_runtime_available_false_no_runtime(fake_docker) -> None:  # noqa: ANN001
    fake_docker(_FakeDocker(responses={"info": [(0, '{"runc":{}}', "")]}))
    assert await wc.sysbox_runtime_available("img") is False


@pytest.mark.asyncio
async def test_sysbox_runtime_available_false_no_image(fake_docker) -> None:  # noqa: ANN001
    fake_docker(_FakeDocker(responses={
        "info": [(0, '{"sysbox-runc":{}}', "")],
        "image": [(1, "", "No such image")],
    }))
    assert await wc.sysbox_runtime_available("img") is False


@pytest.mark.asyncio
async def test_sysbox_runtime_available_false_info_fails(fake_docker) -> None:  # noqa: ANN001
    fake_docker(_FakeDocker(responses={"info": [(1, "", "cannot connect to docker")]}))
    assert await wc.sysbox_runtime_available("img") is False


class TestStackBringUpDeadline:
    """Raising a cold compose stack is not "a docker CLI call".

    The warm-up exists precisely because a first `up` pulls AND builds — tens of
    minutes on a fresh stand. Capping it at the generic docker timeout made it cut
    its own work off mid-pull and report `ok=False`: a failure that was only a
    deadline. Observed 2026-08-01 (task 6422e11a), killed at exactly 600.0s with
    images still arriving.
    """

    def test_it_does_not_reuse_the_generic_docker_cap(self) -> None:
        from council_agent import workspace_container as wc

        assert (
            wc._STACK_UP_TIMEOUT_SECONDS  # noqa: SLF001
            > wc._DOCKER_TIMEOUT_SECONDS  # noqa: SLF001
        )

    def test_the_deadline_is_still_bounded(self) -> None:
        """Long, but a wedged bring-up must surface rather than hold a task slot
        forever."""
        from council_agent import workspace_container as wc

        assert wc._STACK_UP_TIMEOUT_SECONDS < 24 * 3600  # noqa: SLF001

    @pytest.mark.asyncio
    async def test_up_is_given_the_stack_deadline(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from council_agent import workspace_container as wc

        seen: dict[str, float] = {}

        async def _fake(*args: str, timeout: float = 0.0) -> tuple[int, str, str]:
            seen["timeout"] = timeout
            assert "workspace-env" in args
            return 0, "", ""

        monkeypatch.setattr(wc, "_docker", _fake)
        assert await wc.workspace_env_up("task-x", project_path="/p") is True
        assert seen["timeout"] == wc._STACK_UP_TIMEOUT_SECONDS  # noqa: SLF001


def test_the_hook_program_beside_the_package_is_mounted_where_the_task_s_settings_name_it(
    tmp_path: Path,
) -> None:
    """A task's settings register a hook on the program by its host path beside the package
    (``claude_bridge.task_settings._command``); the container sees it at that same path, read-only,
    or the hook is a missing command on every write (HK-3 plan, step 0d)."""
    hooks = tmp_path / "hooks"
    (hooks / "ai-council-conventions").mkdir(parents=True)
    (hooks / hooks_package.PROGRAM_DIR).mkdir()
    mounts = wc.build_mounts(
        worktree="/w", claude_home_dir="", task_claude_home_dir="",
        container_mcp_file="", mcp_mount_path="", hooks_dir=str(hooks / "ai-council-conventions"),
    )
    program_dir = str(hooks / hooks_package.PROGRAM_DIR)
    assert (program_dir, program_dir, True) in mounts
    assert task_settings.PROGRAM_DIR == hooks_package.PROGRAM_DIR, "both sides name one directory"


def test_a_package_without_the_program_beside_it_mounts_no_program(tmp_path: Path) -> None:
    hooks = tmp_path / "hooks"
    (hooks / "ai-council-conventions").mkdir(parents=True)
    mounts = wc.build_mounts(
        worktree="/w", claude_home_dir="", task_claude_home_dir="",
        container_mcp_file="", mcp_mount_path="", hooks_dir=str(hooks / "ai-council-conventions"),
    )
    assert [m for m in mounts if hooks_package.PROGRAM_DIR in m[0]] == []
    assert (str(hooks / "ai-council-conventions"),) * 2 + (True,) in mounts, "control: the package is mounted"
