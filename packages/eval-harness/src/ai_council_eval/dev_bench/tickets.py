"""The bench's tickets as they stood at its base commit, copied from the live project's graph.

The bench project is the live project's code at a base commit. Its tickets must be what a developer had at
that moment — no ticket opened later, no comment written later, no status set later — and the tasks the
series gives the agent must not carry their own answers.

## What a copied ticket is

- Created after the base: not copied, except the tickets the series starts from (`Snapshot.keep_after`).
- A comment written after the base is dropped. The status goes back to the one the first later status change
  started from (`status: A -> B` in a journal's `changes` gives A); its id and closed flag come from the
  project's own tickets (`vocabulary`). `updated_on` is the last event that remains.
- A task (`Snapshot.tasks`) carries its description only, no comments, and must be open at the base.
- A trace of the answer (`Snapshot.traces`, any case): a comment carrying one is dropped, a ticket whose
  subject or description carries one is not copied, a task carrying one is a refusal. Each is named.
- Distillation: `knowledge_fqn` points at the bench's entry with the same address, and `DISTILLED_FROM` is
  written, only when the live ticket had the edge and the bench holds the entry.

## What it does NOT do

- Copy `RELATES_TO` or attachments' files: keycloak's graph has no `RELATES_TO` and no attachments
  (measured 2026-10-28). Attachments written after the base are dropped like comments.
- Write `MENTIONS`: graph-service derives them from `DISTILLED_FROM` (`ReconcileTicketMentions`).
- Delete: a bench already holding a ticket outside the snapshot is a refusal (`strays`).
- Read knowledge through the generic Query: graph-service refuses it (ADR-078). The ticket's own
  `knowledge_fqn` names its entry, and `GetKnowledgeBatch` says which the bench holds.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime

from ai_council_shared.graph_batch import EdgeRow, NodeRow


@dataclass(frozen=True)
class Snapshot:
    base: datetime
    #: The tickets the series gives the agent as tasks: description only, open at the base.
    tasks: frozenset[str]
    #: Tickets created after the base and copied anyway — the task the series starts from.
    keep_after: frozenset[str]
    #: Words that would hand the agent the answer to a task: the fix's names, its commit, its pull request.
    traces: tuple[str, ...]


KEYCLOAK = Snapshot(
    base=datetime(2026, 10, 15, 14, 29, 54, tzinfo=UTC),
    # Task 4 (2026-11-02) is nine issues at once; these six were open at the base. #54047, #54151 and #54239
    # were opened after it and are not copied: both agents read all nine from the task's own text.
    tasks=frozenset({"54280", "52912", "50740", "50981", "51248", "53555", "53751", "53935", "54002"}),
    keep_after=frozenset({"54280"}),
    # "missing scope filter" is how #50740's own thread names the cause. The bare "scope filter" also matched
    # four pre-base tickets about OIDC token scope filtering (#49048, #51807, #52404, #53817, 2026-10-28) —
    # none of them about the fix — and dropping them would only make the bench's tracker less like the real one.
    # Task 4's traces are the names its eight upstream fixes introduce (none is in the base tree; `canViewClient`
    # and `serviceAccountUserId` are, so they are not traces), their commits, and their pull requests as a pull
    # request is referred to (`#N`, `pull/N`): the bare numbers 54056 and 53721 also matched two comments of 2025
    # in #43754 (2026-11-02), a year before those pull requests existed.
    traces=("deniedScopes", "03052e79b9", "53313", "isForResourceType", "FGAPEvaluation.isDenied",
            "missing scope filter",
            "ClientInstallationUtils", "maskSecrets", "getAdapterConfigurationSecretKeys", "includeSecrets",
            "ensureServiceAccountsExist", "hasVisibleClientOrNone", "getAvailableClientScopes", "setUnresolved",
            "imported as unresolved", "Attribute value must not exceed", "Attribute name must not exceed",
            "c409798bfc", "e61e1e4e02", "32d89586d9", "e203767c06", "672f05e258", "b5be604d06", "e6566b0bfb",
            "709eb6c504",
            *(f"{form}{pr}" for pr in ("53761", "54033", "53758", "54056", "54152", "53721", "54252", "54061")
              for form in ("#", "pull/"))),
)

#: Properties of the live node that are not copied: the node's address and stamps belong to the live
#: project, and `content_hash` is the tracker's fingerprint of the ticket as it is TODAY.
_NOT_COPIED = frozenset({"fqn", "project_id", "updated_at", "content_hash"})
_STATUS_CHANGE = re.compile(r"^\s*status:\s*(.+?)\s*->\s*(.+?)\s*$")


class SnapshotRefusedError(ValueError):
    """The snapshot cannot be taken as asked: a task would carry its answer, or a status is unknown."""


def _closed(value: object) -> bool | None:
    return None if value is None else str(value).lower() == "true"


def _when(text: object) -> datetime | None:
    try:
        return datetime.fromisoformat(str(text)) if text else None
    except ValueError:
        return None


def _traced(text: str, traces: tuple[str, ...]) -> str:
    folded = text.casefold()
    return next((t for t in traces if t.casefold() in folded), "")


def vocabulary(tickets: list[dict[str, object]]) -> dict[str, tuple[str, bool]]:
    """Each status as the project's own tickets carry it: its id, and whether the tracker counts it closed.
    The flag is read in every spelling the graph holds (`"true"`, `"True"`, a boolean)."""
    out: dict[str, tuple[str, bool]] = {}
    for ticket in tickets:
        closed = _closed(ticket.get("status_is_closed"))
        if ticket.get("status") and closed is not None:
            out.setdefault(str(ticket["status"]), (str(ticket.get("status_id") or ""), closed))
    return out


def _split(entries: list[dict[str, object]], base: datetime) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    """(at or before the base, after it); an entry with no time cannot be placed and goes after."""
    before, after = [], []
    for entry in entries:
        when = _when(entry.get("created_on"))
        (before if when is not None and when <= base else after).append(entry)
    after.sort(key=lambda e: str(e.get("created_on") or ""))
    return before, after


def _status_at_base(status: str, later: list[dict[str, object]]) -> str:
    for entry in later:
        changes = entry.get("changes")
        for change in changes if isinstance(changes, list) else []:
            if match := _STATUS_CHANGE.match(str(change)):
                return match.group(1)
    return status


def _comments(tid: str, before: list[dict[str, object]], snap: Snapshot) -> tuple[list[dict[str, object]], list[str]]:
    if tid in snap.tasks:
        return [], [f"#{tid}: a task — description only, {len(before)} comment(s) before the base left out"]
    kept, notes = [], []
    for entry in before:
        trace = _traced(str(entry.get("notes") or ""), snap.traces)
        if trace:
            notes.append(f"#{tid}: a comment of {entry.get('created_on')} names {trace!r} — dropped")
        else:
            kept.append(entry)
    return kept, notes


def _refuse_text(ticket: dict[str, object], tid: str, snap: Snapshot) -> str:
    """The trace a ticket's own text carries, '' if none; a task carrying one is a refusal."""
    trace = _traced(f"{ticket.get('subject') or ''}\n{ticket.get('description') or ''}", snap.traces)
    if trace and tid in snap.tasks:
        raise SnapshotRefusedError(f"task #{tid} names {trace!r} in its own text: the agent would read its answer")
    return trace


