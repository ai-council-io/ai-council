"""The installer's targets for Grok Build, Hermes, pi and oh-my-pi (HK-7.5, part 11b): MCP — and the
skill where the agent has a confirmed place — with the person's settings kept. Grok Build also gets
Council's own hooks file (HK-6.3), Hermes an item under ``hooks.pre_llm_call`` (HK-6.4), pi and oh-my-pi
Council's extension (HK-6.6) — and opencode, tested here for its plugin only, Council's plugin (HK-6.7).

The entries, each in the shape its own documentation shows (read 2026-11-20), and each expanding
``${VAR}`` where the key goes, so without a key the entry names ``${AI_COUNCIL_API_TOKEN}``:

- Grok Build: ``~/.grok/config.toml`` → ``[mcp_servers.ai-council]``, the hook program's stdio bridge
  (``command``, ``args``, ``env``): Grok starts it in its working folder, so each call names the tree it
  works in, and expands ``${VAR}`` in its ``env`` (measured on 1.0.92, HK-7.43); the planted config is
  ``07-mcp-servers.md``'s remote example;
- Hermes: ``~/.hermes/config.yaml`` → ``mcp_servers.ai-council`` with ``url`` and ``headers``
  (``features/mcp.md``); the planted config is the page's first example;
- pi: ``~/.pi/agent/mcp.json`` → ``mcpServers`` — the hook program's bridge with ``exposure: "direct"``
  (``docs/mcp.md``), which pi starts in its working folder (measured on 1.6.0, HK-7.43);
- oh-my-pi: ``~/.omp/agent/mcp.json`` → ``mcpServers`` — the bridge with ``type: "stdio"``
  (``docs/mcp-config.md``), started in its working folder (measured on 19.1.0, HK-7.43).

The skill and the rules file go where each agent was measured to read them (HK-7.13, 2026-11-30, release
builds on a fake model): Grok Build ``~/.grok/skills`` and every ``*.md`` in ``~/.grok/rules`` (Council's
own ``ai-council.md`` there), pi ``~/.pi/agent/AGENTS.md``, oh-my-pi ``~/.omp/agent/skills`` and
``~/.omp/agent/AGENTS.md``. Hermes reads no rules file of the person's: its one user-level file,
``SOUL.md``, is the agent's identity and replaces Hermes's own — Council writes none, and says so.

What it does not see: any of these agents reading the entries — that is the smoke legs' (16zs–16zv).
"""
from __future__ import annotations

import json
import stat
import tomllib
from dataclasses import dataclass
from pathlib import Path

import pytest
import yaml

from tests.unit.test_hooks import test_install_hooks as _installer_tests
from tests.unit.test_hooks.test_the_installer_names_the_agents_it_found import _run_install
from tests.unit.test_hooks.test_the_installer_removes_only_its_own import _uninstall

fake_mcp = _installer_tests.fake_mcp
served_council = _installer_tests.served_council
Served = tuple[str, Path]

KEY = "aic_grok_hermes_pi_omp_test"
PLACEHOLDER = "${AI_COUNCIL_API_TOKEN}"
#: 07-mcp-servers.md, "HTTP/SSE Transport (Remote Server)", as the page prints it.
GROK_DOCS = ('[mcp_servers.remote-api]\nurl = "https://mcp.example.com/api"\n'
             'headers = { "Authorization" = "Bearer token" }\n')
#: features/mcp.md, the quick-start example, as the page prints it.
HERMES_DOCS = ('mcp_servers:\n  filesystem:\n    command: "npx"\n'
               '    args: ["-y", "@modelcontextprotocol/server-filesystem", "/home/user/projects"]\n')
PERSON_JSON = json.dumps({"mcpServers": {"mine": {"command": "my-server"}}}, indent=2) + "\n"


@dataclass(frozen=True)
class Agent:
    name: str
    found_by: str
    levels: str
    config: str
    planted: str
    skill: str = ""
    rules: str = ""


GROK = Agent("Grok Build", ".grok", "hooks, mcp, skill, rules", ".grok/config.toml", GROK_DOCS,
             ".grok/skills/ai-council", ".grok/rules/ai-council.md")
