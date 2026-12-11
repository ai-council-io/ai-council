"""The installer's Qwen Code target (HK-7.5): Council goes into Qwen Code at every level it has — the
hook program and the MCP server in ``settings.json``, the skill, a block in ``QWEN.md`` — a second
run changes nothing, and ``--uninstall`` takes out only what Council put in.

The install is the real installer on the download road — the archive carries this tree's hook
program, so the agents are found by it — into a throwaway HOME whose ``.qwen`` already holds what
Qwen and a person leave there: the settings version Qwen stamps, a model, a person's MCP server and
hook, rules text and skill. Files are judged as Qwen reads them (``json``), and what is not
Council's must come back as it was.

The MCP entry is the hook program's stdio bridge in Qwen's stdio form (``command``, ``args``, ``env``):
Qwen starts it in its working folder, so each call names the tree it works in (measured on 0.25.0,
HK-7.43), and the address and key ride in the entry's ``env``.

What it does not see: whether Qwen itself reads these places, connects and runs the hook — that is
the live run of real ``qwen`` on a fake model (HK-7.5, the agent × level table); and Windows.
"""
from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest

from tests.unit.test_hooks import jsonc_reader as _jsonc
from tests.unit.test_hooks import test_install_hooks as _installer_tests
from tests.unit.test_hooks.test_the_installer_names_the_agents_it_found import _run_install
from tests.unit.test_hooks.test_the_installer_removes_only_its_own import _uninstall

#: The installer tests' stand-ins for Council and MCP, found by pytest under these names.
fake_mcp = _installer_tests.fake_mcp
served_council = _installer_tests.served_council
Served = tuple[str, Path]

KEY = "aic_qwen_target_test"
SETTINGS = {
    "model": {"name": "qwen3-coder-plus"},
    "mcpServers": {"my-server": {"command": "my-server"}},
    "hooks": {"UserPromptSubmit": [
        {"matcher": "", "hooks": [{"type": "command", "command": "/usr/local/bin/my-own-hook"}]},
    ]},
    "$version": 4,
}
RULES = "# My rules\n\nAnswer briefly.\n"


#: The knowledge tools session-link is reported for (council_hooks::hooks::session_link::LINKED).
#: The writes knowledge-provenance cites the session's files on (council_hooks::hooks::knowledge_provenance).
CITED = ("store_knowledge", "update_knowledge", "merge_knowledge", "store_knowledge_files")
LINKED = ("list_knowledge", "get_knowledge", "brief_me_on", "list_conventions", "ask_question", "store_knowledge")
KB_TOOLS = ("list_knowledge", "get_knowledge", "brief_me_on", "list_conventions", "ask_question")

def council_entry(home: Path, url: str, key: str) -> dict[str, object]:
    """The hook program's bridge, trusted: ``trust: true`` lets Council's tools run without asking,
    ``qwen -p`` included (owner decision HK-D18, measured on 0.25.0 in HK-7.26)."""
    program = home / ".claude" / "hooks" / "ai-council-bin" / "council-hooks"
    return {"trust": True, "command": str(program), "args": ["mcp-bridge"],
            "env": {"AI_COUNCIL_MCP_URL": url, "AI_COUNCIL_MCP_TOKEN": key}}


def _plant_qwen(qwen: Path) -> None:
    (qwen / "skills" / "my-skill").mkdir(parents=True)
    (qwen / "skills" / "my-skill" / "SKILL.md").write_text("---\nname: my-skill\n---\n", encoding="utf-8")
    (qwen / "settings.json").write_text(json.dumps(SETTINGS, indent=2), encoding="utf-8")
    (qwen / "QWEN.md").write_text(RULES, encoding="utf-8")


def _install(
    tmp_path: Path, served: Served, mcp: str, qwen: Path | None = None, **env: str,
) -> tuple[Path, Path, str]:
    """Install into a HOME with Claude Code and a planted Qwen Code; (home, Qwen's directory, report)."""
    home = tmp_path / "home"
    qwen = qwen or home / ".qwen"
    if not qwen.exists():
        _plant_qwen(qwen)
    if qwen != home / ".qwen":
        env["QWEN_HOME"] = str(qwen)
    _, result = _run_install(tmp_path, served, mcp, (".claude",), **{"AI_COUNCIL_API_TOKEN": KEY, **env})
    assert result.returncode == 0, f"installer failed:\n{result.stdout}\n{result.stderr}"
    return home, qwen, result.stdout + result.stderr


def _settings(qwen: Path) -> dict:
    return json.loads((qwen / "settings.json").read_text(encoding="utf-8"))


