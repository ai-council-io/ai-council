"""Splitting code identifiers into searchable tokens (AM-13.1.a).

`getUserById` should be findable by `user id`. That needs the name broken into the words a person
would type — and mechanically, so it covers every identifier in the graph without anyone curating
a list. The roadmap rejected the synonym route for exactly that reason: a hand-maintained table
does not scale to code identifiers.

## The AM-4.2 distinctiveness bar deliberately does NOT carry over

`expand_query` refuses derived terms shorter than five characters because a short `CONTAINS`
matches inside unrelated words (`db` finds `RetiredBadge`). A TOKEN index matches whole tokens, so
`id` cannot match `identity` — only names that contain `id` as a word. The bar was a consequence of
substring semantics, and dropping it here follows from the matching model rather than from
forgetting it.

One length rule survives, for a different reason: a SINGLE letter is not a word anyone searches
for, and it would sit in the index attached to a third of the codebase.

## Abbreviation matching

Decided in AM-13.1.b and executed by `token_query_fields`: a query token of `MIN_PREFIX_LENGTH`
or more is matched as a PREFIX, a shorter one exactly. The rule was measured against the real
vocabulary (prefix at bar 3 gave 346 sound links; bar 2 gave 621 with `re` → `rework` noise; the
vowel-dropped skeleton gave 4, three of them wrong) and it is enforced by Qdrant's own prefix
index, so nothing here maintains a vocabulary.

`usr` → `user` remains unreachable, and that is the accepted limit: only the skeleton rule covers
it, at ~25% measured precision, for a form this project's vocabulary does not contain.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, MutableMapping
from typing import Any, TypeVar

__all__ = [
    "BODY_TERMS_FIELD",
    "BODY_TERM_COUNTS_FIELD",
    "SECTION_WORDS_FIELD",
    "MIN_PREFIX_LENGTH",
    "SEARCH_PREFIXES_FIELD",
    "SEARCH_TOKENS_FIELD",
    "search_tokens",
    "stamp_search_tokens",
    "token_query_fields",
    "tokenize_identifier",
]

#: Splits on anything that is not alphanumeric: `_`, `-`, `.`, `/`, `:`, spaces.
_SEPARATORS = re.compile(r"[^0-9A-Za-z]+")

#: One word inside a camel/Pascal run. Ordered alternatives, first match wins:
#:
#: 1. ``[A-Z]+(?![a-z])`` — a run of capitals not followed by a lowercase letter: the acronym
#:    case. In `HTTPServer` this takes `HTTP` and stops before the `S`, because that `S` starts
#:    `Server`. Without the lookahead an acronym is shredded into single letters, and every
#:    `HTTP`, `URL` and `SQL` name in the codebase becomes unsearchable.
#: 2. ``[A-Z]?[a-z]+[0-9]*`` — an ordinary word, keeping a trailing number attached: `v1` stays
#:    one token, because splitting it yields `v` (a letter that matches everything) and discards
#:    the only part that separates `v1` from `v2`.
#: 3. ``[0-9]+`` — a standalone number, which is the identifying part of names like
#:    `migration_047`.
_WORD = re.compile(r"[A-Z]+(?![a-z])[0-9]*|[A-Z]?[a-z]+[0-9]*|[0-9]+")


def tokenize_identifier(identifier: str) -> tuple[str, ...]:
    """Searchable tokens for one identifier, lowercased, sorted and deduplicated.

    Sorted so an index write is byte-stable between runs; deduplicated because a repeated token
    adds nothing and would skew any later frequency weighting.

    Single-letter tokens are dropped — see the module docstring for why that one length rule
    survives while AM-4.2's five-character bar does not.
    """
    tokens: set[str] = set()
    for chunk in _SEPARATORS.split(identifier or ""):
        if not chunk:
            continue
        for match in _WORD.findall(chunk):
            token = match.lower()
            if len(token) > 1:
                tokens.add(token)
    return tuple(sorted(tokens))


#: Shortest abbreviation that may expand. Measured, not chosen: on the real vocabulary (1777
#: tokens from 4000 graph identifiers) a bar of 3 produced 346 links with no bad ones in the
#: sample, while a bar of 2 let in `re` → `result` / `rework` / `restore`.
MIN_PREFIX_LENGTH = 3


#: The Qdrant payload field carrying the tokens (AM-13.1.b). Named here rather than in
#: vector-service because the writer and every reader must agree on it: a text index over a field
#: one side spells differently is an index that silently matches nothing.
#: An entry's own section headings, as words, for the lexical index only.
#:
#: A separate field from `BODY_TERMS_FIELD` because it answers a different question and is built
#: by a different rule: `body_terms` carries IDENTIFIERS the body leans on, this carries the
#: PROSE an entry uses to say what it is about. 91.9 % of section headings in this base yield no
#: identifier at all, so without this the body's own table of contents cannot reach the index.
#:
#: Measured with production tokenisers on both sides: subjects reachable from the indexed surface
#: 0.527 -> 0.941, entries with no reachable subject 146 -> 22, tokens per entry 35.0 -> 51.7.
#: The cost, carried deliberately: single-word filters landing on a term matching more than 25
#: entries go from 36.5 % to 41.4 %. See `subject_terms.section_heading_words` for the rule that
#: was proposed to trim that and failed its own declared threshold.
SECTION_WORDS_FIELD = "section_words"

SEARCH_TOKENS_FIELD = "search_tokens"

#: Where a human-readable identifier lives in this project's Qdrant payloads, in order. Measured
#: on the live stand rather than assumed: `code_elements` and `architecture` carry `name`,
#: `architecture_insights` carries `title`.
_NAME_FIELDS = ("name", "title")


def search_tokens(payload: Mapping[str, object]) -> str:
    """The token string to store beside a point, or ``""`` when nothing is derivable.

    ## Why the NAME and not the FQN

    AM-13.1.a tokenized 4000 FQNs and the measurement contradicted the expectation: stopwords
    were a mere 4.1% of postings, while the real noise was STRUCTURAL — `py` 1289, `test` 1246,
    `council` 352, `ai` 325, `src` 282 out of 14 649. Every one of those comes from path and
    layer scaffolding, not from the identifier a person types.

    The payload already carries that identifier separately, so taking `name` removes the whole
    class at its source. That is the AM-4.7 reasoning ("the head of an FQN is service scaffolding
    and carries no information") applied one field over, and it is why there is no stopword list
    here — a list is the thing the roadmap forbids, and it would have been treating a symptom of
    reading the wrong field.

    The FQN tail is the last resort, for points that carry neither name nor title.
    """
    for field in _NAME_FIELDS:
        value = str(payload.get(field) or "").strip()
        if value:
            return " ".join(tokenize_identifier(value))
    fqn = str(payload.get("fqn") or "")
    return " ".join(tokenize_identifier(fqn.rsplit("/", 1)[-1]))


#: The second Qdrant payload field (AM-13.1.b wiring). Same content as `SEARCH_TOKENS_FIELD`,
#: indexed with the `prefix` tokenizer instead of `whitespace`.
#:
#: Two fields rather than one because Qdrant allows a single index per field, and the two halves
#: of the decided rule need different tokenizers: a SHORT token must match exactly (`id` is a
#: word, not a stem) while a LONG one must match as a prefix (`repo` → `repository`).
#:
#: The alternative — one prefix-tokenized field — was measured and rejected: `min_token_len` is
#: the only knob, it deletes whole tokens rather than short prefixes, and it deletes them from
#: the QUERY too, so `user id` silently became `user` and returned MORE rows than asked for.
SEARCH_PREFIXES_FIELD = "search_prefixes"

#: Where a writer may put identifiers it extracted from a body the payload does not carry.
#:
#: `search_tokens` reads `name`, else `title`, else the FQN tail — never a body, and that is
#: correct for the collections whose points ARE names. For knowledge entries it left the index
#: unable to answer the commonest question an agent asks. Measured on the live stand: querying
#: with one identifier used three or more times in an entry's body and absent from its title
#: returns that entry at R@10 0.283, against 0.750 for prose questions on the same index.
#: Nothing answered a name living in a body — the lexical half could not see it and one token is
#: not a passage for the vector half — while 95-98 % of entries carry one there.
#:
#: Filled by the writer rather than derived here, which is the exception to this module's rule
#: that derivation happens on the write path so no writer has to remember. The reason is that
#: the body is not in the payload: the stored `text` is capped at 512 characters, and 11.6 % of
#: entries have no identifier inside that window at all. Only the writer holds the whole body.
#: There is exactly one such writer (`rag_service.knowledge_index`), and the gate for it derives
#: its expectation from that writer rather than restating this field.
BODY_TERMS_FIELD = "body_terms"

#: How often each body term is used, as `term:count` pairs — for RANKING, never for matching.
#:
#: Deliberately a second field rather than counts folded into `BODY_TERMS_FIELD`: that one is
#: tokenised into the searchable string, and a `:7` riding along would put digits into the index
#: and make `avg_lcom` in a query miss `avg_lcom:7` in a document. Two fields, two jobs — the
#: same reasoning that keeps `search_tokens` and `search_prefixes` separate.
#:
#: Needed because the text index FILTERS and does not score. Measured after body terms first
#: reached the surface: 0.900 of entries became reachable by an identifier from their body, and
#: R@1 stayed at 0.133 with a median rank of 8 among 20-50 equally-matching hits. Being in the
#: index and being findable are different things once more than a handful of entries match.
BODY_TERM_COUNTS_FIELD = "body_term_counts"

#: The payload type flows through `stamp_search_tokens` unchanged — it mutates in place, so a
#: caller holding a `dict` gets its `dict` back rather than a widened mapping.
_PayloadT = TypeVar("_PayloadT", bound=MutableMapping[str, Any])


def stamp_search_tokens(payload: _PayloadT) -> _PayloadT:
    """Put the token fields on a payload, in place, and return it.

    One function rather than an assignment at each write site, for the reason the rule
    itself already gives: the two fields carry the SAME string and differ only in how
    they are indexed, so a writer that fills one and forgets the other produces a point
    that no long query can ever reach — and nothing says so, because a text search that
    matches nothing looks exactly like a term nobody wrote.

    That is not hypothetical. It was the state of both retrieval-benchmark harnesses:
    they called :func:`search_tokens` (the production derivation, correctly) and then
    assigned only ``search_tokens``, so `repository` — routed to the prefix field by
    :func:`token_query_fields` — returned nothing from a corpus containing nine of them.

    Absent rather than empty when nothing is derivable: an empty token string would sit
    in the index carrying nothing.
    """
    tokens = search_tokens(payload)
    # Both extra sources go through the SAME tokeniser as the query side, so the two cannot
    # disagree: `avg_lcom` becomes `avg lcom` here and `avg lcom` in the query too.
    for field in (BODY_TERMS_FIELD, SECTION_WORDS_FIELD):
        value = str(payload.get(field) or "")
        if not value:
            continue
        extra = " ".join(tokenize_identifier(value))
        tokens = f"{tokens} {extra}".strip() if tokens else extra
    if tokens:
        payload[SEARCH_TOKENS_FIELD] = tokens
        payload[SEARCH_PREFIXES_FIELD] = tokens
    return payload


def token_query_fields(query: str) -> tuple[tuple[str, str], ...]:
    """``(field, token)`` pairs for a query — the prefix rule expressed as a field choice.

    This is where AM-13.1.b's decision finally reaches the index. An earlier `expand_prefix`
    (deleted) implemented
    the rule against an in-memory vocabulary and had no caller, because there is no vocabulary
    to hand it at query time. Qdrant's prefix index IS that vocabulary, so the rule becomes:
    route a token to the field whose tokenizer implements the right matching.

    * ``len(token) >= MIN_PREFIX_LENGTH`` → the prefix field. `repo` reaches `repository`.
    * shorter → the exact-token field. `id` matches the word `id` and nothing else, and a
      two-letter token cannot expand — which is the measured noise the bar exists to exclude
      (`re` → `rework`, 621 spurious links at bar 2).

    Verified against a real Qdrant: `repo` → BookRepository/InMemoryBookRepository, `id` →
    UserId/getUserById/usr_id, `user id` → the two that have both words, and the two controls
    that must come back DIFFERENT — `usr` reaches only `usr_id` (never `user`, the accepted
    limit) and `re` reaches nothing at all even with `RetiredBadge` and `ReworkQueue` indexed.

    All pairs are ANDed by the caller: every word of the query must match.
    """
    return tuple(
        (
            SEARCH_PREFIXES_FIELD if len(token) >= MIN_PREFIX_LENGTH else SEARCH_TOKENS_FIELD,
            token,
        )
        for token in tokenize_identifier(query)
    )