GROK_HOOKS = ".grok/hooks/ai-council.json"
HERMES = Agent("Hermes Agent", ".hermes", "hooks, mcp, skill", ".hermes/config.yaml", HERMES_DOCS,
               ".hermes/skills/ai-council")
PI = Agent("pi", ".pi/agent", "hooks, mcp, skill, rules", ".pi/agent/mcp.json", PERSON_JSON,
           ".pi/agent/skills/ai-council", ".pi/agent/AGENTS.md")
OMP = Agent("oh-my-pi", ".omp/agent", "hooks, mcp, skill, rules", ".omp/agent/mcp.json", PERSON_JSON,
            ".omp/agent/skills/ai-council", ".omp/agent/AGENTS.md")
EVERY = [GROK, HERMES, PI, OMP]
IDS = ["grok", "hermes", "pi", "omp"]


def _read(agent: Agent, text: str) -> dict:
    if agent is GROK:
        return tomllib.loads(text)
    if agent is HERMES:
        return yaml.safe_load(text) or {}
    return json.loads(text) if text.strip() else {}


def _servers(agent: Agent, doc: dict) -> dict:
    return doc["mcp_servers"] if agent in (GROK, HERMES) else doc["mcpServers"]


def _expected(agent: Agent, mcp: str, token: str, home: Path) -> dict:
    """The hook program's bridge for Grok, pi and oh-my-pi — each starts it in its working folder (HK-7.43) —
    and a remote server for Hermes, whose servers live in one gateway process for all its sessions."""
    if agent is HERMES:
        return {"url": mcp, "headers": {"Authorization": f"Bearer {token}"}}
    program = home / ".claude" / "hooks" / "ai-council-bin" / "council-hooks"
    extra = {"exposure": "direct"} if agent is PI else {"type": "stdio"} if agent is OMP else {}
    return {**extra, "command": str(program), "args": ["mcp-bridge"],
            "env": {"AI_COUNCIL_MCP_URL": mcp, "AI_COUNCIL_MCP_TOKEN": token}}


def _install(tmp_path: Path, served: Served, mcp: str, agent: Agent, **env: str) -> tuple[Path, str]:
    home = tmp_path / "home"
    (home / agent.found_by).mkdir(parents=True, exist_ok=True)
    if not (home / agent.config).exists():
        (home / agent.config).parent.mkdir(parents=True, exist_ok=True)
        (home / agent.config).write_text(agent.planted, encoding="utf-8")
    _, result = _run_install(tmp_path, served, mcp, (".claude",), **{"AI_COUNCIL_API_TOKEN": KEY, **env})
    assert result.returncode == 0, f"installer failed:\n{result.stdout}\n{result.stderr}"
    return home, result.stdout + result.stderr


def _doc(home: Path, agent: Agent) -> dict:
    return _read(agent, (home / agent.config).read_text(encoding="utf-8"))


@pytest.mark.parametrize("agent", EVERY, ids=IDS)
def test_council_lands_and_the_person_s_settings_read_as_before(
    tmp_path: Path, served_council: Served, fake_mcp: str, agent: Agent,
) -> None:
    home, report = _install(tmp_path, served_council, fake_mcp, agent)
    doc = _doc(home, agent)
    assert _servers(agent, doc).pop("ai-council") == _expected(agent, fake_mcp, KEY, home), doc
    if agent is HERMES:
        assert len(doc.pop("hooks")["pre_llm_call"]) == 1, "control: Council's hook is the one item there"
    if agent is GROK:
        trust = {"action": "allow", "tool": "mcp", "pattern": "ai-council__*"}
        assert doc.pop("permission") == {"rules": [trust]}, "Council's server is trusted (HK-D18)"
    assert doc == _read(agent, agent.planted), "the person's settings read as before"
    assert stat.S_IMODE((home / agent.config).stat().st_mode) & 0o077 == 0, "the file holds the key"
    if agent.skill:
        assert (home / agent.skill).is_symlink() and (home / agent.skill / "SKILL.md").is_file()
    if agent.rules:
        rules = (home / agent.rules).read_text(encoding="utf-8")
        assert f"AI Council is connected to {agent.name} on this machine" in rules, rules
    assert any(line.startswith(f"  - {agent.name} (") and line.endswith(f"Council installed {agent.levels}")
               for line in report.splitlines()), report


