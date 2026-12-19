"""The installer's Codex target (HK-7.3): Council goes into Codex at every level Codex has — the hook
program in ``hooks.json``, the MCP server in ``config.toml``, the skill, a block in ``AGENTS.md`` —
a second run changes nothing, and ``--uninstall`` takes out only what Council put in.

The install is the real installer on the download road — the archive carries this tree's hook
program, so the agents are found by it — into a throwaway HOME whose ``.codex`` already holds
what Codex and a person leave there: Codex's own provider table and project trust, a person's MCP
server, hook, rules text and skill. Files are judged as Codex reads them (``tomllib``, ``json``),
and the bytes that are not Council's must come back as they were.

What it does not see: whether Codex itself reads these places and runs the hook — that is the live
run of real ``codex`` on a fake model (HK-7.3, the agent × level table); and Windows.
"""
from __future__ import annotations

import json
import os
import re
import stat
import tomllib
from pathlib import Path

import pytest

from tests.unit.test_hooks import test_install_hooks as _installer_tests
from tests.unit.test_hooks.test_the_installer_names_the_agents_it_found import _run_install
from tests.unit.test_hooks.test_the_installer_removes_only_its_own import _uninstall

#: The installer tests' stand-ins for Council and MCP, found by pytest under these names.
fake_mcp = _installer_tests.fake_mcp
served_council = _installer_tests.served_council
Served = tuple[str, Path]

KEY = "aic_codex_target_test"
CONFIG = """model = "probe"
model_provider = "fake"

[model_providers.fake]
name = "fake"
base_url = "http://127.0.0.1:9/v1"
wire_api = "responses"

[mcp_servers.my-server]
command = "my-server"

[projects."/home/someone/ai-council"]
trust_level = "trusted"
"""
HOOKS = {"hooks": {
    "UserPromptSubmit": [{"hooks": [{"type": "command", "command": "/usr/local/bin/my-own-hook"}]}],
    "Stop": [{"hooks": [{"type": "command", "command": "/usr/local/bin/my-stop-hook"}]}],
}}
RULES = "# My rules\n\nAnswer briefly.\n"


#: The knowledge tools session-link is reported for (council_hooks::hooks::session_link::LINKED).
#: The writes knowledge-provenance cites the session's files on (council_hooks::hooks::knowledge_provenance).
CITED = ("store_knowledge", "update_knowledge", "merge_knowledge", "store_knowledge_files")
LINKED = ("list_knowledge", "get_knowledge", "brief_me_on", "list_conventions", "ask_question", "store_knowledge")

def _plant_codex(codex: Path) -> None:
    (codex / "skills" / "my-skill").mkdir(parents=True)
    (codex / "skills" / "my-skill" / "SKILL.md").write_text("---\nname: my-skill\n---\n", encoding="utf-8")
    (codex / "config.toml").write_text(CONFIG, encoding="utf-8")
    (codex / "hooks.json").write_text(json.dumps(HOOKS), encoding="utf-8")
    (codex / "AGENTS.md").write_text(RULES, encoding="utf-8")


def _install(
    tmp_path: Path, served: Served, mcp: str, codex: Path | None = None, **env: str,
) -> tuple[Path, Path, str]:
    """Install into a HOME with Claude Code and a planted Codex; (home, Codex's directory, report)."""
    home = tmp_path / "home"
    codex = codex or home / ".codex"
    if not codex.exists():
        _plant_codex(codex)
    if codex != home / ".codex":
        env["CODEX_HOME"] = str(codex)
    _, result = _run_install(tmp_path, served, mcp, (".claude",), **{"AI_COUNCIL_API_TOKEN": KEY, **env})
    assert result.returncode == 0, f"installer failed:\n{result.stdout}\n{result.stderr}"
    return home, codex, result.stdout + result.stderr


