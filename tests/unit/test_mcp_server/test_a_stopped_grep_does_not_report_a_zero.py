"""A grep that gave up must not answer like a grep that looked (reported 2026-09-10).

The walker has its own caps — `max_files`, `max_bytes`, `max_walltime` — and when it
hits one it returns what it has, with `truncated=true` and the reason. With no matches
in that part, the payload is `total=0, truncated=true, truncation_reason="max_files"`,
and the renderer used to print the ordinary empty-search note beside it: *nothing
answered these words*. It could not know that: most files were never opened.

A user read exactly that answer as evidence that their newly pushed code was missing
from the analysed snapshot. That conclusion may even have been right for other reasons
— a project analysed from a clone carries committed history on one checked-out branch —
but this answer was not evidence for it, and nothing in it said so.

Both directions are pinned here: the stopped scan must refuse to conclude, and the
COMPLETED scan must keep concluding, or the fix would have bought its honesty by making
every empty result useless.
"""
from __future__ import annotations

from mcp_server.tools.formatters import format_code_search


def _payload(**over: object) -> dict[str, object]:
    base: dict[str, object] = {
        "query": "K3crmCompareValuesValidator",
        "matches": [],
        "total": 0,
        "truncated": False,
        "truncation_reason": "",
    }
    base.update(over)
    return base


class TestAScanThatStoppedSaysSo:
    def test_a_zero_from_a_stopped_scan_is_not_offered_as_an_answer(self) -> None:
        rendered = format_code_search(
            _payload(truncated=True, truncation_reason="max_files"),
        )

        assert "max_files" in rendered
        assert "stopped at its max_files cap" in rendered, (
            "the reader has to learn that the scan gave up, not that the pattern missed"
        )
        assert "nothing answered these words" not in rendered, (
            "that sentence is a claim about the pattern, and a scan that stopped early "
            "has no standing to make it"
        )

    def test_every_resource_cap_is_covered_not_just_the_reported_one(self) -> None:
        """The user hit `max_files`; the other two caps fail the same way.

        Reasons come from the walker, and a renderer that special-cased the one name in
        the bug report would leave the same silent zero behind the other two.
        """
        for reason in ("max_files", "max_bytes", "max_walltime"):
            rendered = format_code_search(
                _payload(truncated=True, truncation_reason=reason),
            )
            assert f"stopped at its {reason} cap" in rendered, reason

    def test_a_completed_empty_scan_still_answers(self) -> None:
        """The control, and it is what the fix must NOT cost.

        A grep that covered the project and found nothing is a real result about the
        words used, and the caller's next move — other wording, the other search tool —
        depends on being told that.
        """
        rendered = format_code_search(_payload())

        assert "nothing answered these words" in rendered
        assert "gave up" not in rendered
        assert "stopped at its" not in rendered

    def test_a_truncated_scan_that_did_find_things_keeps_them(self) -> None:
        """Truncation with hits is the ordinary paging case and unchanged.

        Without this row, "say the scan stopped" could have been satisfied by a renderer
        that replaced every truncated result with a notice.
        """
        rendered = format_code_search(
            _payload(
                matches=[{
                    "file_path": "src/a.ts", "line": 3, "content": "class K3crm {}",
                }],
                total=1, truncated=True, truncation_reason="limit",
            ),
        )

        assert "src/a.ts" in rendered
        assert "no_matches" not in rendered
