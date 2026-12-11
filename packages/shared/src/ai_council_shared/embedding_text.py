"""What a thing contributes to the semantic index — the contract every writer obeys.

## The rule

**An embedding text is prose about what the thing IS, most discriminative first; locators
last; serialized internal structures never.**

It exists because the embedder truncates by CHARACTERS (`EMBEDDING_MAX_CHARS`), so text order
is not cosmetic — whatever sits in front decides what the vector means, and everything behind
the cap may as well not have been written. The rule was stated in
`analysis_worker.storage.node_to_text`'s docstring and in `vector_service`'s config comment,
and obeyed by neither of the other two writers, because prose in three docstrings is not a
contract. This module is the contract.

## What it cost while it was only prose (measured 2026-08-19, live corpus)

`rag_service.knowledge_index` built its text as
`f"KnowledgeEntry: {fqn} | title: {title} | type: {type} | {content}"`. With a real FQN that
prefix is **111 of the 160 characters**: 49 characters of title survived and the body never
reached the embedder at all. Every knowledge vector in the base therefore shared a ~100-char
identical-in-shape head, and the consequences were not subtle:

* two UNRELATED entries sat at cosine **0.718** — higher than a typical good code match on the
  same corpus (0.71–0.75). Rewriting the text title-first drops that floor to **0.599** and
  widens the margin between the right entry and a wrong one from 0.180 to **0.280**;
* no single relevance threshold could exist while that was true, which is why `ask_question`
  had none and could never answer "nothing matched" (AF-143);
* `curate._find_clusters` records that single-link clustering "merged 582 of 594 entries into
  one component" and had to be replaced by leader clustering to survive it. That is the
  signature of an inflated similarity floor, not of a base full of duplicates.

Graph nodes had the same defect in a different shape: `DetectedPattern` carries no `name` and
no `description`, so its whole embedded text was the JSON dump of its `evidence` property —
`{"reasons": ["naming: X"], "interface": "X"}`. The literal tokens of a serialization
(`evidence`, `reasons`, `interface`) then collide with ordinary query vocabulary, which is how
the question "rank fusion evidence_answer retrieval" came back as five pattern nodes.

## Why the cap is not simply raised instead

Embedding cost is dominated by the batch's longest sequence (attention is O(seq²)), and this
project embeds ~190 000 code points per full analysis. The cap is a measured throughput
decision, recorded in `vector_service.config`. Making it per-collection — the knowledge
collection is three orders of magnitude smaller, so the throughput argument barely applies to
it — is a real option and a separate, measurable change. Writing better text within the cap is
free and helps every collection, so it comes first.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Final

from ai_council_shared.embedding_model import EmbeddingModel, model_for
from ai_council_shared.vector_collections import ARCHITECTURE_INSIGHTS

__all__ = [
    "EMBEDDING_MAX_CHARS",
    "body_budget_for",
    "as_document",
    "as_document_for",
    "as_query",
    "as_query_for",
    "cap_embedding_text",
    "embedding_text_hash",
    "embedding_text_hash_for",
    "evidence_to_prose",
    "join_embedding_parts",
    "max_chars_for",
]

#: Characters an embedding text is truncated to before the model sees it, for any collection
#: that does not name its own. Declared here rather than only in `vector_service.config` so
#: that WRITERS can be held to it: a producer that cannot see the cap cannot be tested against
#: it.
#:
#: 160 is a THROUGHPUT number, measured on `code_elements`: embedding cost is dominated by the
#: batch's longest sequence (attention is O(seq²)) and a full analysis embeds ~190 000 points,
#: where measured throughput climbs from ~20 texts/s at 2000 chars to ~60 at 128.
EMBEDDING_MAX_CHARS: Final = 160

#: Collections that need a different cap, and the number each one measured.
#:
#: The cap used to be one global number, which meant a throughput decision taken on 190 000
#: code points also governed a collection of ~1500 knowledge entries where the throughput
#: argument barely applies — and it governed it invisibly: `knowledge_embedding_text` records
#: that it dropped entry BODIES because at 160 characters a body contributes ~60 characters of
#: whatever the entry opens with. That was a decision forced by someone else's constraint.
#:
#: A collection appears here only with a measured number beside it in
#: `knowledge/note/8075a89a09e54fa6bd73ca871958e761`. An unnamed collection takes
#: the default, which is the honest state for one nobody has measured.
#:
#: `architecture_insights` = 512, measured 2026-08-20 on the live stand over the twelve
#: questions of `tests/reference/corpora/knowledge_retrieval_live.json` (1018 knowledge points
#: ranked against 34 109 code / structure / quality points):
#:
#: | cap | text | query | R@10 | R@50 | MRR | median rank |
#: |---:|---|---|---:|---:|---:|---:|
#: | 160 | title \| type | bare | 0.458 | 0.458 | 0.260 | 3 |
#: | 160 | title \| type \| body | bare | 0.458 | 0.542 | 0.250 | 6 |
#: | 512 | title \| type \| body | bare | 0.500 | 0.625 | 0.319 | 3 |
#: | **512** | **title \| type \| body** | **prefixed** | **0.500** | **0.708** | 0.315 | **3** |
#:
#: What the raise COSTS, measured on the same 1497 entries and the same embedder — because a
#: cap is a recall-against-throughput trade and quoting only the half that improved is how the
#: incumbent number got applied to a collection it was never measured on:
#:
#: | text | mean chars embedded | throughput |
#: |---|---:|---:|
#: | `title \| type` @160 | 101 | 37.6 texts/s |
#: | `title \| type \| body` @512 | 503 | **6.0 texts/s** |
#:
#: A 6.3× slowdown per text, which is affordable here and nowhere else: 1497 knowledge points
#: is 40 s → 250 s for a FULL rebuild, and the content-hash skip means a normal night rebuilds
#: only what changed.
#:
#: `code_elements` is NOT here and keeps the default, and that table is the reason it never
#: will be by analogy: ~190 000 points a run at 6.0/s is 8.8 hours against 1.4. Its corpus also
#: has no code gold, so raising it would be borrowing a measurement across the boundary it was
#: taken at — the mistake that put a code-throughput number on the knowledge collection in the
#: first place.
_MAX_CHARS_BY_COLLECTION: Final[dict[str, int]] = {
    ARCHITECTURE_INSIGHTS: 512,
}

# The query-side instruction used to be a constant HERE, named `QUERY_INSTRUCTION` and spelled
# for `BAAI/bge-small-en-v1.5`. It moved to `ai_council_shared.embedding_model`, because a
# prefix is a property of a MODEL and this module now serves more than one: e5 wants `query: `
# and `passage: `, bge wants an instruction on the query side and nothing on the other, and a
# third family wants neither. A single constant here would have been true for whichever model
# was installed when it was written.
#
# What the constant carried and what must not be lost with it:
#
# * the model is ASYMMETRIC and this code called it symmetrically for as long as it existed —
#   one `embed()` for questions and documents alike. Every cosine the system computed was a
#   symmetric number from an asymmetric model; naming the sides was worth R@5 0.500 -> 0.625
#   on the live corpus;
# * the prefix is worth exactly as much as the cap allows. At the incumbent 160-char cap it
#   made retrieval WORSE (MRR 0.260 -> 0.154, median rank 3 -> 5); at 512 with bodies it adds
#   13% to R@50. The card says why — the instruction is for short-query-to-long-PASSAGE
#   retrieval, and a 160-character title is not a passage. The two parameters are coupled, so
#   measuring either alone answers the wrong question;
# * measured on the identifier-heavy AM-8 corpus too, where the card says it should NOT help:
#   R@1/R@5/MRR identical, R@10 0.767 -> 0.783. Neutral is the result that matters there — it
#   says the prefix does not cost `search_code` its identifier retrieval;
# * a DOCUMENT-side prefix is the AF-143 defect on purpose (a shared head in front of every
#   stored text inflated two unrelated entries to cosine 0.751), so a model that asks for one
#   is only adopted with a pairwise-distribution measurement beside it, not on its card's word;
# * the TRAP: `fastembed` exposes `TextEmbedding.query_embed()` and a reader reasonably
#   concludes the library handles this. For these model families it does not — `query_embed`
#   falls through to a plain alias for `embed` with no prefix
#   (`fastembed/text/text_embedding_base.py`). Only the multitask models specialise it. The
#   prefix has to be ours.

#: Separator between the labelled parts of an embedding text. One character of budget, and it
#: keeps parts from bleeding into each other as one run-on phrase.
_PART_SEP: Final = " | "

#: Separator inside a rendered structure.
_ITEM_SEP: Final = ", "


def join_embedding_parts(*parts: str) -> str:
    """Join non-empty parts in the order given.

    Trivial on purpose. It exists so the separator is decided once and so every writer's
    output is recognisably one format — the gate that measures the discriminative head reads
    all producers the same way.
    """
    return _PART_SEP.join(p for p in (part.strip() for part in parts) if p)


def max_chars_for(collection: str) -> int:
    """The character cap that applies to texts stored in ``collection``.

    Callers pass a collection rather than reading a constant, so raising the cap for one
    collection cannot silently raise it for the pipeline that pays for it.
    """
    return _MAX_CHARS_BY_COLLECTION.get(collection, EMBEDDING_MAX_CHARS)


def body_budget_for(collection: str, *leading_parts: str) -> int:
    """How many characters of a TRAILING part survive ``collection``'s cap.

    The caller passes the parts that come before the body in the same order
    `join_embedding_parts` will see them, and gets back the width of the window the body
    itself has left. A long title therefore shrinks the window, which is true and is the
    reason this is a function of the entry rather than a constant.

    Exists so that "how much of the body does search actually see" is answered by the same
    arithmetic that produces the text, in a package both the writer and the indexer import.
    `tests/unit/test_rag/test_the_indexed_body_window_is_the_one_we_report.py` derives the
    expectation from `knowledge_point_text` itself, so the two cannot drift apart silently.
    """
    lead = join_embedding_parts(*leading_parts)
    spent = len(lead) + len(_PART_SEP) if lead else 0
    return max(0, max_chars_for(collection) - spent)


def cap_embedding_text(text: str, collection: str) -> str:
    """``text`` truncated to what the model will actually see for ``collection``.

    ## Why truncation lives HERE and not in the embedder (AF-221)

    It used to happen inside `vector-service`, two services downstream of the writer that
    hashes the text. `embedding_text_hash` was therefore taken over the FULL text, so the cap
    was not part of a vector's identity: changing it changed no hash, nothing looked stale, and
    the self-healing re-embed that ADR-077(v) built — the analysis pipeline's content-hash skip
    and the knowledge index's `stale_fqns` — would not fire for it. A cap change would have
    left the whole base silently on the old cap forever, with the code confidently reporting
    the new number.

    So a writer caps first and hashes what it capped. The cap is then inside the identity, and
    a cap change heals itself exactly like a producer change does. `vector-service` still caps
    on receipt, as a throughput backstop against a writer that skipped this — but it is no
    longer where the decision lives.
    """
    cap = max_chars_for(collection)
    return text[:cap] if cap and len(text) > cap else text


def as_query(text: str, collection: str) -> str:
    """``text`` as the QUERY side of the model that owns ``collection``.

    A function rather than a bare concatenation at the call site for the same reason
    `join_embedding_parts` is one: it gives the query side a name, and a name is what a gate
    can execute. The truncation cap is applied AFTER this, so the instruction is never what
    gets cut — a half-eaten instruction is worse than none.

    It takes a COLLECTION, not a prefix, because the prefix belongs to the model and the model
    belongs to the collection (`ai_council_shared.embedding_model`). A caller that had to pass
    the prefix would be a caller that could pass the wrong one, and a query embedded with
    another model's instruction is a defect no shape check can see.
    """
    return as_query_for(text, model_for(collection))


def as_query_for(text: str, model: EmbeddingModel) -> str:
    """``text`` as the QUERY side of ``model`` — for the one caller that knows the model from the
    store rather than from a collection: vector-service, embedding for the generation that serves
    the collection (ADR-199). Everyone else passes a collection to `as_query`."""
    return f"{model.query_prefix}{text}"


def as_document(text: str, collection: str) -> str:
    """``text`` as the DOCUMENT side of the model that owns ``collection``.

    Exists so the document side is a named call too, and for one reason beyond symmetry: it is
    the side where a prefix is DANGEROUS. Whatever goes in front of every stored text becomes a
    shared head on every stored vector, which is the AF-143 defect — two unrelated entries at
    cosine 0.751 — rebuilt on purpose. For `bge` the prefix is empty and this is the identity
    function; for an `e5` it is nine characters the model was trained with, and the pairwise
    distribution it produces is measured rather than assumed.

    Making it a function rather than "documents get nothing" also removes the older asymmetry
    from the CALLER: `embed_documents` no longer has to know that its model happens to want
    nothing, so a model that wants something cannot be adopted by editing one branch.
    """
    return as_document_for(text, model_for(collection))


def as_document_for(text: str, model: EmbeddingModel) -> str:
    """``text`` as the DOCUMENT side of ``model`` — the store-known-model twin of `as_document`."""
    return f"{model.document_prefix}{text}"


def evidence_to_prose(raw: Any) -> str:  # noqa: ANN401 — a graph property, any JSON scalar
    """Render an ``evidence``-shaped property as prose, or return ``""``.

    Evidence is stored as a JSON string (graph schema `knowledge/note/1149a495468347efa78da9a106d06e8a` —
    `:DetectedPattern.evidence`, `:QualityAssessment.evidence`). Handed to an embedder verbatim it spends the
    whole budget on punctuation and on key names that mean nothing about the subject.

    Two rules, and both are about signal rather than tidiness:

    * **numeric values are dropped.** `avg_ca: 1.0, ce_score: 0.93` tells a similarity model
      nothing — no query is ever nearer to `0.93`. A `QualityAssessment`, whose evidence is
      entirely numeric, therefore contributes no evidence text at all, and that is correct:
      its `attribute` / `sub_attribute` already say what it is about.
    * **key names survive only when the value does.** A surviving key is a role
      (`interface: UserRepository`), which is genuinely part of what the thing is.

    Anything that is not a JSON object — a bare string, a malformed value — is returned
    stripped. A writer's mistake must not silently erase the property; it just does not get
    reshaped.
    """
    if raw is None:
        return ""
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return ""
        try:
            parsed = json.loads(text)
        except (ValueError, TypeError):
            return text
    else:
        parsed = raw
    return _render(parsed)


def _render(value: Any) -> str:  # noqa: ANN401 — recursive over parsed JSON
    """One JSON value as prose, empty when it carries no words."""
    if isinstance(value, bool):
        # Before the numeric check: `bool` is an `int`, and "True" is a word, not a measurement.
        return str(value)
    if isinstance(value, (int, float)):
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, (list, tuple)):
        rendered = [r for r in (_render(item) for item in value) if r]
        return _ITEM_SEP.join(rendered)
    if isinstance(value, dict):
        parts: list[str] = []
        for key, item in value.items():
            rendered = _render(item)
            if not rendered:
                continue
            key_text = str(key).strip()
            # A list under a plural key ("reasons") reads as prose without the key; a scalar
            # under a role key ("interface") does not, because the role IS the information.
            if isinstance(item, (list, tuple)):
                parts.append(rendered)
            elif key_text:
                parts.append(f"{key_text}: {rendered}")
            else:
                parts.append(rendered)
        return _ITEM_SEP.join(parts)
    return ""


def embedding_text_hash(text: str, collection: str) -> str:
    """Stable hash of an embedding text AND the model that will embed it (AF-270).

    Its job is to answer "is this vector still the vector this collection would produce?"
    without re-embedding to find out — embedding is the pipeline's slowest step by a wide
    margin.

    That question has two askers, and until AF-143 only one of them could ask it. The analysis
    pipeline has always stored this hash and skipped unchanged nodes on re-analysis, so a
    change to `node_to_text` heals itself on the next run. The knowledge index stored no hash
    at all, so a change to ITS producer left every knowledge vector permanently stale with
    nothing able to notice — which is how a format defect could survive for as long as it did
    and why fixing it needed a migration rather than a sweep.

    ## Why the MODEL is in here, and why leaving it out was the same defect twice

    AF-221 found that the character cap was outside the identity: the hash was taken over the
    UNCAPPED text, so changing the cap changed no hash, nothing looked stale, and the base
    would have stayed on the old cap forever. The fix was to cap first and hash what was
    capped.

    The model was outside the identity in exactly the same way, and it is the larger half: a
    text embedded by a different model is a different vector in a different space, and nothing
    about it looks wrong. Same length, same collection, same payload — only every cosine it
    participates in is meaningless. Both hash-gated re-index paths would have reported success
    while rebuilding nothing:

    * `analysis_worker.storage` compares stored hashes and logs "N/N point(s) unchanged";
    * `rag_service.knowledge_index.stale_fqns` returns the empty list, so `reindex` no-ops.

    A model change therefore heals itself exactly like a cap change or a producer change does,
    through machinery that already exists, and this system needs no "rebuild everything"
    button — which is good, because a button is a thing somebody has to remember to press.

    The price is named rather than hidden: because the identity string is new, EVERY stored
    point is stale once on the release that introduces it, even where the model did not change.
    That is one full re-embed per installation, self-healing, and it is the honest consequence
    of admitting that the identity was incomplete.

    One function rather than one per writer: two hashes of the same idea drift, and a drifting
    hash reads as "everything is stale" forever (`ai_council_shared.ranking` is in this package
    for the same reason). It takes the same `collection` argument as `cap_embedding_text` for
    the same reason — the two are halves of one identity, and a writer that has one has both.
    """
    return embedding_text_hash_for(text, model_for(collection))


def embedding_text_hash_for(text: str, model: EmbeddingModel) -> str:
    """`embedding_text_hash` for an explicitly named model rather than a collection's registered one.

    The one caller that needs it is a move between models (ADR-199): it re-embeds a stored text with
    the new generation's model and stamps the fingerprint a writer hashing with that model would
    compute — so the move is not undone by every writer finding every point stale.
    """
    return hashlib.sha256(f"{model.identity}\x1e{text}".encode()).hexdigest()[:16]
