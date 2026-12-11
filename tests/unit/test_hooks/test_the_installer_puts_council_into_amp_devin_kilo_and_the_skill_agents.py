"""The installer's targets for Amp, Devin, Kilo Code, Crush, Cline, OpenClaw, Trae, Trae CN and CodeBuddy
Code (HK-7.5): each agent gets the levels it has a confirmed place for, a second run changes nothing,
and ``--uninstall`` takes out only what Council put in.

The MCP entries are remote servers in the shape each agent's own MCP page shows (read 2026-11-20), the
key in an Authorization header — or, where the agent was measured to start a stdio server in its working
folder, the hook program's bridge with the key in its variables (HK-7.43); without a key the entry names
``AI_COUNCIL_API_TOKEN`` in the agent's own expansion syntax:

- Amp: ``~/.config/amp/settings.json`` → ``amp.mcpServers`` — the bridge, ``{"command", "args", "env"}``,
  ``${VAR}`` (measured on 0.0.1796227245 with ``amp mcp doctor``, HK-7.43 batch 3d); its hooks are Council's
  plugin, one file in ``~/.config/amp/plugins`` with its registration beside it, built from Amp's plugin types
  and runtime (HK-7.35, HK-D24);
- Devin: ``~/.config/devin/mcp_config.json`` → ``mcpServers`` — the bridge, ``{"command", "args", "env"}``,
  ``${env:VAR}`` (measured on CLI 3000.16.11 with ``devin acp``, HK-7.43 batch 3d); its hooks go to
  ``~/.config/devin/config.json`` → ``hooks``, Claude Code's form, built from Devin's documentation
  (HK-7.35, HK-D22);
- Kilo Code: ``~/.config/kilo/kilo.jsonc`` → ``mcp`` — the bridge as a local server, ``{"type": "local",
  "command": [program, "mcp-bridge"], "environment", "enabled"}``, ``{env:VAR}`` (measured on CLI 7.8.40,
  HK-7.43); its hooks are Council's plugin, one file in ``~/.config/kilo/plugin`` with its registration
  beside it, and its rules a file of Council's own in ``~/.kilo/rules`` (measured on CLI 7.8.40, HK-7.35);
- Crush: ``~/.config/crush/crush.json`` → ``mcp`` — the bridge, ``{"type": "stdio", "command", "args", "env"}``,
  ``${VAR}`` (measured on 0.104.0, HK-7.43); its hooks go to the same file (HK-7.17);
- CodeBuddy Code: ``~/.codebuddy/.mcp.json`` → ``mcpServers`` — the bridge, ``{"type": "stdio", "command", "args",
  "env"}``, ``${VAR}`` (measured on 2.188.1, HK-7.43 batch 3c); its hooks go to ``~/.codebuddy/settings.json`` →
  ``hooks`` (HK-7.35).
- OpenClaw: its hooks are Council's plugin package in ``~/.openclaw/ai-council``, which OpenClaw loads only
  after the person consents once; the MCP entry goes to ``~/.openclaw/openclaw.json`` → ``mcp.servers``, the rules
  to the default workspace's ``AGENTS.md`` (measured on 2026.12.1, HK-7.35);
- Cline: its hooks are a file per event in ~/Documents/Cline/Hooks, each running council-hooks hook-file;
  its MCP entry is the bridge in ~/.cline/data/settings/cline_mcp_settings.json (measured on CLI 3.0.76,
  HK-7.35);
- Trae and Trae CN: hooks in ``~/.trae/hooks.json`` (``~/.trae-cn/hooks.json``) → ``hooks``, Claude Code's form,
  built from TRAE's documentation and code (HK-7.35, HK-D23); no MCP or rules place is documented.

Skills go where graphify puts them; rules as a block (Amp's ``AGENTS.md``, Devin's ``global_rules.md``,
Crush's ``CRUSH.md``, CodeBuddy's ``CODEBUDDY.md``) or as a file of Council's own in Cline's rules directory.

What it does not see: whether any of these agents reads what is written — Crush's is seen by smoke leg
16zz, CodeBuddy's by 16zzd and Kilo's by 16zzi, on sandbox builds; the others are not on this machine
(HK-7.8); and macOS and Windows paths.
"""
from __future__ import annotations

import json
import stat
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from tests.unit.test_hooks import jsonc_reader
from tests.unit.test_hooks import test_install_hooks as _installer_tests
from tests.unit.test_hooks.test_the_installer_names_the_agents_it_found import _run_install
from tests.unit.test_hooks.test_the_installer_removes_only_its_own import _uninstall

fake_mcp = _installer_tests.fake_mcp
served_council = _installer_tests.served_council
Served = tuple[str, Path]

