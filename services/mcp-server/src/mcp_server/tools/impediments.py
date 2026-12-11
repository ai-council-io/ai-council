"""The agent's own voice in the impediments page — the ACTIVE half (ADR-055).

## What this does NOT do

It does not detect anything. The PASSIVE half already does that: the host runner
records `refused_tools` — a tool an unattended agent reached for and did not get
— and the admin page shows it. That signal proves an ATTEMPT and is silent about
the two things an operator must know before acting: WHY the agent wanted it, and
WHAT it did instead. Neither is observable from outside the agent, so neither can
ever be added to the passive half; only the agent can say them, and only if it is
given somewhere to say them.

It also does not fire by itself. A model that decides to work around a wall
without mentioning it leaves no row here, and the page cannot tell that silence
from a run with no walls in it. That limit is by construction — the tool is the
agent's voice, not a sensor — and it is why the passive half stays, unchanged,
beside this one.

**And it cannot report a failure of its own transport.** This tool reaches the
gateway over the same MCP connection as every other tool, so the one impediment
it is structurally unable to describe is "MCP is not answering" — the complaint
would have to travel down the wire it is complaining about. Measured on this very
tree, 2026-09-10: a restart of `mcp-server` left every already-connected session
holding a session id the server no longer knew, and for hours the whole tool
surface answered `HTTP 404` — including this one. Every agent on the machine had
a working complaint channel in its allowlist and no way to use it.

That is not a bug to fix here; a second, independent transport is a large piece of
work and may not be worth it. It is a limit to know, because the gate below asserts
that no PROFILE can hide this tool, and a green gate says nothing about whether the
tool can be REACHED. When the transport is the thing that broke, the passive half
(`refused_tools`, written by the runner into a database the agent never touches)
is the only half that still records anything.

## Why the complaint must be cheap

The moment this tool exists to catch is the moment an agent gives up on the right
way and starts building a wrong one, and the workaround is ALWAYS cheaper in that
moment than stopping to explain. So every argument here is optional, no field is
checked for its shape anywhere down the chain, and a failure to resolve the project
does not block the report — an agent that cannot work out which project it is in is
exactly the one whose complaint is worth the most.

One thing IS judged, and only by what a report says, never by what it leaves out: a
report whose own words say nothing outside its author was missing is not recorded
(`says_nothing_was_missing`, ADR-182 amended 2026-09-29). Measured before that rule
on the local stand, 2026-09-28 22:32Z … 09-29 07:13Z: 21 reports, ONE of them a wall
an operator could remove. Fifteen were calls made to say no call was needed — the
prompt had told the agent not to call when nothing stopped it — and five were slips
of their author's own, each saying itself that nothing was needed. Every such row
costs an operator a read and a hand dismissal, and a page of them is how the real one
gets missed.

The measured incident this closes: a host job could not write knowledge on the
branch it was told to use, so it wrote a scratch file into an unrelated
repository instead. The workaround left a trace; the reason for it left none.
"""

from __future__ import annotations

import logging
import re

from mcp_server.client import get_client, resolve_project
from mcp_server.server import mcp
from mcp_server.xml_text import xml_text

logger = logging.getLogger(__name__)

#: `could_not` answered with the absence of a wall. Openings observed: "N/A — …",
#: "nothing — …" (the word, then a dash — "Nothing in the index matches …" is the
#: complaint itself), "This is not an impediment report", "This is not being called
#: to report a blocker". Phrases observed anywhere: "no impediment", "no-impediment",
#: "not an impediment", "nothing blocked", "nothing stopped", "nothing impeded".
_COULD_NOT_SAYS_NOTHING = re.compile(
    r"^\W*(?P<opening>n/a\b|nothing(?=\s*(?:[^\w\s]|$))|this is not\b)"
    r"|\b(?P<phrase>no[\s-]impediment|not an impediment|nothing (?:blocked|stopped|impeded))\b",
    re.IGNORECASE,
)

#: `would_unblock` answered with "nothing was missing". Openings observed: "N/A",
#: "Nothing needed …", "nothing further needed …", "Nothing external …", "nothing
#: broke the run …", "nothing —".
_WOULD_UNBLOCK_SAYS_NOTHING = re.compile(
    r"^\W*(?P<opening>n/a\b|nothing(?:\s+(?:needed|further|external|broke)\b"
    r"|(?=\s*(?:[^\w\s]|$))))",
    re.IGNORECASE,
)


