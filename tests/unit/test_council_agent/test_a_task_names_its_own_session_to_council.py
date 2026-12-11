"""A workspace task names ONE session to Council — on its MCP calls and on its hooks' readings.

## The defect (ADR-098, plan item 8)

The worker `claude` runs inside the task's sysbox container. Its hooks report the branch beside
every file under the CLI's own session id; its MCP calls went out with a config rendered ONCE PER
VM, carrying no session at all. So a knowledge write from a task could never find its own tree's
reading by session and fell through to the per-project bucket — where two tasks of one project on
one VM, each on its own branch, are exactly the "Two different branches" refusal, and ONE other
task's reading is silently taken as this task's branch.

## The shape of the fix — the chat bridge's, not a new one

The task id is the spawner's name for the run, the way `ws_id` is for a chat:

    stand .claude/settings.json   env AI_COUNCIL_SPAWNER_SESSION_ID=<task_id>   -> hooks report under it too
    task container MCP config     X-AI-Council-Session-ID: <task_id>           -> calls ask under it
                                  X-AI-Council-Tree: <the stand's tree id>     -> a miss is refused, not borrowed

The tree id is the one the hook computes INSIDE the container, where the stand is mounted at the
path it has on the host (path parity) — so it is the digest of that path, and the gate below runs
the hook's own code to say so.

The config is rendered per task, inside the task's private claude home (ADR-084): it is deleted with
the task, and a sibling `task-<id>.<something>` in the work dir is the name shape the orphan sweep
once misread (ADR-092). That home is mounted READ-WRITE into the container, so whatever the worker
leaves under the config's name — a link, a FIFO, a hard link — must not steer the agent's write.

The VM agent does not depend on `ai-council-shared` (T3.5.a), so the names are literals there; the
gates below hold them to the shared constants.
"""

from __future__ import annotations

import json
import os
import stat
import threading
from pathlib import Path

import pytest
from ai_council_shared.mcp_config import (
    RUN_KIND_HEADER,
    RUN_KINDS,
    SESSION_ID_HEADER,
    SESSION_SOURCE_HEADER,
    SESSION_SOURCE_SPAWNER,
    SPAWNER_SESSION_ENV,
    TREE_HEADER,
)
from claude_bridge import task_settings
from council_agent import dispatcher as disp_mod
from council_agent import mcp_config as agent_mcp_config
from council_agent import workspace_container as wc
from council_agent.dispatcher import RpcDispatcher

from tests.unit.tree_identity import git_repo, hook_tree_id

_SRC = {"mcpServers": {"ai-council": {
    "type": "http",
    "url": "http://localhost:8090/mcp",
    "headers": {"Authorization": "Bearer vm-agent-jwt"},
}, "playwright": {"command": "playwright-mcp"}}}


