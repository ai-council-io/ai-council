"""The installer's targets for Gemini CLI, Antigravity, Cursor and opencode (HK-7.5, part 11a): MCP,
skill and rules where each has a documented place; their hooks wait for the dialects of HK-6.x.

The entries, each in the shape its own documentation shows (read 2026-11-20):

- Gemini CLI: ``~/.gemini/settings.json`` → ``mcpServers`` — the hook program's stdio bridge
  (``command``, ``args``, ``env``), which Gemini starts in its working folder, so each call names the
  tree it works in (measured on 0.70.0, HK-7.43), with ``trust: true`` (owner decision HK-D18:
  Council's tools run without asking, ``gemini -p`` included); ``${VAR}`` is expanded in settings,
  a server's ``env`` included;
- Antigravity: ``~/.gemini/config/mcp_config.json`` → ``mcpServers`` — the hook program's stdio bridge,
  which agy starts in its working folder and names in ``roots`` (measured on 1.5.20, HK-7.43 batch 3c);
  agy expands no ``${VAR}`` in a server's ``env`` but hands the server its own environment, so without
  a key the bridge's ``env`` carries none and the bridge reads ``AI_COUNCIL_API_TOKEN`` there;
- Cursor: ``~/.cursor/mcp.json`` → ``mcpServers`` — the hook program's stdio bridge, which Cursor starts in
  its own folder (measured on Cursor CLI 2026.12.02 with ``cursor-agent mcp list``, HK-7.43 batch 3d);
  Cursor hands a server none of its environment, so without a key the bridge's ``env`` names
  ``${env:AI_COUNCIL_API_TOKEN}``, which Cursor expands;
- opencode V2: ``opencode.jsonc`` → ``mcp.servers`` — the hook program's bridge as opencode writes a local
  server, ``{"type": "local", "command": [program, "mcp-bridge"], "environment", "codemode": false}``,
  started in opencode's working folder (measured on 2.3.2, HK-7.43); ``{env:NAME}`` is expanded in the
  environment. The planted file is the documentation's own JSONC example.

Gemini CLI and Antigravity share ``~/.gemini/GEMINI.md``: both write one block, named for both.
What it does not see: any of these agents reading the entries — none is on this machine (HK-7.8).
"""
from __future__ import annotations

import json
import stat
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from tests.hook_invocation_gate import hook_isolation_env
from tests.unit.test_hooks import jsonc_reader
from tests.unit.test_hooks import test_install_hooks as _installer_tests
from tests.unit.test_hooks.test_the_installer_names_the_agents_it_found import _run_install
from tests.unit.test_hooks.test_the_installer_removes_only_its_own import _uninstall

fake_mcp = _installer_tests.fake_mcp
served_council = _installer_tests.served_council
Served = tuple[str, Path]

KEY = "aic_gemini_antigravity_cursor_opencode_test"
PERSON_SERVER = {"command": "my-server"}
PERSON_TEXT = "# My own rules\n\nAnswer briefly.\n"
#: opencode.ai/docs/mcp-servers, the OAuth-disabled remote example, as the page prints it.
OPENCODE_DOCS = """{
  "$schema": "https://opencode.ai/config.json",
  "mcp": {
    "servers": {
      "context7": {
        "type": "remote",
        "url": "https://mcp.context7.com/mcp",
        "oauth": false,
        "headers": {
          "CONTEXT7_API_KEY": "{env:CONTEXT7_API_KEY}",
        },
      },
    },
  },
}
"""


@dataclass(frozen=True)
class Agent:
    name: str
    found_by: str
    levels: str
    mcp: str
    path: tuple[str, ...]
    entry: dict = field(default_factory=dict)
    placeholder: str = ""
    skill: str = ""
    rules: str = ""
    planted: str = ""
    #: The entry is the hook program's stdio bridge, not a remote one: ``args`` — ``command``, ``args``,
    #: ``env``; ``argv`` — the whole command line in ``command`` and the variables in ``environment``.
    bridge: str = ""


GEMINI = Agent("Gemini CLI", ".gemini", "hooks, mcp, skill, rules", ".gemini/settings.json", ("mcpServers",),
               {"trust": True}, "${AI_COUNCIL_API_TOKEN}", ".gemini/skills/ai-council", ".gemini/GEMINI.md",
               bridge="args")
