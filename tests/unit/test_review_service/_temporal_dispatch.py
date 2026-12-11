"""Which review-service modules dispatch to Temporal — read from the source tree, not listed.

Shared by the two gates over that population: every such module names the wall it hit
(`test_every_temporal_dispatch_names_the_wall_it_hit.py`), and every such module has a test at ten
times the largest measured volume (`test_every_temporal_dispatch_has_a_volume_test.py`). One
derivation for both, so the two cannot disagree about who is in it.
"""

from __future__ import annotations

import ast
from pathlib import Path

import review_service


def dispatching_modules() -> set[str]:
    """Every module under ``review_service`` that calls ``execute_workflow`` or ``start_workflow``."""
    root = Path(review_service.__file__).parent
    found: set[str] = set()
    for path in sorted(root.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in {"execute_workflow", "start_workflow"}
            ):
                relative = path.relative_to(root.parent).with_suffix("")
                found.add(".".join(relative.parts))
    return found
