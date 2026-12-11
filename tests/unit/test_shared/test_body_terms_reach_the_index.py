"""An identifier that lives in an entry's BODY must be findable, and the seam has two halves.

## The defect this closes

`search_tokens` reads `name`, else `title`, else the FQN tail — never a body. That is right for
collections whose points ARE names, and it left the knowledge index unable to answer the shape of
question agents most often ask. Measured on the live stand: query with one identifier used three
or more times in an entry's body and absent from its title, and the entry comes back at

    R@10 0.283      against 0.750 for prose questions on the same index

while 95-98 % of entries carry an identifier in their body. Nothing answered a name living there:
the lexical half could not see it, and one token is not a passage for the vector half.

## Why the writer fills it instead of the stamper deriving it

`stamp_search_tokens` derives everything on the write path precisely so no writer has to
remember — a field a writer must fill is missing from whichever writer is added next, invisibly.
This is the one exception, and it is forced: the payload's `text` is capped at 512 characters and
11.6 % of entries have no identifier inside that window. Only the writer holds the whole body.

So the exception is paid for with a gate that reads the WRITER, not a list of field names.
"""

from __future__ import annotations

import inspect

from ai_council_shared.identifier_tokens import (
    BODY_TERMS_FIELD,
    SEARCH_PREFIXES_FIELD,
    SEARCH_TOKENS_FIELD,
    stamp_search_tokens,
)


class TestTheStamperTakesThem:
    def test_body_terms_join_the_searchable_string(self) -> None:
        payload = {"title": "A conclusion about nothing", BODY_TERMS_FIELD: "avg_lcom ClickHouse"}

        stamped = stamp_search_tokens(dict(payload))

        assert "lcom" in stamped[SEARCH_TOKENS_FIELD]
        assert "click" in stamped[SEARCH_TOKENS_FIELD]
        assert stamped[SEARCH_TOKENS_FIELD] == stamped[SEARCH_PREFIXES_FIELD], (
            "the two fields must carry the same string — a point whose prefix field is short of "
            "the exact one is unreachable by exactly the long queries the prefix rule serves"
        )

    def test_the_title_is_still_there(self) -> None:
        """The control: body terms must ADD, not replace."""
        stamped = stamp_search_tokens(
            {"title": "Supersession is declared", BODY_TERMS_FIELD: "avg_lcom"},
        )

        assert "supersession" in stamped[SEARCH_TOKENS_FIELD]
        assert "lcom" in stamped[SEARCH_TOKENS_FIELD]

    def test_a_point_without_them_is_unchanged(self) -> None:
        """Every other collection sends no body terms and must be stamped exactly as before."""
        assert stamp_search_tokens({"name": "BookRepository"})[SEARCH_TOKENS_FIELD] == (
            "book repository"
        )

    def test_body_terms_alone_still_produce_a_searchable_point(self) -> None:
        """An entry with no derivable name is not a reason to leave it out of the index."""
        stamped = stamp_search_tokens({BODY_TERMS_FIELD: "avg_lcom"})

        assert stamped[SEARCH_TOKENS_FIELD] == "avg lcom"

    def test_tokenisation_is_the_same_on_both_sides(self) -> None:
        """`avg_lcom` in a body and `avg_lcom` in a query must reduce to the same tokens.

        Stamping the raw string instead would index `avg_lcom` whole while the query splits into
        `avg` and `lcom`, and the two would never meet — a text index over a field one side
        spells differently is an index that silently matches nothing.
        """
        from ai_council_shared.identifier_tokens import token_query_fields

        stamped = stamp_search_tokens({BODY_TERMS_FIELD: "avg_lcom"})
        query = {t for _field, t in token_query_fields("avg_lcom")}

        assert query <= set(stamped[SEARCH_TOKENS_FIELD].split())


def test_the_knowledge_writer_actually_fills_it() -> None:
    """Derived from the WRITER, because the stamper cannot derive this one itself.

    A test naming the field would pass on a writer that stopped filling it — and the failure is
    silent, exactly as this module's docstring warns: the text index simply never returns those
    points again.
    """
    from rag_service import knowledge_index

    src = inspect.getsource(knowledge_index)
    assert "BODY_TERMS_FIELD" in src, (
        "the one writer that holds a whole body no longer puts its identifiers on the point; "
        "the knowledge text index is back to answering titles only"
    )
    assert "subject_terms_ranked(content" in src, (
        "body terms must come from the CONTENT, not from the capped text — 11.6 % of entries "
        "carry no identifier in the first 512 characters"
    )
    assert "BODY_TERM_COUNTS_FIELD" in src, (
        "the use-counts no longer travel with the terms, so the text index is back to "
        "filtering without ranking — measured cost: median rank 8 among 20-50 equal matches"
    )
