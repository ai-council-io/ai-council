"""Synonyms and stemming for the lexical half of search (AM-4.2).

The lexical search is one `CONTAINS` against a single string, so `k8s` and `kubernetes`
are simply different queries and an agent that guesses the wrong one finds nothing. The
acceptance criterion is exactly that pair.

## Expansion trades precision for recall, so ordering has to defend precision

More terms match more rows. With `ORDER BY n.name` — which is what the search does
today — an expanded match can outrank the entity the caller literally typed, and the
result is a search that got *worse* while its recall metric improved.

So expansion comes with a rank: an exact hit on the original query sorts above a hit on
a synonym or a stem. Recall goes up, and the thing you asked for still comes first.

That defence exists only where there IS an order to defend with. On a surface that cannot
rank — `list_knowledge`, whose contract is newest-first — the same flat term list turned a
two-word question into seven answers about one of the words, so there precision has to come
from the filter instead: `expand_positions` keeps the query's structure and requires every
word. One vocabulary, two shapes; see `TestTheTwoShapesOfOneExpansion`.

## The synonym map is a quality list, not a correctness registry

The project forbids registries whose COMPLETENESS is required for correctness. This one
is not: a missing synonym means no expansion, which is exactly today's behaviour. Adding
`k8s` cannot break a search for `helm`. That is why a curated map is acceptable here
where it would not be for, say, node labels that must all be indexed.
"""

from __future__ import annotations

from graph_service.domain.query_expansion import (
    MAX_EXPANDED_TERMS,
    expand_positions,
    expand_query,
    lexical_rank_expression,
    positional_match_predicate,
)
from graph_service.domain.search import _build_search_cypher


class TestSynonyms:
    def test_the_acceptance_pair_expands_both_ways(self) -> None:
        assert "kubernetes" in expand_query("k8s")
        assert "k8s" in expand_query("kubernetes")

    def test_common_development_abbreviations_are_covered(self) -> None:
        for short, long in (
            ("cfg", "config"),
            ("auth", "authentication"),
            ("db", "database"),
            ("repo", "repository"),
        ):
            expanded = expand_query(short)
            assert long in expanded, f"{short!r} did not expand to {long!r}: {expanded}"

    def test_the_original_term_always_survives_expansion(self) -> None:
        """Expansion adds; it must never replace what the caller typed."""
        for query in ("k8s", "kubernetes", "somethingunknown"):
            assert query in expand_query(query)

    def test_an_unknown_term_expands_to_itself_only(self) -> None:
        """No synonym is not an error, it is today's behaviour."""
        assert expand_query("frobnicator") == ["frobnicator"]

    def test_matching_is_case_insensitive_like_the_search_itself(self) -> None:
        assert "kubernetes" in expand_query("K8S")

    def test_related_concepts_are_not_treated_as_synonyms(self) -> None:
        """The table holds two spellings of one thing, not two related things.

        `api` → `endpoint` was measured on live data and rejected: an API is an
        interface, an endpoint is one address of it, and substituting one for the other
        answers a different question than the one asked. Semantic neighbours are
        AM-4.4's job; a lexical table must not become a place where the meaning of a
        search quietly changes.
        """
        assert "endpoint" not in expand_query("api")
        assert "api" not in expand_query("endpoint")

    def test_a_multi_word_query_expands_per_word_and_keeps_the_phrase(self) -> None:
        expanded = expand_query("k8s config")
        assert "k8s config" in expanded, "the phrase the caller typed was dropped"
        assert any("kubernetes" in term for term in expanded)


