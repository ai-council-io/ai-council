"""A report whose own words say nothing outside its author was missing is not recorded.

WHAT THIS DOES NOT DO: it judges words against the phrasings OBSERVED on the panel, listed in
`impediment_reports_observed.json`. A report saying the same thing some other way is recorded,
and a real complaint worded like a declaration ("N/A", "nothing blocked the write") is refused —
with an answer telling its author how to be recorded. The corpus is every report the local
stand's panel ever held, 2026-09-10 … 2026-09-29, and all ten real complaints among them are
controls here.

## Why a rule in the tool, and not another sentence in the prompt

ADR-182 told agents, in this tool's description and in the distillation prompt, not to call it
when nothing had stopped them. Measured on the local stand after the host worker took that
prompt (2026-09-28 22:32Z … 2026-09-29 07:13Z): 21 new reports, and ONE was a wall an operator
could remove. Fifteen said in their own words that nothing had happened — "N/A — placeholder,
not calling", "skipping this call since no impediment occurred": a model told not to call a tool
called it to say it was not calling it. Five more named a slip of their own or a warning they
had handled, and said themselves that nothing was needed — "Nothing external — this was my own
oversight", "flagging it per the instruction to report every workaround, including ones that
succeeded".

Each such row costs an operator a read and a hand dismissal, and a page of them is how the real
one gets missed. So the tool refuses what the report itself says is not a wall. It never refuses
for what a report leaves out: every field stays optional.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from mcp_server.telemetry.fingerprints import default_result_fingerprint
from mcp_server.tools.impediments import report_impediment, says_nothing_was_missing

from tests.unit.gateway_double import gateway_double

_CORPUS: list[dict[str, str]] = json.loads(
    (Path(__file__).with_name("impediment_reports_observed.json")).read_text(encoding="utf-8"),
)


def _rows(verdict: str) -> list[Any]:
    return [pytest.param(row, id=row["id"]) for row in _CORPUS if row["verdict"] == verdict]


class TestTheReportsWords:
    @pytest.mark.parametrize("row", _rows("nothing_missing"))
    def test_a_report_that_says_nothing_was_missing(self, row: dict[str, str]) -> None:
        said = says_nothing_was_missing(row["could_not"], row["would_unblock"])

        assert said is not None, row
        field, words = said
        # The answer quotes the report, so the quote must be the report's own words.
        assert words and words.lower() in row[field].lower(), (field, words)

    @pytest.mark.parametrize("row", _rows("impediment"))
    def test_a_report_that_names_a_wall(self, row: dict[str, str]) -> None:
        assert says_nothing_was_missing(row["could_not"], row["would_unblock"]) is None

    def test_the_corpus_holds_both_kinds(self) -> None:
        """Without the controls every assertion above passes on a rule that refuses all."""
        verdicts = [row["verdict"] for row in _CORPUS]
        assert verdicts.count("impediment") >= 10
        assert verdicts.count("nothing_missing") >= 20

    def test_a_report_is_never_refused_for_what_it_leaves_out(self) -> None:
        """The complaint must stay cheap: an empty field says nothing, so it decides nothing."""
        assert says_nothing_was_missing("", "Read permission on the staged attachments") is None
        assert says_nothing_was_missing("could not read attachments/51459/trace.log", "") is None

    def test_nothing_followed_by_what_is_absent_is_a_complaint(self) -> None:
        """Constructed, not observed: the boundary of the "nothing —" opening.

        "nothing" followed by a dash is an answer to "what could you not do?"; followed by
        words, it is usually the start of the complaint itself.
        """
        assert says_nothing_was_missing(
            "Nothing in the code index matches the Operator Guide sources", "",
        ) is None


async def _call(could_not: str, would_unblock: str = "") -> tuple[str, Any]:
    client = gateway_double(report_agent_impediment={"id": "rep-1"})
    with (
        patch(
            "mcp_server.tools.impediments.resolve_project",
            new=AsyncMock(return_value="11111111-1111-1111-1111-111111111111"),
        ),
        patch("mcp_server.tools.impediments.get_client", return_value=client),
    ):
        answer = await report_impediment(
            could_not=could_not, would_unblock=would_unblock, subject="Distilling ticket #1",
        )
    return answer, client


@pytest.mark.asyncio
class TestTheTool:
    async def test_a_report_that_says_nothing_was_missing_stores_no_row(self) -> None:
        answer, client = await _call(
            "reuse the previously-stored affected_patterns for ticket #13261",
            "nothing further needed — this is just a note that the original patterns were dead",
        )

        client.report_agent_impediment.assert_not_awaited()
        assert answer.startswith("<impediment_error>"), answer
        assert "Not recorded" in answer
        # It quotes what decided it, so an author misjudged can see why and say it again.
        assert "would_unblock" in answer and "nothing further" in answer
        assert "call again" in answer

    async def test_the_refusal_counts_as_one(self) -> None:
        """MCP Live's answer-quality panel counts refusals per tool from this flag, so
        the rate of such calls is visible without a row of its own."""
        refused, _ = await _call("N/A — placeholder, not calling")
        recorded, _ = await _call("could not read attachments/51459/trace.log")

        assert default_result_fingerprint(refused)["error"] is True
        assert default_result_fingerprint(recorded)["error"] is False

    async def test_a_real_complaint_is_stored_as_before(self) -> None:
        """The control: the refusal must not swallow the report the channel exists for."""
        wall = next(row for row in _CORPUS if row["id"] == "cf9110d4")
        answer, client = await _call(wall["could_not"], wall["would_unblock"])

        client.report_agent_impediment.assert_awaited_once()
        assert "rep-1" in answer
