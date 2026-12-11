"""Nothing the hooks ship starts Python, and the delivery instrument runs on the oldest python3 it meets.

On a person's machine there is only the agent and git (HK invariant 5): the hooks are the program
(`council-hooks`), the installer is a loader that starts no interpreter, and the archive carries no
`.py` (`tests/unit/test_distribution/test_hooks_tarball_covers_registrations.py`). What is held here
is the other road Python could take onto the machine — a program embedded in a shipped shell script
(`python3 … <<'PY' … PY`). Found 2026-11-18 on the owner's Mac (python 3.9.6): such a program in the
installer defined `-> bool | None` and died with TypeError, and no file gate could see it, because
it was not a file.

The delivery instrument (`scripts/internal/delivery_audit.py`) is not shipped, and still runs on a
foreign host: it is streamed over ssh into `python3 -` there, so it keeps to 3.9 (macOS's), while
the repository targets 3.11 (ruff `target-version`). Two checks, each for what the other cannot see:

* the file PARSES as 3.9 (`ast.parse(..., feature_version=(3, 9))`) — `match`, parenthesised
  context managers, `except*`;
* in a module that does not postpone annotations (`from __future__ import annotations`), no
  EVALUATED annotation uses `X | Y` — valid 3.9 syntax that raises `TypeError` when the `def` runs.

What it does not see: a `|` between types outside an annotation (`isinstance(x, int | str)`), and
anything the standard library added after 3.9 (`zip(strict=True)`). Only a 3.9 interpreter would.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
AUDIT = REPO / "scripts" / "internal" / "delivery_audit.py"
#: What the hooks archive carries from the tree as scripts: the loader and the hook package.
SHIPPED_SCRIPTS = [REPO / "scripts" / "install-hooks.sh", *sorted((REPO / "scripts" / "hooks").rglob("*.sh"))]


def _postponed(tree: ast.Module) -> bool:
    return any(
        isinstance(node, ast.ImportFrom) and node.module == "__future__"
        and any(alias.name == "annotations" for alias in node.names)
        for node in tree.body
    )


def _evaluated_annotations(tree: ast.Module) -> list[ast.expr]:
    """Annotations Python evaluates at definition time: every function's arguments and return, and
    module- or class-level variable annotations. A local variable's annotation is never evaluated."""
    found: list[ast.expr] = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            args = node.args
            for arg in [*args.posonlyargs, *args.args, *args.kwonlyargs, args.vararg, args.kwarg]:
                if arg is not None and arg.annotation is not None:
                    found.append(arg.annotation)
            if node.returns is not None:
                found.append(node.returns)
    for scope in [tree, *(n for n in ast.walk(tree) if isinstance(n, ast.ClassDef))]:
        found.extend(n.annotation for n in scope.body if isinstance(n, ast.AnnAssign))
    return found


def _unions(annotation: ast.expr) -> bool:
    return any(isinstance(n, ast.BinOp) and isinstance(n.op, ast.BitOr) for n in ast.walk(annotation))


def _starts_python(script: Path, root: Path = REPO) -> list[str]:
    """The lines of ``script`` that start a Python interpreter; a comment may name one."""
    lines = script.read_text(encoding="utf-8").splitlines()
    return [f"{script.relative_to(root)}:{n}: {line.strip()}" for n, line in enumerate(lines, 1)
            if not line.lstrip().startswith("#") and re.search(r"\bpython3?\b", line)]


def test_nothing_the_hooks_ship_starts_python() -> None:
    assert SHIPPED_SCRIPTS[0].is_file() and len(SHIPPED_SCRIPTS) > 1, f"control: the population: {SHIPPED_SCRIPTS}"
    started = [hit for script in SHIPPED_SCRIPTS for hit in _starts_python(script)]
    assert not started, started


def test_the_check_sees_a_script_that_starts_python(tmp_path: Path) -> None:
    """The control for the check above: a heredoc program and a plain call are seen, a comment is not."""
    script = tmp_path / "probe.sh"
    script.write_text("#!/bin/sh\n# python3 is named here only\npython3 - <<'PY'\nprint(1)\nPY\nx=$(python -c 1)\n",
                      encoding="utf-8")
    hits = [line.split(": ", 1)[1] for line in _starts_python(script, tmp_path)]
    assert hits == ["python3 - <<'PY'", "x=$(python -c 1)"], hits


def test_the_audit_parses_as_the_floor_python() -> None:
    ast.parse(AUDIT.read_text(encoding="utf-8"), filename=str(AUDIT), feature_version=(3, 9))


def test_no_evaluated_annotation_of_the_audit_needs_3_10() -> None:
    tree = ast.parse(AUDIT.read_text(encoding="utf-8"), filename=str(AUDIT))
    if _postponed(tree):
        return
    bad = [f"line {a.lineno}: {ast.unparse(a)}" for a in _evaluated_annotations(tree) if _unions(a)]
    assert not bad, (
        f"{AUDIT.name} evaluates `X | Y` annotations, which raise TypeError on python 3.9. "
        "Add `from __future__ import annotations`:\n  " + "\n  ".join(bad)
    )


def test_the_check_sees_the_construct() -> None:
    """The control: an unpostponed union is caught, a postponed one and a local one are not."""
    caught = ast.parse("def f(x: str) -> dict[str, str] | None:\n    y: int | None = None\n")
    assert [ast.unparse(a) for a in _evaluated_annotations(caught) if _unions(a)] == ["dict[str, str] | None"]
    assert _postponed(ast.parse("from __future__ import annotations\ndef f() -> int | None: ...\n"))
