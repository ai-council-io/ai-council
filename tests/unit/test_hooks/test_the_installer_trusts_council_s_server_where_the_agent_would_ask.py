"""The install trusts Council's whole MCP server in the agents that would ask before every call, and
tells the person so.

Measured on 2026-12-01 (HK-7.26, ``knowledge/note/531599b5af9049dab752c8886284c599``) with each agent's
release build on a fake model and no approval bypass: Qwen Code 0.25.0, Gemini CLI 0.70.0, Antigravity
CLI 1.5.20 and Grok Build 1.0.92 ask before each call of an MCP tool, Council's reading tools included,
and their headless runs refuse the call. The owner decided Council trusts its whole server in them (HK-D18,
``knowledge/decision/4ebf4d19254b4361a44269842fb306af``); each agent's own mechanism, measured to let
every call through in its headless run: ``trust: true`` in Council's entry (Qwen, Gemini), Council's own
``[[permission.rules]]`` entry (Grok), ``mcp(ai-council/*)`` in ``permissions.allow`` (Antigravity).

Codex is the control: it lets a tool marked ``readOnlyHint`` through by itself (HK-7.24), so Council
writes no trust there and its section says none.
"""
from __future__ import annotations

import json
import tomllib
from pathlib import Path

import pytest

from tests.unit.test_hooks import test_install_hooks as _installer_tests
from tests.unit.test_hooks.test_the_installer_names_the_agents_it_found import _run_install

#: The installer tests' stand-ins for Council and MCP, found by pytest under these names.
fake_mcp = _installer_tests.fake_mcp
served_council = _installer_tests.served_council
Served = tuple[str, Path]

KEY = "aic_trusted_server_test"
SAID = "Council's server is trusted"
#: The agent's name as the report heads its section, and the headless run the sentence names.
TRUSTED = {"Qwen Code": "qwen -p", "Gemini CLI": "gemini -p", "Antigravity": "agy -p", "Grok Build": "grok -p"}
DIRS = (".claude", ".codex", ".qwen", ".gemini", ".gemini/config", ".grok")


def _sections(report: str) -> dict[str, str]:
    """Each found agent's part of the report's summary, by the name that heads it."""
    sections: dict[str, str] = {}
    name = ""
    for line in report.splitlines():
        if line.startswith("  - ") and " (" in line:
            name = line[4:line.index(" (")]
            sections[name] = ""
        elif name and line.startswith("      "):
            sections[name] += line.strip() + "\n"
        else:
            name = ""
    return sections


@pytest.fixture
def installed(tmp_path: Path, served_council: Served, fake_mcp: str) -> tuple[Path, dict[str, str]]:
    home, result = _run_install(tmp_path, served_council, fake_mcp, DIRS, AI_COUNCIL_API_TOKEN=KEY)
    assert result.returncode == 0, f"installer failed:\n{result.stdout}\n{result.stderr}"
    return home, _sections(result.stdout + result.stderr)


@pytest.mark.parametrize("agent", sorted(TRUSTED))
def test_the_person_is_told_council_s_server_is_trusted_and_what_runs_without_asking(
    installed: tuple[Path, dict[str, str]], agent: str,
) -> None:
    _, report = installed
    assert agent in report, f"the report has no section for {agent}: {sorted(report)}"
    said = report[agent]
    assert SAID in said, f"{agent}'s section does not say Council's server is trusted:\n{said}"
    assert f"`{TRUSTED[agent]}` included" in said, f"{agent}'s section does not name its headless run:\n{said}"


def test_each_agent_s_own_settings_carry_the_trust(installed: tuple[Path, dict[str, str]]) -> None:
    home, _ = installed
    for settings in (".qwen/settings.json", ".gemini/settings.json"):
        server = json.loads((home / settings).read_text(encoding="utf-8"))["mcpServers"]["ai-council"]
        assert server.get("trust") is True, f"{settings}: {server}"
    grok = tomllib.loads((home / ".grok/config.toml").read_text(encoding="utf-8"))
    assert {"action": "allow", "tool": "mcp", "pattern": "ai-council__*"} in grok["permission"]["rules"], grok
    agy = json.loads((home / ".gemini/antigravity-cli/settings.json").read_text(encoding="utf-8"))
    assert "mcp(ai-council/*)" in agy["permissions"]["allow"], agy


def test_codex_which_lets_a_reading_tool_through_gets_no_trust(installed: tuple[Path, dict[str, str]]) -> None:
    home, report = installed
    assert "Codex CLI" in report, f"the report has no section for Codex CLI: {sorted(report)}"
    assert SAID not in report["Codex CLI"], report["Codex CLI"]
    codex = tomllib.loads((home / ".codex/config.toml").read_text(encoding="utf-8"))
    server = codex["mcp_servers"]["ai-council"]
    assert set(server) == {"command", "args", "env"}, f"Council wrote more than its server for Codex: {codex}"
    assert "permission" not in codex and "default_tools_approval_mode" not in server, codex