def _status(ticket: dict[str, object], tid: str, later: list[dict[str, object]], snap: Snapshot,
            vocab: dict[str, tuple[str, bool]]) -> dict[str, str]:
    status = _status_at_base(str(ticket.get("status") or ""), later)
    if status not in vocab:
        raise SnapshotRefusedError(f"#{tid} stood at {status!r} at the base, a status no ticket of the project carries")
    status_id, closed = vocab[status]
    if closed and tid in snap.tasks:
        raise SnapshotRefusedError(f"task #{tid} was {status!r} at the base: a task must be open")
    return {"status": status, "status_id": status_id, "status_is_closed": json.dumps(closed)}


def at_base(ticket: dict[str, object], snap: Snapshot,
            vocab: dict[str, tuple[str, bool]]) -> tuple[dict[str, str] | None, list[str]]:
    """The ticket as it stood at the base and what was left out of it; None when it is not copied."""
    tid = str(ticket.get("external_id") or "")
    created = _when(ticket.get("created_on"))
    if created is None:
        return None, [f"#{tid}: no creation time — not copied"]
    if created > snap.base and tid not in snap.keep_after:
        return None, []
    if trace := _refuse_text(ticket, tid, snap):
        return None, [f"#{tid}: its own text names {trace!r} — not copied"]
    before, later = _split(json.loads(str(ticket.get("journals") or "[]")), snap.base)
    kept, notes = _comments(tid, before, snap)
    attachments, _ = _split(json.loads(str(ticket.get("attachments") or "[]")), snap.base)
    events = [str(created.isoformat()), *(str(e.get("created_on")) for e in kept)]
    props = {k: str(v) for k, v in ticket.items() if k not in _NOT_COPIED and v is not None}
    props |= _status(ticket, tid, later, snap, vocab)
    props |= {"journals": json.dumps(kept, ensure_ascii=False),
              "attachments": json.dumps(attachments, ensure_ascii=False),
              "updated_on": max(events, key=lambda e: _when(e) or created)}
    return props, notes


