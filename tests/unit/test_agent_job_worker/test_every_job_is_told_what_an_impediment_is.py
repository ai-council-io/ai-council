"""Every host job tells its agent the same thing about the complaint channel, in one paragraph.

WHAT THIS DOES NOT DO: it pins an instruction, and an instruction is not a gate — a model can
still file a report saying nothing stopped it. What holds that case is the refusal in
`report_impediment` itself (`tests/unit/test_mcp_server/
test_a_report_saying_nothing_was_missing_is_not_recorded.py`). That every job carrying the tool
builds its prompt with this paragraph is held by `test_an_unattended_job_can_say_what_it_could_not_do.py`.

## Why one paragraph, and why it says nothing about a run that nothing stopped

Two jobs carry the tool, and until 2026-09-29 each wrote its own paragraph. The ingest one never
named the project (three reports on the panel have none) and never said what is not a wall. The
distillation one said both "report it even when the workaround succeeds" and "do NOT call it when
nothing stopped you" — and in the ten hours after it went live the agents did both at once: 20
of 21 reports were not walls. Fifteen were calls made to say no call was needed; five were slips
of their author's own, filed "per the instruction to report every workaround, including ones
that succeeded".

So the paragraph now defines the wall positively, asks for it even when the workaround worked,
names what is not a wall, and gives NO instruction for the case where nothing stopped the agent:
the one it had was answered by the very calls it forbade.
"""

from __future__ import annotations

import re

import pytest
from agent_job_worker.activities.ticket_distill import build_ticket_distill_prompt

_PROJECT = "12e860e7-5b33-4bdf-969b-978719d3c8af"


def _prompt(job: str) -> str:
    assert job == "ticket_distill", f"no prompt builder for {job}"
    return build_ticket_distill_prompt(
        _PROJECT, "github",
        [{"external_id": "49003", "subject": "Promote ID-JAG to preview"}],
    )


def _paragraph(job: str) -> str:
    """The prompt paragraph (blank-line separated) that names the complaint tool."""
    for paragraph in re.split(r"\n\s*\n", _prompt(job)):
        if "mcp__ai-council__report_impediment" in paragraph:
            return paragraph
    raise AssertionError(f"no paragraph of the {job} prompt names the complaint tool")


#: The open worker's jobs that carry the tool. The paid document ingest carries it too; that its
#: paragraph is this one is held by the paid build's tests.
_JOBS = ("ticket_distill",)


@pytest.mark.parametrize("job", _JOBS)
class TestTheParagraph:
    def test_a_report_names_the_project_it_is_about(self, job: str) -> None:
        assert f"project `{_PROJECT}`" in _paragraph(job)

    def test_it_says_what_a_wall_is_and_what_to_name(self, job: str) -> None:
        paragraph = _paragraph(job)
        assert "A WALL OUTSIDE YOU" in paragraph
        assert "in would_unblock what was missing" in paragraph

    def test_it_says_what_is_not_a_wall(self, job: str) -> None:
        paragraph = _paragraph(job)
        assert "A mistake of your own that you corrected is not a wall" in paragraph
        assert "a warning you handled the way these instructions say" in paragraph

    def test_the_case_worth_reporting_is_still_asked_for(self, job: str) -> None:
        """The control: narrowing the channel must not talk agents out of its own case."""
        assert "even when your workaround then works" in _paragraph(job)

    def test_it_gives_no_instruction_for_the_case_nothing_stopped(self, job: str) -> None:
        paragraph = _paragraph(job)
        assert "nothing stopped you" not in paragraph
        assert "Do NOT call" not in paragraph
