"""Search results are bounded by whole rows, like conventions are (AM-4.3).

`response_budget.py` exists because a tool result that overflows the client's cap is
persisted as a single line of JSON — so the documented fallback, "read the saved file in
chunks", does not work either: there are no line boundaries to chunk on. Convention
delivery and `curate_knowledge` were fixed; the search tools were not, and they are the
tools most likely to return a lot.

Two rules carry over unchanged:

* **Whole items only.** A clipped `<result>` is malformed XML, which is worse than a
  shorter page — the caller cannot parse what it got.
* **The omission is stated.** A page that silently ends looks complete, and a caller
  that believes it saw everything stops looking.

The first item is always emitted even if it alone exceeds the budget: an empty page for
one oversized row would hide it entirely.
"""

from __future__ import annotations

from typing import Any

from mcp_server.tools.formatters import format_code_search, format_search
from mcp_server.tools.response_budget import SEARCH_RESPONSE_BUDGET_CHARS


def _entity(i: int, *, text: str = "") -> dict[str, Any]:
    row: dict[str, Any] = {
        "fqn": f"python_class/ai-council.pkg.mod{i}.Thing{i}",
        "name": f"Thing{i}",
        "node_type": "Class",
        "file_path": f"svc/pkg/mod{i}.py",
        "start_line": i,
    }
    if text:
        row["text"] = text
    return row


class TestEntitySearchIsBounded:
    def test_a_normal_page_is_untouched(self) -> None:
        out = format_search({"results": [_entity(i) for i in range(20)], "query": "q"})
        assert out.count("<result") == 20
        assert "budget_omitted" not in out

    def test_an_oversized_page_is_cut_at_a_row_boundary(self) -> None:
        big = [_entity(i, text="x" * 4_000) for i in range(40)]
        out = format_search({"results": big, "query": "q"}, semantic=True)
        assert len(out) < SEARCH_RESPONSE_BUDGET_CHARS * 2
        assert out.rstrip().endswith("</search_results>"), "the XML was left unclosed"
        assert out.count("<result") < 40

    def test_the_omission_is_reported_in_the_header(self) -> None:
        big = [_entity(i, text="x" * 4_000) for i in range(40)]
        out = format_search({"results": big, "query": "q"}, semantic=True)
        assert "budget_omitted=" in out, (
            "the page ended silently, so a caller cannot tell it is incomplete"
        )

    def test_one_oversized_row_is_still_delivered(self) -> None:
        huge = [_entity(0, text="x" * (SEARCH_RESPONSE_BUDGET_CHARS * 2))]
        out = format_search({"results": huge, "query": "q"}, semantic=True)
        assert out.count("<result") == 1

    def test_the_diversifier_omission_is_reported_separately(self) -> None:
        """Two different omissions need two names — the remedies differ.

        Size means "ask for less"; the per-file cap means "narrow the query, or search
        that file directly". One shared label would tell the caller neither.
        """
        out = format_search(
            {"results": [_entity(i) for i in range(3)], "query": "q",
             "total": 30, "diversified_omitted": 12},
        )
        assert 'diversified_omitted="12"' in out
        assert 'shown="3"' in out
        assert "budget_omitted" not in out

    def test_total_still_reports_what_the_search_found(self) -> None:
        """The budget is a delivery limit, not a finding — `total` must not shrink."""
        big = [_entity(i, text="x" * 4_000) for i in range(40)]
        out = format_search({"results": big, "query": "q", "total": 40}, semantic=True)
        assert 'total="40"' in out


class TestGrepIsBoundedByWholeFiles:
    def _matches(self, files: int, per_file: int, line_len: int) -> dict[str, Any]:
        matches = [
            {
                "file_path": f"svc/pkg/mod{f}.py",
                "line_number": m,
                "line_content": "y" * line_len,
            }
            for f in range(files)
            for m in range(per_file)
        ]
        return {"matches": matches, "query": "y", "total": len(matches)}

    def test_a_normal_result_is_untouched(self) -> None:
        out = format_code_search(self._matches(3, 2, 40))
        assert out.count("<file ") == 3
        assert "budget_omitted" not in out

    def test_an_oversized_result_drops_whole_files(self) -> None:
        out = format_code_search(self._matches(60, 10, 300))
        assert out.rstrip().endswith("</code_search>")
        assert out.count("<file ") < 60
        # Named for its unit: whole files are dropped here, whole rows in entity search.
        assert "budget_omitted_files=" in out

    def test_a_file_is_never_half_rendered(self) -> None:
        """Every opened `<file>` must be closed — the pairing is the parse contract."""
        out = format_code_search(self._matches(60, 10, 300))
        assert out.count("<file ") == out.count("</file>")

    def test_the_first_file_survives_even_when_oversized(self) -> None:
        out = format_code_search(self._matches(1, 400, 300))
        assert out.count("<file ") == 1
