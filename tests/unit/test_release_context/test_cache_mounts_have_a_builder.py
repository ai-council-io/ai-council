"""A Dockerfile that mounts a cache may only be built by a script that checked
the builder can parse it.

Twenty-one Dockerfiles now carry `RUN --mount=type=cache` so that uv's, pnpm's
and npm's download caches survive between builds — without it a single
`uv.lock` bump re-downloads every wheel once per service. The syntax needs
BuildKit, and the legacy builder does not degrade politely: it cannot parse the
line at all, so the build dies on an unrecognised flag partway through a
release, after the gate has passed and the registry login has happened.

`scripts/internal/require-buildx.sh` moves that failure to the front and names
the package to install. This test is what keeps it attached: both sides are
DERIVED from the tree, so a Dockerfile that starts mounting a cache, or a
script that starts building one, fails here rather than on someone's machine.

Deliberately NOT mounted, and asserted below so the exemptions read as
decisions rather than oversights: the workspace image is built on task
VMs this project does not control, and requiring buildx there would be a new
external dependency; the Windows scan image builds on a Windows daemon that
this repo never runs.
"""
from __future__ import annotations

import re
from pathlib import Path

from tests.unit.repo_files import repo_files

_REPO_ROOT = Path(__file__).resolve().parents[3]
_GUARD = "internal/require-buildx.sh"

#: Directories whose Dockerfiles are built somewhere this repo does not control.
_FOREIGN_BUILD_HOSTS = ("infrastructure/docker/workspace",)


def _dockerfiles() -> list[Path]:
    return repo_files("Dockerfile*")


def _mounted() -> set[str]:
    """Repo-relative Dockerfiles that require BuildKit to parse."""
    found = set()
    for path in _dockerfiles():
        if "mount=type=cache" in path.read_text(encoding="utf-8"):
            found.add(path.relative_to(_REPO_ROOT).as_posix())
    return found


def _shell_scripts() -> list[Path]:
    return repo_files("*.sh")


def _command_lines(text: str) -> list[str]:
    """Shell lines that actually RUN something.

    The first cut of this test matched raw file text and flagged four scripts
    that only MENTION a build — three in comments, one in an `echo` telling the
    operator what to type. A detector that cannot tell a command from prose
    teaches whoever trips it to loosen the assertion, which is worse than not
    having it.

    The fifth such shape, 2026-09-24: `hooks-install-leg.sh` ASSIGNS the
    operator's remedy to a variable (`stale="… up --build …"`) and builds
    nothing. So a quoted string is read as prose unless it carries a command
    substitution (`"$(docker compose build)"` still runs). Known limit: a build
    passed to another shell inside single quotes (`bash -c 'docker compose
    build'`) is read as prose too — no script here does that on the build path.
    """
    joined = re.sub(r"\\\n\s*", " ", text)
    lines = []
    for raw in joined.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if re.match(r"^(echo|printf|cat)\b", line):
            continue
        lines.append(_QUOTED.sub(_prose_removed, line))
    return lines


#: A double- or single-quoted shell string, whichever opens first.
_QUOTED = re.compile(r'"(?:[^"\\]|\\.)*"|\'[^\']*\'')


def _prose_removed(match: re.Match[str]) -> str:
    """Keep a quoted string that runs something; empty the one that only says something."""
    quoted = match.group(0)
    return quoted if ("$(" in quoted or "`" in quoted) else '""'


def _builders() -> dict[str, str]:
    """Scripts that build a mounted Dockerfile, and how they were detected.

    Two shapes count. A script can pass one to `docker build -f`, or it can
    drive compose (`docker compose … build` / `up --build`), which builds every
    mounted Dockerfile without naming one.

    Known limit, stated rather than assumed away: a `docker build -f "$var"`
    whose variable is assembled far from the call site is invisible here. The
    `-f` match is therefore on the DIRECTORY prefix, which catches the
    interpolated `-f "services/$svc/Dockerfile"` form the release build uses.
    """
    named_re = _named_build_re()
    builders: dict[str, str] = {}
    for script in _shell_scripts():
        rel = script.relative_to(_REPO_ROOT).as_posix()
        if rel.endswith(_GUARD):
            continue
        reason = _build_reason(script.read_text(encoding="utf-8"), named_re)
        if reason:
            builders[rel] = reason
    return builders


