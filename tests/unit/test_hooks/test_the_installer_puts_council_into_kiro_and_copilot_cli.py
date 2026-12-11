"""The installer's Kiro and GitHub Copilot CLI targets (HK-7.5): Council goes in at the levels each has
a confirmed place for — the MCP server, the skill, the rules, and the hooks of both (HK-7.35) — a
second run changes nothing, and ``--uninstall`` takes out only what Council put in.

Both read MCP servers from a JSON file under ``mcpServers``. The entry is a local process: the shape
codegraph's installer writes for both (``src/installer/targets/kiro.ts``, ``copilot-cli.ts`` —
``{"type": "stdio", "command", "args"}``, Copilot CLI with ``"tools": ["*"]`` as GitHub's docs show),
here starting Council's stdio bridge with the address and the key in its environment, as for Claude
Desktop. How either reads a remote server is not confirmed by anything, so none is written.

- Kiro: ``~/.kiro/settings/mcp.json``; the skill in ``~/.kiro/skills``; the rules as a file of their
  own in ``~/.kiro/steering`` — Kiro loads every ``*.md`` there — taken out whole; and Council's hooks
  as a file of its own, ``hooks/ai-council.json`` — Kiro's v1 document of one hook list, read off the
  engine of Kiro CLI 3.8.1 and kiro.dev's docs, not seen running (HK-D22).
- Copilot CLI: ``${COPILOT_HOME:-~/.copilot}``: ``mcp-config.json``, ``skills``, a block in
  ``copilot-instructions.md``, and Council's hooks as a file of its own, ``hooks/ai-council.json``
  (Claude Code's form, measured on Copilot CLI 1.0.118 — the file the person's own hooks sit beside).
  The planted home also holds the CLI's own ``config.json``: without it
  the program does not take the directory for Copilot CLI (the Copilot extension of VS Code writes
  into it too).

The planted files are codegraph's shape with a person's own server, skill, text and hook file. What it
does not see: whether the agents start the bridge and run the hooks — Copilot CLI's smoke leg (16zzb)
does, on a sandboxed build; Kiro's cells stay undated; and Windows, where Copilot's hooks are refused
in words.

The bridge carries ``--self-update`` only for an agent Council puts no hooks into (HK-D21): both lost
it, each agent's own ``self-update`` hook keeps its install current instead.
"""
from __future__ import annotations

import json
import os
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

KEY = "aic_kiro_copilot_target_test"
PERSON_SERVER = {"type": "stdio", "command": "my-server", "args": ["--stdio"]}
PERSON_TEXT = "# My own rules\n\nAnswer briefly.\n"


@dataclass(frozen=True)
class Agent:
    """Where one agent keeps each level, relative to its home directory."""

    name: str
    home: str
    mcp: str
    extra: dict
    skill: str
    rules: str
    rules_is_council_s_own_file: bool
    variable: str = ""
    #: An entry only the agent itself keeps in its home, where its home alone does not say the agent
    #: is here (`detect.dirs[].holding` in the registry) — Copilot CLI's application state.
    own_state: str = ""
    #: What the bridge is started with: ``--self-update`` where Council puts no hooks in (HK-D21).
    bridge: tuple[str, ...] = ("mcp-bridge", "--self-update")
    levels: str = "mcp, skill, rules"


KIRO = Agent("Kiro", ".kiro", "settings/mcp.json", {}, "skills/ai-council", "steering/ai-council.md", True,
             bridge=("mcp-bridge",), levels="hooks, mcp, skill, rules")
COPILOT = Agent("GitHub Copilot CLI", ".copilot", "mcp-config.json", {"tools": ["*"]}, "skills/ai-council",
                "copilot-instructions.md", False, variable="COPILOT_HOME", own_state="config.json",
                bridge=("mcp-bridge",), levels="hooks, mcp, skill, rules")
#: A hook file of the person's own beside Council's, in the form Copilot CLI documents.
PERSON_HOOKS = {"version": 1, "hooks": {"preToolUse": [{"type": "command", "bash": "./my-check.sh"}]}}
#: A hook file of the person's own beside Council's, in the v1 form Kiro reads (kiro.dev/docs/hooks).
PERSON_KIRO_HOOKS = {"version": "v1", "hooks": [
    {"name": "Lint on save", "trigger": "PostFileSave", "matcher": "\\.ts$",
     "action": {"type": "command", "command": "npm run lint"}}]}
