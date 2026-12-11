"""The installer's targets for GitHub Copilot in VS Code and in JetBrains IDEs, Kimi Code CLI and Factory
Droid (HK-7.5): Council's MCP server goes in — and the skill where the agent has a confirmed place —
a second run changes nothing, and ``--uninstall`` takes out only what Council put in.

Each entry has the shape its source shows:

- VS Code: ``<User>/mcp.json`` → ``servers`` — the file VS Code 1.122.1 itself writes with
  ``code --add-mcp`` (``{"servers": {…: {"type": "stdio", "command", "args", "env"}}, "inputs": []}``,
  recorded 2026-11-19 in a throwaway ``--user-data-dir``), here starting Council's stdio bridge;
- JetBrains: ``github-copilot/intellij/mcp.json`` → ``servers``, the same shape (codegraph
  ``copilot-jetbrains.ts``: the plugin documents parity with ``.vscode/mcp.json``), the bridge too;
- Kimi Code: ``~/.kimi-code/mcp.json`` → ``mcpServers`` — Council's stdio bridge ``{"command", "args",
  "env"}``, which Kimi starts in its working folder (HK-7.43, batch 3c); without a key the bridge's
  ``env`` carries none, since Kimi expands no ``${VAR}`` there but hands the bridge its own environment,
  where the bridge reads ``AI_COUNCIL_API_TOKEN``; it is found by what it keeps in its home (``sessions/``), its
  rules go into ``~/.kimi-code/AGENTS.md``, and Council's hooks are entries of ``[[hooks]]`` in
  ``~/.kimi-code/config.toml`` (HK-7.35, measured on 2.8.1);
- Factory Droid: ``~/.factory/mcp.json`` → ``mcpServers`` — Council's bridge ``{"type": "stdio", "command",
  "args", "env"}``, started in Droid's working folder (measured on 1.25.0, HK-7.43 batch 3c); without a
  key its ``env`` names ``${AI_COUNCIL_API_TOKEN}``, which Droid expands (measured). Council's hooks in
  ``~/.factory/hooks.json``,
  the events at the top of the file, and its rules block in ``~/.factory/AGENTS.md`` (HK-7.35, measured
  on droid 1.25.0).

What it does not see: whether any of these agents reads the entry — none can be run headless here,
so their cells in the agent × level table stay undated (HK-7.8); and macOS and Windows paths.
"""
from __future__ import annotations

import json
import stat
import tomllib
from dataclasses import dataclass
from pathlib import Path

import pytest

from tests.unit.test_hooks import jsonc_reader
from tests.unit.test_hooks import test_install_hooks as _installer_tests
from tests.unit.test_hooks.test_the_installer_names_the_agents_it_found import _run_install
from tests.unit.test_hooks.test_the_installer_removes_only_its_own import _uninstall

fake_mcp = _installer_tests.fake_mcp
served_council = _installer_tests.served_council
Served = tuple[str, Path]

KEY = "aic_copilot_ides_kimi_factory_test"
PERSON_SERVER = {"type": "stdio", "command": "my-server", "args": ["--stdio"]}


@dataclass(frozen=True)
class Agent:
    """One agent: the directory it is found by, its MCP file and key, the person's own keys there."""

    name: str
    found_by: str
    mcp: str
    key: str
    beside: dict
    skill: str = ""
    rules: str = ""
    hooks: str = ""


VSCODE = Agent("GitHub Copilot in VS Code", ".config/Code/User", ".config/Code/User/mcp.json", "servers",
               {"inputs": []})
JETBRAINS = Agent("GitHub Copilot in JetBrains IDEs", ".config/JetBrains",
                  ".config/github-copilot/intellij/mcp.json", "servers", {})
KIMI = Agent("Kimi Code CLI", ".kimi-code/sessions", ".kimi-code/mcp.json", "mcpServers", {},
             skill=".kimi-code/skills/ai-council", rules=".kimi-code/AGENTS.md", hooks=".kimi-code/config.toml")
FACTORY = Agent("Factory Droid", ".factory", ".factory/mcp.json", "mcpServers", {}, skill=".factory/skills/ai-council",
                rules=".factory/AGENTS.md", hooks=".factory/hooks.json")
EVERY = pytest.mark.parametrize(
    "agent", [VSCODE, JETBRAINS, KIMI, FACTORY], ids=["vscode", "jetbrains", "kimi", "factory"],
)


def _plant(home: Path, agent: Agent) -> dict:
    (home / agent.found_by).mkdir(parents=True, exist_ok=True)
    (home / agent.mcp).parent.mkdir(parents=True, exist_ok=True)
    planted = {agent.key: {"my-server": PERSON_SERVER}, **agent.beside}
    (home / agent.mcp).write_text(json.dumps(planted, indent="\t"), encoding="utf-8")
    return planted


def _install(tmp_path: Path, served: Served, mcp: str, agent: Agent, **env: str) -> tuple[Path, str]:
    home = tmp_path / "home"
    if not (home / agent.mcp).exists():
        _plant(home, agent)
    _, result = _run_install(tmp_path, served, mcp, (".claude",), **{"AI_COUNCIL_API_TOKEN": KEY, **env})
    assert result.returncode == 0, f"installer failed:\n{result.stdout}\n{result.stderr}"
    return home, result.stdout + result.stderr


