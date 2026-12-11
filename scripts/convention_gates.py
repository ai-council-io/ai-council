#!/usr/bin/env python3
"""Which project conventions have something that ENFORCES them, and which do not.

## Why this exists

On 2026-08-23 two instruments were built to answer that question and both failed, in both
directions:

* **forward** — a convention naming a test path in its own description: 18 of 66. It gave
  false credit (a convention counted as guarded because its gate covers ONE instance of the
  class) and false misses (a real gate the convention never mentions).
* **reverse** — a test naming a convention: 8, of which 7 were fixtures — stub conventions
  fed to a handler under test, not gates at all.

The two overlapped in almost nothing. That is not a discrepancy to reconcile; it is proof
that neither measured the thing. The true count was unknown in both directions.

Both missed the strongest gate in the repository — the KB-first gate (`kb-gate.sh` then, the hook
program's `kb-gate` since HK-3.2), which REFUSES the tool call
for `knowledge-base-first` — because both searched `tests/`. Enforcement is not only tests: a
test runs after the line is written, a refusing hook runs at the moment of the action, and for
rules about behaviour only the second can work.

## The mechanism

A gate declares the rule it enforces, in itself:

    ENFORCES = ("a-metric-that-cannot-be-computed-says-so-and-never-reports-zero",)   # python
    # ENFORCES: <slug>                                                                # shell
    //! ENFORCES: knowledge-base-first-never-read-code-before-reading-the-kb          # the program

Written by whoever already knows why the gate exists, at the moment they write it. It is not
a central registry — nothing lists the gates, they are discovered by scanning — so the failure
mode of forgetting one degrades to the state before this file existed, never worse.

## What it cannot tell you

Whether a gate covers the CLASS a rule describes or a single instance of it. That is not
mechanically decidable, and a declaration does not make it so. A slug here is a claim by the
gate's author, checkable only by reading — but it is at least a claim that can be found.
"""
from __future__ import annotations

import argparse
import ast
import json
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent

#: Where a gate can live. Deliberately not just `tests/` — that assumption is what made both
#: earlier instruments miss the one gate that refuses rather than reports.
SEARCH = (("tests", "*.py"), ("scripts", "*.sh"), ("scripts", "*.py"), ("council-hooks/src", "*.rs"))

SHELL_DECL = re.compile(r"^#\s*ENFORCES:\s*(\S+)\s*$", re.M)
#: A comment of the hook program's (`//`, `///` or `//!`), where its refusing hooks live.
RUST_DECL = re.compile(r"^\s*//[/!]?\s*ENFORCES:\s*(\S+)\s*$", re.M)
SLUG_OK = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


def _python_declarations(path: Path) -> list[str]:
    """Read `ENFORCES` from the module WITHOUT importing it.

    Parsed rather than imported on purpose: importing a test module runs its imports, and
    `mcp_server.server` is the standing example of an import that MUTATES global state — it
    strips tools from the registry. A reporting tool must not change what it reports on.
    """
    try:
        tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
    except SyntaxError:
        return []
    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        names = [t.id for t in node.targets if isinstance(t, ast.Name)]
        if "ENFORCES" not in names or not isinstance(node.value, ast.Tuple | ast.List):
            continue
        return [e.value for e in node.value.elts
                if isinstance(e, ast.Constant) and isinstance(e.value, str)]
    return []


def discover(repo: Path = REPO) -> dict[str, list[str]]:
    """slug -> the gates that declare they enforce it."""
    found: dict[str, list[str]] = {}
    for sub, glob in SEARCH:
        for path in sorted((repo / sub).rglob(glob)):
            if "__pycache__" in path.parts or ".venv" in path.parts:
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
            slugs = (SHELL_DECL.findall(text) if path.suffix == ".sh"
                     else RUST_DECL.findall(text) if path.suffix == ".rs"
                     else _python_declarations(path))
            for slug in slugs:
                found.setdefault(slug, []).append(str(path.relative_to(repo)))
    return found


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    ap.add_argument(
        "--conventions",
        help="file of live convention slugs, one per line, to report coverage against. "
             "Omitted, only the declarations are listed — the rulebook lives in a runtime "
             "database, not in this repository, so coverage cannot be computed offline.",
    )
    args = ap.parse_args()

    found = discover()
    if args.json:
        print(json.dumps(found, indent=1, sort_keys=True))
        return 0

    print(f"gates declaring a convention: {sum(len(v) for v in found.values())}")
    print(f"distinct conventions covered : {len(found)}\n")
    for slug in sorted(found):
        print(f"  {slug}")
        for g in found[slug]:
            print(f"      {g}")

    if args.conventions:
        live = [ln.strip() for ln in Path(args.conventions).read_text().splitlines()
                if ln.strip()]
        missing = sorted(set(live) - set(found))
        print(f"\nlive conventions: {len(live)}   with a declared gate: {len(live) - len(missing)}")
        print(f"\nno declared gate ({len(missing)}):")
        for slug in missing:
            print(f"  {slug}")
        print(
            "\nNOTE: 'no declared gate' is not 'unenforced'. A gate may exist and not say so "
            "— which is the state this mechanism exists to leave behind, and the state every "
            "gate written before today is still in.",
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
