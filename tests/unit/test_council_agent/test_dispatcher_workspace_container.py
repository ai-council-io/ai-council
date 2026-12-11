"""Dispatcher wiring for Model B per-task sysbox containers.

Monkeypatches the ``workspace_container`` (``wc``) module the dispatcher calls,
so these run with no real docker. Asserts: container start on setup, ExecTarget
threaded into the runner, container teardown on delete, orphan reap on recovery,
and that HOST mode (default) does none of it.
"""
from __future__ import annotations

import json
import stat
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from claude_bridge.config import BridgeSettings
from council_agent import dispatcher as disp_mod
from council_agent.dispatcher import RpcDispatcher


class _RecordingWC:
    """Captures the wc calls the dispatcher makes."""

    def __init__(self, probe_result: str = "406") -> None:
        self.ensured: list[dict[str, Any]] = []
        self.waited: list[str] = []
        self.torn_down: list[str] = []
        self.orphans: list[str] = []
        self.probed: list[tuple[str, str]] = []
        self.probe_result = probe_result

    async def ensure_task_container(self, task_id: str, **kwargs: Any) -> str:
        self.ensured.append({"task_id": task_id, **kwargs})
        return f"task-{task_id}"

    async def probe_url_from_container(self, name: str, url: str, **_kw: Any) -> str:
        self.probed.append((name, url))
        return self.probe_result

    async def wait_inner_dockerd_ready(self, name: str, **_kw: Any) -> bool:
        self.waited.append(name)
        return True

    async def teardown_task_container(self, name: str) -> bool:
        self.torn_down.append(name)
        return True

    async def list_orphan_task_containers(self) -> list[str]:
        return list(self.orphans)


def _install_wc(monkeypatch: pytest.MonkeyPatch, rec: _RecordingWC) -> None:
    monkeypatch.setattr(disp_mod.wc, "ensure_task_container", rec.ensure_task_container)
    monkeypatch.setattr(disp_mod.wc, "wait_inner_dockerd_ready", rec.wait_inner_dockerd_ready)
    monkeypatch.setattr(disp_mod.wc, "teardown_task_container", rec.teardown_task_container)
    monkeypatch.setattr(disp_mod.wc, "list_orphan_task_containers", rec.list_orphan_task_containers)
    monkeypatch.setattr(disp_mod.wc, "probe_url_from_container", rec.probe_url_from_container)
    # container_name_for stays real (deterministic task-<id>).


