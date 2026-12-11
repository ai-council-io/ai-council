"""Self-update keeps Council in step with the agents on the machine (HK-7.6): the update reaches every
agent Council is in, an agent that appeared since the last install gets Council and the person is told,
and an agent that left takes Council's entries outside its own folder with it — without breaking the
update.

The road is the real one end to end: the installed hook program's ``self-update``, started with an
agent's session start payload, hands the check to a detached copy, which sees a new digest at a stand-in
Council, downloads the archive — it carries the hook program built from this tree — and runs that build's
own `install` against it (HK-D16: no bash on the way). Archive v2 differs from v1 in the text of
Council's skill, so a skill that still reads v1
is a tree the update did not replace. Every target is the hook program's (HK-4.1) and carries the rules
text in the program, so a target the update ran is seen by Council's block coming back where it was
taken out.

An update starts from Codex as it does from Claude Code: since HK-3.1 every agent with a session start
runs it. What it does not see: an agent without one (opencode, Hermes). Agents found through this machine's
PATH (claude, codex, qwen, code) are found in every sandbox, so the agents that appear and leave here are
ones found by their folder alone: Kiro, Cline, Zed and Goose — none is on this machine's PATH.

An agent Council no longer supports (HK-D19) is never found, so the update takes out what an earlier
install left for it, as that install's own program wrote it (``council-hooks/tests/fixtures/retired/``).
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import uuid
from pathlib import Path

import pytest

from tests.council_hooks_program import for_this_machine, program, stage_builds
from tests.unit.test_hooks import test_install_hooks as _installer_tests
from tests.unit.test_hooks.test_install_hooks import INSTALLER, ROOT, _machine_env
from tests.unit.test_hooks.test_the_installer_names_the_agents_it_found import _agent_variables, _run_install
from tests.waiting import wait_for_value_blocking

fake_mcp = _installer_tests.fake_mcp
served_council = _installer_tests.served_council
Served = tuple[str, Path]

#: What archive v2 adds to Council's skill, so the update has a digest of its own and a text to be seen by.
SKILL_V2 = "\n<!-- update two -->\n"
#: Council's block in a rules file: the program carries its text, so the update is seen by the block
#: coming back where it was taken out, not by the archive's text.
BLOCK = "<!-- ai-council:begin"
#: The person's own rules file beside Council's in Cline's rules directory, outside ~/.cline.
PERSON_RULES = "# my rules\nAnswer briefly.\n"
CLINE_RULES = Path("Documents") / "Cline" / "Rules"
#: What the program before HK-D19 left for Roo Code and Aider, recorded from its own install.
RETIRED = ROOT / "council-hooks" / "tests" / "fixtures" / "retired"
PERSON_AIDER = "# my aider\nread:\n  - CONVENTIONS.md\nauto-commits: false\n"


def _archive(out: Path, hooks: Path, builds: Path) -> None:
    subprocess.run(
        ["tar", "czf", str(out), "--exclude=__pycache__", "--exclude=*.pyc",
         "-C", str(hooks), "ai-council-conventions",
         "-C", str(ROOT / "scripts"), "install-hooks.sh", "-C", str(builds), "ai-council-builds"],
        check=True, capture_output=True,
    )


#: `build=` for an archive with no build for this machine: the installer then cannot list the agents.
NO_BUILD = "none"


def _publish(tmp_path: Path, served: Served, version: str, build: str = "") -> None:
    """Council serves archive `version` (v1: this tree's hooks; v2: the same with another skill text),
    and its digest; the update installs with the build the archive carries (HK-D16)."""
    _, agent_dir = served
    hooks = tmp_path / f"hooks-{version}"
    if not hooks.exists():
        for package in ("ai-council-conventions",):
            shutil.copytree(ROOT / "scripts" / "hooks" / package, hooks / package,
                            ignore=shutil.ignore_patterns("__pycache__"))
        if version == "v2":
            skill = hooks / "ai-council-conventions" / "skills" / "ai-council" / "SKILL.md"
            skill.write_text(skill.read_text(encoding="utf-8") + SKILL_V2, encoding="utf-8")
    builds = stage_builds(tmp_path / f"recipe-{version}-{uuid.uuid4().hex[:6]}",
                          for_this_machine(None if build == NO_BUILD else program()))
    archive = agent_dir / "ai-council-hooks.tar.gz"
    _archive(archive, hooks, builds)
    (agent_dir / "ai-council-hooks.tar.gz.sha256").write_text(
        hashlib.sha256(archive.read_bytes()).hexdigest() + "\n", encoding="utf-8")
    (agent_dir.parent / "install-hooks.sh").write_text(INSTALLER.read_text(encoding="utf-8"), encoding="utf-8")


def _first_install(tmp_path: Path, served: Served, mcp: str, dirs: tuple[str, ...]) -> Path:
    _publish(tmp_path, served, "v1")
    home, result = _run_install(tmp_path, served, mcp, (".claude", *dirs))
    assert result.returncode == 0, f"installer failed:\n{result.stdout}\n{result.stderr}"
    return home


#: The session start each agent hands the program, as recorded from the agent itself.
SESSION_START = {
    "claude-code": json.dumps({"session_id": f"s-{uuid.uuid4()}", "hook_event_name": "SessionStart",
                               "source": "startup"}),
    "codex": (ROOT / "council-hooks" / "tests" / "payloads" / "codex" / "session-start.json").read_text(
        encoding="utf-8"),
}


def _update(tmp_path: Path, served: Served, home: Path, build: str = "", agent: str = "claude-code") -> str:
    """Council ships v2; a session of `agent` starts; the update's own verdict once its installer ran."""
    _publish(tmp_path, served, "v2", build)
    hooks = home / ".claude" / "hooks"
    env = {name: value for name, value in _machine_env().items() if name not in _agent_variables()}
    env.pop("AI_COUNCIL_API_TOKEN", None)
    env.update(HOME=str(home), AI_COUNCIL_STATE_ROOT=str(tmp_path / "state"))
    status = hooks / ".self-update-status"
    status.unlink(missing_ok=True)
    started = subprocess.run(
        [str(hooks / "ai-council-bin" / "council-hooks"), "--agent", agent, "self-update"],
        input=SESSION_START[agent], capture_output=True, text=True, timeout=30, env=env, check=False,
    )
    assert (started.returncode, started.stdout) == (0, ""), started
    return wait_for_value_blocking(
        lambda: status.read_text(encoding="utf-8") if status.exists() else "",
        lambda s: "verdict=" in s and "verdict=updating" not in s,
        "the update's installer to finish", budget_s=120.0,
    )


def _notice(home: Path) -> str:
    notice = home / ".claude" / "hooks" / ".ai-council-update-notice"
    return notice.read_text(encoding="utf-8") if notice.exists() else ""


def _log(home: Path) -> str:
    return (home / ".claude" / "hooks" / "self-update.log").read_text(encoding="utf-8")


def test_the_update_reaches_claude_code_and_codex_alike(
    tmp_path: Path, served_council: Served, fake_mcp: str,
) -> None:
    home = _first_install(tmp_path, served_council, fake_mcp, (".codex",))
    agents_md = home / ".codex" / "AGENTS.md"
    skill = home / ".claude" / "skills" / "ai-council"
    assert BLOCK in agents_md.read_text(encoding="utf-8") and skill.is_symlink(), "control: Council in both"
    skill.unlink()  # as an install that predates the skill would have left Claude Code
    agents_md.write_text("", encoding="utf-8")  # as an install that predates Codex's rules would have left it

    verdict = _update(tmp_path, served_council, home)

    assert "verdict=updated" in verdict, verdict + _log(home)
    assert BLOCK in agents_md.read_text(encoding="utf-8"), "Codex's target did not run"
    assert skill.is_symlink() and (skill / "SKILL.md").is_file(), "Claude Code's target did not run"
    assert (skill / "SKILL.md").read_text(encoding="utf-8").endswith(SKILL_V2), "the tree is not v2's"


def test_a_codex_session_start_updates_the_machine(
    tmp_path: Path, served_council: Served, fake_mcp: str,
) -> None:
    """A machine whose person works in Codex: before HK-3.1 only Claude Code's session start updated it."""
    home = _first_install(tmp_path, served_council, fake_mcp, (".codex",))
    hooks_json = json.loads((home / ".codex" / "hooks.json").read_text(encoding="utf-8"))
    assert any(hook["command"].endswith("--agent codex self-update") for group in hooks_json["hooks"]["SessionStart"]
               for hook in group["hooks"]), "control: the install registered the update on Codex's session start"
    agents_md = home / ".codex" / "AGENTS.md"
    agents_md.write_text("", encoding="utf-8")

    verdict = _update(tmp_path, served_council, home, agent="codex")

    assert "verdict=updated" in verdict, verdict + _log(home)
    assert BLOCK in agents_md.read_text(encoding="utf-8"), "Codex's target did not run: the update did not"


def test_an_agent_found_since_the_install_gets_council_and_the_person_is_told(
    tmp_path: Path, served_council: Served, fake_mcp: str,
) -> None:
    home = _first_install(tmp_path, served_council, fake_mcp, ())
    assert "now also in" not in _notice(home), "control: a first install names nothing as new"
    (home / ".kiro").mkdir()

    verdict = _update(tmp_path, served_council, home)

    assert "verdict=updated" in verdict, verdict + _log(home)
    rules = home / ".kiro" / "steering" / "ai-council.md"
    assert BLOCK in rules.read_text(encoding="utf-8")
    assert (home / ".kiro" / "skills" / "ai-council").is_symlink()
    assert "AI Council is now also in Kiro" in _notice(home), _notice(home)
    assert "AI Council is now also in Kiro" in _log(home)
    assert "now also in Claude Code" not in _notice(home), "an agent that was there is not new"


def _with_cline_zed_and_goose(tmp_path: Path, served: Served, mcp: str) -> Path:
    home = tmp_path / "home"
    (home / CLINE_RULES).mkdir(parents=True)
    (home / CLINE_RULES / "mine.md").write_text(PERSON_RULES, encoding="utf-8")
    home = _first_install(tmp_path, served, mcp, (".cline/data/db", ".config/zed", ".config/goose"))
    assert (home / CLINE_RULES / "ai-council.md").is_file(), "control: Council's rules for Cline"
    assert (home / ".agents" / "skills" / "ai-council").is_symlink(), "control: the skill Zed and Goose share"
    return home


def test_an_agent_that_left_takes_council_s_entries_outside_its_folder_with_it(
    tmp_path: Path, served_council: Served, fake_mcp: str,
) -> None:
    home = _with_cline_zed_and_goose(tmp_path, served_council, fake_mcp)
    shutil.rmtree(home / ".cline")
    shutil.rmtree(home / ".config" / "zed")

    verdict = _update(tmp_path, served_council, home)

    assert "verdict=updated" in verdict, verdict + _log(home)
    assert not (home / CLINE_RULES / "ai-council.md").exists(), "Cline's rules outside its folder were left"
    assert (home / CLINE_RULES / "mine.md").read_text(encoding="utf-8") == PERSON_RULES
    assert (home / ".agents" / "skills" / "ai-council").is_symlink(), "Goose is still here and reads that skill"
    notice = _notice(home)
    assert "Cline is no longer on this machine" in notice, notice
    assert "Zed is no longer on this machine" in notice, notice
    assert "Goose is no longer" not in notice


def test_an_install_that_cannot_list_the_agents_takes_nothing_out(
    tmp_path: Path, served_council: Served, fake_mcp: str,
) -> None:
    """Not listed is not gone: an update whose archive carries no build of this install's platform is
    refused before anything runs (HK-D8, HK-D16), knows nothing about the agents, and takes nothing out."""
    home = _with_cline_zed_and_goose(tmp_path, served_council, fake_mcp)

    verdict = _update(tmp_path, served_council, home, build=NO_BUILD)

    assert "verdict=update-failed" in verdict, verdict + _log(home)
    assert "no-build platform=" in verdict, "control: the update was refused for want of a build"
    assert (home / CLINE_RULES / "ai-council.md").is_file()
    assert "no longer on this machine" not in _notice(home)


def _plant_what_an_older_install_left(home: Path) -> None:
    """Roo Code's and Aider's entries as the program before HK-D19 wrote them, and their report rows."""
    for file in (".roo/rules/ai-council.md", ".aider/ai-council.md"):
        (home / file).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(RETIRED / "home" / file, home / file)
    conf = (RETIRED / "aider.conf.yml").read_text(encoding="utf-8").replace("@HOME@", str(home))
    (home / ".aider.conf.yml").write_text(conf, encoding="utf-8")
    (home / ".roo" / "skills").mkdir(parents=True)
    hooks = home / ".claude" / "hooks"
    (home / ".roo" / "skills" / "ai-council").symlink_to(hooks / "ai-council-conventions" / "skills" / "ai-council")
    report_path = hooks / ".ai-council-install-report.json"
    report = json.loads(report_path.read_text(encoding="utf-8"))
    report["agents"] += json.loads((RETIRED / "report-agents.json").read_text(encoding="utf-8"))
    report_path.write_text(json.dumps(report), encoding="utf-8")


def test_an_update_takes_council_out_of_the_agents_it_no_longer_supports(
    tmp_path: Path, served_council: Served, fake_mcp: str,
) -> None:
    home = tmp_path / "home"
    (home / ".roo" / "rules").mkdir(parents=True)
    (home / ".roo" / "rules" / "mine.md").write_text(PERSON_RULES, encoding="utf-8")
    home = _first_install(tmp_path, served_council, fake_mcp, ())
    _plant_what_an_older_install_left(home)

    verdict = _update(tmp_path, served_council, home)

    assert "verdict=updated" in verdict, verdict + _log(home)
    for gone in (".roo/rules/ai-council.md", ".roo/skills/ai-council", ".aider/ai-council.md"):
        assert not os.path.lexists(home / gone), f"{gone} was left"
    assert (home / ".aider.conf.yml").read_text(encoding="utf-8") == PERSON_AIDER
    assert (home / ".roo" / "rules" / "mine.md").read_text(encoding="utf-8") == PERSON_RULES
    for name in ("Roo Code", "Aider"):
        assert f"AI Council no longer supports {name}" in _notice(home), _notice(home)


@pytest.fixture(autouse=True)
def _no_cline_kiro_zed_or_goose_on_path() -> None:
    names = ("cline", "kiro-cli", "kiro", "zed", "zeditor", "goose")
    found = [name for name in names if shutil.which(name, path=os.environ["PATH"])]
    if found:
        pytest.skip(f"{', '.join(found)} on this machine's PATH: the agent is found in every sandbox")