AGENTS = pytest.mark.parametrize("agent", [KIRO, COPILOT], ids=["kiro", "copilot-cli"])


def _plant(home: Path, agent: Agent) -> Path:
    where = home / agent.home
    (where / agent.mcp).parent.mkdir(parents=True, exist_ok=True)
    (where / agent.mcp).write_text(json.dumps({"mcpServers": {"my-server": PERSON_SERVER}}, indent=2), encoding="utf-8")
    (where / "skills" / "my-skill").mkdir(parents=True)
    (where / "skills" / "my-skill" / "SKILL.md").write_text("---\nname: my-skill\n---\n", encoding="utf-8")
    rules = where / ("steering/my-rules.md" if agent.rules_is_council_s_own_file else agent.rules)
    rules.parent.mkdir(parents=True, exist_ok=True)
    rules.write_text(PERSON_TEXT, encoding="utf-8")
    if agent.own_state:
        (where / agent.own_state).write_text("{}", encoding="utf-8")
    (where / "hooks").mkdir()
    mine = PERSON_HOOKS if agent is COPILOT else PERSON_KIRO_HOOKS
    (where / "hooks" / "mine.json").write_text(json.dumps(mine), encoding="utf-8")
    return where


def _install(tmp_path: Path, served: Served, mcp: str, agent: Agent, **env: str) -> tuple[Path, Path, str]:
    home = tmp_path / "home"
    where = home / agent.home
    if not where.exists():
        _plant(home, agent)
    _, result = _run_install(tmp_path, served, mcp, (".claude",), **{"AI_COUNCIL_API_TOKEN": KEY, **env})
    assert result.returncode == 0, f"installer failed:\n{result.stdout}\n{result.stderr}"
    return home, where, result.stdout + result.stderr


def _servers(where: Path, agent: Agent) -> dict:
    return json.loads((where / agent.mcp).read_text(encoding="utf-8"))["mcpServers"]


def _files(where: Path) -> dict[str, bytes]:
    return {str(p.relative_to(where)): p.read_bytes() for p in sorted(where.rglob("*")) if p.is_file()}


@AGENTS
def test_council_lands_at_every_level_and_the_person_s_own_stays(
    tmp_path: Path, served_council: Served, fake_mcp: str, agent: Agent,
) -> None:
    home, where, report = _install(tmp_path, served_council, fake_mcp, agent)
    servers = _servers(where, agent)
    entry = servers.pop("ai-council")
    program = home / ".claude" / "hooks" / "ai-council-bin" / "council-hooks"
    assert entry == {"type": "stdio", "command": str(program), "args": list(agent.bridge),
                     "env": {"AI_COUNCIL_MCP_URL": fake_mcp, "AI_COUNCIL_MCP_TOKEN": KEY}, **agent.extra}
    assert os.access(program, os.X_OK), "the registration names the program the installer put in place"
    assert servers == {"my-server": PERSON_SERVER}
    assert stat.S_IMODE((where / agent.mcp).stat().st_mode) & 0o077 == 0, "the file holds the key"
    assert (where / agent.skill).is_symlink() and (where / agent.skill / "SKILL.md").is_file()
    assert (where / "skills" / "my-skill" / "SKILL.md").is_file()
    rules = (where / agent.rules).read_text(encoding="utf-8")
    assert "AI Council is connected to" in rules and agent.name in rules, rules
    if not agent.rules_is_council_s_own_file:
        assert rules.startswith(PERSON_TEXT), rules
    assert f"  - {agent.name} (" in report and f"Council installed {agent.levels}" in report, report


@AGENTS
def test_a_second_install_changes_nothing(
    tmp_path: Path, served_council: Served, fake_mcp: str, agent: Agent,
) -> None:
    _, where, _ = _install(tmp_path, served_council, fake_mcp, agent)
    first = _files(where)
    assert "ai-council" in _servers(where, agent), "control: the first install wrote Council's entry"
    _install(tmp_path, served_council, fake_mcp, agent)
    assert _files(where) == first


