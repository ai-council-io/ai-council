"""The installer puts the hook program (council-hooks/, HK-2) for THIS machine in place.

The archive carries a build per platform and the table they were built from
(`ai-council-builds/platforms.txt`); of the lines whose `uname -s` and `uname -m` globs match, in the
table's order, the installer installs the first build that answers `version` — the glibc build, else
the static musl one (HK-D8) — as `ai-council-bin/council-hooks`, and leaves the other builds behind.
Until a hook runs on the program (HK-2 plan, step 4) a machine it cannot serve is told in words
and the bash hooks install as before — every case below must still end in a working install.

`uname` is a stand-in on PATH, so the platform is the test's choice, not this machine's.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

from tests.council_hooks_program import PLATFORM_TABLE as TABLE
from tests.council_hooks_program import program, stage_builds
from tests.unit.test_hooks import test_install_hooks as _installer_tests
from tests.unit.test_hooks.test_install_hooks import INSTALLER, ROOT, _machine_env

#: The installer tests' own stand-ins for Council and MCP, found by pytest under these names.
fake_mcp = _installer_tests.fake_mcp
served_council = _installer_tests.served_council

_FAKE_UNAME = """#!/bin/sh
case "$1" in
  -m) echo "$FAKE_MACHINE" ;;
  *) echo "$FAKE_SYSNAME" ;;
