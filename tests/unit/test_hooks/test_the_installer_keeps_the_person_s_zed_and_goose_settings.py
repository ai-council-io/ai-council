"""Council's MCP server lands in Zed's ``settings.json`` and goose's ``config.yaml`` with the person's
file kept as it was (HK-7.5, part 9).

- Zed writes its ``settings.json`` with a comment header and trailing commas
  (``agent_configs/zed_initial_user_settings.json`` is the file it writes); the installer changes
  ``context_servers.ai-council`` alone — the program's stdio bridge, ``{"command", "args", "env"}``
  (Zed's ``ContextServerCommand``, crates/settings_content/src/project.rs), with ``--self-update``: Zed's
  agent runs no hooks, so its bridge keeps the install current (HK-D21).
- goose keeps its extensions in ``config.yaml`` (``agent_configs/goose_config.yaml`` is its documented
  full example); the installer writes ``extensions.ai-council`` line by line — the hook program's bridge
  as a stdio extension (``cmd``, ``args``, ``envs``), which Goose starts in its working folder (measured on
  1.61.1, HK-7.43) — and this test reads the result with PyYAML.

Neither agent expands a variable there (Goose measured: ``${VAR}`` in ``envs`` stays as written), so without
a key nothing is written and it is said.
What it does not see: Zed or goose reading the entry — neither is on this machine (HK-7.8).
"""
from __future__ import annotations

import stat
from pathlib import Path

import yaml

from tests.unit.test_hooks import jsonc_reader
from tests.unit.test_hooks import test_install_hooks as _installer_tests
from tests.unit.test_hooks.jsonc_reader import ZED
from tests.unit.test_hooks.test_the_installer_names_the_agents_it_found import _run_install
from tests.unit.test_hooks.test_the_installer_removes_only_its_own import _uninstall

#: The full example of goose's documentation (block/goose ``documentation/docs/guides/config-files.md``).
GOOSE = (Path(__file__).parent / "agent_configs" / "goose_config.yaml").read_text(encoding="utf-8")
fake_mcp = _installer_tests.fake_mcp
served_council = _installer_tests.served_council
Served = tuple[str, Path]

KEY = "aic_zed_goose_settings_test"
ZED_FILE = ".config/zed/settings.json"
GOOSE_FILE = ".config/goose/config.yaml"


def _install(tmp_path: Path, served: Served, mcp: str, planted: dict[str, str], **env: str) -> tuple[Path, str]:
    home = tmp_path / "home"
    for name, text in planted.items():
        (home / name).parent.mkdir(parents=True, exist_ok=True)
        if not (home / name).exists():
            (home / name).write_text(text, encoding="utf-8")
    _, result = _run_install(tmp_path, served, mcp, (".claude",), **{"AI_COUNCIL_API_TOKEN": KEY, **env})
    assert result.returncode == 0, f"installer failed:\n{result.stdout}\n{result.stderr}"
    return home, result.stdout + result.stderr


def _goose_entry(mcp: str, home: Path, token: str = KEY) -> dict:
    """Council's extension: the hook program's bridge, which Goose starts in its working folder (HK-7.43)."""
    program = home / ".claude" / "hooks" / "ai-council-bin" / "council-hooks"
    return {"enabled": True, "type": "stdio", "name": "ai-council",
            "description": "AI Council: the project knowledge, rules and code graph", "timeout": 300,
            "cmd": str(program), "args": ["mcp-bridge"],
            "envs": {"AI_COUNCIL_MCP_URL": mcp, "AI_COUNCIL_MCP_TOKEN": token}}


def test_zed_s_own_settings_get_council_s_server_and_keep_comments_and_commas(
    tmp_path: Path, served_council: Served, fake_mcp: str,
) -> None:
    home, report = _install(tmp_path, served_council, fake_mcp, {ZED_FILE: ZED})
    after = (home / ZED_FILE).read_text(encoding="utf-8")
    doc = jsonc_reader.loads(after)
    entry = doc.pop("context_servers").pop("ai-council")
    program = tmp_path / "home" / ".claude" / "hooks" / "ai-council-bin" / "council-hooks"
    assert entry == {"command": str(program), "args": ["mcp-bridge", "--self-update"],
                     "env": {"AI_COUNCIL_MCP_URL": fake_mcp, "AI_COUNCIL_MCP_TOKEN": KEY}}, (
        "Zed's agent runs no hooks: its bridge keeps the install current (HK-D21)", entry)
    assert doc == jsonc_reader.loads(ZED), "the person's settings read as before"
    assert after.startswith(ZED.split("{", 1)[0]) and '"dark": "One Dark",\n' in after, after
    assert stat.S_IMODE((home / ZED_FILE).stat().st_mode) & 0o077 == 0, "the file holds the key"
    assert any(line.startswith("  - Zed (") and line.endswith("Council installed mcp, skill, rules")
               for line in report.splitlines()), report


