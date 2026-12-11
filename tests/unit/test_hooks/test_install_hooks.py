"""``install-hooks.sh`` must install what it prints it installed.

Every failure this file guards has the same shape: the installer reports
``[ok] …`` and the artefact is not usable. ``ln -sfn`` creates a dangling link
without a word; it also happily nests a new link INSIDE a directory that is
already sitting at the destination. Both leave a green install and a broken
setup, and neither is visible in the script's output — only in the end state,
read through the link.

So these tests drive the real script in link mode against a throwaway ``$HOME``
and a copied checkout, then read through what it created. Asserting on the
script's source text instead would pass just as happily for a section that
never runs.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.council_hooks_program import for_this_machine, link_checkout, program, stage_builds

ROOT = Path(__file__).resolve().parents[3]
INSTALLER = ROOT / "scripts" / "install-hooks.sh"
HOOKS_PKG = ROOT / "scripts" / "hooks" / "ai-council-conventions"


#: The variables that point an installer at a Council: the address, the MCP address and the key.
COUNCIL_VARIABLES = frozenset({"AI_COUNCIL_URL", "AI_COUNCIL_MCP_URL", "AI_COUNCIL_API_TOKEN"})


def _machine_env() -> dict[str, str]:
    """This process's environment minus what would point an install at the REAL machine.

    A throwaway HOME is not enough on its own: an agent that reads its own variable keeps its
    settings there, not under HOME — Claude Code under CLAUDE_CONFIG_DIR (measured on 2.1.280),
    Codex under CODEX_HOME — so an installer run here would write into the developer's own
    configuration. Every variable a place in the agent registry resolves through is dropped, read
    off the registry, so an agent added there is covered without this list.

    Council's own address and key go too: the developer's session carries them (``env`` of their
    ``~/.claude/settings.json``), and an installer started with them reports the computer to that
    Council under that key and writes the key into the throwaway HOME. A test that wants an address
    or a key passes it.
    """
    agents = (ROOT / "council-hooks" / "agents.json").read_text(encoding="utf-8")
    variables = set(re.findall(r"\$\{([A-Z_][A-Z0-9_]*)", agents)) | COUNCIL_VARIABLES
    return {k: v for k, v in os.environ.items() if k not in variables}


def test_bash_syntax_clean() -> None:
    """``bash -n`` — the closest drop-in for shellcheck when it is absent."""
    result = subprocess.run(
        ["bash", "-n", str(INSTALLER)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


@pytest.fixture(scope="module")
def installed(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path]:
    """Run the installer once in link mode; return (checkout, fake home).

    A stale hand-installed skill DIRECTORY is planted first, because that is the
    real starting condition on any machine that had the skill before the repo
    owned it — and it is the case a bare ``ln -sfn`` gets wrong.
    """
    tmp_path = tmp_path_factory.mktemp("install-hooks")
    checkout, cargo_bin = link_checkout(tmp_path)
    home = tmp_path / "home"
    stale = home / ".claude" / "skills" / "ai-council"
    stale.mkdir(parents=True)
    (stale / "SKILL.md").write_text("stale hand-installed copy\n", encoding="utf-8")
    # A command an earlier package shipped and this one does not: its link dangles. Beside it a
    # person's own link to nothing of ours, dangling too, which the installer must leave alone.
    commands = checkout / ".claude" / "commands"
    commands.mkdir(parents=True)
    (commands / "retired.md").symlink_to("../../scripts/hooks/ai-council-conventions/commands/retired.md")
    (commands / "foreign.md").symlink_to("../../nowhere/foreign.md")
    # The same retired command at user scope, where an earlier download-mode install put it.
    user_commands = home / ".claude" / "commands"
    user_commands.mkdir(parents=True)
    (user_commands / "retired.md").symlink_to(
        home / ".claude" / "hooks" / "ai-council-conventions" / "commands" / "retired.md",
    )
    # The telemetry package an earlier link-mode install linked; HK-3.1 moved its hook into the
    # program, and the checkout holds no such directory any more.
    (home / ".claude" / "hooks").mkdir(parents=True)
    retired = home / ".claude" / "hooks" / "ai-council-telemetry"
    retired.symlink_to(checkout / "scripts" / "hooks" / "ai-council-telemetry")

    result = subprocess.run(
        ["bash", str(checkout / "scripts" / "install-hooks.sh")],
        capture_output=True,
        text=True,
        check=False,
        cwd=str(checkout),
        env={**_machine_env(), "HOME": str(home), "PATH": f"{cargo_bin}:{os.environ.get('PATH', '')}"},
    )
    assert result.returncode == 0, f"installer failed:\n{result.stdout}\n{result.stderr}"
    return checkout, home


def test_hook_packages_are_linked(installed: tuple[Path, Path]) -> None:
    checkout, home = installed
    link = home / ".claude" / "hooks" / "ai-council-conventions"
    assert link.is_symlink(), "ai-council-conventions was not linked into ~/.claude/hooks"
    assert link.resolve() == checkout / "scripts" / "hooks" / "ai-council-conventions"


def test_the_retired_telemetry_package_s_link_is_taken_out(installed: tuple[Path, Path]) -> None:
    """A link to a package the checkout no longer has would dangle beside the live one."""
    _, home = installed
    assert not (home / ".claude" / "hooks" / "ai-council-telemetry").is_symlink()


def test_slash_commands_resolve(installed: tuple[Path, Path]) -> None:
    """Link mode writes RELATIVE symlinks, and the depth has to be exact.

    It was wrong by one level for as long as the section existed: from
    ``<repo>/.claude/commands`` the target read ``../../../scripts/…``, which
    lands in the repo's PARENT. Every project-scoped slash command dangled while
    the installer reported success for each one.
    """
    checkout, _ = installed
    packaged = sorted((HOOKS_PKG / "commands").glob("*.md"))
    assert packaged, "the hooks package ships no slash commands — nothing to verify"
    for command in packaged:
        link = checkout / ".claude" / "commands" / command.name
        assert link.is_symlink(), f"{command.name} was not linked at all"
        assert link.exists(), (
            f"{command.name} is a DANGLING symlink -> {os.readlink(link)}; the slash "
            "command does not work even though the installer reported success"
        )
        assert link.read_text(encoding="utf-8") == command.read_text(encoding="utf-8")


def test_a_command_the_package_no_longer_ships_loses_its_link(installed: tuple[Path, Path]) -> None:
    """A removed command must not stay behind as a dangling link — and only OUR links are pruned.

    The package directory is replaced whole on update; the links to its commands are not. Without
    the prune, `/curate-knowledge` outlived its tool (KC-2.21) as a link to nothing on every
    machine that had installed it.
    """
    checkout, home = installed
    commands = checkout / ".claude" / "commands"
    assert not (commands / "retired.md").is_symlink(), (
        "the link to a command the package no longer ships was left behind, dangling"
    )
    assert (commands / "foreign.md").is_symlink(), (
        "a link that never pointed into the package was removed — the prune reached past its own"
    )
    assert not (home / ".claude" / "commands" / "retired.md").is_symlink(), (
        "the user-scope link an earlier download-mode install left was not pruned"
    )


def test_skills_replace_a_stale_directory_at_user_scope(installed: tuple[Path, Path]) -> None:
    """User scope in both modes: a skill teaches the toolset, not this checkout."""
    checkout, home = installed
    packaged = sorted(p for p in (HOOKS_PKG / "skills").iterdir() if p.is_dir())
    assert packaged, "the hooks package ships no skills — nothing to verify"
    for skill in packaged:
        link = home / ".claude" / "skills" / skill.name
        assert link.is_symlink(), (
            f"{link} is not a symlink — the stale directory survived, so the repo "
            "copy never took over and the hand-maintained one stays in charge"
        )
        assert link.resolve() == checkout / "scripts" / "hooks" / "ai-council-conventions" / "skills" / skill.name
        assert (link / "SKILL.md").is_file()


@pytest.fixture(scope="module")
def fake_mcp() -> Iterator[str]:
    """A stand-in mcp-server, so the installer's bridge probe has a deterministic answer.

    Without it this file would assert one thing on a developer's box (local stack up, probe
    succeeds, stdio registered) and the opposite in CI (nothing listening, HTTP fallback) —
    a test whose verdict is decided by the environment tests nothing.
    """
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802 — BaseHTTPRequestHandler's contract
            length = int(self.headers.get("content-length") or 0)
            self.rfile.read(length)
            body = json.dumps(
                {"jsonrpc": "2.0", "id": 0, "result": {"protocolVersion": "2025-11-25"}},
            ).encode()
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002, N802 — matches BaseHTTPRequestHandler
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}/mcp"
    server.shutdown()


def _install_against(
    tmp_path: Path,
    mcp_url: str,
    cwd: Path | None = None,
    *,
    program: bool = True,
    **extra_env: str,
) -> tuple[Path, subprocess.CompletedProcess[str]]:
    """Run the real installer in link mode into a throwaway HOME; return (home, result).

    `cwd` is where the installer is started — the checkout by default. Self-update starts it in
    the session's directory, which is what the `.mcp.json` walk is measured from. The checkout gets
    this tree's hook program through a stand-in `cargo` (`link_checkout`); `program=False` leaves
    the copy without a crate, as a checkout the program cannot be built from — an install the
    installer refuses (HK-D8), so the run is expected to exit 1.
    """
    checkout, cargo_bin = link_checkout(tmp_path)
    if not program:
        shutil.rmtree(checkout / "council-hooks")
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    env = {**_machine_env(), "HOME": str(home), "AI_COUNCIL_MCP_URL": mcp_url, **extra_env}
    if program:
        env["PATH"] = f"{cargo_bin}:{env.get('PATH', '')}"
    result = subprocess.run(
        ["bash", str(checkout / "scripts" / "install-hooks.sh")],
        capture_output=True,
        text=True,
        check=False,
        cwd=str(cwd or checkout),
        env=env,
    )
    expected = 0 if program else 1
    assert result.returncode == expected, f"installer exited {result.returncode}:\n{result.stdout}\n{result.stderr}"
    return home, result


def _registered(home: Path) -> dict:
    return json.loads((home / ".claude.json").read_text(encoding="utf-8"))["mcpServers"][
        "ai-council"
    ]


def test_the_default_registration_reaches_the_server_through_the_bridge(
    tmp_path: Path,
    fake_mcp: str,
) -> None:
    """AF-347: identity travels by process descent, so the client must SPAWN our code.

    An ``http`` registration is talked to by Claude Code itself, and Claude Code cannot say
    which session is calling: header templates are resolved before the client mints its id,
    so the value is empty for every interactive run (measured). A stdio server is a child of
    the client, and a child can be told. That is the entire reason this is not a URL.
    """
    home, result = _install_against(tmp_path, fake_mcp)
    server = _registered(home)

    assert server["type"] == "stdio", server
    bridge = Path(server["command"])
    assert bridge == home / ".claude" / "hooks" / "ai-council-bin" / "council-hooks", server
    assert server["args"] == ["mcp-bridge"], "the bridge is the hook program's service, not a hook"
    assert os.access(bridge, os.X_OK), f"the registration names a program that is not installed: {bridge}"
    assert server["env"]["AI_COUNCIL_MCP_URL"] == fake_mcp
    assert server["env"]["AI_COUNCIL_MCP_TOKEN"].startswith("Bearer ")
    assert "via the session bridge" in result.stdout
    _assert_the_cli_path_ran(result)


def test_without_the_program_nothing_is_registered_and_it_says_why(tmp_path: Path, fake_mcp: str) -> None:
    """The bridge and every hook ARE the hook program (HK-3.4, HK-3.5): where it cannot be installed
    the install is refused in words (HK-D8), and no second implementation stands in for it."""
    home, result = _install_against(tmp_path, fake_mcp, program=False)

    assert "cargo could not build" in result.stderr and "Nothing was installed" in result.stderr, result.stderr
    assert not (home / ".claude.json").exists(), "a refused install registered an MCP server"
    assert not (home / ".claude" / "settings.json").exists(), "a refused install registered hooks"


def test_a_bridge_that_cannot_run_falls_back_and_says_what_was_lost(tmp_path: Path) -> None:
    """The probe protects the install; nothing protects the six weeks after it.

    So when the probe fails the installer must not leave a registration that cannot work —
    it registers the HTTP form, which works and loses attribution, and it has to SAY that
    rather than print a green line. A silent downgrade would read as a successful install.
    """
    home, result = _install_against(tmp_path, "http://127.0.0.1:9/mcp")
    server = _registered(home)

    assert server["type"] != "stdio", "a probe that failed must not leave a stdio registration"
    assert "probe failed" in result.stderr
    assert "UNATTRIBUTED" in result.stdout + result.stderr


def test_the_http_escape_hatch_is_honoured(tmp_path: Path, fake_mcp: str) -> None:
    """One command back to the state everyone was in before the bridge existed.

    A person whose bridge breaks at run time needs a way out that does not require reading
    this script, and the way out must be printed where the failure is seen — the bridge
    repeats it in its own error text.
    """
    home, result = _install_against(tmp_path, fake_mcp, AI_COUNCIL_MCP_TRANSPORT="http")
    server = _registered(home)

    assert server["type"] == "http"
    assert server["url"] == fake_mcp
    _assert_session_header_is_expandable(server["headers"])
    _assert_it_declares_a_person_s_run(server["headers"])
    _assert_the_cli_path_ran(result)


def _assert_it_declares_a_person_s_run(headers: dict) -> None:
    """A direct registration is a person's client: it says so, in the shared spelling.

    Without it MCP Live files every call of an HTTP-registered developer under "type not
    recorded", beside the jobs it is meant to be told apart from (migration 024).
    """
    from ai_council_shared.mcp_config import RUN_KIND_HEADER

    assert headers.get(RUN_KIND_HEADER) == "interactive", headers


def _assert_the_cli_path_ran(result: subprocess.CompletedProcess[str]) -> None:
    """On a machine WITH the CLI, `claude mcp add` must be what registered the server.

    The installer has two registration paths and a fallback between them, so a broken CLI
    invocation does not fail the install — the direct ~/.claude.json edit writes the same
    thing and only a [warn] line says which one ran. That is exactly how AF-347 began: the
    header was added to the path that never runs on a developer's machine, and the code read
    as correct for weeks. Measured while writing this: `-e K=V ai-council` is rejected by the
    CLI because `--env` is variadic and eats the server name, and the only visible symptom
    was that warning.
    """
    if shutil.which("claude") is None:
        pytest.skip("no `claude` CLI here — the fallback path is the legitimate one")
    assert "falling back to a direct" not in result.stderr, (
        f"`claude mcp add` failed and the fallback covered for it:\n{result.stderr}"
    )


def _assert_session_header_is_expandable(headers: dict) -> None:
    """The HTTP form still carries the header, and it still has to be spellable.

    It buys nothing for an interactive client — that is what the bridge is for — but the
    spawners that DO know their session id (the job worker, the VM agent) use this same
    shape, so the property is still load-bearing.
    """
    value = headers["X-AI-Council-Session-ID"]
    # Left unexpanded on purpose: Claude Code expands ${VAR} per spawned client,
    # so the id is resolved at client start rather than frozen at install time —
    # the difference between naming a session and naming an installation.
    #
    # NOT compared to a literal any more. This assertion used to spell out
    # `${AI_COUNCIL_MCP_SESSION_ID:-${CLAUDE_CODE_SESSION_ID:-}}` and passed for
    # five days while that header delivered `…-0d0d4b6f5b21}` to the server on
    # every spawned run and nothing at all on every interactive one: the client's
    # expander stops at the first `}` and does not nest. A test that copies the
    # string under test can only ever confirm that somebody typed it twice.
    #
    # What is checked instead is the property the expander imposes.
    # Counted on `$`, not on `${` (audit AF-172). The pair below already refuses a bare
    # `$VAR` — the value must start `${` and end `}` — so that spelling was never the
    # hole. What both missed is `${A$B}`: one `${`, correct ends, and a second expansion
    # inside the braces that this client will not nest. One `$` in the whole value is the
    # property; two of anything is the defect.
    assert value.count("$") == 1, (
        f"nested expansion does not work in this client, and {value!r} relies on it"
    )
    assert value.startswith("${") and value.endswith("}"), value
    assert headers["Authorization"].startswith("Bearer ")


def test_the_install_runs_no_python(tmp_path: Path, fake_mcp: str) -> None:
    """On the machine there is only the agent and git (HK invariant 5, HK-D16): the installer is a
    loader that runs the hook program, and nothing of the install is Python any more. Every name a
    Python interpreter answers to is put first on PATH as a stand-in that records being started and
    fails; the install must succeed and start none of them.

    Seen red on the installer before HK-4.1 step 1c, whose preflight probed `python3` and refused the
    install when the probe failed.
    """
    bindir = tmp_path / "no-python"
    bindir.mkdir()
    started = tmp_path / "python-was-started"
    for name in ("python3", "python", "py"):
        stub = bindir / name
        stub.write_text(f'#!/bin/sh\necho "{name} $*" >> {started}\nexit 1\n', encoding="utf-8")
        stub.chmod(0o755)

    home, result = _install_against(tmp_path, fake_mcp, PATH=f"{bindir}:{os.environ['PATH']}")

    assert not started.exists(), f"the install started Python: {started.read_text(encoding='utf-8')}"
    assert (home / ".claude" / "settings.json").is_file(), f"control: the install went ahead\n{result.stdout}"


# ---------------------------------------------------------------------------
# A `.mcp.json` above the session overrides the bridge this installer registers
# ---------------------------------------------------------------------------
#
# Production, 2026-09-22: a user was refused on 44 % of their knowledge writes for a month
# ("Branch unknown", two checkouts, no tree named). Their client reached Council WITHOUT the
# session bridge although the bridge was registered: a `.mcp.json` defining `ai-council` in a
# directory above the session overrode it — Claude Code looks for project-scoped servers from the
# session's directory up to `/`, home included, and `claude mcp get ai-council` keeps reporting
# the user-scope bridge meanwhile (both measured on 2.1.280, with a control). Installers before
# 2026-06-30 wrote exactly that file into whatever directory they ran in, and re-running the
# installer said nothing about a copy whose url matched. The owner's rule for removing one: it
# points at THIS Council, it is not the bridge, git does not track it — with a backup, and loud
# about everything it leaves alone.

_OLD_INSTALLER_SHAPE = {  # what `install-hooks.sh` wrote into $PWD before 2026-06-30
    "type": "http",
    "headers": {"Authorization": "Bearer ${AI_COUNCIL_API_TOKEN}"},
}


def _write_json(path: Path, payload: dict) -> bytes:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return path.read_bytes()


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.email=t@example.com", "-c", "user.name=t", *args],
        check=True, capture_output=True,
    )


def _backups(directory: Path) -> list[Path]:
    return sorted(directory.glob(".mcp.json.ai-council-backup-*"))


def test_stale_copies_above_the_session_are_cleared_and_every_other_one_is_reported(
    tmp_path: Path, fake_mcp: str,
) -> None:
    home = tmp_path / "home"
    work = home / "work"
    team = work / "team"
    project = team / "project"
    sub = project / "sub"
    session = sub / "deeper"
    session.mkdir(parents=True)

    # The old installer's own file, in home: nothing else in it -> the file goes.
    in_home = _write_json(
        home / ".mcp.json", {"mcpServers": {"ai-council": {**_OLD_INSTALLER_SHAPE, "url": fake_mcp}}},
    )
    # Same Council (a trailing slash is the same address) beside another server -> key goes.
    in_work = _write_json(work / ".mcp.json", {"mcpServers": {
        "ai-council": {**_OLD_INSTALLER_SHAPE, "url": fake_mcp + "/"},
        "playwright": {"command": "npx", "args": ["@playwright/mcp"]},
    }})
    # Same Council, but COMMITTED: the change belongs in its repository -> reported only.
    in_team = _write_json(
        team / ".mcp.json", {"mcpServers": {"ai-council": {**_OLD_INSTALLER_SHAPE, "url": fake_mcp}}},
    )
    _git(team, "init", "-q")
    _git(team, "add", ".mcp.json")
    _git(team, "commit", "-q", "-m", "mcp")
    # Uncommitted, but another Council (a developer's local stack) -> reported only.
    in_project = _write_json(project / ".mcp.json", {"mcpServers": {"ai-council": {
        **_OLD_INSTALLER_SHAPE, "url": "http://localhost:8090/mcp",
    }}})
    # The bridge itself, registered per project -> nothing to say.
    in_sub = _write_json(sub / ".mcp.json", {"mcpServers": {"ai-council": {
        "command": "/opt/hooks/ai-council-bin/council-hooks", "args": ["mcp-bridge"],
    }}})
    # No ai-council at all -> not ours to mention.
    in_session = _write_json(session / ".mcp.json", {"mcpServers": {"other": {"command": "x"}}})

    home_after, result = _install_against(tmp_path, fake_mcp, cwd=session)
    assert home_after == home
    out, err = result.stdout, result.stderr

    assert _registered(home)["type"] == "stdio", "control: the bridge registration went in first"

    assert not (home / ".mcp.json").exists(), f"the old installer's copy in home survived:\n{err}"
    [home_backup] = _backups(home)
    assert home_backup.read_bytes() == in_home, "the backup is the file as it was"

    work_after = json.loads((work / ".mcp.json").read_text(encoding="utf-8"))
    assert set(work_after["mcpServers"]) == {"playwright"}, "only OUR entry may go"
    [work_backup] = _backups(work)
    assert work_backup.read_bytes() == in_work
    for fixed in (home / ".mcp.json", work / ".mcp.json"):
        assert f"[fixed] {fixed}" in out, f"a removal nobody was told about: {fixed}\n{out}"

    assert (team / ".mcp.json").read_bytes() == in_team, "a committed file was edited"
    assert (project / ".mcp.json").read_bytes() == in_project, "another Council's entry was edited"
    assert not _backups(team) and not _backups(project)
    assert f"{team / '.mcp.json'}" in err and "git tracks it" in err, err
    assert f"{project / '.mcp.json'}" in err and "localhost:8090" in err, err

    assert (sub / ".mcp.json").read_bytes() == in_sub
    assert (session / ".mcp.json").read_bytes() == in_session
    for quiet in (sub / ".mcp.json", session / ".mcp.json"):
        assert str(quiet) not in out + err, f"{quiet} is not a shadowing copy, yet it was reported"


def test_a_stale_copy_stays_when_the_user_scope_registration_did_not_go_in(
    tmp_path: Path, fake_mcp: str,
) -> None:
    """Removing the override is right only when something takes its place.

    `~/.claude.json` as a DIRECTORY makes both registration paths fail — the CLI's and the direct
    edit's — which is the state where deleting the project-scoped copy would leave the person with
    no `ai-council` server at all.
    """
    home = tmp_path / "home"
    (home / ".claude.json").mkdir(parents=True)
    session = home / "work" / "project"
    session.mkdir(parents=True)
    stale = _write_json(
        home / ".mcp.json", {"mcpServers": {"ai-council": {**_OLD_INSTALLER_SHAPE, "url": fake_mcp}}},
    )

    _, result = _install_against(tmp_path, fake_mcp, cwd=session)

    assert "failed to register" in result.stderr, f"control: the registration must fail here\n{result.stderr}"
    assert (home / ".mcp.json").read_bytes() == stale
    assert not _backups(home)
    assert f"{home / '.mcp.json'}" in result.stderr and "did not succeed" in result.stderr


def test_a_cli_that_claims_a_registration_it_did_not_write_is_caught(
    tmp_path: Path, fake_mcp: str,
) -> None:
    """The CLI's exit code is not evidence of a registration; the user config is.

    Measured on Claude Code 2.1.280 with a control: `claude mcp add --scope user` against a user
    config it cannot write prints "Added stdio MCP server … File modified: …/.claude.json", exits
    0, and writes nothing — `claude mcp get` then reports no such server. The installer printed
    `[ok] … registered` on that exit code, and the cleanup above would have removed the one
    registration left on the machine to make room for one that never landed.

    The stand-in CLI reproduces exactly that answer, and the user config stays writable, so the
    direct edit CAN take over — which is what has to happen, and what a check trusting the exit
    code never gets to.
    """
    bindir = tmp_path / "bin"
    bindir.mkdir()
    lying_cli = bindir / "claude"
    lying_cli.write_text(
        "#!/bin/bash\n"
        "# Claude Code 2.1.280 with an unwritable user config: says it wrote, writes nothing.\n"
        'if [ "$1 $2" = "mcp add" ]; then\n'
        '  echo "Added stdio MCP server ai-council to user config"\n'
        '  echo "File modified: $HOME/.claude.json"\n'
        "fi\n"
        "exit 0\n",
    )
    lying_cli.chmod(0o755)
    home = tmp_path / "home"
    session = home / "project"
    session.mkdir(parents=True)
    _write_json(
        home / ".mcp.json", {"mcpServers": {"ai-council": {**_OLD_INSTALLER_SHAPE, "url": fake_mcp}}},
    )

    _, result = _install_against(
        tmp_path, fake_mcp, cwd=session, PATH=f"{bindir}:{os.environ['PATH']}",
    )

    assert "reported success, but" in result.stderr, result.stderr
    server = _registered(home)
    assert server["type"] == "stdio", "the direct edit must have written the bridge registration"
    assert "via the session bridge" in result.stdout
    assert not (home / ".mcp.json").exists(), (
        "control: with the registration really in place, the stale copy is removed as usual"
    )


def test_both_http_registration_paths_declare_a_person_s_run(tmp_path: Path, fake_mcp: str) -> None:
    """The direct-edit HTTP branch writes the same headers the CLI branch hands `claude mcp add`.

    That branch runs only where the CLI cannot register — never on a developer's machine — and a
    header living in one of the two paths only is how AF-347 began. A CLI that answers "added"
    and writes nothing forces it here.
    """
    bindir = tmp_path / "bin"
    bindir.mkdir()
    lying_cli = bindir / "claude"
    lying_cli.write_text(
        "#!/bin/bash\n"
        'if [ "$1 $2" = "mcp add" ]; then echo "Added HTTP MCP server ai-council"; fi\n'
        "exit 0\n",
    )
    lying_cli.chmod(0o755)

    home, result = _install_against(
        tmp_path, fake_mcp, AI_COUNCIL_MCP_TRANSPORT="http", PATH=f"{bindir}:{os.environ['PATH']}",
    )

    assert "reported success, but" in result.stderr, "control: the direct edit must be what wrote it"
    server = _registered(home)
    assert server["type"] == "http"
    _assert_session_header_is_expandable(server["headers"])
    _assert_it_declares_a_person_s_run(server["headers"])


# ---------------------------------------------------------------------------
# Download mode: what survives an update, and how the person learns of it
# ---------------------------------------------------------------------------
#
# Download mode is what every remote install runs, and until 2026-09-14 no test drove it.
# It replaces the hook packages wholesale, so two things have to survive on EVIDENCE:
# config keys the user changed (judged against the packaged defaults the previous install
# shipped, not against a hand-written list) and files the user edited (copied aside and
# named in a notice the next prompt prints). Both are asserted here by installing twice
# from a served tarball, with the user's edits and an upstream change in between.


def _hooks_tarball(scripts_dir: Path, out: Path) -> None:
    """The archive `stage-agent-files.sh` / `ui/Dockerfile` publish, same layout — with the hook
    program built from this tree as this machine's build, since a hook runs on it."""
    with tempfile.TemporaryDirectory() as scratch:
        staged = stage_builds(Path(scratch), for_this_machine(program()))
        subprocess.run(
            ["tar", "czf", str(out), "--exclude=__pycache__", "--exclude=*.pyc",
             "-C", str(scripts_dir / "hooks"), "ai-council-conventions",
             "-C", str(scripts_dir), "install-hooks.sh",
             "-C", str(staged), "ai-council-builds"],
            check=True, capture_output=True,
        )


