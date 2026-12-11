"""A workspace member's own pyproject — a service's or a package's — must declare every
workspace package it imports (AF-60).

The defect class: an inter-service import is GREEN in the monorepo venv — `uv sync
--all-packages` installs every member, so any module can import any other — and
`ModuleNotFoundError` at container start, because a service image is built from that
service's pyproject alone. Nothing between those two moments can tell them apart, which
is why the class was found by a live check rather than by a test.

Packages are importers too. Until 2026-11-02 the walk read importers under `services/`
only, and `packages/eval-harness` declared `dependencies = []` under a comment calling it
dependency-free while seven `dev_bench` modules imported `ai_council_shared` and
`ai_council_proto`: nothing could tell the claim from the code. A package has no image of
its own, but whoever installs it gets only what it declares.

## What this does NOT do, and each limit was measured rather than reasoned about

* **Third-party imports are out of scope.** They are the sibling convention
  `declare-third-party-deps-in-service-local-pyproject-toml`. This one covers ONLY
  workspace members, because those are the ones the shared venv makes invisible.
* **It reads the source text, not the import graph.** A module reached through
  `importlib.import_module(name)` or a plugin entry point is not seen.
* **A declared dep is not a check that the dep is USED.** Over-declaring costs image
  size, and this gate says nothing about it.
* **Extras are treated as declared.** `claude-bridge` puts `ai-council-shared` in its
  `service` extra deliberately (runner-core stays slim for developer VMs), and the
  image that needs it installs that extra. Requiring the base list would fail correct
  work — which is how a gate gets edited until it fails nothing.

## Four corrections to this file's own instrument, on one tree, in one sitting

Recorded because each returned a confident number and three of them were wrong in the
direction that manufactures work:

    93 violations   `own` derived from the DIRECTORY name, so `orchestrator` was
                    reported importing its own `orchestrator_service` 89 times
     4 violations   own modules read from the package, but deps read only from
                    `[project].dependencies`
     0 violations   `[project.optional-dependencies]` included — the tree is clean

A zero from a check nobody has seen fail is worth nothing, so the positive case below is
CONSTRUCTED: a synthetic two-package tree whose importer declares nothing.
"""
from __future__ import annotations

import re
import tomllib
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[3]
_IMPORT = re.compile(r"^\s*(?:from|import)\s+([a-z_][a-z0-9_]*)", re.MULTILINE)

#: Below this the walk found nothing and every assertion under it is vacuous.
_MIN_SERVICES = 15
_MIN_MODULES = 20


def _module_names(package_dir: Path) -> set[str]:
    """The import names a package actually exposes — NOT its directory name.

    `telemetry-service` ships `ai_council_telemetry`, and deriving the name from the
    directory is what produced this file's 89 false positives.
    """
    src = package_dir / "src"
    if not src.is_dir():
        return set()
    return {d.name for d in src.iterdir() if d.is_dir() and (d / "__init__.py").exists()}


def _declared_distributions(pyproject: Path) -> set[str]:
    """Every distribution the package declares, extras included.

    Extras count: a service whose image installs `pkg[extra]` has legitimately declared
    what that extra brings.
    """
    project = tomllib.loads(pyproject.read_text(encoding="utf-8")).get("project", {})
    raw = list(project.get("dependencies", []))
    for extra in project.get("optional-dependencies", {}).values():
        raw += list(extra)
    return {re.split(r"[<>=!\[ ]", spec.strip())[0] for spec in raw}


def _workspace() -> tuple[dict[str, set[str]], dict[str, str]]:
    """(distribution -> modules it ships, module -> the distribution that ships it)."""
    dist_to_modules: dict[str, set[str]] = {}
    module_to_dist: dict[str, str] = {}
    for base in ("services", "packages"):
        if not (_REPO / base).is_dir():
            continue
        for package in sorted((_REPO / base).iterdir()):
            pyproject = package / "pyproject.toml"
            if not pyproject.exists():
                continue
            name = tomllib.loads(pyproject.read_text(encoding="utf-8")).get("project", {}).get("name", "")
            modules = _module_names(package)
            if not name:
                continue
            dist_to_modules[name] = modules
            for module in modules:
                module_to_dist[module] = name
    return dist_to_modules, module_to_dist


def undeclared_imports(repo: Path) -> list[tuple[str, str, str, str]]:
    """(member, file, imported module, distribution that would supply it), services and packages alike."""
    dist_to_modules, module_to_dist = _workspace()
    found: list[tuple[str, str, str, str]] = []
    members = sorted(p for base in ("services", "packages") if (repo / base).is_dir() for p in (repo / base).iterdir())
    for member in members:
        pyproject = member / "pyproject.toml"
        src = member / "src"
        if not (pyproject.exists() and src.is_dir()):
            continue
        allowed = _module_names(member)
        for dist in _declared_distributions(pyproject):
            allowed |= dist_to_modules.get(dist, set())
        for path in sorted(src.rglob("*.py")):
            text = path.read_text(encoding="utf-8", errors="ignore")
            for match in _IMPORT.finditer(text):
                module = match.group(1)
                if module in module_to_dist and module not in allowed:
                    found.append(
                        (member.name, str(path.relative_to(repo)), module, module_to_dist[module]),
                    )
    return found


