"""The Knowledge page is a third reader of the claim an agent is told review marks from (KR-42).

graph-service's `claim_delivery.claim_payload` hands every surface one dictionary — a position's label,
its supersessions and its disputes. mcp-server's `formatters.review_marks` (and its twin in the Read
hook) turns it into sentences for an agent; the Knowledge page turns the same dictionary into lines for
a person. Until KR-42 the page's types declared only the supersessions, so the page could not draw an
outdated description, the code diverging, a check on other code or a dispute — the agent was told and
the person was not.

The population is read off the agent's renderer, not listed here (`Correctness must not depend on a
hand-maintained registry`): every key `review_marks`, `review_badge` and their helpers read — a
`.get("…")` or a `["…"]` on the claim, its label, a relation row or the entry — must be declared on the
TypeScript interface that types that object on the page (`ui/src/types/api.ts`, read as text). A
receiver this test cannot place is a failure by name, so a new object read in the renderer has to be
placed before it passes.

What this does not see: whether the page READS a declared key — that is held by the page's own tests
(`ui/src/features/knowledge/lib/review-marks.test.ts`, `ReviewMarks.test.tsx`) — and keys the producer
emits that the agent's renderer does not read (`comparable`, `checked_at`, `line`).

WHAT TURNS IT RED: a key the agent's sentences turn on that the page's types do not declare; a helper
that reads the claim through a name this test does not know.
"""

from __future__ import annotations

import ast
import inspect
import re
from pathlib import Path

from mcp_server.tools import formatters

REPO = Path(__file__).resolve().parents[3]
API_TYPES = REPO / "ui" / "src" / "types" / "api.ts"

#: The renderers whose reads the page must be able to follow: the marks, the badge, and every helper
#: they call to word a mark.
RENDERERS = (
    formatters.review_marks,
    formatters.review_badge,
    formatters._relation_said,  # noqa: SLF001 — the helper is the reader being measured
    formatters._related_name,  # noqa: SLF001
    formatters._review_label_mark,  # noqa: SLF001
    formatters._review_divergence_mark,  # noqa: SLF001
    formatters._review_compared_mark,  # noqa: SLF001
)

#: Which page type types the object a renderer reads under each name. A relation row is spelled three
#: ways in the renderer (`r` in a loop, `relation`, `related` in the helpers).
RECEIVERS = {
    "entry": "KnowledgeItem",
    "claim": "ReviewClaim",
    "label": "ReviewLabel",
    "r": "ReviewRelation",
    "relation": "ReviewRelation",
    "related": "ReviewRelation",
}

#: A read whose receiver is itself a read of one of these keys types to that key's object:
#: `(claim.get("label") or {}).get("kind")` reads the label.
NESTED = {"label": "ReviewLabel", "claim": "ReviewClaim"}


def _receiver(node: ast.expr) -> str | None:
    """The page type of the object a read is made on, or None when this test cannot place it."""
    if isinstance(node, ast.Name):
        return RECEIVERS.get(node.id)
    if isinstance(node, ast.BoolOp):  # `x.get("label") or {}`
        return _receiver(node.values[0])
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "get":
        key = node.args[0] if node.args else None
        if isinstance(key, ast.Constant) and isinstance(key.value, str):
            return NESTED.get(key.value)
    return None


def _read_key(node: ast.AST) -> tuple[ast.expr, str] | None:
    """(receiver, key) of a `.get("key")` or `["key"]` read, or None for anything else."""
    if (
        isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "get"
        and node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str)
    ):
        return node.func.value, node.args[0].value
    if isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant) and isinstance(node.slice.value, str):
        return node.value, node.slice.value
    return None


def _reads() -> dict[str, set[str]]:
    """Every key each page type must declare, read off the renderers' source."""
    reads: dict[str, set[str]] = {}
    unplaced: list[str] = []
    for fn in RENDERERS:
        for node in ast.walk(ast.parse(inspect.getsource(fn).lstrip())):
            found = _read_key(node)
            if found is None:
                continue
            receiver, key = found
            page_type = _receiver(receiver)
            if page_type is None:
                unplaced.append(f"{fn.__name__}: {ast.unparse(receiver)}[{key!r}]")
                continue
            reads.setdefault(page_type, set()).add(key)
    assert not unplaced, (
        "the renderer reads the claim through an object this test cannot place on a page type — add it "
        f"to RECEIVERS or NESTED: {unplaced}"
    )
    return reads


def _declared(interface: str) -> set[str]:
    """The fields `export interface <interface>` declares in the page's types."""
    text = API_TYPES.read_text(encoding="utf-8")
    found = re.search(rf"^export interface {interface} \{{\n(.*?)^\}}", text, re.MULTILINE | re.DOTALL)
    assert found, f"{API_TYPES} declares no `export interface {interface}`"
    return set(re.findall(r"^  (\w+)\??:", found.group(1), re.MULTILINE))


def test_the_renderers_read_every_kind_of_object_the_page_types() -> None:
    """The control: the derivation finds reads on the claim, its label and its relation rows — a walk
    that found nothing would pass every declaration below."""
    reads = _reads()
    assert {"ReviewClaim", "ReviewLabel", "ReviewRelation"} <= set(reads), reads
    assert {"kind", "commit", "divergence", "differs", "pending"} <= reads["ReviewLabel"], reads
    assert {"replaced_by", "replaces", "disputes", "label"} <= reads["ReviewClaim"], reads


def test_every_key_the_agent_is_told_marks_from_is_declared_on_the_page() -> None:
    missing = {
        page_type: sorted(keys - _declared(page_type))
        for page_type, keys in _reads().items()
        if keys - _declared(page_type)
    }
    assert not missing, (
        "the agent's marks turn on keys the Knowledge page's types do not declare, so the page cannot "
        f"draw what the agent is told (KR-42, `{API_TYPES.relative_to(REPO)}`): {missing}"
    )
