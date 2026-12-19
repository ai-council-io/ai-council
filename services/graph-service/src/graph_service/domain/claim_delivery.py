"""What a reader is told about each knowledge entry it is handed — review's marks for its line
(ADR-195 §7, KC-2.8, KC-2.19).

## What it does not do

- It replaces no entry and hides none (R-KR-48). A position is not a restatement: the entry is
  delivered as its author wrote it, and what review found — outdated since C, the code diverging from
  a decision, superseded by (in whole or in part, in the reviewer's words), disputes — travels beside
  it under ``claim``. An entry with no position is
  delivered as it is, with nothing beside it: no mark is not a verdict.
- It raises no review. A reader whose code differs from the code a mark was set on is told so
  (R-KR-30); the review for that line is the sweep's — `claim_reviews` detections 1 (the position's
  own line moved) and 2 (a branch changed the bound code) — within the hour, not a write on every read.
- It does not read code facts into a position. Names, paths and signatures stay the graph's
  (R-KR-33), and the surfaces read the code from the line.

## What it does

`delivered_claims` returns, for each asked entry that holds a position on the reader's line, the
position as `claims.claims_for_reader` chooses it and the label `claims.label_for` derives from the
reader's own code and the entry's text now (``of_earlier_text``: a mark set on an earlier version
says so) — with the entries it replaces, is replaced by and disputes, by title. It pays one indexed
query on a delivery none of whose entries holds a position anywhere, which is every delivery until
the first verdict is applied: the reachability walk (356 ms on a base line with 2 445 merged lines,
`knowledge/note/f7a5fea767e34cba813bc6c1b9a67cf2`) runs only when a position can answer.

`entry_claims` hands a screen that names entries by title from an answer that knows nothing of review
(Most-read knowledge, Requirements, a ticket's distilled note — KR-47) the same ``claim`` the listing
carries, read by the entries' addresses; `entry_marks` is the narrower instrument of KC-4.1.

`replaced_approach` is R-KR-32: when review found every entry speaking for a piece of code
superseded — in whole or in part, each one's words say which — the reader is pointed at what
superseded them.

`ticket_history` is R-KR-47: an entry a ticket's distillation wrote records what was done then, and
travels under ``history`` — the ticket's number and date — so it is not read as how the code works
now. It does not depend on the reader's line, so it rides beside every such entry, position or not.

``line_unmeasured`` is HK-D25 rule 8: an entry whose writer's branch was not measured was placed as knowledge of the
project, and it says so, with why — it may hold only on the branch its writer worked on. Like history it is about
the entry, not the reader's line.

``uncommitted`` is R-KR-55: an entry written while the work it describes was not committed says so
— the commit its writer stood on and the files not on its line yet — until the work lands; an entry
whose writer's tree could not be read says that instead. Like history it does not depend on the
reader's line: it is about the entry's own line, where the writer worked. `beside_entries` gathers
both, one statement each for the whole delivery.

`deliver` is the one road of a DELIVERING read — the Read/Edit hook's `context-for-path` and the
brief's `GetKnowledgeForBriefing` — so both hand over the same positions, drop the same archived
entries and judge R-KR-32 over the same set: every entry that speaks for the code, before any
reader-side cut. `briefing_payload` is the brief's wire shape.

`entry_marks` is KC-4.1: of the entries a session was shown, the ones a delivery would now print a
mark beside — review's «outdated», «code diverges», «superseded by» (`MARKS`), and an author's
declaration that another entry replaced it (`supersessions`). It reads the first through
`delivered_claims` and the second through `KNOWLEDGE_CONTRADICTIONS_PROJECTION`, the projection every
knowledge read splices, so whoever asks is told nothing a delivery would not and nothing a delivery
prints is left out; and only of the entries the caller may see, so naming an entry is not a way to
read somebody else's draft. The hook that asked it at the end of a turn is gone — KC-4.1 was decided
A (ADR-202, amendment 2026-10-12) — and the read stays as the instrument that decision is re-measured
with: which of the entries sessions were shown carry a mark.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import TYPE_CHECKING, Any

from graph_service.domain import claim_revision_conflicts, visibility
from graph_service.domain.claim_line_text import names_read
from graph_service.domain.claims import (
    ClaimLabel,
    ReaderClaim,
    Relation,
    claims_for_reader,
    compared_identities,
    fingerprints_on_line,
    label_for,
)
from graph_service.domain.drafts import delivery_visibility_filter
from graph_service.domain.held import LINE_UNMEASURED
from graph_service.domain.knowledge.queries import KNOWLEDGE_CONTRADICTIONS_PROJECTION
from graph_service.domain.provenance import SOURCE_DISTILL
from graph_service.domain.ticket_links import own_ticket
from graph_service.domain.uncommitted import STATE_OVERDUE, STATE_READ, STATE_UNKNOWN

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from graph_service.repository import Neo4jRepository

#: Which of the asked entries hold a position on any line — the check that keeps the reachability
#: walk off a delivery no position can answer.
ANY_POSITION_CYPHER = """
// claim-delivery:any-position
MATCH (k:KnowledgeEntry)-[:HAS_CLAIM]->(:KnowledgeClaim)
WHERE k.fqn IN $fqns
RETURN DISTINCT k.fqn AS fqn
"""

#: The entries a delivery names — the related ones by title, and every one's text as it is now — by their heads;
#: ``revised`` marks an entry a line can read otherwise, named again as the reader reads it (`_names`).
TITLES_CYPHER = """
// claim-delivery:titles
MATCH (k:KnowledgeEntry) WHERE k.fqn IN $fqns
RETURN k.fqn AS fqn, coalesce(k.title, '') AS title, coalesce(k.type, '') AS type,
       coalesce(k.content_hash, '') AS content_hash, k.revision_seq IS NOT NULL AS revised