@AGENTS
def test_the_uninstall_gives_back_what_was_there(
    tmp_path: Path, served_council: Served, fake_mcp: str, agent: Agent,
) -> None:
    home = tmp_path / "home"
    before = _files(_plant(home, agent))
    _, where, _ = _install(tmp_path, served_council, fake_mcp, agent)
    assert _files(where) != before, "control: there was something to take out"
    result = _uninstall(tmp_path / "alone" / "install-hooks.sh", home)
    assert result.returncode == 0, result.stdout + result.stderr
    assert {name: json.loads(body) if name == agent.mcp else body for name, body in _files(where).items()} == \
        {name: json.loads(body) if name == agent.mcp else body for name, body in before.items()}
    assert not (where / agent.skill).exists()


@AGENTS
def test_a_first_run_without_a_key_writes_no_server_and_says_why(
    tmp_path: Path, served_council: Served, fake_mcp: str, agent: Agent,
) -> None:
    """Whether the agent hands its servers the person's environment is not confirmed, so an entry
    without a key could be refused by Council on every call: none is written, the rest is."""
    _, where, report = _install(tmp_path, served_council, fake_mcp, agent, AI_COUNCIL_API_TOKEN="")
    assert "ai-council" not in _servers(where, agent)
    assert f"{agent.name}: no API key was given" in report, report
    assert (where / agent.skill).is_symlink()
    assert "not installed: mcp — no API key was given" in report, report


@AGENTS
def test_a_run_without_a_key_keeps_the_key_the_last_run_wrote(
    tmp_path: Path, served_council: Served, fake_mcp: str, agent: Agent,
) -> None:
    _, where, _ = _install(tmp_path, served_council, fake_mcp, agent)
    _install(tmp_path, served_council, fake_mcp, agent, AI_COUNCIL_API_TOKEN="")
    assert _servers(where, agent)["ai-council"]["env"]["AI_COUNCIL_MCP_TOKEN"] == KEY


def test_copilot_home_is_where_council_goes_when_it_is_set(
    tmp_path: Path, served_council: Served, fake_mcp: str,
) -> None:
    elsewhere = tmp_path / "copilot-home"
    _plant(elsewhere, COPILOT)
    home, _, _ = _install(tmp_path, served_council, fake_mcp, KIRO, COPILOT_HOME=str(elsewhere / ".copilot"))
    assert "ai-council" in _servers(elsewhere / ".copilot", COPILOT)
    assert not (home / ".copilot").exists()


def test_a_copilot_directory_of_vs_code_alone_gets_nothing(
    tmp_path: Path, served_council: Served, fake_mcp: str,
) -> None:
    """The Copilot extension of VS Code drops lock files into ``~/.copilot/ide/`` with no CLI on the
    machine (codegraph ``copilot-cli.ts``, ``cliConfigDirPresent``): that is not Copilot CLI, so
    Council writes nothing there and does not name it — `knowledge/note/4c903f572ae34cf68d4f0051959870b2`."""
    home = tmp_path / "home"
    lock = home / ".copilot" / "ide" / "2b5f1c.lock"
    lock.parent.mkdir(parents=True)
    lock.write_text("{}", encoding="utf-8")
    _, result = _run_install(tmp_path, served_council, fake_mcp, (".claude",), AI_COUNCIL_API_TOKEN=KEY)
    report = result.stdout + result.stderr
    assert result.returncode == 0, report
    assert "  - Claude Code (" in report, f"control: the install ran and named what it found\n{report}"
    assert COPILOT.name not in report, report
    assert _files(home / ".copilot") == {"ide/2b5f1c.lock": b"{}"}


def test_council_left_in_a_copilot_directory_of_vs_code_alone_is_taken_out(
    tmp_path: Path, served_council: Served, fake_mcp: str,
) -> None:
    """An install that took ``~/.copilot`` for Copilot CLI left Council's entries there. The next
    install does not take Council's own entries for the CLI: the agent is gone, and what Council left
    for it is taken out — the person's own files stay."""
    home, where, _ = _install(tmp_path, served_council, fake_mcp, COPILOT)
    assert "ai-council" in _servers(where, COPILOT), "control: Copilot CLI got Council"
    (where / COPILOT.own_state).unlink()
    (where / "ide").mkdir()
    (where / "ide" / "2b5f1c.lock").write_text("{}", encoding="utf-8")
    _, result = _run_install(tmp_path, served_council, fake_mcp, (".claude",), AI_COUNCIL_API_TOKEN=KEY)
    report = result.stdout + result.stderr
    assert result.returncode == 0, report
    assert f"{COPILOT.name} is no longer on this machine" in report, report
    assert _servers(where, COPILOT) == {"my-server": PERSON_SERVER}
    assert not (where / COPILOT.skill).is_symlink()
    assert (where / COPILOT.rules).read_text(encoding="utf-8") == PERSON_TEXT


