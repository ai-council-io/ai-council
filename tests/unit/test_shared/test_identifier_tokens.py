"""Splitting code identifiers into searchable tokens (AM-13.1.a).

The capability: `getUserById` should be findable by `user id`. That needs the identifier broken
into the words a person would type, and the splitting rules are the well-defined half of the
block — abbreviation MATCHING (`usr` ↔ `user`) is a separate rule that has to be measured against
real identifiers rather than invented, so it is AM-13.1.b.

## Why a tokenizer rather than more synonyms

The roadmap rejected the synonym route explicitly: a synonym table is hand-maintained and does not
scale to code identifiers. Splitting is mechanical and covers every name in the graph without
anyone curating anything.

## Why the AM-4.2 distinctiveness bar does NOT apply here

`expand_query` refuses derived terms under five characters because a short `CONTAINS` matches
inside unrelated words — `db` finds `RetiredBadge`. A TOKEN index matches whole tokens, so `id` as
a token cannot match `identity`; it matches only identifiers that actually contain `id` as a word.
The bar existed because of substring semantics, and dropping it here is a consequence of the
matching model, not an oversight.
"""

from __future__ import annotations

from ai_council_shared.identifier_tokens import (
    SEARCH_PREFIXES_FIELD,
    SEARCH_TOKENS_FIELD,
    search_tokens,
    token_query_fields,
    tokenize_identifier,
)


class TestCamelCase:
    def test_a_plain_camel_case_name(self) -> None:
        assert tokenize_identifier("getUserById") == ("by", "get", "id", "user")

    def test_a_pascal_case_name(self) -> None:
        assert tokenize_identifier("UserRepository") == ("repository", "user")

    def test_an_embedded_acronym_stays_whole(self) -> None:
        """`HTTPServer` is `http` + `server`, not `h`,`t`,`t`,`p`,`server`.

        A run of capitals is one word until the last capital, which starts the next — that
        last capital belongs to `Server`, and getting this wrong shreds every acronym in the
        codebase into single letters.
        """
        assert tokenize_identifier("HTTPServer") == ("http", "server")

    def test_a_trailing_acronym(self) -> None:
        assert tokenize_identifier("parseURL") == ("parse", "url")

    def test_a_lone_acronym(self) -> None:
        assert tokenize_identifier("HTTP") == ("http",)


class TestSnakeAndFriends:
    def test_snake_case(self) -> None:
        assert tokenize_identifier("get_user_by_id") == ("by", "get", "id", "user")

    def test_screaming_snake_case(self) -> None:
        assert tokenize_identifier("MAX_NOTE_CHARS") == ("chars", "max", "note")

    def test_kebab_case(self) -> None:
        """Directory and file names in this project are kebab (`vector-service`)."""
        assert tokenize_identifier("vector-service") == ("service", "vector")

    def test_a_dotted_path(self) -> None:
        assert tokenize_identifier("bookshop.domain.models") == (
            "bookshop", "domain", "models",
        )

    def test_a_file_path_with_extension(self) -> None:
        assert tokenize_identifier("src/bookshop/models.py") == (
            "bookshop", "models", "py", "src",
        )

    def test_mixed_separators_and_case(self) -> None:
        assert tokenize_identifier("api_v1/getUser-byId") == (
            "api", "by", "get", "id", "user", "v1",
        )


class TestDigits:
    def test_a_trailing_number_stays_with_its_word(self) -> None:
        """`v1` is one token: splitting it makes `v` — a letter that matches everything, and
        loses the only part that distinguishes `v1` from `v2`."""
        assert tokenize_identifier("apiV1") == ("api", "v1")

    def test_a_standalone_number_survives(self) -> None:
        assert "utf8" in tokenize_identifier("decode_utf8")

    def test_a_pure_number_is_kept(self) -> None:
        """`migration_047` — the number IS the identifying part."""
        assert tokenize_identifier("migration_047") == ("047", "migration")


class TestTheOutputContract:
    def test_tokens_are_lowercased(self) -> None:
        assert tokenize_identifier("UserID") == ("id", "user")

    def test_tokens_are_sorted_and_deduplicated(self) -> None:
        """Sorted so an index write is stable; deduplicated because a token appearing twice
        adds nothing and would skew any future frequency weighting."""
        assert tokenize_identifier("user_user_id") == ("id", "user")

    def test_empty_input_yields_nothing(self) -> None:
        assert tokenize_identifier("") == ()
        assert tokenize_identifier("___") == ()

    def test_single_letters_are_dropped(self) -> None:
        """A one-letter token matches a third of the codebase and distinguishes nothing.

        This is the ONE length rule that survives from AM-4.2's reasoning: not because of
        substring semantics, but because a single letter is not a word anyone searches for.
        """
        assert tokenize_identifier("aB_c") == ()
        assert tokenize_identifier("x_user") == ("user",)


class TestTheAcceptanceCasesSplitCompatibly:
    """The block's acceptance needs `usr_id`, `UserId` and `getUserById` on one query.

    Splitting gets two of the three onto shared tokens; `usr` ↔ `user` is the abbreviation rule
    of AM-13.1.b. Pinned here so the split half is demonstrably not the missing piece.
    """

    def test_userid_and_getuserbyid_share_tokens(self) -> None:
        a = set(tokenize_identifier("UserId"))
        b = set(tokenize_identifier("getUserById"))
        assert {"user", "id"} <= a & b

    def test_usr_id_splits_but_does_not_yet_reach_user(self) -> None:
        """States the remaining gap honestly rather than pretending splitting solved it."""
        assert tokenize_identifier("usr_id") == ("id", "usr")
        assert "user" not in tokenize_identifier("usr_id")