def _doc(home: Path, agent: Agent) -> dict:
    return json.loads((home / agent.mcp).read_text(encoding="utf-8"))


def _expected(home: Path, agent: Agent, mcp: str, entry: dict, token: str = KEY) -> dict:
    program = home / ".claude" / "hooks" / "ai-council-bin" / "council-hooks"
    variables = {"AI_COUNCIL_MCP_URL": mcp, **({"AI_COUNCIL_MCP_TOKEN": token} if token else {})}
    if agent in (VSCODE, JETBRAINS):
        return {"type": "stdio", "command": str(program), "args": ["mcp-bridge", "--self-update"], "env": variables}
    bridge = {"command": str(program), "args": ["mcp-bridge"], "env": variables}
    return {"type": "stdio", **bridge} if agent is FACTORY else bridge


@EVERY
def test_council_lands_and_the_person_s_own_stays(
    tmp_path: Path, served_council: Served, fake_mcp: str, agent: Agent,
) -> None:
    home, report = _install(tmp_path, served_council, fake_mcp, agent)
    doc = _doc(home, agent)
    entry = doc[agent.key].pop("ai-council")
    assert entry == _expected(home, agent, fake_mcp, entry), entry
    assert doc == {agent.key: {"my-server": PERSON_SERVER}, **agent.beside}, "the person's own keys stay"
    assert stat.S_IMODE((home / agent.mcp).stat().st_mode) & 0o077 == 0, "the file holds the key"
    if agent.skill:
        assert (home / agent.skill).is_symlink() and (home / agent.skill / "SKILL.md").is_file()
    if agent.rules:
        assert "ai-council" in (home / agent.rules).read_text(encoding="utf-8"), "Council's rules block"
    if agent is KIMI:
        hooks = tomllib.loads((home / agent.hooks).read_text(encoding="utf-8"))["hooks"]
        # session-marker opens the session's start, so the bridge's first tool call carries the session
        assert hooks[0]["event"] == "SessionStart" and hooks[0]["command"].endswith("--agent kimi-code session-marker")
        assert hooks[1]["event"] == "SessionStart" and hooks[1]["command"].endswith("--agent kimi-code self-update")
        assert all(set(hook) <= {"event", "matcher", "command", "timeout"} for hook in hooks), hooks
    elif agent.hooks:
        hooks = json.loads((home / agent.hooks).read_text(encoding="utf-8"))
        assert "hooks" not in hooks, "the events stand at the top of the file, no wrapper"
        assert "--agent factory-droid session-marker" in hooks["SessionStart"][0]["hooks"][0]["command"], hooks
        assert "--agent factory-droid self-update" in hooks["SessionStart"][1]["hooks"][0]["command"], hooks
    levels = ", ".join([*(["hooks"] if agent.hooks else []), "mcp", *(["skill"] if agent.skill else []),
                        *(["rules"] if agent.rules else [])])
    assert any(line.startswith(f"  - {agent.name} (") and line.endswith(f"Council installed {levels}")
               for line in report.splitlines()), report


@EVERY
def test_a_second_install_changes_nothing(
    tmp_path: Path, served_council: Served, fake_mcp: str, agent: Agent,
) -> None:
    home, _ = _install(tmp_path, served_council, fake_mcp, agent)
    first = (home / agent.mcp).read_bytes()
    assert "ai-council" in _doc(home, agent)[agent.key], "control: the first install wrote Council's entry"
    _install(tmp_path, served_council, fake_mcp, agent)
    assert (home / agent.mcp).read_bytes() == first


@EVERY
def test_the_uninstall_gives_back_what_was_there(
    tmp_path: Path, served_council: Served, fake_mcp: str, agent: Agent,
) -> None:
    home = tmp_path / "home"
    planted = _plant(home, agent)
    _install(tmp_path, served_council, fake_mcp, agent)
    assert _doc(home, agent) != planted, "control: there was something to take out"
    result = _uninstall(tmp_path / "alone" / "install-hooks.sh", home)
    assert result.returncode == 0, result.stdout + result.stderr
    assert _doc(home, agent) == planted
    if agent.skill:
        assert not (home / agent.skill).is_symlink(), "the link is gone, not left dangling"
    if agent.rules:
        assert "ai-council" not in ((home / agent.rules).read_text(encoding="utf-8")
                                    if (home / agent.rules).exists() else ""), "the rules block is gone"


@EVERY
def test_a_run_without_a_key_keeps_the_key_the_last_run_wrote(
    tmp_path: Path, served_council: Served, fake_mcp: str, agent: Agent,
) -> None:
    home, _ = _install(tmp_path, served_council, fake_mcp, agent)
    _install(tmp_path, served_council, fake_mcp, agent, AI_COUNCIL_API_TOKEN="")
    entry = _doc(home, agent)[agent.key]["ai-council"]
    assert entry == _expected(home, agent, fake_mcp, entry), entry