def _hook_command(home: Path, event: str, hook: str) -> list[str]:
    """The command the install registered for `hook` at `event`, as Claude Code will run it: a hook on
    the program as `command` + `args`, with no shell (HK-D7), a bash hook as its command line."""
    settings = json.loads((home / ".claude" / "settings.json").read_text(encoding="utf-8"))
    found = [h for group in settings["hooks"].get(event, []) for h in group["hooks"]
             if " ".join([h["command"], *h.get("args", [])]).endswith(f"/{hook}")]
    assert len(found) == 1, f"{hook} is registered {len(found)} times on {event}: {found}"
    if hook.startswith("council-hooks "):
        assert "args" in found[0], f"{hook} is registered through a shell: {found[0]}"
        return [found[0]["command"], *found[0]["args"]]
    return found[0]["command"].split()


@pytest.fixture()
def served_council(tmp_path: Path) -> Iterator[tuple[str, Path]]:
    """A Council that serves `/agent/ai-council-hooks.tar.gz` from a directory we control."""
    from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

    root = tmp_path / "served"
    (root / "agent").mkdir(parents=True)

    class Handler(SimpleHTTPRequestHandler):
        def __init__(self, *args: object, **kwargs: object) -> None:
            super().__init__(*args, directory=str(root), **kwargs)  # type: ignore[arg-type]

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002, N802 — matches BaseHTTPRequestHandler
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}", root / "agent"
    server.shutdown()