KEY = "aic_amp_devin_kilo_skill_agents_test"
PERSON_SERVER = {"url": "https://example.invalid/mcp"}
PERSON_TEXT = "# My own rules\n\nAnswer briefly.\n"


@dataclass(frozen=True)
class Agent:
    """One agent, its paths relative to HOME: the directory it is found by and each level's place."""

    name: str
    found_by: str
    levels: str
    skill: str
    mcp: str = ""
    key: str = ""
    entry: dict = field(default_factory=dict)
    variable: str = ""
    rules: str = ""
    rules_whole_file: bool = False
    hooks: bool = False  # Council's hooks in the MCP file, beside its server (Crush)
    #: The entry is the hook program's bridge: ``args`` — ``command``, ``args``, ``env``; ``argv`` — the whole
    #: command line in ``command`` and the variables in ``environment``.
    bridge: str = ""


AMP = Agent("Amp", ".config/amp", "hooks, mcp, skill, rules", ".config/amp/skills/ai-council",
            ".config/amp/settings.json", "amp.mcpServers", {}, "${AI_COUNCIL_API_TOKEN}", ".config/amp/AGENTS.md",
            bridge="args")
DEVIN = Agent("Devin (Desktop, formerly Windsurf, and CLI)", ".config/devin", "hooks, mcp, skill, rules",
              ".config/devin/skills/ai-council", ".config/devin/mcp_config.json", "mcpServers",
              {}, "${env:AI_COUNCIL_API_TOKEN}", ".devin/global_rules.md", bridge="args")
# Kilo is found by its own data directory, not by ~/.config/kilo, where Council writes too.
KILO = Agent("Kilo Code", ".local/share/kilo", "hooks, mcp, skill, rules", ".config/kilo/skills/ai-council",
             ".config/kilo/kilo.jsonc", "mcp", {"type": "local", "enabled": True}, "{env:AI_COUNCIL_API_TOKEN}",
             ".kilo/rules/ai-council.md", rules_whole_file=True, bridge="argv")
CRUSH = Agent("Crush", ".config/crush", "hooks, mcp, skill, rules", ".config/crush/skills/ai-council",
              ".config/crush/crush.json", "mcp", {"type": "stdio"}, "${AI_COUNCIL_API_TOKEN}",
              ".config/crush/CRUSH.md", hooks=True, bridge="args")
# Cline is found by its own state in ~/.cline/data, not by ~/.cline, where Council writes too; its MCP entry is
# the bridge and its hooks a file per event, held by council-hooks/tests/install_cline.rs.
CLINE = Agent("Cline", ".cline/data/db", "hooks, mcp, skill, rules", ".cline/skills/ai-council",
              rules="Documents/Cline/Rules/ai-council.md", rules_whole_file=True)
# OpenClaw is found by its own state, not by ~/.openclaw, where Council writes too; its MCP entry sits under
# the nested key mcp.servers and is held by council-hooks/tests/install_openclaw.rs.
OPENCLAW = Agent("OpenClaw", ".openclaw/state", "hooks, mcp, skill, rules", ".openclaw/skills/ai-council",
                 rules=".openclaw/workspace/AGENTS.md")
TRAE = Agent("Trae", ".trae", "hooks, skill", ".trae/skills/ai-council")
TRAE_CN = Agent("Trae CN", ".trae-cn", "hooks, skill", ".trae-cn/skills/ai-council")
CODEBUDDY = Agent("CodeBuddy Code", ".codebuddy", "hooks, mcp, skill, rules", ".codebuddy/skills/ai-council",
                  ".codebuddy/.mcp.json", "mcpServers", {"type": "stdio"}, "${AI_COUNCIL_API_TOKEN}",
                  ".codebuddy/CODEBUDDY.md", bridge="args")
EVERY = [AMP, DEVIN, KILO, CRUSH, CLINE, OPENCLAW, TRAE, TRAE_CN, CODEBUDDY]
IDS = ["amp", "devin", "kilo", "crush", "cline", "openclaw", "trae", "trae-cn", "codebuddy"]
WITH_MCP = [AMP, DEVIN, KILO, CRUSH, CODEBUDDY]
MCP_IDS = ["amp", "devin", "kilo", "crush", "codebuddy"]


def _plant(home: Path, agent: Agent) -> dict[str, str]:
    """What the person had there before Council: the agent's directory, a server, a skill, rules text."""
    (home / agent.found_by).mkdir(parents=True, exist_ok=True)
    (home / agent.skill).parent.mkdir(parents=True, exist_ok=True)
    (home / agent.skill).parent.joinpath("my-skill").mkdir(exist_ok=True)
    if agent.mcp:
        (home / agent.mcp).parent.mkdir(parents=True, exist_ok=True)
        (home / agent.mcp).write_text(json.dumps({agent.key: {"my-server": PERSON_SERVER}}, indent=2), encoding="utf-8")
    if agent.rules and not agent.rules_whole_file:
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