"""


#: Which of the asked entries a ticket's distillation wrote, and the tickets of their own project
#: they were distilled from (`DISTILLED_FROM`). One statement for a delivery, whatever its size.
HISTORY_CYPHER = """
// claim-delivery:ticket-history
MATCH (k:KnowledgeEntry) WHERE k.fqn IN $fqns AND k.provenance_source = $distill
OPTIONAL MATCH (k)-[:DISTILLED_FROM]->(t:Ticket) WHERE t.project_id = k.project_id
WITH k, t ORDER BY t.external_id
RETURN k.fqn AS fqn, coalesce(k.title, '') AS title, k.tags AS tags,
       toString(coalesce(k.updated_at, k.created_at)) AS written_at,
       [x IN collect(t) WHERE x IS NOT NULL | {
           number: toString(x.external_id), url: coalesce(x.url, ''),
           status: x.status, distill_state: x.distill_state,
           closed_with_proposed_tag: toString(x.status_is_closed) = 'true'
               AND k.tags CONTAINS '"state=proposed"',
           secondary: coalesce(x.knowledge_fqn, '') <> '' AND x.knowledge_fqn <> k.fqn,
           date: toString(coalesce(x.updated_on, x.created_on))
       }] AS tickets
"""


#: Which of the asked entries were written over work not on their line yet, or by a writer whose
#: tree could not be read (R-KR-55).
UNCOMMITTED_CYPHER = f"""
// claim-delivery:uncommitted
MATCH (k:KnowledgeEntry) WHERE k.fqn IN $fqns
  AND (k.uncommitted_state = '{STATE_UNKNOWN}'
       OR (k.uncommitted_state IN ['{STATE_READ}', '{STATE_OVERDUE}']
           AND coalesce(k.uncommitted_files, '{{}}') <> '{{}}'))
RETURN k.fqn AS fqn, k.uncommitted_state AS state, coalesce(k.uncommitted_over, '') AS over,
       coalesce(k.uncommitted_files, '{{}}') AS files, k.uncommitted_at AS written_at
"""


#: Which of the asked entries were written by a session whose branch was not measured, and why (HK-D25 rule 8).
LINE_UNMEASURED_CYPHER = f"""
// claim-delivery:line-unmeasured
MATCH (k:KnowledgeEntry) WHERE k.fqn IN $fqns AND k.{LINE_UNMEASURED} IS NOT NULL
RETURN k.fqn AS fqn, k.{LINE_UNMEASURED} AS reason
"""


def _day(value: object) -> str:
    """A stored moment as its date, or "" when there is none."""
    text = "" if value is None else str(value)
    return text[:10] if len(text) >= 10 else ""


def _later_than_note(ticket_date: object, written_at: object) -> bool:
    """Compare instants before dropping the time. Legacy entries may have dates only."""
    try:
        updated = datetime.fromisoformat(str(ticket_date))
        written = datetime.fromisoformat(str(written_at))
    except ValueError:
        return False
    if updated.tzinfo is None or written.tzinfo is None:
        return updated.date() > written.date()
    return updated > written


def _history_ticket(ticket: Mapping[str, Any], written_at: object) -> dict[str, Any]:
    result: dict[str, Any] = {
        "number": str(ticket.get("number") or ""),
        "url": str(ticket.get("url") or ""),
        "date": _day(ticket.get("date")),
    }
    if ticket.get("status"):
        result["status"] = ticket["status"]
    if ticket.get("distill_state") in ("pending", "stale"):
        result["distill_state"] = ticket["distill_state"]
    for flag in ("secondary", "closed_with_proposed_tag"):
        if ticket.get(flag):
            result[flag] = True
    if _later_than_note(ticket.get("date"), written_at):
        result["ticket_newer"] = True
    return result


def history_payload(tickets: Sequence[Mapping[str, Any]], written_at: object) -> dict[str, Any]:
    """The ``history`` a surface prints beside a ticket's entry: each ticket's number, link and the
    date the tracker last updated it, and the date the entry was written."""
    return {
        "tickets": [_history_ticket(t, written_at) for t in tickets],
        "written_at": _day(written_at),
    }


def uncommitted_payload(state: str, over: str, files: Sequence[str], written_at: object) -> dict[str, Any]:
    """The ``uncommitted`` a surface prints beside an entry: ``waiting`` — its work is not on its
    line yet; ``overdue`` — still not, seven days on, and review was asked (R-KR-54); ``unknown`` —
    its writer's tree could not be read. ``over`` is the commit the writer stood on."""
    if state == STATE_UNKNOWN:
        return {"state": "unknown", "written_at": _day(written_at)}
    return {
        "state": "overdue" if state == STATE_OVERDUE else "waiting",
        "over": over,
        "files": sorted(files),
        "written_at": _day(written_at),
    }


