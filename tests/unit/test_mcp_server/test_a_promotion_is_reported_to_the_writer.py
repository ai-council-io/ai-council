"""AF-36: the writer is told when their write promoted a machine draft.

graph-service sets ``promoted_from_provisional`` on the promotion branch and comments that
the writer "needs to know their entry left the provisional layer". Nothing read it — measured
2026-08-26: zero occurrences across mcp-server, api-gateway, rag-service, proto and ui. The
same file's own comment names the sibling ``promoted_at`` as "the cautionary tale — written
since AM-6.2, returned by no query, rendered nowhere".

The expectation here is DERIVED from the producer rather than restated. A test that spelled
the key out would be written by whoever chose the key, so it agrees with them by construction
and cannot catch a rename on either side.
"""
from __future__ import annotations

import ast
from pathlib import Path

from mcp_server.tools.knowledge_tool import _promotion_notice

REPO = Path(__file__).resolve().parents[3]
RENDERER = REPO / "services/mcp-server/src/mcp_server/tools/knowledge_tool.py"


#: The SHAPES a producer uses to report a promotion, and how many sites each has today.
#: Declared rather than counted: an undeclared shape reads as "no producer" and passes.
PROMOTION_REPORT_SHAPES = {"row-spread-promoted": 2, "conditional-record-get": 1}


def _promotion_keys_the_producer_sets() -> tuple[set[str], dict[str, int]]:
    """Every key a promoting branch reports, and how many sites report it per shape.

    Read from the producer's AST, not from a list here: a test that spelled the key out
    would be written by whoever chose the key, so it agrees with them by construction and
    cannot catch a rename on either side.

    The site counts are returned so the caller can assert the walk still sees every
    producer. Without it, a walk that silently stopped matching one of them would look
    exactly like a codebase with one promoting path — the shape of failure this file is about.
    """
    from tests.knowledge_modules import knowledge_tree

    tree = knowledge_tree()
    keys: set[str] = set()
    shapes: dict[str, int] = {}

    def _is_promoted(expr: ast.expr) -> bool:
        return (isinstance(expr, ast.Name) and expr.id == "promoted") or (
            isinstance(expr, ast.Attribute) and expr.attr == "promoted"
        )

    for node in ast.walk(tree):
        # Shape 1: `{**row, "key": promoted}` in a returned literal.
        if isinstance(node, ast.Dict):
            found = False
            for key, value in zip(node.keys, node.values, strict=False):
                if isinstance(key, ast.Constant) and isinstance(key.value, str) and _is_promoted(value):
                    keys.add(key.value)
                    found = True
            if found:
                shapes["row-spread-promoted"] = shapes.get("row-spread-promoted", 0) + 1
        # Shape 2: `**({"key": ...} if <record>.get("key") else {})`.
        if isinstance(node, ast.IfExp) and isinstance(node.body, ast.Dict):
            test = node.test
            if isinstance(test, ast.Call) and isinstance(test.func, ast.Attribute) and test.func.attr == "get":
                asked = {a.value for a in test.args if isinstance(a, ast.Constant) and isinstance(a.value, str)}
                found = False
                for key, value in zip(node.body.keys, node.body.values, strict=False):
                    if (
                        isinstance(key, ast.Constant) and isinstance(key.value, str)
                        and key.value in asked
                        and isinstance(value, ast.Constant) and value.value is True
                    ):
                        keys.add(key.value)
                        found = True
                if found:
                    shapes["conditional-record-get"] = shapes.get("conditional-record-get", 0) + 1
    return keys, shapes


def test_the_renderer_reads_every_key_the_promotion_branch_sets() -> None:
    keys, shapes = _promotion_keys_the_producer_sets()
    assert shapes == PROMOTION_REPORT_SHAPES, (
        f"the walk found promoting sites {shapes} and this file declares "
        f"{PROMOTION_REPORT_SHAPES}. Either a path stopped reporting its promotion, or one "
        f"was written in a shape nobody declared — and an undeclared shape reads as 'no "
        f"producer', which passes."
    )
    assert keys, (
        "no `result[...] = ...` found under `if promoted:` in graph-service — either the "
        "promotion branch moved and this derivation is blind, or promotion no longer "
        "reports anything, in which case the notice below has no producer"
    )
    source = RENDERER.read_text(encoding="utf-8")
    unread = sorted(k for k in keys if k not in source)
    assert not unread, (
        f"graph-service reports {sorted(keys)} when it promotes a draft, and the MCP "
        f"renderer never mentions {unread}. A key that reaches the payload and not the "
        f"reader is the AF-36 defect returning."
    )


def test_a_promotion_is_named_in_the_response() -> None:
    lines = _promotion_notice({"promoted_from_provisional": True})
    assert lines, "a promotion produced no line at all"
    said = " ".join(lines)
    # The two facts a writer acts on: that it WAS a promotion, and what changed because of it.
    assert "PROMOTED" in said
    assert "draft" in said.lower()
    assert "provisional stamp" in said.lower()


def test_the_notice_does_not_promise_delivery_it_cannot_produce() -> None:
    """CHANGED DELIBERATELY, 2026-08-27 (AF-111), and the old assertion was the overclaim.

    This used to require the word "delivered", which read as: promotion makes hooks deliver
    the entry. Measured on the live base the same day: 390 of 390 provisional entries carry
    NO anchors at all, and every push channel selects on `DOCUMENTS` edges. So for the whole
    population this notice is now reachable on, clearing the stamp changes delivery by
    exactly nothing — "neither half moves anything alone", which this base recorded once and
    a renderer was about to contradict.

    Dies on: a notice that says the entry is now delivered without saying anchors decide it.
    """
    said = " ".join(_promotion_notice({"promoted_from_provisional": True}))
    assert "anchor" in said.lower(), "promotion without anchors reaches nobody; say so"
    assert "affected_patterns" in said, "name the parameter, not just the concept"


def test_an_ordinary_write_says_nothing_about_promotion() -> None:
    """The control, and it is what makes the test above mean anything.

    Most writes are not promotions. A renderer that emitted this line unconditionally would
    pass the assertion above while telling every author their entry left a layer it was
    never in — the opposite error, and the louder one.
    """
    assert _promotion_notice({}) == []
    assert _promotion_notice({"upserted": True, "restored": False}) == []
    assert _promotion_notice({"promoted_from_provisional": False}) == []
