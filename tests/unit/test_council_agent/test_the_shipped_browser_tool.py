"""The agent writes its own ``playwright`` MCP entry when the install ships the browser (RN-5.4, RN-7.1).

The browser, its launcher and the chromium it starts come in host-runtime, on the Council host and
on a developer VM alike, and the unit tells the agent where through two settings. The entry then
belongs to the agent — created when missing, pointed back at the shipped files when it drifts —
and never names ``npx``, which fetches from the registry even when the package is installed. A task
CONTAINER runs another filesystem, the workspace image, so its copy names the image's browser.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from council_agent.config import Settings
from council_agent.mcp_config import PLAYWRIGHT_OUTPUT_DIR, ShippedBrowser, reconcile_shipped_browser

_REPO = Path(__file__).resolve().parents[3]
SHIPPED = ShippedBrowser(command="/opt/ai-council/bin/playwright-mcp", executable="/opt/ai-council/bin/chromium")
COUNCIL = {"type": "http", "url": "http://127.0.0.1/mcp", "headers": {"Authorization": "Bearer t"}}


def _write(path: Path, servers: dict[str, object]) -> None:
    path.write_text(json.dumps({"mcpServers": servers}))


def _servers(path: Path) -> dict[str, dict[str, object]]:
    return json.loads(path.read_text())["mcpServers"]


def _flag(args: list[str], flag: str) -> str:
    return args[args.index(flag) + 1]


def test_a_missing_entry_is_created_on_the_shipped_files(tmp_path: Path) -> None:
    path = tmp_path / "mcp.json"
    _write(path, {"ai-council": COUNCIL})

    changed = reconcile_shipped_browser(path, SHIPPED)

    servers = _servers(path)
    entry = servers["playwright"]
    args = [str(a) for a in entry["args"]]  # type: ignore[union-attr]
    assert changed
    assert entry["command"] == SHIPPED.command
    assert _flag(args, "--executable-path") == SHIPPED.executable
    assert _flag(args, "--browser") == "chromium"
    assert _flag(args, "--output-dir") == PLAYWRIGHT_OUTPUT_DIR
    assert {"--headless", "--no-sandbox", "--isolated"} <= set(args)
    assert servers["ai-council"] == COUNCIL
    assert "npx" not in json.dumps(entry)


def test_a_correct_entry_is_left_alone(tmp_path: Path) -> None:
    path = tmp_path / "mcp.json"
    _write(path, {"ai-council": COUNCIL})
    reconcile_shipped_browser(path, SHIPPED)
    before = path.read_text()

    assert reconcile_shipped_browser(path, SHIPPED) == ""
    assert path.read_text() == before


def test_an_entry_from_another_install_is_pointed_at_the_shipped_files(tmp_path: Path) -> None:
    """A VM-style entry (bare ``playwright-mcp``, no executable) or one left by an older bundle."""
    path = tmp_path / "mcp.json"
    _write(path, {"ai-council": COUNCIL, "playwright": {
        "command": "npx",
        "args": ["@playwright/mcp@0.0.70", "--headless", "--executable-path", "/opt/old/chrome",
                 "--viewport-size", "1280,720"],
    }})

    changed = reconcile_shipped_browser(path, SHIPPED)

    entry = _servers(path)["playwright"]
    args = [str(a) for a in entry["args"]]  # type: ignore[union-attr]
    assert changed
    assert entry["command"] == SHIPPED.command
    assert _flag(args, "--executable-path") == SHIPPED.executable
    assert _flag(args, "--viewport-size") == "1280,720"  # what the operator added stays
    assert not any(a.startswith("@playwright/mcp") for a in args)


def test_a_file_that_does_not_exist_yet_gets_the_entry(tmp_path: Path) -> None:
    path = tmp_path / "mcp.json"

    assert reconcile_shipped_browser(path, SHIPPED)
    assert _servers(path)["playwright"]["command"] == SHIPPED.command


def test_an_unwritable_config_does_not_stop_the_agent(tmp_path: Path) -> None:
    blocker = tmp_path / "blocker"
    blocker.write_text("a file where the config's directory should be")

    assert reconcile_shipped_browser(blocker / "mcp.json", SHIPPED) == ""


def test_the_settings_name_the_shipped_browser_and_default_to_none() -> None:
    """Empty unless a unit names them, as on a developer's own run of the agent."""
    fields = Settings.model_fields
    assert fields["browser_mcp_command"].default == ""
    assert fields["browser_executable"].default == ""


