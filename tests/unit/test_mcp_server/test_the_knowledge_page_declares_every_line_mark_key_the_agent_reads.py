"""The Knowledge page is a reader of HK-D25's two states too, beside the agent (rule 8).

mcp-server's `tools/line_marks` tells an agent that an entry's writer's branch was not measured and that an
entry is held — from the keys graph-service puts on the entry. The Knowledge page draws the same two states
for a person from the same keys, on its listing row (`KnowledgeItem`) and its entry panel
(`KnowledgeDetail`) in `ui/src/types/api.ts`. A key the page's types do not declare is a mark the agent is
told and the person is not.

The population is read off the agent's renderers, not listed here (`Correctness must not depend on a
hand-maintained registry`): every `entry.get("…")` / `entry["…"]` in `line_marks`'s functions must be
declared on both interfaces.

What this does not see: whether the page READS a declared key — held by the page's own tests
(`ui/src/features/knowledge/components/LineMarks.test.tsx`).

WHAT TURNS IT RED: a key the agent's line marks turn on that either page type does not declare; a renderer
that reads the entry through a name other than `entry`.
"""

from __future__ import annotations

import ast
import inspect
import re
from pathlib import Path

from mcp_server.tools import line_marks

REPO = Path(__file__).resolve().parents[3]
API_TYPES = REPO / "ui" / "src" / "types" / "api.ts"
PAGE_TYPES = ("KnowledgeItem", "KnowledgeDetail")


def _renderers() -> list[object]:
    """Every function `line_marks` defines — a new one is measured without being named here."""
    return [
        fn for _, fn in inspect.getmembers(line_marks, inspect.isfunction)
        if fn.__module__ == line_marks.__name__
    ]


def _entry_keys() -> set[str]:
    keys: set[str] = set()
    unplaced: list[str] = []
    for fn in _renderers():
        for node in ast.walk(ast.parse(inspect.getsource(fn))):  # type: ignore[arg-type]
            receiver: ast.expr | None = None
            key: object = None
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "get":
                receiver, key = node.func.value, node.args[0].value if node.args and isinstance(
                    node.args[0], ast.Constant) else None
            elif isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant):
                receiver, key = node.value, node.slice.value
            if receiver is None or not isinstance(key, str):
                continue
            if isinstance(receiver, ast.Name) and receiver.id == "entry":
                keys.add(key)
            else:
                unplaced.append(f"{fn.__name__}: {ast.unparse(receiver)}[{key!r}]")  # type: ignore[attr-defined]
    assert not unplaced, f"line_marks reads a key off an object this test cannot place on a page type: {unplaced}"
    return keys


def _type_files() -> dict[str, str]:
    """Every file of the page's type catalog, by name — a base interface lives in its own module."""
    return {path.name: path.read_text(encoding="utf-8") for path in API_TYPES.parent.glob("*.ts")}


def _imports_of(text: str) -> dict[str, str]:
    """Local type name -> the file it is imported from, inside the same catalog."""
    found: dict[str, str] = {}
    for match in re.finditer(r"import(?: type)?\s*\{([^}]+)\}\s*from\s*['\"]\./([\w.-]+)['\"]", text):
        for part in match.group(1).split(","):
            found[part.split(" as ")[-1].strip()] = f"{match.group(2)}.ts"
    return found


def _declared(interface: str) -> set[str]:
    """The keys an interface declares, its `extends` bases included, across the type catalog.

    The panel's type carries a base (`KnowledgeDetail extends LineTextsCarried`), which lives in
    its own file; a key declared on the base is declared on the page, and a parser that read one
    interface in one file would call that key missing.
    """
    files = _type_files()
    keys: set[str] = set()
    pending, seen = [(interface, API_TYPES.name)], set()
    while pending:
        name, filename = pending.pop()
        if (name, filename) in seen:
            continue
        seen.add((name, filename))
        text = files[filename]
        found = re.search(
            rf"^export interface {name}(?: extends ([^{{]+))? \{{\n(.*?)^\}}",
            text,
            re.MULTILINE | re.DOTALL,
        )
        assert found, f"ui/src/types/{filename} declares no `export interface {name}`"
        if found.group(1):
            imported = _imports_of(text)
            for part in found.group(1).split(","):
                base = part.split("<")[0].strip()
                pending.append((base, imported.get(base, filename)))
        keys |= set(re.findall(r"^  (\w+)\??:", found.group(2), re.MULTILINE))
    return keys


def test_the_renderers_read_both_states() -> None:
    """The control: a walk that found nothing would pass every declaration below."""
    assert {"line_unmeasured", "held_reason", "held_lines"} <= _entry_keys()


def test_every_key_the_agent_is_told_line_marks_from_is_declared_on_the_page() -> None:
    keys = _entry_keys()
    missing = {
        page_type: sorted(keys - _declared(page_type)) for page_type in PAGE_TYPES if keys - _declared(page_type)
    }
    assert not missing, (
        "the agent's line marks turn on keys the Knowledge page's types do not declare, so the page cannot "
        f"say what the agent is told (HK-D25 rule 8, `{API_TYPES.relative_to(REPO)}`): {missing}"
    )