esac
"""


def _executable(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


#: A build whose ELF loader is not on the machine, as the glibc build is on Alpine: the shell says 126/127.
NO_LOADER = "#!/nonexistent/ld-linux-x86-64.so.2\n"
BROKEN = "#!/bin/sh\necho broken >&2\nexit 3\n"


def _builds(root: Path, linux_build: str | None = "real", musl_build: str | None = "stand-in") -> Path:
    """`ai-council-builds/` as the recipe lays it out; the Linux x86_64 build is the real program
    unless a test gives it a script of its own (or none), the musl build of that machine a stand-in
    unless a test asks for the real program (or a script, or none), the others are stand-ins."""
    overrides = {"linux-x86_64": program() if linux_build == "real" else linux_build}
    if musl_build != "stand-in":
        overrides["linux-x86_64-musl"] = program() if musl_build == "real" else musl_build
    return stage_builds(root, overrides)


def _archive(out: Path, builds_root: Path | None) -> None:
    command = [
        "tar", "czf", str(out), "--exclude=__pycache__", "--exclude=*.pyc",
        "-C", str(ROOT / "scripts" / "hooks"), "ai-council-conventions",
        "-C", str(ROOT / "scripts"), "install-hooks.sh",
    ]
    if builds_root is not None:
        command += ["-C", str(builds_root), "ai-council-builds"]
    subprocess.run(command, check=True, capture_output=True)


#: `claude --version` as Claude Code answers it; the stand-in answers every other command with 0.
_FAKE_CLAUDE = """#!/bin/sh
[ "$1" = --version ] && echo "{version} (Claude Code)"
exit 0
"""
#: `claude_version` meaning: leave the machine's own `claude` on PATH, whatever it is.
MACHINE_CLAUDE = "machine"


#: What the loader itself runs on a machine with no bash (Alpine: busybox ash and its applets).
_LOADER_TOOLS = ("sh", "curl", "tar", "gzip", "mktemp", "rm", "dirname", "basename", "awk", "cat")


def _tools_dir(tools: Path) -> str:
    """A PATH of `_LOADER_TOOLS` alone, linked from this machine: a loader that needs bash fails."""
    tools.mkdir(parents=True, exist_ok=True)
    for name in _LOADER_TOOLS:
        found = shutil.which(name)
        assert found, f"this machine has no {name} to build the test's PATH from"
        (tools / name).symlink_to(found)
    return str(tools)


def _path_without_claude(path: str) -> str:
    """PATH without the directories that hold a `claude`: a machine where Claude Code is not on PATH."""
    return os.pathsep.join(d for d in path.split(os.pathsep) if d and not (Path(d) / "claude").exists())


def _install(
    tmp_path: Path, base_url: str, mcp_url: str, sysname: str, machine: str,
    claude_version: str | None = MACHINE_CLAUDE, *, refused: bool = False,
    shell: tuple[str, ...] = ("bash",), tools_only: bool = False,
) -> tuple[subprocess.CompletedProcess[str], Path]:
    """`claude_version`: a version for a stand-in `claude` first on PATH, None for none on PATH.
    `refused`: the install is expected to refuse (exit 1), not to succeed. `shell`: what runs the
    loader. `tools_only`: PATH holds only the stand-ins and `_LOADER_TOOLS` — no bash anywhere."""
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    (home / ".claude").mkdir(exist_ok=True)
    bindir = tmp_path / "bin"
    _executable(bindir / "uname", _FAKE_UNAME)
    path = _tools_dir(tmp_path / "tools") if tools_only else os.environ["PATH"]
    if claude_version is None:
        path = _path_without_claude(path)
    elif claude_version != MACHINE_CLAUDE:
        _executable(bindir / "claude", _FAKE_CLAUDE.format(version=claude_version))
    alone = tmp_path / "alone"
    alone.mkdir(exist_ok=True)
    installer = alone / "install-hooks.sh"
    installer.write_text(INSTALLER.read_text(encoding="utf-8"), encoding="utf-8")
    env = {
        **_machine_env(), "HOME": str(home), "AI_COUNCIL_URL": base_url, "AI_COUNCIL_MCP_URL": mcp_url,
        "PATH": f"{bindir}:{path}", "FAKE_SYSNAME": sysname, "FAKE_MACHINE": machine,
    }
    env.pop("AI_COUNCIL_API_TOKEN", None)
    result = subprocess.run(
        [shutil.which(shell[0]) or shell[0], *shell[1:], str(installer)],
        capture_output=True, text=True, check=False, cwd=str(alone), env=env,
    )
    expected = 1 if refused else 0
    assert result.returncode == expected, f"the install exited {result.returncode}:\n{result.stdout}\n{result.stderr}"
    return result, home / ".claude" / "hooks"


def _state(hooks: Path) -> dict[str, object]:
    return json.loads((hooks / ".ai-council-hooks-state.json").read_text(encoding="utf-8"))


def test_the_build_for_this_machine_is_installed_and_the_others_left_behind(
    tmp_path: Path, served_council: tuple[str, Path], fake_mcp: str,
) -> None:
    base_url, agent_dir = served_council
    _archive(agent_dir / "ai-council-hooks.tar.gz", _builds(tmp_path / "recipe"))
    result, hooks = _install(tmp_path, base_url, fake_mcp, "Linux", "amd64")
    installed = hooks / "ai-council-bin" / "council-hooks"
    assert installed.is_file() and os.access(installed, os.X_OK)
    answer = subprocess.run(
        [str(installed), "version"], capture_output=True, text=True, check=True,
        env={**os.environ, "HOME": str(hooks.parent.parent)},
    )
    assert answer.stdout.startswith("council-hooks ")
    assert "[ok] Hook program: council-hooks " in result.stdout
    assert not (hooks / "ai-council-builds").exists(), "the other platforms' builds stayed on disk"
    assert _state(hooks)["program"] == "linux-x86_64"
    assert not list((hooks / "ai-council-bin").glob(".*.new.*")), "a staged copy was left behind"


@pytest.mark.parametrize("shell", [("dash",), ("busybox", "sh")], ids=lambda s: s[0])
def test_the_loader_installs_with_a_posix_sh_and_no_bash_on_the_machine(
    tmp_path: Path, served_council: tuple[str, Path], fake_mcp: str, shell: tuple[str, ...],
) -> None:
    """HK-D8 serves Alpine, which has busybox ash and no bash; the page's command runs `sh`."""
    base_url, agent_dir = served_council
    _archive(agent_dir / "ai-council-hooks.tar.gz", _builds(tmp_path / "recipe"))
    result, hooks = _install(
        tmp_path, base_url, fake_mcp, "Linux", "amd64", "2.1.332", shell=shell, tools_only=True,
    )
    assert "[ok] Hook program: council-hooks " in result.stdout, result.stdout + result.stderr
    assert _state(hooks)["program"] == "linux-x86_64"
    assert _program_registrations(hooks), "Claude Code got no hook on the program"