ANTIGRAVITY = Agent("Antigravity", ".gemini/config", "hooks, mcp, skill, rules", ".gemini/config/mcp_config.json",
                    ("mcpServers",), {}, "", ".gemini/config/skills/ai-council", ".gemini/GEMINI.md",
                    bridge="args")
CURSOR = Agent("Cursor", ".cursor", "hooks, mcp", ".cursor/mcp.json", ("mcpServers",), {},
               "${env:AI_COUNCIL_API_TOKEN}", bridge="args")
OPENCODE = Agent("opencode", ".config/opencode", "hooks, mcp, skill, rules", ".config/opencode/opencode.jsonc",
                 ("mcp", "servers"), {"type": "local", "codemode": False},
                 "{env:AI_COUNCIL_API_TOKEN}", ".config/opencode/skills/ai-council", ".config/opencode/AGENTS.md",
                 OPENCODE_DOCS, bridge="argv")
EVERY = [GEMINI, ANTIGRAVITY, CURSOR, OPENCODE]
IDS = ["gemini", "antigravity", "cursor", "opencode"]


#: The knowledge tools session-link is reported for (council_hooks::hooks::session_link::LINKED).
#: The writes knowledge-provenance cites the session's files on (council_hooks::hooks::knowledge_provenance).
CITED = ("store_knowledge", "update_knowledge", "merge_knowledge", "store_knowledge_files")
LINKED = ("list_knowledge", "get_knowledge", "brief_me_on", "list_conventions", "ask_question", "store_knowledge")

def _servers(doc: dict, agent: Agent) -> dict:
    for key in agent.path:
        doc = doc[key]
    return doc


def _expected(agent: Agent, mcp: str, token: str, home: Path) -> dict:
    entry = {key: (mcp if value == "URL" else value) for key, value in agent.entry.items()}
    program = str(home / ".claude" / "hooks" / "ai-council-bin" / "council-hooks")
    variables = {"AI_COUNCIL_MCP_URL": mcp, **({"AI_COUNCIL_MCP_TOKEN": token} if token else {})}
    if agent.bridge == "argv":
        return {**entry, "command": [program, "mcp-bridge"], "environment": variables}
    if agent.bridge:
        return {**entry, "command": program, "args": ["mcp-bridge"], "env": variables}
    return {**entry, "headers": {"Authorization": f"Bearer {token}"}}


def _plant(home: Path, agent: Agent) -> None:
    (home / agent.found_by).mkdir(parents=True, exist_ok=True)
    (home / agent.mcp).parent.mkdir(parents=True, exist_ok=True)
    if not (home / agent.mcp).exists():
        text = agent.planted or json.dumps({"mcpServers": {"my-server": PERSON_SERVER}}, indent=2)
        (home / agent.mcp).write_text(text, encoding="utf-8")
    if agent.rules:
        (home / agent.rules).parent.mkdir(parents=True, exist_ok=True)
        if not (home / agent.rules).exists():
            (home / agent.rules).write_text(PERSON_TEXT, encoding="utf-8")


def _install(tmp_path: Path, served: Served, mcp: str, agent: Agent, **env: str) -> tuple[Path, str]:
    home = tmp_path / "home"
    _plant(home, agent)
    _, result = _run_install(tmp_path, served, mcp, (".claude",), **{"AI_COUNCIL_API_TOKEN": KEY, **env})
    assert result.returncode == 0, f"installer failed:\n{result.stdout}\n{result.stderr}"
    return home, result.stdout + result.stderr


def _doc(home: Path, agent: Agent) -> dict:
    return jsonc_reader.loads((home / agent.mcp).read_text(encoding="utf-8"))


