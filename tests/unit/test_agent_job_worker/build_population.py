"""The modules THIS build's host agent-job worker runs — the population of its gates.

The worker's gates (every job that may be refused a tool can say so; an allowlist binds only under
a checking permission mode) read every module of the worker for a job's ``*_ALLOWED_TOOLS``. Read
off the open package alone, they stop seeing a job the moment a build's extension carries it
(ADR-230): the code is unchanged, and nothing judges it any more.

So the population is the build's: every module of the open ``agent_job_worker`` package, plus every
module of each package an extension activity belongs to. The extension is found exactly as
``main.main`` finds it, through ``ai_council_shared.extensions.load_extension``; this module names
no extension. Where none is installed, the population is the open one.

What it does not see: a package of an extension that registers no activity (the worker does not run
it either).
"""

from __future__ import annotations

import importlib
import inspect
import pkgutil
from functools import cache
from types import ModuleType

import agent_job_worker
from agent_job_worker.extension import AgentJobWorkerExtension
from ai_council_shared.extensions import load_extension

OPEN_PACKAGE = "agent_job_worker"


@cache
def extension() -> AgentJobWorkerExtension:
    """The build's extension, found the way the worker finds it."""
    return load_extension(OPEN_PACKAGE, AgentJobWorkerExtension)


def is_open(module: ModuleType) -> bool:
    return module.__name__ == OPEN_PACKAGE or module.__name__.startswith(OPEN_PACKAGE + ".")


def _walk(package: ModuleType) -> list[ModuleType]:
    return [package] + [
        importlib.import_module(info.name)
        for info in pkgutil.walk_packages(package.__path__, prefix=f"{package.__name__}.")
    ]


def extension_packages() -> tuple[ModuleType, ...]:
    """The top-level package of every activity the build's extension adds."""
    found: dict[str, ModuleType] = {}
    for fn in extension().activities():
        module = inspect.getmodule(fn)
        assert module is not None, f"{fn!r} has no module, so no gate can read its source"
        top = importlib.import_module(module.__name__.split(".", 1)[0])
        found[top.__name__] = top
    return tuple(found[name] for name in sorted(found))


def worker_modules() -> tuple[ModuleType, ...]:
    """Every module of the open worker package and of each extension package, by name."""
    found: dict[str, ModuleType] = {}
    for package in (agent_job_worker, *extension_packages()):
        for module in _walk(package):
            found.setdefault(module.__name__, module)
    return tuple(found[name] for name in sorted(found))
