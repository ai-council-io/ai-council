"""The hook program (`council-hooks/`, HK-2) as tests run it: built from the tree with cargo.

What it does not do: build for any target but this machine's, or check the binaries a release
ships — those come from the build recipe (HK-2 plan, step 2). The debug build is what runs here.
`stage_builds` lays out the archive's `ai-council-builds/` as the recipe does, with stand-ins
where a test needs no real build.

Cargo locks its target directory, so several pytest workers asking at once build it once.
"""
from __future__ import annotations

import functools
import json
import os
import shutil
import subprocess
import threading
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from council_agent.hooks_package import platforms_of

REPO = Path(__file__).resolve().parents[1]
CRATE = REPO / "council-hooks"
PLATFORM_TABLE = CRATE / "platforms.txt"


@functools.cache
def program() -> Path:
    """The program built from this tree; a missing cargo or a failed build fails the test, named."""
    cargo = shutil.which("cargo")
    if cargo is None:
        raise AssertionError(
            "cargo is not installed, and the hook program (council-hooks/) is built with it. Install "
            "Rust with rustup (https://rustup.rs); council-hooks/rust-toolchain.toml pins the version."
        )
    # Half the machine, as every development run here takes at most.
    jobs = os.environ.get("CARGO_BUILD_JOBS") or str(max(1, (os.cpu_count() or 2) // 2))
    built = subprocess.run(  # noqa: S603 — cargo, found on PATH above
        [cargo, "build", "--locked", "--quiet"],
        cwd=CRATE, capture_output=True, text=True, check=False,
        env={**os.environ, "CARGO_BUILD_JOBS": jobs},
    )
    if built.returncode != 0:
        raise AssertionError(f"cargo build of council-hooks failed:\n{built.stderr[-4000:]}")
    path = CRATE / "target" / "debug" / "council-hooks"
    if not path.is_file():
        raise AssertionError(f"cargo build succeeded and left no {path}")
    return path


def hook_command(hooks: Path, hook: str, agent: str = "claude-code") -> list[str]:
    """The command that runs the program's ``hook`` on the copy of the hook package at ``hooks``, its
    config the one the program reads (`program_beside`)."""
    return [str(program_beside(hooks)), "--agent", agent, hook]


def kb_gate(hooks: Path, agent: str = "claude-code") -> list[str]:
    """The command that runs the knowledge-base gate (`council-hooks kb-gate`, HK-3.2) on the copy of
    the hook package at ``hooks``, its config the one the program reads (`program_beside`)."""
    return [str(program_beside(hooks)), "--agent", agent, "kb-gate"]


def places(env: dict[str, str]) -> dict[str, Any]:
    """What the program answers to `council-hooks places` in `env`."""
    answer = subprocess.run(  # noqa: S603
        [str(program()), "places"], env=env, capture_output=True, text=True, check=True,
    )
    return json.loads(answer.stdout)


def _table() -> list[tuple[str, str]]:
    """(name, cargo target) of each line of the table the recipe builds from, in its order."""
    lines = PLATFORM_TABLE.read_text(encoding="utf-8").splitlines()
    rows = [line.split() for line in lines if line.strip() and not line.lstrip().startswith("#")]
    return [(row[0], row[1]) for row in rows]


def platforms() -> list[str]:
    """The platform names of the table the recipe builds from, in its order."""
    return [name for name, _ in _table()]


def build_member(name: str) -> str:
    """Where the recipe puts the build of platform `name`, under `ai-council-builds/`."""
    target = dict(_table())[name]
    return f"{name}/council-hooks.exe" if "-windows-" in target else f"{name}/council-hooks"


def this_machines_platforms() -> list[str]:
    """The platforms the table names for this machine, in the order both installers try them."""
    system = os.uname()
    return platforms_of(PLATFORM_TABLE.read_text(encoding="utf-8"), system.sysname, system.machine)


def this_platform() -> str:
    """The platform both installers try first on this machine: the one a working build there is."""
    return this_machines_platforms()[0]


def for_this_machine(build: Path | str | None) -> dict[str, Path | str | None]:
    """`stage_builds` overrides that make `build` this machine's only build: the first platform it
    tries carries `build`, the others it would fall back to (the musl lines on Linux) carry none."""
    first, *rest = this_machines_platforms()
    return {first: build, **dict.fromkeys(rest)}


def stage_builds(root: Path, overrides: Mapping[str, Path | str | None] | None = None) -> Path:
    """`root/ai-council-builds/` as `council-hooks/build-platforms.sh` lays it out: the table, the
    third-party license notices (a stand-in text), and a build per platform. Each build is a
    stand-in script answering `version`, unless `overrides` gives its platform a file to copy
    (`Path`), a script of its own (`str`) or no build (`None`)."""
    builds = root / "ai-council-builds"
    builds.mkdir(parents=True)
    shutil.copy2(PLATFORM_TABLE, builds / "platforms.txt")
    (builds / "THIRD-PARTY-LICENSES.txt").write_text("stand-in notices\n", encoding="utf-8")
    chosen = dict(overrides or {})
    for name in platforms():
        build = chosen.get(name, f"#!/bin/sh\necho council-hooks stand-in {name}\n")
        if build is None:
            continue
        target = builds / build_member(name)
        target.parent.mkdir()
        if isinstance(build, Path):
            shutil.copy2(build, target)
        else:
            target.write_text(build, encoding="utf-8")
        target.chmod(0o755)
    return root


def install_at(hooks_root: Path) -> Path:
    """The program where the installer puts it, `<hooks_root>/ai-council-bin/council-hooks` — its
    `config.json` is then `<hooks_root>/ai-council-conventions/config.json`, as on a machine."""
    target = hooks_root / "ai-council-bin" / "council-hooks"
    target.parent.mkdir(parents=True, exist_ok=True)
    # Beside and renamed in: a stand whose hooks run in parallel must never start a half-copied file.
    partial = target.with_name(f".{target.name}.{os.getpid()}.{threading.get_ident()}")
    shutil.copy2(program(), partial)
    partial.replace(target)
    return target


def link_checkout(base: Path) -> tuple[Path, Path]:
    """A checkout for a link-mode install in a test: ``(checkout, bindir)``. ``checkout`` holds a copy
    of `scripts/` (link mode writes links into its own checkout) and an empty `council-hooks/`;
    ``bindir`` holds a `cargo` to put first on the installer's PATH.

    Link mode builds the program with `cargo build --release` inside `<checkout>/council-hooks`. The
    stand-in leaves THIS tree's program at `target/release/council-hooks` instead, so the install gets
    the program a real build would give it without a release build per test. It is the debug build
    (`program()`), and the stand-in ignores its arguments: what it cannot show is a failing build.
    """
    checkout = base / "checkout"
    shutil.copytree(REPO / "scripts", checkout / "scripts", symlinks=True)
    (checkout / "council-hooks").mkdir()
    bindir = base / "cargo-bin"
    bindir.mkdir()
    cargo = bindir / "cargo"
    cargo.write_text(
        "#!/bin/sh\n"
        "# Stand-in for `cargo build --release` in <checkout>/council-hooks (tests/council_hooks_program.py).\n"
        f'mkdir -p target/release && cp "{program()}" target/release/council-hooks\n',
        encoding="utf-8",
    )
    cargo.chmod(0o755)
    return checkout, bindir


def program_beside(package: Path) -> Path:
    """The program, installed so that the `config.json` it reads is ``package``'s own — for a test
    that runs a copy of the hook package (``package``, any name) and the program side by side.

    The installer's layout is `<root>/ai-council-bin/council-hooks` beside
    `<root>/ai-council-conventions/`; here `<root>` is a directory next to ``package`` whose
    `ai-council-conventions` is a link to it. Safe to call from hooks a stand runs in parallel."""
    root = package.parent / f".{package.name}-program-root"
    link = root / "ai-council-conventions"
    target = root / "ai-council-bin" / "council-hooks"
    with _BESIDE:
        if not link.is_symlink():
            root.mkdir(parents=True, exist_ok=True)
            link.symlink_to(package.resolve(), target_is_directory=True)
        return target if target.exists() else install_at(root)


#: One installation beside a package at a time, within this test process.
_BESIDE = threading.Lock()


def command_for(path: Path, args: tuple[str, ...], agent: str, package: Path) -> list[str]:
    """The command the client runs for one registration of the installer's table, against a copy of
    the hook package at ``package``: the program for a hook on it, `bash <script>` for the rest."""
    if path.name == "council-hooks":
        return [str(program_beside(package)), "--agent", agent, *args]
    return ["bash", str(package / path.name)]


def purge(env: Mapping[str, str], session_id: str) -> subprocess.CompletedProcess[str]:
    """The end of the session `session_id` as Claude Code reports it to Council's hooks: the program's
    `cleanup-dedup` drops that session's state and sweeps the abandoned ones (`council-hooks/src/purge.rs`)."""
    return subprocess.run(  # noqa: S603
        [str(program()), "--agent", "claude-code", "cleanup-dedup"],
        input=json.dumps({"hook_event_name": "SessionEnd", "session_id": session_id}),
        env=_with_a_hooks_root(env), capture_output=True, text=True, check=False, timeout=60,
    )


def _with_a_hooks_root(env: Mapping[str, str]) -> dict[str, str]:
    """`env`, with a hooks root of its own when it names none: the program reads that root (its key file,
    its notices), and its default follows HOME to the machine's live install."""
    own = dict(env)
    root = own.get("AI_COUNCIL_STATE_ROOT") or "/nonexistent"
    own.setdefault("AI_COUNCIL_HOOKS_ROOT", f"{root}.hooks-root")
    return own


def held_after_read(tool: str, answer: str) -> list[tuple[str, str]]:
    """What `council-hooks knowledge-read` records as held after Council's ``tool`` (bare name) answered
    ``answer``, the answer handed over as Claude Code hands it — a string holding ``{"result": …}``:
    the ``(fqn, delivery key)`` pairs of the reader's ``knowledge-whole`` ledger, in order."""
    import json
    import tempfile

    from tests.hook_invocation_gate import hook_isolation_env

    with tempfile.TemporaryDirectory(prefix="knowledge-read-") as work:
        root = Path(work)
        payload = {"hook_event_name": "PostToolUse", "session_id": "s-read", "cwd": work,
                   "tool_name": f"mcp__ai-council__{tool}", "tool_input": {},
                   "tool_response": json.dumps({"result": answer})}
        env = {**hook_isolation_env(), "PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(root / "home"),
               "AI_COUNCIL_STATE_ROOT": str(root / "state"), "AI_COUNCIL_HOOKS_ROOT": str(root / "hooks-root")}
        done = subprocess.run(  # noqa: S603 — the program built from this tree
            [str(program()), "--agent", "claude-code", "knowledge-read"], input=json.dumps(payload),
            capture_output=True, text=True, check=False, timeout=30, env=env,
        )
        assert done.returncode == 0 and not done.stdout, done
        ledger = root / "state" / "s-read" / "window-0" / "knowledge-whole"
        lines = ledger.read_text(encoding="utf-8").splitlines() if ledger.is_file() else []
    return [(fields[2], fields[1]) for fields in (line.split() for line in lines)]
