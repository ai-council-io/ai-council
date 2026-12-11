"""The installer's Claude Desktop target (HK-7.5): Council goes into Claude Desktop as an MCP server beside the
plugin its hooks come in (HK-7.32, HK-D21) — a second run changes nothing, and ``--uninstall`` takes out only what
Council put in.

Claude Desktop starts MCP servers only as local processes (stdio), so the entry starts Council's
stdio bridge (the hook program's ``mcp-bridge``) with the address and the key in its environment — the
``{"command", "args", "env"}`` entry every local MCP server has in that file. The planted file has
the shape Desktop itself writes (read off a real ``claude_desktop_config.json`` on macOS 27.0.1,
2026-11-18: ``mcpServers`` beside Desktop's own ``preferences``, mode 600), values replaced.

The install is the real installer on the download road into a throwaway HOME; on Linux Desktop's
directory is ``~/.config/Claude`` (the registry), which is how the program finds it here.

What it does not see: whether Desktop starts the bridge and lists Council's tools — that is the
live run on macOS (HK-7.5, the agent × level table); and Windows.
"""
from __future__ import annotations

import json
import os
import stat
from pathlib import Path

from tests.unit.test_hooks import test_install_hooks as _installer_tests
from tests.unit.test_hooks.test_the_installer_names_the_agents_it_found import _run_install
from tests.unit.test_hooks.test_the_installer_removes_only_its_own import _uninstall

#: The installer tests' stand-ins for Council and MCP, found by pytest under these names.
fake_mcp = _installer_tests.fake_mcp
served_council = _installer_tests.served_council
Served = tuple[str, Path]

KEY = "aic_claude_desktop_target_test"
DESKTOP = {
    "mcpServers": {"my-server": {"command": "/usr/local/bin/my-server", "args": ["--stdio"]}},
    "coworkUserFilesPath": "/Users/person/Claude",
    "preferences": {"sidebarMode": "chat", "coworkWebSearchEnabled": True, "launchPreviewAllowedOrigins": ["x"]},
}


def _plant_desktop(desktop: Path, config: dict | None = None) -> None:
    desktop.mkdir(parents=True, exist_ok=True)
    (desktop / "claude_desktop_config.json").write_text(json.dumps(config or DESKTOP, indent=2), encoding="utf-8")
    (desktop / "claude_desktop_config.json").chmod(0o600)


def _install(tmp_path: Path, served: Served, mcp: str, **env: str) -> tuple[Path, Path, str]:
    """Install into a HOME with Claude Code and a planted Claude Desktop; (home, Desktop's directory, report)."""
    home = tmp_path / "home"
    desktop = home / ".config" / "Claude"
    if not desktop.exists():
        _plant_desktop(desktop)
    _, result = _run_install(tmp_path, served, mcp, (".claude",), **{"AI_COUNCIL_API_TOKEN": KEY, **env})
    assert result.returncode == 0, f"installer failed:\n{result.stdout}\n{result.stderr}"
    return home, desktop, result.stdout + result.stderr


def _config(desktop: Path) -> dict:
    return json.loads((desktop / "claude_desktop_config.json").read_text(encoding="utf-8"))


def test_council_lands_as_a_stdio_server_and_desktop_s_own_settings_stay(
    tmp_path: Path, served_council: Served, fake_mcp: str,
) -> None:
    home, desktop, report = _install(tmp_path, served_council, fake_mcp)
    config = _config(desktop)
    entry = config["mcpServers"].pop("ai-council")
    program = home / ".claude" / "hooks" / "ai-council-bin" / "council-hooks"
    assert entry["command"] == str(program) and entry["args"] == ["mcp-bridge", "--self-update"], (
        "The chat has no hooks and the plugin reaches Cowork only once the person uploads it, "
        "so the bridge keeps the install current (HK-D21, `install.mcp.self_update`)", entry)
    assert os.access(entry["command"], os.X_OK), \
        "Desktop starts the bridge with no shell and no PATH of the person's: the program is a real file"
    assert entry["env"] == {"AI_COUNCIL_MCP_URL": fake_mcp, "AI_COUNCIL_MCP_TOKEN": KEY}
    assert config == DESKTOP, "Desktop's own settings and the person's server are as they were"
    assert stat.S_IMODE((desktop / "claude_desktop_config.json").stat().st_mode) & 0o077 == 0
    assert "Claude Desktop (" in report and "Council installed mcp" in report, report
    assert "quit Claude Desktop and open it again" in report, "the person is told Desktop reads the file at start"