def bench_entry(knowledge_fqn: str, bench: str) -> str:
    """The bench's entry with the live entry's address: the bench's knowledge was copied address for address
    (some live tickets name their entry without the project prefix)."""
    return f"{bench}::{knowledge_fqn.split('::', 1)[-1]}"


def _ticket_row(props: dict[str, str], bench: str, bench_entries: set[str]) -> tuple[NodeRow, str]:
    fqn = f"{bench}::ticket/{props['source_id']}/{props['external_id']}"
    entry = bench_entry(props["knowledge_fqn"], bench) if props.get("knowledge_fqn") else ""
    absent = ["content_hash"]
    props = {**props, "project_id": bench}
    if entry in bench_entries:
        props["knowledge_fqn"] = entry
    else:
        props.pop("knowledge_fqn", None)
        absent.append("knowledge_fqn")
        entry = ""
    return NodeRow(fqn=fqn, label="Ticket", project_id=bench, properties=props, absent_properties=tuple(absent)), entry


def rows(snapshot: list[dict[str, str]], *, bench: str, source: dict[str, str], distilled: set[str],
         bench_entries: set[str]) -> tuple[list[NodeRow], list[EdgeRow]]:
    """The bench's `:TicketSource`, its `:Ticket` nodes, `REPORTED_BY` and `DISTILLED_FROM` — the fqns
    `orchestrator_service.ticket_graph` writes, under the bench's project. `distilled` names the tickets
    whose live node had a `DISTILLED_FROM` edge."""
    keep = ("source_id", "provider", "name", "base_url")
    source_fqn = f"{bench}::ticket_source/{source['source_id']}"
    nodes = [NodeRow(fqn=source_fqn, label="TicketSource", project_id=bench,
                     properties={"project_id": bench, **{k: source[k] for k in keep if source.get(k)}})]
    edges: list[EdgeRow] = []
    for props in snapshot:
        node, entry = _ticket_row(props, bench, bench_entries)
        nodes.append(node)
        edges.append(EdgeRow(source_fqn=node.fqn, target_fqn=source_fqn, edge_type="REPORTED_BY"))
        if entry and props["external_id"] in distilled:
            edges.append(EdgeRow(source_fqn=entry, target_fqn=node.fqn, edge_type="DISTILLED_FROM"))
    return nodes, edges


def only(nodes: list[NodeRow], edges: list[EdgeRow], wanted: set[str]) -> tuple[list[NodeRow], list[EdgeRow]]:
    """The rows of the named tickets alone, with their `:TicketSource` and their edges — for a task a series adds
    after its bench or copy was made: every other ticket stays exactly as the bench holds it. A named ticket this
    snapshot does not write is refused by name, never skipped."""
    named = [n for n in nodes if n.label == "Ticket" and str(n.properties.get("external_id")) in wanted]
    if missing := sorted(wanted - {str(n.properties.get("external_id")) for n in named}):
        msg = f"the snapshot writes no ticket {', '.join(f'#{t}' for t in missing)}"
        raise SnapshotRefusedError(msg)
    kept = {n.fqn for n in named}
    sources = [n for n in nodes if n.label == "TicketSource"]
    return sources + named, [e for e in edges if e.source_fqn in kept or e.target_fqn in kept]


def strays(existing: set[str], nodes: list[NodeRow]) -> list[str]:
    """Tickets the bench already holds that this snapshot would not write — a leftover of another snapshot,
    which a copy that only adds would leave readable."""
    return sorted(existing - {n.fqn for n in nodes if n.label == "Ticket"})
