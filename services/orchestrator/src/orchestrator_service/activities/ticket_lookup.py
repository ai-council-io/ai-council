"""Resolve the tickets a unit of work names, against the project's own projection (AF-4).

`WorkUnit.tickets` has been declared, gated on, and filled by nobody since AM-11.1: the
roadmap names "related tickets" as an input to the extractor, and no MR↔ticket link existed
anywhere in the product. This module is that link.

## Why resolution rather than the reference itself

An MR that says "closes #123" has told you nothing about WHY — it has told you where the WHY
is written. Passing the bare reference through as rationale would let every MR that cites a
ticket clear the gate while explaining nothing, which is the L11 lesson one field over. So the
reference is looked up, and it is the ticket's OWN words that become material.

## Why the projection, and not a second pass over ticket history

The ticket history is already knowledge: ADR-056's distillation walks every ticket on the
first sync (the cursor starts empty) and writes an entry per ticket. Running the same tickets
through this extractor as well would put a second entry beside each of those. What was missing
was never the ticket knowledge — it was the link from the merge request that implemented it.

## The ambiguity, and why the projection settles it

`#123` means a GitLab issue to a forge and an issue id to a tracker, and one project can have
both. The projection decides: a reference is believed only when a ticket with that id exists
for THIS project. A project with no tickets synced resolves nothing at all — which is the
common case and needs no separate check, because the query simply comes back empty.

A residual collision stays possible (a forge issue #123 alongside a tracker ticket #123), and
it is bounded by what the draft is: provisional, carrying the ticket's subject in plain sight,
and read by a human before it becomes knowledge.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Sequence
from dataclasses import dataclass

from ai_council_shared.grpc_client import close_channel_safely, create_stub

from orchestrator_service.config import settings

__all__ = ["MAX_TICKETS_PER_UNIT", "ResolvedTickets", "resolve_ticket_material"]

logger = logging.getLogger(__name__)

#: How many resolved tickets one unit of work may carry into its draft. A merge request that
#: closes eleven tickets is a release branch, and pasting eleven descriptions produces a
#: draft nobody reads — the same reasoning as the seed's own cap.
MAX_TICKETS_PER_UNIT = 5

#: How much of a ticket body travels. Enough to carry the reasoning, short of pasting a
#: specification into a draft whose subject is one merge request.
MAX_TICKET_BODY_CHARS = 600

@dataclass(frozen=True)
class ResolvedTickets:
    """What one unit of work's ticket references answered to (AF-4 / AF-160).

    Two index-aligned tuples, NAMED rather than returned as a bare pair: both are sequences
    of strings, so a caller could swap them and neither pyright nor any test would notice —
    the same silently-swapped-argument hazard `_write_provisional_entry` takes named
    parameters to avoid.

    ``material`` is what the DRAFT is written from: the ticket's own words, which is why AF-4
    resolves a reference instead of passing it through. ``external_ids`` is the LINK, and it
    exists because AF-160 measured it being computed here and destroyed — every caller held
    the merge-request-to-ticket join at the exact moment it was true and returned only prose,
    so 388 MR-derived entries reached 0 tickets while the answer had been in hand each time.
    """

    material: tuple[str, ...] = ()
    external_ids: tuple[str, ...] = ()


def _material(external_id: str, subject: str, description: str, url: str) -> str:
    """One ticket rendered as rationale material.

    The id leads so the reader can follow it back, the subject states the intent, and the
    body is truncated rather than summarised — this module assembles what a writer will be
    given and never writes prose, which is the extractor's rule and the reason it is not L11.
    """
    body = (description or "").strip()
    if len(body) > MAX_TICKET_BODY_CHARS:
        # Named, not silent: a reader who cannot tell a whole ticket from a clipped one will
        # assume the draft saw everything the ticket said.
        body = body[:MAX_TICKET_BODY_CHARS].rstrip() + " […truncated]"
    head = f"#{external_id} {(subject or '').strip()}".strip()
    if url:
        head = f"{head} ({url})"
    return f"{head}\n{body}".strip() if body else head


async def resolve_ticket_material(
    project_id: str, refs: Sequence[str],
) -> ResolvedTickets:
    """Material for the references that answer to a ticket of this project. Never raises.

    An unresolvable reference yields nothing rather than a placeholder: "ticket #123" with no
    ticket behind it is exactly the empty rationale the extractor's gate exists to refuse.

    Errors-as-data like every other best-effort step on this path — the ticketing projection
    being unreachable makes a weaker draft, never a failed capture.
    """
    wanted = [r.strip() for r in refs if r and r.strip()][:MAX_TICKETS_PER_UNIT]
    if not project_id or not wanted:
        return ResolvedTickets()

    from ai_council_proto.ai_council.graph.v1 import (  # noqa: PLC0415
        GraphServiceStub,
        ResolveTicketsRequest,
    )

    # Case 1 of the deadline convention — the generic default, deliberately.
    #
    # This helper runs INSIDE activities whose Temporal budgets are much longer
    # (`seed_knowledge_from_history` under `_SEED_TIMEOUT` = 30 min), which makes
    # it match the convention's grep-signature for case 4. It is not case 4: that
    # budget is the allowance for a whole seeding pass, not for this lookup. One
    # indexed batch read against `:Ticket` is a sub-second call, so the 120 s
    # default is the liveness guard it is meant to be, and deriving a 30-minute
    # deadline from the enclosing activity would remove the only thing that stops
    # a half-open HTTP/2 connection from hanging the seed for half an hour.
    #
    # Written down because the signature matches and an unexplained omission is
    # indistinguishable from a forgotten one.
    stub, channel = create_stub(GraphServiceStub, settings.graph_service_host)
    try:
        response = await stub.resolve_tickets(
            ResolveTicketsRequest(project_id=project_id, external_ids=wanted),
        )
    except Exception as exc:
        logger.info(
            "Could not resolve ticket references %s for project %s: %s",
            wanted, project_id, exc,
        )
        return ResolvedTickets()
    finally:
        await close_channel_safely(channel)

    found: dict[str, str] = {}
    for values in json.loads(response.json_payload or "{}").get("tickets", []):
        external_id = str(values.get("external_id", "") or "")
        if not external_id:
            continue
        found[external_id] = _material(
            external_id,
            str(values.get("subject", "") or ""),
            str(values.get("description", "") or ""),
            str(values.get("url", "") or ""),
        )
    # Ordered as the unit of work named them, not as the graph returned them: the first
    # ticket an author cites is usually the one the change is about.
    resolved = tuple(ref for ref in wanted if ref in found)
    return ResolvedTickets(
        material=tuple(found[ref] for ref in resolved),
        external_ids=resolved,
    )