#: Council's hooks in Copilot CLI, as the registry gives them: event, matcher, hook.
COPILOT_HOOKS = [
    ("SessionStart", None, "session-marker"), ("SessionStart", None, "self-update"),
    ("SessionStart", None, "agent-telemetry"), ("SessionStart", None, "cleanup-dedup"),
    ("UserPromptSubmit", None, "update-notice"), ("UserPromptSubmit", None, "doc-reminder"),
    ("UserPromptSubmit", None, "project-conventions"), ("UserPromptSubmit", None, "agent-telemetry"),
    ("PreToolUse", "^(Bash|Read|Write|Edit)$", "deliver-to-agent"),
    ("PreToolUse", "^(Bash|Read|Write|Edit)$", "kb-gate"),
    ("PostToolUse", "^ai-council-(list_knowledge|get_knowledge|brief_me_on|list_conventions|ask_question)$",
     "kb-marker"),
    ("PreToolUse", "^(Bash|Read|Write|Edit)$", "context"),
    ("PreToolUse", "^(Bash|Write|Edit)$", "recall-trigger"),
    ("PostToolUse", "^ai-council-(get_knowledge|brief_me_on)$", "knowledge-read"),
    ("PostToolUse", "^ai-council-(store_knowledge|update_knowledge|batch_store_knowledge|store_knowledge_files)$",
     "knowledge-tree"),
    ("PostToolUse", "^ai-council-(store_knowledge|update_knowledge|merge_knowledge|store_knowledge_files)$",
     "knowledge-provenance"),
    ("PostToolUse",
     "^ai-council-(list_knowledge|get_knowledge|brief_me_on|list_conventions|ask_question|store_knowledge)$",
     "session-link"),
    ("PostToolUse", "^(Bash|Write|Edit)$", "reanalyze"), ("PostToolUse", "^(Bash|Write|Edit|Read)$", "agent-telemetry"),
    ("Stop", None, "completion-check"), ("Stop", None, "finish-analysis"), ("Stop", None, "knowledge-render-report"),
    ("SessionEnd", None, "agent-telemetry"), ("SessionEnd", None, "cleanup-dedup"),
]


def _copilot_hooks(where: Path, program: Path) -> list[tuple[str, str | None, str]]:
    """Council's file read back as rows, each command checked to run the program for Copilot CLI."""
    doc = json.loads((where / "hooks" / "ai-council.json").read_text(encoding="utf-8"))
    assert set(doc) == {"hooks"}, doc
    rows = []
    for event, groups in doc["hooks"].items():
        for group in groups:
            [handler] = group["hooks"]
            assert handler["type"] == "command" and handler["timeout"] > 0, handler
            word, agent_flag, agent, hook = handler["command"].split(" ")
            assert (word, agent_flag, agent) == (str(program), "--agent", "copilot-cli"), handler
            rows.append((event, group.get("matcher"), hook))
    return rows


def test_copilot_cli_gets_council_s_hooks_in_a_file_of_its_own(
    tmp_path: Path, served_council: Served, fake_mcp: str,
) -> None:
    """Copilot CLI runs every ``*.json`` in its hooks directory, in Claude Code's form under Claude Code's
    event names (measured on 1.0.118): Council's rows go in a file of their own, the person's file stays."""
    home, where, report = _install(tmp_path, served_council, fake_mcp, COPILOT)
    program = home / ".claude" / "hooks" / "ai-council-bin" / "council-hooks"
    assert sorted(_copilot_hooks(where, program), key=str) == sorted(COPILOT_HOOKS, key=str)
    assert json.loads((where / "hooks" / "mine.json").read_text(encoding="utf-8")) == PERSON_HOOKS
    assert "hooks/ai-council.json: Council's hooks (" in report, report