def _council_hooks(settings: dict) -> list[str]:
    return [hook["command"] for groups in settings["hooks"].values() for group in groups
            for hook in group["hooks"] if "ai-council-" in hook["command"]]


def test_council_lands_at_every_level_and_the_person_s_settings_stay(
    tmp_path: Path, served_council: Served, fake_mcp: str,
) -> None:
    home, qwen, report = _install(tmp_path, served_council, fake_mcp)
    settings = _settings(qwen)
    assert settings["mcpServers"].pop("ai-council") == council_entry(home, fake_mcp, KEY)
    program = home / ".claude" / "hooks" / "ai-council-bin" / "council-hooks"
    registered = _council_hooks(settings)
    assert sorted(registered) == sorted([f"{program} --agent qwen-code update-notice",
                                         f"{program} --agent qwen-code doc-reminder",
                                         f"{program} --agent qwen-code project-conventions",
                                         f"{program} --agent qwen-code knowledge-tree",
                                         f"{program} --agent qwen-code knowledge-provenance",
                                         f"{program} --agent qwen-code session-link",
                                         f"{program} --agent qwen-code reanalyze",
                                         f"{program} --agent qwen-code completion-check",
                                         f"{program} --agent qwen-code finish-analysis",
                                         f"{program} --agent qwen-code knowledge-render-report",
                                         f"{program} --agent qwen-code session-marker",
                                         f"{program} --agent qwen-code self-update",
                                         *[f"{program} --agent qwen-code cleanup-dedup"] * 2,
                                         f"{program} --agent qwen-code kb-gate",
                                         f"{program} --agent qwen-code kb-marker",
                                         f"{program} --agent qwen-code recall-trigger",
                                         f"{program} --agent qwen-code context",
                                         f"{program} --agent qwen-code knowledge-read",
                                         *[f"{program} --agent qwen-code agent-telemetry"] * 4]), (
        "each registration names its agent")
    telemetry = {event: group.get("matcher") for event, groups in settings["hooks"].items() for group in groups
                 for hook in group.get("hooks", []) if str(hook.get("command", "")).endswith(" agent-telemetry")}
    assert telemetry == {"SessionStart": "", "UserPromptSubmit": "", "SessionEnd": "",
                         "PostToolUse": "run_shell_command|write_file|edit|read_file"}, (
        "telemetry on Qwen's session start and end, its prompt, and after a file tool or its shell")
    assert [group.get("matcher") for group in settings["hooks"]["SessionStart"]
            if group["hooks"][0]["command"].endswith(" self-update")] == [""], "self-update at Qwen's session start"
    first = settings["hooks"]["SessionStart"][0]["hooks"][0]["command"]
    assert first == f"{program} --agent qwen-code session-marker", (
        "the session's id is published first, where the bridge Qwen starts reads it (HK-7.43)")
    for event in ("SessionStart", "SessionEnd"):
        commands = [group["hooks"][0]["command"] for group in settings["hooks"][event]]
        assert commands[-2:] == [f"{program} --agent qwen-code agent-telemetry",
                                 f"{program} --agent qwen-code cleanup-dedup"], (
            f"the session's state is dropped at {event} after its telemetry went: {commands}")
    assert [group.get("matcher") for group in settings["hooks"]["UserPromptSubmit"]
            if group["hooks"][0]["command"].endswith(" doc-reminder")] == [""], "the doc reminder at Qwen's prompt"
    assert os.access(program, os.X_OK), "control: the registered program is there to run"
    gate = {event: group.get("matcher") for event, groups in settings["hooks"].items() for group in groups
            for hook in group.get("hooks", []) if str(hook.get("command", "")).endswith((" kb-gate", " kb-marker"))}
    assert gate == {"PreToolUse": "run_shell_command|write_file|edit|read_file|grep_search|glob",
                    "PostToolUse": "|".join(f"mcp__ai-council__{tool}" for tool in KB_TOOLS)}, (
        "the KB-first gate before Qwen's shell and file tools, opened after a knowledge call (HK-6.1)")
    recollection = [group for group in settings["hooks"]["PreToolUse"]
                    if group["hooks"][0]["command"].endswith(" recall-trigger")]
    assert recollection == [{"matcher": "run_shell_command|write_file|edit", "hooks": [
        {"type": "command", "command": f"{program} --agent qwen-code recall-trigger", "timeout": 10}]}], (
        "a recollection beside the call that acts, after the gate and the file's context (HK-7.42)")
    delivery = {(event, group.get("matcher"), hook.get("timeout")) for event, groups in settings["hooks"].items()
                for group in groups for hook in group.get("hooks", [])
                if str(hook.get("command", "")).endswith((" context", " knowledge-read"))}
    assert delivery == {("PreToolUse", "run_shell_command|write_file|edit|read_file", 35),
                        ("PostToolUse", "mcp__ai-council__get_knowledge|mcp__ai-council__brief_me_on", 5)}, (
        "a file's context before Qwen's shell and file tools, and what a knowledge read handed over after it "
        "(HK-6.2: Qwen hands a PreToolUse hook's text to the model)")
    for event in list(settings["hooks"]):
        settings["hooks"][event] = [group for group in settings["hooks"][event] if not any(
            str(hook.get("command", "")).endswith((" agent-telemetry", " self-update", " session-marker",
                                                   " doc-reminder",
                                                   " cleanup-dedup", " project-conventions", " kb-gate",
                                                   " kb-marker", " context", " knowledge-read", " recall-trigger"))
            for hook in group.get("hooks", []))]
        if not settings["hooks"][event]:
            del settings["hooks"][event]
    ours = settings["hooks"]["UserPromptSubmit"].pop()
    assert ours["matcher"] == "" and ours["hooks"][0]["type"] == "command", "the hook form Qwen ran in the HK-7.7 probe"
    edit = settings["hooks"]["PostToolUse"].pop()
    assert edit["matcher"] == "run_shell_command|write_file|edit", "Qwen's own file and shell tools (0.25.0)"
    link = settings["hooks"]["PostToolUse"].pop()
    assert link["matcher"] == "|".join(f"mcp__ai-council__{tool}" for tool in LINKED)
    cite = settings["hooks"]["PostToolUse"].pop()
    assert cite["matcher"] == "|".join(f"mcp__ai-council__{tool}" for tool in CITED), (
        "the writes whose answer names one entry, as the bash hook's matcher named them")
    tree = settings["hooks"]["PostToolUse"].pop()
    assert tree["matcher"] == ("mcp__ai-council__store_knowledge|mcp__ai-council__update_knowledge|"
                               "mcp__ai-council__batch_store_knowledge|mcp__ai-council__store_knowledge_files"), (
        "Qwen hands the hook the MCP tool under its own name, not the tool_call it went through (0.25.0)")
    if not settings["hooks"]["PostToolUse"]:
        del settings["hooks"]["PostToolUse"]
    end = settings["hooks"].pop("Stop")
    assert [hook["command"] for group in end for hook in group["hooks"]] == [
        f"{program} --agent qwen-code completion-check",
        f"{program} --agent qwen-code finish-analysis", f"{program} --agent qwen-code knowledge-render-report"], (
        "the end of a turn is Qwen's Stop (0.25.0)")
    assert settings == SETTINGS, "the person's and Qwen's own settings are as they were, $version included"
    assert stat.S_IMODE((qwen / "settings.json").stat().st_mode) & 0o077 == 0, "the key is the owner's alone"

    rules = (qwen / "QWEN.md").read_text(encoding="utf-8")
    assert rules.startswith(RULES) and rules.count("<!-- ai-council:begin") == 1
    assert "connected to Qwen Code" in rules and "brief_me_on" in rules
    skill = qwen / "skills" / "ai-council"
    assert skill.is_symlink() and (skill / "SKILL.md").is_file()
    assert (qwen / "skills" / "my-skill" / "SKILL.md").is_file()
    assert "Council installed hooks, mcp, skill, rules" in report, report