def _files(codex: Path) -> dict[str, bytes]:
    return {name: (codex / name).read_bytes() for name in ("config.toml", "hooks.json", "AGENTS.md")}


def doc_of(codex: Path) -> dict:
    return json.loads((codex / "hooks.json").read_text(encoding="utf-8"))


def _council_hooks(codex: Path) -> list[str]:
    doc = json.loads((codex / "hooks.json").read_text(encoding="utf-8"))
    return [hook["command"] for groups in doc["hooks"].values() for group in groups
            for hook in group["hooks"] if "ai-council-" in hook["command"]]



def _telemetry_events(hooks: dict) -> dict[str, str | None]:
    """The events Council's telemetry hook is registered on, each with its matcher."""
    return {event: group.get("matcher") for event, groups in hooks.items() for group in groups
            for hook in group.get("hooks", []) if str(hook.get("command", "")).endswith(" agent-telemetry")}

def test_council_lands_at_every_level_and_the_person_s_settings_stay(
    tmp_path: Path, served_council: Served, fake_mcp: str,
) -> None:
    home, codex, report = _install(tmp_path, served_council, fake_mcp)
    config_text = (codex / "config.toml").read_text(encoding="utf-8")
    config = tomllib.loads(config_text)
    program = home / ".claude" / "hooks" / "ai-council-bin" / "council-hooks"
    # The program's stdio bridge, its address and key in the entry's own env: Codex hands a stdio
    # server only HOME, PATH, TERM and LC_CTYPE of the person's environment (0.169.0, HK-7.43).
    assert config["mcp_servers"].pop("ai-council") == {
        "command": str(program), "args": ["mcp-bridge"],
        "env": {"AI_COUNCIL_MCP_URL": fake_mcp, "AI_COUNCIL_MCP_TOKEN": KEY},
    }
    assert config.pop("features") == {"mcp_tool_list_changed": True}
    assert config == tomllib.loads(CONFIG), "the person's and Codex's own tables are as they were"
    assert config_text.startswith(CONFIG)
    assert stat.S_IMODE((codex / "config.toml").stat().st_mode) & 0o077 == 0, "the key is the owner's alone"

    assert sorted(_council_hooks(codex)) == sorted([f"{program} --agent codex session-marker",
                                     f"{program} --agent codex update-notice",
                                     f"{program} --agent codex doc-reminder",
                                     f"{program} --agent codex project-conventions",
                                     f"{program} --agent codex knowledge-read",
                                     f"{program} --agent codex knowledge-tree",
                                     f"{program} --agent codex knowledge-provenance",
                                     f"{program} --agent codex session-link",
                                     f"{program} --agent codex reanalyze",
                                     f"{program} --agent codex completion-check",
                                     f"{program} --agent codex finish-analysis",
                                     f"{program} --agent codex knowledge-render-report",
                                     f"{program} --agent codex self-update",
                                     f"{program} --agent codex cleanup-dedup",
                                     f"{program} --agent codex context",
                                     f"{program} --agent codex kb-gate",
                                     f"{program} --agent codex recall-trigger",
        f"{program} --agent codex deliver-to-agent",
                                     f"{program} --agent codex kb-marker",
                                     *[f"{program} --agent codex agent-telemetry"] * 3]), (
        "each registration names its agent")
    hooks_doc = json.loads((codex / "hooks.json").read_text(encoding="utf-8"))["hooks"]
    assert _telemetry_events(hooks_doc) == {"SessionStart": None, "UserPromptSubmit": None,
                                            "PostToolUse": "Bash|apply_patch"}, (
        "telemetry on every event Codex has (no SessionEnd), its shell and its patch after a tool")
    context = [group for group in hooks_doc["PreToolUse"] if group["hooks"][0]["command"].endswith(" context")]
    registration = {"type": "command", "command": f"{program} --agent codex context", "timeout": 35}
    assert context == [{"matcher": "Bash|apply_patch", "hooks": [registration]}], (
        "a file's context before Codex's shell reads it or its patch writes it, in the 35 s Claude Code's has")
    gate = [group for group in hooks_doc["PreToolUse"] if group["hooks"][0]["command"].endswith(" kb-gate")]
    assert gate == [{"matcher": "Bash|apply_patch", "hooks": [
        {"type": "command", "command": f"{program} --agent codex kb-gate", "timeout": 10}]}], (
        "the KB-first gate before Codex's shell reads code or its patch writes it (HK-6.1)")
    recall = [group for group in hooks_doc["PreToolUse"] if group["hooks"][0]["command"].endswith(" recall-trigger")]
    assert recall == [{"matcher": "Bash|apply_patch", "hooks": [
        {"type": "command", "command": f"{program} --agent codex recall-trigger", "timeout": 10}]}], (
        "a recollection beside the call that acts, after the gate and the file's context (HK-7.42)")
    opened = [group for group in hooks_doc["PostToolUse"] if group["hooks"][0]["command"].endswith(" kb-marker")]
    assert [group["matcher"] for group in opened] == [
        "^mcp__ai_council__[A-Za-z0-9_]+$"], "a Council tool call opens the gate's window"
    update = [group for group in hooks_doc["SessionStart"] if group["hooks"][0]["command"].endswith(" self-update")]
    assert update == [{"hooks": [{"type": "command", "command": f"{program} --agent codex self-update",
                                  "timeout": 5}]}], "self-update at the session's start keeps the machine current"
    sweep = [group for group in hooks_doc["SessionStart"] if group["hooks"][0]["command"].endswith(" cleanup-dedup")]
    assert sweep == [{"hooks": [{"type": "command", "command": f"{program} --agent codex cleanup-dedup",
                                 "timeout": 5}]}], "the sweep of abandoned sessions at Codex's start (it has no end)"
    edit = next(group for group in doc_of(codex)["hooks"]["PostToolUse"]
                if "reanalyze" in group["hooks"][0]["command"])
    assert edit["matcher"] == "Bash|apply_patch", (
        "Codex writes a file with apply_patch or its shell, Bash (measured on 0.169.0)")
    link = next(group for group in doc_of(codex)["hooks"]["PostToolUse"]
                if "session-link" in group["hooks"][0]["command"])
    assert link["matcher"] == "|".join(f"mcp__ai_council__{tool}" for tool in LINKED)
    cite = next(group for group in doc_of(codex)["hooks"]["PostToolUse"]
                if "knowledge-provenance" in group["hooks"][0]["command"])
    assert cite["matcher"] == "|".join(f"mcp__ai_council__{tool}" for tool in CITED)
    tree = next(group for group in doc_of(codex)["hooks"]["PostToolUse"]
                if "knowledge-tree" in group["hooks"][0]["command"])
    assert tree["matcher"] == ("mcp__ai_council__store_knowledge|mcp__ai_council__update_knowledge|"
                               "mcp__ai_council__batch_store_knowledge|mcp__ai_council__store_knowledge_files"), (
        "Codex names Council's MCP tools mcp__ai_council__<tool> in a hook's payload (measured on 0.169.0)")
    assert os.access(program, os.X_OK), "control: the registered program is there to run"
    doc = json.loads((codex / "hooks.json").read_text(encoding="utf-8"))
    assert doc["hooks"]["UserPromptSubmit"][0] == HOOKS["hooks"]["UserPromptSubmit"][0]
    assert doc["hooks"]["Stop"][0] == HOOKS["hooks"]["Stop"][0], "the person's Stop stays first"
    check = {"type": "command", "command": f"{program} --agent codex completion-check", "timeout": 20}
    end = {"type": "command", "command": f"{program} --agent codex finish-analysis", "timeout": 5}
    sent = {"type": "command", "command": f"{program} --agent codex knowledge-render-report", "timeout": 5}
    assert doc["hooks"]["Stop"][1:] == [{"hooks": [check]}, {"hooks": [end]}, {"hooks": [sent]}], (
        "Council's end of turn beside it, the checklist awaited as long as Claude Code's")

    rules = (codex / "AGENTS.md").read_text(encoding="utf-8")
    assert rules.startswith(RULES) and rules.count("<!-- ai-council:begin") == 1
    assert "brief_me_on" in rules
    skill = codex / "skills" / "ai-council"
    assert skill.is_symlink() and (skill / "SKILL.md").is_file()
    assert (codex / "skills" / "my-skill" / "SKILL.md").is_file()

    assert "Council installed hooks, mcp, skill, rules" in report, report
    told = re.search(r"only after you trust it once: start codex and run\s+/hooks\b", report)
    assert told, "the person is told that Codex runs the hook only once they trust it in /hooks"


