"""Synonyms and stemming for the lexical half of search (AM-4.2).

The lexical search is a single `CONTAINS` against one string, so `k8s` and `kubernetes`
are different queries and an agent that guesses the wrong one finds nothing. This
expands a query into the terms worth matching, in the two shapes the two lexical
surfaces need, and supplies the rank expression that keeps expansion from making search
worse.

## Two shapes, because a query has structure and a flat term list loses it

A multi-word query is a CONJUNCTION: someone who typed `response budget` asked about the
budget of a response, not about budgets and not about responses.

* `expand_positions` keeps that structure — one position per word, each holding the word
  and its variants. A row matches when EVERY position is satisfied by SOME variant.
* `expand_query` flattens it into an OR list, which is only sound where a relevance rank
  can push a one-word match below a whole-phrase one.

Which shape a surface may use is decided by whether it can rank, and the two are not
interchangeable — see `expand_query`'s docstring for the measurement that settled it.

## Expansion trades precision for recall, so something must defend precision

More terms match more rows. On the ranked surface that defence is the rank:
`expand_query` is paired with `lexical_rank_expression`, so an exact hit on the original
query sorts first, a prefix hit second, an expansion third. On a surface that cannot
rank, the defence has to be the FILTER — which is what `expand_positions` is for.

## Why a curated map is acceptable here

The project forbids registries whose COMPLETENESS is required for correctness. This is
not one: a missing synonym means no expansion, which is exactly the behaviour that
exists today. Adding `k8s` cannot break a search for `helm`. The list is a quality
input, not an invariant — unlike, say, the node labels that must all be indexed, where a
gap silently costs a table scan.
"""

from __future__ import annotations

from typing import Literal

__all__ = [
    "MAX_EXPANDED_TERMS",
    "MatchMode",
    "expand_positions",
    "expand_query",
    "lexical_rank_expression",
    "positional_match_predicate",
]

#: Which question a positional predicate asks: "every word" (what was asked) or "any word"
#: (what a looser reading would have found). Spelled as a type so a third spelling cannot be
#: invented at a call site — the two words are also the Cypher list predicates themselves.
MatchMode = Literal["all", "any"]

#: Cap on the terms handed to Cypher. A long query would otherwise become dozens of
#: `CONTAINS` clauses over every node in the project.
#:
#: It bounds what expansion INVENTS, never what the caller typed. In the positional shape
#: that distinction is load-bearing: dropping a whole position would turn "both words" into
#: "one word" — the caller's query silently widened by a resource limit. A twenty-word query
#: therefore keeps its twenty required words and loses only variants.
MAX_EXPANDED_TERMS = 12

#: Below this length a term is left alone. Stripping suffixes off short identifiers
#: destroys them — `has` → `ha`, `ids` → `id` — and a two-character `CONTAINS` matches
#: almost every row in the graph.
_MIN_STEM_LENGTH = 6

#: A term this code INVENTS must be distinctive on its own. Measured, not guessed —
#: see `_is_admissible_derived`.
_MIN_DERIVED_LENGTH = 5


def _is_admissible_derived(term: str) -> bool:
    """May expansion invent ``term``? Five characters or more, or carrying a digit.

    ## Why a bar exists at all

    Shipped without one, and live use broke it within the hour:
    `list_knowledge(name_match="response budget")` returned *respawn*,
    *responsibility* and *responses*, because `response` expanded down to `resp`.

    Sampling the graph showed that is not one bad pair but a property of substring
    matching. Every short alphabetic abbreviation occurs inside unrelated words and
    across camelCase boundaries, and what it pulls in is the WRONG CONCEPT — which makes
    it a correctness problem, not a volume one:

    ======== ============================== ====================
    derived  pulls in                       concept
    ======== ============================== ====================
    ``auth`` ``author``, ``oauth_state``    not authentication
    ``db``   ``RetiredBadge``               not a database
    ``err``  ``override``, ``OrderRepo…``   not an error
    ``ws``   ``ShowMoreRows``               not a websocket
    ``fs``   ``offset``, ``_refs``          not a filesystem
    ``req``  ``require``, ``requirements``  not a request
    ======== ============================== ====================

    ## Why this particular bar

    It cuts exactly along the useful direction. An agent types the ABBREVIATION and wants
    the full word (`cfg` → `config`), and that direction survives because the full word
    is long. The reverse — making a precise query imprecise by adding a fuzzy short term
    — is what gets blocked. A digit is an escape hatch for genuinely distinctive short
    tokens: `k8s`, `i18n`, `l10n` cannot occur inside another word, which is why the
    acceptance criterion still holds in both directions.

    The bar, rather than the curated pair list, is what makes this safe — so adding a
    careless pair later cannot reintroduce the defect.

    It matters wherever a derived term is an ALTERNATIVE (`expand_query`), because there a
    fuzzy short term wins rows on its own. Where a term merely satisfies one required
    position (`expand_positions`), the same term narrows instead of widening — which is why
    the bar guards invented terms only, in both shapes.
    """
    return len(term) >= _MIN_DERIVED_LENGTH or any(c.isdigit() for c in term)