def test_copilot_cli_runs_the_file_context_before_the_gate_it_opens(
    tmp_path: Path, served_council: Served, fake_mcp: str,
) -> None:
    """Copilot CLI 1.0.118 runs an event's hooks one after another in the file's order and stops at the
    first that refuses (measured live, HK-7.37 part 2a: with ``kb-gate`` first the ``context`` hook never
    ran on a call the gate refused). The gate opens a file's place when the context hook delivered on that
    call (``kb_gate.rs``, step 7), so ``context`` must come first, or a file the base knows is refused."""
    home, where, _ = _install(tmp_path, served_council, fake_mcp, COPILOT)
    program = home / ".claude" / "hooks" / "ai-council-bin" / "council-hooks"
    before_tool = [hook for event, _, hook in _copilot_hooks(where, program) if event == "PreToolUse"]
    assert before_tool.index("context") < before_tool.index("kb-gate"), before_tool


def test_copilot_cli_hands_the_rulebook_over_before_any_other_hook_runs_on_the_call(
    tmp_path: Path, served_council: Served, fake_mcp: str,
) -> None:
    """``deliver-to-agent`` refuses a window's first call to hand the project's rulebook over, and Copilot
    CLI stops at the first hook that refuses (HK-7.37 part 2a). Run after ``context``, the file's
    knowledge would ride on a call that is then refused, booked as shown and never shown again; run first,
    the context hook and the gate see only the call the model sends again (HK-7.37 part 2b)."""
    home, where, _ = _install(tmp_path, served_council, fake_mcp, COPILOT)
    program = home / ".claude" / "hooks" / "ai-council-bin" / "council-hooks"
    before_tool = [hook for event, _, hook in _copilot_hooks(where, program) if event == "PreToolUse"]
    assert before_tool[0] == "deliver-to-agent", before_tool


def test_copilot_cli_offers_a_recollection_only_on_a_call_that_runs(
    tmp_path: Path, served_council: Served, fake_mcp: str,
) -> None:
    """``recall-trigger`` only adds a hint beside the call, and Copilot CLI stops at the first hook that
    refuses (HK-7.37 part 2a): after the hand-over and the gate, the hint is said only on a call that runs,
    and its terms are booked as shown only then (HK-7.37 part 2c)."""
    home, where, _ = _install(tmp_path, served_council, fake_mcp, COPILOT)
    program = home / ".claude" / "hooks" / "ai-council-bin" / "council-hooks"
    before_tool = [hook for event, _, hook in _copilot_hooks(where, program) if event == "PreToolUse"]
    assert before_tool[-1] == "recall-trigger", before_tool


def test_copilot_cli_publishes_its_session_before_any_other_hook_of_the_start(
    tmp_path: Path, served_council: Served, fake_mcp: str,
) -> None:
    """Council's MCP bridge names a call's session by the marker ``session-marker`` writes, and Copilot
    CLI runs a start's hooks one after another (HK-7.37 part 2a): the marker is written first, so the
    bridge's calls are named as early as they can be (HK-7.37 part 2d)."""
    home, where, _ = _install(tmp_path, served_council, fake_mcp, COPILOT)
    program = home / ".claude" / "hooks" / "ai-council-bin" / "council-hooks"
    at_start = [hook for event, _, hook in _copilot_hooks(where, program) if event == "SessionStart"]
    assert at_start[0] == "session-marker", at_start


def test_copilot_cli_s_hook_file_goes_with_the_uninstall(
    tmp_path: Path, served_council: Served, fake_mcp: str,
) -> None:
    home, where, _ = _install(tmp_path, served_council, fake_mcp, COPILOT)
    assert (where / "hooks" / "ai-council.json").is_file(), "control: the install wrote it"
    result = _uninstall(tmp_path / "alone" / "install-hooks.sh", home)
    assert result.returncode == 0, result.stdout + result.stderr
    assert sorted(p.name for p in (where / "hooks").iterdir()) == ["mine.json"]