_COMPOSE_BUILD = re.compile(r"docker compose\b[^\n]*?(?:\bbuild\b|--build)")


def _named_build_re() -> re.Pattern[str]:
    """`docker build -f <dir>/…` for every directory that holds a mounted Dockerfile."""
    prefixes = sorted({d.split("/", 1)[0] for d in _mounted()})
    return re.compile(
        r"docker build\b[^\n]*-f\s+[\"\']?(?:" + "|".join(map(re.escape, prefixes)) + r")/",
    )


def _build_reason(text: str, named_re: re.Pattern[str]) -> str:
    """How ONE script builds a mounted Dockerfile, or "" when it builds none."""
    for line in _command_lines(text):
        if named_re.search(line):
            return "runs `docker build -f` on a mounted Dockerfile"
        if _COMPOSE_BUILD.search(line):
            return "drives `docker compose build`"
    return ""


def test_the_derivation_still_finds_something() -> None:
    """Guard the guard: empty sets make every assertion below vacuous."""
    mounted = _mounted()
    assert len(mounted) >= 15, f"only {len(mounted)} mounted Dockerfiles — has the syntax changed?"
    assert "services/api-gateway/Dockerfile" in mounted
    assert "ui/Dockerfile" in mounted


def test_every_builder_checks_the_builder_first() -> None:
    unguarded = {
        script: why
        for script, why in _builders().items()
        if _GUARD not in (_REPO_ROOT / script).read_text(encoding="utf-8")
    }
    assert not unguarded, (
        "these scripts build Dockerfiles that need BuildKit but never call "
        f"scripts/{_GUARD}: {unguarded}. On a daemon without docker-buildx they "
        "die on an unrecognised --mount flag partway through, with no hint that "
        "a package is missing."
    )


def test_the_guard_exists_and_names_the_package() -> None:
    """A guard that fires without saying what to install just relocates the
    confusion."""
    text = (_REPO_ROOT / "scripts" / _GUARD).read_text(encoding="utf-8")
    assert "docker buildx version" in text, "the guard must probe buildx itself"
    assert "DOCKER_BUILDKIT" in text, (
        "DOCKER_BUILDKIT=0 forces the legacy builder even when buildx is "
        "installed — the guard must catch that too"
    )
    assert "apt install docker-buildx" in text


def test_images_built_on_machines_we_do_not_control_stay_unmounted() -> None:
    """The workspace image is built on task VMs by
    install-council-agent.sh from the workspace tarball. A cache mount there
    would make buildx a requirement of every VM, which is not this repo's to
    impose."""
    offenders = [
        d for d in _mounted()
        if d.startswith(_FOREIGN_BUILD_HOSTS) or d.endswith("Dockerfile.dotnet-fw")
    ]
    assert not offenders, (
        f"{offenders} are built on hosts this repo does not provision; a cache "
        "mount makes docker-buildx a new prerequisite there"
    )


def test_a_build_named_in_advice_text_is_not_a_build() -> None:
    """The shape that turned this gate red on 2026-09-24: `hooks-install-leg.sh` assigns the
    operator's remedy to a variable (`stale="… up --build --no-deps agent-files"`) and builds
    nothing. A quoted string with no command substitution is prose, like the `echo` above."""
    advice = (
        'stale="the archive is older than this tree — republish it: docker compose '
        '-f infrastructure/docker-compose.yml up --build --no-deps agent-files"\n'
    )
    assert not _build_reason(advice, _named_build_re())


def test_a_build_inside_a_command_substitution_is_a_build() -> None:
    """The control for the case above: the quotes are not what makes it prose."""
    assert _build_reason('out="$(docker compose -f a.yml build web)"\n', _named_build_re())


def test_a_quoted_argument_does_not_hide_the_build_around_it() -> None:
    assert _build_reason(
        'docker compose -f "infrastructure/docker-compose.yml" build ui\n', _named_build_re(),
    )