class TestADerivedTermMustBeDistinctive:
    """Found in live use, one iteration after shipping the expansion.

    `list_knowledge(name_match="response budget")` came back with *respawn*,
    *responsibility* and *responses*, because `response` expanded DOWN to `resp` and a
    four-character `CONTAINS` is a prefix of unrelated English words.

    Sampling the graph showed this is not one bad pair but a property of substring
    matching. Every short alphabetic abbreviation matches across camelCase boundaries and
    inside unrelated words, and the extra matches are the WRONG CONCEPT, which makes it a
    correctness problem rather than a volume one:

    | derived | pulls in | concept |
    |---|---|---|
    | `auth` | `author`, `oauth_state` | not authentication |
    | `db` | `RetiredBadge`, `…edBefore…` | not a database |
    | `err` | `override`, `OrderRepository` | not an error |
    | `ws` | `ShowMoreRows` | not a websocket |
    | `fs` | `offset`, `_refs` | not a filesystem |
    | `req` | `require`, `requirements` | not a request |

    So a derived term has to be distinctive on its own: five characters or more, or
    carrying a digit. That keeps the direction agents actually need — they type the
    abbreviation and want the full word — and blocks the direction that makes a precise
    query imprecise. It matters most for `list_knowledge`, which has no relevance rank to
    push a weak match down.
    """

    def test_the_defect_that_prompted_this(self) -> None:
        assert "resp" not in expand_query("response")

    def test_no_short_abbreviation_is_ever_invented(self) -> None:
        for query, forbidden in (
            ("authentication", "auth"),
            ("database", "db"),
            ("error", "err"),
            ("websocket", "ws"),
            ("filesystem", "fs"),
            ("request", "req"),
            ("context", "ctx"),
            ("config", "cfg"),
            ("service", "svc"),
            ("implementation", "impl"),
            ("initialize", "init"),
            ("environment", "env"),
        ):
            assert forbidden not in expand_query(query), (
                f"{query!r} expanded to {forbidden!r}, which matches unrelated words"
            )

    def test_the_useful_direction_still_works(self) -> None:
        """An agent types the abbreviation and wants the full word."""
        for short, long in (
            ("resp", "response"),
            ("cfg", "config"),
            ("db", "database"),
            ("ws", "websocket"),
            ("req", "request"),
        ):
            assert long in expand_query(short), f"{short!r} lost {long!r}"

    def test_a_digit_makes_a_short_term_distinctive(self) -> None:
        """`k8s` is three characters and cannot occur inside another word."""
        assert "k8s" in expand_query("kubernetes")
        assert "i18n" in expand_query("internationalization")

    def test_the_bar_is_on_derived_terms_only(self) -> None:
        """What the caller typed is never second-guessed."""
        assert "db" in expand_query("db")
        assert "ws" in expand_query("ws")


class TestStemming:
    def test_an_inflected_word_finds_its_root(self) -> None:
        assert "authenticat" in " ".join(expand_query("authenticating"))

    def test_a_plural_finds_its_singular(self) -> None:
        assert any(term == "convention" for term in expand_query("conventions"))

    def test_a_stem_short_enough_to_be_a_common_word_is_refused(self) -> None:
        """`callers` → `call` would match every call site in the graph.

        Same distinctiveness bar as synonyms, for the same reason: the stem is a
        substring matcher, and a four-letter one means nothing.
        """
        assert "call" not in expand_query("callers")
        assert "quer" not in expand_query("queries")

    def test_short_words_are_not_stemmed_into_nonsense(self) -> None:
        """Stripping suffixes off short identifiers destroys them.

        `has` must not become `ha`, and `ids` must not become `id` — in code those are
        different things, and a two-character CONTAINS matches almost everything.

        The bound is on terms expansion INVENTED. A short query is the caller's own
        business and always survives verbatim; what must not happen is us manufacturing
        a two-character term nobody asked for.
        """
        for short in ("has", "ids", "is", "os"):
            invented = [term for term in expand_query(short) if term != short]
            assert all(len(term) >= 3 for term in invented), (
                f"{short!r} produced an invented term shorter than three characters: "
                f"{invented}"
            )

    def test_stemming_never_produces_an_empty_term(self) -> None:
        """An empty CONTAINS matches every row in the graph."""
        for query in ("s", "ed", "ing", "es"):
            assert all(term for term in expand_query(query))


class TestBounds:
    def test_expansion_is_bounded(self) -> None:
        """A long query must not turn into a hundred CONTAINS clauses."""
        expanded = expand_query("k8s config auth db repo service api cluster node pod")
        assert len(expanded) <= MAX_EXPANDED_TERMS

    def test_the_original_query_survives_truncation(self) -> None:
        """If anything is dropped by the cap, it must not be what was asked for."""
        query = "k8s config auth db repo service api cluster node pod"
        assert query in expand_query(query)

    def test_an_empty_query_expands_to_nothing(self) -> None:
        """Not to `[""]` — an empty CONTAINS matches the whole graph."""
        assert expand_query("") == []
        assert expand_query("   ") == []

    def test_duplicates_are_collapsed(self) -> None:
        expanded = expand_query("config config")
        assert len(expanded) == len(set(expanded))


class TestRankingDefendsPrecision:
    def test_the_rank_expression_prefers_the_literal_query(self) -> None:
        """Otherwise expansion improves recall by making the search worse."""
        expression = lexical_rank_expression()
        assert "$query" in expression, (
            "the rank does not reference the original query, so an expanded hit can "
            "outrank the entity the caller actually named"
        )

    def test_the_rank_is_a_sortable_number(self) -> None:
        expression = lexical_rank_expression()
        assert "CASE" in expression.upper()
        for score in ("0", "1", "2"):
            assert score in expression