def test_zed_a_second_install_changes_nothing_and_the_uninstall_leaves_the_person_s_settings(
    tmp_path: Path, served_council: Served, fake_mcp: str,
) -> None:
    home, _ = _install(tmp_path, served_council, fake_mcp, {ZED_FILE: ZED})
    first = (home / ZED_FILE).read_text(encoding="utf-8")
    _install(tmp_path, served_council, fake_mcp, {})
    assert (home / ZED_FILE).read_text(encoding="utf-8") == first
    assert _uninstall(tmp_path / "alone" / "install-hooks.sh", home).returncode == 0
    after = (home / ZED_FILE).read_text(encoding="utf-8")
    assert jsonc_reader.loads(after) == jsonc_reader.loads(ZED), "context_servers, which Council made, goes with it"
    assert after.startswith(ZED.split("{", 1)[0]), "the comment header stays"


def test_zed_without_a_key_gets_no_server_and_it_is_said(
    tmp_path: Path, served_council: Served, fake_mcp: str,
) -> None:
    home, report = _install(tmp_path, served_council, fake_mcp, {ZED_FILE: ZED}, AI_COUNCIL_API_TOKEN="")
    assert (home / ZED_FILE).read_text(encoding="utf-8") == ZED
    assert "Zed: no API key was given" in report, report


def test_goose_s_config_gets_council_s_extension_and_reads_as_before_otherwise(
    tmp_path: Path, served_council: Served, fake_mcp: str,
) -> None:
    home, report = _install(tmp_path, served_council, fake_mcp, {GOOSE_FILE: GOOSE})
    after = (home / GOOSE_FILE).read_text(encoding="utf-8")
    doc = yaml.safe_load(after)
    assert doc["extensions"].pop("ai-council") == _goose_entry(fake_mcp, home), after
    assert doc == yaml.safe_load(GOOSE), "the person's settings read as before"
    assert after.startswith(GOOSE.rstrip("\n")), "the person's lines are kept byte for byte"
    assert stat.S_IMODE((home / GOOSE_FILE).stat().st_mode) & 0o077 == 0, "the file holds the key"
    assert any(line.startswith("  - Goose (") and line.endswith("Council installed hooks, mcp, skill, rules")
               for line in report.splitlines()), report


def test_goose_a_second_install_changes_nothing_and_the_uninstall_gives_back_the_bytes(
    tmp_path: Path, served_council: Served, fake_mcp: str,
) -> None:
    home, _ = _install(tmp_path, served_council, fake_mcp, {GOOSE_FILE: GOOSE})
    first = (home / GOOSE_FILE).read_text(encoding="utf-8")
    assert "ai-council" in yaml.safe_load(first)["extensions"], "control: Council's extension was there to take out"
    _install(tmp_path, served_council, fake_mcp, {})
    assert (home / GOOSE_FILE).read_text(encoding="utf-8") == first
    assert _uninstall(tmp_path / "alone" / "install-hooks.sh", home).returncode == 0
    assert (home / GOOSE_FILE).read_text(encoding="utf-8") == GOOSE


def test_goose_a_run_without_a_key_keeps_the_key_and_a_first_one_writes_nothing(
    tmp_path: Path, served_council: Served, fake_mcp: str,
) -> None:
    home, report = _install(tmp_path, served_council, fake_mcp, {GOOSE_FILE: GOOSE}, AI_COUNCIL_API_TOKEN="")
    assert (home / GOOSE_FILE).read_text(encoding="utf-8") == GOOSE
    assert "Goose: no API key was given" in report, report
    _install(tmp_path, served_council, fake_mcp, {})
    _, again = _install(tmp_path, served_council, fake_mcp, {}, AI_COUNCIL_API_TOKEN="")
    assert yaml.safe_load((home / GOOSE_FILE).read_text(encoding="utf-8"))["extensions"]["ai-council"] == \
        _goose_entry(fake_mcp, home)
    assert "Goose: no API key was given" not in again, "the key the last run wrote is the key"


def test_a_goose_config_the_line_reader_cannot_be_sure_of_is_left_and_named(
    tmp_path: Path, served_council: Served, fake_mcp: str,
) -> None:
    text = "extensions:\n\tdeveloper:\n\t\tenabled: true\n"
    home, report = _install(tmp_path, served_council, fake_mcp, {GOOSE_FILE: text})
    assert (home / GOOSE_FILE).read_text(encoding="utf-8") == text
    assert str(home / GOOSE_FILE) in report and "not changed" in report, report
    assert "not installed: mcp" in report, report