def test_a_second_install_changes_nothing(tmp_path: Path, served_council: Served, fake_mcp: str) -> None:
    _, qwen, _ = _install(tmp_path, served_council, fake_mcp)
    first = {name: (qwen / name).read_bytes() for name in ("settings.json", "QWEN.md")}
    _install(tmp_path, served_council, fake_mcp)
    assert {name: (qwen / name).read_bytes() for name in ("settings.json", "QWEN.md")} == first


def test_the_uninstall_gives_back_what_was_there(tmp_path: Path, served_council: Served, fake_mcp: str) -> None:
    home, qwen, _ = _install(tmp_path, served_council, fake_mcp)
    result = _uninstall(tmp_path / "alone" / "install-hooks.sh", home)
    assert result.returncode == 0, result.stdout + result.stderr
    assert _settings(qwen) == SETTINGS
    assert (qwen / "QWEN.md").read_text(encoding="utf-8") == RULES
    assert not (qwen / "skills" / "ai-council").exists()
    assert (qwen / "skills" / "my-skill" / "SKILL.md").is_file()


def test_an_uninstall_leaves_no_empty_tables_council_made(
    tmp_path: Path, served_council: Served, fake_mcp: str,
) -> None:
    home = tmp_path / "home"
    (home / ".qwen").mkdir(parents=True)
    (home / ".qwen" / "settings.json").write_text('{"model": {"name": "m"}}', encoding="utf-8")
    _install(tmp_path, served_council, fake_mcp)
    assert _uninstall(tmp_path / "alone" / "install-hooks.sh", home).returncode == 0
    assert _settings(home / ".qwen") == {"model": {"name": "m"}}


