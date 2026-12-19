"""The ticket distiller is told the two things it kept reporting as walls, and where its code lives.

WHAT THIS DOES NOT DO: it pins instructions, and an instruction is not a gate. What the agent
is told about the complaint channel itself — what a wall is, what is not, the project to name —
is the paragraph every job shares, pinned by `test_every_job_is_told_what_an_impediment_is.py`;
a report that says nothing was missing is refused by the tool.

## The rows that asked for each line — local stand, 2026-09-16 … 2026-09-28

* "merge or otherwise resolve the 'likely_duplicates' warning … this caller has no merge tool",
  twice, with the request that would have unblocked it: "explicit guidance on when semantic
  near-duplicate entries covering sequential/related tickets should be intentionally merged vs.
  kept 1:1 with ticket_id". The answer is already the design — one entry per ticket, the ticket's
  record points at it — and the prompt never said so. After it did (ADR-182), the next
  such run linked its near twins as told, and still reported it — that report is now refused.
* Five `Grep` refusals from one run that went looking on `/tmp` for code this job has no copy of.
"""

from __future__ import annotations

import re

from agent_job_worker.activities.ticket_distill import build_ticket_distill_prompt

_PROJECT = "12e860e7-5b33-4bdf-969b-978719d3c8af"


def _prompt() -> str:
    return build_ticket_distill_prompt(
        _PROJECT, "github",
        [{"external_id": "49003", "subject": "Promote ID-JAG to preview"}],
    )


def _paragraph_naming(text: str, needle: str) -> str:
    """The prompt paragraph (blank-line separated) that names *needle*."""
    for paragraph in re.split(r"\n\s*\n", text):
        if needle in paragraph:
            return paragraph
    raise AssertionError(f"no paragraph of the prompt names {needle!r}")


def test_each_ticket_keeps_its_own_entry_and_links_its_near_twin() -> None:
    prompt = _prompt()
    assert "Each ticket keeps its OWN entry" in prompt
    rule = prompt[prompt.index("Each ticket keeps its OWN entry"):][:600]
    assert "[Ticket #<id>](<ticket URL>)" in rule, rule
    assert "get_ticket" in rule, rule
    assert "[[Ticket #" not in prompt
    assert "merging" in rule, rule


def test_knowledge_paragraphs_use_real_line_breaks() -> None:
    prompt = _prompt()
    assert "Separate Markdown paragraphs with actual line breaks" in prompt
    assert r"literal \n\n" in prompt


def test_the_agent_is_told_it_has_no_copy_of_the_code() -> None:
    paragraph = _paragraph_naming(_prompt(), "no copy of this project's code on this machine")
    assert "mcp__ai-council__search_code" in paragraph
    assert "mcp__ai-council__grep_code" in paragraph
