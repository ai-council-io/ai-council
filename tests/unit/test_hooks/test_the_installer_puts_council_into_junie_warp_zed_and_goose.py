"""The installer's targets for Junie, Warp, Zed and Goose (HK-7.5): each agent gets the levels
it has a confirmed place for, a second run changes nothing, and ``--uninstall`` takes out only what
Council put in.

The places, each from the agent's own documentation or source (read 2026-11-20):

- Junie: everything under ``${JUNIE_HOME:-~/.junie}`` — ``mcp/mcp.json`` → ``mcpServers`` — the program's stdio
  bridge ``{"command", "args", "env"}``, which Junie starts in a trusted project's folder (measured on 26.11.4,
  HK-7.43 batch 3c); without a key its ``env`` names ``${AI_COUNCIL_API_TOKEN}``, which Junie expands (measured);
  skills ``skills``; rules ``AGENTS.md``; hooks in ``config.json`` (measured on 26.11.4, HK-7.35; the crate's
  ``install_junie.rs``). Junie is found by its own state there (``logs``), never by Council's files;
- Warp: ``~/.warp/.mcp.json`` → ``mcpServers`` — the program's stdio bridge, ``{"command", "args":
  ["mcp-bridge", "--self-update"], "env"}``: Warp runs no hooks of Council's, so its bridge keeps the install
  current (HK-D21);
- Zed: rules ``~/.config/zed/AGENTS.md`` (``paths::agents_file``); skills ``~/.agents/skills``;
- Goose: rules ``~/.config/goose/.goosehints``; skills ``~/.agents/skills``; hooks — a plugin of Council's own,
  ``~/.agents/plugins/ai-council/hooks/hooks.json`` (measured on 1.61.1, HK-7.35; the crate's ``install_goose.rs``).

The MCP entries of Zed (JSON with comments) and Goose (YAML) are the subject of
``test_the_installer_keeps_the_person_s_zed_and_goose_settings.py``.

Warp does not document expanding a variable in its MCP file, so without a key no server is written
there, and the report says why.

What it does not see: whether the agent reads what is written — for Junie and Goose that is the live
smoke legs' (16zzh, 16zzf); and macOS and Windows paths.
"""
from __future__ import annotations

import json
import stat
from dataclasses import dataclass
from pathlib import Path

import pytest

from tests.unit.test_hooks import test_install_hooks as _installer_tests
from tests.unit.test_hooks.test_the_installer_names_the_agents_it_found import _run_install
from tests.unit.test_hooks.test_the_installer_removes_only_its_own import _uninstall

fake_mcp = _installer_tests.fake_mcp
served_council = _installer_tests.served_council
Served = tuple[str, Path]

KEY = "aic_junie_warp_zed_goose_test"
PERSON_SERVER = {"url": "https://example.invalid/mcp"}
PERSON_TEXT = "# My own rules\n\nAnswer briefly.\n"


@dataclass(frozen=True)
class Agent:
    """One agent, its paths relative to HOME: the directory it is found by and each level's place."""

    name: str
    found_by: str
    levels: str
    skill: str = ""
    mcp: str = ""
    rules: str = ""


JUNIE = Agent("Junie (JetBrains)", ".junie/logs", "hooks, mcp, skill, rules", skill=".junie/skills/ai-council",
              mcp=".junie/mcp/mcp.json", rules=".junie/AGENTS.md")
WARP = Agent("Warp", ".warp", "mcp", mcp=".warp/.mcp.json")
ZED = Agent("Zed", ".config/zed", "mcp, skill, rules", skill=".agents/skills/ai-council", rules=".config/zed/AGENTS.md")
GOOSE = Agent("Goose", ".config/goose", "hooks, mcp, skill, rules", skill=".agents/skills/ai-council",
              rules=".config/goose/.goosehints")
EVERY = [JUNIE, WARP, ZED, GOOSE]
IDS = ["junie", "warp", "zed", "goose"]
WITH_MCP = [JUNIE, WARP]


def _plant(home: Path, agent: Agent) -> dict[str, str]:
    """What the person had there before Council: the agent's directory, a server, a skill, rules text."""
    (home / agent.found_by).mkdir(parents=True, exist_ok=True)
    if agent.skill:
        (home / agent.skill).parent.joinpath("my-skill").mkdir(parents=True, exist_ok=True)
    if agent.mcp:
        (home / agent.mcp).parent.mkdir(parents=True, exist_ok=True)
        (home / agent.mcp).write_text(json.dumps({"mcpServers": {"my-server": PERSON_SERVER}}, indent=2),
                                      encoding="utf-8")
    if agent.rules:
        (home / agent.rules).parent.mkdir(parents=True, exist_ok=True)
        (home / agent.rules).write_text(PERSON_TEXT, encoding="utf-8")
    return _files(home, agent)


def _files(home: Path, agent: Agent) -> dict[str, str]:
    places = [agent.mcp, agent.rules]
    return {p: (home / p).read_text(encoding="utf-8") for p in places if p and (home / p).is_file()}


def _install(tmp_path: Path, served: Served, mcp: str, agent: Agent, **env: str) -> tuple[Path, str]:
    home = tmp_path / "home"
    if not (home / agent.found_by).exists():
        _plant(home, agent)
    _, result = _run_install(tmp_path, served, mcp, (".claude",), **{"AI_COUNCIL_API_TOKEN": KEY, **env})
    assert result.returncode == 0, f"installer failed:\n{result.stdout}\n{result.stderr}"
    return home, result.stdout + result.stderr


