"""The installer names the agents it found on the machine and what it put into each, read from the
registry the hook program carries (`council-hooks agents --found`, HK-7.1) — among them the two
that run Claude Code's hooks themselves, Cursor and Grok Build, with how to stop that (HK-0.4).

The install is the download road with the program built from this tree in the archive, so the
list is the program's, and HOME is the test's own. Every variable an agent in the registry reads
(`${CODEX_HOME:-…}` and the like) is taken out of the installer's environment, so no place
resolves into the developer's own settings.

The refusal of a machine with no agent, an agent without a target named in it, the agents looked for
before anything is written, and a hook an agent cannot run said and reported are the program's own
since HK-4.1 step 1c, and are held where PATH can be emptied: `council-hooks/tests/install_run.rs`.

What it does not see: PATH is this machine's — the installer needs its tools — so an agent whose
binary is on this machine's PATH is found here too. The assertions are about agents found by a
directory the test planted; the "not there" case stands only where no such binary is on PATH,
and it says so when it cannot.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.council_hooks_program import CRATE, for_this_machine, program, stage_builds
from tests.unit.test_hooks import test_install_hooks as _installer_tests
from tests.unit.test_hooks.test_install_hooks import INSTALLER, _install_against, _machine_env
from tests.unit.test_hooks.test_the_installer_puts_the_program_in_place import _archive

#: The installer tests' stand-ins for Council and MCP, found by pytest under these names.
fake_mcp = _installer_tests.fake_mcp
served_council = _installer_tests.served_council

_AGENTS = "Agents on this machine (found by the hook program"
_OTHER_AGENTS = "Other agents on this machine run these hooks too."


def _registry() -> dict:
    return json.loads((CRATE / "agents.json").read_text(encoding="utf-8"))


def _agent_variables() -> set[str]:
    """Every variable a place in the registry is resolved through, read off the registry."""
    return set(re.findall(r"\$\{([A-Z_][A-Z0-9_]*)", (CRATE / "agents.json").read_text(encoding="utf-8")))


def _binaries(agent_id: str) -> list[str]:
    agent = next(a for a in _registry()["agents"] if a["id"] == agent_id)
    return agent["detect"]["binaries"]


def _run_install(
    tmp_path: Path, served: tuple[str, Path], mcp_url: str, dirs: tuple[str, ...] = (),
    build: Path | str | None = None, **extra_env: str,
) -> tuple[Path, subprocess.CompletedProcess[str]]:
    """A download install into a HOME holding `dirs`, carrying this tree's program — or `build`, a
    stand-in script for this machine's build; (HOME, the finished run). Run again in the same
    `tmp_path`, it installs the archive the first run served."""
    base_url, agent_dir = served
    archive = agent_dir / "ai-council-hooks.tar.gz"
    if not archive.exists():
        builds = stage_builds(tmp_path / "recipe", for_this_machine(build if build is not None else program()))
        _archive(archive, builds)
    home = tmp_path / "home"
    for name in dirs:
        (home / name).mkdir(parents=True, exist_ok=True)
    alone = tmp_path / "alone"
    alone.mkdir(exist_ok=True)
    installer = alone / "install-hooks.sh"
    installer.write_text(INSTALLER.read_text(encoding="utf-8"), encoding="utf-8")
    env = {name: value for name, value in _machine_env().items() if name not in _agent_variables()}
    env.pop("AI_COUNCIL_API_TOKEN", None)
    env.update(HOME=str(home), AI_COUNCIL_URL=base_url, AI_COUNCIL_MCP_URL=mcp_url, **extra_env)
    result = subprocess.run(
        ["bash", str(installer)], capture_output=True, text=True, check=False, cwd=str(alone), env=env,
    )
    return home, result


def _install(
    tmp_path: Path, served: tuple[str, Path], mcp_url: str, dirs: tuple[str, ...] = (),
) -> tuple[Path, str]:
    """`_run_install` that must succeed. HOME has a `.claude`: the machine has Claude Code, so the
    install does not depend on whether this machine's PATH carries a `claude`."""
    home, result = _run_install(tmp_path, served, mcp_url, (".claude", *dirs))
    assert result.returncode == 0, f"installer failed:\n{result.stdout}\n{result.stderr}"
    return home, result.stdout


