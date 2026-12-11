"""A workspace dependency the image does not COPY makes the image unbuildable.

The uv workspace venv installs every member for every service, so `uv run` and
`pyright` resolve a cross-service import whether or not the image could ever
carry it. A service Dockerfile builds from the REPO ROOT with a handful of
explicit `COPY` lines, and `uv sync --package <svc>` inside it fails outright
when a declared member is absent::

    error: Failed to determine installation plan
      Caused by: Distribution not found at: file:///app/services/claude-bridge

This is the sibling of the rule already written down
(`declare-third-party-deps-in-service-local-pyproject-toml`, whose incident
crash-looped graph-service on deploy). That one is about a package missing from
the service's OWN pyproject; this is about one the pyproject declares CORRECTLY
and the image never receives — and it fails earlier and harder: not a restart
loop after deploy but a build that cannot complete, which stops the release.

**Why nothing caught it.** `review-service`'s image had never been built. A
Dockerfile is the one artefact here whose only test is running it, so a service
that ships in `APP_SERVICES` and has never been built is a release failure
waiting for whoever cuts the next one.

## Where membership is declared, measured rather than assumed

The first version of this file asserted that each service declares its own
`[tool.uv.sources]`. **False**, and it reddened eleven services that build
perfectly — a gate that refuses correct work is worse than none, because the
next person weakens it until it refuses nothing. Measured:

    root pyproject   [tool.uv.sources]  ai-council-shared, ai-council-proto,
                                        ai-council-plugins, resumable-turn-stream,
                                        claude-bridge
    graph-service    [tool.uv]          absent entirely — it names the dependency
                                        in [project].dependencies and the ROOT maps it

So membership is a property of the ROOT, and a service opts in by naming the
distribution. The population of members is read from there, never listed here.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[3]

#: `ai-council-shared[proto]>=1.0` -> `ai-council-shared`. Extras and specifiers
#: both have to go: a dependency carrying either is the same member.
_DIST = re.compile(r"^[A-Za-z0-9._-]+")


def _services() -> list[Path]:
    return sorted(
        d for d in (_ROOT / "services").iterdir()
        if (d / "pyproject.toml").exists() and (d / "Dockerfile").exists()
    )


def _workspace_members() -> dict[str, str]:
    """Distribution name -> its directory, both read off disk.

    The name is NOT the directory (`ai-council-shared` lives in
    `packages/shared`), so the members' own pyprojects are the source of truth
    and the root's `[tool.uv.sources]` decides which of them are workspace
    members at all.
    """
    root = tomllib.loads((_ROOT / "pyproject.toml").read_text())
    declared = set(root["tool"]["uv"].get("sources", {}))
    found: dict[str, str] = {}
    for base in ("packages", "services"):
        for candidate in sorted((_ROOT / base).iterdir()):
            pj = candidate / "pyproject.toml"
            if not pj.exists():
                continue
            name = tomllib.loads(pj.read_text()).get("project", {}).get("name", "")
            if name in declared:
                found[name] = f"{base}/{candidate.name}"
    return found


def _declared_members(service: Path) -> list[str]:
    members = _workspace_members()
    data = tomllib.loads((service / "pyproject.toml").read_text())
    names = [
        m.group(0)
        for dep in data.get("project", {}).get("dependencies", [])
        if (m := _DIST.match(dep))
    ]
    return sorted({n for n in names if n in members})


def test_the_population_is_not_empty_on_either_axis() -> None:
    """Two floors, because either alone passes vacuously.

    An empty parametrize is a SKIP, not a failure — it does not disappear from
    the run, it dissolves into the suite's skip count. And a member map that
    came back empty would make every service trivially compliant.
    """
    assert len(_services()) >= 15, "the sweep found almost no services"
    members = _workspace_members()
    assert len(members) >= 4, f"workspace members resolved to {members}"
    assert members["ai-council-shared"] == "packages/shared", (
        "the name is not the directory here, and a resolver that assumed it was "
        "would place nothing and pass everything"
    )
    assert members["claude-bridge"] == "services/claude-bridge", (
        "members live under services/ as well as packages/, and the defect this "
        "file was written for is a services/ one"
    )


@pytest.mark.parametrize("service", _services(), ids=lambda p: p.name)
def test_every_declared_workspace_member_is_copied_into_the_image(
    service: Path,
) -> None:
    """Both halves: the pyproject for the deps stage, the src for the runtime one.

    Copying only the pyproject builds a venv and then imports nothing at run
    time — a container that starts and dies on its first request, which is the
    quieter half of the same defect.
    """
    dockerfile = (service / "Dockerfile").read_text()
    members = _workspace_members()

    for member in _declared_members(service):
        where = members[member]
        assert f"{where}/pyproject.toml" in dockerfile, (
            f"{service.name}/Dockerfile never COPYs {where}/pyproject.toml, so "
            f"`uv sync --package {service.name}` cannot resolve the declared "
            f"workspace dependency {member!r} and the image will not build"
        )
        assert f"{where}/src" in dockerfile, (
            f"{service.name}/Dockerfile never COPYs {where}/src, so the venv is "
            f"built and {member!r} is absent at run time"
        )
        # THE THIRD HALF, and the gate did not have it until the container
        # proved it was needed. review-service built cleanly with both COPY
        # lines and then crash-looped on `ModuleNotFoundError: claude_bridge`,
        # while `docker ps` reported `Up 2 seconds` throughout — status is not
        # work. uv leaves EMPTY .pth files for workspace members, so the source
        # is present and unimportable unless the path is named explicitly.
        assert f"/app/{where}/src" in dockerfile, (
            f"{service.name}/Dockerfile COPYs {where}/src but never puts "
            f"/app/{where}/src on PYTHONPATH, so {member!r} is on disk in the "
            f"image and `import` cannot find it — the container starts and dies "
            f"on its first request"
        )


def test_a_service_that_declares_nothing_is_not_silently_skipped() -> None:
    """The blind spot named where it is read.

    A service depending on no workspace member passes this file trivially, and
    that is correct — there is nothing to copy. What would NOT be correct is a
    tree where that is true of everything, so at least one service must be seen
    to declare one.
    """
    with_members = [s.name for s in _services() if _declared_members(s)]
    assert len(with_members) >= 10, (
        f"only {with_members} declare a workspace member; the extractor is "
        "probably reading dependencies in a shape this repository does not use"
    )