#: Council's hooks in Kiro, as the registry gives them: event, matcher, hook.
KIRO_HOOKS = [
    ("SessionStart", None, "session-marker"),
    ("SessionStart", None, "self-update"), ("SessionStart", None, "agent-telemetry"),
    ("SessionStart", None, "cleanup-dedup"),
    ("UserPromptSubmit", None, "update-notice"), ("UserPromptSubmit", None, "doc-reminder"),
    ("UserPromptSubmit", None, "project-conventions"), ("UserPromptSubmit", None, "agent-telemetry"),
    ("PostToolUse", "^mcp_ai_council_(store_knowledge|update_knowledge|batch_store_knowledge|store_knowledge_files)$",
     "knowledge-tree"),
    ("PostToolUse", "^mcp_ai_council_(store_knowledge|update_knowledge|merge_knowledge|store_knowledge_files)$",
     "knowledge-provenance"),
    ("PostToolUse",
     "^mcp_ai_council_(list_knowledge|get_knowledge|brief_me_on|list_conventions|ask_question|store_knowledge)$",
     "session-link"),
    ("PostToolUse", "^(execute_bash|execute_pwsh|fs_write|fs_append|str_replace)$", "reanalyze"),
    ("PostToolUse", "^(execute_bash|execute_pwsh|fs_write|fs_append|str_replace|read_file)$", "agent-telemetry"),
    ("Stop", None, "completion-check"), ("Stop", None, "finish-analysis"), ("Stop", None, "knowledge-render-report"),
    ("SessionEnd", None, "agent-telemetry"), ("SessionEnd", None, "cleanup-dedup"),
]


def _kiro_hooks(where: Path, program: Path) -> list[tuple[str, str | None, str]]:
    """Council's file read back as rows: Kiro's v1 document, read with strict JSON as Kiro reads it
    (``StandaloneHookLoader``), each hook a command that runs the program for Kiro."""
    doc = json.loads((where / "hooks" / "ai-council.json").read_text(encoding="utf-8"))
    assert list(doc) == ["version", "hooks"] and doc["version"] == "v1", doc
    rows = []
    for item in doc["hooks"]:
        assert set(item) <= {"name", "trigger", "matcher", "action", "timeout"} and item["name"], item
        assert item["action"]["type"] == "command" and item["timeout"] > 0, item
        word, agent_flag, agent, hook = item["action"]["command"].split(" ")
        assert (word, agent_flag, agent) == (str(program), "--agent", "kiro"), item
        rows.append((item["trigger"], item.get("matcher"), hook))
    return rows


def test_kiro_gets_council_s_hooks_in_a_file_of_its_own(
    tmp_path: Path, served_council: Served, fake_mcp: str,
) -> None:
    """Kiro CLI 3.8.1 runs every ``*.json`` of ``~/.kiro/hooks``, each a v1 document of one hook list
    (read off its engine, HK-D22): Council's rows go in a file of their own, the person's file stays,
    and the person is told the hooks were not seen running in a live Kiro."""
    home, where, report = _install(tmp_path, served_council, fake_mcp, KIRO)
    program = home / ".claude" / "hooks" / "ai-council-bin" / "council-hooks"
    assert _kiro_hooks(where, program) == KIRO_HOOKS
    assert json.loads((where / "hooks" / "mine.json").read_text(encoding="utf-8")) == PERSON_KIRO_HOOKS
    assert "hooks/ai-council.json: Council's hooks (" in report, report
    assert "not checked in a live Kiro" in report, report


def test_a_second_kiro_install_keeps_one_copy_of_each_hook(
    tmp_path: Path, served_council: Served, fake_mcp: str,
) -> None:
    home, where, _ = _install(tmp_path, served_council, fake_mcp, KIRO)
    first = (where / "hooks" / "ai-council.json").read_bytes()
    _, _, report = _install(tmp_path, served_council, fake_mcp, KIRO)
    assert (where / "hooks" / "ai-council.json").read_bytes() == first
    assert "Council's hooks (" in report and "already in place" in report, report


def test_kiro_s_hook_file_goes_with_the_uninstall(
    tmp_path: Path, served_council: Served, fake_mcp: str,
) -> None:
    home, where, _ = _install(tmp_path, served_council, fake_mcp, KIRO)
    assert (where / "hooks" / "ai-council.json").is_file(), "control: the install wrote it"
    result = _uninstall(tmp_path / "alone" / "install-hooks.sh", home)
    assert result.returncode == 0, result.stdout + result.stderr
    assert sorted(p.name for p in (where / "hooks").iterdir()) == ["mine.json"]
