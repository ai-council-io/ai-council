"""Shared L3 metrics helpers for the C#/C++/C plugins."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ai_council_plugins.context import NodeData


def avg_complexity(methods: list[NodeData]) -> float:
    """Average cyclomatic complexity across a class's methods."""
    if not methods:
        return 0.0
    total = sum(m.properties.get("cyclomatic_complexity", 1) for m in methods)
    return round(total / len(methods), 2)


def is_get_set_accessor(name: str, cyclomatic: int, loc: int) -> bool:
    """Heuristic accessor detection for Get*/Set* style methods.

    A method is an accessor when its name starts with get/set (any case) and
    it is trivial (cyclomatic == 1, body <= 3 effective lines).

    What it cannot tell: a getter of a field from a getter of a constant — both are a `get` name
    and one line. Java adds that check (`java.py::_reads_or_writes_a_field`), because there every
    SPI factory's `@Override getId() { return "…"; }` otherwise reads as data; C#, Kotlin, C and C++
    still judge by name and size alone.
    """
    lowered = name.lower()
    if lowered.startswith(("get", "set")) and len(name) > 3:
        return cyclomatic == 1 and loc <= 3
    return False