@pytest.mark.parametrize("agent", EVERY, ids=IDS)
def test_council_lands_at_the_levels_the_agent_has_and_the_person_s_own_stay(
    tmp_path: Path, served_council: Served, fake_mcp: str, agent: Agent,
) -> None:
    home, report = _install(tmp_path, served_council, fake_mcp, agent)
    before = jsonc_reader.loads(agent.planted or json.dumps({"mcpServers": {"my-server": PERSON_SERVER}}))
    doc = _doc(home, agent)
    assert _servers(doc, agent).pop("ai-council") == _expected(agent, fake_mcp, KEY, home), doc
    if agent is GEMINI:
        hooks = doc.pop("hooks")
        groups = (len(hooks["BeforeAgent"]), len(hooks["AfterTool"]))
        assert groups == (3, 5), "control: Council's hooks are the groups there"
    assert doc == before, "the person's settings read as before"
    assert stat.S_IMODE((home / agent.mcp).stat().st_mode) & 0o077 == 0, "the file holds the key"
    if agent.skill:
        assert (home / agent.skill).is_symlink() and (home / agent.skill / "SKILL.md").is_file()
    if agent.rules:
        rules = (home / agent.rules).read_text(encoding="utf-8")
        assert rules.startswith(PERSON_TEXT) and "AI Council is connected to" in rules, rules
    assert any(line.startswith(f"  - {agent.name} (") and line.endswith(f"Council installed {agent.levels}")
               for line in report.splitlines()), report


@pytest.mark.parametrize("agent", EVERY, ids=IDS)
def test_a_second_install_changes_nothing_and_the_uninstall_gives_back_what_was_there(
    tmp_path: Path, served_council: Served, fake_mcp: str, agent: Agent,
) -> None:
    home, _ = _install(tmp_path, served_council, fake_mcp, agent)
    files = [p for p in (agent.mcp, agent.rules) if p]
    first = {p: (home / p).read_text(encoding="utf-8") for p in files}
    assert "ai-council" in _servers(_doc(home, agent), agent), "control: Council was there to take out"
    _install(tmp_path, served_council, fake_mcp, agent)
    assert {p: (home / p).read_text(encoding="utf-8") for p in files} == first
    assert _uninstall(tmp_path / "alone" / "install-hooks.sh", home).returncode == 0
    planted = jsonc_reader.loads(agent.planted or json.dumps({"mcpServers": {"my-server": PERSON_SERVER}}))
    assert _doc(home, agent) == planted, "the person's settings, without Council's server"
    if agent.rules:
        assert (home / agent.rules).read_text(encoding="utf-8") == PERSON_TEXT
    if agent.skill:
        assert not (home / agent.skill).is_symlink(), "the link is gone, not left dangling"


def test_opencode_s_documented_config_keeps_its_bytes_through_install_and_uninstall(
    tmp_path: Path, served_council: Served, fake_mcp: str,
) -> None:
    home, _ = _install(tmp_path, served_council, fake_mcp, OPENCODE)
    after = (home / OPENCODE.mcp).read_text(encoding="utf-8")
    assert "ai-council" in jsonc_reader.loads(after)["mcp"]["servers"], "control: Council was written"
    assert after.startswith(OPENCODE_DOCS.rsplit("    },\n  },\n}", 1)[0]), after
    assert _uninstall(tmp_path / "alone" / "install-hooks.sh", home).returncode == 0
    assert (home / OPENCODE.mcp).read_text(encoding="utf-8") == OPENCODE_DOCS


@pytest.mark.parametrize("agent", [GEMINI, CURSOR, OPENCODE], ids=["gemini", "cursor", "opencode"])
def test_without_a_key_the_header_names_the_variable_in_the_agent_s_own_syntax(
    tmp_path: Path, served_council: Served, fake_mcp: str, agent: Agent,
) -> None:
    home, _ = _install(tmp_path, served_council, fake_mcp, agent, AI_COUNCIL_API_TOKEN="")
    assert _servers(_doc(home, agent), agent)["ai-council"] == _expected(agent, fake_mcp, agent.placeholder, home)


def test_antigravity_without_a_key_leaves_the_bridge_to_read_it_from_agy_s_environment(
    tmp_path: Path, served_council: Served, fake_mcp: str,
) -> None:
    home, report = _install(tmp_path, served_council, fake_mcp, ANTIGRAVITY, AI_COUNCIL_API_TOKEN="")
    entry = _servers(_doc(home, ANTIGRAVITY), ANTIGRAVITY)["ai-council"]
    assert entry == _expected(ANTIGRAVITY, fake_mcp, "", home), entry
    assert "the bridge reads the one in $AI_COUNCIL_API_TOKEN of the agent's environment" in report, report