@pytest.mark.parametrize("agent", EVERY, ids=IDS)
def test_a_second_install_changes_nothing_and_the_uninstall_gives_back_the_settings(
    tmp_path: Path, served_council: Served, fake_mcp: str, agent: Agent,
) -> None:
    home, _ = _install(tmp_path, served_council, fake_mcp, agent)
    first = (home / agent.config).read_text(encoding="utf-8")
    assert "ai-council" in _servers(agent, _doc(home, agent)), "control: Council was there to take out"
    _install(tmp_path, served_council, fake_mcp, agent)
    assert (home / agent.config).read_text(encoding="utf-8") == first
    assert _uninstall(tmp_path / "alone" / "install-hooks.sh", home).returncode == 0
    if agent in (GROK, HERMES):
        assert (home / agent.config).read_text(encoding="utf-8") == agent.planted, "the bytes come back"
    else:
        assert _doc(home, agent) == _read(agent, agent.planted)
    if agent.skill:
        assert not (home / agent.skill).is_symlink(), "the link is gone, not left dangling"
    if agent.rules:
        assert not (home / agent.rules).exists(), "a rules file holding only Council's text goes with it"


#: A rules file of the person's own beside Council's text: pi's and oh-my-pi's AGENTS.md is theirs, and
#: Grok reads every file of its rules directory, so a rule of theirs sits beside Council's own file.
PERSON_RULES = "# My rules\n\nAnswer in short sentences.\n"


@pytest.mark.parametrize("agent", [GROK, PI, OMP], ids=["grok", "pi", "omp"])
def test_the_person_s_rules_stay_as_they_were_through_the_install_and_the_uninstall(
    tmp_path: Path, served_council: Served, fake_mcp: str, agent: Agent,
) -> None:
    own = tmp_path / "home" / (".grok/rules/mine.md" if agent is GROK else agent.rules)
    own.parent.mkdir(parents=True)
    own.write_text(PERSON_RULES, encoding="utf-8")
    home, _ = _install(tmp_path, served_council, fake_mcp, agent)
    council = (home / agent.rules).read_text(encoding="utf-8")
    assert "AI Council is connected to" in council, "control: Council's text is there to take out"
    if agent is GROK:
        assert own.read_text(encoding="utf-8") == PERSON_RULES, "Council writes a file of its own beside theirs"
    else:
        assert council.startswith(PERSON_RULES), "the person's text stays first, Council's block after it"
    assert _uninstall(tmp_path / "alone" / "install-hooks.sh", home).returncode == 0
    assert own.read_text(encoding="utf-8") == PERSON_RULES, "the person's rules come back byte for byte"
    assert (home / agent.rules).exists() is (agent is not GROK)


def test_hermes_gets_no_rules_file_and_the_report_says_the_agent_has_none(
    tmp_path: Path, served_council: Served, fake_mcp: str,
) -> None:
    """Hermes's one user-level file, ``SOUL.md``, is the agent's identity: written, it replaces Hermes's
    own (measured on 0.23.3) — so nothing is written, and the report names the level as one Hermes lacks."""
    home, report = _install(tmp_path, served_council, fake_mcp, HERMES)
    assert not (home / ".hermes" / "SOUL.md").exists()
    assert not (home / ".hermes" / "AGENTS.md").exists()
    lines = report.splitlines()
    at = next(i for i, line in enumerate(lines) if line.startswith(f"  - {HERMES.name} ("))
    block = lines[at + 1:next((i for i in range(at + 1, len(lines)) if lines[i].startswith("  - ")), len(lines))]
    assert "      not installed: rules (the agent has none)" in block, report


@pytest.mark.parametrize("agent", EVERY, ids=IDS)
def test_without_a_key_the_header_names_the_variable_and_a_later_run_keeps_a_key(
    tmp_path: Path, served_council: Served, fake_mcp: str, agent: Agent,
) -> None:
    home, _ = _install(tmp_path, served_council, fake_mcp, agent, AI_COUNCIL_API_TOKEN="")
    assert _servers(agent, _doc(home, agent))["ai-council"] == _expected(agent, fake_mcp, PLACEHOLDER, home)
    _install(tmp_path, served_council, fake_mcp, agent)
    _install(tmp_path, served_council, fake_mcp, agent, AI_COUNCIL_API_TOKEN="")
    assert _servers(agent, _doc(home, agent))["ai-council"] == _expected(agent, fake_mcp, KEY, home)


