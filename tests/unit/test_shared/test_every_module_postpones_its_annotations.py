"""Every source module carries ``from __future__ import annotations`` (audit AF-251).

CLAUDE.md requires the line in every file, and until this gate the requirement was
REMEMBERED. One module had drifted out of it — `export/queries.py` — and the drift was not
an oversight: the omission was load-bearing, because eager annotations were the only reason
Temporal's sandbox could resolve `SubgraphExportResult`'s forward references. The eager
binding has since been replaced by a real import of the defining modules (AF-202), so the
line is safe; but nothing would have said so, and nothing would have caught the next module
that drifted the same way.

## Why the check is on the AST and not on the text

The first measurement of this population was made with a substring search and reported
the file as COMPLIANT. Its docstring contains the sentence "this module deliberately omits
``from __future__ import annotations``" — the words were there, the import was not. A text
instrument cannot tell a requirement from prose ABOUT the requirement, and prose explaining
an exemption is exactly where the words appear.

## Why ``__init__.py`` is exempt, as a decision

43 of them lack the line. They re-export names and declare no annotations of their own, so
postponement has nothing to act on. The exemption is stated here rather than left implicit,
because an undocumented omission is indistinguishable from an oversight and the next reader
either "fixes" it or copies it.

## What this does NOT check

That postponement is SAFE for the module — that is a property of who decodes its types, not
of the file. `queries.py` is the standing example: the same line that is required here would
have hung `ApocExportDebouncerWorkflow` before its defining modules were imported into the
sandbox. A module whose annotations cross a Temporal boundary owes that import too, and this
gate cannot see it.
"""

from __future__ import annotations

import ast
import pathlib

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[3]

#: Where our own Python lives. Generated stubs and vendored trees are not ours to judge.
SOURCE_ROOTS = (ROOT / "services", ROOT / "packages")
NOT_OURS = ("proto-gen", "__pycache__", "node_modules", ".venv", "dist")

#: Exempt, and the reason is in the module docstring: they declare no annotations.
EXEMPT_NAME = "__init__.py"


def _is_ours(path: pathlib.Path) -> bool:
    parts = str(path)
    return "/src/" in parts and not any(m in parts for m in NOT_OURS)


def _postpones(path: pathlib.Path) -> bool:
    """True when the module really IMPORTS it — read from the AST, never from the text."""
    try:
        tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
    except SyntaxError:  # pragma: no cover - not a module we can judge
        return True
    return any(
        isinstance(node, ast.ImportFrom)
        and node.module == "__future__"
        and any(alias.name == "annotations" for alias in node.names)
        for node in tree.body
    )


MODULES = sorted(
    p for root in SOURCE_ROOTS for p in root.rglob("*.py")
    if _is_ours(p) and p.name != EXEMPT_NAME
)


#: Every ``.py`` under a ``src/`` tree in those roots, before any judgement of ours is
#: applied. The denominator of the share below.
UNDER_SRC = sorted(
    p for root in SOURCE_ROOTS for p in root.rglob("*.py") if "/src/" in str(p)
)

#: How much of what lives under ``src/`` this gate must still be judging. Measured at
#: 0.87 when written (859 of 984); the floor sits below that and above half.
MIN_SHARE_JUDGED = 0.75


def test_the_walk_found_the_source_tree() -> None:
    """Without this, a walk that matched nothing would make the check below vacuous."""
    assert len(MODULES) >= 400, f"only {len(MODULES)} source modules found"


def test_the_filter_still_admits_most_of_the_source_tree() -> None:
    """A floor catches ZERO and is blind to a half.

    The count above would stay green if the population silently halved — one directory
    added to ``NOT_OURS``, one condition in ``_is_ours`` inverted, and four hundred modules
    stop being judged while every assertion still passes. That is the shape recorded in
    `knowledge/note/6092a0e1…`: a floor answers "did the walk find anything", never "did it
    find what it found yesterday".

    A SHARE answers the second question and needs no maintenance as the repository grows,
    which an absolute number does. It is the filter that is under test here, not the walk.
    """
    assert UNDER_SRC, "no .py files under any src/ tree — the walk itself is broken"
    share = len(MODULES) / len(UNDER_SRC)
    assert share >= MIN_SHARE_JUDGED, (
        f"this gate now judges {len(MODULES)} of {len(UNDER_SRC)} modules under src/ "
        f"({share:.0%}), below the {MIN_SHARE_JUDGED:.0%} floor. Something in NOT_OURS or "
        "_is_ours is excluding far more than the vendored trees and generated stubs it was "
        "written for, and the modules it now skips are checked by nothing."
    )


@pytest.mark.parametrize("module", MODULES, ids=lambda p: str(p.relative_to(ROOT)))
def test_the_module_postpones_its_annotations(module: pathlib.Path) -> None:
    assert _postpones(module), (
        f"{module.relative_to(ROOT)} does not import `from __future__ import annotations`. "
        "CLAUDE.md requires it in every file; a module whose annotations are eagerly bound "
        "behaves differently under `get_type_hints`, and the difference is invisible until "
        "something decodes its types across a boundary."
    )