def _expected(home: Path, agent: Agent, mcp: str, token: str) -> dict:
    """Council's entry as the agent gets it: a remote server, or the bridge in the agent's own form."""
    program = str(home / ".claude" / "hooks" / "ai-council-bin" / "council-hooks")
    variables = {"AI_COUNCIL_MCP_URL": mcp, "AI_COUNCIL_MCP_TOKEN": token}
    if agent.bridge == "argv":
        return {**agent.entry, "command": [program, "mcp-bridge"], "environment": variables}
    if agent.bridge:
        return {**agent.entry, "command": program, "args": ["mcp-bridge"], "env": variables}
    return {**agent.entry, "url": mcp, "headers": {"Authorization": f"Bearer {token}"}}


def _entry(home: Path, agent: Agent) -> dict | None:
    return json.loads((home / agent.mcp).read_text(encoding="utf-8"))[agent.key].get("ai-council")


@pytest.mark.parametrize("agent", EVERY, ids=IDS)
def test_council_lands_at_the_levels_the_agent_has_and_the_person_s_own_stay(
    tmp_path: Path, served_council: Served, fake_mcp: str, agent: Agent,
) -> None:
    home, report = _install(tmp_path, served_council, fake_mcp, agent)
    assert (home / agent.skill).is_symlink() and (home / agent.skill / "SKILL.md").is_file()
    assert (home / agent.skill).parent.joinpath("my-skill").is_dir()
    if agent.mcp:
        doc = json.loads((home / agent.mcp).read_text(encoding="utf-8"))
        entry = doc[agent.key].pop("ai-council")
        assert entry == _expected(home, agent, fake_mcp, KEY), entry
        assert not agent.hooks or doc.pop("hooks"), "Council's hooks beside its server"
        assert doc == {agent.key: {"my-server": PERSON_SERVER}}
        assert stat.S_IMODE((home / agent.mcp).stat().st_mode) & 0o077 == 0, "the file holds the key"
    if agent.rules:
        rules = (home / agent.rules).read_text(encoding="utf-8")
        assert "AI Council is connected to" in rules, rules
        assert agent.rules_whole_file or rules.startswith(PERSON_TEXT), rules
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
    assert (home / agent.skill).is_symlink(), "control: Council was there to take out"
    _install(tmp_path, served_council, fake_mcp, agent)
    assert _files(home, agent) == first, "a second install changes nothing"
    result = _uninstall(tmp_path / "alone" / "install-hooks.sh", home)
    assert result.returncode == 0, result.stdout + result.stderr
    after = _files(home, agent)
    if agent.mcp:
        assert json.loads(after.pop(agent.mcp)) == json.loads(before.pop(agent.mcp))
    assert after == before
    assert not (home / agent.skill).is_symlink(), "the link is gone, not left dangling"


@pytest.mark.parametrize("agent", WITH_MCP, ids=MCP_IDS)
def test_without_a_key_the_entry_names_the_variable_in_the_agent_s_own_syntax(
    tmp_path: Path, served_council: Served, fake_mcp: str, agent: Agent,
) -> None:
    home, _ = _install(tmp_path, served_council, fake_mcp, agent, AI_COUNCIL_API_TOKEN="")
    entry = _entry(home, agent)
    assert entry == _expected(home, agent, fake_mcp, agent.variable), entry


@pytest.mark.parametrize("agent", WITH_MCP, ids=MCP_IDS)
def test_a_run_without_a_key_keeps_the_key_the_last_run_wrote(
    tmp_path: Path, served_council: Served, fake_mcp: str, agent: Agent,
) -> None:
    home, _ = _install(tmp_path, served_council, fake_mcp, agent)
    _install(tmp_path, served_council, fake_mcp, agent, AI_COUNCIL_API_TOKEN="")
    entry = _entry(home, agent)
    assert entry == _expected(home, agent, fake_mcp, KEY), entry


def test_a_kilo_config_with_comments_keeps_them_and_gets_council_s_server(
    tmp_path: Path, served_council: Served, fake_mcp: str,
) -> None:
    """Kilo's config is JSONC: Council's member is written and the person's comments stay."""
    home = tmp_path / "home"
    _plant(home, KILO)
    text = '{\n  // my servers\n  "mcp": {"mine": {"type": "local"},},\n}\n'
    (home / KILO.mcp).write_text(text, encoding="utf-8")
    _install(tmp_path, served_council, fake_mcp, KILO)
    after = (home / KILO.mcp).read_text(encoding="utf-8")
    assert "// my servers" in after, after
    assert jsonc_reader.loads(after)["mcp"]["ai-council"]["environment"]["AI_COUNCIL_MCP_URL"] == fake_mcp, after
    assert _uninstall(tmp_path / "alone" / "install-hooks.sh", home).returncode == 0
    assert (home / KILO.mcp).read_text(encoding="utf-8") == text, "the uninstall gives the bytes back"