class TestTheSearchCypherActuallyUsesTheExpansion:
    """The expansion is worthless if `_build_search_cypher` still matches one string.

    Asserted against the real builder rather than a reimplementation of it — an earlier
    block in this programme shipped a test that looped over guessed constant names and
    passed while asserting nothing.
    """

    def test_the_lexical_condition_matches_any_expanded_term(self) -> None:
        cypher, params = _build_search_cypher("k8s", "", None)
        assert "$terms" in cypher, "the cypher still matches a single string"
        assert "kubernetes" in params["terms"]

    def test_the_terms_are_lowercased_for_the_contains(self) -> None:
        """`CONTAINS` is not case-insensitive; only `toLower(n.…)` is."""
        _cypher, params = _build_search_cypher("K8S Config", "", None)
        assert all(term == term.lower() for term in params["terms"]), params["terms"]

    def test_results_are_ordered_by_how_literally_they_matched(self) -> None:
        cypher = _build_search_cypher("config", "", None)[0]
        order_by = cypher[cypher.index("ORDER BY"):]
        assert "rank" in order_by, f"expansion can displace the exact hit: {order_by}"
        assert order_by.index("rank") < order_by.index("n.name"), (
            "name sorts before relevance, so an expanded hit can outrank the "
            f"entity the caller named: {order_by}"
        )

    def test_an_empty_query_adds_no_lexical_condition(self) -> None:
        """Browsing by label must not gain a `CONTAINS` over an empty term list."""
        cypher, params = _build_search_cypher("", "Class", None)
        assert "$terms" not in cypher
        assert "terms" not in params

    def test_property_filters_still_apply_alongside_the_expansion(self) -> None:
        cypher, params = _build_search_cypher("k8s", "", {"protocol": "grpc"})
        assert "$filter_0" in cypher
        assert params["filter_0"] == "grpc"
        assert "$terms" in cypher

    def test_the_expansion_is_a_parameter_never_string_concatenation(self) -> None:
        """The repository casts the cypher to `LiteralString` on this promise."""
        cypher = _build_search_cypher("k8s'; MATCH (x) DETACH DELETE x //", "", None)[0]
        assert "DETACH DELETE" not in cypher
        assert "MATCH (x)" not in cypher


class TestTheStemmerTriesEverySuffixNotJustTheFirstThatMatches:
    """Found by the AM-8.1.b retrieval benchmark on its first run: `orders table` → 0 results.

    `_stem` walked the longest-first suffix list, and on the FIRST suffix that MATCHED it
    returned the stem or `None`. So `orders` (6 chars) hit `ers`, produced `ord` (3), failed
    the admissibility bar, and gave up — never trying `s`, which yields the perfectly good
    `order`.

    The bar is right and stays: `callers` → `call` would match every call site. What was
    wrong is treating "this suffix produced junk" as "this word cannot be stemmed". Measured
    over 24 common code plurals, 15 lost a recoverable stem this way — `orders`, `filters`,
    `parsers`, `workers`, `servers`, `headers`, `tables` among them, all words an agent
    actually types.
    """

    def test_orders_stems_to_order(self) -> None:
        """The case the benchmark caught: `ers` yields junk, `s` yields the answer."""
        assert expand_query("orders") == ["orders", "order"]

    def test_the_other_ers_plurals_recover_their_stem(self) -> None:
        for word, stem in (
            ("filters", "filter"),
            ("parsers", "parser"),
            ("workers", "worker"),
            ("servers", "server"),
            ("headers", "header"),
            ("routers", "router"),
        ):
            assert stem in expand_query(word), f"{word} lost its stem"

    def test_tables_stems_to_table(self) -> None:
        assert "table" in expand_query("tables")

    def test_the_admissibility_bar_still_blocks_a_junk_stem(self) -> None:
        """The guard this fix must not weaken: no term short enough to match everything.

        `callers` may reach `caller`, but never `call`.
        """
        terms = expand_query("callers")
        assert "call" not in terms
        assert "caller" in terms

    def test_a_word_with_no_admissible_stem_still_yields_only_itself(self) -> None:
        """`users` → `us` and `user` are both below the bar; nothing is invented."""
        assert expand_query("users") == ["users"]

    def test_a_multi_word_query_now_reaches_its_stems(self) -> None:
        """The benchmark's actual failing question. `orders table` returned nothing at all.

        The exact phrase stays first — expansion may only add terms below it.
        """
        terms = expand_query("orders table")
        assert terms[0] == "orders table"
        assert "order" in terms

    def test_a_multi_word_query_now_contributes_its_words_too(self) -> None:
        """This assertion was the OPPOSITE until AM-4.9, and the old one is worth remembering.

        It pinned the asymmetry that the STEM of a word became a term while the word itself
        did not, and said splitting was "a decision to take deliberately rather than a side
        effect". `council agent` returning zero rows on the live graph is what made the
        decision: code contains no spaces, so a phrase-only match cannot reach
        `council-agent` or `CouncilAgentService`.
        """
        terms = expand_query("orders table")
        assert terms[0] == "orders table"
        assert "order" in terms, "the stem"
        assert "orders" in terms, "the word itself (AM-4.9)"
        assert "table" in terms, "the word itself (AM-4.9)"


