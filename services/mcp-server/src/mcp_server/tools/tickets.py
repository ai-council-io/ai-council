"""Ticket MCP tools (ADR-056, phase 3-MCP).

Read/query tools that let an AI assistant work with the ticketing overlay the
backend produces: the ``:Ticket`` graph projection (written by ticketing-service)
and — once distilled by the shared ``agent-job-worker`` (phase 5) — the
``KnowledgeEntry`` notes tagged ``source=<provider>`` / ``ticket_id=<id>`` (the providers:
``ai_council_shared.ticket_providers``).

Two analyst scenarios drive these tools (ADR-056):
  * "in which ticket was X done?" — :func:`find_tickets_for`. Answered from the
    ``:MENTIONS`` edge first (evidence: the ticket really is linked to that code) and
    only then from word matching, which is all this tool had before AF-69.
  * "I want to test ticket XXX, here's my plan, advise" — :func:`recommend_for_ticket`.
    It returns a real recommendation, computed from the graph. It used to assemble a
    context block and close with ``<advice status="deferred">``, pointing at an LLM step
    in the phase 5 agent-job-worker seam that was never wired — and the "linked code areas" it
    printed were the raw ``affected_patterns`` STRINGS, so a ticket whose patterns
    resolved to nothing still showed a confident list.

All four tools are strictly read-only: they never call an LLM and never mutate
state. That is unchanged — the advice is DERIVED (rules bound to the touched code,
problems already reported there, files that move with it, earlier tickets on the same
code), not generated. Distillation itself is still done by the agent-job-worker host
runner (see KB note "Ticketing distillation seam").
"""

from __future__ import annotations

import logging
import re
from typing import Any, Protocol

from ai_council_shared.degradation import degraded_marker
from ai_council_shared.knowledge_source_key import (
    ticket_ref_tags,
    ticket_refs_from_tags,
)
from ai_council_shared.ticket_providers import TICKET_PROVIDER_KEYS

from mcp_server.client import get_client, resolve_project, resolve_repo
from mcp_server.server import mcp
from mcp_server.tools.branch_anchors import read_line
from mcp_server.tools.formatters import assembled_badge, clean_fqn, fmt_degraded
from mcp_server.tools.response_budget import (
    SEARCH_RESPONSE_BUDGET_CHARS,
    TICKET_HISTORY_BUDGET_CHARS,
    by_severity,
    take_within_budget,
)
from mcp_server.xml_text import xml_attr, xml_text

# Knowledge tag conventions the distillation writes (ADR-056 §4 / seam note).
# A distilled ticket note carries ``source=<provider>`` and ``ticket_id=<id>``.
logger = logging.getLogger(__name__)

_TICKET_ID_TAG_PREFIX = "ticket_id="

# Candidate pool size for the raw-ticket / knowledge scan in find_tickets_for —
# wide enough to catch relevant matches, bounded so one huge project cannot
# blow up the context window.
_SCAN_LIMIT = 200

_TOKEN_RE = re.compile(r"[a-z0-9]+")


def _source_tags(source_id: str) -> list[str]:
    """The ``source=<provider>`` tags a distilled ticket note carries — the one asked for,
    or every provider's (ADR-173). A default of one provider hid every other provider's
    notes from a search that named none."""
    providers = [source_id] if source_id else sorted(TICKET_PROVIDER_KEYS)
    return [f"source={provider}" for provider in providers]


def _relevance(query: str, query_tokens: set[str], haystack: str) -> int:
    """Cheap, honest text-relevance score of ``query`` against ``haystack``.

    Substring-per-token plus a whole-phrase bonus — deterministic, no LLM.
    Higher is more relevant; 0 means no match.
    """
    if not haystack:
        return 0
    hay = haystack.lower()
    score = sum(1 for tok in query_tokens if tok in hay)
    if query and query.lower() in hay:
        score += 3
    return score


#: What a proven link is worth against a word match. Not a tuned weight: a ticket whose
#: distilled note named this code and whose pattern resolved is a different KIND of answer
#: from a ticket whose subject happens to contain the word, and no number of coinciding
#: words should be able to overtake it. The count of shared areas breaks ties within the
#: evidence layer itself.
_EVIDENCE_SCORE = 1000

#: How many resolved entities feed the reverse lookup. A cost guard on the query side:
#: a one-word query can resolve to hundreds of entities, and every one of them widens the
#: `MENTIONS` lookup without making the answer more precise.
_EVIDENCE_ENTITY_LIMIT = 25


class _EvidenceClient(Protocol):
    """The two calls this layer needs — narrow on purpose.

    A Protocol rather than the whole gateway client so the helper states its own
    dependency: a reader can see it searches and reads links, and nothing else.
    """

    async def search_entities(
        self, project_id: str, query: str, *, limit: int = ...,
    ) -> dict[str, Any]: ...

    async def get_ticket_links(
        self,
        project_id: str,
        *,
        entity_fqns: list[str] | None = ...,
        external_ids: list[str] | None = ...,
    ) -> dict[str, Any]: ...


