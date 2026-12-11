"""Advice for a ticket, derived from the graph — no LLM (AF-70).

``recommend_for_ticket`` has always been a tool with a promise in its name that it did
not keep: it assembled a context block and closed with ``<advice status="deferred">``,
pointing at an LLM step that was never wired. The block it assembled was also the wrong
thing — the "linked code areas" it printed were the raw ``affected_patterns`` STRINGS the
distillation agent wrote, so a ticket whose patterns resolved to nothing still showed a
confident list of areas. On the reference installation that is most of them.

There is nothing to defer. The recommendation an analyst actually needs before picking up
a ticket is not prose: it is *which code this ticket touched, which of the project's rules
bind that code, what is already known to be wrong there, what changes alongside it, and
who did something similar before* — all of which the graph knows and none of which needs
a model to say. So this handler computes it, deterministically, and the caller renders it.

## Shape

One entry point, :meth:`TicketAdviceHandler.advise`. Its sections:

* **code** — the ticket's ``:MENTIONS`` links (AF-69), i.e. resolved entities, not patterns.
* **emptiness** — when there are none, WHICH of the four causes it is. Distillation never
  ran; the note named no code; the patterns were topic words the precision guard dropped;
  the patterns matched nothing in this project. They need four different fixes, and until
  now all four printed the same empty list.
* **conventions / risks / knowledge / co_change** — per touched file, through
  graph-service's existing ``GetContextForPath``. Deliberately that RPC and not a private
  Cypher of our own: the file→context question already has an owner, and a second copy of
  it would drift.
* **related_tickets** — the reverse direction of the same ``MENTIONS`` relation.
* **plan_check** — when the caller supplies a plan, which touched areas it does not
  mention. A comparison, not a judgement.
* **advice** — the sections above, ordered into steps by severity. This is computed here
  rather than in the renderer so that the MCP tool and the ticket screen say the same
  thing; a signal computed in one place and worded in two is how they drift.

## Failure is declared, never rendered as absence

Every read returns :class:`Fetched`, and the markers are collected by ``gather_sections``
in the same call that awaits them. A ticket whose graph lookups failed must not come back
looking like a ticket that touches no code — that inversion is the whole reason AM-1.6.b
exists, and it is worse here than in a brief, because "this ticket touches nothing" is a
sentence someone acts on by not looking.

The gate that enforces this for the ``enforcement`` handlers derives its roster from that
module, so it does not see this one. Its sibling — ``test_ticket_advice_declares_its_failure.py``
— derives the same roster from this module. Two files rather than one shared gate because
they are being edited by different work in parallel; the discipline is identical.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from ai_council_proto.ai_council.graph.v1 import (
    ConventionsForPathRequest,
    GraphServiceStub,
    ResolveTicketsRequest,
    TicketCodeLinksRequest,
)
from ai_council_shared.degradation import Fetched, degraded_marker, gather_sections
from ai_council_shared.grpc_client import close_channel_safely, create_stub

from rag_service.config import settings

logger = logging.getLogger(__name__)

#: How many distinct files get their per-file context fetched.
#:
#: A COST guard, not a relevance threshold — the difference matters, because this
#: programme has repeatedly found a threshold chosen by judgement to be a defect. Nothing
#: here decides that the thirteenth file is irrelevant; it decides that thirteen
#: round-trips per ticket is where a read stops being interactive. Which files make the
#: cut is decided by the evidence (how much of the ticket's code lives in each), and the
#: count that did not is reported, so a reader is never shown a trimmed answer that looks
#: whole.
MAX_ENRICHED_FILES = 12

#: Severities, most binding first — the order the advice steps come back in.
_SEVERITY_ORDER = {"must": 0, "should": 1, "note": 2}

#: Problem severities, worst first.
_RISK_ORDER = {"critical": 0, "high": 1, "medium": 2, "low": 3}



def _decode(payload: str) -> dict[str, Any]:
    """A ``DomainJsonResponse`` payload, tolerating a shape that is not an object.

    A malformed payload yields an empty mapping rather than raising: the caller wraps
    this in a ``Fetched``, and turning a decode failure into an exception there would
    report an outage that did not happen.
    """
    try:
        decoded = json.loads(payload or "{}")
    except (TypeError, ValueError):
        logger.warning("Malformed JSON payload from graph-service")
        return {}
    return decoded if isinstance(decoded, dict) else {}


class TicketAdviceHandler:
    """Everything worth knowing before picking up a ticket, computed from the graph."""

    async def advise(
        self, project_id: str, external_id: str, plan: str = "",
    ) -> dict[str, Any]:
        """Assemble the advice for one ticket.

        Two phases rather than one ``gather_sections``: the second phase asks about the
        files the first phase found, so it cannot be issued in parallel with it. Within
        each phase everything is concurrent and every marker is collected by the same
        call that awaits the sections.
        """
        graph, graph_channel = create_stub(GraphServiceStub, settings.graph_service_host)
        try:
            first, degraded = await gather_sections(
                ticket=self._fetch_ticket(graph, project_id, external_id),
                links=self._fetch_links(graph, project_id, external_id),
            )
            ticket = first["ticket"].entries
            if ticket is None:
                return self._not_found(external_id, degraded)

            links = first["links"].entries
            code: list[dict[str, Any]] = list(links.get("code") or [])
            diagnosis: dict[str, Any] = dict(links.get("diagnosis") or {})

            files, files_total = _files_by_weight(code)
            second, more_degraded = await gather_sections(
                contexts=self._fetch_path_contexts(graph, project_id, files),
                related=self._fetch_related_tickets(
                    graph, project_id, [item["fqn"] for item in code], external_id,
                ),
            )
            degraded = degraded + more_degraded

            contexts = second["contexts"].entries
            related = second["related"].entries
            merged = _merge_contexts(contexts)
            emptiness = _emptiness(external_id, code, diagnosis, ticket)
            plan_check = _plan_check(plan, code)

            result: dict[str, Any] = {
                "ticket": ticket,
                "code": code,
                "files_enriched": len(files),
                "files_total": files_total,
                "emptiness": emptiness,
                "conventions": merged["conventions"],
                "risks": merged["risks"],
                "knowledge": merged["knowledge"],
                "co_change": merged["co_change"],
                "related_tickets": related,
                "plan_check": plan_check,
            }
            result["advice"] = _advice_steps(result)
            if degraded:
                result["degraded"] = degraded
            return result
        finally:
            await close_channel_safely(graph_channel)

    # -- reads ---------------------------------------------------------------

    async def _fetch_ticket(
        self, graph: GraphServiceStub, project_id: str, external_id: str,
    ) -> Fetched[dict[str, Any] | None]:
        """The ticket node itself, or ``None`` when this project has no such ticket.

        ``None`` and a marker are different answers and are never merged: "no such
        ticket" is something the caller tells the user to fix, and "I could not look"
        is something the caller must not present as an answer at all.
        """
        try:
            resp = await graph.resolve_tickets(ResolveTicketsRequest(
                project_id=project_id, external_ids=[external_id],
            ))
            rows = json.loads(resp.json_payload or "{}").get("tickets", [])
            if not rows:
                return Fetched.ok(None)
            row = rows[0]
            return Fetched.ok({
                "external_id": external_id,
                "fqn": str(row.get("fqn") or ""),
                "subject": str(row.get("subject") or ""),
                "status": str(row.get("status") or ""),
                "url": str(row.get("url") or ""),
                "tracker": str(row.get("tracker") or ""),
                "distill_state": str(row.get("distill_state") or ""),
            })
        except Exception as exc:
            logger.warning("Failed to read ticket %s", external_id, exc_info=True)
            return Fetched(entries=None, degraded=degraded_marker("ticket", external_id, exc))

    async def _fetch_links(
        self, graph: GraphServiceStub, project_id: str, external_id: str,
    ) -> Fetched[dict[str, Any]]:
        """The ticket's ``:MENTIONS`` links, with the diagnosis of an empty answer.

        ``diagnose=True`` is worth its regex scan exactly here: this is the surface where
        a person asks what a ticket touches, so it is the one place that must be able to
        say why the answer is nothing.
        """
        try:
            resp = await graph.get_ticket_code_links(TicketCodeLinksRequest(
                project_id=project_id, external_ids=[external_id], diagnose=True,
            ))
            return Fetched.ok(_decode(resp.json_payload))
        except Exception as exc:
            logger.warning("Failed to read ticket links for %s", external_id, exc_info=True)
            return Fetched(entries={}, degraded=degraded_marker("ticket_links", external_id, exc))

    async def _fetch_path_contexts(
        self, graph: GraphServiceStub, project_id: str, files: list[str],
    ) -> Fetched[list[dict[str, Any]]]:
        """Conventions, problems, knowledge and co-change for each touched file.

        Through ``GetContextForPath`` — graph-service already owns "what is known about
        this file", and asking it is what keeps this handler from growing a private copy
        of that Cypher.
        """
        if not files:
            return Fetched.ok([])
        try:
            out: list[dict[str, Any]] = []
            for path in files:
                resp = await graph.get_context_for_path(ConventionsForPathRequest(
                    project_id=project_id, file_path=path,
                ))
                out.append({"file_path": path, **_decode(resp.json_payload)})
            return Fetched.ok(out)
        except Exception as exc:
            logger.warning("Failed to read file context for a ticket", exc_info=True)
            return Fetched.failed("file_context", ", ".join(files[:3]), exc)

    async def _fetch_related_tickets(
        self,
        graph: GraphServiceStub,
        project_id: str,
        entity_fqns: list[str],
        external_id: str,
    ) -> Fetched[list[dict[str, Any]]]:
        """Other tickets that touched the same code — the reverse direction of MENTIONS.

        The relation is the same one, asked from the other end, which is why it is the
        same RPC. Before the edge existed this question had no answer that was not word
        matching.
        """
        if not entity_fqns:
            return Fetched.ok([])
        try:
            resp = await graph.get_ticket_code_links(TicketCodeLinksRequest(
                project_id=project_id, entity_fqns=entity_fqns,
            ))
            payload = _decode(resp.json_payload)
            seen: dict[str, dict[str, Any]] = {}
            for row in payload.get("tickets") or []:
                other = str(row.get("external_id") or "")
                if not other or other == external_id:
                    continue
                entry = seen.setdefault(other, {
                    "external_id": other,
                    "subject": row.get("subject") or "",
                    "status": row.get("status") or "",
                    "url": row.get("url") or "",
                    "shared": 0,
                })
                entry["shared"] = int(entry["shared"]) + 1
            # Most overlap first: a ticket sharing eight of this one's areas is a
            # stronger precedent than one sharing a single file.
            return Fetched.ok(sorted(
                seen.values(), key=lambda item: (-int(item["shared"]), item["external_id"]),
            ))
        except Exception as exc:
            logger.warning("Failed to read related tickets", exc_info=True)
            return Fetched.failed("related_tickets", external_id, exc)

    # -- shaping -------------------------------------------------------------

    @staticmethod
    def _not_found(external_id: str, degraded: list[dict[str, str]]) -> dict[str, Any]:
        """A ticket this project does not have — or a lookup that failed saying so.

        The two are separated by the marker, and the wording follows it: an absent ticket
        is a fact about the project, an unread one is a fact about this moment.
        """
        result: dict[str, Any] = {
            "ticket": None,
            "external_id": external_id,
            "code": [],
            "conventions": [],
            "risks": [],
            "knowledge": [],
            "co_change": [],
            "related_tickets": [],
            "advice": [],
            "emptiness": {"reason": "ticket_not_found"},
        }
        if degraded:
            result["degraded"] = degraded
            result["emptiness"] = {"reason": "unread"}
        return result


def _files_by_weight(code: list[dict[str, Any]]) -> tuple[list[str], int]:
    """The files to enrich, chosen by how much of the ticket's code lives in each.

    Not "the first twelve": a stable order that reflects the evidence means the cut
    drops the least of the ticket, and it means two reads of the same ticket enrich the
    same files. Entities with no file path (packages, groups) contribute nothing here and
    still appear under ``code``.
    """
    weights: dict[str, int] = {}
    for item in code:
        path = str(item.get("file_path") or "")
        if path:
            weights[path] = weights.get(path, 0) + 1
    ordered = sorted(weights, key=lambda path: (-weights[path], path))
    return ordered[:MAX_ENRICHED_FILES], len(ordered)


def _merge_contexts(contexts: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Fold the per-file contexts into one set each, deduplicated and ordered.

    Deduplicated because a convention bound to four of the ticket's files is one rule,
    not four; ordered by severity because a page that has to be cut should lose the
    least binding thing on it.
    """
    conventions: dict[str, dict[str, Any]] = {}
    risks: list[dict[str, Any]] = []
    knowledge: dict[str, dict[str, Any]] = {}
    co_change: dict[str, dict[str, Any]] = {}

    for ctx in contexts:
        path = str(ctx.get("file_path") or "")
        for conv in ctx.get("conventions") or []:
            key = str(conv.get("fqn") or conv.get("name") or "")
            if not key:
                continue
            entry = conventions.setdefault(key, {**conv, "files": []})
            if path and path not in entry["files"]:
                entry["files"].append(path)
        for kind in ("smells", "findings"):
            for problem in ctx.get(kind) or []:
                risks.append({**problem, "file_path": path, "origin": kind})
        for entry in ctx.get("knowledge") or []:
            key = str(entry.get("fqn") or "")
            if key:
                knowledge.setdefault(key, entry)
        for entry in ctx.get("co_change") or []:
            key = str(entry.get("file_path") or entry.get("fqn") or "")
            if key and key not in {c.get("file_path") for c in contexts}:
                co_change.setdefault(key, entry)

    return {
        "conventions": sorted(
            conventions.values(),
            key=lambda c: (
                _SEVERITY_ORDER.get(str(c.get("severity") or "note"), 9),
                str(c.get("name") or ""),
            ),
        ),
        "risks": sorted(
            risks,
            key=lambda r: (
                _RISK_ORDER.get(str(r.get("severity") or "medium").lower(), 9),
                str(r.get("file_path") or ""),
            ),
        ),
        "knowledge": list(knowledge.values()),
        "co_change": list(co_change.values()),
    }