class TestTheTokenFieldForAQdrantPayload:
    """AM-13.1.b — what gets stored beside a point.

    ## Why the NAME and not the FQN

    AM-13.1.a's measurement over 4000 real FQNs contradicted the expectation: stopwords were
    4.1% of postings, while the real noise was structural — `py` 1289, `test` 1246,
    `council` 352, `ai` 325, `src` 282 out of 14 649. All of it comes from path and layer
    scaffolding rather than from the identifier a person types, and the payload already
    carries that identifier separately.

    So reading `name` removes the whole class at its source. That is why there is no stopword
    list here: a list is what the roadmap forbids, and it would have been treating the
    symptom of reading the wrong field.
    """

    def test_the_name_is_the_source(self) -> None:
        assert search_tokens({"name": "getUserById", "fqn": "p::python_function/a.b.c"}) == (
            "by get id user"
        )

    def test_the_structural_head_of_an_fqn_never_reaches_the_index(self) -> None:
        """The concrete regression: `py`, `src`, `council`, `ai` are the top-5 noise tokens
        of AM-13.1.a, and every one of them lives in the part this function does not read."""
        tokens = search_tokens({
            "name": "upgrade",
            "fqn": "p::python_function/ai-council.services.vector-service.src.migrations.upgrade",
            "file_path": "ai-council/services/vector-service/src/migrations/047_x.py",
        }).split()
        assert tokens == ["upgrade"]
        for noise in ("py", "src", "council", "ai", "services"):
            assert noise not in tokens

    def test_a_knowledge_entry_falls_back_to_its_title(self) -> None:
        """`architecture_insights` carries `title` and no `name` — measured on the stand,
        not assumed."""
        assert search_tokens({"title": "Branch dimension", "type": "decision"}) == (
            "branch dimension"
        )

    def test_the_fqn_tail_is_the_last_resort(self) -> None:
        assert search_tokens({"fqn": "p::arch_group/website_sale_dashboard"}) == (
            "dashboard sale website"
        )

    def test_nothing_derivable_yields_an_empty_string(self) -> None:
        """The caller omits the field entirely then — an empty token string would sit in the
        index carrying nothing."""
        assert search_tokens({"text": "some prose"}) == ""

    def test_a_blank_name_does_not_shadow_the_title(self) -> None:
        """A writer that sets `name=""` must not lose the entry's only readable label."""
        assert search_tokens({"name": "  ", "title": "Branch dimension"}) == "branch dimension"


class TestRoutingAQueryTokenToItsField:
    """Where AM-13.1.b's prefix rule finally becomes executable.

    An earlier `expand_prefix` implemented the rule against an in-memory vocabulary and never
    gained a caller (it has since been deleted),
    because at query time there is no vocabulary to hand it. Qdrant's prefix index IS that
    vocabulary, so the rule turns into a routing decision: which of the two indexed fields
    should this token be matched against.

    Verified against a real Qdrant before the code was written: `repo` →
    BookRepository/InMemoryBookRepository, `id` → UserId/getUserById/usr_id, `user id` → only
    the two carrying both words, and the two controls that had to come back DIFFERENT — `usr`
    reaches only `usr_id`, and `re` reaches nothing at all with `RetiredBadge` and `ReworkQueue`
    both indexed.
    """

    def test_a_long_token_goes_to_the_prefix_field(self) -> None:
        assert token_query_fields("repo") == ((SEARCH_PREFIXES_FIELD, "repo"),)

    def test_a_short_token_goes_to_the_exact_field(self) -> None:
        """`id` is a word, not a stem. Matching it as a prefix would return `identity` and
        `identifier` for a query about ids."""
        assert token_query_fields("id") == ((SEARCH_TOKENS_FIELD, "id"),)

    def test_a_two_letter_token_cannot_expand(self) -> None:
        """The bar, in the form that acts: at 2 the measurement found 621 links including
        `re` → `rework`. Routing it to the exact field is what makes that impossible."""
        assert token_query_fields("re") == ((SEARCH_TOKENS_FIELD, "re"),)

    def test_a_mixed_query_routes_each_token_on_its_own_length(self) -> None:
        assert token_query_fields("user id") == (
            (SEARCH_TOKENS_FIELD, "id"),
            (SEARCH_PREFIXES_FIELD, "user"),
        )

    def test_an_identifier_query_is_split_before_routing(self) -> None:
        """The reader's query goes through the same splitting the writer applied, so
        `getUserById` reaches the postings written for it."""
        assert token_query_fields("getUserById") == (
            (SEARCH_TOKENS_FIELD, "by"),
            (SEARCH_PREFIXES_FIELD, "get"),
            (SEARCH_TOKENS_FIELD, "id"),
            (SEARCH_PREFIXES_FIELD, "user"),
        )

    def test_a_cross_convention_query_produces_the_same_routing_as_the_camel_form(self) -> None:
        """The capability this whole path exists for: `find_by_user_id` and `findByUserId` are
        the same query once split, which is why one finds the other."""
        assert token_query_fields("find_by_user_id") == token_query_fields("findByUserId")

    def test_an_empty_query_routes_nothing(self) -> None:
        """A caller must be able to tell "no tokens" from "match everything" — an empty
        condition list would be an unfiltered scan."""
        assert token_query_fields("") == ()
        assert token_query_fields("a _ b") == ()