async def _tickets_by_code(
    client: _EvidenceClient, project_id: str, query: str,
) -> tuple[dict[str, dict[str, Any]], list[dict[str, str]]]:
    """Tickets linked by ``:MENTIONS`` to whatever the query resolves to, and what was unread.

    Best-effort — this layer ADDS precision to an answer the two lexical layers still produce
    on their own, so an unreachable search degrades the ranking rather than failing the tool.
    It is NOT quiet about it (ADR-204): a row's ``match`` names the layers that found it, so a
    missing ``code`` layer reads as "no code mentions this ticket" unless the answer says the
    code layer was never read. Emptiness here is the normal case — most queries name no entity
    — which is exactly why an empty layer must not also stand for a failed one.
    """
    try:
        found = await client.search_entities(
            project_id, query, limit=_EVIDENCE_ENTITY_LIMIT,
        )
        fqns = [
            str(item.get("fqn") or "")
            for item in (found.get("entities") or found.get("results") or [])
            if str(item.get("fqn") or "")
        ]
        if not fqns:
            return {}, []
        links = await client.get_ticket_links(project_id, entity_fqns=fqns)
    except Exception as exc:  # noqa: BLE001 - declared by the caller, never fatal to the search
        logger.warning("Ticket evidence lookup failed for %s", project_id, exc_info=True)
        return {}, [degraded_marker("ticket_code_links", "", exc)]

    out: dict[str, dict[str, Any]] = {}
    for row in links.get("tickets") or []:
        ext_id = str(row.get("external_id") or "")
        if not ext_id:
            continue
        entry = out.setdefault(ext_id, {
            "subject": str(row.get("subject") or ""),
            "status": str(row.get("status") or ""),
            "url": str(row.get("url") or ""),
            "fqns": [],
        })
        fqn = str(row.get("fqn") or "")
        if fqn and fqn not in entry["fqns"]:
            entry["fqns"].append(fqn)
    return out, []


def _ticket_id_from_tags(tags: list[Any]) -> str:
    """Extract ``<id>`` from a ``ticket_id=<id>`` knowledge tag, or ``""``."""
    for tag in tags:
        tag_str = str(tag)
        if tag_str.startswith(_TICKET_ID_TAG_PREFIX):
            return tag_str[len(_TICKET_ID_TAG_PREFIX):].strip()
    return ""


def _search_notes(
    tickets: list[dict[str, Any]],
    entries: list[dict[str, Any]],
    source_id: str,
) -> list[str]:
    """The note beside a thin answer — saying WHICH emptiness this is (defect a8601490).

    With no tickets scanned the answer must not name distillation: nothing exists for the
    distiller to work on, and that sentence sent the reader to a worker with nothing to do
    instead of to the absent ticket source. With tickets scanned but none distilled, the
    distillation note is exactly right.
    """
    if not tickets:
        return [f"  <note>{_no_tickets_sentence(source_id)}</note>"]
    if not entries:
        return [
            f"  <note>None of the {len(tickets)} tickets scanned has a distilled note yet — "
            "distillation (agent-job-worker, ADR-056 phase 5) has not run. Results are "
            "limited to matches against raw ticket SUBJECTS; full ticket "
            "descriptions become searchable once tickets are distilled into "
            "knowledge notes.</note>"
        ]
    return []


def _no_tickets_sentence(source_id: str) -> str:
    """Why an empty answer has no tickets to show — and why distillation is NOT the reason.

    A project whose graph holds no ticket has nothing for the distiller to work on, so
    naming distillation as the cause sends the reader to a worker with nothing to do and
    away from the ticket source that is actually absent (defect a8601490, measured
    2026-11-16: ``find_tickets_for`` answered a project with no ticket source with
    "distillation … has not run"). ONE sentence for both ticket tools, so the two answers
    cannot drift apart.
    """
    if source_id:
        return (
            f'No tickets from source_id="{xml_text(source_id)}" are in this project\'s graph, '
            "so no ticket subject can match: either no source for that tracker is bound, or "
            "it has not been synced, or the tracker holds no tickets. Distillation is not the "
            "reason — it only runs on tickets a synced source brings in (ADR-056)."
        )
    return (
        "This project has no tickets in the graph, so no ticket subject can match: no ticket "
        "source is bound and synced yet (Settings → Ticket Sources). Distillation is not the "
        "reason — it only runs on tickets a synced source brings in (ADR-056)."
    )