def test_gemini_and_antigravity_write_one_block_into_their_shared_gemini_md(
    tmp_path: Path, served_council: Served, fake_mcp: str,
) -> None:
    home = tmp_path / "home"
    _plant(home, GEMINI)
    _plant(home, ANTIGRAVITY)
    _install(tmp_path, served_council, fake_mcp, GEMINI)
    first = (home / GEMINI.rules).read_text(encoding="utf-8")
    assert first.count("AI Council is connected to Gemini CLI and Antigravity") == 1, first
    _install(tmp_path, served_council, fake_mcp, GEMINI)
    assert (home / GEMINI.rules).read_text(encoding="utf-8") == first, "the two targets agree on the block"


def test_antigravity_s_own_target_writes_the_shared_block_in_gemini_md(
    tmp_path: Path, served_council: Served, fake_mcp: str,
) -> None:
    """Run alone: where Antigravity is installed, so is a found Gemini CLI, whose target writes the same
    block — only the program's Antigravity step by itself shows whose block it is."""
    home, _ = _install(tmp_path, served_council, fake_mcp, ANTIGRAVITY)
    (home / ".gemini" / "GEMINI.md").unlink()
    program = home / ".claude" / "hooks" / "ai-council-bin" / "council-hooks"
    env = {**hook_isolation_env(), "HOME": str(home), "PATH": "/usr/bin:/bin", "AI_COUNCIL_API_TOKEN": KEY,
           "AI_COUNCIL_HOOKS_ROOT": str(home / ".claude" / "hooks")}
    result = subprocess.run([str(program), "install", "antigravity", "install", "--mcp-url", fake_mcp],
                            capture_output=True, text=True, env=env, check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Gemini CLI and Antigravity" in (home / ".gemini" / "GEMINI.md").read_text(encoding="utf-8")
    assert not (home / ".gemini" / "config" / "GEMINI.md").exists()


#: antigravity.google/docs/hooks.md, the documented example: a hook of the person's own in the shared file.
ANTIGRAVITY_OWN_HOOKS = {"my-linter-hook": {"PostToolUse": [{"matcher": "run_command", "hooks": [
    {"type": "command", "command": "./scripts/lint.sh", "timeout": 10}]}]}}


def test_antigravity_gets_council_s_entry_in_its_hooks_file_beside_the_person_s_own(
    tmp_path: Path, served_council: Served, fake_mcp: str,
) -> None:
    """PreInvocation, with the agent named and the timeout (seconds) written out: measured on Antigravity
    CLI 1.5.14, a systemMessage step injected there reaches the model (HK-6.9)."""
    hooks_file = tmp_path / "home" / ".gemini" / "config" / "hooks.json"
    hooks_file.parent.mkdir(parents=True)
    hooks_file.write_text(json.dumps(ANTIGRAVITY_OWN_HOOKS, indent=2), encoding="utf-8")
    home, _ = _install(tmp_path, served_council, fake_mcp, ANTIGRAVITY)
    program = home / ".claude" / "hooks" / "ai-council-bin" / "council-hooks"
    doc = json.loads(hooks_file.read_text(encoding="utf-8"))
    telemetry = f"{program} --agent antigravity agent-telemetry"
    assert doc.pop("ai-council") == {
        "SessionStart": [{"type": "command", "command": f"{program} --agent antigravity session-marker", "timeout": 5},
                         {"type": "command", "command": telemetry, "timeout": 5},
                         {"type": "command", "command": f"{program} --agent antigravity self-update", "timeout": 5},
                         {"type": "command", "command": f"{program} --agent antigravity cleanup-dedup", "timeout": 5}],
        "PreInvocation": [
            {"type": "command", "command": f"{program} --agent antigravity update-notice", "timeout": 5},
            {"type": "command", "command": f"{program} --agent antigravity doc-reminder", "timeout": 5},
            {"type": "command", "command": f"{program} --agent antigravity project-conventions", "timeout": 35}],
        "PostToolUse": [{"matcher": "run_command|write_file|edit_file", "hooks": [
            {"type": "command", "command": f"{program} --agent antigravity reanalyze", "timeout": 5}]},
                        {"matcher": "run_command|write_file|edit_file|read_file", "hooks": [
            {"type": "command", "command": telemetry, "timeout": 5}]}],
        "Stop": [{"type": "command", "command": f"{program} --agent antigravity finish-analysis", "timeout": 5},
                 {"type": "command", "command": f"{program} --agent antigravity knowledge-render-report",
                  "timeout": 5}],
    }, "the PostToolUse payload carries the written path and the session's cwd (recorded on 1.5.14)"
    assert doc == ANTIGRAVITY_OWN_HOOKS, "the person's own hooks stay"
    first = hooks_file.read_bytes()
    _install(tmp_path, served_council, fake_mcp, ANTIGRAVITY)
    assert hooks_file.read_bytes() == first, "a second install changes nothing"
    assert _uninstall(tmp_path / "alone" / "install-hooks.sh", home).returncode == 0
    assert json.loads(hooks_file.read_text(encoding="utf-8")) == ANTIGRAVITY_OWN_HOOKS


def test_antigravity_s_hooks_file_goes_when_council_s_entry_was_all_it_held(
    tmp_path: Path, served_council: Served, fake_mcp: str,
) -> None:
    home, _ = _install(tmp_path, served_council, fake_mcp, ANTIGRAVITY)
    hooks_file = home / ".gemini" / "config" / "hooks.json"
    assert set(json.loads(hooks_file.read_text(encoding="utf-8"))) == {"ai-council"}, "control: Council's entry alone"
    assert _uninstall(tmp_path / "alone" / "install-hooks.sh", home).returncode == 0
    assert not hooks_file.exists()


#: geminicli.com/docs/hooks (0.70.0 bundle, hooks/writing-hooks.md): a hook of the person's own, beside a
#: comment Gemini's settings may carry.
GEMINI_OWN = """{
  // the person's own
  "hooks": {
    "BeforeTool": [{"matcher": "write_file", "hooks": [{"type": "command", "command": "./lint.sh"}]}]
  }
}
"""


def test_gemini_gets_the_program_on_before_agent_beside_the_person_s_hook_and_comment(
    tmp_path: Path, served_council: Served, fake_mcp: str,
) -> None:
    """BeforeAgent, with the agent named and the timeout in milliseconds as Gemini counts it: measured on
    Gemini CLI 0.70.0, its additionalContext reaches the model (HK-6.9). ``|| exit 1``: a missing program
    exits 127, which Gemini takes as a refusal of the whole turn; exit 1 is only a warning."""
    settings = tmp_path / "home" / GEMINI.mcp
    settings.parent.mkdir(parents=True)
    settings.write_text(GEMINI_OWN, encoding="utf-8")
    home, _ = _install(tmp_path, served_council, fake_mcp, GEMINI)
    program = home / ".claude" / "hooks" / "ai-council-bin" / "council-hooks"
    text = settings.read_text(encoding="utf-8")
    assert "// the person's own" in text, "the person's comment stays"
    hooks = jsonc_reader.loads(text)["hooks"]
    notice = f"{program} --agent gemini-cli update-notice || exit 1"
    telemetry = {"hooks": [{"type": "command", "command": f"{program} --agent gemini-cli agent-telemetry || exit 1",
                            "timeout": 10000}]}
    remind = f"{program} --agent gemini-cli doc-reminder || exit 1"
    assert hooks["BeforeAgent"] == [{"hooks": [{"type": "command", "command": notice, "timeout": 5000}]},
                                    {"hooks": [{"type": "command", "command": remind, "timeout": 5000}]},
                                    telemetry], hooks
    update = {"hooks": [{"type": "command", "command": f"{program} --agent gemini-cli self-update || exit 1",
                         "timeout": 10000}]}
    sweep = {"hooks": [{"type": "command", "command": f"{program} --agent gemini-cli cleanup-dedup || exit 1",
                        "timeout": 5000}]}
    marker = {"hooks": [{"type": "command", "command": f"{program} --agent gemini-cli session-marker || exit 1",
                         "timeout": 5000}]}
    assert hooks["SessionStart"] == [marker, update, telemetry, sweep] and hooks["SessionEnd"] == [telemetry, sweep], (
        "the session published for Council's bridge first, then self-update and telemetry on Gemini's session start, "
        "telemetry on its end (0.70.0); the session's state dropped after its telemetry went")
    check = f"{program} --agent gemini-cli completion-check || exit 1"
    end = f"{program} --agent gemini-cli finish-analysis || exit 1"
    sent = f"{program} --agent gemini-cli knowledge-render-report || exit 1"
    assert hooks["AfterAgent"] == [{"hooks": [{"type": "command", "command": check, "timeout": 20000}]},
                                   {"hooks": [{"type": "command", "command": end, "timeout": 10000}]},
                                   {"hooks": [{"type": "command", "command": sent, "timeout": 10000}]}], (
        "the end of a turn is Gemini's AfterAgent (measured on 0.70.0)")
    assert hooks["AfterTool"] == [{"matcher": (
        "mcp_ai-council_store_knowledge|mcp_ai-council_update_knowledge|"
        "mcp_ai-council_batch_store_knowledge|mcp_ai-council_store_knowledge_files"), "hooks": [
        {"type": "command", "command": f"{program} --agent gemini-cli knowledge-tree || exit 1", "timeout": 10000}]},
        {"matcher": "|".join(f"mcp_ai-council_{tool}" for tool in CITED), "hooks": [
        {"type": "command", "command": f"{program} --agent gemini-cli knowledge-provenance || exit 1",
         "timeout": 10000}]},
        {"matcher": "|".join(f"mcp_ai-council_{tool}" for tool in LINKED), "hooks": [
        {"type": "command", "command": f"{program} --agent gemini-cli session-link || exit 1", "timeout": 10000}]},
        {"matcher": "run_shell_command|write_file|replace", "hooks": [
        {"type": "command", "command": f"{program} --agent gemini-cli reanalyze || exit 1", "timeout": 10000}]},
        {"matcher": "run_shell_command|write_file|replace|read_file", **telemetry}], (
        "AfterTool of Council's writes, named mcp_ai-council_<tool> (measured on 0.70.0)")
    assert hooks["BeforeTool"] == jsonc_reader.loads(GEMINI_OWN)["hooks"]["BeforeTool"], "the person's hook stays"
    first = settings.read_bytes()
    _install(tmp_path, served_council, fake_mcp, GEMINI)
    assert settings.read_bytes() == first, "a second install changes nothing"
    assert _uninstall(tmp_path / "alone" / "install-hooks.sh", home).returncode == 0
    after = jsonc_reader.loads(settings.read_text(encoding="utf-8"))
    assert after.get("hooks") == jsonc_reader.loads(GEMINI_OWN)["hooks"], after


#: cursor.com/docs/hooks (read 2026-11-25): a user hooks file of the person's own, its command relative to
#: ``~/.cursor`` as the page tells a user hook to write it.
CURSOR_OWN_HOOKS = {"version": 1, "hooks": {"afterFileEdit": [{"command": "./hooks/format.sh"}]}}


def _cursor_expected(program: Path) -> dict[str, list[dict]]:
    def hook(name: str, timeout: int = 10) -> dict:
        return {"command": f"{program} --agent cursor {name}", "timeout": timeout}
    return {
        "sessionStart": [hook("session-marker", 5), hook("agent-telemetry"), hook("self-update"),
                         hook("cleanup-dedup", 5)],
        "beforeSubmitPrompt": [hook("agent-telemetry")],
        "postToolUse": [hook("update-notice", 5), hook("doc-reminder", 5), hook("agent-telemetry"),
                        hook("reanalyze")],
        "afterFileEdit": [hook("reanalyze"), hook("agent-telemetry")],
        "afterMCPExecution": [hook("knowledge-tree"), hook("knowledge-provenance"), hook("session-link")],
        "stop": [hook("completion-check", 20), hook("finish-analysis"), hook("knowledge-render-report")],
        "sessionEnd": [hook("agent-telemetry"), hook("cleanup-dedup", 5)],
    }


def test_cursor_gets_council_s_hooks_in_its_hooks_file_beside_the_person_s_own(
    tmp_path: Path, served_council: Served, fake_mcp: str,
) -> None:
    """Built from Cursor's documentation, not checked live (HK-D14): ``additional_context`` of
    ``postToolUse`` is the one awaited channel to the model, so the notices go there; edits come from
    ``afterFileEdit``, Council's tool calls from ``afterMCPExecution``; a ``stop`` that completed ends a turn.
    No matcher: which field Cursor matches on each event is not documented, and the hooks filter themselves."""
    hooks_file = tmp_path / "home" / ".cursor" / "hooks.json"
    hooks_file.parent.mkdir(parents=True)
    hooks_file.write_text(json.dumps(CURSOR_OWN_HOOKS, indent=2), encoding="utf-8")
    home, report = _install(tmp_path, served_council, fake_mcp, CURSOR)
    program = home / ".claude" / "hooks" / "ai-council-bin" / "council-hooks"
    doc = json.loads(hooks_file.read_text(encoding="utf-8"))
    assert doc["version"] == 1
    own_edit = doc["hooks"]["afterFileEdit"].pop(0)
    assert own_edit == CURSOR_OWN_HOOKS["hooks"]["afterFileEdit"][0], "the person's own hook stays first"
    assert doc["hooks"] == _cursor_expected(program)
    assert "not checked in a live Cursor" in report and "documentation" in report, report
    first = hooks_file.read_bytes()
    _install(tmp_path, served_council, fake_mcp, CURSOR)
    assert hooks_file.read_bytes() == first, "a second install changes nothing"
    assert _uninstall(tmp_path / "alone" / "install-hooks.sh", home).returncode == 0
    assert json.loads(hooks_file.read_text(encoding="utf-8")) == CURSOR_OWN_HOOKS


def test_council_is_told_cursor_s_hooks_are_installed_and_not_checked_live(
    tmp_path: Path, served_council: Served, fake_mcp: str,
) -> None:
    """HK-D14, invariant 11: what the install tells Council keeps "not checked live" apart from what is
    not installed — Cursor's hooks are in its hooks file, so they are never among what it lacks."""
    home, _ = _install(tmp_path, served_council, fake_mcp, CURSOR)
    report = json.loads((home / ".claude" / "hooks" / ".ai-council-install-report.json").read_text(encoding="utf-8"))
    cursor = next(agent for agent in report["agents"] if agent["id"] == "cursor")
    assert "hooks" in cursor["installed"], cursor
    assert [x for x in cursor["not_checked_live"] if x.startswith("hooks: ")], cursor
    assert "documentation" in cursor["not_checked_live"][0], cursor
    assert not [x for x in cursor["missing"] if x.startswith("hooks")], cursor
    others = [agent for agent in report["agents"] if agent["id"] != "cursor"]
    assert all(agent["not_checked_live"] == [] for agent in others), others


def test_hooks_cursor_s_target_could_not_write_are_not_installed_and_not_called_unchecked(
    tmp_path: Path, served_council: Served, fake_mcp: str,
) -> None:
    """A level is "not checked live" only once it is installed: a hooks file of another version is
    left as it is, so Cursor runs without Council's hooks, and the record says only that."""
    hooks_file = tmp_path / "home" / ".cursor" / "hooks.json"
    hooks_file.parent.mkdir(parents=True)
    hooks_file.write_text(json.dumps({"version": 2, "hooks": {}}), encoding="utf-8")
    home, _ = _install(tmp_path, served_council, fake_mcp, CURSOR)
    report = json.loads((home / ".claude" / "hooks" / ".ai-council-install-report.json").read_text(encoding="utf-8"))
    cursor = next(agent for agent in report["agents"] if agent["id"] == "cursor")
    assert "hooks" not in cursor["installed"], cursor
    assert [x for x in cursor["missing"] if x.startswith("hooks: not installed")], "control: the refusal is named"
    assert cursor["not_checked_live"] == [], cursor


def test_cursor_s_hooks_file_goes_when_council_s_hooks_were_all_it_held(
    tmp_path: Path, served_council: Served, fake_mcp: str,
) -> None:
    home, _ = _install(tmp_path, served_council, fake_mcp, CURSOR)
    hooks_file = home / ".cursor" / "hooks.json"
    assert json.loads(hooks_file.read_text(encoding="utf-8"))["version"] == 1, "control: Council wrote the file"
    assert _uninstall(tmp_path / "alone" / "install-hooks.sh", home).returncode == 0
    assert not hooks_file.exists()


def test_a_cursor_hooks_file_council_cannot_read_is_left_as_it_is_and_said(
    tmp_path: Path, served_council: Served, fake_mcp: str,
) -> None:
    hooks_file = tmp_path / "home" / ".cursor" / "hooks.json"
    hooks_file.parent.mkdir(parents=True)
    hooks_file.write_text('{"version": 2, "hooks": {}}\n', encoding="utf-8")
    _, report = _install(tmp_path, served_council, fake_mcp, CURSOR)
    assert hooks_file.read_text(encoding="utf-8") == '{"version": 2, "hooks": {}}\n'
    assert "not installed: hooks" in report and "version" in report, report