def _emptiness(
    external_id: str,
    code: list[dict[str, Any]],
    diagnosis: dict[str, Any],
    ticket: dict[str, Any],
) -> dict[str, Any]:
    """Why this ticket links to the code it links to — or to none.

    The diagnosis comes from graph-service, which ran the same pattern counter the link
    guard runs; this only adds the sentence a person can act on. The sentences are
    different because the fixes are: re-run distillation, accept that the ticket is not
    about code, tighten the patterns, or check that the ticket source is bound to a
    project that actually holds this code.
    """
    detail = dict(diagnosis.get(external_id) or {})
    reason = str(detail.get("reason") or ("linked" if code else "unknown"))
    advice_by_reason = {
        "linked": "",
        "not_distilled": (
            "No distilled note exists for this ticket yet, so nothing has read it for "
            "code references. Distillation runs on the ticket sweep."
        ),
        "no_patterns": (
            "The distilled note named no code. Often correct — not every ticket is "
            "about code — but re-distilling after the ticket gains detail may change it."
        ),
        "topic_word": (
            "The note named subsystem words rather than code: each matched more "
            "entities than a reference can, so none became a link. The note needs the "
            "actual module, class or file names."
        ),
        "no_match": (
            "Nothing the note named exists in this project's graph. The usual cause is "
            "a ticket source bound to a project whose repositories hold different code "
            "— check the binding before re-running distillation."
        ),
        "unknown": "",
    }
    return {
        "reason": reason,
        "what_to_do": advice_by_reason.get(reason, ""),
        "patterns": list(detail.get("patterns") or []),
        "pattern_matches": dict(detail.get("pattern_matches") or {}),
        "distill_state": ticket.get("distill_state", ""),
    }