@pytest.fixture
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Keep git from climbing out of the temporary directory into a repository around it."""
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    return tmp_path


def test_the_names_on_the_vm_are_the_names_the_server_reads() -> None:
    assert task_settings.SPAWNER_SESSION_ENV == SPAWNER_SESSION_ENV
    assert agent_mcp_config.SESSION_ID_HEADER == SESSION_ID_HEADER
    assert agent_mcp_config.TREE_HEADER == TREE_HEADER
    assert agent_mcp_config.SESSION_SOURCE_HEADER == SESSION_SOURCE_HEADER
    assert agent_mcp_config.SESSION_SOURCE_SPAWNER == SESSION_SOURCE_SPAWNER
    assert agent_mcp_config.RUN_KIND_HEADER == RUN_KIND_HEADER
    assert agent_mcp_config.RUN_KIND_TASK in RUN_KINDS


def test_the_stand_settings_name_the_task_as_the_spawner_session() -> None:
    doc = task_settings.build_task_settings_json(task_id="t-1", project_name="big-crm")
    assert doc["env"][SPAWNER_SESSION_ENV] == "t-1"


def test_a_stand_outside_a_task_names_no_spawner_session() -> None:
    doc = task_settings.build_task_settings_json(project_name="big-crm")
    assert SPAWNER_SESSION_ENV not in doc.get("env", {}), (
        "an empty value would read as 'the run called \"\"' rather than as no run"
    )


def _dispatcher(tmp_path: Path) -> RpcDispatcher:
    src = tmp_path / "mcp.json"
    src.write_text(json.dumps(_SRC))
    return RpcDispatcher(work_dir=tmp_path, mcp_config_path=str(src))


def _render(disp: RpcDispatcher, tmp_path: Path, task_id: str) -> Path:
    stand = tmp_path / f"task-{task_id}"
    return Path(disp._render_container_mcp(task_id, worktree=str(stand)))  # noqa: SLF001


def _council_entry(path: Path) -> dict[str, object]:
    return json.loads(path.read_text())["mcpServers"]["ai-council"]


def test_each_task_gets_its_own_config_naming_its_session(tmp_path: Path) -> None:
    disp = _dispatcher(tmp_path)

    first = _render(disp, tmp_path, "t1")
    second = _render(disp, tmp_path, "t2")

    assert first != second
    assert first.parent == tmp_path / "task-t1.claude", "inside the task's private home"
    one = _council_entry(first)["headers"]
    two = _council_entry(second)["headers"]
    assert one[SESSION_ID_HEADER] == "t1"  # type: ignore[index]
    assert one[SESSION_SOURCE_HEADER] == SESSION_SOURCE_SPAWNER, (  # type: ignore[index]
        "the task named its run itself; there is no session bridge in a task to install"
    )
    assert two[SESSION_ID_HEADER] == "t2"  # type: ignore[index]
    assert one[RUN_KIND_HEADER] == "task", "a workspace task says what kind of run it is"  # type: ignore[index]
    assert one[TREE_HEADER] != two[TREE_HEADER], "two stands are two trees"  # type: ignore[index]
    assert "Authorization" not in one, (  # type: ignore[operator]
        "the machine's credential is not a task's: until Council vouches for the task's owner the copy carries none "
        "(RN-3.1; test_a_task_acts_as_its_owner_on_the_agent.py holds the owner's token)"
    )
    assert "host.docker.internal" in str(_council_entry(first)["url"]), "control: the egress rewrite"
    assert stat.S_IMODE(first.stat().st_mode) == 0o640, "it holds the owner's token once Council gives it"
    other = json.loads(first.read_text())["mcpServers"]["playwright"]
    assert "headers" not in other, "only the ai-council server is named"


def test_the_tree_is_the_one_the_hook_names_for_the_stand(isolated: Path) -> None:
    """Path parity: inside the container the stand sits at its host path, so the hook's
    `git rev-parse --show-toplevel` prints that path — and hashes it the way this road must."""
    stand = git_repo(isolated / "task-t1")
    disp = _dispatcher(isolated)

    rendered = Path(disp._render_container_mcp("t1", worktree=str(stand)))  # noqa: SLF001

    from_hook = hook_tree_id(stand)
    assert len(from_hook) == 16, f"control: the hook named no tree ({from_hook!r})"
    assert _council_entry(rendered)["headers"][TREE_HEADER] == from_hook  # type: ignore[index]


def test_the_tree_is_the_mount_path_not_the_host_resolution(isolated: Path) -> None:
    """The container never sees a host symlink above the stand: it is mounted at the literal path.
    Resolving on the host would hash a path the hook inside never prints."""
    real = git_repo(isolated / "real" / "task-t1")
    work_dir = isolated / "work"
    work_dir.symlink_to(real.parent)

    assert agent_mcp_config.tree_id(str(work_dir / "task-t1")) != hook_tree_id(real), (
        "the agent hashed the host's resolution of the link, a path the container never prints"
    )
    assert agent_mcp_config.tree_id(str(work_dir / "task-t1") + "/") == agent_mcp_config.tree_id(
        str(work_dir / "task-t1"),
    ), "a spelling docker cleans is the same mount path"


def test_the_host_config_is_left_without_a_session(tmp_path: Path) -> None:
    """Rendering a task's copy never writes into the agent's own config, which is not a task's session."""
    disp = _dispatcher(tmp_path)
    _render(disp, tmp_path, "t1")

    source = json.loads((tmp_path / "mcp.json").read_text())["mcpServers"]["ai-council"]
    assert SESSION_ID_HEADER not in source.get("headers", {})
    assert TREE_HEADER not in source.get("headers", {})