def test_grok_gets_council_s_own_hooks_file_with_the_program_on_post_tool_use(
    tmp_path: Path, served_council: Served, fake_mcp: str,
) -> None:
    """PostToolUse, with the agent named and the timeout written out: measured on Grok 1.0.92, a
    hook's text reaches the model from a tool event and not from the prompt (HK-6.3)."""
    mine = tmp_path / "home" / ".grok" / "hooks" / "mine.json"
    mine.parent.mkdir(parents=True)
    mine.write_text('{"hooks": {}}\n', encoding="utf-8")
    home, _ = _install(tmp_path, served_council, fake_mcp, GROK)
    doc = json.loads((home / GROK_HOOKS).read_text(encoding="utf-8"))
    program = home / ".claude" / "hooks" / "ai-council-bin" / "council-hooks"
    writes = ("ai-council__store_knowledge|ai-council__update_knowledge|"
              "ai-council__batch_store_knowledge|ai-council__store_knowledge_files")
    cited = "|".join(f"ai-council__{tool}" for tool in (
        "store_knowledge", "update_knowledge", "merge_knowledge", "store_knowledge_files"))
    links = "|".join(f"ai-council__{tool}" for tool in (
        "list_knowledge", "get_knowledge", "brief_me_on", "list_conventions", "ask_question", "store_knowledge"))
    telemetry = {"type": "command", "command": f"{program} --agent grok-build agent-telemetry", "timeout": 10}
    sweep = {"type": "command", "command": f"{program} --agent grok-build cleanup-dedup", "timeout": 5}
    assert doc == {"hooks": {"PostToolUse": [
        {"hooks": [{"type": "command", "command": f"{program} --agent grok-build update-notice", "timeout": 5}]},
        {"hooks": [{"type": "command", "command": f"{program} --agent grok-build doc-reminder", "timeout": 5}]},
        {"matcher": writes, "hooks": [
            {"type": "command", "command": f"{program} --agent grok-build knowledge-tree", "timeout": 10}]},
        {"matcher": cited, "hooks": [
            {"type": "command", "command": f"{program} --agent grok-build knowledge-provenance", "timeout": 10}]},
        {"matcher": links, "hooks": [
            {"type": "command", "command": f"{program} --agent grok-build session-link", "timeout": 10}]},
        {"matcher": "run_terminal_command|write|search_replace", "hooks": [
            {"type": "command", "command": f"{program} --agent grok-build reanalyze", "timeout": 10}]},
        {"matcher": "run_terminal_command|write|search_replace|read_file", "hooks": [telemetry]},
    ], "Stop": [
        {"hooks": [{"type": "command", "command": f"{program} --agent grok-build completion-check", "timeout": 20}]},
        {"hooks": [{"type": "command", "command": f"{program} --agent grok-build finish-analysis", "timeout": 10}]},
        {"hooks": [{"type": "command", "command": f"{program} --agent grok-build knowledge-render-report",
                    "timeout": 10}]},
    ], "SessionStart": [{"hooks": [{"type": "command", "command": f"{program} --agent grok-build session-marker",
                                    "timeout": 5}]},
                        {"hooks": [{"type": "command", "command": f"{program} --agent grok-build self-update",
                                    "timeout": 10}]}, {"hooks": [telemetry]}, {"hooks": [sweep]}],
        "UserPromptSubmit": [{"hooks": [telemetry]}],
        "SessionEnd": [{"hooks": [telemetry]}, {"hooks": [sweep]}],
    }}, "knowledge-tree and session-link on Council's tools, as Grok names them after use_tool (1.0.92)"
    first = (home / GROK_HOOKS).read_bytes()
    _install(tmp_path, served_council, fake_mcp, GROK)
    assert (home / GROK_HOOKS).read_bytes() == first, "a second install changes nothing"
    assert _uninstall(tmp_path / "alone" / "install-hooks.sh", home).returncode == 0
    assert not (home / GROK_HOOKS).exists(), "Council's own file goes whole"
    assert mine.read_text(encoding="utf-8") == '{"hooks": {}}\n', "the person's hooks directory stays with their hook"


