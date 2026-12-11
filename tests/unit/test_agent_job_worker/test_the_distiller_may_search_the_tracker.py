"""The ticket distiller may look across the tracker before it calls a ticket undocumented.

WHAT THIS DOES NOT DO: it does not show the agent uses the tool well, and it cannot see a tool
the agent discovers by itself and reaches for — the CLI lists every MCP tool the server exposes,
so the allowlist, not the prompt, is what decides. Those refusals reach the operator through the
Agent impediments panel on System Health; this file pins the one the panel reported.

## Why it exists — measured on production, 2026-09-15

Ten runs of `ticket_distill` in one day were refused `mcp__ai-council__find_tickets_for`, and the
agents said why in their own reports: a ticket with an empty description and no journal could
only be called "undocumented" after checking whether the tracker described that feature
elsewhere, and they could not check. The tool only reads. It was granted by the tree owner's
decision as ONE line in this job's allowlist — never by widening the permission mode.
"""

from __future__ import annotations

import re

from agent_job_worker.activities.ticket_distill import (
    TICKET_DISTILL_ALLOWED_TOOLS,
    build_ticket_distill_prompt,
)
from agent_job_worker.agent_runner import DENIED_TOOLS

_TRACKER_SEARCH = "mcp__ai-council__find_tickets_for"


def _prompt() -> str:
    return build_ticket_distill_prompt(
        "11111111-1111-1111-1111-111111111111", "redmine",
        [{"external_id": "9217", "subject": "Merchant card rework"}],
    )


def test_the_distiller_is_granted_the_tracker_search() -> None:
    assert _TRACKER_SEARCH in TICKET_DISTILL_ALLOWED_TOOLS.split(",")


def test_the_grant_is_not_taken_back_by_the_deny_list() -> None:
    """`--disallowedTools` removes a tool outright, so a name on both lists is not granted."""
    assert _TRACKER_SEARCH not in DENIED_TOOLS.split(",")


def test_the_prompt_says_when_to_search_the_tracker() -> None:
    assert _TRACKER_SEARCH in _prompt()


def test_every_tool_the_prompt_names_is_one_the_job_holds() -> None:
    """Derived from the prompt itself: an instruction naming a tool this job is refused sends
    the agent to a wall it will then report as an impediment on every run."""
    named = set(re.findall(r"mcp__ai-council__\w+", _prompt()))
    assert named, "the prompt names no MCP tool at all — the pattern is not reading it"
    assert named <= set(TICKET_DISTILL_ALLOWED_TOOLS.split(",")), (
        f"the prompt names tools the job is not granted: {sorted(named - set(TICKET_DISTILL_ALLOWED_TOOLS.split(',')))}"
    )