class TestAMultiWordQueryContributesItsWords:
    """AM-4.9, found live right after AM-4.8 shipped: `council agent` returned NOTHING.

    Code does not contain the spaces a person types. The entities are `council-agent`,
    `CouncilAgentService`, `install-council-agent.sh` — none of them contains the literal
    string `council agent`, so a phrase-only match finds zero rows. This was never a
    regression; multi-word queries had always been dead unless a stem happened to fire.

    Splitting is only safe BECAUSE of AM-4.8's ranking: words widen recall, and `name_hits`
    keeps the rows matching BOTH words above the rows matching one. Either change alone is
    worse than the pair — split without the ranking floods, ranking without the split has
    almost nothing to order.

    The distinctiveness bar still applies. A query word is narrower than the phrase it came
    from, so `db user` must not contribute `db`, which matches half the graph.
    """

    def test_the_phrase_still_comes_first(self) -> None:
        assert expand_query("council agent")[0] == "council agent"

    def test_each_word_becomes_a_term(self) -> None:
        terms = expand_query("council agent")
        assert "council" in terms
        assert "agent" in terms

    def test_a_word_below_the_distinctiveness_bar_is_not_contributed(self) -> None:
        """`db` as a substring matches `RetiredBadge` and `…edBefore…` — not a database."""
        terms = expand_query("db user")
        assert "db" not in terms

    def test_a_single_word_query_is_unchanged(self) -> None:
        """The word IS the phrase, so nothing is added and nothing is duplicated."""
        assert expand_query("frobnicator") == ["frobnicator"]

    def test_hyphenated_code_is_reachable_from_spaced_input(self) -> None:
        """The actual live failure: the entity is `council-agent`, the query has a space."""
        assert any(t == "council" for t in expand_query("council agent"))


class TestTheTwoShapesOfOneExpansion:
    """A flat OR list and a conjunction of positions, from one vocabulary (AF-30).

    `expand_query` feeds `search_entities`, which ranks; `expand_positions` feeds
    `list_knowledge`, which cannot. The shapes are not interchangeable and the difference is
    the whole point: on the ranked surface a one-word match appends below the answer, on the
    rank-less one it displaced the answer — measured, seven false positives out of seven.
    """

    def test_a_position_holds_the_word_first_then_its_spellings(self) -> None:
        assert expand_positions("k8s") == (("k8s", "kubernetes"),)
        assert expand_positions("db user") == (("db", "database"), ("user",))

    def test_one_position_per_word(self) -> None:
        assert [p[0] for p in expand_positions("response budget")] == ["response", "budget"]

    def test_the_callers_own_word_is_never_second_guessed(self) -> None:
        """`db` is barred as an OR ALTERNATIVE and kept as a REQUIREMENT.

        The bar exists because a short substring wins unrelated rows on its own. Requiring it
        cannot do that — it only narrows — so barring it here would drop a word the caller
        typed, which no rule in this module permits.
        """
        assert "db" not in expand_query("db user")
        assert expand_positions("db user")[0][0] == "db"

    def test_positions_are_lowercased_for_the_predicate_that_uses_them(self) -> None:
        assert expand_positions("Response BUDGET") == (("response",), ("budget",))

    def test_an_empty_query_yields_no_positions(self) -> None:
        """`all()` over an empty list is vacuously true, so "no positions" must mean
        "emit no filter" — not "match the whole project"."""
        assert expand_positions("") == ()
        assert expand_positions("   ") == ()

    def test_the_predicate_is_built_from_the_positions_parameter(self) -> None:
        strict = positional_match_predicate("toLower(k.title)")
        loose = positional_match_predicate("toLower(k.title)", mode="any")
        assert strict == (
            "all(pos IN $name_positions "
            "WHERE any(term IN pos WHERE toLower(k.title) CONTAINS term))"
        )
        assert loose == strict.replace("all(pos", "any(pos", 1)
