"""A ground found word for word also says WHERE it lies — the line it begins on (KR-13).

The knowledge reviewer's grounds are quotes; the worker has just found each one in its source by
`ground_found`. The line is a by-product of that same search, and it has to be the SAME rule: a quote
`ground_found` accepted must get a line, and one it refused must not — two rules for one question
drift, and the line would then point at a place the check never found.

`ground_line` answers for a file's text: the 1-based line of ``text`` on which the first match begins,
with the whitespace, comment markers and backticks forgiven exactly as `ground_found` forgives them.
`diff_place` answers for a code task's diff: the file and the line on the LINE'S commit (the new side)
of the quoted diff line — a removed line lies nowhere on that commit and gets no place. The diff is
built here by the orchestrator's own `evidence_text`, the only producer of that text, so a change to
its format breaks this test rather than a live run.
"""

from __future__ import annotations

import pytest
from ai_council_shared.git_branches.diff_text import DiffHunk
from ai_council_shared.knowledge_review import diff_place, ground_found, ground_line
from orchestrator_service.activities.knowledge_review import EvidenceFile, evidence_text

pytestmark = pytest.mark.requirement("R-KR-16")

CODE = (
    "import os\n"                         # 1
    "\n"                                  # 2
    "def total(items):\n"                 # 3
    "    # Sum what is on hand,\n"        # 4
    "    # never what is ordered.\n"      # 5
    "    return sum(i.on_hand\n"          # 6
    "               for i in items)\n"    # 7
    "\n"                                  # 8
    "def name():\n"                       # 9
    '    """Say `name` once."""\n'        # 10
    "    return sum(i.on_hand\n"          # 11
    "               for i in items)\n"    # 12
)


class TestAQuoteSaysTheLineItBeginsOn:
    def test_a_one_line_quote_is_on_its_line(self) -> None:
        assert ground_line("def total(items):", CODE) == 3

    def test_a_quote_across_lines_is_on_its_first_line(self) -> None:
        assert ground_line("return sum(i.on_hand for i in items)", CODE) == 6

    def test_the_first_place_is_the_answer_when_the_words_are_twice(self) -> None:
        assert ground_line("for i in items)", CODE) == 7

    def test_a_piece_of_a_line_is_on_that_line(self) -> None:
        assert ground_line("on_hand", CODE) == 6
        assert ground_line("tal(ite", CODE) == 3

    def test_a_comment_quoted_without_its_markers_is_on_the_comment_s_line(self) -> None:
        assert ground_line("Sum what is on hand, never what is ordered.", CODE) == 4

    def test_a_docstring_quoted_without_its_backticks_is_on_its_line(self) -> None:
        assert ground_line("Say name once.", CODE) == 10

    def test_words_that_are_not_there_have_no_line(self) -> None:
        assert ground_line("return sum(i.ordered", CODE) is None

    def test_an_empty_quote_has_no_line(self) -> None:
        assert ground_line("   ", CODE) is None

    @pytest.mark.parametrize("quote", [
        "def total(items):", "return sum(i.on_hand for i in items)", "on_hand", "never what is ordered.",
        "Say name once.", "Say `name` once.", "return sum(i.ordered", "def  name ( ):", "",
    ])
    def test_a_line_exactly_when_the_ground_is_found(self, quote: str) -> None:
        assert (ground_line(quote, CODE) is not None) == ground_found("code", quote, CODE)


#: Two files, three hunks, as the orchestrator stages a code task's diff. The second hunk of
#: `service.py` removes a line whose own text begins with "-- ", which renders as "--- …" — the
#: shape of a file header.
_HUNKS = (
    DiffHunk(file_path="reporting/service.py", new_start=10, lines=(
        " def total(items):",              # new 10
        "-    return len(items)",          # removed
        "+    return sum(i.on_hand",       # new 11
        "+               for i in items)", # new 12
    )),
    DiffHunk(file_path="reporting/service.py", new_start=40, lines=(
        "--- the old query, at abc",       # removed — a SQL comment "-- the old query, at abc"
        "+SELECT on_hand FROM stock",      # new 40
    )),
    DiffHunk(file_path="inventory/models.py", new_start=3, lines=(
        " class Item:",                    # new 3
        "+    on_hand: int = 0",           # new 4
    )),
)
DIFF, _NOTE = evidence_text(
    _HUNKS, [EvidenceFile(path="reporting/service.py"), EvidenceFile(path="inventory/models.py")],
    from_commit="a" * 40, to_commit="b" * 40, cap=40_000,
)


class TestADiffQuoteLiesOnTheLinesCommit:
    def test_the_diff_is_the_orchestrator_s(self) -> None:
        assert DIFF.startswith("--- reporting/service.py at aaaaaaaaaaaa\n+++ reporting/service.py at bbbbbbbbbbbb\n")
        assert "@@ +40 @@" in DIFF

    def test_an_added_line_quoted_with_its_marker(self) -> None:
        assert diff_place("+    return sum(i.on_hand", DIFF) == ("reporting/service.py", 11)

    def test_an_added_line_quoted_without_it(self) -> None:
        assert diff_place("return sum(i.on_hand for i in items)", DIFF) == ("reporting/service.py", 11)

    def test_a_context_line_lies_where_it_is(self) -> None:
        assert diff_place("def total(items):", DIFF) == ("reporting/service.py", 10)

    def test_a_line_of_the_second_file_names_that_file(self) -> None:
        assert diff_place("on_hand: int = 0", DIFF) == ("inventory/models.py", 4)
        assert diff_place("class Item:", DIFF) == ("inventory/models.py", 3)

    def test_the_numbering_restarts_at_each_hunk(self) -> None:
        assert diff_place("SELECT on_hand FROM stock", DIFF) == ("reporting/service.py", 40)

    def test_a_removed_line_lies_nowhere_on_the_line_s_commit(self) -> None:
        assert diff_place("return len(items)", DIFF) is None

    @pytest.mark.parametrize("quote", [
        "-    return len(items)\n+    return sum(i.on_hand",   # with the markers, as the diff reads
        "return len(items) return sum(i.on_hand",             # without them
    ])
    def test_a_quote_from_a_removed_line_into_an_added_one_lies_on_the_added_one(self, quote: str) -> None:
        """The first live day (2026-10-22): a verdict quoted ``-        on vm`` / ``+        on a VM``
        — the change, both sides — and got no place, because it BEGINS on a removed line. Its new
        side is on the line's commit; the place is the first line of the quote that is."""
        assert diff_place(quote, DIFF) == ("reporting/service.py", 11)

    def test_a_removed_line_shaped_like_a_header_is_not_taken_for_one(self) -> None:
        assert diff_place("-- the old query, at abc", DIFF) is None
        assert diff_place("SELECT on_hand FROM stock", DIFF) == ("reporting/service.py", 40)

    def test_words_not_in_the_diff_have_no_place(self) -> None:
        assert diff_place("return sum(i.ordered", DIFF) is None

    def test_a_header_is_not_a_line_of_code(self) -> None:
        assert diff_place("reporting/service.py at bbbbbbbbbbbb", DIFF) is None

    @pytest.mark.parametrize("quote", [
        "+    return sum(i.on_hand", "on_hand: int = 0", "def total(items):", "return sum(i.ordered", "",
    ])
    def test_a_place_only_where_the_ground_is_found(self, quote: str) -> None:
        if diff_place(quote, DIFF) is not None:
            assert ground_found("diff", quote, DIFF)