def test_a_second_install_changes_nothing(tmp_path: Path, served_council: Served, fake_mcp: str) -> None:
    _, codex, _ = _install(tmp_path, served_council, fake_mcp)
    first = _files(codex)
    _install(tmp_path, served_council, fake_mcp)
    assert _files(codex) == first


def test_the_uninstall_gives_back_what_was_there(tmp_path: Path, served_council: Served, fake_mcp: str) -> None:
    home, codex, _ = _install(tmp_path, served_council, fake_mcp)
    result = _uninstall(tmp_path / "alone" / "install-hooks.sh", home)
    assert result.returncode == 0, result.stdout + result.stderr
    assert (codex / "config.toml").read_text(encoding="utf-8") == CONFIG
    assert json.loads((codex / "hooks.json").read_text(encoding="utf-8")) == HOOKS
    assert (codex / "AGENTS.md").read_text(encoding="utf-8") == RULES
    assert not (codex / "skills" / "ai-council").exists()
    assert (codex / "skills" / "my-skill" / "SKILL.md").is_file()


def test_codex_home_is_where_council_goes_when_it_is_set(tmp_path: Path, served_council: Served, fake_mcp: str) -> None:
    elsewhere = tmp_path / "codex-home"
    home, codex, _ = _install(tmp_path, served_council, fake_mcp, codex=elsewhere)
    assert "ai-council" in tomllib.loads((codex / "config.toml").read_text(encoding="utf-8"))["mcp_servers"]
    assert not (home / ".codex").exists()


