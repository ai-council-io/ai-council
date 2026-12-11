"""Every reason a knowledge-review request can carry has words on the health panel (KC-2.20).

The sweep raises a request with reasons (`claim_reviews.REASON_*`), the health report counts the
requests raised inside its window per reason (`raised_by_reason`), and System Health → 07 turns
each reason into a sentence through `REASON_WORDS` in `KnowledgeReviewSection.tsx`. The two live in
different languages and services, and nothing connects them: a hand-maintained registry whose
completeness is required for correctness. This gate is option 2 of `Correctness must not depend on
a hand-maintained registry`: the words stay a list, and forgetting one becomes impossible.

## What forgetting cost (measured 2026-10-07, before this gate)

The report counts every request raised in the window, retired reasons included, because a request
set aside later was still a reason found. On the stand the window held only retired ones:

    MATCH (r:ClaimReviewRequest) UNWIND coalesce(r.reasons, ['<none>']) AS reason
    RETURN reason, count(*)                    ->  "unchecked" 1 779, nothing else

and the map knew none of them, so the panel would have read "1,054 because unchecked".

## What it cannot see

Whether the words are right — `KnowledgeReviewSection.test.tsx` holds a sentence per case. Nor a
graph-service deployed ahead of the ui image with a reason added since: the component says it has
no words for that reason rather than printing the bare code.
"""

from __future__ import annotations

import ast
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[3]
PRODUCER = ROOT / "services" / "graph-service" / "src" / "graph_service" / "domain" / "claim_reviews.py"
SCREEN = ROOT / "ui" / "src" / "features" / "admin" / "system-health" / "components" / "KnowledgeReviewSection.tsx"


def _reasons() -> dict[str, str]:
    """The producer's vocabulary: every module-level ``REASON_*`` string constant, by name."""
    tree = ast.parse(PRODUCER.read_text(encoding="utf-8"))
    found: dict[str, str] = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id.startswith("REASON_"):
                    found[target.id] = node.value.value
    return found


def _worded() -> set[str]:
    source = SCREEN.read_text(encoding="utf-8")
    block = re.search(r"const REASON_WORDS: Record<string, string> = \{(.*?)\n\}", source, re.DOTALL)
    assert block, "KnowledgeReviewSection.tsx no longer declares REASON_WORDS"
    return set(re.findall(r"^\s*([a-z_]+):", block.group(1), re.MULTILINE))


def test_the_producer_s_vocabulary_is_read() -> None:
    """The positive control: a reason the sweep raises today is in the population."""
    reasons = _reasons()
    assert reasons.get("REASON_CODE_CHANGED") == "code_changed", reasons
    assert reasons.get("REASON_NEVER_CHECKED") == "unchecked", reasons


def test_every_reason_has_words_on_the_panel() -> None:
    missing = {name: value for name, value in _reasons().items() if value not in _worded()}
    assert not missing, (
        f"reasons with no words in REASON_WORDS ({SCREEN.name}): {missing} — the health panel would "
        "print the bare code; retired reasons count too, the report keeps them for its window"
    )


def test_the_panel_words_no_reason_the_producer_does_not_have() -> None:
    """A word for a reason nobody raises is a rename the panel did not follow."""
    stray = _worded() - set(_reasons().values())
    assert not stray, f"REASON_WORDS words reasons claim_reviews does not define: {sorted(stray)}"
