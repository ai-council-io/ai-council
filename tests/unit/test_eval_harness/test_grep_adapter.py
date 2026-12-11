"""The grep baseline (AM-8.2.a).

The point of a baseline is to be the thing a person would actually do instead. So this
adapter is deliberately not clever: it searches file names and file contents for the query
string, ranks what it found, and expands each file to the entities defined in it — because
the corpus scores ENTITIES, and a comparison where one adapter returns paths and the other
returns entities measures nothing.

## What this baseline structurally cannot reach, and why that is the finding

`table/orders`, `aggregate/Order`, `arch_group/infrastructure` are not defined by any file —
they are derived by analysis. grep cannot return them at any k. That is not a flaw in the
baseline; it is the measurement. A scorecard that hid it by dropping those questions would be
comparing the graph path against a straw man.

## Ranking, and why name-before-content

A file whose NAME matches is what a person opens first, and it is what `grep -l` plus a glance
gives you. Content matches follow, ordered by how many lines matched — the crude frequency
signal a human reads off the grep output. Ties break on path so the run is reproducible.
"""

from __future__ import annotations

from ai_council_eval.adapters import GrepFile, grep_rank


def _files() -> list[GrepFile]:
    return [
        GrepFile(
            path="src/bookshop/domain/models.py",
            fqn="bookshop::file/src/bookshop/domain/models.py",
            text="class Book:\n    title: str\nclass Order:\n    book: Book\n",
            defines=(
                "bookshop::python_class/src.bookshop.domain.models.Book",
                "bookshop::python_class/src.bookshop.domain.models.Order",
            ),
        ),
        GrepFile(
            path="src/bookshop/domain/ports.py",
            fqn="bookshop::file/src/bookshop/domain/ports.py",
            text="class BookRepository:\n    def get_by_id(self): ...\n",
            defines=("bookshop::python_class/src.bookshop.domain.ports.BookRepository",),
        ),
        GrepFile(
            path="src/bookshop/api/routes.py",
            fqn="bookshop::file/src/bookshop/api/routes.py",
            text="def list_books_endpoint(): ...\n",
            defines=(),
        ),
    ]


class TestWhatGrepFinds:
    def test_a_content_match_returns_the_file_and_its_entities(self) -> None:
        ranked = grep_rank("BookRepository", _files())
        assert ranked[0] == "bookshop::file/src/bookshop/domain/ports.py"
        assert "bookshop::python_class/src.bookshop.domain.ports.BookRepository" in ranked

    def test_a_file_name_match_outranks_a_content_match(self) -> None:
        """What a person opens first, and what `grep -l` plus a glance gives you."""
        ranked = grep_rank("ports", _files())
        assert ranked[0] == "bookshop::file/src/bookshop/domain/ports.py"

    def test_matching_is_case_insensitive(self) -> None:
        """`grep -i` is what people type; holding the baseline to case sensitivity would
        understate it and flatter the thing it is compared against."""
        assert grep_rank("bookrepository", _files())

    def test_more_matching_lines_ranks_higher(self) -> None:
        """The crude frequency signal a human reads straight off the grep output."""
        ranked = grep_rank("book", _files())
        assert ranked[0] == "bookshop::file/src/bookshop/domain/models.py", (
            "the file with three `book` lines should come before the one with two"
        )

    def test_a_file_with_no_entities_still_returns_itself(self) -> None:
        ranked = grep_rank("list_books_endpoint", _files())
        assert ranked == ["bookshop::file/src/bookshop/api/routes.py"]

    def test_no_match_returns_nothing_rather_than_everything(self) -> None:
        assert grep_rank("kubernetes", _files()) == []

    def test_an_empty_query_returns_nothing(self) -> None:
        """An empty needle matches every line of every file; that is not a search."""
        assert grep_rank("", _files()) == []
        assert grep_rank("   ", _files()) == []


class TestWhatGrepStructurallyCannotReach:
    """The finding the scorecard exists to state, asserted so it cannot be quietly lost."""

    def test_a_derived_entity_is_unreachable_at_any_k(self) -> None:
        """`table/orders` is produced by analysis and defined by no file.

        grep can match the word `orders` inside a file, but it can never return the table
        entity — so this is a ceiling on the baseline, not a tuning problem.
        """
        ranked = grep_rank("orders", _files())
        assert "bookshop::table/orders" not in ranked

    def test_the_ranking_is_deterministic(self) -> None:
        """A baseline that reorders between runs makes every comparison unfalsifiable."""
        files = _files()
        assert grep_rank("book", files) == grep_rank("book", files)


class TestTheFileOrderIsPreservedWhenExpanding:
    def test_a_files_own_fqn_precedes_the_entities_it_defines(self) -> None:
        """The file is what grep actually returned; the entities are the expansion."""
        ranked = grep_rank("class", _files())
        models = "bookshop::file/src/bookshop/domain/models.py"
        book = "bookshop::python_class/src.bookshop.domain.models.Book"
        assert ranked.index(models) < ranked.index(book)

    def test_entities_of_a_higher_ranked_file_come_before_a_lower_ranked_files(self) -> None:
        ranked = grep_rank("class", _files())
        book = "bookshop::python_class/src.bookshop.domain.models.Book"
        port = "bookshop::python_class/src.bookshop.domain.ports.BookRepository"
        lower_file = "bookshop::file/src/bookshop/domain/ports.py"
        assert ranked.index(book) < ranked.index(lower_file) < ranked.index(port)