def _planted(tmp_path: Path, task_id: str = "t1") -> Path:
    home = wc.task_claude_home(tmp_path, task_id)
    home.mkdir(parents=True)
    return home / wc.TASK_MCP_CONFIG_FILENAME


def test_a_link_the_worker_left_is_not_written_through(tmp_path: Path) -> None:
    """The home is the container's /root/.claude, writable by its root. A link planted under the
    config's name would have the agent overwrite whatever host file it names, as the agent's user."""
    outside = tmp_path / "agent-own-file"
    outside.write_text("precious")
    _planted(tmp_path).symlink_to(outside)

    rendered = _render(_dispatcher(tmp_path), tmp_path, "t1")

    assert outside.read_text() == "precious"
    assert not rendered.is_symlink()
    assert _council_entry(rendered)["headers"][SESSION_ID_HEADER] == "t1"  # type: ignore[index]


def test_a_hard_link_the_worker_left_does_not_carry_the_credential_out(tmp_path: Path) -> None:
    """A hard link to a file in the stand would put the JWT into the worktree a person pushes."""
    stand = tmp_path / "task-t1"
    stand.mkdir()
    tracked = stand / "notes.md"
    tracked.write_text("mine")
    os.link(tracked, _planted(tmp_path))

    rendered = _render(_dispatcher(tmp_path), tmp_path, "t1")

    assert tracked.read_text() == "mine"
    assert SESSION_ID_HEADER in rendered.read_text(), "control: the config itself was written"


def test_a_fifo_the_worker_left_does_not_hang_the_agent(tmp_path: Path) -> None:
    """An open-for-write on a FIFO waits for a reader — and with it the agent's event loop."""
    fifo = _planted(tmp_path)
    os.mkfifo(fifo)
    disp = _dispatcher(tmp_path)
    outcome: list[str] = []

    worker = threading.Thread(
        target=lambda: outcome.append(disp._render_container_mcp("t1", worktree=str(tmp_path / "task-t1"))),  # noqa: SLF001
        daemon=True,
    )
    worker.start()
    worker.join(timeout=10)
    if worker.is_alive():
        # Release the blocked open so the thread does not outlive the test, then fail.
        os.close(os.open(fifo, os.O_RDONLY | os.O_NONBLOCK))
        worker.join(timeout=5)
        pytest.fail("rendering the task's MCP config blocked on a FIFO left in the task home")

    assert outcome and outcome[0], "the config was still rendered, as a regular file"
    assert stat.S_ISREG(Path(outcome[0]).lstat().st_mode)


@pytest.mark.asyncio
async def test_the_task_container_mounts_its_own_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    ensured: list[dict[str, object]] = []

    async def ensure(task_id: str, **kwargs: object) -> str:
        ensured.append(kwargs)
        return f"task-{task_id}"

    async def ready(name: str, **_kw: object) -> bool:  # noqa: ARG001
        return True

    async def probe(name: str, url: str, **_kw: object) -> str:  # noqa: ARG001
        return "406"

    monkeypatch.setattr(disp_mod.wc, "ensure_task_container", ensure)
    monkeypatch.setattr(disp_mod.wc, "wait_inner_dockerd_ready", ready)
    monkeypatch.setattr(disp_mod.wc, "probe_url_from_container", probe)
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    monkeypatch.setattr(disp_mod.Path, "home", lambda: home)
    src = tmp_path / "mcp.json"
    src.write_text(json.dumps(_SRC))
    stand = tmp_path / "task-t1"
    stand.mkdir()
    disp = RpcDispatcher(
        work_dir=tmp_path, workspace_container_mode="sysbox", workspace_image="img",
        mcp_config_path=str(src),
    )

    await disp._setup_task_session(task_id="t1", stand_path=stand)  # noqa: SLF001

    mounts = ensured[0]["mounts"]
    over_the_agent_path = [m for m in mounts if m[1] == str(src)]  # type: ignore[union-attr]
    assert len(over_the_agent_path) == 1, mounts
    mounted = json.loads(Path(over_the_agent_path[0][0]).read_text())
    headers = mounted["mcpServers"]["ai-council"]["headers"]
    assert headers[SESSION_ID_HEADER] == "t1"
    assert headers[TREE_HEADER] == agent_mcp_config.tree_id(str(stand)), "the path it is mounted at"