def test_qwen_home_is_where_council_goes_when_it_is_set(tmp_path: Path, served_council: Served, fake_mcp: str) -> None:
    elsewhere = tmp_path / "qwen-home"
    home, qwen, _ = _install(tmp_path, served_council, fake_mcp, qwen=elsewhere)
    assert "ai-council" in _settings(qwen)["mcpServers"]
    assert not (home / ".qwen").exists()


def test_a_run_without_a_key_keeps_the_key_the_last_run_wrote(
    tmp_path: Path, served_council: Served, fake_mcp: str,
) -> None:
    home, qwen, _ = _install(tmp_path, served_council, fake_mcp)
    _install(tmp_path, served_council, fake_mcp, AI_COUNCIL_API_TOKEN="")
    assert _settings(qwen)["mcpServers"]["ai-council"] == council_entry(home, fake_mcp, KEY)


def test_a_first_run_without_a_key_sends_the_one_in_the_environment(
    tmp_path: Path, served_council: Served, fake_mcp: str,
) -> None:
    """Qwen puts environment variables into its settings when it reads them (resolveEnvVarsInString,
    0.25.0; in a server's ``env`` too, measured in HK-7.43), so the entry names the variable instead
    of a key nobody gave."""
    home, qwen, report = _install(tmp_path, served_council, fake_mcp, AI_COUNCIL_API_TOKEN="")
    entry = _settings(qwen)["mcpServers"]["ai-council"]
    assert entry == council_entry(home, fake_mcp, "${AI_COUNCIL_API_TOKEN}")
    assert "AI_COUNCIL_API_TOKEN" in report, report


@pytest.mark.parametrize("planted", ["settings.json", "QWEN.md"])
def test_a_file_council_cannot_edit_safely_is_left_and_named(
    tmp_path: Path, served_council: Served, fake_mcp: str, planted: str,
) -> None:
    qwen = tmp_path / "home" / ".qwen"
    _plant_qwen(qwen)
    begin = "<!-- ai-council:begin (written by AI Council's hook installer; its --uninstall takes this block out) -->"
    # Settings that are not JSON at all, and a rules file with Council's begin line and no end line.
    broken = {"settings.json": '{\n  "model": {"name": "m"\n', "QWEN.md": f"{begin}\nno end\n"}
    (qwen / planted).write_text(broken[planted], encoding="utf-8")
    _, _, report = _install(tmp_path, served_council, fake_mcp)
    assert (qwen / planted).read_text(encoding="utf-8") == broken[planted]
    assert f"{qwen / planted}" in report and "not changed" in report, report
    assert (qwen / "skills" / "ai-council").is_symlink(), "the other pieces are written all the same"


def test_settings_with_a_comment_get_council_and_keep_the_comment(
    tmp_path: Path, served_council: Served, fake_mcp: str,
) -> None:
    """Qwen strips comments when it reads its settings, so a file with one is edited member by member:
    Council's hooks and server go in, the person's comment and keys stay, and the uninstall gives them back."""
    qwen = tmp_path / "home" / ".qwen"
    _plant_qwen(qwen)
    commented = '{\n  // mine\n  "model": {"name": "m"}\n}\n'
    (qwen / "settings.json").write_text(commented, encoding="utf-8")
    home, _, _ = _install(tmp_path, served_council, fake_mcp)
    text = (qwen / "settings.json").read_text(encoding="utf-8")
    assert "// mine" in text, text
    doc = _jsonc.loads(text)
    assert doc["mcpServers"]["ai-council"] == council_entry(home, fake_mcp, KEY)
    assert _council_hooks(doc), "control: Council's hooks went in"
    assert _uninstall(tmp_path / "alone" / "install-hooks.sh", home).returncode == 0
    after = (qwen / "settings.json").read_text(encoding="utf-8")
    assert "// mine" in after and _jsonc.loads(after) == {"model": {"name": "m"}}, after
