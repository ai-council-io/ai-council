"""A result extractor is counted against the REAL formatter, never a hand-written string.

## What went wrong without this test

`_brief_result` counted `<entry\\b` for its `entries` field. That tag belongs to
`check_conventions_before_editing`'s `<not_bound_here>` block — a different tool with a different
extractor. `brief_me_on` and `brief_me_on_diff` emit `<knowledge …>` and have never emitted
`<entry`.

So three briefs of 58–77 KB, each carrying real knowledge, recorded `entries: 0`. The damage
surfaced only when the panel that finally displays this axis was built: its first "finding" was
`brief_me_on` returning nothing on 4 of 4 measured calls. The tool was healthy; the metric was
broken, and it broke in the direction of alarm — a wrong number reads exactly like a right one.

## Why the test drives the formatter instead of a fixture string

A fixture string is a THIRD copy of the markup, and it drifts with the other two while agreeing
with neither. Here the real formatter produces the text and the real extractor counts it, so the
only way to break the pair is to change one side and leave the other — which fails here
immediately.
"""

from __future__ import annotations

from typing import Any

from mcp_server.telemetry.fingerprints import result_extractor_for

# The real formatter, imported once. It is module-private, and reaching for it is deliberate:
# the point of this file is to bind the extractor to the ACTUAL rendering, and a public wrapper
# would only add a third place for the markup to drift.
from mcp_server.tools.enforcement import _fmt_brief as format_brief  # noqa: PLC2701


def _brief_payload(*, knowledge: int, conventions: int) -> dict[str, Any]:
    """The shape `brief_me_on`'s formatter consumes, with a known number of each item."""
    return {
        "target_fqn": "p::python_module/x.y",
        "target_type": "PythonModule",
        "summary": "A module.",
        "knowledge": [
            {"type": "decision", "title": f"Decision {i}", "fqn": f"p::knowledge/decision/{i}"}
            for i in range(knowledge)
        ],
        "conventions": [
            {
                "severity": "must",
                "name": f"Rule {i}",
                "description": "Do the thing.",
                "fqn": f"p::convention/{i}",
            }
            for i in range(conventions)
        ],
        "dependencies": [],
        "problems": [],
        "findings": [],
        "similar": [],
    }


class TestTheBriefExtractorCountsWhatTheFormatterEmits:
    def test_knowledge_items_are_counted(self) -> None:
        rendered = format_brief(_brief_payload(knowledge=10, conventions=0))
        got = result_extractor_for("brief_me_on")(rendered)

        assert got["entries"] == 10, (
            "the extractor is counting a tag this formatter does not emit — the defect that made "
            "77 KB briefs report `entries: 0`"
        )

    def test_conventions_are_counted(self) -> None:
        rendered = format_brief(_brief_payload(knowledge=0, conventions=3))
        assert result_extractor_for("brief_me_on")(rendered)["rules"] == 3

    def test_both_at_once_do_not_count_each_other(self) -> None:
        """The two regexes must not overlap: `<convention` and `<knowledge` are distinct tags,
        and a pattern loose enough to catch both would report each count as their sum."""
        rendered = format_brief(_brief_payload(knowledge=4, conventions=2))
        got = result_extractor_for("brief_me_on")(rendered)
        assert (got["entries"], got["rules"]) == (4, 2)

    def test_an_empty_brief_reports_zeros_that_are_true(self) -> None:
        """Zero must mean zero. Before the fix, zero meant "the regex missed", and the two are
        indistinguishable to every reader downstream."""
        got = result_extractor_for("brief_me_on")(
            format_brief(_brief_payload(knowledge=0, conventions=0)),
        )
        assert got["entries"] == 0
        assert got["rules"] == 0

    def test_the_entry_tag_of_another_tool_is_not_counted_here(self) -> None:
        """`<entry …>` belongs to `check_conventions_before_editing`'s `not_bound_here` block.
        Counting it in a brief is what the original defect did, and a brief never contains it —
        so a regex that matched it would only ever fire on the wrong tool's output."""
        got = result_extractor_for("brief_me_on")(
            '<brief target="x"><entry title="from another tool" /></brief>',
        )
        assert got["entries"] == 0