#: Suffixes worth stripping, longest first so `ations` beats `s`. Deliberately small:
#: this is identifier text, not prose, and an aggressive stemmer on code names produces
#: matches nobody asked for.
_SUFFIXES = ("ations", "ation", "ings", "ing", "ers", "er", "ies", "ed", "es", "s")

#: Development vocabulary that means the same thing. Written one way and read in both
#: directions, so the map stays half the size and cannot disagree with itself. Which
#: directions actually survive is decided by `_is_admissible_derived`, not by this list:
#: in practice `cfg` → `config` passes and `config` → `cfg` does not, because a
#: three-letter substring matcher means nothing.
#:
#: Entries are two SPELLINGS OF ONE THING — an abbreviation and what it abbreviates.
#: Related-but-different concepts are deliberately absent: `api`/`endpoint` was measured
#: and rejected here (it only added 11% to the match set, so volume was not the problem)
#: because an API is an interface and an endpoint is one address of it. Substituting one
#: for the other silently answers a different question than the one asked. That kind of
#: relation is what semantic expansion is for, and putting it in a lexical table would
#: make this list a place where a search quietly changes meaning.
_SYNONYM_PAIRS: tuple[tuple[str, str], ...] = (
    ("k8s", "kubernetes"),
    ("cfg", "config"),
    ("config", "configuration"),
    ("auth", "authentication"),
    ("authz", "authorization"),
    ("db", "database"),
    ("repo", "repository"),
    ("svc", "service"),
    ("env", "environment"),
    ("i18n", "internationalization"),
    ("l10n", "localization"),
    ("msg", "message"),
    ("req", "request"),
    ("resp", "response"),
    ("err", "error"),
    ("util", "utility"),
    ("impl", "implementation"),
    ("init", "initialize"),
    ("mgr", "manager"),
    ("ctx", "context"),
    ("fs", "filesystem"),
    ("ws", "websocket"),
    ("mq", "queue"),
    ("pkg", "package"),
)


def _synonym_index() -> dict[str, set[str]]:
    """Both directions of every pair, built once from the one-way list."""
    index: dict[str, set[str]] = {}
    for left, right in _SYNONYM_PAIRS:
        index.setdefault(left, set()).add(right)
        index.setdefault(right, set()).add(left)
    return index


_SYNONYMS = _synonym_index()


def _stem(word: str) -> str | None:
    """A crude stem, or ``None`` when no suffix yields a usable one.

    Walks the suffix list longest-first and returns the first stem that CLEARS the
    admissibility bar — it does not stop at the first suffix that merely matches.

    That distinction was a real defect, found by the AM-8.1.b retrieval benchmark on its
    first run (`orders table` returned nothing at all). `orders` hits `ers` first, giving
    `ord`, which fails the bar — and the old code returned `None` there, never trying `s`
    and its perfectly good `order`. Measured over 24 common code plurals, 15 lost a
    recoverable stem that way: `orders`, `filters`, `parsers`, `workers`, `servers`,
    `headers`, `tables` — all words an agent actually types.

    The bar itself is unchanged and still does its job: a stem is a substring matcher like
    any other derived term, so `callers` may reach `caller` but never `call`, which would
    match every call site in the graph.
    """
    if len(word) < _MIN_STEM_LENGTH:
        return None
    for suffix in _SUFFIXES:
        if word.endswith(suffix):
            stem = word[: -len(suffix)]
            if _is_admissible_derived(stem):
                return stem
    return None


