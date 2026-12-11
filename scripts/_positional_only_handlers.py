#!/usr/bin/env python3
"""Declare generated ``*ServiceBase`` handler parameters positional-only.

See ``scripts/gen-proto.sh`` for the rationale. Idempotent — safe to re-run on
an already-patched tree.

## What this does NOT do

It does not touch the ``*ServiceStub`` classes, and that exclusion is the whole
safety of the pass: a stub is OUR call site, and callers there do pass the
request by keyword. It also leaves the ``__rpc_*`` dispatchers alone — nothing
overrides them, so there is nothing to make compatible.

## Why the edit is true rather than convenient

betterproto's own dispatcher calls the handler POSITIONALLY::

    async def __rpc_upsert_node(self, stream) -> None:
        request = await stream.recv_message()
        response = await self.upsert_node(request)     # <- positional, always

so the parameter's NAME was never part of the contract. Saying so in the
signature is what lets a servicer call its argument ``request`` — which every
one of them does — without pyright reading the rename as a narrowed override.

Measured with a control before this pass was written (three-file probe,
pyright 1.1.x, ``typeCheckingMode: standard``)::

    base names the param, override renames it           -> reported
    base positional-only, override renames it           -> silent
    base positional-only, override returns a WRONG TYPE -> STILL reported

The third row is the reason this is not a suppression: the diagnostic keeps
its power over return types and arity, which is what it is actually for.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

#: The dispatcher's own parameter. Not a handler argument, and nothing
#: overrides these methods, so there is nothing to make compatible.
_DISPATCHER_PARAM = "stream"


def _service_bases(tree: ast.Module) -> list[ast.ClassDef]:
    """Generated service base classes — derived from the tree, never listed.

    A hand-maintained list of service names is exactly the registry that goes
    stale on the day a service is added, and the staleness would be silent:
    the missing class simply keeps its warnings.
    """
    found: list[ast.ClassDef] = []
    for node in tree.body:
        if not isinstance(node, ast.ClassDef):
            continue
        if any(isinstance(b, ast.Name) and b.id == "ServiceBase" for b in node.bases):
            found.append(node)
    return found


def _handlers(cls: ast.ClassDef) -> list[ast.arg]:
    """The one request argument of every handler that has exactly `self` and it."""
    args: list[ast.arg] = []
    for node in cls.body:
        if not isinstance(node, ast.AsyncFunctionDef):
            continue
        spec = node.args
        if spec.posonlyargs or spec.vararg or spec.kwonlyargs or spec.kwarg:
            continue
        if len(spec.args) != 2 or spec.args[0].arg != "self":
            continue
        request = spec.args[1]
        if request.arg == _DISPATCHER_PARAM:
            continue
        args.append(request)
    return args


def patch_file(path: Path) -> int:
    source = path.read_text()
    if "ServiceBase" not in source:
        return 0
    try:
        tree = ast.parse(source)
    except SyntaxError:  # pragma: no cover - a generated file that will not import
        print(f"  cannot parse {path}", file=sys.stderr)
        return 0

    lines = source.splitlines(keepends=True)
    #: Offset of the first character of each line, so an (lineno, col) from the
    #: AST becomes an index into the source string.
    starts: list[int] = []
    running = 0
    for line in lines:
        starts.append(running)
        running += len(line)

    cuts: list[int] = []
    for cls in _service_bases(tree):
        for request in _handlers(cls):
            end = request.end_lineno, request.end_col_offset
            if end[0] is None or end[1] is None:  # pragma: no cover
                continue
            cuts.append(starts[end[0] - 1] + end[1])

    if not cuts:
        return 0

    # Right to left, so each insertion leaves the earlier offsets valid.
    patched = source
    for cut in sorted(cuts, reverse=True):
        patched = patched[:cut] + ", /" + patched[cut:]
    if patched == source:
        return 0
    path.write_text(patched)
    return len(cuts)


def main(target_dir: str) -> int:
    root = Path(target_dir)
    if not root.exists():
        print(f"target dir not found: {root}", file=sys.stderr)
        return 1
    handlers = 0
    files = 0
    for py in sorted(root.rglob("*.py")):
        n = patch_file(py)
        if n:
            files += 1
            handlers += n
    print(f"[positional-only-handlers] {handlers} handler(s) in {files} file(s) under {root}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "."))