def test_a_hook_of_the_person_s_own_in_council_s_file_is_kept_by_the_uninstall(
    tmp_path: Path, served_council: Served, fake_mcp: str,
) -> None:
    home, _ = _install(tmp_path, served_council, fake_mcp, GROK)
    doc = json.loads((home / GROK_HOOKS).read_text(encoding="utf-8"))
    own = {"hooks": [{"type": "command", "command": "/usr/local/bin/my-hook"}]}
    doc["hooks"]["Stop"] = [own]
    (home / GROK_HOOKS).write_text(json.dumps(doc), encoding="utf-8")
    assert _uninstall(tmp_path / "alone" / "install-hooks.sh", home).returncode == 0
    assert json.loads((home / GROK_HOOKS).read_text(encoding="utf-8")) == {"hooks": {"Stop": [own]}}


#: hooks.md (hermes-agent 0.23.3), worked example 3: a pre_llm_call hook of the person's own.
HERMES_OWN_HOOK = (HERMES_DOCS + 'hooks:\n  pre_llm_call:\n'
                   '    - command: "~/.hermes/agent-hooks/inject-cwd-context.sh"\n')


def test_hermes_gets_the_program_s_update_notice_on_pre_llm_call_beside_the_person_s_own_hook(
    tmp_path: Path, served_council: Served, fake_mcp: str,
) -> None:
    """pre_llm_call, with the agent named and the timeout written out: measured on Hermes 0.23.3, it is
    the one event whose text reaches the model (HK-6.4). The approval Hermes asks for is said, not given."""
    home = tmp_path / "home"
    (home / ".hermes").mkdir(parents=True)
    (home / HERMES.config).write_text(HERMES_OWN_HOOK, encoding="utf-8")
    home, report = _install(tmp_path, served_council, fake_mcp, HERMES)
    program = home / ".claude" / "hooks" / "ai-council-bin" / "council-hooks"
    hooks = _doc(home, HERMES)["hooks"]
    assert hooks["pre_llm_call"] == [{"command": "~/.hermes/agent-hooks/inject-cwd-context.sh"},
                                     {"command": f"{program} --agent hermes update-notice", "timeout": 5}], hooks
    assert hooks["on_session_start"] == [{"command": f"{program} --agent hermes self-update", "timeout": 5}], (
        "the install is checked for a newer version when a Hermes session starts (HK-7.34)", hooks)
    assert "Hermes runs each of them only once you approve it" in report, report
    allowlist = home / ".hermes" / "shell-hooks-allowlist.json"
    assert not allowlist.exists(), "the installer never approves a hook for the person"
    first = (home / HERMES.config).read_text(encoding="utf-8")
    _install(tmp_path, served_council, fake_mcp, HERMES)
    assert (home / HERMES.config).read_text(encoding="utf-8") == first, "a second install changes nothing"
    assert _uninstall(tmp_path / "alone" / "install-hooks.sh", home).returncode == 0
    assert (home / HERMES.config).read_text(encoding="utf-8") == HERMES_OWN_HOOK, "the person's file comes back"


#: Council's plugin as each agent that runs plugins in its own process gets it (HK-6.6, HK-6.7): the file
#: the installer ships, the directory under the agent's own, and the event update-notice runs on.
OPENCODE = Agent("opencode", ".config/opencode", "hooks, mcp, skill, rules", ".config/opencode/opencode.jsonc",
                 '{"$schema": "https://opencode.ai/config.json"}\n')
PLUGINS = {
    "pi": (PI, "pi", _installer_tests.HOOKS_PKG / "pi_extension" / "ai-council.js", "extensions",
           {"session_start": ["session-marker", "agent-telemetry", "self-update", "cleanup-dedup"],
            "before_agent_start": ["update-notice", "doc-reminder", "agent-telemetry"],
            "tool_result": ["knowledge-tree", "knowledge-provenance", "session-link", "reanalyze", "agent-telemetry"],
            "agent_before_settle": ["finish-analysis", "knowledge-render-report"],
            "session_shutdown": ["agent-telemetry", "cleanup-dedup"]}),
    "omp": (OMP, "oh-my-pi", _installer_tests.HOOKS_PKG / "pi_extension" / "ai-council.js", "extensions",
            {"session_start": ["session-marker", "agent-telemetry", "self-update", "cleanup-dedup"],
             "before_agent_start": ["update-notice", "doc-reminder", "agent-telemetry"],
             "tool_result": ["reanalyze", "agent-telemetry"],
             "session_stop": ["finish-analysis", "knowledge-render-report"],
             "session_shutdown": ["agent-telemetry", "cleanup-dedup"]}),
    "opencode": (OPENCODE, "opencode", _installer_tests.HOOKS_PKG / "opencode_plugin" / "ai-council.js", "plugins",
                 {"plugin.setup": ["self-update"],
                  "session.context": ["update-notice", "doc-reminder"],
                  "session.prompt": ["session-marker", "agent-telemetry"],
                  "tool.execute.after": ["knowledge-tree", "knowledge-provenance", "session-link", "reanalyze",
                                         "agent-telemetry"]}),
}