def _download_install(
    tmp_path: Path, home: Path, base_url: str, mcp_url: str | None,
) -> subprocess.CompletedProcess[str]:
    """Run the installer the way `curl | bash` does: alone, with no hooks dir beside it.

    ``mcp_url=None`` runs the command Profile → API Keys hands out, which names no MCP address.
    """
    alone = tmp_path / "alone"
    alone.mkdir(exist_ok=True)
    installer = alone / "install-hooks.sh"
    installer.write_text(INSTALLER.read_text(encoding="utf-8"), encoding="utf-8")
    env = {**_machine_env(), "HOME": str(home), "AI_COUNCIL_URL": base_url}
    if mcp_url is not None:
        env["AI_COUNCIL_MCP_URL"] = mcp_url
    else:
        env.pop("AI_COUNCIL_MCP_URL", None)
    env.pop("AI_COUNCIL_API_TOKEN", None)
    result = subprocess.run(
        ["bash", str(installer)], capture_output=True, text=True, check=False,
        cwd=str(alone), env=env,
    )
    assert result.returncode == 0, f"installer failed:\n{result.stdout}\n{result.stderr}"
    return result


def test_a_download_update_keeps_user_edits_on_evidence_and_says_what_it_replaced(
    tmp_path: Path, served_council: tuple[str, Path], fake_mcp: str,
) -> None:
    base_url, agent_dir = served_council
    checkout = tmp_path / "checkout"
    shutil.copytree(ROOT / "scripts", checkout / "scripts", symlinks=True)
    _hooks_tarball(checkout / "scripts", agent_dir / "ai-council-hooks.tar.gz")
    home = tmp_path / "home"
    home.mkdir()
    hooks = home / ".claude" / "hooks"
    pkg = hooks / "ai-council-conventions"

    # --- first install: a manifest and the packaged defaults are recorded ---
    _download_install(tmp_path, home, base_url, fake_mcp)
    state = json.loads((hooks / ".ai-council-hooks-state.json").read_text())
    assert state["mode"] == "download"
    assert "ai-council-conventions/opencode_plugin/ai-council.js" in state["files"]
    packaged = json.loads((hooks / ".ai-council-hooks-config.packaged.json").read_text())
    assert packaged == json.loads((HOOKS_PKG / "config.json").read_text())
    assert not (hooks / ".ai-council-update-notice").exists()

    # --- the user edits a config key that was NEVER on the old whitelist, and a hook ---
    user_cfg = json.loads((pkg / "config.json").read_text())
    user_cfg["batch_debounce_minutes"] = 30
    (pkg / "config.json").write_text(json.dumps(user_cfg, indent=2) + "\n")
    edited_hook = pkg / "opencode_plugin" / "ai-council.js"
    edited_body = edited_hook.read_text() + "// my local tweak\n"
    edited_hook.write_text(edited_body)

    # --- upstream changes a default the user did not touch, and ships ---
    upstream_cfg = json.loads((checkout / "scripts/hooks/ai-council-conventions/config.json").read_text())
    upstream_cfg["timeout"] = 9
    (checkout / "scripts/hooks/ai-council-conventions/config.json").write_text(
        json.dumps(upstream_cfg, indent=2) + "\n",
    )
    _hooks_tarball(checkout / "scripts", agent_dir / "ai-council-hooks.tar.gz")

    # --- second install ---
    result = _download_install(tmp_path, home, base_url, fake_mcp)
    merged = json.loads((pkg / "config.json").read_text())
    assert merged["batch_debounce_minutes"] == 30, "the user's edit was reset by the update"
    assert merged["timeout"] == 9, "an upstream default change did not propagate"
    assert json.loads((hooks / ".ai-council-hooks-config.packaged.json").read_text())["timeout"] == 9

    # The edited hook was replaced — the package is the source of truth for code — but a
    # copy is kept and the notice names it.
    assert edited_hook.read_text() != edited_body
    kept = sorted(hooks.glob(".ai-council-hooks-edited-*/ai-council-conventions/opencode_plugin/ai-council.js"))
    assert kept, "the user's edited hook was replaced without a copy"
    assert kept[0].read_text() == edited_body
    notice = hooks / ".ai-council-update-notice"
    assert notice.exists()
    assert "opencode_plugin/ai-council.js" in notice.read_text()
    assert "link mode" in notice.read_text()
    assert "locally edited hook file(s) replaced" in result.stdout

    # --- the hook hands the notice to the next prompt, once ---
    def prompt() -> str:
        done = subprocess.run(
            _hook_command(home, "UserPromptSubmit", "council-hooks --agent claude-code update-notice"),
            input=json.dumps({"session_id": "s1", "hook_event_name": "UserPromptSubmit",
                              "prompt": "hi"}),
            capture_output=True, text=True, check=False,
            env={**_machine_env(), "HOME": str(home), "AI_COUNCIL_HOOK_LOG": "0"},
        )
        assert done.returncode == 0, done.stderr
        return done.stdout
    first = prompt()
    assert "opencode_plugin/ai-council.js" in first
    assert not notice.exists(), "the notice must be consumed once printed"
    assert prompt() == ""