def _block(out: str, header: str) -> list[str]:
    """The lines from `header` to the next blank line."""
    lines = out.splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith(header))
    block = []
    for line in lines[start:]:
        if not line.strip():
            break
        block.append(line)
    return block


def _from(out: str, header: str) -> str:
    return out[out.index(header):] if header in out else ""


def test_the_installer_lists_the_agents_it_found_and_what_it_put_there(
    tmp_path: Path, served_council: tuple[str, Path], fake_mcp: str,
) -> None:
    home, out = _install(tmp_path, served_council, fake_mcp, (".dsh",))
    listed = _block(out, _AGENTS)

    claude = [line for line in listed if line.startswith("  - Claude Code (")]
    assert len(claude) == 1 and claude[0].endswith("): Council installed hooks, mcp, skill"), listed
    after = listed[listed.index(claude[0]) + 1:]
    assert "      not installed: rules (Council leaves it out)" in after, "what Council did not put in is said"
    deepseek = f"  - DeepSeek Harness (directory {home / '.dsh'}): Council installed hooks, skill, rules"
    assert deepseek in listed, listed
    assert any(line.startswith("      not installed: mcp — no API key was given") for line in listed), (
        "the bridge without a key is said, not skipped"
    )
    assert not any("OpenClaw" in line for line in listed), "control: found only by a directory nobody planted"


def test_without_the_program_the_install_is_refused_and_lists_nothing(tmp_path: Path, fake_mcp: str) -> None:
    """The link road from a checkout that has no crate has no program: the install is refused in
    words (HK-D8), before any agent is looked for."""
    _, result = _install_against(tmp_path, fake_mcp, program=False)

    assert "Nothing was installed or changed" in result.stderr, result.stderr
    assert _AGENTS not in result.stdout, result.stdout


def test_the_installer_names_the_other_agents_that_run_these_hooks(
    tmp_path: Path, served_council: tuple[str, Path], fake_mcp: str,
) -> None:
    """Both import Claude Code's hook settings by default; the import is switched off by the person."""
    home, out = _install(tmp_path, served_council, fake_mcp, (".cursor", ".grok"))

    said = _from(out, _OTHER_AGENTS)
    assert "Cursor: Settings -> Agents -> Third-Party Imports" in said, out
    assert f"Grok Build: add to {home / '.grok' / 'config.toml'}" in said, out
    assert "[compat.claude]" in said and "hooks = false" in said, out


def test_the_installer_says_nothing_of_agents_that_are_not_there(
    tmp_path: Path, served_council: tuple[str, Path], fake_mcp: str,
) -> None:
    on_path = [name for name in _binaries("cursor") + _binaries("grok-build") if shutil.which(name)]
    if on_path:
        pytest.skip(f"{on_path} is on this machine's PATH, so an install without Cursor and Grok cannot be staged")
    _, out = _install(tmp_path, served_council, fake_mcp)

    assert _OTHER_AGENTS not in out, out
    assert _AGENTS in out, "control: the agents were listed, so the silence is about these two"


def test_a_grok_whose_import_is_already_off_is_not_told_again(
    tmp_path: Path, served_council: tuple[str, Path], fake_mcp: str,
) -> None:
    grok = tmp_path / "home" / ".grok"
    grok.mkdir(parents=True)
    (grok / "config.toml").write_text("[compat.claude]\nhooks = false\n", encoding="utf-8")

    _, out = _install(tmp_path, served_council, fake_mcp, (".cursor",))

    said = _from(out, _OTHER_AGENTS)
    assert "Cursor:" in said, "control: with Cursor there the section is still printed"
    assert "Grok Build" not in said, said