def _variants(word: str) -> tuple[str, ...]:
    """The word itself first, then every admissible spelling of the same thing.

    Position 0 is always the caller's own word: expansion adds, it never replaces what was
    typed. The rest are INVENTED and so face `_is_admissible_derived`.
    """
    variants: list[str] = [word]
    for synonym in sorted(_SYNONYMS.get(word, ())):
        if _is_admissible_derived(synonym) and synonym not in variants:
            variants.append(synonym)
    stem = _stem(word)
    if stem and stem not in variants:
        variants.append(stem)
    return tuple(variants)


def _cap_positions(positions: list[tuple[str, ...]]) -> tuple[tuple[str, ...], ...]:
    """Trim variants until the total fits `MAX_EXPANDED_TERMS`, never dropping a position.

    Trimming a position away would loosen the conjunction — the caller would silently be
    answered a broader question than they asked because of a resource limit. So the words
    are kept whatever the count, and only variants (from the back, round-robin, so no single
    position loses everything first) are given up.
    """
    kept = [list(position[:1]) for position in positions]
    budget = MAX_EXPANDED_TERMS - len(kept)
    depth = 1
    while budget > 0 and any(len(position) > depth for position in positions):
        for index, position in enumerate(positions):
            if budget <= 0:
                break
            if len(position) > depth:
                kept[index].append(position[depth])
                budget -= 1
        depth += 1
    return tuple(tuple(position) for position in kept)


def expand_positions(query: str) -> tuple[tuple[str, ...], ...]:
    """``query`` as a conjunction of positions, each holding a word and its variants.

    One position per word, lowercased (every caller matches against `toLower(...)`; keeping
    case would only invite one of them to compare it raw). Returns ``()`` for an empty
    query — the caller must then emit no filter at all, because a filter of "no positions"
    is vacuously true and would return the whole project.

    ## Why the structure, rather than a stricter term bar

    A surface that cannot rank has nothing to push a weak match below a good one, so on it
    the flat OR list of `expand_query` is a defect: measured on the live base,
    `list_knowledge(name_match="response budget")` returned SEVEN entries and not one of
    them contained both words — «Turn budget measures silence», «T9.5 budget enforcement»,
    «ListPointHashes is paginated». Every row was a false positive produced by splitting,
    and nothing in the answer said so.

    The knowledge base already carried the rule that would have prevented it ("a surface
    without a rank needs a stricter term bar, not the same one") and the code never got it.
    Raising the bar there would have been the wrong repair anyway: it treats a lost
    STRUCTURE as if it were a noisy vocabulary. Requiring every position instead makes
    precision a property of the filter, so there is no rule left to forget — the same
    "answer it with the shape of the data, not with a rule" move as the provisional layer.

    What the split was for survives: `council agent` still reaches `CouncilAgentService`,
    because both words are substrings of it, which is exactly what a phrase containing a
    space cannot do to code.

    Word order is not required. `budget response` and `response budget` return the same
    entries, which is right for a title filter — a title is prose, and prose puts the words
    in whatever order reads well.
    """
    cleaned = " ".join(query.split())
    if not cleaned:
        return ()
    return _cap_positions([_variants(word) for word in cleaned.lower().split()])


