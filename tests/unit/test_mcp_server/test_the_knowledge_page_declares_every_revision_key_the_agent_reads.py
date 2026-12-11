"""The Knowledge page is a reader of an entry's revisions too, beside the agent (ADR-233, BR-4.7).

mcp-server's `tools/revision_marks` tells an agent which text of an entry it read — a branch's revision or the
text read by its own address — that another branch's text conflicts with it, and what knowledge review found
about the two. The Knowledge page says the same to a person from the same keys: on its listing row
(`KnowledgeItem`) and entry panel (`KnowledgeDetail`) in `ui/src/types/api.ts`, and review's verdict on
`RevisionConflictReview` in `ui/src/types/knowledge-revisions.ts`. A key the page's types do not declare is a
fact the agent is told and the person is not.

The population is read off the agent's renderers, not listed here (`Correctness must not depend on a
hand-maintained registry`): every `entry.get("…")` / `entry["…"]` and `review.get("…")` in `revision_marks`'s
functions.

What this does not see: whether the page READS a declared key — held by the page's own tests
(`ui/src/features/knowledge/components/RevisionMarks.test.tsx`).

WHAT TURNS IT RED: a key the agent's revision marks turn on that a page type does not declare; a renderer that
reads through a name other than `entry` or `review`.
"""

from __future__ import annotations

import ast
import inspect
import re
from pathlib import Path

from mcp_server.tools import revision_marks

REPO = Path(__file__).resolve().parents[3]
UI_TYPES = REPO / "ui" / "src" / "types"
#: Which page type declares what a receiver in the agent's renderers reads.
RECEIVERS = {
    "entry": (("api.ts", "KnowledgeItem"), ("api.ts", "KnowledgeDetail")),
    "review": (("knowledge-revisions.ts", "RevisionConflictReview"),),
}


def _renderers() -> list[object]:
    """Every function `revision_marks` defines — a new one is measured without being named here."""
    return [
        fn for _, fn in inspect.getmembers(revision_marks, inspect.isfunction)
        if fn.__module__ == revision_marks.__name__
    ]


def _read_keys() -> dict[str, set[str]]:
    keys: dict[str, set[str]] = {name: set() for name in RECEIVERS}
    unplaced: list[str] = []
    for fn in _renderers():
        for node in ast.walk(ast.parse(inspect.getsource(fn))):  # type: ignore[arg-type]
            receiver: ast.expr | None = None
            key: object = None
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "get":
                receiver = node.func.value
                key = node.args[0].value if node.args and isinstance(node.args[0], ast.Constant) else None
            elif isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant):
                receiver, key = node.value, node.slice.value
            if receiver is None or not isinstance(key, str):
                continue
            if isinstance(receiver, ast.Name) and receiver.id in keys:
                keys[receiver.id].add(key)
            else:
                unplaced.append(f"{fn.__name__}: {ast.unparse(receiver)}[{key!r}]")  # type: ignore[attr-defined]
    assert not unplaced, f"revision_marks reads a key off an object this test cannot place on a page type: {unplaced}"
    return keys


def _declared(file: str, interface: str) -> set[str]:
    text = (UI_TYPES / file).read_text(encoding="utf-8")
    found = re.search(
        rf"^export interface {interface}(?: extends [^{{]+)? \{{\n(.*?)^\}}", text, re.MULTILINE | re.DOTALL,
    )
    assert found, f"{UI_TYPES / file} declares no `export interface {interface}`"
    return set(re.findall(r"^  (\w+)\??:", found.group(1), re.MULTILINE))


def test_the_renderers_read_the_conflict_its_verdict_and_the_text_read() -> None:
    """The control: a walk that found nothing would pass every declaration below."""
    keys = _read_keys()
    assert {"revision", "revision_conflict", "revision_conflict_review"} <= keys["entry"]
    assert {"relation", "what", "answered_at"} <= keys["review"]


def test_every_key_the_agent_is_told_revisions_from_is_declared_on_the_page() -> None:
    keys = _read_keys()
    missing = {
        f"{file}:{interface}": sorted(keys[receiver] - _declared(file, interface))
        for receiver, types in RECEIVERS.items()
        for file, interface in types
        if keys[receiver] - _declared(file, interface)
    }
    assert not missing, (
        "the agent's revision marks turn on keys the Knowledge page's types do not declare, so the page cannot "
        f"say what the agent is told (ADR-233, BR-4.7): {missing}"
    )
