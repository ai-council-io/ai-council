"""`install-hooks.sh --uninstall` takes Council out of every agent the installer has a target for,
and leaves everything else where it found it (HK-7.2): a target removes only its own.

The install is the real installer in link mode into a throwaway HOME; foreign things are planted
beside Council's — a hook, an `env` key, an MCP server and a skill of the person's own — and must
survive. Whether Council is gone is judged at the places the program's registry names
(`council-hooks agents --here`), the same reading the registry gate uses.

What it does not see: an agent other than Claude Code (no other target exists yet), and Windows.
"""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

from tests.unit.test_council_hooks.test_the_agent_registry_matches_the_installer import _here, _holds_council
from tests.unit.test_hooks import test_install_hooks as _installer_tests
from tests.unit.test_hooks.test_install_hooks import INSTALLER, _install_against, _machine_env

#: The installer tests' stand-in mcp-server, found by pytest under this name.
fake_mcp = _installer_tests.fake_mcp

_MY_HOOK = {"matcher": "Bash", "hooks": [{"type": "command", "command": "/usr/local/bin/my-own-hook"}]}


def _uninstall(installer: Path, home: Path, **extra_env: str) -> subprocess.CompletedProcess[str]:
    env = {**_machine_env(), "HOME": str(home), **extra_env}
    env.pop("AI_COUNCIL_URL", None)
    return subprocess.run(
        ["bash", str(installer), "--uninstall"], capture_output=True, text=True, check=False,
        cwd=str(installer.parent), env=env,
    )


def _plant_foreign(home: Path) -> None:
    settings_path = home / ".claude" / "settings.json"
    settings = json.loads(settings_path.read_text(encoding="utf-8"))
    settings.setdefault("hooks", {}).setdefault("PreToolUse", []).append(_MY_HOOK)
    settings.setdefault("env", {})["MY_OWN"] = "kept"
    settings_path.write_text(json.dumps(settings, indent=2), encoding="utf-8")
    config_path = home / ".claude.json"
    config = json.loads(config_path.read_text(encoding="utf-8"))
    config.setdefault("mcpServers", {})["my-server"] = {"type": "stdio", "command": "my-server"}
    config_path.write_text(json.dumps(config, indent=2), encoding="utf-8")
    skill = home / ".claude" / "skills" / "my-skill"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("---\nname: my-skill\n---\n", encoding="utf-8")


def _council_left(home: Path) -> list[str]:
    left = [f"{row['id']} {level}: {place}" for row in _here(home)
            for level, place in row["places"].items() if _holds_council(Path(place))]
    hooks = home / ".claude" / "hooks"
    left += [str(path) for path in sorted(hooks.glob("ai-council-*"))] if hooks.is_dir() else []
    left += [str(path) for path in sorted(hooks.glob(".ai-council-*"))] if hooks.is_dir() else []
    return left


def test_uninstall_takes_council_out_and_keeps_what_is_not_ours(tmp_path: Path, fake_mcp: str) -> None:
    home, _ = _install_against(tmp_path, fake_mcp)
    assert _council_left(home), "control: the install put Council in place"
    _plant_foreign(home)

    result = _uninstall(tmp_path / "checkout" / "scripts" / "install-hooks.sh", home)

    assert result.returncode == 0, f"{result.stdout}\n{result.stderr}"
    assert _council_left(home) == [], result.stdout
    settings = json.loads((home / ".claude" / "settings.json").read_text(encoding="utf-8"))
    assert _MY_HOOK in settings["hooks"]["PreToolUse"], settings
    assert settings["env"] == {"MY_OWN": "kept"}, settings["env"]
    servers = json.loads((home / ".claude.json").read_text(encoding="utf-8"))["mcpServers"]
    assert servers == {"my-server": {"type": "stdio", "command": "my-server"}}, servers
    assert (home / ".claude" / "skills" / "my-skill" / "SKILL.md").is_file()


def test_a_second_uninstall_finds_nothing_and_succeeds(tmp_path: Path, fake_mcp: str) -> None:
    home, _ = _install_against(tmp_path, fake_mcp)
    installer = tmp_path / "checkout" / "scripts" / "install-hooks.sh"
    assert _uninstall(installer, home).returncode == 0

    again = _uninstall(installer, home)

    assert again.returncode == 0, f"{again.stdout}\n{again.stderr}"
    assert _council_left(home) == []


def test_uninstall_honours_the_agents_own_config_directory(tmp_path: Path, fake_mcp: str) -> None:
    config = tmp_path / "claude-config"
    home, _ = _install_against(tmp_path, fake_mcp, CLAUDE_CONFIG_DIR=str(config))
    assert (config / "settings.json").is_file(), "control: the install wrote under CLAUDE_CONFIG_DIR"

    result = _uninstall(tmp_path / "checkout" / "scripts" / "install-hooks.sh", home, CLAUDE_CONFIG_DIR=str(config))

    assert result.returncode == 0, f"{result.stdout}\n{result.stderr}"
    assert "ai-council" not in (config / "settings.json").read_text(encoding="utf-8")
    assert "ai-council" not in (config / ".claude.json").read_text(encoding="utf-8")


def test_uninstall_alone_needs_no_council_address(tmp_path: Path) -> None:
    """The one-liner fetched alone uninstalls too: nothing to download, so no AI_COUNCIL_URL."""
    home = tmp_path / "home"
    home.mkdir()
    alone = tmp_path / "alone"
    alone.mkdir()
    installer = alone / "install-hooks.sh"
    installer.write_text(INSTALLER.read_text(encoding="utf-8"), encoding="utf-8")

    result = _uninstall(installer, home)

    assert result.returncode == 0, f"{result.stdout}\n{result.stderr}"
    assert not (home / ".claude" / "hooks").exists() or not any((home / ".claude" / "hooks").iterdir())


def test_an_unknown_argument_is_refused_before_anything_changes(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    env = {**_machine_env(), "HOME": str(home)}
    result = subprocess.run(
        ["bash", str(INSTALLER), "--everything"], capture_output=True, text=True, check=False, env=env,
        cwd=os.fspath(tmp_path),
    )

    assert result.returncode == 2, result.stdout
    assert "usage" in result.stderr.lower(), result.stderr
    assert not (home / ".claude").exists()