@mcp.tool()
async def list_tickets(
    project: str | None = None,
    source_id: str = "",
    limit: int = 50,
) -> str:
    """Call to list the external tickets (Redmine, GitHub issues, Jira) projected for a project — newest
    first. Returns each ticket's id, subject, status, tracker, distillation state, and URL.

    Tickets are pulled from the configured ticket source and projected as
    ``:Ticket`` graph nodes by the sync engine (ADR-056). ``distill_state`` tells
    you whether a ticket has been distilled into a knowledge note yet:
    "pending" (not distilled), "distilled" (a KnowledgeEntry exists), or "failed".
    Use find_tickets_for to search by topic, or get_ticket to read one in full.

        Response size: `limit` rows; ticket bodies are not rendered here, only titles and
        status (audit AF-107).

    Args:
        project: Project UUID or name. Omit to see available projects.
        source_id: Filter to one tracker by its provider name ("redmine", "github", "jira"). Empty = all.
        limit: Maximum tickets to return (1-1000, default 50).
    """
    project_id = await resolve_project(project)
    client = get_client()
    data = await client.list_tickets(
        project_id, source_id=source_id, limit=max(1, min(limit, 1000)),
    )
    tickets = data.get("tickets", [])

    if not tickets:
        scope = f' source_id="{xml_attr(source_id)}"' if source_id else ""
        return f'<tickets count="0"{scope}>{_no_tickets_sentence(source_id)}</tickets>'

    src_attr = f' source_id="{xml_attr(source_id)}"' if source_id else ""
    lines = [f'<tickets count="{len(tickets)}"{src_attr}>']
    for t in tickets:
        lines.append(
            f'  <ticket id="{xml_attr(str(t.get("external_id", "")))}" '
            f'tracker="{xml_attr(str(t.get("tracker") or ""))}" '
            f'status="{xml_attr(str(t.get("status") or ""))}" '
            f'distill="{xml_attr(str(t.get("distill_state") or ""))}" '
            f'source="{xml_attr(str(t.get("source_id") or ""))}">'
        )
        lines.append(f"    <subject>{xml_text(str(t.get('subject') or ''))}</subject>")
        if t.get("url"):
            lines.append(f"    <url>{xml_text(str(t.get('url')))}</url>")
        lines.append("  </ticket>")
    lines.append("</tickets>")
    return "\n".join(lines)


def _journal_window(journals: object, offset: int) -> list[str]:
    """The change history, NEWEST FIRST, as much of it as the budget holds — and a notice.

    Three decisions, each of which the unbounded version got wrong on a busy ticket:

    * **Newest first.** A ticket accumulates journals for years; the ones that answer "what is
      happening with this" are the last ones. Reading from the start delivers the oldest and
      stops there, which is the least useful half.
    * **Whole journals only.** `take_within_budget` never clips an item, so a note arrives
      entire or not at all — half a comment attributed to its author is worse than its absence.
    * **The notice comes BEFORE the entries.** A truncating client cuts the END, so a line
      saying "there is more" placed after the history is exactly the line that disappears. The
      knowledge body window records the same lesson.

    A history that fits arrives with no notice at all: an ordinary ticket must read exactly as
    it did before, or readers learn to skip a header that is usually noise.
    """
    if not isinstance(journals, list) or not journals:
        return []

    total = len(journals)
    # `offset` counts from the newest, because that is the end the window reads from. A reader
    # continuing a window thinks "the next ten older ones", not "characters 12 000 onwards".
    newest_first = list(reversed(journals))
    start = max(0, offset)
    if start >= total:
        return [
            f'  <journals count="{total}" from="{start}">This ticket has {total} journal(s); '
            f"there is nothing at offset {start}.</journals>",
        ]

    rest = newest_first[start:]
    taken, omitted = take_within_budget(
        rest, lambda j: len(str(j)), TICKET_HISTORY_BUDGET_CHARS,
    )
    shown = len(taken)
    more = omitted > 0
    head = (
        f'  <journals count="{total}" shown="{shown}" from="{start}" newest_first="true"'
        + (f' next_offset="{start + shown}"' if more else "")
        + ">"
    )
    lines = [head]
    if more:
        lines.append(
            f"    <window>Newest first: this call carries {shown} of {total} journal(s), "
            f"starting at {start}. {omitted} older one(s) follow — read them with "
            f"get_ticket(external_id=..., offset={start + shown}). The window exists because "
            "this ticket's history is larger than the client will accept whole, which would "
            "leave you holding a fragment that reads like the ticket.</window>",
        )
    for j in taken:
        if isinstance(j, dict):
            who = xml_text(str(j.get("author") or j.get("user") or ""))
            when = xml_text(str(j.get("created_on") or ""))
            notes = xml_text(str(j.get("notes") or j.get("note") or ""))
            changes = j.get("changes")
        else:
            who, when, notes, changes = "", "", xml_text(str(j)), None
        lines.append(f'    <journal author="{who}" at="{when}">')
        if notes:
            lines.append(f"      <notes>{notes}</notes>")
        if isinstance(changes, list):
            for change in changes:
                lines.append(f"      <change>{xml_text(str(change))}</change>")
        lines.append("    </journal>")
    lines.append("  </journals>")
    return lines