@pytest.mark.parametrize(
    ("sysname", "machine", "names"),
    [("FreeBSD", "amd64", "FreeBSD amd64"), ("Linux", "armv7l", "Linux armv7l")],
)
def test_a_platform_without_a_build_is_refused_and_nothing_is_written(
    tmp_path: Path, served_council: tuple[str, Path], fake_mcp: str, sysname: str, machine: str, names: str,
) -> None:
    """HK-D8, HK-3.5: every hook runs on the program, so there is no partial install."""
    base_url, agent_dir = served_council
    _archive(agent_dir / "ai-council-hooks.tar.gz", _builds(tmp_path / "recipe"))
    result, hooks = _install(tmp_path, base_url, fake_mcp, sysname, machine, refused=True)
    assert f"there is no build for this platform ({names})" in result.stderr
    assert ("Builds exist for: linux-x86_64 linux-aarch64 linux-x86_64-musl linux-aarch64-musl "
            "macos-universal windows-x86_64.") in result.stderr
    assert "Nothing was installed or changed" in result.stderr, result.stderr
    assert not hooks.exists() or not any(hooks.iterdir()), sorted(hooks.iterdir())
    assert not (hooks.parent / "settings.json").exists(), "a refused install registered hooks"


def test_an_install_records_what_it_left_and_tells_council_or_says_why_not(
    tmp_path: Path, served_council: tuple[str, Path], fake_mcp: str,
) -> None:
    """HK-D11: the agents the install names are recorded for Council, and `council-hooks report-machine` runs;
    this install has no key, so the line says that, and the install still succeeds."""
    base_url, agent_dir = served_council
    _archive(agent_dir / "ai-council-hooks.tar.gz", _builds(tmp_path / "recipe"))
    result, hooks = _install(tmp_path, base_url, fake_mcp, "Linux", "amd64")
    report = json.loads((hooks / ".ai-council-install-report.json").read_text(encoding="utf-8"))
    claude = [agent for agent in report["agents"] if agent["id"] == "claude-code"]
    assert len(claude) == 1 and "hooks" in claude[0]["installed"], report
    assert "[warn] Council was not told about this computer: no API key" in result.stderr, result.stderr


def test_an_archive_without_builds_is_told(
    tmp_path: Path, served_council: tuple[str, Path], fake_mcp: str,
) -> None:
    base_url, agent_dir = served_council
    _archive(agent_dir / "ai-council-hooks.tar.gz", None)
    result, hooks = _install(tmp_path, base_url, fake_mcp, "Linux", "x86_64", refused=True)
    assert "carries no build of it" in result.stderr
    assert not (hooks / "ai-council-conventions").exists(), "a refused install placed the hooks"


def test_where_the_glibc_build_cannot_start_the_musl_build_is_installed(
    tmp_path: Path, served_council: tuple[str, Path], fake_mcp: str,
) -> None:
    """Alpine, or NixOS without nix-ld: the glibc build's ELF loader is missing (126/127), so the
    static musl build of the same machine is the one installed — and the install says why."""
    base_url, agent_dir = served_council
    builds = _builds(tmp_path / "recipe", linux_build=NO_LOADER, musl_build="real")
    _archive(agent_dir / "ai-council-hooks.tar.gz", builds)
    result, hooks = _install(tmp_path, base_url, fake_mcp, "Linux", "x86_64")
    installed = hooks / "ai-council-bin" / "council-hooks"
    answer = subprocess.run(
        [str(installed), "version"], capture_output=True, text=True, check=True,
        env={**os.environ, "HOME": str(hooks.parent.parent)},
    )
    assert answer.stdout.startswith("council-hooks "), answer.stdout
    assert _state(hooks)["program"] == "linux-x86_64-musl"
    assert re.search(r"the linux-x86_64 build does not start here \(exit 12[67]\)", result.stdout), result.stdout
    assert "[ok] Hook program: council-hooks " in result.stdout
    assert not list((hooks / "ai-council-bin").glob(".*.new.*")), "a staged copy was left behind"