def test_a_download_update_with_nothing_edited_writes_no_notice(
    tmp_path: Path, served_council: tuple[str, Path], fake_mcp: str,
) -> None:
    """Positive control for the notice: silence must mean 'nothing was replaced', not
    'the comparison never ran' — the previous test proves it runs on the same path."""
    base_url, agent_dir = served_council
    checkout = tmp_path / "checkout"
    shutil.copytree(ROOT / "scripts", checkout / "scripts", symlinks=True)
    _hooks_tarball(checkout / "scripts", agent_dir / "ai-council-hooks.tar.gz")
    home = tmp_path / "home"
    home.mkdir()
    _download_install(tmp_path, home, base_url, fake_mcp)
    _download_install(tmp_path, home, base_url, fake_mcp)
    hooks = home / ".claude" / "hooks"
    assert not (hooks / ".ai-council-update-notice").exists()
    assert not list(hooks.glob(".ai-council-hooks-edited-*"))


# HK-0.4's note about Cursor and Grok Build, and the list of agents found on the machine, are
# read from the program's registry of agents: tests/unit/test_hooks/test_the_installer_names_the_agents_it_found.py.


# ---------------------------------------------------------------------------
# The hooks reach mcp-server where the install registered it
# ---------------------------------------------------------------------------
#
# Hooks that call mcp-server (`completion-check.sh`, and the renders HK-1.2 moves to the server) take
# its address from `AI_COUNCIL_MCP_URL` in the hook environment, the same MCP endpoint the bridge is
# registered with. Until 2026-11-12 a download install registered the bridge at `<Council>/mcp` and
# told the hooks nothing, so they fell back to `localhost:8090` and the end-of-turn checklist never
# reached a remote install (`knowledge/note/59d1c962c03045789f2368625df40af3`).


