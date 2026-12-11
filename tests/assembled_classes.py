"""The first-party classes and modules a service class is assembled from (RF-D1 mixins).

``StateRepository``, ``StateServiceImpl``, ``GraphServiceImpl`` and ``TelemetryRepository`` are
each built from mixins in modules of their own package. A gate that judges such a class by reading
ONE file stops seeing a method the day it moves into a mixin, and stays green. These helpers give a gate the whole
assembly instead, read off the class's method resolution order, so the next move needs no edit
of the gate.

"First party" is the class's own top-level package (``graph_service.``, ``state_service.``,
``ai_council_telemetry.``): the generated service base and anything imported from another package
are not part of the assembly.
Modules are the IMPORTED ones, so a gate reading them sees a copy of the package put first on
``PYTHONPATH`` — the mutation runs of the RF program depend on that.
"""

from __future__ import annotations

import sys
from types import ModuleType


def first_party_prefix(cls: type) -> str:
    """``"graph_service."`` for a class defined anywhere in ``graph_service``."""
    return cls.__module__.split(".", 1)[0] + "."


def first_party_bases(cls: type) -> list[type]:
    """The class's own-package bases, in method resolution order (the class itself excluded)."""
    prefix = first_party_prefix(cls)
    return [c for c in cls.__mro__[1:] if c.__module__.startswith(prefix)]


def assembly_modules(cls: type) -> list[ModuleType]:
    """The modules that define the class and its own-package bases, each once, class's own first."""
    seen: dict[str, ModuleType] = {}
    for c in (cls, *first_party_bases(cls)):
        seen.setdefault(c.__module__, sys.modules[c.__module__])
    return list(seen.values())
