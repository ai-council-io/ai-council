"""The workflow and activity modules THIS build's orchestrator worker runs — the population of its gates.

The orchestrator's gates (budgets and deadlines, fail-fast on nondeterminism, decoded types in the
sandbox, out-of-band dispatch, the cause in a record a person reads, registration, no activity
reaching a workflow, bounded subprocess waits) judge every workflow and activity the worker runs.
Read off the open packages alone, they stop seeing a workflow the moment a build's extension
carries it (ADR-230): the code is unchanged, and nothing judges it any more.

So the population is the build's: the modules of the open ``orchestrator_service.workflows`` and
``activities`` packages, plus the module of every workflow and activity the build's extension
adds. The extension is found exactly as ``main.main`` finds it, through
``ai_council_shared.extensions.load_extension``; this module names no extension. Where none is
installed, the population is the open one.

What it does not see: a module of an extension that registers neither a workflow nor an
activity (the worker does not run it either). The schedule walk reads the open ``main`` and the
packages of the extension's own modules, so a schedule an extension creates from somewhere else
is not found.
"""

from __future__ import annotations

import importlib
import inspect
import pkgutil
from collections.abc import Iterable
from functools import cache
from pathlib import Path
from types import ModuleType

import orchestrator_service.activities as open_activities
import orchestrator_service.workflows as open_workflows
from ai_council_shared.extensions import load_extension
from orchestrator_service.extension import OrchestratorExtension

OPEN_PACKAGE = "orchestrator_service"


@cache
def extension() -> OrchestratorExtension:
    """The build's extension, found the way the service finds it."""
    return load_extension(OPEN_PACKAGE, OrchestratorExtension)


def _package_modules(package: ModuleType) -> list[ModuleType]:
    return [
        importlib.import_module(f"{package.__name__}.{info.name}")
        for info in pkgutil.iter_modules(package.__path__)
    ]


def _modules_of(objects: Iterable[object]) -> list[ModuleType]:
    found: dict[str, ModuleType] = {}
    for obj in objects:
        module = inspect.getmodule(obj)
        assert module is not None, f"{obj!r} has no module, so no gate can read its source"
        found[module.__name__] = module
    return list(found.values())


def _merged(*groups: Iterable[ModuleType]) -> tuple[ModuleType, ...]:
    found: dict[str, ModuleType] = {}
    for group in groups:
        for module in group:
            found.setdefault(module.__name__, module)
    return tuple(found[name] for name in sorted(found))


def workflow_modules() -> tuple[ModuleType, ...]:
    """Every module of the open workflow package, and the module of each extension workflow."""
    return _merged(_package_modules(open_workflows), _modules_of(extension().workflows()))


def activity_modules() -> tuple[ModuleType, ...]:
    """Every module of the open activity package, and the module of each extension activity."""
    return _merged(_package_modules(open_activities), _modules_of(extension().activities()))


def extension_workflows() -> tuple[type, ...]:
    return tuple(extension().workflows())


def extension_activities() -> tuple[object, ...]:
    return tuple(extension().activities())


def is_open(module: ModuleType) -> bool:
    return module.__name__ == OPEN_PACKAGE or module.__name__.startswith(OPEN_PACKAGE + ".")


def extension_package_roots() -> tuple[Path, ...]:
    """The top-level package directory of every extension module the worker runs."""
    roots: dict[str, Path] = {}
    for module in (*workflow_modules(), *activity_modules()):
        if is_open(module):
            continue
        top = importlib.import_module(module.__name__.split(".", 1)[0])
        roots[top.__name__] = Path(inspect.getsourcefile(top) or "").parent
    return tuple(roots[name] for name in sorted(roots))


def schedule_modules() -> tuple[ModuleType, ...]:
    """Where the build puts workflows on a schedule: the open ``main`` and every extension module."""
    import orchestrator_service.main as open_main  # read for its source; importing it starts nothing

    extension_modules: list[ModuleType] = []
    for root in extension_package_roots():
        top = importlib.import_module(root.name)
        extension_modules.append(top)
        extension_modules.extend(
            importlib.import_module(info.name)
            for info in pkgutil.walk_packages(top.__path__, prefix=f"{top.__name__}.")
        )
    return _merged([open_main], extension_modules)


def source_path(module: ModuleType) -> Path:
    """The file a module was imported from — a copy first on ``PYTHONPATH`` is the one read."""
    found = inspect.getsourcefile(module)
    assert found is not None, f"{module.__name__} has no source file, so no gate can read it"
    return Path(found)


def label(module: ModuleType) -> str:
    """How a failure names a module: its file name when open (as the gates always did), else its full name."""
    return source_path(module).name if is_open(module) else module.__name__