@pytest.mark.parametrize(
    ("build", "said"),
    [(NO_LOADER, r"does not start here \(exit 12[67]\)"), (BROKEN, r"failed to answer 'version' \(exit 3\): broken")],
)
def test_a_machine_where_no_build_answers_is_told_why_for_each(
    tmp_path: Path, served_council: tuple[str, Path], fake_mcp: str, build: str, said: str,
) -> None:
    base_url, agent_dir = served_council
    _archive(agent_dir / "ai-council-hooks.tar.gz", _builds(tmp_path / "recipe", linux_build=build, musl_build=build))
    result, hooks = _install(tmp_path, base_url, fake_mcp, "Linux", "x86_64", refused=True)
    for platform in ("linux-x86_64", "linux-x86_64-musl"):
        assert re.search(rf"the {platform} build {said}", result.stderr), (platform, result.stderr)
    assert not (hooks / "ai-council-bin").exists(), "a build that does not run was left installed"
    assert not (hooks / "ai-council-conventions").exists(), "a refused install placed the hooks"


def test_a_refused_install_leaves_the_earlier_one_as_it_was(
    tmp_path: Path, served_council: tuple[str, Path], fake_mcp: str,
) -> None:
    base_url, agent_dir = served_council
    _archive(agent_dir / "ai-council-hooks.tar.gz", _builds(tmp_path / "recipe"))
    _first, hooks = _install(tmp_path, base_url, fake_mcp, "Linux", "x86_64")
    program = hooks / "ai-council-bin" / "council-hooks"
    assert program.is_file(), "precondition: the first install placed it"
    before = {path: path.read_bytes() for path in (program, hooks / ".ai-council-hooks-state.json",
                                                   hooks.parent / "settings.json")}
    _archive(agent_dir / "ai-council-hooks.tar.gz", None)
    result, hooks = _install(tmp_path, base_url, fake_mcp, "Linux", "x86_64", refused=True)
    assert {path: path.read_bytes() for path in before} == before, "a refused install changed the earlier one"


def test_a_build_that_cannot_be_placed_is_refused_and_the_earlier_one_stays(
    tmp_path: Path, served_council: tuple[str, Path], fake_mcp: str,
) -> None:
    """The build answered where it was staged and cannot be put where it would live: it is tried under
    a temporary name beside the program it would replace, so the earlier program stays. (A home
    mounted noexec takes the same road one step later, at `version`; no mount is made here.)"""
    base_url, agent_dir = served_council
    _archive(agent_dir / "ai-council-hooks.tar.gz", _builds(tmp_path / "recipe"))
    _first, hooks = _install(tmp_path, base_url, fake_mcp, "Linux", "x86_64")
    program = hooks / "ai-council-bin" / "council-hooks"
    earlier = program.read_bytes()
    bindir = program.parent
    bindir.chmod(0o555)
    try:
        result, hooks = _install(tmp_path, base_url, fake_mcp, "Linux", "x86_64", refused=True)
    finally:
        bindir.chmod(0o755)
    assert "could not be put in" in result.stderr and "Nothing was installed or changed" in result.stderr
    assert program.read_bytes() == earlier
    assert not list(bindir.glob(".*.new.*")), "a staged copy was left behind"