@pytest.mark.asyncio
class TestSysboxWiring:
    async def test_setup_starts_container_with_worktree_mount(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        rec = _RecordingWC()
        _install_wc(monkeypatch, rec)
        stand = tmp_path / "task-t1"
        stand.mkdir()

        disp = RpcDispatcher(
            work_dir=tmp_path, workspace_container_mode="sysbox",
            workspace_image="ai-council-workspace:dev",
        )
        await disp._setup_task_session(task_id="t1", stand_path=stand)  # noqa: SLF001

        assert len(rec.ensured) == 1
        call = rec.ensured[0]
        assert call["task_id"] == "t1"
        assert call["image"] == "ai-council-workspace:dev"
        # Worktree mounted at the SAME absolute path (path-parity).
        assert (str(stand), str(stand), False) in call["mounts"]
        # Readiness was awaited for the started container.
        assert rec.waited == ["task-t1"]

    async def test_host_creds_reachable_even_without_creds_file(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Mount the host ~/.claude when the DIR exists even if the creds FILE
        is absent — a container created BEFORE sign-in must still pick up the
        creds a later host-side ``claude auth login`` (chat-link re-auth)
        writes into that dir. Regression for: task created while creds were
        deleted → worker never sees the post-login creds.

        It lands at ``/root/.claude-host`` now, not as the agent's home: the
        task's home is its own, and only the credentials are shared (ADR-084).
        """
        rec = _RecordingWC()
        _install_wc(monkeypatch, rec)
        home = tmp_path / "home"
        (home / ".claude").mkdir(parents=True)  # dir exists, but NO .credentials.json
        monkeypatch.setattr(disp_mod.Path, "home", lambda: home)
        stand = tmp_path / "task-t2"
        stand.mkdir()

        disp = RpcDispatcher(
            work_dir=tmp_path, workspace_container_mode="sysbox",
            workspace_image="ai-council-workspace:dev",
        )
        await disp._setup_task_session(task_id="t2", stand_path=stand)  # noqa: SLF001

        call = rec.ensured[0]
        assert (
            str(home / ".claude"),
            disp_mod.wc.CLAUDE_HOST_HOME_MOUNT,
            False,
        ) in call["mounts"]
        # And the agent's own home is this task's private directory.
        private = [
            src for src, dst, _ro in call["mounts"]
            if dst == disp_mod.wc.CLAUDE_HOME_MOUNT
        ]
        assert private == [str(tmp_path / "task-t2.claude")]
        assert (tmp_path / "task-t2.claude" / ".credentials.json").is_symlink()

    async def test_two_tasks_do_not_share_a_claude_home(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The incident, as an assertion on the dispatcher's own wiring.

        Two tasks set up on one agent must not be handed the same
        ``/root/.claude``. When they were, an agent that had lost its session
        read a neighbour's plan out of the shared ``plans/`` and built that
        task's feature instead of its own.
        """
        rec = _RecordingWC()
        _install_wc(monkeypatch, rec)
        home = tmp_path / "home"
        (home / ".claude").mkdir(parents=True)
        (home / ".claude" / ".credentials.json").write_text("token")
        monkeypatch.setattr(disp_mod.Path, "home", lambda: home)
        for task_id in ("t-a", "t-b"):
            (tmp_path / f"task-{task_id}").mkdir()

        disp = RpcDispatcher(
            work_dir=tmp_path, workspace_container_mode="sysbox",
            workspace_image="ai-council-workspace:dev",
        )
        for task_id in ("t-a", "t-b"):
            await disp._setup_task_session(  # noqa: SLF001
                task_id=task_id, stand_path=tmp_path / f"task-{task_id}",
            )

        homes = [
            next(
                src for src, dst, _ro in call["mounts"]
                if dst == disp_mod.wc.CLAUDE_HOME_MOUNT
            )
            for call in rec.ensured
        ]
        assert len(homes) == 2
        assert homes[0] != homes[1]

    async def test_runner_gets_exec_target_in_sysbox(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        captured: dict[str, Any] = {}

        def _fake_build(**kwargs: Any) -> tuple[Any, None]:
            captured.update(kwargs)
            return MagicMock(name="runner"), None

        monkeypatch.setattr(disp_mod, "build_runner_for_workspace", _fake_build)

        disp = RpcDispatcher(work_dir=tmp_path, workspace_container_mode="sysbox")
        disp.get_or_create_task_runner(
            task_id="t1", provider="claude-code", model="", settings=BridgeSettings(),
        )
        target = captured["process"].exec_target
        assert target is not None
        assert target.container_name == "task-t1"

    async def test_runner_no_exec_target_in_host_mode(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        captured: dict[str, Any] = {}

        def _fake_build(**kwargs: Any) -> tuple[Any, None]:
            captured.update(kwargs)
            return MagicMock(name="runner"), None

        monkeypatch.setattr(disp_mod, "build_runner_for_workspace", _fake_build)

        disp = RpcDispatcher(work_dir=tmp_path)  # default host mode
        disp.get_or_create_task_runner(
            task_id="t1", provider="claude-code", model="", settings=BridgeSettings(),
        )
        assert captured["process"].exec_target is None

    async def test_teardown_removes_container(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        rec = _RecordingWC()
        _install_wc(monkeypatch, rec)
        disp = RpcDispatcher(work_dir=tmp_path, workspace_container_mode="sysbox")
        await disp._teardown_task_session("t1")  # noqa: SLF001
        assert rec.torn_down == ["task-t1"]

    async def test_host_mode_setup_starts_no_container(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        rec = _RecordingWC()
        _install_wc(monkeypatch, rec)
        stand = tmp_path / "task-t1"
        stand.mkdir()
        disp = RpcDispatcher(work_dir=tmp_path)  # host mode
        await disp._setup_task_session(task_id="t1", stand_path=stand)  # noqa: SLF001
        await disp._teardown_task_session("t1")  # noqa: SLF001
        assert rec.ensured == []
        assert rec.torn_down == []

    async def test_recovery_reaps_orphan_container_without_worktree(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        rec = _RecordingWC()
        # 'gone' has no worktree dir → orphan; 'live' has one → kept.
        rec.orphans = ["gone", "live"]
        _install_wc(monkeypatch, rec)
        (tmp_path / "task-live").mkdir()

        disp = RpcDispatcher(work_dir=tmp_path, workspace_container_mode="sysbox")
        await disp.recover_task_sessions_on_startup()

        assert rec.torn_down == ["task-gone"]  # only the orphan reaped


class TestContainerCouncilApiUrl:
    """Egress URL the in-container convention hooks get stamped into settings (`_task_hook_urls`)."""

    def _write_cfg(self, conv: Path, api_url: str) -> str:
        conv.mkdir(parents=True, exist_ok=True)
        (conv / "config.json").write_text(json.dumps({"api_url": api_url}))
        return str(conv)

    @staticmethod
    def _api_url(conv: str) -> str:
        return disp_mod._task_hook_urls(conv, "", sysbox=True)[0]  # noqa: SLF001

    def test_loopback_url_is_rewritten(self, tmp_path: Path) -> None:
        conv = self._write_cfg(tmp_path / "hooks", "http://localhost:8000")
        assert self._api_url(conv) == "http://host.docker.internal:8000"

    def test_nonloopback_url_is_not_stamped(self, tmp_path: Path) -> None:
        # Remote Council: hooks' own config.json already has the right host, so
        # nothing is injected (rewrite is a no-op).
        conv = self._write_cfg(tmp_path / "hooks", "https://council.example.com:8000")
        assert self._api_url(conv) == ""

    def test_missing_config_is_not_stamped(self, tmp_path: Path) -> None:
        (tmp_path / "hooks").mkdir()
        assert self._api_url(str(tmp_path / "hooks")) == ""

    def test_malformed_config_is_not_stamped(self, tmp_path: Path) -> None:
        conv = tmp_path / "hooks"
        conv.mkdir()
        (conv / "config.json").write_text("{not json")
        assert self._api_url(str(conv)) == ""

    def test_host_mode_stamps_no_rest_base(self, tmp_path: Path) -> None:
        conv = self._write_cfg(tmp_path / "hooks", "http://localhost:8000")
        assert disp_mod._task_hook_urls(conv, "", sysbox=False)[0] == ""  # noqa: SLF001


# ---------------------------------------------------------------------------
# Namespace parity: the container must resolve Council the way the HOST does
# ---------------------------------------------------------------------------
def _sysbox_stand(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    mcp_url: str = "",
    api_url: str = "",
) -> tuple[Path, RpcDispatcher]:
    """A sysbox dispatcher with a fake agent home, mcp.json and hooks config."""
    home = tmp_path / "home"
    conv = home / ".claude" / "hooks" / "ai-council-conventions"
    conv.mkdir(parents=True)
    if api_url:
        (conv / "config.json").write_text(json.dumps({"api_url": api_url}))
    monkeypatch.setattr(disp_mod.Path, "home", lambda: home)

    mcp_path = tmp_path / "mcp.json"
    if mcp_url:
        mcp_path.write_text(json.dumps({"mcpServers": {"ai-council": {"url": mcp_url}}}))

    stand = tmp_path / "task-t1"
    stand.mkdir()
    disp = RpcDispatcher(
        work_dir=tmp_path, workspace_container_mode="sysbox",
        workspace_image="img", mcp_config_path=str(mcp_path) if mcp_url else "",
    )
    return stand, disp


class TestContainerMcpCopyKeepsTheCredentialPrivate:
    """It carries the same VM-agent JWT as its source, so it gets the same mode.

    Observed on a live VM 2026-08-17: mcp.json 0640, mcp.json.container.json 0644
    — identical bytes, identical Bearer line, one of them world-readable, because
    ``write_text`` creates under the umask. The copy is per task now (ADR-098), in
    the task's home, and the property has to hold there too.
    """

    def _render(self, tmp_path: Path) -> Path:
        src = tmp_path / "mcp.json"
        src.write_text(json.dumps({"mcpServers": {"ai-council": {
            "url": "http://localhost:8090/mcp",
            "headers": {"Authorization": "Bearer secret"},
        }}}))
        disp = RpcDispatcher(work_dir=tmp_path, mcp_config_path=str(src))
        return Path(disp._render_container_mcp("t1", worktree=str(tmp_path / "task-t1")))  # noqa: SLF001

    def test_a_fresh_copy_is_not_world_readable(self, tmp_path: Path) -> None:
        assert stat.S_IMODE(self._render(tmp_path).stat().st_mode) == 0o640

    def test_a_copy_left_open_is_tightened(self, tmp_path: Path) -> None:
        # The open's mode only applies to a file it creates; an existing copy keeps its own.
        home = tmp_path / "task-t1.claude"
        home.mkdir()
        stale = home / "ai-council-mcp.json"
        stale.write_text("{}")
        stale.chmod(0o644)

        rendered = self._render(tmp_path)

        assert rendered == stale, "control: the render reused the copy rather than making another"
        assert stat.S_IMODE(rendered.stat().st_mode) == 0o640

    def test_the_rewrite_still_happens(self, tmp_path: Path) -> None:
        assert "host.docker.internal" in self._render(tmp_path).read_text()


@pytest.mark.asyncio
class TestCouncilNamespaceParity:
    async def test_hosts_own_answers_are_carried_into_the_container(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The mentor runs on the VM host and the worker in the container; when a
        Council NAME resolves differently across that boundary the worker loses
        the knowledge base while the mentor keeps it. Mirror the host's answer."""
        rec = _RecordingWC()
        _install_wc(monkeypatch, rec)
        monkeypatch.setattr(
            disp_mod.workspace_egress, "resolve_on_host",
            lambda host: {"council.example": "192.168.56.104"}.get(host),
        )
        stand, disp = _sysbox_stand(
            tmp_path, monkeypatch,
            mcp_url="https://council.example/mcp",
            api_url="https://council.example",
        )

        await disp._setup_task_session(task_id="t1", stand_path=stand)  # noqa: SLF001

        hosts = rec.ensured[0]["extra_hosts"]
        assert "council.example:192.168.56.104" in hosts
        # And the alias the loopback rewrite emits, which Linux does not provide.
        assert "host.docker.internal:host-gateway" in hosts

    async def test_gateway_alias_is_wired_even_with_no_council_names(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        rec = _RecordingWC()
        _install_wc(monkeypatch, rec)
        stand, disp = _sysbox_stand(tmp_path, monkeypatch)

        await disp._setup_task_session(task_id="t1", stand_path=stand)  # noqa: SLF001

        assert rec.ensured[0]["extra_hosts"] == ["host.docker.internal:host-gateway"]

    async def test_the_probed_url_is_the_one_the_worker_will_dial(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # The CONTAINER copy is what --mcp-config resolves to, so a loopback URL
        # must be probed after the rewrite, not before.
        rec = _RecordingWC()
        _install_wc(monkeypatch, rec)
        stand, disp = _sysbox_stand(
            tmp_path, monkeypatch, mcp_url="http://localhost:8090/mcp",
        )

        await disp._setup_task_session(task_id="t1", stand_path=stand)  # noqa: SLF001

        assert rec.probed == [("task-t1", "http://host.docker.internal:8090/mcp")]

    async def test_an_unreachable_council_is_reported_not_raised(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """The whole point: the stand says so where the stand is built, instead of
        leaving one 'ai-council (failed)' line in the chat to be reverse-engineered."""
        rec = _RecordingWC(probe_result="")
        _install_wc(monkeypatch, rec)
        stand, disp = _sysbox_stand(
            tmp_path, monkeypatch, mcp_url="http://council.example:8090/mcp",
        )

        await disp._setup_task_session(task_id="t1", stand_path=stand)  # noqa: SLF001

        assert rec.ensured, "an unreachable Council must not cost the task its stand"
        logged = capsys.readouterr().out
        assert "UNREACHABLE" in logged
        # Naming the URL is the point — that is the fact the investigation needed.
        assert "http://council.example:8090/mcp" in logged

    async def test_a_probe_that_blows_up_never_breaks_setup(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        rec = _RecordingWC()
        _install_wc(monkeypatch, rec)

        async def _boom(*_a: Any, **_kw: Any) -> str:
            raise RuntimeError("docker gone")

        monkeypatch.setattr(disp_mod.wc, "probe_url_from_container", _boom)
        stand, disp = _sysbox_stand(
            tmp_path, monkeypatch, mcp_url="https://council.example/mcp",
        )

        await disp._setup_task_session(task_id="t1", stand_path=stand)  # noqa: SLF001

        assert rec.ensured

    async def test_host_mode_resolves_nothing(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        rec = _RecordingWC()
        _install_wc(monkeypatch, rec)
        stand, _ = _sysbox_stand(tmp_path, monkeypatch, mcp_url="https://c.example/mcp")
        disp = RpcDispatcher(work_dir=tmp_path)  # host mode (default)

        await disp._setup_task_session(task_id="t1", stand_path=stand)  # noqa: SLF001

        assert rec.ensured == []
        assert rec.probed == []


# ---------------------------------------------------------------------------
# Stand reclaim: empty the worktree from INSIDE, before the container is gone
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestReclaimStandFromInside:
    """The worker runs as root inside the container while the stand is bind-mounted
    in, so its pnpm store / Playwright profile / git objects are root-owned on the
    host and the unprivileged agent can never unlink them. Measured 2026-07-27:
    four stands survived deletion, 1.2 GB, up to 56 148 root-owned files each."""

    @staticmethod
    def _fake_docker(calls: list[tuple[str, ...]], rc: int = 0, err: str = ""):  # noqa: ANN205
        async def _docker(*args: str, timeout: float = 0):  # noqa: ANN202, ARG001
            calls.append(args)
            if args[0] == "inspect":
                return 0, "running\n", ""
            return rc, "", err
        return _docker

    async def test_deletes_contents_inside_the_container(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        calls: list[tuple[str, ...]] = []
        monkeypatch.setattr(disp_mod.wc, "_docker", self._fake_docker(calls))
        ok = await disp_mod.wc.reclaim_stand_from_inside(
            "11111111-2222-3333-4444-555555555555",
            "/var/lib/council-agent/dev/task-11111111-2222-3333-4444-555555555555",
        )
        assert ok is True
        exec_call = next(c for c in calls if c[0] == "exec")
        assert exec_call[1] == "task-11111111-2222-3333-4444-555555555555"
        # -mindepth 1 leaves the bind-mount point itself in place.
        assert exec_call[2:] == (
            "find",
            "/var/lib/council-agent/dev/task-11111111-2222-3333-4444-555555555555",
            "-mindepth", "1", "-delete",
        )

    async def test_refuses_a_path_that_is_not_this_task_s_stand(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A root shell must never be handed an arbitrary path."""
        calls: list[tuple[str, ...]] = []
        monkeypatch.setattr(disp_mod.wc, "_docker", self._fake_docker(calls))
        for bad in ("/", "/var/lib/council-agent/dev", "/etc",
                    "/var/lib/council-agent/dev/task-other-task",
                    "relative/task-11111111-2222-3333-4444-555555555555"):
            assert await disp_mod.wc.reclaim_stand_from_inside(
                "11111111-2222-3333-4444-555555555555", bad,
            ) is False
        assert calls == []

    async def test_refuses_an_invalid_task_id(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        calls: list[tuple[str, ...]] = []
        monkeypatch.setattr(disp_mod.wc, "_docker", self._fake_docker(calls))
        assert await disp_mod.wc.reclaim_stand_from_inside(
            "../../etc", "/var/lib/council-agent/dev/task-../../etc",
        ) is False
        assert calls == []

    async def test_no_container_means_nothing_to_reclaim(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Host mode, or already torn down: the caller's rmtree is the cleanup,
        and it suffices whenever nothing ran as root."""
        async def _docker(*args: str, timeout: float = 0):  # noqa: ANN202, ARG001
            return 1, "", "No such object"
        monkeypatch.setattr(disp_mod.wc, "_docker", _docker)
        assert await disp_mod.wc.reclaim_stand_from_inside(
            "11111111-2222-3333-4444-555555555555",
            "/var/lib/council-agent/dev/task-11111111-2222-3333-4444-555555555555",
        ) is False

    async def test_a_failing_reclaim_never_raises(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """An unreclaimed stand costs disk; it must never block the user's delete."""
        calls: list[tuple[str, ...]] = []
        monkeypatch.setattr(
            disp_mod.wc, "_docker", self._fake_docker(calls, rc=1, err="find: cannot delete"),
        )
        assert await disp_mod.wc.reclaim_stand_from_inside(
            "11111111-2222-3333-4444-555555555555",
            "/var/lib/council-agent/dev/task-11111111-2222-3333-4444-555555555555",
        ) is False

    async def test_a_timeout_never_raises(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        async def _docker(*args: str, timeout: float = 0):  # noqa: ANN202, ARG001
            if args[0] == "inspect":
                return 0, "running\n", ""
            raise TimeoutError
        monkeypatch.setattr(disp_mod.wc, "_docker", _docker)
        assert await disp_mod.wc.reclaim_stand_from_inside(
            "11111111-2222-3333-4444-555555555555",
            "/var/lib/council-agent/dev/task-11111111-2222-3333-4444-555555555555",
        ) is False


@pytest.mark.asyncio
class TestTeardownReclaimOrdering:
    """Reclaim is opt-in and must run BEFORE the container is torn down."""

    @staticmethod
    def _record(monkeypatch: pytest.MonkeyPatch) -> list[str]:
        order: list[str] = []

        async def _reclaim(task_id: str, stand_path: str, **kw: Any) -> bool:  # noqa: ARG001
            order.append("reclaim")
            return True

        async def _teardown(name: str) -> None:  # noqa: ARG001
            order.append("teardown")

        monkeypatch.setattr(disp_mod.wc, "reclaim_stand_from_inside", _reclaim)
        monkeypatch.setattr(disp_mod.wc, "teardown_task_container", _teardown)
        return order

    async def test_reclaim_runs_before_teardown(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
    ) -> None:
        """Once the container is gone, so is the root privilege that can unlink
        the worker's files — the stand would then leak forever."""
        order = self._record(monkeypatch)
        disp = RpcDispatcher(work_dir=tmp_path, workspace_container_mode="sysbox")
        await disp._teardown_task_session("t-1", reclaim_stand=True)
        assert order == ["reclaim", "teardown"]

    async def test_shutdown_does_not_reclaim(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
    ) -> None:
        """Default False: an agent restart must leave every stand intact."""
        order = self._record(monkeypatch)
        disp = RpcDispatcher(work_dir=tmp_path, workspace_container_mode="sysbox")
        await disp._teardown_task_session("t-1")
        assert order == ["teardown"]

    async def test_a_failing_reclaim_still_tears_the_container_down(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
    ) -> None:
        """Otherwise a reclaim bug would strand the container too — leaking the
        inner dockerd and every stack the worker started."""
        order: list[str] = []

        async def _reclaim(task_id: str, stand_path: str, **kw: Any) -> bool:  # noqa: ARG001
            order.append("reclaim")
            raise RuntimeError("docker daemon unreachable")

        async def _teardown(name: str) -> None:  # noqa: ARG001
            order.append("teardown")

        monkeypatch.setattr(disp_mod.wc, "reclaim_stand_from_inside", _reclaim)
        monkeypatch.setattr(disp_mod.wc, "teardown_task_container", _teardown)
        disp = RpcDispatcher(work_dir=tmp_path, workspace_container_mode="sysbox")
        await disp._teardown_task_session("t-1", reclaim_stand=True)
        assert order == ["reclaim", "teardown"]

    async def test_host_mode_touches_neither(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
    ) -> None:
        order = self._record(monkeypatch)
        disp = RpcDispatcher(work_dir=tmp_path, workspace_container_mode="host")
        await disp._teardown_task_session("t-1", reclaim_stand=True)
        assert order == []