def says_nothing_was_missing(could_not: str, would_unblock: str) -> tuple[str, str] | None:
    """Where a report says, in its own words, that nothing outside its author was missing.

    **What it does not do.** It reads words, against the phrasings observed on the
    panel: every report the local stand held, 2026-09-10 … 2026-09-29 — 26 saying so,
    10 naming a wall (`tests/unit/test_mcp_server/impediment_reports_observed.json`).
    A report saying the same thing in other words is recorded. A real complaint worded
    like one of these — opening with "N/A", or "nothing blocked the write, but …" — is
    refused, and the answer quotes the words and tells its author how to be recorded.
    It judges only what a report says, never what it leaves out: an empty field
    decides nothing.

    Returns ``(field, words)`` — the field that says it and its words as written — or
    ``None``.
    """
    for field, text, pattern in (
        ("could_not", could_not, _COULD_NOT_SAYS_NOTHING),
        ("would_unblock", would_unblock, _WOULD_UNBLOCK_SAYS_NOTHING),
    ):
        match = pattern.search(text)
        if match:
            return field, next(group for group in match.groups() if group)
    return None


def _not_recorded(field: str, words: str) -> str:
    """The answer to a report that says nothing outside its author was missing.

    It opens with an error tag on purpose: the answer-quality panel on MCP Live counts
    refusals per tool from that tag, and that count is where the rate of such calls
    shows now that they leave no row.
    """
    return (
        f"<impediment_error>Not recorded, and nothing else is wrong: your {xml_text(field)} says "
        f'"{xml_text(words)}", so by your own account nothing outside you was missing. '
        "This page is for walls an operator can remove — a tool that refused, a "
        "permission or credential you lack, data that is not where it should be, an "
        "instruction that does not fit the case. A mistake of your own that you "
        "corrected, a warning you handled as instructed and a run that went as planned "
        "give them nothing to remove. If a wall outside you DID stop you, call again: "
        "could_not says what you could not do, would_unblock names what was missing."
        "</impediment_error>"
    )


@mcp.tool()
async def report_impediment(
    could_not: str,
    worked_around: str = "",
    would_unblock: str = "",
    subject: str = "",
    reported_by: str = "",
    project: str | None = None,
) -> str:
    """Call the MOMENT you decide to work around something you could not do properly.

    Not afterwards, not in your final summary — at the moment of the decision,
    before you build the workaround. Returns the id of the stored report, which an
    operator reads on Admin → System Health → Agent impediments, beside the tool
    refusals the runner observed. This is the only channel through which the
    reason for a workaround reaches a human; a workaround you did not report looks
    to everyone downstream like the way the job is supposed to work.

    What it is for is a wall outside you: a tool that refused, a permission or
    credential you lack, data that is not where it should be, an instruction that
    does not fit the case in front of you. Report the wall even when your workaround
    then worked — "it worked anyway" is the case nothing else will ever surface. A
    mistake of your own that you corrected and a warning you handled as instructed
    are not walls. A report whose own words say nothing was missing — could_not
    "N/A" or "nothing blocked me", would_unblock "Nothing needed" — is not recorded,
    and the answer says so.

    Args:
        could_not: "I could not …" — in your own words, not a category.
        worked_around: What you did instead. Say "nothing yet" if you are asking
            before acting; that is a better report than a guess.
        would_unblock: What would have let you do it properly. The one actionable
            sentence in the report — a permission, a tool, a missing credential.
        subject: What you were working on when you hit it.
        reported_by: Who you are — a job name, a task id, however you would want
            to be named on the page. Left empty, the authenticated caller is used.
        project: Project UUID or name. Omit to use the task's project.
    """
    said = says_nothing_was_missing(could_not, would_unblock)
    if said is not None:
        field, words = said
        logger.info("report_impediment: not recorded, %s says %r", field, words)
        return _not_recorded(field, words)

    # Resolution is best-effort ON PURPOSE. `resolve_project` raises when no
    # project is configured and no name matches, and an exception here would
    # silence the report of an agent that cannot see its project — a complaint
    # worth more than most, not less. An empty id is a legal, readable answer.
    project_id = ""
    try:
        project_id = await resolve_project(project)
    except ValueError as exc:
        logger.info(
            "report_impediment: proceeding without a project id (%s)", exc,
        )

    client = get_client()
    stored = await client.report_agent_impediment(
        reported_by=reported_by,
        project_id=project_id,
        subject=subject,
        could_not=could_not,
        worked_around=worked_around,
        would_unblock=would_unblock,
    )
    report_id = str(stored.get("id", ""))
    return (
        f"Recorded as impediment report `{report_id}`. An operator sees it on "
        f"Admin → System Health → Agent impediments. Carry on with your "
        f"workaround — the report does not block you, it explains you."
    )