@pytest.mark.parametrize("case", list(PLUGINS))
def test_an_agent_that_runs_plugins_gets_council_s_plugin_with_the_program_on_its_measured_event(
    tmp_path: Path, served_council: Served, fake_mcp: str, case: str,
) -> None:
    """The event, with the agent named and the time limit written out, is the one measured to reach the
    model: ``before_agent_start`` in pi 1.6.0 and oh-my-pi 19.1.0, ``session.context`` in opencode 2.3.2.
    The plugin is the file the installer ships, byte for byte; what it runs is in ``registration.json``."""
    agent, agent_id, source, directory, hooks = PLUGINS[case]
    mine = tmp_path / "home" / agent.found_by / directory / "mine.js"
    mine.parent.mkdir(parents=True)
    mine.write_text("export default function () {}\n", encoding="utf-8")
    home, _ = _install(tmp_path, served_council, fake_mcp, agent)
    where = home / agent.found_by / directory / "ai-council"
    program = home / ".claude" / "hooks" / "ai-council-bin" / "council-hooks"
    assert (where / "index.js").read_bytes() == source.read_bytes()
    assert not (where / "index.js").is_symlink(), "a copy: a link into a working tree would make every edit live"
    registration = json.loads((where / "registration.json").read_text(encoding="utf-8"))
    assert registration == {"program": str(program), "agent": agent_id, "timeout_s": 5, "hooks": hooks}, registration
    first = {name: (where / name).read_bytes() for name in ("index.js", "registration.json")}
    _install(tmp_path, served_council, fake_mcp, agent)
    assert {name: (where / name).read_bytes() for name in first} == first, "a second install changes nothing"
    assert _uninstall(tmp_path / "alone" / "install-hooks.sh", home).returncode == 0
    assert not where.exists(), "Council's plugin directory goes whole"
    assert mine.read_text(encoding="utf-8") == "export default function () {}\n", "the person's plugin stays"


@pytest.mark.parametrize("case", list(PLUGINS))
def test_the_uninstall_takes_out_only_council_s_files_and_leaves_the_person_s_plugins(
    tmp_path: Path, served_council: Served, fake_mcp: str, case: str,
) -> None:
    agent, _, _, directory, _ = PLUGINS[case]
    own = tmp_path / "home" / agent.found_by / directory / "mine.ts"
    own.parent.mkdir(parents=True)
    own.write_text("export default function () {}\n", encoding="utf-8")
    home, _ = _install(tmp_path, served_council, fake_mcp, agent)
    where = home / agent.found_by / directory / "ai-council"
    (where / "notes.txt").write_text("the person's\n", encoding="utf-8")
    assert _uninstall(tmp_path / "alone" / "install-hooks.sh", home).returncode == 0
    assert sorted(path.name for path in where.iterdir()) == ["notes.txt"], "only Council's two files go"
    assert own.read_text(encoding="utf-8") == "export default function () {}\n"


def test_opencode_s_settings_are_not_edited_for_its_plugin(
    tmp_path: Path, served_council: Served, fake_mcp: str,
) -> None:
    """opencode V2 loads ``plugins/*/index.js`` by itself (measured on 2.3.2): Council writes no ``plugins``
    field into the person's settings."""
    home, _ = _install(tmp_path, served_council, fake_mcp, OPENCODE)
    doc = json.loads((home / OPENCODE.config).read_text(encoding="utf-8"))
    assert "plugins" not in doc, doc