def _hook_env(home: Path) -> dict[str, str]:
    return json.loads((home / ".claude" / "settings.json").read_text(encoding="utf-8")).get("env", {})


def _registered_mcp_url(home: Path) -> str:
    server = json.loads((home / ".claude.json").read_text(encoding="utf-8"))["mcpServers"]["ai-council"]
    return server.get("env", {}).get("AI_COUNCIL_MCP_URL") or server["url"]


def test_a_download_install_tells_the_hooks_the_mcp_endpoint_it_registered(
    tmp_path: Path, served_council: tuple[str, Path],
) -> None:
    """The command Profile → API Keys hands out names only the Council address."""
    base_url, agent_dir = served_council
    _hooks_tarball(ROOT / "scripts", agent_dir / "ai-council-hooks.tar.gz")
    home = tmp_path / "home"
    home.mkdir()

    _download_install(tmp_path, home, base_url, None)

    assert _registered_mcp_url(home) == f"{base_url}/mcp", "control: the bridge goes through the Council address"
    assert _hook_env(home).get("AI_COUNCIL_MCP_URL") == f"{base_url}/mcp", (
        "the hooks were not told where mcp-server is, so they ask localhost:8090 on a remote machine"
    )


def test_an_explicit_mcp_address_reaches_the_hooks_too(
    tmp_path: Path, served_council: tuple[str, Path], fake_mcp: str,
) -> None:
    base_url, agent_dir = served_council
    _hooks_tarball(ROOT / "scripts", agent_dir / "ai-council-hooks.tar.gz")
    home = tmp_path / "home"
    home.mkdir()

    _download_install(tmp_path, home, base_url, fake_mcp)

    assert _registered_mcp_url(home) == fake_mcp
    assert _hook_env(home).get("AI_COUNCIL_MCP_URL") == fake_mcp