def _render_ticket_detail(ticket: dict[str, Any], offset: int = 0) -> list[str]:
    """Render one full ``:Ticket`` node as XML-ish lines for the LLM."""
    lines = [
        f'<ticket id="{xml_attr(str(ticket.get("external_id", "")))}" '
        f'tracker="{xml_attr(str(ticket.get("tracker") or ""))}" '
        f'status="{xml_attr(str(ticket.get("status") or ""))}" '
        # How the TRACKER classifies that status, beside how it reads. A status name is
        # chosen by whoever configured the tracker: «Проверка заказчиком» is 200 of 476
        # tickets on one production source and means neither open nor done to a reader.
        # Without this attribute an agent distilling the ticket guessed, and its guess is
        # indistinguishable from knowledge in everything it writes afterwards.
        + (
            f'closed="{"true" if ticket.get("status_is_closed") else "false"}" '
            if ticket.get("status_id")
            else ""
        )
        + f'priority="{xml_attr(str(ticket.get("priority") or ""))}" '
        f'distill="{xml_attr(str(ticket.get("distill_state") or ""))}" '
        f'source="{xml_attr(str(ticket.get("source_id") or ""))}">',
        f"  <subject>{xml_text(str(ticket.get('subject') or ''))}</subject>",
    ]
    for field in (
        "assignee",
        "author",
        "category",
        "created_on",
        "updated_on",
        "start_date",
        "due_date",
        "url",
    ):
        value = ticket.get(field)
        if value:
            lines.append(f"  <{field}>{xml_text(str(value))}</{field}>")
    for field in ("done_ratio", "estimated_hours", "spent_hours"):
        value = ticket.get(field)
        # Numeric metadata crosses the wire as a string; "0"/"0.0" means unset.
        if value and str(value) not in ("0", "0.0"):
            lines.append(f"  <{field}>{xml_text(str(value))}</{field}>")
    lines.append(f"  <description>{xml_text(str(ticket.get('description') or ''))}</description>")

    # Journals and attachments are carried on the read projection (the detail
    # endpoint parses the JSON node props into arrays). Relations / code links
    # are NOT on the node — they live on RELATES_TO / MENTIONS graph edges.
    journals = ticket.get("journals")
    lines.extend(_journal_window(journals, offset))
    attachments = ticket.get("attachments")
    if attachments:
        lines.append(f'  <attachments count="{len(attachments)}">')
        for a in attachments:
            if not isinstance(a, dict):
                continue
            name = xml_text(str(a.get("filename") or ""))
            size = xml_text(str(a.get("filesize") or "0"))
            url = xml_text(str(a.get("content_url") or ""))
            lines.append(f'    <attachment filename="{name}" filesize="{size}">{url}</attachment>')
        lines.append("  </attachments>")
    if not journals:
        lines.append(
            "  <note>This ticket has no change history (journals) on the read "
            "projection. Relations / code links live on RELATES_TO / MENTIONS "
            "graph edges, not this node — use find_tickets_for or the ticket URL.</note>"
        )
    lines.append("</ticket>")
    return lines


@mcp.tool()
async def get_ticket(
    external_id: str,
    project: str | None = None,
    offset: int = 0,
    repo: str | None = None,
) -> str:
    """Call to read ONE external ticket in full — its description, status, and metadata — when the list summary is not
    enough.

    Fetches the ``:Ticket`` projection node by its source id (a Redmine issue id, a
    GitHub issue number, a Jira issue key). Journals and relations are shown when available; otherwise the
    response says so and points to the ticket URL for the live thread.

        Response size: the subject, status and DESCRIPTION always arrive whole — they are
        what the ticket is. The change history is a window from the NEWEST end, because it
        grows for years: one production ticket carried 66 957 characters of journals, and
        the client's own cap decided what survived, silently. When a window is sent the
        answer says how many journals it holds, of how many, and the ``offset`` to continue.

    Args:
        external_id: The ticket id in the source system — a Redmine issue id or a GitHub issue number
            (e.g. "1234"), or a Jira issue key (e.g. "KC-12").
        project: Project UUID or name. Omit to see available projects.
        offset: How many of the NEWEST journals to skip. Omit for the newest; pass the
            ``next_offset`` the previous call printed to read further back.
        repo: Repository name or UUID when the reader's branch belongs to one repository.
    """
    project_id = await resolve_project(project)
    client = get_client()
    ticket = await client.get_ticket(
        project_id, external_id, line=await read_line(client, project_id, await resolve_repo(project_id, repo)),
    )

    if ticket.get("status") == "not_found":
        return (
            f'<ticket_error id="{xml_attr(str(external_id))}">'
            "Ticket not found in this project's projection. It may not exist, "
            "or the ticket source has not been synced yet. Use list_tickets to "
            "see what is available.</ticket_error>"
        )

    return "\n".join(_render_ticket_detail(ticket, offset))


def _is_primary_match(entry: dict[str, Any]) -> bool:
    """Keep the search join from replacing a primary note with an older duplicate."""
    number = _ticket_id_from_tags(entry.get("tags") or [])
    tickets = (entry.get("history") or {}).get("tickets") or []
    return not any(t.get("number") == number and t.get("secondary") for t in tickets)