def test_a_run_without_a_key_keeps_the_key_the_last_run_wrote(
    tmp_path: Path, served_council: Served, fake_mcp: str,
) -> None:
    _, codex, _ = _install(tmp_path, served_council, fake_mcp)
    _install(tmp_path, served_council, fake_mcp, AI_COUNCIL_API_TOKEN="")
    server = tomllib.loads((codex / "config.toml").read_text(encoding="utf-8"))["mcp_servers"]["ai-council"]
    assert server["env"]["AI_COUNCIL_MCP_TOKEN"] == KEY


@pytest.mark.parametrize("planted", ["hooks.json", "AGENTS.md"])
def test_a_file_council_cannot_edit_safely_is_left_and_named(
    tmp_path: Path, served_council: Served, fake_mcp: str, planted: str,
) -> None:
    codex = tmp_path / "home" / ".codex"
    _plant_codex(codex)
    begin = "<!-- ai-council:begin (written by AI Council's hook installer; its --uninstall takes this block out) -->"
    broken = {"hooks.json": '["not", "an", "object"]', "AGENTS.md": f"{begin}\nno end\n"}
    (codex / planted).write_text(broken[planted], encoding="utf-8")
    _, _, report = _install(tmp_path, served_council, fake_mcp)
    assert (codex / planted).read_text(encoding="utf-8") == broken[planted]
    assert f"{codex / planted}" in report and "not changed" in report, report
    assert "ai-council" in tomllib.loads((codex / "config.toml").read_text(encoding="utf-8"))["mcp_servers"]