def test_the_key_waits_for_the_hook_program_beside_the_packages_owner_only(tmp_path: Path, fake_mcp: str) -> None:
    """An agent that hands its hooks no environment (Codex: a command, no variables) leaves the hook
    program without a key unless one waits beside the packages — never inside them: in link mode a
    package is a directory of the git checkout (knowledge/note/11332eea74b54a979223e8000c2f4222)."""
    home, _ = _install_against(tmp_path, fake_mcp, AI_COUNCIL_API_TOKEN="aic_key_one")
    key = home / ".claude" / "hooks" / ".ai-council-api-key"
    assert key.read_text(encoding="utf-8") == "aic_key_one\n"
    assert stat.S_IMODE(key.stat().st_mode) == 0o600, "the key is the owner's alone"
    checkout = tmp_path / "checkout"
    assert not [p for p in checkout.rglob("*") if p.is_file() and b"aic_key_one" in p.read_bytes()], (
        "the key reached the checkout the packages are linked to")

    def again(*args: str) -> None:
        path = f"{tmp_path / 'cargo-bin'}:{os.environ.get('PATH', '')}"
        done = subprocess.run(["bash", str(checkout / "scripts" / "install-hooks.sh"), *args], capture_output=True,
                              text=True, check=False, cwd=str(checkout),
                              env={**_machine_env(), "HOME": str(home), "AI_COUNCIL_MCP_URL": fake_mcp,
                                   "PATH": path})
        assert done.returncode == 0, done.stdout + done.stderr

    again()
    assert key.read_text(encoding="utf-8") == "aic_key_one\n", "a run without a key keeps the one the last run wrote"
    again("--uninstall")
    assert not key.exists(), "--uninstall takes the key with the rest of Council's tree"