@mcp.tool()
async def find_tickets_for(
    query: str,
    project: str | None = None,
    source_id: str = "",
    limit: int = 20,
) -> str:
    """Call to answer "in which ticket was X done?" — find tickets related to a code-area, feature, or topic.

    Searches three layers and returns their union, most relevant first:
      0. EVIDENCE — entities whose name/FQN the query resolves to, then the tickets
         actually linked to them by ``:MENTIONS`` (AF-69). These are not matches on
         words: the ticket's distilled note named that code and the pattern resolved.
         They rank above everything else and are marked ``match="code"``.
      1. Raw ``:Ticket`` nodes — text-matches the query against ticket subjects.
      2. Distilled knowledge — KnowledgeEntry notes tagged ``source=<source>``
         (written by the distillation agent) matched by title.

    A ticket found in more than one layer is merged and its match label lists each.
    When the answer is thin, the note beside it says WHICH emptiness it is: a project
    with no tickets at all, and so no ticket source bound and synced (distillation is
    not the reason), or tickets that have not been distilled yet — layers 0 and 2 are
    empty then, and full descriptions and code links exist only once they are.

        Response size: `limit` rows on each of the two sections, bodies excluded — the
        surface answers WHICH tickets, not what they say (audit AF-107).

    Args:
        query: What was done / the code area or feature (e.g. "rate limiting", "UserService").
        project: Project UUID or name. Omit to see available projects.
        source_id: Restrict to one tracker by its provider name ("redmine", "github", "jira"). Empty = all.
        limit: Maximum results to return (1-50, default 20).
    """
    project_id = await resolve_project(project)
    client = get_client()

    query = query.strip()
    if not query:
        return "<ticket_search_error>query must not be empty.</ticket_search_error>"
    query_tokens = set(_TOKEN_RE.findall(query.lower()))
    cap = max(1, min(limit, 50))

    # Layer 0 — evidence. Resolve the query to entities, then ask which tickets are
    # linked to them. Before the `:MENTIONS` edge existed this question had no answer
    # that was not word matching, which is why "in which ticket was X done" so often
    # returned tickets that merely said X in their subject.
    by_code, unread = await _tickets_by_code(client, project_id, query)

    # Layer 1 — raw tickets (subject is the field the list projection exposes).
    ticket_data = await client.list_tickets(
        project_id, source_id=source_id, limit=_SCAN_LIMIT,
    )
    tickets = ticket_data.get("tickets", [])

    # Layers 2 and 3 in ONE read, because the tag filter is ANY-of and the two layers are
    # two tag vocabularies over the same nodes:
    #
    #   source=<provider>  the distillation's note ABOUT a ticket           (layer 2)
    #   ticket_ref=<id>    work that NAMED a ticket — a merge request that   (layer 3, AF-160)
    #                      says "closes #123" produces an entry about the
    #                      CHANGE, so it carries neither tag above and
    #                      layer 2 could never see it
    #
    # The reference tags are bounded by the tickets already scanned, so this adds no cut the
    # response does not already declare through `scanned_tickets`.
    by_id = {str(t.get("external_id", "")): t for t in tickets}
    knowledge_data = await client.list_knowledge(
        project_id,
        tags=[*_source_tags(source_id), *ticket_ref_tags(by_id)],
        limit=_SCAN_LIMIT,
    )
    entries = knowledge_data.get("entries", [])

    # Merge on external ticket id so a ticket + its distilled note collapse into
    # one ranked result carrying both signals.
    results: dict[str, dict[str, Any]] = {}
    standalone_knowledge: list[dict[str, Any]] = []

    for t in tickets:
        subject = str(t.get("subject") or "")
        score = _relevance(query, query_tokens, subject)
        if score <= 0:
            continue
        ext_id = str(t.get("external_id", ""))
        results[ext_id] = {
            "external_id": ext_id,
            "subject": subject,
            "status": str(t.get("status") or ""),
            "tracker": str(t.get("tracker") or ""),
            "distill_state": str(t.get("distill_state") or ""),
            "url": str(t.get("url") or ""),
            "score": score,
            "has_ticket": True,
            "knowledge_fqn": "",
            "knowledge_title": "",
            "assembled_from_count": 0,
        }

    for e in filter(_is_primary_match, entries):
        title = str(e.get("title") or "")
        score = _relevance(query, query_tokens, title)
        if score <= 0:
            continue
        tags = e.get("tags") or []
        ext_id = _ticket_id_from_tags(tags)
        # Distilled matches weigh a little heavier — they represent curated,
        # code-linked knowledge, not just a subject line.
        score += 1
        if ext_id and ext_id in results:
            row = results[ext_id]
            row["score"] += score
            row["knowledge_fqn"] = str(e.get("fqn") or "")
            row["knowledge_title"] = title
            # AF-232: the badge is computed from the entry, so the entry's own count
            # has to survive the join into this row.
            row["assembled_from_count"] = e.get("assembled_from_count", 0)
        elif ext_id:
            results[ext_id] = {
                "external_id": ext_id,
                "subject": title,
                "status": "",
                "tracker": "",
                "distill_state": "distilled",
                "url": "",
                "score": score,
                "has_ticket": False,
                "knowledge_fqn": str(e.get("fqn") or ""),
                "knowledge_title": title,
                "assembled_from_count": e.get("assembled_from_count", 0),
            }
        elif referenced := ticket_refs_from_tags(tags):
            # Layer 3. Checked only when the entry claims no ticket of its OWN: an entry that
            # IS a ticket's note answers as that ticket, and an assembly of several notes
            # deliberately answers as none (`ticket_id_from_tags`) rather than guessing.
            for ref in referenced:
                ticket = by_id.get(ref)
                if ticket is None:
                    continue
                row = results.get(ref)
                if row is None:
                    row = {
                        "external_id": ref,
                        "subject": str(ticket.get("subject") or ""),
                        "status": str(ticket.get("status") or ""),
                        "tracker": str(ticket.get("tracker") or ""),
                        "distill_state": str(ticket.get("distill_state") or ""),
                        "url": str(ticket.get("url") or ""),
                        "score": 0,
                        "has_ticket": False,
                        "knowledge_fqn": "",
                        "knowledge_title": "",
                        "assembled_from_count": 0,
                    }
                    results[ref] = row
                row["score"] = int(row["score"]) + score
                row["work_fqn"] = str(e.get("fqn") or "")
                row["work_title"] = title
        else:
            standalone_knowledge.append({
                "fqn": str(e.get("fqn") or ""),
                "title": title,
                "assembled_from_count": e.get("assembled_from_count", 0),
                "score": score,
            })

    # Evidence outranks every lexical match, so it is added last and given a score no
    # word match can reach. `_EVIDENCE_SCORE` is not a tuned weight — it is the statement
    # that a proven link beats a coincidence of words, however many words coincided.
    for ext_id, areas in by_code.items():
        row = results.get(ext_id)
        if row is None:
            row = {
                "external_id": ext_id,
                "subject": areas["subject"],
                "status": areas["status"],
                "tracker": "",
                "distill_state": "distilled",
                "url": areas["url"],
                "score": 0,
                "has_ticket": False,
                "knowledge_fqn": "",
                "knowledge_title": "",
            }
            results[ext_id] = row
        row["score"] = int(row["score"]) + _EVIDENCE_SCORE + len(areas["fqns"])
        row["code_areas"] = areas["fqns"]

    ranked = sorted(results.values(), key=lambda r: r["score"], reverse=True)[:cap]
    standalone_knowledge.sort(key=lambda r: r["score"], reverse=True)

    lines = [
        f'<ticket_search query_matched="{len(ranked)}" '
        f'scanned_tickets="{len(tickets)}" distilled_notes="{len(entries)}">',
        *fmt_degraded({"degraded": unread}),
    ]
    # The note explains a thin answer — and the two emptinesses are not the same cause.
    lines.extend(_search_notes(tickets, entries, source_id))

    if not ranked and not standalone_knowledge and tickets:
        lines.append("  <no_matches>No tickets or notes matched the query.</no_matches>")
    for rank, r in enumerate(ranked, 1):
        layers = []
        if r.get("code_areas"):
            layers.append("code")
        if r["has_ticket"]:
            layers.append("ticket")
        if r["knowledge_fqn"]:
            layers.append("knowledge")
        if r.get("work_fqn"):
            layers.append("work")
        match = "+".join(layers) or "knowledge"
        lines.append(
            f'  <result rank="{rank}" ticket_id="{xml_attr(r["external_id"])}" '
            f'status="{xml_attr(r["status"])}" tracker="{xml_attr(r["tracker"])}" '
            f'distill="{xml_attr(r["distill_state"])}" match="{match}" '
            f'score="{r["score"]}">'
        )
        lines.append(f"    <subject>{xml_text(r['subject'])}</subject>")
        if r["url"]:
            lines.append(f"    <url>{xml_text(r['url'])}</url>")
        for area in list(r.get("code_areas") or [])[:5]:
            lines.append(f"    <code_area>{xml_text(clean_fqn(area))}</code_area>")
        if r["knowledge_fqn"]:
            lines.append(
                f'    <knowledge fqn="{xml_attr(r["knowledge_fqn"])}">'
                f"{xml_text(r['knowledge_title'])}{assembled_badge(r)}</knowledge>"
            )
        if r.get("work_fqn"):
            # Its own element, not a second `<knowledge>`: "a note ABOUT this ticket" and
            # "work that NAMED this ticket" are different claims, and a reader who cannot
            # tell them apart will cite the second as the first.
            lines.append(
                f'    <work_reference fqn="{xml_attr(str(r["work_fqn"]))}">'
                f"{xml_text(str(r['work_title']))}</work_reference>"
            )
        lines.append("  </result>")

    # Distilled notes with no resolvable ticket id (older or hand-written) still
    # get surfaced so the answer stays honest about what was found.
    for note in standalone_knowledge[:cap]:
        lines.append(
            f'  <knowledge_match fqn="{xml_attr(note["fqn"])}" score="{note["score"]}">'
            f"{xml_text(note['title'])}{assembled_badge(note)}</knowledge_match>"
        )
    lines.append("</ticket_search>")
    return "\n".join(lines)


