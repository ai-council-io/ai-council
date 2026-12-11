"""A dev source mount must cover every workspace package the service actually uses.

`docker-compose.override.yml` exists so a source edit is visible in a running container
without rebuilding the image. It delivers that per PATH, not per service: a service whose
own ``src`` is mounted still executes the BAKED copy of any workspace package that is not.

Nothing reports the difference. Editing the service's own module works, editing a package
it imports silently does not, and the two look identical from outside — which is how
AF-302's fix sat in the tree while the container kept running the old plugin code, and why
the standard remedy ("recreate it with both compose files") would have changed nothing.

The mount list is a registry, and the project's own MUST forbids leaving one to memory. It
cannot be removed — compose needs the paths written out — so it gets option 2: this gate
DERIVES what each service needs from two independent sides and fails on any divergence.

Both sides are used deliberately, because each is blind where the other sees:

    declared   `[project].dependencies` + every extra, `[extra]`/version suffix stripped
               -> sees a package reached dynamically, which no AST walk can find
    imported   an AST walk of the service's own sources
               -> sees a package used but never declared (that is AF-60's defect, and its
                  gate reports zero today — so agreement here is a second reading of it)

The union is required. A package either side names must be mounted.

## What this file does NOT establish, measured rather than assumed

**Neither side is load-bearing on today's tree.** Both mutations were run: dropping the
AST half, and dropping the `[extra]`/version strip that makes `ai-council-shared[proto]`
resolve. Both stayed GREEN, because on this tree `declared` and `imported` return the
same set for all eleven services — which is a second reading of AF-60's "0 undeclared
workspace imports" and the reason either half alone currently suffices.

So the union is INSURANCE against a divergence that does not exist yet, not a redundancy
this tree exercises. Read the mutation evidence accordingly: what is proven is that the
gate catches a missing mount (M1, the real AF-302 defect), that it refuses a mount parser
finding nothing (M2), and that it refuses an empty population (M3, which otherwise SKIPS
silently). Whoever makes the two sides disagree — a package reached by `importlib`, or one
declared and not yet imported — will be the first to make the union matter, and should add
the case that fails with only one side.
"""

from __future__ import annotations

import ast
import re
import tomllib
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[3]
_OVERRIDE = _ROOT / "infrastructure" / "docker-compose.override.yml"

#: A service block in the override, and the `packages/<dir>/src` paths it mounts.
_SERVICE_RE = re.compile(r"^  ([a-z][a-z0-9-]*):\s*$")
_PACKAGE_MOUNT_RE = re.compile(r"\.\./packages/([a-z-]+)/src")

#: Floor against a silently broken walk. A parser that finds nothing would make every
#: service trivially "covered" — the shape this file exists to prevent, one level up.
_MIN_SERVICES = 8


def _mounted_packages() -> dict[str, set[str]]:
    blocks: dict[str, set[str]] = {}
    # Empty means "no service block open yet" — a mount above the first block belongs to
    # nobody, and the `and current` below drops it rather than inventing an owner.
    current = ""
    for line in _OVERRIDE.read_text(encoding="utf-8").splitlines():
        service = _SERVICE_RE.match(line)
        if service:
            current = service.group(1) or ""
            blocks.setdefault(current, set())
        mount = _PACKAGE_MOUNT_RE.search(line)
        if mount and current:
            blocks[current].add(mount.group(1))
    return blocks


def _workspace_packages() -> tuple[dict[str, str], dict[str, str]]:
    """``dist-name -> dir`` and ``top-level module -> dir`` for every workspace package."""
    by_dist: dict[str, str] = {}
    by_module: dict[str, str] = {}
    for pyproject in (_ROOT / "packages").glob("*/pyproject.toml"):
        directory = pyproject.parent.name
        by_dist[tomllib.loads(pyproject.read_text(encoding="utf-8"))["project"]["name"]] = directory
        for module in (pyproject.parent / "src").iterdir():
            if module.is_dir():
                by_module[module.name] = directory
    return by_dist, by_module


_BY_DIST, _BY_MODULE = _workspace_packages()


def _declared(service: str) -> set[str]:
    project = tomllib.loads(
        (_ROOT / "services" / service / "pyproject.toml").read_text(encoding="utf-8"),
    )["project"]
    requirements = list(project.get("dependencies", []))
    for extra in project.get("optional-dependencies", {}).values():
        requirements += extra
    # `ai-council-shared[proto]` is the same package as `ai-council-shared`; comparing the
    # raw string against a dist name silently misses every extras-suffixed requirement.
    return {
        _BY_DIST[name]
        for name in (re.split(r"[\[><=!~;]", req)[0].strip() for req in requirements)
        if name in _BY_DIST
    }


def _imported(service: str) -> set[str]:
    modules: set[str] = set()
    for source in (_ROOT / "services" / service / "src").rglob("*.py"):
        try:
            tree = ast.parse(source.read_text(encoding="utf-8"))
        except SyntaxError:  # a file this service does not ship compilable is not our subject
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                modules.update(alias.name.split(".")[0] for alias in node.names)
            # `level == 0` keeps relative imports out: `from .foo import x` is not a package.
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                modules.add(node.module.split(".")[0])
    return {_BY_MODULE[m] for m in modules if m in _BY_MODULE}


_SERVICES = sorted(
    service
    for service in _mounted_packages()
    if (_ROOT / "services" / service / "pyproject.toml").exists()
)


def test_the_override_yields_a_population() -> None:
    """Without this the walk could find nothing and every assertion below would pass."""
    assert len(_SERVICES) >= _MIN_SERVICES, (
        f"only {len(_SERVICES)} services parsed out of the override — the block or mount "
        f"pattern has drifted, and every coverage assertion here is vacuous until it is fixed"
    )


def test_some_service_mounts_a_package() -> None:
    """The mount parser must find mounts, or 'covered' means 'nothing was looked for'."""
    assert any(_mounted_packages()[service] for service in _SERVICES), (
        "no service mounts any packages/<name>/src — the mount pattern matches nothing, "
        "so every service would read as fully covered"
    )


@pytest.mark.parametrize("service", _SERVICES)
def test_dev_mounts_cover_every_workspace_package_the_service_uses(service: str) -> None:
    needed = _declared(service) | _imported(service)
    mounted = _mounted_packages()[service]
    missing = sorted(needed - mounted)
    assert not missing, (
        f"{service} uses workspace package(s) {', '.join(missing)} but "
        f"docker-compose.override.yml does not mount them. An edit there is invisible to the "
        f"running container and no restart or recreate reveals it — add "
        + " ".join(f"../packages/{p}/src:/app/packages/{p}/src" for p in missing)
        + f" to the {service} volumes."
    )
