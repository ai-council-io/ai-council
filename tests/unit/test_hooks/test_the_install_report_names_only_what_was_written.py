"""The install report names a level installed only when its target wrote it (defect 7c651673).

The report a person reads ("Council installed hooks, mcp, …") and the one Council keeps
(``.ai-council-install-report.json`` → Profile → My computers, System Health → Machines) used to take
an agent's levels from the registry — what its target PROMISES to write. A level the target refused
was named installed all the same: on the owner's Mac Codex read "installed hooks, mcp, skill, rules"
under the line that said its config.toml was not changed.

Now each target says what it did with each level (``AC_LEVEL_OUTCOMES``, one line per level), and the
report is built from that: a refused level is "not installed" with the target's reason, a level the
target said nothing of is "not confirmed", and either makes the computer one where Council does not
fully work — the session line and Council's record say it in one sentence (``install-status.sh``).

What it does not see: a target that says "ok" of a level it did not write — the tests of each target
hold what it writes; and the live record in Council, which the smoke's hooks-install leg holds
(``hooks-install[refused-level-reported]``).
"""
from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

from tests.council_hooks_program import program
from tests.hook_invocation_gate import hook_isolation_env
from tests.unit.test_hooks import test_install_hooks as _installer_tests
from tests.unit.test_hooks.test_the_installer_puts_council_into_codex import _install, _plant_codex

fake_mcp = _installer_tests.fake_mcp
served_council = _installer_tests.served_council
Served = tuple[str, Path]

REGISTRY = _installer_tests.ROOT / "council-hooks" / "agents.json"
NOT_AN_OBJECT = '["not", "an", "object"]'


def _said(home: Path) -> str:
    """What the SessionStart hook the install registered says to the person: `""` for nothing. Council
    is told the same sentences (`council-hooks report-machine` takes them from the same function)."""
    env = {"PATH": os.environ["PATH"], "HOME": str(home), "LANG": "C.UTF-8", **hook_isolation_env()}
    payload = {"session_id": "s-install-report", "hook_event_name": "SessionStart", "source": "startup"}
    result = subprocess.run(  # noqa: S603 — the program built from this tree
        [str(program()), "--agent", "claude-code", "install-status"], input=json.dumps(payload),
        capture_output=True, text=True, env=env, timeout=20, check=False,
    )
    assert result.returncode == 0, result.stderr
    if not result.stdout.strip():
        return ""
    answer = json.loads(result.stdout)
    assert set(answer) == {"systemMessage"}, f"only the person's line, nothing for the model: {answer}"
    return str(answer["systemMessage"])


def _record(home: Path) -> dict[str, dict]:
    report = json.loads((home / ".claude" / "hooks" / ".ai-council-install-report.json").read_text(encoding="utf-8"))
    return {agent["id"]: agent for agent in report["agents"]}


def _person_line(report: str, name: str) -> str:
    lines = [line for line in report.splitlines() if line.startswith(f"  - {name} (")]
    assert len(lines) == 1, report
    return lines[0]


def test_a_level_its_target_refused_is_not_named_installed(
    tmp_path: Path, served_council: Served, fake_mcp: str,
) -> None:
    codex = tmp_path / "home" / ".codex"
    _plant_codex(codex)
    (codex / "hooks.json").write_text(NOT_AN_OBJECT, encoding="utf-8")
    home, _, report = _install(tmp_path, served_council, fake_mcp)

    assert _person_line(report, "Codex CLI").endswith("Council installed mcp, skill, rules"), report
    refused = [line for line in report.splitlines() if line.startswith("      not installed: hooks")]
    assert refused and "hooks.json" in refused[0] and "not changed" in refused[0], report

    codex_record = _record(home)["codex"]
    assert codex_record["installed"] == ["mcp", "skill", "rules"]
    assert [m for m in codex_record["missing"] if m.startswith("hooks: ")], codex_record
    assert _record(home)["claude-code"]["installed"] == ["hooks", "mcp", "skill"]

    said = _said(home)
    assert said.startswith("AI Council: Codex CLI runs without Council's hooks") and "hooks.json" in said, said
    assert said.count("AI Council: ") == 1, said


def test_a_second_install_that_writes_the_level_clears_the_problem(
    tmp_path: Path, served_council: Served, fake_mcp: str,
) -> None:
    codex = tmp_path / "home" / ".codex"
    _plant_codex(codex)
    (codex / "hooks.json").write_text(NOT_AN_OBJECT, encoding="utf-8")
    home, _, _ = _install(tmp_path, served_council, fake_mcp)
    (codex / "hooks.json").write_text("{}", encoding="utf-8")
    _, _, report = _install(tmp_path, served_council, fake_mcp)

    assert _person_line(report, "Codex CLI").endswith("Council installed hooks, mcp, skill, rules"), report
    assert _record(home)["codex"]["installed"] == ["hooks", "mcp", "skill", "rules"]
    assert _said(home) == ""


def _resolve(place: str | dict[str, str], home: Path) -> Path:
    """A registry place on this machine: ``${VAR:-~/x}`` as if VAR were unset."""
    text = place["linux"] if isinstance(place, dict) else place
    text = re.sub(r"\$\{[A-Z_]+:-([^}]*)\}", r"\1", text)
    return home / text.removeprefix("~/").removeprefix("~")


def _make_found(detect_dir: str | dict, home: Path) -> None:
    """Leave in *home* what the program finds an agent by: its directory, or where the registry asks
    for one of the entries only the agent keeps there (``holding``), the first of them — the program
    asks only whether that entry exists."""
    if isinstance(detect_dir, dict) and "holding" in detect_dir:
        _resolve(detect_dir["place"], home).joinpath(detect_dir["holding"][0]).mkdir(parents=True)
    else:
        _resolve(detect_dir, home).mkdir(parents=True, exist_ok=True)


def test_every_target_says_what_it_did_with_every_level_it_promises(
    tmp_path: Path, served_council: Served, fake_mcp: str,
) -> None:
    """The gate: every agent the registry gives a target, found here, is reported level by level
    from its own target's word — derived from the registry, so a target added later is held too."""
    home = tmp_path / "home"
    promised = {}
    for agent in json.loads(REGISTRY.read_text(encoding="utf-8"))["agents"]:
        install = agent.get("install") or {}
        if install.get("target"):
            promised[agent["id"]] = install["levels"]
            _make_found(agent["detect"]["dirs"][0], home)
    _, _, report = _install(tmp_path, served_council, fake_mcp)

    record = _record(home)
    assert set(record) == set(promised), report
    for agent_id, levels in promised.items():
        assert record[agent_id]["installed"] == levels, (agent_id, record[agent_id], report)
        assert not [m for m in record[agent_id]["missing"] if m.split(":")[0] in levels], record[agent_id]
    assert _said(home) == ""