def _plan_check(plan: str, code: list[dict[str, Any]]) -> dict[str, Any]:
    """Which of the ticket's code areas the caller's plan does not mention.

    A comparison and nothing more. It cannot know whether an area SHOULD be in the plan,
    so it never says "you missed this" — it says which areas the ticket touched and the
    plan does not name, and lets the reader decide. With no plan there is nothing to
    compare and the section says so rather than reporting a perfect score.
    """
    text = plan.strip().lower()
    if not text:
        return {"provided": False, "unmentioned": [], "mentioned": []}

    mentioned: list[str] = []
    unmentioned: list[str] = []
    for name in sorted({
        str(item.get("name") or "") for item in code if str(item.get("name") or "")
    }):
        (mentioned if name.lower() in text else unmentioned).append(name)
    return {"provided": True, "mentioned": mentioned, "unmentioned": unmentioned}


def _advice_steps(result: dict[str, Any]) -> list[dict[str, str]]:
    """The sections above, turned into ordered steps.

    Every step is derived from something already in the answer, so a step can never
    claim more than the evidence beside it — and the order is the order of obligation:
    rules that must be obeyed, then what is already broken there, then what tends to
    move with it, then precedent, then the plan comparison.
    """
    steps: list[dict[str, str]] = []

    musts = [
        c for c in result["conventions"]
        if str(c.get("severity") or "").lower() == "must"
    ]
    if musts:
        steps.append({
            "severity": "must",
            "title": f"Obey {len(musts)} must-rule(s) bound to the code this ticket touched",
            "detail": ", ".join(str(c.get("name") or "") for c in musts),
        })

    serious = [
        r for r in result["risks"]
        if str(r.get("severity") or "").lower() in {"critical", "high"}
    ]
    if serious:
        steps.append({
            "severity": "should",
            "title": f"{len(serious)} known problem(s) already reported in these files",
            "detail": ", ".join(
                f"{r.get('file_path', '')}: {r.get('type') or r.get('kind') or ''}"
                for r in serious[:5]
            ),
        })

    if result["co_change"]:
        steps.append({
            "severity": "should",
            "title": (
                f"{len(result['co_change'])} file(s) historically change together with "
                "these — check whether they need the same edit"
            ),
            "detail": ", ".join(
                str(c.get("file_path") or c.get("fqn") or "")
                for c in result["co_change"][:5]
            ),
        })

    related = result["related_tickets"]
    if related:
        steps.append({
            "severity": "note",
            "title": f"{len(related)} earlier ticket(s) touched the same code",
            "detail": ", ".join(
                f"#{t['external_id']} ({t['shared']} shared area(s))" for t in related[:5]
            ),
        })

    plan_check = result["plan_check"]
    if plan_check.get("provided") and plan_check.get("unmentioned"):
        steps.append({
            "severity": "note",
            "title": (
                f"{len(plan_check['unmentioned'])} area(s) this ticket touched are not "
                "named in your plan"
            ),
            "detail": ", ".join(plan_check["unmentioned"][:8]),
        })

    if not result["code"]:
        what = str(result["emptiness"].get("what_to_do") or "")
        steps.append({
            "severity": "must" if what else "note",
            "title": "This ticket has no resolved link to code",
            "detail": what or "Cause could not be determined.",
        })

    return steps
