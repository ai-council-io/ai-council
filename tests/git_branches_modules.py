"""The modules of ``ai_council_shared.git_branches``, and a monkeypatch that reaches all of them.

A module of the package imports a neighbour's name with ``from … import name``, so each
importer holds a binding of its own. Patching the name on one module leaves the other
bindings pointing at the original: a test that replaces ``spawn_git`` to count processes
then counts nothing and stays green for the wrong reason. ``patch_everywhere`` replaces
every binding of the same object in the package — what one ``setattr`` did while the
package was a single module.

It does not reach importers outside the package (an activity that imported ``run_git``
keeps its own binding), which is also what the single-module patch did.
"""

from __future__ import annotations

import importlib
import pkgutil
from types import ModuleType

import ai_council_shared.git_branches as package
import pytest


def git_branches_modules() -> list[ModuleType]:
    """Every module of the package, derived from the package rather than listed."""
    return [
        importlib.import_module(info.name)
        for info in pkgutil.iter_modules(package.__path__, f"{package.__name__}.")
    ]


def patch_everywhere(monkeypatch: pytest.MonkeyPatch, name: str, value: object) -> None:
    """Replace ``name`` in every module of the package that binds the original object."""
    modules = git_branches_modules()
    owners = [module for module in modules if name in vars(module)]
    assert owners, f"no module of {package.__name__} binds {name!r}"
    originals = {id(vars(module)[name]) for module in owners}
    assert len(originals) == 1, (
        f"{name!r} names different objects in {[m.__name__ for m in owners]} — "
        "patching all of them would not be one patch"
    )
    for module in owners:
        monkeypatch.setattr(module, name, value)