async def written_over_uncommitted(
    repo: Neo4jRepository, entry_fqns: Sequence[str],
) -> dict[str, dict[str, Any]]:
    """Each asked entry whose work is not on its line, or whose writer's tree was unread (R-KR-55)."""
    wanted = list(dict.fromkeys(fqn for fqn in entry_fqns if fqn))
    if not wanted:
        return {}
    marks: dict[str, dict[str, Any]] = {}
    for row in await repo.query(UNCOMMITTED_CYPHER, fqns=wanted):
        try:
            files = json.loads(str(row["files"]))
        except ValueError:
            files = {}
        marks[str(row["fqn"])] = uncommitted_payload(
            str(row["state"]), str(row["over"]), list(files) if isinstance(files, dict) else [],
            row["written_at"],
        )
    return marks


async def line_unmeasured(repo: Neo4jRepository, entry_fqns: Sequence[str]) -> dict[str, str]:
    """Each asked entry whose writer's branch was not measured, with why (HK-D25 rule 8): Council placed it as knowledge
    of the project, and the reader is told so, because it may hold only on the branch its writer worked on."""
    wanted = list(dict.fromkeys(fqn for fqn in entry_fqns if fqn))
    if not wanted:
        return {}
    return {
        str(row["fqn"]): str(row["reason"])
        for row in await repo.query(LINE_UNMEASURED_CYPHER, fqns=wanted) if str(row["reason"] or "").strip()
    }


async def beside_entries(repo: Neo4jRepository, entry_fqns: Sequence[str]) -> dict[str, dict[str, Any]]:
    """What a reader is told beside each asked entry whatever their line: its ticket history, its uncommitted work and
    that its writer's branch was not measured — keyed by entry, holding only what applies."""
    beside: dict[str, dict[str, Any]] = {}
    for key, marks in (
        ("history", await ticket_history(repo, entry_fqns)),
        ("uncommitted", await written_over_uncommitted(repo, entry_fqns)),
        (LINE_UNMEASURED, await line_unmeasured(repo, entry_fqns)),
    ):
        for fqn, mark in marks.items():
            beside.setdefault(fqn, {})[key] = mark
    return beside


async def ticket_history(repo: Neo4jRepository, entry_fqns: Sequence[str]) -> dict[str, dict[str, Any]]:
    """Each asked entry a ticket's distillation wrote, as the history a reader is told it is (R-KR-47).

    A ticket is named by its number in the tracker, ordered by it, with the date the tracker last
    updated it. A note the reconciler stamped without an edge (`stamp_unlinked_ticket_notes`) names
    the number its title and its one ``ticket_id=`` tag agree on, with no date: the ticket was not
    reached, and a date made up for it would be a fact nobody measured.

    What it does not do: name a ticket for an assembly with no edge — which of its tickets it is about
    has no answer — or say anything of an entry a person wrote, ticket number in its title or not.
    """
    wanted = list(dict.fromkeys(fqn for fqn in entry_fqns if fqn))
    if not wanted:
        return {}
    history: dict[str, dict[str, Any]] = {}
    for row in await repo.query(HISTORY_CYPHER, fqns=wanted, distill=SOURCE_DISTILL):
        tickets = list(row["tickets"] or [])
        if not tickets and (own := own_ticket(str(row["title"]), row["tags"])):
            tickets = [{"number": own}]
        history[str(row["fqn"])] = history_payload(tickets, row["written_at"])
    return history