def expand_query(query: str) -> list[str]:
    """Terms worth matching for ``query`` on a RANKED surface, most literal first.

    Returns ``[]`` for an empty query — NOT ``[""]``, which as a `CONTAINS` argument
    matches every node in the project.

    The caller's exact phrase always comes first and always survives the cap: whatever
    else expansion adds, the thing that was actually asked for must not be the thing
    that gets dropped.

    ## Why this stays an OR list here, and why it may not be one everywhere

    Only `search_entities` reads this, and it has `lexical_rank_expression` +
    `name_hit_count_expression`: rows matching both words sort above rows matching one, so
    a one-word match appends below the answer instead of displacing it.

    Making this surface conjunctive too was measured on the AM-8 corpus rather than argued,
    and it LOSES recall: `orders table` legitimately answers with `aggregate/Order`, whose
    name carries no `table` at all. A ranked surface can afford to return it low; a
    rank-less one cannot afford to return it at position one. That is why the two surfaces
    read the same expansion through different shapes — see `expand_positions`.
    """
    cleaned = " ".join(query.split())
    if not cleaned:
        return []

    terms: list[str] = [cleaned]
    seen: set[str] = {cleaned.lower()}

    def add(term: str) -> None:
        lowered = term.lower()
        if term and lowered not in seen:
            seen.add(lowered)
            terms.append(term)

    words = cleaned.lower().split()
    for word in words:
        # The WORD itself, for a multi-word query only — for a single word it is already
        # the phrase (AM-4.9). Code contains no spaces, so a phrase-only match cannot reach
        # `council-agent` or `CouncilAgentService` from the query `council agent`: that
        # returned zero rows on the live graph. Here the word is an ALTERNATIVE rather than
        # a requirement, so it faces the same distinctiveness bar as any derived term —
        # `db user` must not contribute `db`, which matches half the graph. (Under
        # `expand_positions` the same `db` is safe, because there it narrows instead.)
        #
        # Splitting is only safe here because of AM-4.8's ranking, which puts rows matching
        # BOTH words above rows matching one. Either change alone is worse than the pair: the
        # split without the ranking floods, the ranking without the split has almost nothing
        # to order.
        if len(words) > 1 and _is_admissible_derived(word):
            add(word)
        for synonym in sorted(_SYNONYMS.get(word, ())):
            if _is_admissible_derived(synonym):
                add(synonym)
        stem = _stem(word)
        if stem:
            add(stem)

    return terms[:MAX_EXPANDED_TERMS]


def positional_match_predicate(lowered_property: str, *, mode: MatchMode = "all") -> str:
    """Cypher predicate over ``$name_positions`` for a rank-less surface.

    ``mode="all"`` is the answer to the caller's question: every position satisfied by some
    variant. ``mode="any"`` answers the DIFFERENT question "how much would a looser reading
    have found", which is what turns an empty page into a next step instead of a dead end.

    Both come from one string, one word apart, and take the same parameter — so the strict
    read and the loose count cannot drift into describing different sets of entries.
    """
    return (
        f"{mode}(pos IN $name_positions "
        f"WHERE any(term IN pos WHERE {lowered_property} CONTAINS term))"
    )


def lexical_rank_expression() -> str:
    """Cypher expression ranking a row by how literally its NAME matched (AM-4.2, AM-4.8).

    0 = the name IS the query, 1 = the name starts with it, 2 = the name contains the whole
    phrase, 3 = it matched some other way (a single term, an expansion, or the path). Sorted
    ascending, so the entity the caller named comes first and expansion can only add rows
    BELOW it, never displace it.

    Tier 2 is new (AM-4.8). Without it, a name that contains the caller's whole phrase ranked
    identically to one that merely matched a stemmed fragment somewhere in its path.
    """
    return (
        "CASE "
        "WHEN toLower(coalesce(n.name, '')) = toLower($query) THEN 0 "
        "WHEN toLower(coalesce(n.name, '')) STARTS WITH toLower($query) THEN 1 "
        "WHEN toLower(coalesce(n.name, '')) CONTAINS toLower($query) THEN 2 "
        "ELSE 3 END"
    )


def name_hit_count_expression() -> str:
    """Cypher expression counting how many expanded terms the row's NAME matches (AM-4.8).

    The second sort key, descending. A multi-word query has no exact or prefix match by
    construction, so before this every row landed in the same tier and the tie was broken by
    name — that is, alphabetically. On the live graph `orders table` found `table/orders` at
    position 14: correct answer, useless placement.

    Counting name hits separates "this entity is about both words" from "one of its path
    segments happened to contain one of them".
    """
    return "size([t IN $terms WHERE toLower(coalesce(n.name, '')) CONTAINS t])"
