"""The Claude Desktop plugin Council puts on the machine (HK-7.32, 2026-12-10): a plugin in Claude
Code's own form — ``.claude-plugin/plugin.json`` and ``hooks/hooks.json`` — and the zip of it the
person uploads once into the claude.ai account.

Two readers of the artifact, neither of them ours:

* ``zipfile``, which is what an upload and an unpacker use: the archive must hold exactly the two
  files that lie beside it, byte for byte;
* the real ``claude`` program's ``plugin validate``, which loads the plugin the way Claude Code does
  and prints the hooks it found — the only executable check left of a format Cowork loads and no
  session can be run with (the owner's Anthropic access is gone for good, HK-D26).

What it does not see: whether a Cowork session runs these hooks, where its command runs, or what
reaches its model.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest

from tests.unit.test_hooks import test_install_hooks as _installer_tests
from tests.unit.test_hooks.test_the_installer_names_the_agents_it_found import _run_install

#: The installer tests' stand-ins for Council and MCP, found by pytest under these names.
fake_mcp = _installer_tests.fake_mcp
served_council = _installer_tests.served_council

KEY = "aic_desktop_plugin_test"
PLUGIN = Path(".claude") / "hooks" / "ai-council-desktop"
FILES = (".claude-plugin/plugin.json", "hooks/hooks.json")


def _installed(tmp_path: Path, served: tuple[str, Path], mcp: str) -> Path:
    """A real install into a throwaway HOME with Claude Desktop found; its HOME."""
    desktop = tmp_path / "home" / ".config" / "Claude"
    desktop.mkdir(parents=True)
    (desktop / "claude_desktop_config.json").write_text(json.dumps({"mcpServers": {}}), encoding="utf-8")
    home, result = _run_install(tmp_path, served, mcp, (".claude",), **{"AI_COUNCIL_API_TOKEN": KEY})
    assert result.returncode == 0, f"installer failed:\n{result.stdout}\n{result.stderr}"
    return home


@pytest.fixture()
def installed(tmp_path: Path, served_council: tuple[str, Path], fake_mcp: str) -> Path:
    return _installed(tmp_path, served_council, fake_mcp)


def test_the_zip_holds_the_two_files_that_lie_beside_it(installed: Path) -> None:
    plugin = installed / PLUGIN
    archive = plugin / "ai-council.zip"
    with zipfile.ZipFile(archive) as zip_file:
        assert sorted(zip_file.namelist()) == sorted(FILES), zip_file.namelist()
        for name in FILES:
            assert zip_file.read(name) == (plugin / name).read_bytes(), name


def test_every_hook_in_the_plugin_names_the_agent(installed: Path) -> None:
    hooks = json.loads((installed / PLUGIN / "hooks" / "hooks.json").read_text(encoding="utf-8"))["hooks"]
    commands = [handler["command"] for groups in hooks.values() for group in groups for handler in group["hooks"]]
    assert len(commands) == 27, "the plugin registers Claude Code's rows"
    for command in commands:
        assert "--agent claude-desktop " in command, command
        assert command.startswith("sh -c 'p="), f"a hook runs without the check for the program: {command}"


def test_claude_code_itself_reads_the_plugin(installed: Path, tmp_path: Path) -> None:
    """The real ``claude`` on this machine loads the plugin and lists its hooks — a manifest or a
    hooks file Cowork could not read would say so here instead."""
    claude = shutil.which("claude")
    if claude is None:
        pytest.skip("no claude on this machine: the plugin's format is read by Claude Code itself")
    unpacked = tmp_path / "unpacked"
    with zipfile.ZipFile(installed / PLUGIN / "ai-council.zip") as zip_file:
        zip_file.extractall(unpacked)  # noqa: S202 — our own archive, written a moment ago
    answer = subprocess.run(  # noqa: S603 — the vendor CLI on this machine
        [claude, "plugin", "validate", str(unpacked)], capture_output=True, text=True, timeout=120, check=False,
    )
    said = answer.stdout + answer.stderr
    assert answer.returncode == 0, said
    assert "hooks:" in said, f"Claude Code lists no hooks of the plugin:\n{said}"
    assert "--agent claude-desktop" in said, said