def _start(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, **env: str) -> Path:
    """Run the agent's own start-up reconcile with the unit's environment; return its mcp.json."""
    from council_agent.main import _reconcile_own_config

    monkeypatch.setenv("HOME", str(tmp_path))  # the hooks config lives under the agent's home
    path = tmp_path / "mcp.json"
    for key, value in {"JWT_TOKEN": "t", "MCP_CONFIG_PATH": str(path), **env}.items():
        monkeypatch.setenv(f"AI_COUNCIL_AGENT_{key}", value)
    _reconcile_own_config(Settings())  # pyright: ignore[reportCallIssue]
    return path


def test_the_agent_writes_the_browser_entry_the_unit_names(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    path = _start(monkeypatch, tmp_path, BROWSER_MCP_COMMAND=SHIPPED.command, BROWSER_EXECUTABLE=SHIPPED.executable)

    entry = _servers(path)["playwright"]
    assert entry["command"] == SHIPPED.command
    assert _flag([str(a) for a in entry["args"]], "--executable-path") == SHIPPED.executable  # type: ignore[union-attr]


def test_an_agent_told_of_no_browser_writes_no_entry(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    path = _start(monkeypatch, tmp_path)

    assert "playwright" not in _servers(path)


def _task_container_copy(tmp_path: Path, source: Path) -> dict[str, dict[str, object]]:
    """The copy the real dispatcher mounts into a task's container."""
    from council_agent.dispatcher import RpcDispatcher

    disp = RpcDispatcher(work_dir=tmp_path, workspace_container_mode="sysbox", mcp_config_path=str(source))
    rendered = disp._render_container_mcp("t1", worktree=str(tmp_path / "task-t1"))  # noqa: SLF001
    return json.loads(Path(rendered).read_text())["mcpServers"]


def test_a_task_container_starts_the_browser_its_image_carries(tmp_path: Path) -> None:
    """The shipped launcher and chromium are files on the VM; a task container has neither.

    Measured 2026-11-02 on a sysbox VM: the copy named ``/opt/ai-council/bin/playwright-mcp``,
    which does not exist in the container, and every turn said ``playwright (failed)``.
    """
    source = tmp_path / "mcp.json"
    _write(source, {"ai-council": COUNCIL})
    reconcile_shipped_browser(source, SHIPPED)

    entry = _task_container_copy(tmp_path, source)["playwright"]

    args = [str(a) for a in entry["args"]]  # type: ignore[union-attr]
    assert entry["command"] == "playwright-mcp"
    assert "--executable-path" not in args
    assert SHIPPED.executable not in args
    assert _flag(args, "--browser") == "chromium"
    assert _flag(args, "--output-dir") == PLAYWRIGHT_OUTPUT_DIR
    assert {"--headless", "--no-sandbox", "--isolated"} <= set(args)
    assert _servers(source)["playwright"]["command"] == SHIPPED.command  # the agent's own file keeps the shipped one


def test_a_browser_the_operator_named_stays_in_a_container_copy(tmp_path: Path) -> None:
    own = {"command": "/usr/local/bin/my-browser-mcp", "args": ["--executable-path", "/usr/local/bin/chrome"]}
    source = tmp_path / "mcp.json"
    _write(source, {"ai-council": COUNCIL, "playwright": own})

    assert _task_container_copy(tmp_path, source)["playwright"] == own


def test_a_config_with_no_browser_gets_none_in_a_container_copy(tmp_path: Path) -> None:
    source = tmp_path / "mcp.json"
    _write(source, {"ai-council": COUNCIL})

    assert "playwright" not in _task_container_copy(tmp_path, source)


def test_the_paths_above_are_the_ones_the_installer_gives_the_agent() -> None:
    """``SHIPPED`` stands in for the unit's two settings, so it is checked against the unit."""
    unit = (_REPO / "infrastructure/scripts/install-council-agent.sh").read_text()

    assert f"Environment=AI_COUNCIL_AGENT_BROWSER_MCP_COMMAND={SHIPPED.command}" in unit
    assert f"Environment=AI_COUNCIL_AGENT_BROWSER_EXECUTABLE={SHIPPED.executable}" in unit


def test_the_task_image_carries_the_browser_a_container_copy_names() -> None:
    image = (_REPO / "infrastructure/docker/workspace/Dockerfile").read_text()

    assert "@playwright/mcp@${PLAYWRIGHT_MCP_VERSION}" in image
    assert "install-browser chromium" in image