def test_a_config_anyone_could_read_becomes_the_owner_s_once_it_holds_the_key(
    tmp_path: Path, served_council: Served, fake_mcp: str,
) -> None:
    """Desktop writes its file 600 on macOS; a file left readable by others must not carry the key."""
    desktop = tmp_path / "home" / ".config" / "Claude"
    _plant_desktop(desktop)
    (desktop / "claude_desktop_config.json").chmod(0o644)
    _install(tmp_path, served_council, fake_mcp)
    assert stat.S_IMODE((desktop / "claude_desktop_config.json").stat().st_mode) & 0o077 == 0


def test_a_second_install_changes_nothing(tmp_path: Path, served_council: Served, fake_mcp: str) -> None:
    _, desktop, _ = _install(tmp_path, served_council, fake_mcp)
    first = (desktop / "claude_desktop_config.json").read_bytes()
    assert "ai-council" in _config(desktop)["mcpServers"], "control: the first install wrote Council's entry"
    _install(tmp_path, served_council, fake_mcp)
    assert (desktop / "claude_desktop_config.json").read_bytes() == first


def test_the_uninstall_gives_back_what_was_there(tmp_path: Path, served_council: Served, fake_mcp: str) -> None:
    """Taking Council out of a file whose ``mcpServers`` held nothing else leaves Desktop's own settings; the
    emptied key goes with Council's entry, as at every target the hook program writes (HK-4.1)."""
    home = tmp_path / "home"
    _plant_desktop(home / ".config" / "Claude", {**DESKTOP, "mcpServers": {}})
    _, desktop, _ = _install(tmp_path, served_council, fake_mcp)
    assert "ai-council" in _config(desktop)["mcpServers"], "control: there was something to take out"
    result = _uninstall(tmp_path / "alone" / "install-hooks.sh", home)
    assert result.returncode == 0, result.stdout + result.stderr
    assert _config(desktop) == {name: value for name, value in DESKTOP.items() if name != "mcpServers"}


def test_a_run_without_a_key_keeps_the_key_the_last_run_wrote(
    tmp_path: Path, served_council: Served, fake_mcp: str,
) -> None:
    _, desktop, _ = _install(tmp_path, served_council, fake_mcp)
    _install(tmp_path, served_council, fake_mcp, AI_COUNCIL_API_TOKEN="")
    assert _config(desktop)["mcpServers"]["ai-council"]["env"]["AI_COUNCIL_MCP_TOKEN"] == KEY


def test_a_first_run_without_a_key_writes_nothing_and_says_why(
    tmp_path: Path, served_council: Served, fake_mcp: str,
) -> None:
    """Desktop hands its servers no environment of the person's, so an entry without a key would be
    refused by Council on every call: nothing is written, and the report says so."""
    _, desktop, report = _install(tmp_path, served_council, fake_mcp, AI_COUNCIL_API_TOKEN="")
    assert _config(desktop) == DESKTOP
    assert "Claude Desktop: no API key was given" in report, report


def test_a_file_council_cannot_edit_safely_is_left_and_named(
    tmp_path: Path, served_council: Served, fake_mcp: str,
) -> None:
    desktop = tmp_path / "home" / ".config" / "Claude"
    desktop.mkdir(parents=True)
    broken = "{ this is not JSON"
    (desktop / "claude_desktop_config.json").write_text(broken, encoding="utf-8")
    _, _, report = _install(tmp_path, served_council, fake_mcp)
    assert (desktop / "claude_desktop_config.json").read_text(encoding="utf-8") == broken
    assert str(desktop / "claude_desktop_config.json") in report and "not changed" in report, report