def test_the_walk_reaches_the_repository_at_all() -> None:
    """An empty walk answers every question below with a confident nothing."""
    dist_to_modules, module_to_dist = _workspace()
    services = [p for p in (_REPO / "services").iterdir() if (p / "pyproject.toml").exists()]
    assert len(services) >= _MIN_SERVICES, f"only {len(services)} services found — the walk is broken"
    assert len(module_to_dist) >= _MIN_MODULES, (
        f"only {len(module_to_dist)} workspace modules found — the module map is broken"
    )
    # The directory name is NOT the module name for at least one member; if that stops
    # being true the 89-false-positive shape becomes untestable from this tree.
    assert any(
        dist.replace("-", "_") not in modules
        for dist, modules in dist_to_modules.items()
        if modules
    ), "no member whose directory name differs from its module — the naive derivation looks correct"


def test_no_member_imports_a_workspace_package_it_does_not_declare() -> None:
    violations = undeclared_imports(_REPO)
    assert not violations, "\n".join(
        f"{member}: {path} imports `{module}` — add `{dist}` to {member}'s pyproject"
        for member, path, module, dist in violations
    )


@pytest.mark.parametrize("base", ["services", "packages"])
def test_the_check_finds_an_undeclared_import_when_there_is_one(tmp_path: Path, base: str) -> None:
    """The tree is clean, so the positive case is built rather than found — for an importer
    that is a service and for one that is a package.

    Without this the assertion above would pass identically with the predicate inverted, and
    without the `packages` leg the walk could drop packages again and stay green.
    """
    (tmp_path / "packages" / "shared-thing" / "src" / "shared_thing").mkdir(parents=True)
    (tmp_path / "packages" / "shared-thing" / "src" / "shared_thing" / "__init__.py").touch()
    (tmp_path / "packages" / "shared-thing" / "pyproject.toml").write_text(
        '[project]\nname = "shared-thing"\nversion = "0"\n', encoding="utf-8",
    )
    svc = tmp_path / base / "needy" / "src" / "needy_service"
    svc.mkdir(parents=True)
    (svc / "__init__.py").touch()
    (svc / "uses_it.py").write_text("from shared_thing import Widget\n", encoding="utf-8")
    (tmp_path / base / "needy" / "pyproject.toml").write_text(
        '[project]\nname = "needy"\nversion = "0"\ndependencies = ["structlog>=25"]\n',
        encoding="utf-8",
    )

    global _REPO  # noqa: PLW0603 — the walk is repo-rooted; point it at the fixture
    real, _REPO = _REPO, tmp_path
    try:
        found = undeclared_imports(tmp_path)
    finally:
        _REPO = real

    assert [(s, m, d) for s, _, m, d in found] == [("needy", "shared_thing", "shared-thing")]


@pytest.mark.parametrize("extra_declares", [True, False])
def test_an_extra_counts_as_a_declaration(tmp_path: Path, *, extra_declares: bool) -> None:
    """`claude-bridge` puts a workspace dep in an extra on purpose — that must pass.

    The `False` leg is the control: with the same tree and the declaration removed, the
    same walk must report the import. Without it, "extras count" could be implemented as
    "nothing is ever reported".
    """
    (tmp_path / "packages" / "shared-thing" / "src" / "shared_thing").mkdir(parents=True)
    (tmp_path / "packages" / "shared-thing" / "src" / "shared_thing" / "__init__.py").touch()
    (tmp_path / "packages" / "shared-thing" / "pyproject.toml").write_text(
        '[project]\nname = "shared-thing"\nversion = "0"\n', encoding="utf-8",
    )
    svc = tmp_path / "services" / "needy" / "src" / "needy_service"
    svc.mkdir(parents=True)
    (svc / "__init__.py").touch()
    (svc / "uses_it.py").write_text("from shared_thing import Widget\n", encoding="utf-8")
    extra = '\n[project.optional-dependencies]\nservice = ["shared-thing"]\n' if extra_declares else ""
    (tmp_path / "services" / "needy" / "pyproject.toml").write_text(
        f'[project]\nname = "needy"\nversion = "0"\ndependencies = []\n{extra}',
        encoding="utf-8",
    )

    global _REPO  # noqa: PLW0603
    real, _REPO = _REPO, tmp_path
    try:
        found = undeclared_imports(tmp_path)
    finally:
        _REPO = real

    assert bool(found) is not extra_declares