def _related(relations: Sequence[Relation], titles: Mapping[str, Mapping[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for relation in relations:
        entry = relation.claim.entry_fqn
        known = titles.get(entry) or {}
        out.append({
            "fqn": entry,
            "title": str(known.get("title") or ""),
            "type": str(known.get("type") or ""),
            "since_commit": relation.since_commit,
            "wording": relation.wording,
        })
    return out


def label_payload(label: ClaimLabel) -> dict[str, Any]:
    return {
        "kind": label.kind,
        "commit": label.commit,
        "measured_at": label.measured_at,
        "comparable": label.comparable,
        "differs": list(label.differs),
        "divergence": label.divergence,
        "code_predates_entry": label.code_predates_entry,
        "archive_reason": label.archive_reason,
        "of_earlier_text": label.of_earlier_text,
        "pending": list(label.pending),
        "measured": label.measured,
    }


def claim_payload(
    reader_claim: ReaderClaim, label: ClaimLabel, titles: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    """What review found about one entry, as a surface prints it beside the entry. Only for an entry
    that holds a position."""
    claim = reader_claim.claim
    if claim is None:
        msg = f"{reader_claim.entry_fqn} holds no position for this reader"
        raise ValueError(msg)
    return {
        "standing": reader_claim.standing,
        "kind": claim.kind,
        # When this position was last written — the verdict's date, not the entry's.
        "checked_at": claim.updated_at,
        "line": claim.line_fqn,
        "label": label_payload(label),
        "replaced_by": _related(reader_claim.superseded_by, titles),
        "replaces": _related(reader_claim.replaces, titles),
        "disputes": _related(reader_claim.disputes, titles),
    }


async def delivered_claims(
    repo: Neo4jRepository,
    *,
    project_id: str,
    line: visibility.ReaderLine,
    apply_branch_scope: bool,
    entry_fqns: Sequence[str],
) -> dict[str, dict[str, Any]]:
    """Each asked entry that holds a position for a reader on ``line``, as `claim_payload` prints it; an entry absent
    holds none for this reader. A reader asking for every branch at once has no nearest line, so no position answers
    it; one whose reads are not narrowed (``apply_branch_scope`` off) reads the default line's and every head."""
    branch = line.branch if apply_branch_scope else ""
    wanted = list(dict.fromkeys(fqn for fqn in entry_fqns if fqn))
    if not wanted:
        return {}
    holding = sorted({str(row["fqn"]) for row in await repo.query(ANY_POSITION_CYPHER, fqns=wanted)})
    if not holding:
        return {}
    try:
        readers = await claims_for_reader(
            repo, project_id=project_id, repo_id=line.repo_id, branch=branch, entry_fqns=holding,
        )
    except ValueError:
        return {}
    standing = [reader for reader in readers.values() if reader.claim is not None]
    if not standing:
        return {}
    line_fingerprints = await fingerprints_on_line(
        repo, project_id=project_id, repo_id=line.repo_id, branch=branch, identities=identities,
    ) if (identities := compared_identities(standing)) else {}
    named = sorted({
        *(reader.entry_fqn for reader in standing),
        *(
            relation.claim.entry_fqn
            for reader in standing
            for relation in (*reader.superseded_by, *reader.replaces, *reader.disputes)
        ),
    })
    titles = await _names(repo, named, ClaimsAsked(project_id, named, line, apply_branch_scope))
    return {
        reader.entry_fqn: claim_payload(
            reader,
            label_for(
                reader, line_fingerprints,
                entry_hash_now=str((titles.get(reader.entry_fqn) or {}).get("content_hash") or "") or None,
            ),
            titles,
        )
        for reader in standing
    }


async def _names(repo: Neo4jRepository, fqns: Sequence[str], reader: ClaimsAsked) -> dict[str, Mapping[str, Any]]:
    """The entries an answer about review names (``fqns``), each with the title and hash its reader reads it with
    (ADR-233, BR-4.4d-4): by the heads, and an entry with a revision again under the reader's own scope — the text
    its line chooses, by address (`claim_line_text.names_read`). A project with no revision pays the heads' read."""
    heads = {str(row["fqn"]): row for row in await repo.query(TITLES_CYPHER, fqns=list(fqns))}
    return await names_read(repo, heads, lambda: _reader_scope(repo, reader))


async def _reader_scope(repo: Neo4jRepository, reader: ClaimsAsked) -> visibility.ReadScope:
    """The scope the reader's own read was narrowed by — the one lever every branch-aware read consults."""
    return await visibility.scope_for_read(
        repo, project_id=reader.project_id, line=reader.line, apply_branch_scope=reader.apply_branch_scope,
    )


async def _visible(repo: Neo4jRepository, asked: ClaimsAsked) -> list[dict[str, Any]]:
    """:data:`VISIBLE_CYPHER` for ``asked``: the named entries the caller may see, with the declared supersessions
    beside them named by the texts the reader's line reads (BR-4.4b-2)."""
    scope = await _reader_scope(repo, asked)
    return await repo.query(
        VISIBLE_CYPHER, fqns=list(asked.entry_fqns), pid=asked.project_id, uid=asked.caller_user_id, **scope.params(),
    )


def attach_claims(
    entries: Sequence[dict[str, Any]],
    claims: Mapping[str, dict[str, Any]],
    *,
    keep_archived: bool,
    beside: Mapping[str, Mapping[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """The entries, each with its position under ``claim`` when it holds one and what `beside_entries`
    says beside it (``history``, ``uncommitted``, ``line_unmeasured``, a conflict's ``revision_conflict_review``);
    never mutates the input.

    A delivery drops an archived position's entry — it is false since it was written (R-KR-26; no
    verdict archives any more, KC-D7) — and a read that names entries (`get_knowledge`,
    `list_knowledge`) keeps it, labelled: the archive is reversible, and a person asked for exactly
    this entry.
    """
    out: list[dict[str, Any]] = []
    for entry in entries:
        fqn = str(entry.get("fqn") or "")
        claim = claims.get(fqn)
        told = dict(beside[fqn]) if beside and fqn in beside else {}
        if claim is None:
            out.append({**entry, **told} if told else entry)
        elif keep_archived or claim["standing"] != "archived":
            out.append({**entry, "claim": claim, **told})
    return out


async def with_claims(
    repo: Neo4jRepository,
    entries: Sequence[dict[str, Any]],
    *,
    project_id: str,
    line: visibility.ReaderLine,
    apply_branch_scope: bool,
    keep_archived: bool,
) -> list[dict[str, Any]]:
    """`delivered_claims`, `beside_entries` with a conflict's verdict (`_beside`) and `attach_claims` in one call —
    the MCP reads' road (KC-2.8, R-KR-47, R-KR-55, BR-4.6c)."""
    fqns = [str(e.get("fqn") or "") for e in entries]
    claims = await delivered_claims(
        repo, project_id=project_id, line=line, apply_branch_scope=apply_branch_scope, entry_fqns=fqns,
    )
    return attach_claims(
        entries, claims, keep_archived=keep_archived, beside=await _beside(repo, project_id, entries),
    )


async def _beside(
    repo: Neo4jRepository, project_id: str, entries: Sequence[Mapping[str, Any]],
) -> dict[str, dict[str, Any]]:
    """`beside_entries`, and what review found about the two texts of each entry read with a revision conflict
    (`claim_revision_conflicts.conflict_reviews`, BR-4.6c): the one place both reach every read that hands entries
    over."""
    beside = await beside_entries(repo, [str(e.get("fqn") or "") for e in entries])
    for fqn, review in (await claim_revision_conflicts.conflict_reviews(repo, project_id, entries)).items():
        beside.setdefault(fqn, {})[claim_revision_conflicts.CONFLICT_REVIEW] = review
    return beside


#: The labels that tell a reader not to act on an entry as it stands (KC-4.1): a description the
#: code moved on from, code departing from a decision, an entry review found another one supersedes
#: — in whole or in part, the reviewer's words say which (KR-41). A label that
#: vouches for the entry or only dates it (verified, measured) is no mark; an archived entry is not
#: delivered at all, and no verdict archives any more (KC-D7).
MARKS = ("outdated", "code_diverges", "superseded")

#: The most entries one request may name. Ten times the most a session was shown whole is 4 310
#: (`tests/scale_profile.py`); more is refused with this number in the sentence.
ENTRY_MARKS_ASKED_MAX = 10_000

#: Which of the named entries this caller may see, under the predicate every delivery carries, with
#: the declared supersessions every knowledge read prints beside them. Needs the reader's ``ReadScope.params()``.
VISIBLE_CYPHER = f"""
// claim-delivery:visible
MATCH (k:KnowledgeEntry) WHERE k.fqn IN $fqns AND k.project_id = $pid AND {delivery_visibility_filter("k")}
RETURN k.fqn AS fqn, {KNOWLEDGE_CONTRADICTIONS_PROJECTION}
"""


@dataclass(frozen=True)
class MarkRelation:
    fqn: str
    title: str
    #: Why, in the declaring author's words; "" for review's relations, which carry no words.
    reason: str = ""


@dataclass(frozen=True)
class EntryMark:
    """One entry's mark, in review's words, as a reader on the line is told it now."""

    entry_fqn: str
    title: str
    #: One of `MARKS`: review's label, or "superseded" when only a declaration marks the entry.
    mark: str
    #: The commit at which the code was found to diverge; "" for a replaced entry.
    commit: str = ""
    #: What review found the code doing instead; "" for a replaced entry.
    divergence: str = ""
    #: The mark was set on an earlier text of the entry; None — not judged.
    of_earlier_text: bool | None = None
    replaced_by: tuple[MarkRelation, ...] = ()
    #: The entries an author declared replace this one (`supersede_knowledge`), with the reason.
    declared_replaced_by: tuple[MarkRelation, ...] = ()


@dataclass(frozen=True)
class EntryMarks:
    #: How many of the named entries the caller may see — the population the marks were looked for in.
    visible: int = 0
    marks: list[EntryMark] = field(default_factory=list)


async def entry_marks(
    repo: Neo4jRepository,
    *,
    project_id: str,
    line: visibility.ReaderLine,
    apply_branch_scope: bool,
    entry_fqns: Sequence[str],
    caller_user_id: str,
) -> EntryMarks:
    """Which of these entries a delivery to a reader on ``line`` would now print a mark beside (KC-4.1).

    ## What it does not do

    - Judge a mark. It says what review left, not whether review was right; KC-2.6 measures that.
    - See an entry the caller may not: a deleted, archived or provisional entry, or somebody else's
      draft, is not asked about and not counted in ``visible``.
    - Answer a reader asking for every branch at once with review's marks: there is no nearest line
      (`delivered_claims`). A declaration is not bound to a line, so it is still named.

    The marks come back in the order the entries were named. A fixed number of statements whatever
    the count: the reader's scope, the visibility read (with the declarations, named by the reader's
    texts), `delivered_claims`, and the titles of the marked as the reader reads them (`_names`).
    """
    wanted = list(dict.fromkeys(fqn for fqn in entry_fqns if fqn))
    if not wanted:
        return EntryMarks()
    reader = ClaimsAsked(project_id, wanted, line, apply_branch_scope, caller_user_id)
    declared = {
        str(row["fqn"]): tuple(
            MarkRelation(
                fqn=str(c.get("fqn") or ""), title=str(c.get("title") or ""),
                reason=str(c.get("stale_reason") or c.get("reason") or ""),
            )
            for c in row.get("contradictions") or []
            if c.get("direction") == "this_is_stale"
        )
        for row in await _visible(repo, reader)
    }
    visible = [fqn for fqn in wanted if fqn in declared]
    claims = await delivered_claims(
        repo, project_id=project_id, line=line, apply_branch_scope=apply_branch_scope, entry_fqns=visible,
    )
    reviewed = {fqn for fqn in visible if fqn in claims and claims[fqn]["label"]["kind"] in MARKS}
    marked = [fqn for fqn in visible if fqn in reviewed or declared[fqn]]
    if not marked:
        return EntryMarks(visible=len(visible))
    titles = {fqn: str(row["title"]) for fqn, row in (await _names(repo, marked, reader)).items()}
    marks = []
    for fqn in marked:
        label = claims[fqn]["label"] if fqn in reviewed else {}
        marks.append(EntryMark(
            entry_fqn=fqn,
            title=titles.get(fqn, ""),
            mark=str(label.get("kind") or "superseded"),
            commit=str(label.get("commit") or ""),
            divergence=str(label.get("divergence") or ""),
            of_earlier_text=label.get("of_earlier_text"),
            replaced_by=tuple(
                MarkRelation(fqn=str(r["fqn"]), title=str(r["title"])) for r in claims[fqn]["replaced_by"]
            ) if fqn in reviewed else (),
            declared_replaced_by=declared[fqn],
        ))
    return EntryMarks(visible=len(visible), marks=marks)


@dataclass(frozen=True)
class EntryClaims:
    #: How many of the named entries the caller may see — the population the claims were looked for in.
    visible: int = 0
    #: Each seen entry holding a position for the reader's line, as `claim_payload` prints it.
    claims: dict[str, dict[str, Any]] = field(default_factory=dict)


@dataclass(frozen=True)
class ClaimsAsked:
    """What a screen asks `entry_claims`: the entries it names, the reader and the reader's line — and, its entries
    aside, the reader every answer about review here is read for (`_names`, `_replacements`)."""

    project_id: str
    entry_fqns: Sequence[str]
    #: The reader's line, as the Knowledge listing reads it (no branch — the default view; no repository — the branch
    #: is read in every repository that has one by its name), and whether the listing's reads are narrowed by it.
    line: visibility.ReaderLine
    apply_branch_scope: bool
    caller_user_id: str = ""


async def entry_claims(repo: Neo4jRepository, asked: ClaimsAsked) -> EntryClaims:
    """The `claim` the Knowledge listing carries for each of these entries, for a screen that names
    entries by title from an answer that knows nothing of review (KR-47: Most-read knowledge,
    Requirements, a ticket's distilled note).

    ## What it does not do

    - Narrow the claims to the three `MARKS`: a screen draws the listing's badges, and those include
      "checked on other code", "not compared yet" and a dispute (`entry_marks` is the instrument that
      narrows).
    - Read an entry the caller may not see: a deleted, archived or provisional entry, or somebody
      else's draft, is not asked about and not counted in ``visible``.
    - Answer a reader asking for every branch at once: there is no nearest line (`delivered_claims`).
    - Carry what a listing says beside an entry (ticket history, uncommitted work): only the claim.

    The same visibility read as `entry_marks` and the producer the listing's `with_claims` uses, so
    the answer is the listing's `claim` entry for entry; a fixed number of statements whatever the
    count. An archived position is kept, as the listing keeps it.
    """
    wanted = list(dict.fromkeys(fqn for fqn in asked.entry_fqns if fqn))
    if not wanted:
        return EntryClaims()
    seen = {str(row["fqn"]) for row in await _visible(repo, replace(asked, entry_fqns=wanted))}
    visible = [fqn for fqn in wanted if fqn in seen]
    claims = await delivered_claims(
        repo, project_id=asked.project_id, line=asked.line, apply_branch_scope=asked.apply_branch_scope,
        entry_fqns=visible,
    )
    return EntryClaims(visible=len(visible), claims={fqn: claims[fqn] for fqn in visible if fqn in claims})


def replaced_approach(
    entry_fqns: Sequence[str], claims: Mapping[str, Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """What replaced the approach this code implements, when every entry about it was replaced (R-KR-32).

    Empty when any entry speaking for the code still stands — current, or not reviewed at all — since
    then the code is described by something nobody has replaced. Each replacing entry is named once.
    """
    if not entry_fqns:
        return []
    replacing: dict[str, dict[str, Any]] = {}
    for fqn in entry_fqns:
        claim = claims.get(fqn)
        if claim is None or claim.get("standing") != "superseded":
            return []
        for relation in claim.get("replaced_by") or []:
            replacing.setdefault(str(relation.get("fqn") or ""), dict(relation))
    replacing.pop("", None)
    return list(replacing.values())


@dataclass(frozen=True)
class Delivery:
    """What a delivering read hands a reader about the entries it found (KC-2.8).

    ``entries`` carry their positions, archived ones dropped (R-KR-26); ``claims`` holds every asked
    entry's position, archived included, for a caller that also names entries it withheld;
    ``replaced_approach`` is R-KR-32, judged over every entry asked about.
    """

    entries: list[dict[str, Any]]
    claims: dict[str, dict[str, Any]]
    archived: frozenset[str]
    replaced_approach: list[dict[str, Any]]
    #: Entries delivered because they replace one that speaks for the code (R-KR-25) — not found by
    #: their own anchors; each carries ``inherited_from``.
    inherited: frozenset[str] = frozenset()


#: Reads the entries at the given addresses that this reader may be delivered, shaped like the
#: delivery's own rows (`knowledge.knowledge_by_address`, bound to the reader and the code).
InheritedReader = Callable[[list[str]], Awaitable[list[dict[str, Any]]]]

#: How far a replacement chain is followed: A replaced by B replaced by C … Measured on the stand
#: 2026-10-14 the longest chain is 1 (`tests/scale_profile.REPLACEMENT_CHAIN_LONGEST`); four steps
#: leave headroom, and the seen-set ends a cycle whatever the bound.
INHERITANCE_DEPTH = 4


async def deliver(  # noqa: PLR0913 — the reader's line and its lever, and the read of what it inherits
    repo: Neo4jRepository,
    entries: Sequence[dict[str, Any]],
    *,
    project_id: str,
    line: visibility.ReaderLine,
    apply_branch_scope: bool,
    read_inherited: InheritedReader | None = None,
) -> Delivery:
    """The one road of a delivering read: the hook's `context-for-path` and the brief.

    What it does not do: a replacement delivered to the replaced entry's code (R-KR-25) is not
    checked on THAT code — review measures an entry by its own anchors, so the replacement arrives
    there with no mark of its own unless it holds one already (scenario S-1 is met for the pointer,
    not for "verified on code"). A replacement declared by an author (`supersede_knowledge`, "on this
    point") is not inherited: only the supersession review found on the reader's line is — in whole
    or in part, its words say which (KR-41).

    ``entries`` are every entry that speaks for the code, before any reader-side cut: a brief keeps
    its top ten, and R-KR-32 judged over those ten would call a code's approach replaced while an
    eleventh entry about it still stands. ``read_inherited`` reads the replacements: each is placed
    right before the entry it replaces, carrying ``inherited_from``; a chain is followed to
    `INHERITANCE_DEPTH`. R-KR-32 stays judged over the entries that speak for the code by their own
    anchors.
    """
    speaking = [str(e.get("fqn") or "") for e in entries]
    claims = await delivered_claims(
        repo, project_id=project_id, line=line, apply_branch_scope=apply_branch_scope, entry_fqns=speaking,
    )
    archived = frozenset(fqn for fqn, claim in claims.items() if claim["standing"] == "archived")
    inherited: dict[str, dict[str, Any]] = {}
    if read_inherited is not None:
        inherited = await _replacements(
            repo, entries, claims, read_inherited, ClaimsAsked(project_id, speaking, line, apply_branch_scope),
        )
    together = _placed(entries, inherited)
    return Delivery(
        entries=attach_claims(
            together, claims, keep_archived=False, beside=await _beside(repo, project_id, together),
        ),
        claims=claims,
        archived=archived,
        replaced_approach=replaced_approach([fqn for fqn in speaking if fqn not in archived], claims),
        inherited=frozenset(inherited),
    )


def _replacers(fqn: str, claims: Mapping[str, Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Who supersedes ``fqn`` on the reader's line — the supersession review found, in whole or in
    part, its words say which — an archived position excepted (it is false since it was written and
    is not delivered)."""
    claim = claims.get(fqn)
    if claim is None or claim.get("standing") != "superseded":
        return []
    return [dict(r) for r in claim.get("replaced_by") or [] if r.get("fqn")]


async def _replacements(
    repo: Neo4jRepository,
    entries: Sequence[dict[str, Any]],
    claims: dict[str, dict[str, Any]],
    read_inherited: InheritedReader,
    reader: ClaimsAsked,
) -> dict[str, dict[str, Any]]:
    """Every replacement of a speaking entry, read and marked with what it replaces; ``claims`` gains
    their positions, so a replacement that is itself replaced is followed down its chain."""
    titles = {str(e.get("fqn") or ""): str(e.get("title") or "") for e in entries}
    seen = set(titles)
    inherited: dict[str, dict[str, Any]] = {}
    frontier: dict[str, list[dict[str, str]]] = {}
    for fqn in titles:
        for replacer in _replacers(fqn, claims):
            if replacer["fqn"] not in seen:
                frontier.setdefault(replacer["fqn"], []).append({"fqn": fqn, "title": titles[fqn]})
    for _ in range(INHERITANCE_DEPTH):
        if not frontier:
            break
        rows = await read_inherited(sorted(frontier))
        claims.update(await delivered_claims(
            repo, project_id=reader.project_id, line=reader.line, apply_branch_scope=reader.apply_branch_scope,
            entry_fqns=[str(row.get("fqn") or "") for row in rows],
        ))
        following: dict[str, list[dict[str, str]]] = {}
        for row in rows:
            fqn = str(row.get("fqn") or "")
            seen.add(fqn)
            inherited[fqn] = {**row, "inherited_from": frontier.get(fqn, [])}
            for replacer in _replacers(fqn, claims):
                if replacer["fqn"] not in seen and replacer["fqn"] not in frontier:
                    following.setdefault(replacer["fqn"], []).append(
                        {"fqn": fqn, "title": str(row.get("title") or "")},
                    )
        frontier = following
    return inherited


def _placed(
    entries: Sequence[dict[str, Any]], inherited: Mapping[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    """The entries with each replacement placed right before the first entry it replaces — and a
    replacement of a replacement before that one — so it takes the replaced entry's rank and is
    first in line for whatever budget the surface has."""
    children: dict[str, list[dict[str, Any]]] = {}
    for row in inherited.values():
        parents = row.get("inherited_from") or []
        if parents:
            children.setdefault(str(parents[0]["fqn"]), []).append(row)

    def before(fqn: str, path: frozenset[str]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for child in children.get(fqn, []):
            name = str(child.get("fqn") or "")
            if name in path:
                continue
            out += [*before(name, path | {name}), child]
        return out

    placed: list[dict[str, Any]] = []
    for entry in entries:
        fqn = str(entry.get("fqn") or "")
        placed += [*before(fqn, frozenset({fqn})), entry]
    return placed


def briefing_payload(
    entries: Sequence[dict[str, Any]], replaced: Sequence[dict[str, Any]],
) -> dict[str, Any]:
    """`GetKnowledgeForBriefing`'s answer: the entries a brief may hand over, and R-KR-32 for the code."""
    return {"entries": list(entries), "replaced_approach": list(replaced)}
