"""The tracker outcome beside a historical note, before the note's own claims."""
from __future__ import annotations

from typing import Any


def ticket_reference(ticket: dict[str, Any], *, with_date: bool) -> str:
    facts: list[str] = []
    if ticket.get("status"):
        facts.append(str(ticket["status"]))
    if with_date and ticket.get("date"):
        facts.append(f"updated {ticket['date']}")
    if ticket.get("ticket_newer"):
        facts.append("ticket updated after note")
    if ticket.get("secondary"):
        facts.append("not the primary note")
    if ticket.get("closed_with_proposed_tag"):
        facts.append("closed ticket still tagged proposed")
    if ticket.get("distill_state") == "pending":
        facts.append("note refresh pending")
    if ticket.get("distill_state") == "stale":
        facts.append("ticket unavailable")
    return f"#{ticket['number']}" + (f" ({', '.join(facts)})" if facts else "")


def ticket_references(history: dict[str, Any], *, with_date: bool = False) -> list[str]:
    return [
        ticket_reference(t, with_date=with_date)
        for t in history.get("tickets") or [] if isinstance(t, dict) and t.get("number")
    ]