def test_a_kilo_config_it_cannot_read_is_left_and_named(
    tmp_path: Path, served_council: Served, fake_mcp: str,
) -> None:
    home = tmp_path / "home"
    _plant(home, KILO)
    text = '{\n  // my servers\n  "mcp": [\n}\n'
    (home / KILO.mcp).write_text(text, encoding="utf-8")
    _, report = _install(tmp_path, served_council, fake_mcp, KILO)
    assert (home / KILO.mcp).read_text(encoding="utf-8") == text
    assert str(home / KILO.mcp) in report and "not changed" in report, report


def test_council_left_for_a_kilo_that_is_gone_is_taken_out(
    tmp_path: Path, served_council: Served, fake_mcp: str,
) -> None:
    """What Council wrote into ``~/.config/kilo`` is no proof of Kilo: once Kilo's own state is gone, the next
    install says so and takes Council's entries out, and the person's stay —
    `knowledge/note/74655690c656491288392b4d2a7d309f`."""
    home, _ = _install(tmp_path, served_council, fake_mcp, KILO)
    plugin = home / ".config/kilo/plugin/ai-council.js"
    assert _entry(home, KILO) is not None and plugin.is_file(), "control: Kilo got Council"
    (home / KILO.found_by).rmdir()
    _, result = _run_install(tmp_path, served_council, fake_mcp, (".claude",), AI_COUNCIL_API_TOKEN=KEY)
    report = result.stdout + result.stderr
    assert result.returncode == 0, report
    assert f"{KILO.name} is no longer on this machine" in report, report
    assert _entry(home, KILO) is None
    assert json.loads((home / KILO.mcp).read_text(encoding="utf-8")) == {KILO.key: {"my-server": PERSON_SERVER}}
    assert not (home / KILO.skill).is_symlink()
    assert not plugin.exists() and not (home / KILO.rules).exists()


DEVIN_CONFIG = ".config/devin/config.json"


def _devin_commands(home: Path) -> list[tuple[str, str]]:
    """(event, command) of every hook in Devin's config, Claude Code's groups under ``hooks``."""
    doc = jsonc_reader.loads((home / DEVIN_CONFIG).read_text(encoding="utf-8"))
    return [(event, handler["command"]) for event, groups in doc.get("hooks", {}).items()
            for group in groups for handler in group["hooks"]]


def test_devin_gets_council_s_hooks_in_its_config_beside_the_person_s_own(
    tmp_path: Path, served_council: Served, fake_mcp: str,
) -> None:
    """Devin's config takes comments and holds the person's settings and hooks: Council's rows join
    them under ``hooks``, each naming Devin, and the uninstall gives the person's config back. The
    ``hooks`` member is written whole, so the person's own layout inside it is not kept — its content
    and every comment outside it are."""
    home = tmp_path / "home"
    _plant(home, DEVIN)
    text = ('{\n  // my settings\n  "model": "sonnet",\n  "hooks": {"PreToolUse": [{"matcher": "^exec$", '
            '"hooks": [{"type": "command", "command": "./mine.sh"}]}]},\n}\n')
    (home / DEVIN_CONFIG).write_text(text, encoding="utf-8")
    _, report = _install(tmp_path, served_council, fake_mcp, DEVIN)
    after = (home / DEVIN_CONFIG).read_text(encoding="utf-8")
    assert "// my settings" in after and '"model": "sonnet"' in after, after
    commands = _devin_commands(home)
    assert ("PreToolUse", "./mine.sh") in commands, commands
    council = [(event, command) for event, command in commands if command != "./mine.sh"]
    assert council and all(" --agent devin " in command for _, command in council), council
    assert {event for event, _ in council} == {
        "SessionStart", "UserPromptSubmit", "PostToolUse", "Stop", "SessionEnd"}, council
    assert any(command.endswith(" self-update") for event, command in council if event == "SessionStart"), council
    assert "not checked in a live Devin" in report, report
    assert _uninstall(tmp_path / "alone" / "install-hooks.sh", home).returncode == 0
    back = (home / DEVIN_CONFIG).read_text(encoding="utf-8")
    assert "// my settings" in back, back
    assert jsonc_reader.loads(back) == jsonc_reader.loads(text), "the uninstall gives the person's config back"
