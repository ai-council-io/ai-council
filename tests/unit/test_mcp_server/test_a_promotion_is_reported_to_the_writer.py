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


#: The SHAPES a producer may use to report a promotion, declared rather than counted.
#: There are two because AF-111 added a second promoting path (`update_knowledge`), and it
#: returns a dict literal rather than mutating a `result` name — so a walk that knew only the
#: first shape would have reported the second as "no producer" and passed. Declaring the
#: number is what makes a third shape a RED test instead of a silent gap: the same discipline
#: the poison-shape registry uses one file over.
PROMOTION_REPORT_SHAPES = ("result[key] = … under `if promoted:`",
                           "**({key: …} if promoted else {}) in a returned literal")


def _promotion_keys_the_producer_sets() -> tuple[set[str], int]:
    """Every key a promoting branch reports, and how many SITES report one.

    Read from the producer's AST, not from a list here: a test that spelled the key out
    would be written by whoever chose the key, so it agrees with them by construction and
    cannot catch a rename on either side.

    The site count is returned so the caller can assert the walk still sees BOTH producers.
    Without it, a walk that silently stopped matching one of them would look exactly like a
    codebase with one promoting path — the shape of failure this whole file is about.
    """
    from tests.knowledge_modules import knowledge_tree

    tree = knowledge_tree()
    keys: set[str] = set()
    sites = 0

    def _guarded_by_promoted(test: ast.expr) -> bool:
        # `promoted`, or `<record>.promoted` once a path carries its outcome in a record (RF-2.7).
        return (isinstance(test, ast.Name) and test.id == "promoted") or (
            isinstance(test, ast.Attribute) and test.attr == "promoted"
        )

    for node in ast.walk(tree):
        # Shape 1: `if promoted: result["x"] = ...`
        if isinstance(node, ast.If) and _guarded_by_promoted(node.test):
            found = False
            for stmt in ast.walk(node):
                if not isinstance(stmt, ast.Assign):
                    continue
                for target in stmt.targets:
                    if (
                        isinstance(target, ast.Subscript)
                        and isinstance(target.value, ast.Name)
                        and target.value.id == "result"
                        and isinstance(target.slice, ast.Constant)
                        and isinstance(target.slice.value, str)
                    ):
                        keys.add(target.slice.value)
                        found = True
            sites += 1 if found else 0
        # Shape 2: `**({"x": ...} if promoted else {})` inside a returned dict literal
        if isinstance(node, ast.IfExp) and _guarded_by_promoted(node.test):
            body = node.body
            if isinstance(body, ast.Dict):
                found = False
                for key in body.keys:
                    if isinstance(key, ast.Constant) and isinstance(key.value, str):
                        keys.add(key.value)
                        found = True
                sites += 1 if found else 0
    return keys, sites


def test_the_renderer_reads_every_key_the_promotion_branch_sets() -> None:
    keys, sites = _promotion_keys_the_producer_sets()
    assert sites == len(PROMOTION_REPORT_SHAPES), (
        f"the walk found {sites} promoting site(s) and this file declares "
        f"{len(PROMOTION_REPORT_SHAPES)}: {PROMOTION_REPORT_SHAPES}. Either a path stopped "
        f"reporting its promotion, or one was written in a shape nobody declared — and an "
        f"undeclared shape reads as 'no producer', which passes."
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