@pytest.mark.parametrize("agent", [VSCODE, JETBRAINS], ids=["vscode", "jetbrains"])
def test_a_first_run_without_a_key_writes_no_server_and_says_why(
    tmp_path: Path, served_council: Served, fake_mcp: str, agent: Agent,
) -> None:
    """The bridge's environment is not known to take a variable for the key, so an entry without one
    would be refused by Council on every call: none is written, and it is said."""
    home, report = _install(tmp_path, served_council, fake_mcp, agent, AI_COUNCIL_API_TOKEN="")
    assert "ai-council" not in _doc(home, agent)[agent.key]
    assert f"{agent.name}: no API key was given" in report, report


def test_kimi_code_without_a_key_leaves_the_bridge_to_read_it_from_kimi_s_environment(
    tmp_path: Path, served_council: Served, fake_mcp: str,
) -> None:
    """Kimi Code expands no ``${VAR}`` in a server's ``env`` but hands the server its own environment
    (measured, HK-7.43 batch 3c), where the bridge reads ``AI_COUNCIL_API_TOKEN`` itself."""
    home, report = _install(tmp_path, served_council, fake_mcp, KIMI, AI_COUNCIL_API_TOKEN="")
    entry = _doc(home, KIMI)["mcpServers"]["ai-council"]
    assert entry == _expected(home, KIMI, fake_mcp, entry, token=""), entry
    assert "the bridge reads the one in $AI_COUNCIL_API_TOKEN of the agent's environment" in report, report


def test_factory_without_a_key_takes_the_key_from_the_environment(
    tmp_path: Path, served_council: Served, fake_mcp: str,
) -> None:
    home, _ = _install(tmp_path, served_council, fake_mcp, FACTORY, AI_COUNCIL_API_TOKEN="")
    entry = _doc(home, FACTORY)["mcpServers"]["ai-council"]
    assert entry == _expected(home, FACTORY, fake_mcp, entry, token="${AI_COUNCIL_API_TOKEN}"), entry


def test_a_vscode_file_with_comments_keeps_them_and_gets_council_s_server(
    tmp_path: Path, served_council: Served, fake_mcp: str,
) -> None:
    """VS Code reads its config as JSONC: Council's member is written and the person's comments stay."""
    home = tmp_path / "home"
    _plant(home, VSCODE)
    text = '{\n\t// my servers\n\t"servers": {\n\t\t"mine": {"type": "stdio", "command": "x"}\n\t}\n}\n'
    (home / VSCODE.mcp).write_text(text, encoding="utf-8")
    _install(tmp_path, served_council, fake_mcp, VSCODE)
    after = (home / VSCODE.mcp).read_text(encoding="utf-8")
    assert "\t// my servers" in after, after
    entry = jsonc_reader.loads(after)["servers"]["ai-council"]
    assert entry == _expected(home, VSCODE, fake_mcp, entry), entry
    assert _uninstall(tmp_path / "alone" / "install-hooks.sh", home).returncode == 0
    assert (home / VSCODE.mcp).read_text(encoding="utf-8") == text, "the uninstall gives the bytes back"


def _hooks_on(hooks: dict, event: str) -> dict[str, str]:
    """The Council hooks Droid runs on ``event``, by subcommand, each with its matcher."""
    return {group["hooks"][0]["command"].rsplit(" ", 1)[-1]: group.get("matcher", "") for group in hooks[event]}


def test_factory_hands_a_file_s_knowledge_over_by_refusing_a_call(
    tmp_path: Path, served_council: Served, fake_mcp: str,
) -> None:
    """Droid's model never reads a hook's text beside a call (HK-7.38): the file's context is queued and
    the hand-over refuses a call with it, both on every call the gate watches; Droid runs a call's hooks
    at once, so their order in the file is not what makes this work."""
    home, _ = _install(tmp_path, served_council, fake_mcp, FACTORY)
    hooks = json.loads((home / FACTORY.hooks).read_text(encoding="utf-8"))
    before = _hooks_on(hooks, "PreToolUse")
    calls = "^(Execute|Read|Create|Edit)$"
    assert {hook: before.get(hook) for hook in ("deliver-to-agent", "context", "kb-gate")} == {
        "deliver-to-agent": calls, "context": calls, "kb-gate": calls}, before
    after = _hooks_on(hooks, "PostToolUse")
    assert after.get("knowledge-read") == "^ai-council___(get_knowledge|brief_me_on)$", after


def test_factory_offers_a_recollection_before_a_call_that_acts(
    tmp_path: Path, served_council: Served, fake_mcp: str,
) -> None:
    """Droid's recollection is queued like a file's knowledge (HK-7.38 part 2b), and it is asked before
    the calls that act — a shell command, a new file, an edit — never before a read, as in Claude Code."""
    home, _ = _install(tmp_path, served_council, fake_mcp, FACTORY)
    hooks = json.loads((home / FACTORY.hooks).read_text(encoding="utf-8"))
    before = _hooks_on(hooks, "PreToolUse")
    assert before.get("recall-trigger") == "^(Execute|Create|Edit)$", before
