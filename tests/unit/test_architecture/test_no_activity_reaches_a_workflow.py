"""No orchestrator activity imports a workflow module — directly, inside a function, or through another module.

Workflows run activities, so ``workflows → activities`` is the natural direction. The reverse made
the two packages one cycle (fitness "No cyclic dependencies", RF-3.1). What an activity shares with a
workflow — failure text, a workflow's input, a queue's names, workflow ids — lives in a module of the
package root that imports neither (``failure_messages``, ``analysis_request``, ``workflow_ids``).

Why a gate of its own and not the fitness function: L8 judges PACKAGES and drops every cycle in which
one package is a prefix of another (``l8_smells/common.py::_is_parent_child_cycle``), so a path
``activities → <a root module> → workflows`` is invisible to it. This gate judges MODULES and follows
every import a module makes — at the top, inside a function, under ``TYPE_CHECKING``, relative or
absolute — through any module of the package.

The roster is the files of the imported package, read from where the interpreter found it, so a
mutation on a copy put first on ``PYTHONPATH`` is the one judged. The activities a build's extension
adds are judged the same way, against the open workflows and the extension's own workflow modules.
What it does not see: an import spelled as a string (``importlib.import_module(name)``) and a
dependency through another package.
"""

from __future__ import annotations

import ast
import importlib.util
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path

from tests.unit.test_orchestrator.build_population import (
    activity_modules,
    extension_package_roots,
    is_open,
    workflow_modules,
)

_PACKAGE = "orchestrator_service"


def _module_name(root: Path, path: Path) -> str:
    parts = list(path.relative_to(root.parent).with_suffix("").parts)
    if parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


def _imports(module: str, path: Path, known: set[str]) -> set[str]:
    """Every first-party module ``module`` names, wherever in the file the import stands."""
    is_package = path.name == "__init__.py"
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            targets = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = module.split(".") if is_package else module.split(".")[:-1]
                base = base[: len(base) - (node.level - 1)]
                prefix = ".".join([*base, node.module] if node.module else base)
            else:
                prefix = node.module or ""
            targets = [f"{prefix}.{alias.name}" for alias in node.names] + [prefix]
        else:
            continue
        found.update(t for t in targets if t in known)
    return found


def _import_graph(roots: Sequence[Path]) -> dict[str, set[str]]:
    """Module -> the first-party modules it imports, over every file under ``roots``."""
    files = {
        _module_name(root, p): p
        for root in roots
        for p in root.rglob("*.py")
        if "__pycache__" not in p.parts
    }
    known = set(files)
    return {m: _imports(m, p, known) for m, p in files.items()}


def _shortest_paths(
    graph: dict[str, set[str]], starts: Iterable[str], is_workflow: Callable[[str], bool],
) -> dict[str, list[str]]:
    found: dict[str, list[str]] = {}
    for start in sorted(starts):
        chains, seen = [[start]], {start}
        while chains:
            chain = chains.pop(0)
            for target in sorted(graph.get(chain[-1], ())):
                if target in seen:
                    continue
                if is_workflow(target):
                    found[start] = [*chain, target]
                    chains = []
                    break
                seen.add(target)
                chains.append([*chain, target])
    return found


def _in_package(name: str, package: str) -> bool:
    return name == package or name.startswith(package + ".")


def paths_to_workflows(root: Path) -> dict[str, list[str]]:
    """Activity module -> the shortest chain of imports from it to a module of ``workflows``."""
    package = root.name
    graph = _import_graph([root])
    workflows = f"{package}.workflows"
    activities = f"{package}.activities."
    return _shortest_paths(
        graph, (m for m in graph if m.startswith(activities)), lambda m: _in_package(m, workflows),
    )


def extension_paths_to_workflows() -> dict[str, list[str]]:
    """The same question for every activity module the build's extension adds.

    An extension keeps its workflow and its activities in modules of its own naming, so the
    roster comes from what it registers (``build_population``), and a workflow is the open
    ``workflows`` package or any module an extension workflow is defined in.
    """
    open_root = _package_root()
    extension_activity = {m.__name__ for m in activity_modules() if not is_open(m)}
    extension_workflow = {m.__name__ for m in workflow_modules() if not is_open(m)}
    graph = _import_graph([open_root, *extension_package_roots()])
    workflows = f"{open_root.name}.workflows"
    return _shortest_paths(
        graph,
        extension_activity,
        lambda m: _in_package(m, workflows) or m in extension_workflow,
    )


def _package_root() -> Path:
    spec = importlib.util.find_spec(_PACKAGE)
    assert spec is not None and spec.origin, f"{_PACKAGE} is not importable here"
    return Path(spec.origin).parent


def test_no_activity_reaches_a_workflow_module() -> None:
    root = _package_root()
    assert sum(1 for _ in (root / "activities").glob("*.py")) > 10, "the walk found almost no activities"
    found = paths_to_workflows(root)
    assert not found, (
        "these activities reach a workflow module, which makes activities and workflows one cycle: "
        + "; ".join(" -> ".join(chain) for chain in found.values())
        + ". Move what they share into a module of the package root that imports neither package."
    )


def test_no_extension_activity_reaches_a_workflow_module() -> None:
    """The build's extension adds activities beside its workflows; the same cycle is refused there."""
    found = extension_paths_to_workflows()
    assert not found, (
        "these extension activities reach a workflow module: "
        + "; ".join(" -> ".join(chain) for chain in found.values())
        + ". Move what they share into a module that imports neither."
    )


def test_the_walk_finds_a_local_import_and_a_path_through_another_module(tmp_path: Path) -> None:
    """Positive control: a tree whose answers are known before the walk runs."""
    pkg = tmp_path / "pkg"
    for directory in (pkg, pkg / "activities", pkg / "workflows"):
        directory.mkdir()
        (directory / "__init__.py").write_text("")
    (pkg / "workflows" / "run.py").write_text("from pkg.activities import clean\n")
    (pkg / "helper.py").write_text("from pkg.workflows.run import X\n")
    (pkg / "activities" / "local.py").write_text("def f():\n    from ..workflows import run\n")
    (pkg / "activities" / "through.py").write_text("from pkg import helper\n")
    (pkg / "activities" / "typing_only.py").write_text(
        "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    from pkg.workflows.run import X\n",
    )
    (pkg / "activities" / "clean.py").write_text("import os\n")

    found = paths_to_workflows(pkg)

    assert found == {
        "pkg.activities.local": ["pkg.activities.local", "pkg.workflows"],
        "pkg.activities.through": ["pkg.activities.through", "pkg.helper", "pkg.workflows.run"],
        "pkg.activities.typing_only": ["pkg.activities.typing_only", "pkg.workflows.run"],
    }
