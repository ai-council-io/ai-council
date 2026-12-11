"""A task's hooks reach mcp-server at the endpoint its worker dials (HK-1.2).

Since HK-1.2 the two rules hooks have the project rules rendered by mcp-server
(`<AI_COUNCIL_MCP_URL>/hooks/project-rules`). A task's hooks see only the stand's
`.claude/settings.json` env, and a hook with no `AI_COUNCIL_MCP_URL` falls back to its
config.json `mcp_url` — the Council host's own `localhost:8090`, which from a task on a VM, or
inside its Model B container, is nothing at all. So the stand's env carries the endpoint this
agent registered for its worker: inside a container the loopback-rewritten one, the same address
the worker's own MCP copy names. The expected value is read off that copy, not restated here.

What it does not see: whether mcp-server answers there (the hooks' tests and the route's tests),
and a VM whose agent has no MCP config at all — its worker has no Council either.
"""

from __future__ import annotations

import json
from pathlib import Path

import council_agent.dispatcher as disp_mod
import pytest
from claude_bridge.task_settings import HookEndpoints, build_task_settings_json
from council_agent.dispatcher import RpcDispatcher

_SRC = {"mcpServers": {"ai-council": {
    "type": "http",
    "url": "http://localhost:8090/mcp",
    "headers": {"Authorization": "Bearer vm-agent-jwt"},
}}}


def _stand_env(stand: Path) -> dict[str, str]:
    return json.loads((stand / ".claude" / "settings.json").read_text())["env"]


@pytest.fixture
def agent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, object]:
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
    return {"ensured": ensured, "src": src, "stand": stand, "work_dir": tmp_path}


@pytest.mark.asyncio
async def test_inside_its_container_the_hooks_get_the_endpoint_the_worker_s_copy_names(
    agent: dict[str, object],
) -> None:
    src, stand = agent["src"], agent["stand"]
    disp = RpcDispatcher(
        work_dir=agent["work_dir"], workspace_container_mode="sysbox", workspace_image="img",  # type: ignore[arg-type]
        mcp_config_path=str(src),
    )

    await disp._setup_task_session(task_id="t1", stand_path=stand)  # type: ignore[arg-type]  # noqa: SLF001

    (mounts,) = [e["mounts"] for e in agent["ensured"]]  # type: ignore[union-attr]
    (copy,) = [m[0] for m in mounts if m[1] == str(src)]  # type: ignore[union-attr]
    dialled = json.loads(Path(copy).read_text())["mcpServers"]["ai-council"]["url"]
    assert dialled != _SRC["mcpServers"]["ai-council"]["url"], "control: the copy is rewritten"
    assert _stand_env(stand)["AI_COUNCIL_MCP_URL"] == dialled  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_on_the_host_the_hooks_get_the_endpoint_the_agent_registered(
    agent: dict[str, object],
) -> None:
    stand = agent["stand"]
    disp = RpcDispatcher(work_dir=agent["work_dir"], mcp_config_path=str(agent["src"]))  # type: ignore[arg-type]

    await disp._setup_task_session(task_id="t1", stand_path=stand)  # type: ignore[arg-type]  # noqa: SLF001

    assert _stand_env(stand)["AI_COUNCIL_MCP_URL"] == "http://localhost:8090/mcp"  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_an_agent_without_an_mcp_config_stamps_no_endpoint(agent: dict[str, object]) -> None:
    stand = agent["stand"]
    disp = RpcDispatcher(work_dir=agent["work_dir"], mcp_config_path="")  # type: ignore[arg-type]

    await disp._setup_task_session(task_id="t1", stand_path=stand)  # type: ignore[arg-type]  # noqa: SLF001

    env = _stand_env(stand)  # type: ignore[arg-type]
    assert "AI_COUNCIL_MCP_URL" not in env
    assert env["AI_COUNCIL_TASK_ID"] == "t1", "control: the stand's env was written"


def test_each_endpoint_lands_under_the_name_the_hooks_read() -> None:
    env = build_task_settings_json(
        endpoints=HookEndpoints(api_url="http://host.docker.internal:8000",
                                mcp_url="http://host.docker.internal:8090/mcp"),
    )["env"]
    assert env == {"AI_COUNCIL_URL": "http://host.docker.internal:8000",
                   "AI_COUNCIL_MCP_URL": "http://host.docker.internal:8090/mcp"}
    assert "env" not in build_task_settings_json(endpoints=HookEndpoints())


def test_the_hooks_read_the_endpoints_under_those_names() -> None:
    """The other side of the seam: the names stamped are the ones the hook program reads — the MCP
    endpoint in `project::mcp_endpoint`, the gateway's in the address `Config::load` resolves
    (`Installed::api_url`: the variable first, then the install's address, then the file)."""
    src = Path(__file__).resolve().parents[3] / "council-hooks" / "src"
    project = (src / "project.rs").read_text(encoding="utf-8")
    body = project[project.index("pub fn mcp_endpoint("):]
    assert '.get("AI_COUNCIL_MCP_URL")' in body[:body.index("\n}\n")]
    config = (src / "config.rs").read_text(encoding="utf-8")
    api_url = config[config.index("fn api_url("):]
    assert '.get("AI_COUNCIL_URL")' in api_url[:api_url.index("\n    }\n")]