def _entry(home: Path, agent: Agent, mcp: str, token: str = KEY) -> dict:
    """Council's entry as the agent gets it: the bridge — for Warp also keeping the install current (HK-D21)."""
    program = home / ".claude" / "hooks" / "ai-council-bin" / "council-hooks"
    args = ["mcp-bridge", "--self-update"] if agent is WARP else ["mcp-bridge"]
    return {"command": str(program), "args": args, "env": {"AI_COUNCIL_MCP_URL": mcp, "AI_COUNCIL_MCP_TOKEN": token}}


def _servers(home: Path, agent: Agent) -> dict:
    return json.loads((home / agent.mcp).read_text(encoding="utf-8"))["mcpServers"]


@pytest.mark.parametrize("agent", EVERY, ids=IDS)
def test_council_lands_at_the_levels_the_agent_has_and_the_person_s_own_stay(
    tmp_path: Path, served_council: Served, fake_mcp: str, agent: Agent,
) -> None:
    home, report = _install(tmp_path, served_council, fake_mcp, agent)
    if agent.skill:
        assert (home / agent.skill).is_symlink() and (home / agent.skill / "SKILL.md").is_file()
        assert (home / agent.skill).parent.joinpath("my-skill").is_dir()
    else:
        assert not (home / agent.found_by / "skills").exists(), "no skill where the agent reads none"
    if agent.mcp:
        servers = _servers(home, agent)
        entry = servers.pop("ai-council")
        assert entry == _entry(home, agent, fake_mcp), entry
        assert servers == {"my-server": PERSON_SERVER}
        assert stat.S_IMODE((home / agent.mcp).stat().st_mode) & 0o077 == 0, "the file holds the key"
    if agent.rules:
        rules = (home / agent.rules).read_text(encoding="utf-8")
        assert "AI Council is connected to" in rules, rules
        assert rules.startswith(PERSON_TEXT), rules
    assert any(line.startswith(f"  - {agent.name} (") and line.endswith(f"Council installed {agent.levels}")
               for line in report.splitlines()), report


@pytest.mark.parametrize("agent", EVERY, ids=IDS)
def test_the_uninstall_gives_back_what_was_there_and_a_second_install_changes_nothing(
    tmp_path: Path, served_council: Served, fake_mcp: str, agent: Agent,
) -> None:
    home = tmp_path / "home"
    before = _plant(home, agent)
    _install(tmp_path, served_council, fake_mcp, agent)
    first = _files(home, agent)
    assert first != before, "control: Council was there to take out"
    _install(tmp_path, served_council, fake_mcp, agent)
    assert _files(home, agent) == first, "a second install changes nothing"
    result = _uninstall(tmp_path / "alone" / "install-hooks.sh", home)
    assert result.returncode == 0, result.stdout + result.stderr
    after = _files(home, agent)
    if agent.mcp:
        assert json.loads(after.pop(agent.mcp)) == json.loads(before.pop(agent.mcp))
    assert after == before
    if agent.skill:
        assert not (home / agent.skill).is_symlink(), "the link is gone, not left dangling"
        assert (home / agent.skill).parent.joinpath("my-skill").is_dir()


def test_warp_on_a_first_run_without_a_key_gets_no_server_and_it_is_said(
    tmp_path: Path, served_council: Served, fake_mcp: str,
) -> None:
    """Warp does not document expanding a variable in its MCP file, so an entry without a key would be
    refused by Council on every call: none is written, and it is said."""
    home, report = _install(tmp_path, served_council, fake_mcp, WARP, AI_COUNCIL_API_TOKEN="")
    assert "ai-council" not in _servers(home, WARP)
    assert f"{WARP.name}: no API key was given" in report, report


def test_junie_without_a_key_names_the_variable_junie_expands(
    tmp_path: Path, served_council: Served, fake_mcp: str,
) -> None:
    home, report = _install(tmp_path, served_council, fake_mcp, JUNIE, AI_COUNCIL_API_TOKEN="")
    assert _servers(home, JUNIE)["ai-council"] == _entry(home, JUNIE, fake_mcp, "${AI_COUNCIL_API_TOKEN}")
    assert "sends the one in $AI_COUNCIL_API_TOKEN" in report, report


@pytest.mark.parametrize("agent", WITH_MCP, ids=["junie", "warp"])
def test_a_run_without_a_key_keeps_the_key_the_last_run_wrote(
    tmp_path: Path, served_council: Served, fake_mcp: str, agent: Agent,
) -> None:
    home, _ = _install(tmp_path, served_council, fake_mcp, agent)
    _install(tmp_path, served_council, fake_mcp, agent, AI_COUNCIL_API_TOKEN="")
    assert _servers(home, agent)["ai-council"] == _entry(home, agent, fake_mcp)


def test_zed_and_goose_share_one_skill_link_and_one_uninstall_takes_it_out(
    tmp_path: Path, served_council: Served, fake_mcp: str,
) -> None:
    """Both read ``~/.agents/skills``: one link serves both, and either install leaves it as it is."""
    home = tmp_path / "home"
    _plant(home, ZED)
    _plant(home, GOOSE)
    _install(tmp_path, served_council, fake_mcp, ZED)
    link = home / ZED.skill
    assert link.is_symlink(), "control: the shared link was written"
    target = link.readlink()
    _install(tmp_path, served_council, fake_mcp, GOOSE)
    assert link.readlink() == target
    assert _uninstall(tmp_path / "alone" / "install-hooks.sh", home).returncode == 0
    assert not link.is_symlink(), "the link is gone, not left dangling"
