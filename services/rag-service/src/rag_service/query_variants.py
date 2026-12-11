"""Turn one question into several probes, and merge their results (AM-4.4.a).

A question asked in prose retrieves badly against a corpus of identifiers. "How are
conventions delivered to the agent?" carries three question words, a preposition and an
article; the signal is `conventions`, `delivered`, `agent`. So one question becomes a few
probes and their results are merged into one ranking.

## Rule-based, not an LLM paraphrase

The zero-LLM default says retrieval must not call a model on every request, and a
paraphrase would add a round trip and a per-search cost. These variants are derived
mechanically — question words dropped, identifiers lifted out, relative dates resolved.

Determinism matters beyond cost. AM-4.4's acceptance is a recall comparison, and an
expansion that varies between runs makes that measurement unrepeatable.

## Merging takes the MAX, never the sum

The same entity found by three probes is ONE piece of evidence seen three times. Summing
would reward it for matching queries the caller never typed, letting a generic chunk that
weakly matches every variant outrank the exact answer to the real question. Max keeps each
result's best evidence and nothing more.

## One round, deliberately — a second one was built, measured and rejected

Reconciliation item 37 asks for expansion from the top-N vector hits (pseudo-relevance
feedback). It was implemented here and removed again on the measurement, and the reason is
structural rather than a matter of tuning: the terms available to such a probe are the words
of the top hits' NAMES, minus the words the caller already used — and what survives that
subtraction is by construction the least question-specific part of a name. On this corpus
`get_convention` minus "convention" leaves `get`, and three of four probes it generated were
`get`-shaped. Two of five questions then had the first round's own best hit displaced by a
derived probe, which is the one thing the merge rule below exists to prevent.

The numbers are in the AM-4.4.c note. A sound version needs term statistics (corpus
frequency) that this retrieval path does not have, and an instrument that can tell a helpful
displacement from a harmful one — which is the corpus AF-D2 is about.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from ai_council_shared.embedding_model import model_for
from ai_council_shared.identifier_tokens import tokenize_identifier
from ai_council_shared.ranking import order_across_scales

__all__ = [
    "MAX_PROBES",
    "QueryVariants",
    "expand_question",
    "merge_by_max_score",
    "merge_vector_streams",
]

#: Each probe is a retrieval round trip, so the fan-out needs a ceiling. Four is the
#: original question plus the three derivations below: the content words, the identifiers
#: the caller named, and those identifiers split into their words. The number is a
#: statement about this module — every derivation it can produce is counted here, so a
#: fourth one cannot be added without the ceiling being reconsidered.
MAX_PROBES = 4

#: Words that carry no retrieval signal in a question. Deliberately short: this is not a
#: general stopword list, only the scaffolding of an interrogative sentence. Stripping
#: ordinary nouns would remove the very terms being searched for.
_QUESTION_NOISE = frozenset({
    "how", "what", "why", "where", "when", "which", "who", "whose",
    "is", "are", "was", "were", "do", "does", "did", "can", "could",
    "should", "would", "will", "the", "a", "an", "of", "to", "in", "on",
    "for", "with", "and", "or", "it", "this", "that", "there", "here",
    "i", "we", "you", "me", "my", "our", "please", "explain", "tell",
})

#: An identifier is a token a programmer TYPED as a name, and the giveaway is shape:
#: an inner capital (`ConventionCheckHandler`), an underscore (`store_knowledge`), or a
#: dot between word characters (`rag_service.assembler`). A capitalised ordinary word is
#: excluded on purpose — `Conventions are…` starts a sentence, it is not a class.
_IDENTIFIER_RE = re.compile(
    r"^(?:"
    r"[A-Za-z][a-z0-9]*(?:[A-Z][a-z0-9]*)+"      # camelCase / PascalCase
    r"|[a-z0-9]+(?:_[a-z0-9]+)+"                  # snake_case
    r"|[A-Za-z_][\w]*(?:\.[A-Za-z_][\w]*)+"       # dotted.path
    r")$"
)

#: Relative time phrases, longest first so "last week" is matched before "week". These are
#: removed from the keyword probe and carry no other meaning here — see
#: ``_strip_time_phrases`` for why removal alone is the whole job.
_TIME_PHRASES: tuple[str, ...] = (
    "last month",
    "this month",
    "last week",
    "this week",
    "last few days",
    "yesterday",
    "today",
    "recently",
    "lately",
)


@dataclass(frozen=True)
class QueryVariants:
    """What one question becomes.

    ``probes`` are texts to search with, most faithful first — the caller's own wording
    always leads, so a derived probe can only add results below it.

    ``entities`` are identifiers the caller named. They are worth more than a similarity
    search: they are what the graph half resolves its anchors from, so a question that
    names a thing gets that thing's context and not a neighbourhood of it.

    There is deliberately no date field. One was computed here for a while and read by
    nobody, which reads as a working temporal filter and is not one; the reasons it cannot
    be applied on this path, and where the product answers temporal questions instead, are
    recorded in the AM-4.4.c note. Every field here has a production reader, and
    ``tests/unit/test_rag/test_query_variants.py`` derives that requirement from
    ``dataclasses.fields`` rather than from a list someone has to remember to update.
    """

    probes: list[str]
    entities: list[str] = field(default_factory=list)


def _tokens(question: str) -> list[str]:
    return [t for t in re.split(r"[\s,;:!?()\[\]{}\"']+", question) if t]


def _strip_time_phrases(text: str) -> str:
    """Remove a calendar phrase so it does not compete with the subject.

    "what changed last week in conventions" should probe for `changed conventions`;
    leaving `week` in makes a calendar word compete with the subject. Applied
    unconditionally, because on a question that names no period it is a no-op — the
    previous guard on a computed date was doing nothing the substitution does not already
    do for itself.

    Case is preserved: the phrase is matched case-insensitively but the surrounding text
    comes back verbatim, because lowercasing the whole question would flatten
    `ConventionCheckHandler` into `conventioncheckhandler` — a different token to an
    embedder, and no longer the identifier the caller typed.
    """
    out = text
    for phrase in _TIME_PHRASES:
        out = re.sub(re.escape(phrase), " ", out, flags=re.IGNORECASE)
    return out


def expand_question(question: str) -> QueryVariants:
    """Derive probes and entities from one question.

    Derivation is mechanical and reads no clock and no model, so the same question always
    expands the same way — which is what makes a recall comparison over this path
    repeatable at all.
    """
    original = question.strip()
    if not original:
        return QueryVariants(probes=[])

    probes: list[str] = [original]
    seen = {original.lower()}

    def add(probe: str) -> None:
        cleaned = " ".join(probe.split())
        # An empty probe matches every row, which is worse than having no probe.
        if cleaned and cleaned.lower() not in seen and len(probes) < MAX_PROBES:
            seen.add(cleaned.lower())
            probes.append(cleaned)

    entities = [t for t in _tokens(original) if _IDENTIFIER_RE.match(t)]

    # Probe two: the content words, with interrogative scaffolding and any time phrase
    # removed. This is the one that does the work on a prose question.
    keywords = [
        t for t in _tokens(_strip_time_phrases(original))
        if t.strip(".,").lower() not in _QUESTION_NOISE and t.strip(".,")
    ]
    if keywords:
        add(" ".join(t.strip(".,") for t in keywords))

    # Probe three: the identifiers alone, for the case where the caller named the thing
    # and the surrounding prose only dilutes it.
    if entities:
        add(" ".join(entities))

    # Probe four: those same identifiers split into their words. `ConventionCheckHandler`
    # is one token to an embedder and `convention check handler` is three, so a corpus
    # chunk whose text spells the words out is reachable through this probe and through no
    # other. The splitter is the one the index itself uses
    # (`ai_council_shared.identifier_tokens`) rather than a second implementation of the
    # same idea — the project already carries one such duplication in its two RRF
    # functions, and it is a defect, not a pattern.
    #
    # Lowercasing here does not contradict AM-4.4.a's "an identifier must keep its case".
    # That rule is about not flattening an UNSPLIT identifier, which produces the
    # nonsense token `conventioncheckhandler`. Splitting first is the opposite operation.
    # Word order is lost because the shared tokenizer sorts (its index writes must be
    # byte-stable); for a bag-of-words probe against an embedder that costs little, and it
    # is not worth a private splitter to recover.
    if entities:
        words: list[str] = []
        for entity in entities:
            words.extend(t for t in tokenize_identifier(entity) if t not in words)
        if words:
            add(" ".join(words))

    return QueryVariants(probes=probes, entities=entities)


def _identity_of(row: dict[str, Any], position: int) -> str:
    """A stable key for the same result seen through different probes.

    A row with no identity gets a unique key rather than an empty one: collapsing all
    such rows together would silently drop results that merely lack an FQN.
    """
    for key in ("fqn", "id", "point_id"):
        value = row.get(key)
        if value:
            return f"{key}:{value}"
    return f"__anonymous__:{position}"


def _score_of(row: dict[str, Any]) -> float:
    try:
        return float(row.get("score") or 0.0)
    except (TypeError, ValueError):
        return 0.0


def merge_by_max_score(streams: Sequence[Sequence[dict[str, Any]]]) -> list[dict[str, Any]]:
    """Merge per-probe result lists, keeping each result's best score.

    The ROW that carried the winning score is the row kept — not the winning score
    grafted onto another probe's payload. Different probes return different text for the
    same entity, and reporting a score the kept text never earned is a quiet lie about
    why the result is there.

    Ties keep the first stream's row, so the caller's own question wins over a derived
    probe when both score a result identically.
    """
    best: dict[str, dict[str, Any]] = {}
    position = 0
    for stream in streams:
        for row in stream:
            position += 1
            key = _identity_of(row, position)
            incumbent = best.get(key)
            if incumbent is None or _score_of(row) > _score_of(incumbent):
                best[key] = row

    return sorted(best.values(), key=_score_of, reverse=True)




def _key_of(row: dict[str, Any]) -> str:
    """`_identity_of` without the positional fallback: `order_across_scales` mints its own key
    for a row that has none, so an anonymous row is kept there too."""
    for key in ("fqn", "id", "point_id"):
        value = row.get(key)
        if value:
            return f"{key}:{value}"
    return ""


def merge_vector_streams(streams: Sequence[Sequence[dict[str, Any]]]) -> list[dict[str, Any]]:
    """The vector half's page: probes merged by max, then collections ordered across models.

    **What it does not do.** It does not compare a cosine across models, and nothing in it can:
    when two collections are embedded by different models, their rows share the page by
    POSITION (`order_across_scales`), so each model's best row reaches the top whether or not it
    clears anything — the bar is applied before this, per collection, on its own model's scale
    (`relevance_floor_for_model`). And an identity found in two collections of different models still
    merges by max across them, the one place two scales meet in one comparison; no collection
    shares an FQN with another today.

    While every collection is on one model the page is exactly `merge_by_max_score`'s. Once
    `architecture_insights` moves to multilingual-e5-large (KC-2.26) its cosines run about 0.18
    above bge-small's on the same base, and a score sort would hand it every row of the page.
    """
    return order_across_scales(
        merge_by_max_score(streams),
        # The row's own model when it names one (ADR-199: the answer that scored it said which);
        # the collection's registered model only for a row from a server that did not say.
        scale_of=lambda row: str(row.get("model") or "") or model_for(str(row.get("collection") or "")).name,
        key_of=_key_of,
        score_of=_score_of,
    )
