"""Every explanation key the listing declares must reach the human's page (AF-118).

`KnowledgeListResponse` carries two kinds of field. Some are the ANSWER — entries,
totals, the pagination envelope. The rest are the server's account of what a
`name_match` filter did: which words it required, how many entries match one of
them, which word is narrowest, where the word lives when no title carries it,
whether the caller's alphabet can reach the titles at all.

The second kind is computed in graph-service, survives the gateway (its sibling
`test_knowledge_list_envelope_survives_the_gateway.py` derives that from the domain
function and proves it), and until AF-118 reached NO human surface at all. The page
filtered a loaded list on the client and every one of those keys died unread — a
signal produced, carried across two services, and rendered nowhere.

## Why this test is shaped this way

The convention it enforces says a renderer list must be derived from the OPPOSITE
side of the seam, because the author who forgets the renderer forgets the list too.
So the population here is READ OFF the pydantic model, and every field must be
classified: either the browser's explainer renders it, or it is named below as part
of the answer rather than the explanation.

A field added to the schema tomorrow therefore fails this test on the day it is
added — which is the only moment anybody is deciding what it is for. It cannot be
satisfied by adding a name to a list here alone: an explanation key has to appear in
the renderer, and the renderer is a different file.
"""

from __future__ import annotations

import re
from pathlib import Path

from api_gateway.schemas.knowledge import KnowledgeListResponse

REPO = Path(__file__).resolve().parents[3]
EXPLAINER = REPO / "ui" / "src" / "features" / "knowledge" / "lib" / "search-explanation.ts"

#: Fields that are the ANSWER, not an account of it. Each is consumed by the page
#: through the list itself or the toolbar, so a renderer in the explainer would be
#: the wrong place — and saying so here is the decision, not a way past the check.
NOT_EXPLANATION = {
    "entries": "the rows themselves",
    "total": "the count beside the rows",
    "base_total": (
        "the OTHER count beside the rows — the size of the listing before `name_match` "
        "narrowed it, so the toolbar reads `37 of 3253 entries` (ADR-203). The filter's "
        "account explains what the narrowing DID; this is the denominator it narrowed from, "
        "and it is rendered by KnowledgePage's toolbar and ProjectKnowledgeCard."
    ),
    "by_type": "the type facet badges",
    "offset": "pagination echo",
    "limit": "pagination echo",
    "has_more": "pagination echo",
    "out_of_scope": "rendered by BranchScopeNotice — a different notice, its own component (SCOPE_NOTICE)",
    "cutoff_unknown": (
        "why part of the reader's view is read whole rather than as of its branch's fork (ADR-233) — an "
        "account of the branch scope, not of the filter, so it is rendered beside `out_of_scope` by "
        "BranchScopeNotice (see SCOPE_NOTICE below)"
    ),
    "name_match": "the query echoed back; the box already holds it",
    "entries_by_tag": (
        "handed-over tagged entries. NOT rendered today: the page reaches tag matches "
        "through its own base listing, which covers the non-empty page this key does "
        "not. Listed rather than silently dropped so the next reader meets a decision."
    ),
    "word_in_bodies": "rendered — see below; kept out of the required set only if absent",
    "tags_unmatched": (
        "produced only for a `tags` filter, and the page never sends one — use-knowledge.ts "
        "builds type / include_deleted / branch / include_drafts / name_match and nothing else, "
        "so no browser request can carry this key. It is the agent's signpost, rendered by the "
        "MCP list_knowledge; the day the page grows a tag filter, it moves to EXPLANATION."
    ),
    "tags_all_apart": (
        "produced only for a `tags_all` filter (ADR-234, decision 9), and the page never sends one — "
        "use-knowledge.ts builds no tag filter — so no browser request can carry this key. It is the agent's "
        "account of an empty intersection, rendered by the MCP list_knowledge (`tag_filter_hints`); the day the "
        "page grows a tag filter, it moves to EXPLANATION."
    ),
    "ticket_history_hidden": (
        "produced only when the caller sends `exclude_ticket_history` (CD-1), and the page never "
        "sends it — it lists ticket history with its HISTORY badge — so no browser request can "
        "carry a non-zero value. It is the agent's account, rendered by the MCP list_knowledge "
        "(`_ticket_history_left_out`); the day the page leaves history out, it moves to EXPLANATION."
    ),
}

#: The account of the branch SCOPE rather than of the filter. Each must reach BranchScopeNotice, which the
#: page's header feeds from the listing's first page — so each must be read off that page in the header.
SCOPE_NOTICE = {"out_of_scope", "cutoff_unknown"}
HEADER = REPO / "ui" / "src" / "features" / "knowledge" / "components" / "KnowledgeHeader.tsx"

#: The account of the filter. Every one of these must appear in the explainer.
EXPLANATION = {
    "name_words",
    "partial_total",
    "word_hits",
    "word_in_bodies",
    "word_in_tags",
    "titles_out_of_script",
    "deleted_matches",
}


def _declared_fields() -> set[str]:
    fields = set(KnowledgeListResponse.model_fields)
    # An empty population would make every assertion below vacuous while this file
    # still reported green.
    assert len(fields) > 5, f"the schema declares only {len(fields)} fields; wrong model?"
    return fields


def test_every_declared_field_is_classified() -> None:
    unclassified = _declared_fields() - EXPLANATION - set(NOT_EXPLANATION)
    assert not unclassified, (
        f"{sorted(unclassified)} were added to KnowledgeListResponse and belong to "
        "neither set. Decide: is it the server's account of the filter (add it to "
        "EXPLANATION and render it in search-explanation.ts), or part of the answer "
        "(add it to NOT_EXPLANATION with the surface that shows it)? A key in "
        "neither reaches no human, which is the defect AF-118 closed."
    )


def test_the_classification_describes_the_schema_that_exists() -> None:
    # The mirror of the test above, and it is not symmetry for its own sake: a field
    # RENAMED upstream leaves its old name here, the required check below keeps
    # passing against the stale name, and the new key reaches nobody.
    declared = _declared_fields()
    stale = (EXPLANATION | set(NOT_EXPLANATION)) - declared
    assert not stale, (
        f"{sorted(stale)} are classified here but no longer declared by "
        "KnowledgeListResponse — renamed or removed upstream."
    )


def test_the_browser_renders_every_explanation_key() -> None:
    source = EXPLAINER.read_text(encoding="utf-8")
    missing = sorted(key for key in EXPLANATION if key not in source)
    assert not missing, (
        f"{missing} are computed by graph-service, declared by the gateway, and read "
        f"by nobody: {EXPLAINER.relative_to(REPO)} never mentions them. Producing a "
        "signal is not shipping it."
    )


def test_the_header_hands_every_scope_key_to_the_branch_scope_notice() -> None:
    # Classified as "rendered by BranchScopeNotice" is a claim about another file; this reads that file.
    # The header is the one place the listing's page meets the notice, so a key it never reads off the
    # page reaches the notice as nothing, whatever the component itself can draw.
    assert set(NOT_EXPLANATION) >= SCOPE_NOTICE, f"{sorted(SCOPE_NOTICE - set(NOT_EXPLANATION))} unclassified"
    header = HEADER.read_text(encoding="utf-8")
    notice = header[header.index("<BranchScopeNotice") :]
    notice = notice[: notice.index("/>")]
    missing = sorted(key for key in SCOPE_NOTICE if not re.search(rf"\.\s*{key}\b", notice))
    assert not missing, (
        f"{missing} are the server's account of the branch scope and are never handed to BranchScopeNotice "
        f"in {HEADER.relative_to(REPO)}: the page receives them and nobody on it reads them."
    )
