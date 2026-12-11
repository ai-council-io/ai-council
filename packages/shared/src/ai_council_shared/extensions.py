"""Find a service's paid extension by name (ADR-230).

An open service declares a contract: a class whose own methods are the open behaviour and
which is built with no arguments. A paid build adds a top-level module named
``<service_package>_ee`` holding ``extension`` — an instance of a subclass of that contract.

What this does not do:
- It does not judge what the extension's methods do, only that the object is an instance of
  the contract.
- It trusts the import path of the running process: a module of that name anywhere on it is
  taken as the extension.
"""

from __future__ import annotations

import importlib
import importlib.util
from typing import TypeVar

EXTENSION_SUFFIX = "_ee"
EXTENSION_ATTRIBUTE = "extension"

T = TypeVar("T")


class ExtensionContractError(TypeError):
    """An extension module is installed and does not hold an instance of the service's contract."""


def extension_module_name(service_package: str) -> str:
    """The module a service's extension lives in, e.g. ``authz_service`` → ``authz_service_ee``."""
    return f"{service_package}{EXTENSION_SUFFIX}"


def load_extension(service_package: str, contract: type[T]) -> T:
    """The service's extension, or the contract's own behaviour when no extension is installed.

    An extension that is installed and fails to import, or that does not keep the contract,
    raises: a paid build never starts as an open one.
    """
    name = extension_module_name(service_package)
    # Absence is read from the import path, not from a failed import: an extension missing
    # one of its own dependencies fails with the same ModuleNotFoundError as an absent one.
    if importlib.util.find_spec(name) is None:
        return contract()
    found = getattr(importlib.import_module(name), EXTENSION_ATTRIBUTE, None)
    if not isinstance(found, contract):
        raise ExtensionContractError(
            f"{name}.{EXTENSION_ATTRIBUTE} must be an instance of {contract.__qualname__}, got {found!r}"
        )
    return found