def _bash_platforms_of() -> str:
    """The installer's own two functions, read out of it, not restated."""
    text = INSTALLER.read_text(encoding="utf-8")
    names = ("_matches_any", "platforms_of")
    bodies = [re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", text, re.M | re.S) for name in names]
    assert all(bodies), "the installer lost _matches_any or platforms_of"
    return "".join(body.group(0) for body in bodies if body)


#: (uname -s, uname -m, the platforms tried there, in order, space-separated).
PLATFORM_CASES = [
    ("Linux", "x86_64", "linux-x86_64 linux-x86_64-musl"),
    ("Linux", "amd64", "linux-x86_64 linux-x86_64-musl"),
    ("Linux", "aarch64", "linux-aarch64 linux-aarch64-musl"),
    ("Linux", "arm64", "linux-aarch64 linux-aarch64-musl"),
    ("Darwin", "arm64", "macos-universal"),
    ("Darwin", "x86_64", "macos-universal"),
    ("MINGW64_NT-10.0-20348", "x86_64", "windows-x86_64"),
    ("MSYS_NT-10.0-20348", "x86_64", "windows-x86_64"),
    # `install-hooks.ps1` asks the table with what Windows calls itself ($env:OS); an ARM machine
    # runs the x86_64 build under emulation, and a build that does not answer is refused in words.
    ("Windows_NT", "amd64", "windows-x86_64"),
    ("Windows_NT", "arm64", "windows-x86_64"),
    ("MINGW64_NT-10.0-26100", "aarch64", "windows-x86_64"),
    ("Linux", "armv7l", ""),
    ("FreeBSD", "amd64", ""),
]


#: The shells the loader must run under: bash (macOS's /bin/sh too), dash (Debian, Ubuntu), busybox
#: ash (Alpine — HK-D8). Each is this machine's own.
SHELLS = [("bash",), ("dash",), ("busybox", "sh")]


@pytest.mark.parametrize("shell", SHELLS, ids=lambda s: s[0])
@pytest.mark.parametrize(("sysname", "machine", "expected"), PLATFORM_CASES)
def test_the_table_picks_the_platform(
    tmp_path: Path, sysname: str, machine: str, expected: str, shell: tuple[str, ...],
) -> None:
    """Run in a directory full of files, where an unguarded `*` would expand to their names."""
    for name in ("x86_64", "Darwin", "a-file"):
        (tmp_path / name).write_text("")
    script = _bash_platforms_of() + 'platforms_of "$1" "$2" "$3" || true\n'
    answer = subprocess.run(
        [*shell, "-c", script, "probe", str(TABLE), sysname, machine],
        capture_output=True, text=True, check=True, cwd=str(tmp_path),
    )
    assert " ".join(answer.stdout.split()) == expected


def _program_registrations(hooks: Path) -> list[dict[str, object]]:
    settings = json.loads((hooks.parent / "settings.json").read_text(encoding="utf-8"))
    return [h for groups in settings["hooks"].values() for g in groups for h in g["hooks"]
            if str(h["command"]).endswith("/ai-council-bin/council-hooks")]


def test_claude_code_older_than_the_minimum_gets_no_hook_on_the_program_and_is_told(
    tmp_path: Path, served_council: tuple[str, Path], fake_mcp: str,
) -> None:
    """HK-D7: Claude Code before 2.1.139 does not run a registration without a shell. The hooks on the
    program are left out and named, the level is refused in words — what to do included — and the
    bash hooks install, as on a machine the program cannot serve."""
    base_url, agent_dir = served_council
    _archive(agent_dir / "ai-council-hooks.tar.gz", _builds(tmp_path / "recipe"))
    result, hooks = _install(tmp_path, base_url, fake_mcp, "Linux", "x86_64", claude_version="2.1.100")
    assert "Claude Code 2.1.100 is older than 2.1.139" in result.stdout + result.stderr, result.stderr
    assert "claude update" in result.stdout + result.stderr
    assert _program_registrations(hooks) == [], "a hook on the program was registered for an old client"
    assert (hooks / "ai-council-conventions" / "context.sh").is_file(), "control: the hooks installed"
    refused = (hooks / ".ai-council-install-refused").read_text(encoding="utf-8")
    assert "older than 2.1.139" in refused, refused


@pytest.mark.parametrize("version", ["2.1.139", "2.2.0", "3.0.1"])
def test_claude_code_at_or_past_the_minimum_gets_its_hooks_without_a_shell(
    tmp_path: Path, served_council: tuple[str, Path], fake_mcp: str, version: str,
) -> None:
    base_url, agent_dir = served_council
    _archive(agent_dir / "ai-council-hooks.tar.gz", _builds(tmp_path / "recipe"))
    result, hooks = _install(tmp_path, base_url, fake_mcp, "Linux", "x86_64", claude_version=version)
    registered = _program_registrations(hooks)
    assert registered, f"no hook on the program for Claude Code {version}:\n{result.stdout}"
    assert all(h.get("args") for h in registered), registered
    assert "older than 2.1.139" not in result.stdout + result.stderr


def test_claude_code_not_on_path_is_registered_and_the_version_named_unchecked(
    tmp_path: Path, served_council: tuple[str, Path], fake_mcp: str,
) -> None:
    """HK-D10: only finding no agent at all refuses. Claude Code found by its folder alone gets its
    hooks, and the install says the version could not be checked."""
    base_url, agent_dir = served_council
    _archive(agent_dir / "ai-council-hooks.tar.gz", _builds(tmp_path / "recipe"))
    result, hooks = _install(tmp_path, base_url, fake_mcp, "Linux", "x86_64", claude_version=None)
    assert _program_registrations(hooks), result.stdout
    assert "the Claude Code version was not checked" in result.stdout + result.stderr, result.stderr