#: Page budget for the advice answer. The sections that can grow without bound are the
#: code areas and the related tickets — a ticket touching 96 entities is real. Shared
#: rather than a constant per section so one huge section cannot claim the whole page
#: while the others go unrendered.
_ADVICE_SECTION_BUDGET = SEARCH_RESPONSE_BUDGET_CHARS // 3


def _advice_lines(advice: list[dict[str, Any]]) -> list[str]:
    """The computed recommendation, in the order rag-service ordered it.

    Rendered, never re-derived: the ticket screen renders the same list, and a signal
    computed once and worded twice is how two surfaces start disagreeing.
    """
    if not advice:
        return [
            '  <advice steps="0">Nothing to advise: this ticket has no resolved code, '
            "no bound rules and no precedent in the graph.</advice>",
        ]
    lines = [f'  <advice steps="{len(advice)}">']
    for step in advice:
        detail = str(step.get("detail") or "")
        lines.append(
            f'    <step severity="{xml_attr(str(step.get("severity") or "note"))}">'
            f"{xml_text(str(step.get('title') or ''))}"
            + (f": {xml_text(detail)}" if detail else "")
            + "</step>",
        )
    lines.append("  </advice>")
    return lines


@mcp.tool()
async def recommend_for_ticket(
    external_id: str,
    plan: str = "",
    project: str | None = None,
) -> str:
    """Call before picking up a ticket, or for "I want to test ticket XXX, here is my plan — advise me". Returns the
    code the ticket actually touched, the rules bound to it, what is already known to be wrong there, what changes
    alongside it, and which earlier tickets did something similar.

    Everything is derived from the graph — no LLM is called, and the answer is the same
    one the ticket screen shows. The code areas are RESOLVED entities, not the patterns
    the distillation agent wrote: a pattern naming a subsystem word or a file this
    project does not have produces no link, and when a ticket has no links the answer
    says which of the four causes it is and what to do about it.

    Args:
        external_id: The ticket id in the source system — a Redmine issue id or a GitHub issue number
            (e.g. "1234"), or a Jira issue key (e.g. "KC-12").
        plan: Your test/verification plan for the ticket (free text; optional). With one,
            the answer also lists which touched areas your plan does not name — a
            comparison, not a verdict on whether it should.
        project: Project UUID or name. Omit to see available projects.
    """
    project_id = await resolve_project(project)
    client = get_client()

    data = await client.get_ticket_advice(project_id, external_id, plan=plan)
    if data.get("status") == "not_found" or (
        data.get("ticket") is None and not data.get("degraded")
    ):
        return (
            f'<ticket_error id="{xml_attr(str(external_id))}">'
            "Ticket not found in this project's projection. Use list_tickets to "
            "see what is available.</ticket_error>"
        )

    ticket = data.get("ticket") or {}
    code = list(data.get("code") or [])
    conventions = list(data.get("conventions") or [])
    risks = list(data.get("risks") or [])
    related = list(data.get("related_tickets") or [])
    knowledge = list(data.get("knowledge") or [])
    emptiness = dict(data.get("emptiness") or {})
    plan_check = dict(data.get("plan_check") or {})

    lines = [
        f'<ticket_advice ticket_id="{xml_attr(str(external_id))}" '
        f'status="{xml_attr(str(ticket.get("status") or ""))}" '
        f'linked_code="{len(code)}">',
    ]
    # First, before any content: an incomplete answer must announce itself, because the
    # sentence this tool otherwise produces — "this ticket touches no code" — is one a
    # reader acts on by not looking.
    lines.extend(fmt_degraded(data))

    if ticket.get("subject"):
        lines.append(f"  <subject>{xml_text(str(ticket['subject']))}</subject>")
    if ticket.get("url"):
        lines.append(f"  <url>{xml_text(str(ticket['url']))}</url>")

    lines.extend(_advice_lines(list(data.get("advice") or [])))

    # --- code areas -------------------------------------------------------
    shown_code, code_omitted = take_within_budget(
        code,
        lambda item: len(str(item.get("fqn", ""))) + len(str(item.get("file_path", ""))) + 40,
        budget=_ADVICE_SECTION_BUDGET,
    )
    lines.append(
        f'  <code_areas count="{len(code)}" shown="{len(shown_code)}"'
        + (f' omitted="{code_omitted}" omitted_reason="response size budget"'
           if code_omitted else "")
        + (f' files_enriched="{data.get("files_enriched", 0)}"'
           f' files_total="{data.get("files_total", 0)}"' if code else "")
        + ">",
    )
    for item in shown_code:
        lines.append(
            f'    <entity kind="{xml_attr(str(item.get("kind") or ""))}" '
            f'fqn="{xml_attr(clean_fqn(str(item.get("fqn") or "")))}"'
            + (f' file="{xml_attr(str(item.get("file_path")))}"'
               if item.get("file_path") else "")
            + f' evidence="{xml_attr(str(item.get("source") or ""))}">'
            + xml_text(str(item.get("name") or ""))
            + "</entity>",
        )
    if not code:
        lines.append(
            f'    <none reason="{xml_attr(str(emptiness.get("reason") or "unknown"))}">'
            + xml_text(str(emptiness.get("what_to_do") or "No code links resolved."))
            + "</none>",
        )
        for pattern, matches in (emptiness.get("pattern_matches") or {}).items():
            lines.append(
                f'    <pattern matched_entities="{matches}">{xml_text(str(pattern))}'
                "</pattern>",
            )
    lines.append("  </code_areas>")

    # --- conventions ------------------------------------------------------
    # Ordered most-binding-first so a budget cut sheds the least binding rule, and cut by
    # COUNT rather than by characters: a convention's text may never be truncated (the
    # project's own must-rule), and one live rule here is 4 000 characters on its own.
    shown_conv, conv_omitted = take_within_budget(
        by_severity(conventions, lambda c: str(c.get("severity") or "")),
        lambda c: len(str(c.get("description", ""))) + len(str(c.get("name", ""))) + 60,
        budget=_ADVICE_SECTION_BUDGET,
    )
    lines.append(
        f'  <conventions count="{len(conventions)}" shown="{len(shown_conv)}"'
        + (f' omitted="{conv_omitted}" omitted_reason="response size budget"'
           if conv_omitted else "")
        + ">",
    )
    for conv in shown_conv:
        lines.append(
            f'    <convention severity="{xml_attr(str(conv.get("severity") or ""))}" '
            f'name="{xml_attr(str(conv.get("name") or ""))}">'
            f"{xml_text(str(conv.get('description') or ''))}</convention>",
        )
    lines.append("  </conventions>")

    # --- known problems ---------------------------------------------------
    shown_risks, risk_omitted = take_within_budget(
        risks,
        lambda r: len(str(r.get("description") or r.get("message") or "")) + 80,
        budget=_ADVICE_SECTION_BUDGET,
    )
    lines.append(
        f'  <risks count="{len(risks)}" shown="{len(shown_risks)}"'
        + (f' omitted="{risk_omitted}" omitted_reason="response size budget"'
           if risk_omitted else "")
        + ">",
    )
    for risk in shown_risks:
        label = str(risk.get("type") or risk.get("kind") or risk.get("source") or "")
        lines.append(
            f'    <risk severity="{xml_attr(str(risk.get("severity") or ""))}" '
            f'kind="{xml_attr(label)}" file="{xml_attr(str(risk.get("file_path") or ""))}">'
            f"{xml_text(str(risk.get('description') or risk.get('message') or ''))}</risk>",
        )
    lines.append("  </risks>")

    # --- precedent --------------------------------------------------------
    shown_related, related_omitted = take_within_budget(
        related,
        lambda item: len(str(item.get("subject", ""))) + 60,
        budget=_ADVICE_SECTION_BUDGET,
    )
    lines.append(
        f'  <related_tickets count="{len(related)}" shown="{len(shown_related)}"'
        + (f' omitted="{related_omitted}" omitted_reason="response size budget"'
           if related_omitted else "")
        + ">",
    )
    for other in shown_related:
        lines.append(
            f'    <ticket id="{xml_attr(str(other.get("external_id") or ""))}" '
            f'shared_areas="{other.get("shared", 0)}" '
            f'status="{xml_attr(str(other.get("status") or ""))}">'
            f"{xml_text(str(other.get('subject') or ''))}</ticket>",
        )
    lines.append("  </related_tickets>")

    if knowledge:
        shown_knowledge, knowledge_omitted = take_within_budget(
            knowledge,
            lambda entry: len(str(entry.get("title", ""))) + 60,
            budget=_ADVICE_SECTION_BUDGET,
        )
        lines.append(
            f'  <knowledge count="{len(knowledge)}" shown="{len(shown_knowledge)}"'
            + (f' omitted="{knowledge_omitted}" omitted_reason="response size budget"'
               if knowledge_omitted else "")
            + ">",
        )
        for entry in shown_knowledge:
            lines.append(
                f'    <entry fqn="{xml_attr(clean_fqn(str(entry.get("fqn") or "")))}">'
                f"{xml_text(str(entry.get('title') or ''))}{assembled_badge(entry)}</entry>",
            )
        lines.append("  </knowledge>")

    if plan_check.get("provided"):
        unmentioned = list(plan_check.get("unmentioned") or [])
        lines.append(
            f'  <plan_check mentioned="{len(plan_check.get("mentioned") or [])}" '
            f'unmentioned="{len(unmentioned)}">'
            + (xml_text(", ".join(unmentioned))
               if unmentioned
               else "Your plan names every area this ticket touched.")
            + "</plan_check>",
        )
    else:
        lines.append(
            '  <plan_check provided="false">Pass `plan` to have your intended steps '
            "compared against the areas this ticket touched.</plan_check>",
        )

    lines.append("</ticket_advice>")
    return "\n".join(lines)
