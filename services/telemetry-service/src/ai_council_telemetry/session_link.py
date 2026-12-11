"""Deciding whether a client (hook) session and an MCP transport session are the same session.

Pure, so the decision can be tested without a database — and the decision is the whole risk
here. See `SessionLink` for why the two ids exist at all.

The mechanism is co-observation: both channels record the same discrete MCP tool call, one under
each id, so a narrow window over `(tool_name, project)` identifies the pair. What matters is the
refusal. Several agents routinely run side by side on one machine, so two sessions can call the
same tool inside the same second, and a WRONG link is worse than none: it would attribute one
agent's file edits to another agent's knowledge entries, and every number downstream would
inherit the mix-up while looking perfectly consistent.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

__all__ = ["LINK_WINDOW_SECONDS", "LinkDecision", "decide_link", "is_malformed_session_id"]

#: How far back a tool call counts as the same observation. The hook fires as soon as the tool
#: returns, so this only has to cover the round trip plus the dispatcher's batching. Kept small
#: on purpose: widen it enough and any two events look simultaneous, which turns a correlation
#: into a coincidence.
LINK_WINDOW_SECONDS = 30


def is_malformed_session_id(session_id: str) -> bool:
    """A session id carrying the residue of a shell expansion that never happened.

    Measured on this install, 2026-08-23: 28 distinct ids and 3 272 of 37 361 calls (8.8 %) end
    in a stray ``}``, every one of them a ``curate-*`` session, all between 19 and 22 August:

        curate-b969f0d7-705e-4529-99e8-2b79647788db}
        curate-949607c5-dc20-4bf8-995d-ac7b90880f57}-resumed-1

    That is the visible scar of a nested default — ``${A:-${B:-}}`` — where the inner expansion
    consumes up to the first closing brace and the outer one is left in the string. The same
    construct was found the same day emptying the MCP session header.

    Why it belongs in the DECISION and not only in the writer: an id like this cannot equal
    anything in an exact join, so a mechanism that selects it produces a link no query can ever
    resolve. It is not a naming convention and not a list kept by hand — it is a well-formedness
    check, and it holds for any id, present or future.
    """
    return "}" in session_id or "${" in session_id


@dataclass(frozen=True)
class LinkDecision:
    """Whether to write the link, and why — the reason travels either way.

    A refusal that does not say why is indistinguishable from "the feature is broken", and this
    one refuses on purpose in a case that will keep recurring.
    """

    linked: bool
    mcp_session_id: str
    reason: str


def decide_link(
    candidates: Sequence[tuple[str, datetime]],
    observed_at: datetime,
    *,
    seen_before: Collection[str],
    gap_in_window: bool,
) -> LinkDecision:
    """Pick the MCP session that observed the same tool call, or refuse.

    ``candidates`` are ``(mcp_session_id, called_at)`` pairs for the tool the hook just saw.
    Only calls in ``[observed_at - LINK_WINDOW_SECONDS, observed_at]`` count: the hook runs after
    the tool returns, so a LATER MCP row is a different event and accepting it would link on
    coincidence.

    The same session appearing several times is one candidate, not an ambiguity — otherwise a
    busy session would be permanently unlinkable. Two DIFFERENT sessions refuse, and say so.

    ``seen_before`` names the candidates that have called ANY tool strictly before this window.
    It is not a count and not a score: the question is whether the candidate exists beyond the
    single coincidence being judged.

    ``gap_in_window`` says a producer is KNOWN to have thrown events away over this window. It
    has no default on purpose: the permissive value is the one that loosens this mechanism, and
    a caller who has not thought about coverage must not get it by forgetting an argument.

    WHAT THIS FUNCTION CANNOT DO — read before trusting a link it writes.

    On the data this install stores, IDENTITY BETWEEN A CLIENT AND AN MCP SESSION CANNOT BE
    ESTABLISHED. It can only be refuted. Three criteria were tried and all three refute without
    ever confirming:

    * agreement count — a curation calls every 3-6 seconds for 12-20 minutes, so it clears any
      threshold within seconds of appearing;
    * share of the client's tool calls covered — the denominator does not exist. The client side
      of a knowledge-tool call is never recorded: the hook POSTs and that POST leaves no row;
    * lifespan containment — a short client is contained by everything, and the check would
      anyway run while the client is still alive, when its own span is not yet known.

    So the rules below are REFUSALS. Each may forbid a link; none may create one. That asymmetry
    is the point: a mechanism that cannot say "yes" must say "I do not know" rather than
    defaulting to "yes". Measured 2026-08-23 on 26 stored links, the previous version defaulted
    to yes: 9 of them name an MCP session with exactly ONE call in its entire life, against
    clients that worked for 76 to 1 598 minutes.
    """
    cutoff = observed_at - timedelta(seconds=LINK_WINDOW_SECONDS)
    in_window = {
        session_id
        for session_id, called_at in candidates
        if session_id and cutoff <= called_at <= observed_at
    }

    if not in_window:
        # The verdict is the same either way; the REASON is not. "Nothing was observed" is a
        # claim about the world, and under a known gap it is a claim we cannot make — the
        # events may have existed and been dropped. Reporting inability in the words of
        # observation is the inversion this project refuses everywhere else.
        return LinkDecision(
            linked=False,
            mcp_session_id="",
            reason=(
                f"no MCP tool call recorded within {LINK_WINDOW_SECONDS}s, and a known ingest "
                f"gap overlaps that window — nothing to link to, but the absence is "
                f"unobserved rather than established"
                if gap_in_window
                else f"no MCP tool call observed within {LINK_WINDOW_SECONDS}s — nothing to link to"
            ),
        )
    if len(in_window) > 1:
        return LinkDecision(
            linked=False,
            mcp_session_id="",
            reason=(
                f"ambiguous: {len(in_window)} MCP sessions called this tool within "
                f"{LINK_WINDOW_SECONDS}s, so linking would risk attributing one agent's work "
                f"to another"
            ),
        )
    chosen = next(iter(in_window))

    # The three checks below are one-way: they can turn a link into a refusal and never the
    # reverse. A malformed candidate is therefore NOT removed from the ambiguity count above —
    # dropping it could turn an ambiguous window into a unique one and manufacture a link, which
    # is the exact direction this mechanism must not loosen.
    #
    # A lost event does that same thing from OUTSIDE the code, which is why the gap check comes
    # first: the others judge the candidate that was found, this one judges whether the set it
    # was found in can be trusted to be complete (AF-371).
    if gap_in_window:
        return LinkDecision(
            linked=False,
            mcp_session_id="",
            reason=(
                f"a known ingest gap overlaps this {LINK_WINDOW_SECONDS}s window, so the "
                f"candidate set may be incomplete: a dropped call would remove a second "
                f"candidate and turn an ambiguous window into this apparently unique one. "
                f"Not a denial — the next call retries once the window clears the gap"
            ),
        )
    if is_malformed_session_id(chosen):
        return LinkDecision(
            linked=False,
            mcp_session_id="",
            reason=(
                f"candidate id {chosen!r} carries the residue of an unexpanded shell default, "
                f"so it can never match anything in an exact join — refusing rather than "
                f"writing a link no query can resolve"
            ),
        )
    if chosen not in seen_before:
        return LinkDecision(
            linked=False,
            mcp_session_id="",
            reason=(
                "candidate has no tool call outside this window: a session seen exactly once is "
                "indistinguishable from a coincidence, and a client's own transport is not "
                "one-shot. Not a denial — the next call retries with more evidence"
            ),
        )
    return LinkDecision(linked=True, mcp_session_id=chosen, reason="")
