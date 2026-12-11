"""The ``run_ticket_distill`` Temporal activity (ADR-056, phase 5).

The SECOND service job on the host ``agent-job-worker`` (ADR-055), added with a
single new module and ZERO edits to any shared worker file (``main.py`` /
``registry.py`` / ``config.py``) — exactly the extension recipe from the handoff
note ``knowledge/note/981413ba6a1e4857b4b5c26d3db9da70``.

It MIRRORS ``run_document_ingest`` (``activities/ingest.py``): the orchestrator's
``TicketSourcePollSweepWorkflow`` dispatches it BY NAME onto the dedicated
``ai-council-agent-jobs`` queue; Temporal routes it here (the only worker
advertising it). It runs the headless ``claude -p`` runner over one binding's
freshly-synced tickets and DISTILLS each into the AI Council knowledge base,
returning one outcome per ticket. Never raises — a spawn/timeout failure comes
back as every ticket ``failed`` so the workflow leaves those tickets
``distill_status="pending"`` and a later sweep can retry.

Unlike the document ingest this job is self-contained (prompt + result schema +
activity in one module): tickets are NOT staged files — each ticket's text
(subject / description / journals) travels in the PROMPT, so the working dir is a
throwaway temp dir. The distill runs AS the binding owner (whose tracker credential
it is): the orchestrator mints a fresh owner-scoped Council session token in-stack
and hands it in, so every ``store_knowledge`` call is attributed to the owner and
passes the gateway's RBAC. The host worker holds no Council secret.
"""
from __future__ import annotations

import asyncio
import io
import json
import logging
import os
import shutil
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from dataclasses import dataclass, replace
from http import HTTPStatus
from typing import Any

from ai_council_shared.agent_job_contract import (
    TicketDistillInput,
    TicketDistillResult,
)
from ai_council_shared.knowledge_source_key import ticket_number_in_title
from temporalio import activity

from agent_job_worker import agent_runner
from agent_job_worker.agent_runner import SUBAGENT_TOOLS
from agent_job_worker.config import settings
from agent_job_worker.contract import require_contract
from agent_job_worker.mcp_access import write_mcp_config
from agent_job_worker.registry import register_host_activity

logger = logging.getLogger(__name__)


# The tools this job's agent may use: ``Read`` (for the odd path it may be
# pointed at) plus QUERY the existing knowledge base and CREATE/AUGMENT entries.
# Deliberately NARROWER than the document-ingest allowlist: NO merge/curate, and
# above all NO Bash/Write/Edit and NO delete_knowledge (destructive).
#
# What makes this list a RESTRICTION is the permission MODE, not the list. Under
# ``--permission-mode bypassPermissions`` — which this job used until 2026-09-08
# — a tool call is checked against nothing, so the allowlist was a statement of
# intent that 67 runs walked straight past (120 Bash calls, 20 Edit, 11 Write,
# none of them named here). `build_agent_argv` now runs the DEFAULT mode, where
# headless has nobody to prompt and anything outside this list is denied. The
# old claim, "invariant 3", is retracted in ADR-055/056.
TICKET_DISTILL_ALLOWED_TOOLS = ",".join([
    "Read",
    # Fetch a URL a ticket points at — restored 2026-09-09 by the tree owner's
    # decision, as ONE line in this job's list rather than by widening the mode.
    # Measured need: of 19 runs that escaped the old (inert) allowlist, exactly one
    # was a WebFetch of a forge commit page to check what the commit changed, which
    # is work this job is for. The limit worth knowing: a fetched URL is an OUTWARD
    # channel — whatever the agent puts in a query string leaves the host — and this
    # agent holds a bearer token. Nothing here prevents that; what does is that the
    # parent's calls are bound by `--allowedTools`, so the surface is these names
    # and no others.
    "WebFetch",
    # Subagents — restored 2026-09-09 by the tree owner's decision, declared here
    # rather than by widening the mode. Measured need: 2 of the 19 runs that
    # escaped the old (inert) allowlist spawned one to check the state of code in
    # parallel. BOTH spellings, because the CLI uses both.
    #
    # What a subagent of this job can and cannot do, measured (see DENIED_TOOLS):
    # it IS bound by this allowlist for MCP tools — so `delete_knowledge` and the
    # merge/curate surface stay withheld from it exactly as from the parent — and
    # it is NOT bound by it for built-ins, which is why every built-in whose
    # effect outlives the run is denied outright instead.
    *SUBAGENT_TOOLS,
    # Read each ticket IN FULL (the queue carries only id + subject) — the graph
    # node holds the whole ticket, so nothing is size-capped through Temporal.
    "mcp__ai-council__get_ticket",
    # Query what already exists before writing.
    "mcp__ai-council__list_knowledge",
    "mcp__ai-council__get_knowledge",
    "mcp__ai-council__brief_me_on",
    # Find the SPECIFIC code a ticket touches, so affected_patterns are precise
    # (a real module/DAG/class name) instead of a broad domain word that
    # substring-matches a whole subsystem. Read-only — no mutation.
    "mcp__ai-council__search_code",
    "mcp__ai-council__grep_code",
    # Search the TRACKER for tickets about a topic — granted 2026-09-15 by the tree owner's
    # decision, as one line here rather than by widening the mode. Measured need: ten runs in
    # one day were refused it, and their own impediment reports said why — a ticket with an
    # empty description and no journal can only be called undocumented after checking whether
    # another ticket describes the feature. Read-only; as an MCP tool it binds a subagent too.
    "mcp__ai-council__find_tickets_for",
    # Create / augment (upsert-by-title keeps a re-distilled ticket coherent).
    "mcp__ai-council__store_knowledge",
    "mcp__ai-council__batch_store_knowledge",
    "mcp__ai-council__update_knowledge",
    # Say so when it could not do one of the above properly and worked around it
    # (ADR-055, the ACTIVE half). The job is unattended, so this is the only
    # channel between the agent's reasoning and an operator: the runner can see
    # WHICH tool was refused and can never see why the agent wanted it or what it
    # built instead. Withholding this one tool would leave the workaround as the
    # only trace, which is exactly the incident that put the rest of this list
    # under a checking permission mode.
    "mcp__ai-council__report_impediment",
])

_SUMMARY_KEY = "results"

def _verdict_source(ticket: dict[str, Any]) -> str:
    """Who said where a ticket stands (ADR-112, ADR-173) — the tail of its ``STANDS:`` line.

    Three sources, three strengths: the installation's own mapping; the tracker's own word
    on how the ticket ended (GitHub's close reason — completed, not planned, duplicate);
    and the bare closed/open flag, which cannot tell done from rejected. A verdict of an
    unknown provenance reads as the weakest, so a new source degrades to caution.
    """
    decided_by = ticket.get("lifecycle_decided_by")
    if decided_by == "mapping":
        return "this project's own status mapping"
    if decided_by == "tracker_reason":
        return (
            "the tracker's own record of how the ticket was closed (completed, not "
            "planned, duplicate) — trust it over the discussion's tone"
        )
    return (
        "the tracker's closed/open flag only — it cannot tell DONE from REJECTED, nor see "
        "a ticket awaiting acceptance, so confirm from the discussion"
    )


def build_ticket_distill_prompt(
    project_id: str,
    provider: str,
    tickets: list[dict[str, Any]],
    staged_attachments: list[StagedAttachment] | None = None,
) -> str:
    """Build the agent prompt from lightweight ticket REFERENCES.

    ``tickets`` are ``{external_id, subject}`` dicts — a work queue, NOT the ticket
    body. The agent reads each ticket IN FULL itself via ``get_ticket`` (the graph
    node holds the whole ticket, untruncated), so no ticket body crosses the
    Temporal activity argument and nothing is size-capped. ``staged_attachments``
    maps a ticket id to the files already downloaded into ``attachments/<id>/`` (see
    ``_stage_ticket_attachments``); the agent Reads the relevant ones (images
    render, text/CSV/logs read as text).
    """
    staged_attachments = staged_attachments or []
    lines = [
        "You are distilling issue-tracker tickets into the AI Council knowledge "
        "base.",
        f"Project id: {project_id}",
        f"Ticketing provider: {provider}",
        "",
        "MINDSET — a ticket records something about this project, but NOT "
        "necessarily something that exists yet. It may describe work ALREADY DONE "
        "(a resolved/closed ticket) or only PLANNED / IN PROGRESS / PROPOSED (an "
        "open ticket) — or even something REJECTED. Judge which from the ticket's "
        "`status` and its discussion, and when it matters confirm with code-search "
        "whether the change is actually in the code yet. A future reader must never "
        "mistake a proposal for reality. Capture the long-term knowledge a future "
        "engineer would want: what was done OR is proposed, how to verify/test it, "
        "which areas of the code or product it affects, and any decision or gotcha "
        "the discussion settled. Ignore pure process noise ('thanks', assignment "
        "churn).",
        "",
        "You are a CURATOR, not a blind writer. Do NOT just append — keep the "
        "knowledge base coherent.",
        "",
        "The list at the end is only a WORK QUEUE (id + subject). For EACH ticket:",
        "  1. READ THE FULL TICKET: call mcp__ai-council__get_ticket with "
        f"external_id=<id> and project `{project_id}` — it returns the description, "
        "`status`, attachments, relations, and the COMPLETE change history "
        "(journals). Everything you distill comes from THIS, never from the queue "
        "line, which carries only the id and subject.",
        "  1b. USE its attachments: if this ticket has staged attachments (listed "
        "under 'Staged attachments' below), READ the ones relevant to understanding "
        "it — the Read tool renders images (a failing DAG grid, a diagram, an error "
        "screenshot) and reads text / CSV / log / JSON dumps. Factor what you find "
        "into the knowledge; an attachment is often the real content the ticket "
        "text omits, and if it reveals code, code-search it.",
        "  2. Check for an EXISTING entry for THIS ticket — ONE "
        "mcp__ai-council__list_knowledge filtered by `ticket_id=<id>`. If it "
        "returns a hit, read it with mcp__ai-council__get_knowledge and UPDATE it "
        "in place (a re-distill of the same ticket must not duplicate). Do NOT "
        "survey the whole base and do NOT call brief_me_on per ticket.",
        "  3. Extract the DURABLE knowledge, judging from `status` + the discussion "
        "whether it describes work DONE or only PROPOSED / in-progress. Leave out "
        "transient chatter; keep what stays true after the ticket is closed.",
        "  3b. A ticket that says almost nothing (empty description, no journal) is "
        "NOT evidence the feature is undocumented: before writing that, search the "
        "tracker for the topic with mcp__ai-council__find_tickets_for (project "
        f"`{project_id}`) — another ticket may carry the spec or the discussion.",
        "  4. Then choose the RIGHT action:",
        "       * CREATE (store_knowledge / batch_store_knowledge) when nothing "
        "covers this ticket's knowledge yet.",
        "       * AUGMENT / REWRITE (update_knowledge on its fqn) when an entry "
        "already covers it but is incomplete or outdated — improve it in place "
        "instead of adding a near-duplicate.",
        "       * Each ticket keeps its OWN entry — the ticket's record points at it, "
        "by design. When the store warns that ANOTHER ticket's entry is a likely "
        "duplicate (two tickets about one feature: a milestone and its tracking "
        "issue, a change and its revert), keep both, link each to the other with "
        "[[Ticket #<id>: <subject>]] in both bodies, and move on: merging entries "
        "is curation's decision, not this run's.",
        "  5. Use for every CREATE/UPDATE:",
        f"       project: {project_id}",
        "       type: note",
        "       a STABLE title `Ticket #<id>: <subject>` with THIS ticket's id — "
        "re-distilling the ticket then UPDATES its entry instead of duplicating "
        "it. The id in the title must match the `ticket_id` tag below; when they "
        "disagree the server rewrites the title from the tag and tells you it "
        "did, and this ticket is re-queued rather than recorded",
        f"       tags: include exactly `source={provider}` and `ticket_id=<id>`, "
        "plus `state=done` when the ticket is resolved/closed (the change exists) "
        "or `state=proposed` when it is open / in-progress / rejected (not realised "
        "yet)",
        "       content: LEAD with the state so the hook never delivers a plan as "
        "fact — begin with a line like `**Status:** Done (resolved)` or "
        "`**Status:** Proposed — NOT yet implemented (ticket open)`; then the "
        "distilled summary — what was done OR is proposed / how to test / affected "
        "areas / decisions. Write a proposal AS a proposal, never as existing fact; "
        "if code-search shows the described code is not there, say so explicitly.",
        "       affected_patterns: find the ACTUAL code the ticket touched — use "
        "mcp__ai-council__search_code / mcp__ai-council__grep_code (with "
        f"project `{project_id}`) to locate the specific modules / DAGs / classes "
        "/ files the ticket is about, then set affected_patterns to their PRECISE "
        "names or dotted paths (e.g. `raw_incremental_examplepay_payments`, NOT the "
        "bare word `examplepay`). Patterns are substring-matched against code FQNs, so "
        "a short domain word links the whole subsystem — verify each pattern hits "
        "only the code the ticket really changed. Prefer 2-5 precise patterns; omit "
        "if code-search finds nothing specific. There is no copy of this project's "
        "code on this machine: mcp__ai-council__search_code and "
        "mcp__ai-council__grep_code are your only view of it, and a local file "
        "search finds nothing but your own attachments.",
        "",
        "Count an entry in `entries_written` only when you actually created or "
        "updated one with store_knowledge. A ticket the base already covers "
        "accurately needs no write: report `entries_written: 0` with "
        "`status: \"distilled\"` for it. The number says what THIS run wrote, not "
        "what the base happens to hold, and a 1 for an entry you only read makes "
        "the journal report work nobody did. "
        "Report the fqn of the ticket's primary note as `knowledge_fqn` either way.",
        "",
        agent_runner.report_impediment_paragraph(
            project_id,
            "a tool is refused, a write fails, the project will not resolve, a "
            "ticket is unreadable",
        ),
        "",
        "Work queue (id + subject — fetch each in full with get_ticket):",
    ]
    for t in tickets:
        lines.append(
            f"  - external_id={t.get('external_id')}: {t.get('subject', '')}",
        )
        # Where the ticket STANDS, and WHO says so (ADR-112). The tracker reports only
        # `is_closed`, which reads a rejected ticket as done and one awaiting acceptance
        # as open — exactly the two cases where a distilled note describes work that does
        # not exist. When this installation has classified the status, the verdict is
        # theirs and is stated as such; otherwise the line says the tracker's bit is all
        # there is, so the agent weighs it rather than trusting it.
        lifecycle = str(t.get("lifecycle") or "")
        if lifecycle:
            lines.append(f"      STANDS: {lifecycle} — per {_verdict_source(t)}")
        # What THIS ticket's PREVIOUS distillation did to its code links (AF-146).
        # Appended only when there is something to correct: a ticket whose patterns
        # already resolved gets no line here, so its prompt is unchanged — the control
        # the audit item asks for lives in the ABSENCE of text, not in praise.
        if t.get("pattern_hint"):
            lines.append(f"      NOTE: {t['pattern_hint']}")
    # ALWAYS printed when this pass looked at attachments at all, and it names the ones it
    # could NOT stage as well as the ones it could. Listing only the survivors made a ticket
    # whose specification failed to download indistinguishable from a ticket with no
    # specification — and the answer a model writes in those two cases is the same answer,
    # with no way for anybody downstream to tell which one it is.
    if staged_attachments:
        lines.append("")
        lines.append(
            "Attachments (local files — Read the relevant ones; images render, "
            "text/CSV/logs/PDF read as text):",
        )
        for att in staged_attachments:
            if att.ok:
                lines.append(
                    f"  - attachments/{att.ticket_id}/{att.filename}  (ticket #{att.ticket_id})",
                )
            elif att.filename:
                lines.append(
                    f"  - NOT AVAILABLE: {att.filename} (ticket #{att.ticket_id}) — "
                    f"{att.reason}",
                )
            else:
                lines.append(
                    f"  - NOT AVAILABLE: the attachments of ticket #{att.ticket_id} — "
                    f"{att.reason}",
                )
        if any(not a.ok for a in staged_attachments):
            lines.append(
                "  Say so in the note when a ticket turns on something listed as NOT "
                "AVAILABLE: a distillation written without it must not read like one "
                "written with it.",
            )
    lines += [
        "",
        "When done, end your turn with ONE json object and nothing after it:",
        '{"results": [{"external_id": "<id>", "status": "distilled|failed", '
        '"title": "<the note title>", "entries_written": <int>, '
        '"knowledge_fqn": "<fqn or empty>", "error": "<empty unless failed>"}, '
        "...]}",
        "Include one entry per ticket listed above.",
    ]
    return "\n".join(lines)


def parse_ticket_distill_results(
    stdout: str, external_ids: list[str],
) -> list[TicketDistillResult]:
    """Map the agent's JSON summary to one result per requested ``external_id``.

    Ids the agent didn't report → ``failed`` (never silently dropped); a
    missing/garbled summary → every ticket ``failed``.

    Two further refusals are checked against the ids this activity ITSELF asked
    for, so the model has no say in them (AF-147) — see :func:`_reject_collisions`.
    """
    reported = agent_runner.find_summary(stdout, _SUMMARY_KEY) or []
    by_id: dict[str, dict[str, Any]] = {
        str(r.get("external_id")): r for r in reported if isinstance(r, dict)
    }
    out: list[TicketDistillResult] = []
    for eid in external_ids:
        r = by_id.get(eid)
        if r is None:
            out.append(
                TicketDistillResult(
                    external_id=eid, status="failed",
                    error="agent did not report this ticket",
                ),
            )
            continue
        status = str(r.get("status", "failed"))
        if status not in ("distilled", "failed"):
            status = "failed"
        out.append(
            TicketDistillResult(
                external_id=eid,
                status=status,
                title=str(r.get("title", "")),
                entries_written=int(r.get("entries_written", 0) or 0),
                error=str(r.get("error", "")),
                knowledge_fqn=str(r.get("knowledge_fqn", "")),
            ),
        )
    return _reject_collisions(out)


def _reject_collisions(results: list[TicketDistillResult]) -> list[TicketDistillResult]:
    """Fail the results that prove one ticket's note landed on another's (AF-147).

    Nothing here trusts the model. The activity requested a specific set of ticket
    ids, so two facts are checkable on its own terms:

    * **two tickets reporting the same entry.** ``upsert_by_title`` matches on the
      title, so a note titled with the wrong ticket number overwrites that ticket's
      note and the agent then reports its FQN for both. Live evidence: tickets 10599
      and 10622 share one entry and one body. BOTH sides fail — which of them
      legitimately owns the entry is exactly what cannot be told from here, and
      failing both makes both re-distil, which now lands in separate slots.
    * **a title naming somebody else's ticket.** Cheap, and it catches the mistake
      one hop earlier than the collision does — before a second ticket is even
      asked for.

    A failed ticket keeps ``distill_status="pending"`` (trigger-before-advance), so
    no watermark and no ``DISTILLED_FROM`` edge is written for it, and the next
    sweep retries.
    """
    shared: dict[str, list[str]] = {}
    for r in results:
        if r.status == "distilled" and r.knowledge_fqn:
            shared.setdefault(r.knowledge_fqn, []).append(r.external_id)

    out: list[TicketDistillResult] = []
    for r in results:
        others = [
            eid for eid in shared.get(r.knowledge_fqn, []) if eid != r.external_id
        ]
        if r.status == "distilled" and others:
            out.append(replace(
                r, status="failed",
                error=(
                    f"entry {r.knowledge_fqn} was reported for ticket(s) "
                    f"{', '.join(others)} as well — one note cannot be the "
                    f"distillation of two tickets; re-distilling both"
                ),
            ))
            continue
        named = ticket_number_in_title(r.title)
        if r.status == "distilled" and named and named != r.external_id:
            out.append(replace(
                r, status="failed",
                error=(
                    f"the note is titled for ticket #{named}, not #{r.external_id} — "
                    f"that title is #{named}'s upsert key and storing it overwrites "
                    f"that ticket's note"
                ),
            ))
            continue
        out.append(r)
    return out


def _run_session_id(kind: str) -> str:
    """A session name for THIS job run — see ``activities/ingest.py``."""
    try:
        return f"{kind}-{activity.info().workflow_run_id}"
    except Exception:  # noqa: BLE001 — never fail a run over a telemetry label
        return ""



# Attachment staging bounds — bounded count/size so a ticket with many/huge
# attachments can't blow the agent's context or the run's time budget. Archive /
# office / binary types the Read tool can't parse are skipped (staging them just
# wastes the download); everything else — images, text, CSV, logs, JSON, PDF — is
# staged so the agent can Read whichever it needs.
_UNREADABLE_EXTS = (
    ".zip", ".tar", ".gz", ".tgz", ".bz2", ".rar", ".7z",
    ".exe", ".dll", ".so", ".bin", ".iso",
    ".xlsx", ".xls", ".docx", ".doc", ".pptx", ".ppt",
)
_MAX_ATTACHMENTS_PER_TICKET = 8
_MAX_ATTACHMENT_BYTES = 5 * 1024 * 1024  # 5 MiB


@dataclass(frozen=True)
class StagedAttachment:
    """One attachment and what happened to it — ``reason`` empty when it is on disk.

    The outcome travels rather than the file list, and that is the whole point. Staging is
    best effort by design: an archive is skipped, an oversized file is skipped, a download
    that 500s is skipped. Until now the prompt listed only what SURVIVED, so a ticket whose
    only attachment was a Cyrillic-named PDF the gateway could not serve looked, to the
    model, like a ticket with no attachments — and the answer it wrote about that ticket read
    exactly like an answer written with the specification in hand.

    An attachment nobody can read is a fact about the ticket. Saying it is the difference
    between a model that knows it is working blind and one that does not.

    An entry with no ``filename`` stands for the whole ticket, whose read failed, and carries
    the status that read answered in ``ticket_status``. A field and not the reason's text,
    because one value of it decides whether the agent runs at all (``ticket_absent``).
    """

    ticket_id: str
    filename: str
    reason: str = ""
    ticket_status: int = 0

    @property
    def ok(self) -> bool:
        return not self.reason

    @property
    def ticket_absent(self) -> bool:
        """The project's graph does not hold this ticket: its read answered 404.

        The one staging answer that is also the AGENT's answer — `get_ticket` asks the same
        gateway route with the same token — so a ticket it marks gets no agent run. "No
        response" and a 5xx are not answers about the ticket and mark nothing. What it cannot
        tell apart: a gateway without this route would answer 404 for every ticket; the route
        has served the detail since ADR-056 phase 5, and the worker talks to its own install's.
        """
        return not self.filename and self.ticket_status == HTTPStatus.NOT_FOUND


def _http_get(url: str, token: str, timeout: float) -> tuple[int, bytes]:
    """Authorised GET (blocking — call via ``asyncio.to_thread``). Returns
    ``(status, body)``, or ``(0, b"")`` on a transport error. Reads at most
    ``_MAX_ATTACHMENT_BYTES`` + 1 so a huge body cannot exhaust memory. The URL is
    the fixed local gateway, not attacker input."""
    req = urllib.request.Request(  # noqa: S310 — fixed localhost gateway URL
        url, headers={"Authorization": f"Bearer {token}"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
            return resp.status, resp.read(_MAX_ATTACHMENT_BYTES + 1)
    except urllib.error.HTTPError as exc:
        return exc.code, b""
    except (urllib.error.URLError, OSError, ValueError) as exc:
        logger.warning("image staging: GET %s failed: %s", url, exc)
        return 0, b""


async def _stage_ticket_attachments(
    cwd: str, project_id: str, external_ids: list[str], token: str,
) -> list[StagedAttachment]:
    """Download each ticket's attachments into ``{cwd}/attachments/{id}/`` so the
    distill agent can Read whichever it needs — images render visually, text / CSV
    / logs / JSON / PDF read as text. Archive/office/binary types the Read tool
    can't parse are skipped, and count/size are bounded. Best-effort: a failed file
    (or a whole failed ticket) is never raised — it is REPORTED.

    Returns one :class:`StagedAttachment` per attachment this pass considered, whether or
    not it reached disk. It used to return only the survivors, and that made a ticket whose
    specification failed to download indistinguishable from a ticket with no specification:
    the prompt listed what was there, so what was missing left no trace the model could see.
    A `.zip` is unpacked (see :func:`_stage_zip`) rather than skipped — a specification
    arrives zipped more often than not.
    """
    base = settings.gateway_url.rstrip("/")
    staged: list[StagedAttachment] = []
    for eid in external_ids:
        status, body = await asyncio.to_thread(
            _http_get,
            f"{base}/api/v1/projects/{project_id}/tickets/{eid}",
            token,
            15.0,
        )
        if status != 200 or not body:
            # The ticket itself could not be read, so its attachments are not merely
            # unstaged — they are UNKNOWN. Saying "no attachments" here would be a claim
            # this pass cannot support.
            staged.append(StagedAttachment(
                eid, "", f"the ticket could not be read (HTTP {status or 'no response'})",
                ticket_status=status,
            ))
            continue
        try:
            attachments = json.loads(body).get("attachments") or []
        except (ValueError, AttributeError):
            staged.append(StagedAttachment(eid, "", "the ticket's JSON could not be parsed"))
            continue

        named = [
            a for a in attachments
            if isinstance(a, dict) and str(a.get("filename", ""))
        ]
        dest = os.path.join(cwd, "attachments", eid)
        for att in named[:_MAX_ATTACHMENTS_PER_TICKET]:
            staged.append(await _stage_one(dest, base, project_id, eid, att, token))
        for att in named[_MAX_ATTACHMENTS_PER_TICKET:]:
            staged.append(StagedAttachment(
                eid, str(att.get("filename", "")),
                f"beyond the first {_MAX_ATTACHMENTS_PER_TICKET} attachments of this ticket",
            ))

    kept = sum(1 for a in staged if a.ok)
    if staged:
        logger.info(
            "run_ticket_distill: %d attachment(s) staged, %d not — %s",
            kept, len(staged) - kept,
            "; ".join(_staging_failure(a) for a in staged if not a.ok) or "none",
        )
    return staged


def _staging_failure(attachment: StagedAttachment) -> str:
    """One failure for the log: a file by its name, a whole ticket by its number alone."""
    if attachment.filename:
        return f"{attachment.filename} (#{attachment.ticket_id}): {attachment.reason}"
    return f"#{attachment.ticket_id}: {attachment.reason}"


#: What a zip may unpack to. Every bound exists because the archive comes from a ticket in
#: somebody else's tracker, and an archive is the one attachment whose SIZE ON DISK says
#: nothing about its size unpacked.
_ZIP_MAX_MEMBERS = 20
_ZIP_MAX_TOTAL_BYTES = 10 * 1024 * 1024
_ZIP_MAX_MEMBER_BYTES = 2 * 1024 * 1024
#: Extensions worth unpacking: what the agent's Read can actually parse. A zip of binaries is
#: not made readable by unpacking it, and unpacking one costs the bounds above for nothing.
_ZIP_READABLE_EXTS = (
    ".txt", ".md", ".csv", ".tsv", ".log", ".json", ".yml", ".yaml", ".xml",
    ".pdf", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".sql", ".py", ".js", ".ts",
)


async def _stage_zip(
    dest: str, base: str, project_id: str, eid: str, filename: str, token: str,
) -> StagedAttachment:
    """Unpack the READABLE members of a zip, bounded, and say what came out.

    A specification arrives zipped more often than not, and skipping the archive threw away
    the one thing the ticket was about. Unpacking is therefore worth doing — and every bound
    below exists because the archive is a file somebody else chose:

    * **members and total size**, against a zip bomb: a few hundred kilobytes of archive can
      unpack to gigabytes, and the check must be on the DECLARED size before writing, not on
      what lands on disk afterwards;
    * **per-member size**, so one enormous member cannot spend the whole allowance;
    * **the destination is re-derived from the basename**, never from the member's own path.
      `../../etc/cron.d/x` is a legal zip member name, and `os.path.join` with it walks out of
      the directory it was given.

    Never raises: a corrupt archive is one more attachment that could not be read, which is a
    fact about the ticket and now travels as one.
    """
    url = (
        f"{base}/api/v1/projects/{project_id}/tickets/{eid}"
        f"/attachments/{urllib.parse.quote(filename)}"
    )
    st, data = await asyncio.to_thread(_http_get, url, token, 30.0)
    if st != 200 or not data:
        return StagedAttachment(
            eid, filename, f"the download failed (HTTP {st or 'no response'})",
        )
    if len(data) > _MAX_ATTACHMENT_BYTES:
        return StagedAttachment(
            eid, filename,
            f"larger than the {_MAX_ATTACHMENT_BYTES // (1024 * 1024)} MiB limit",
        )

    out = os.path.join(dest, os.path.basename(filename).removesuffix(".zip"))
    try:
        written, skipped = await asyncio.to_thread(_extract_zip, data, out)
    except (zipfile.BadZipFile, OSError, ValueError) as exc:
        return StagedAttachment(eid, filename, f"the archive could not be opened ({exc})")

    if not written:
        return StagedAttachment(
            eid, filename,
            "the archive holds nothing the agent can read"
            + (f" ({skipped})" if skipped else ""),
        )
    listed = ", ".join(written)
    return StagedAttachment(
        eid, f"{os.path.basename(out)}/ ({listed})",
    )


def _extract_zip(data: bytes, out: str) -> tuple[list[str], str]:
    """Write the readable members of ``data`` under ``out``. Blocking; call in a thread."""
    written: list[str] = []
    dropped: list[str] = []
    budget = _ZIP_MAX_TOTAL_BYTES
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        for info in zf.infolist()[:_ZIP_MAX_MEMBERS]:
            # The member's name is used ONLY to make a flat basename. Joining the member's
            # own path is how `../../etc/…` escapes; there is no path here to escape with.
            safe = os.path.basename(info.filename)
            if info.is_dir() or not safe:
                continue
            if not safe.lower().endswith(_ZIP_READABLE_EXTS):
                dropped.append(safe)
                continue
            # The DECLARED size, checked before anything is written: a bomb is small on disk
            # and enormous unpacked, so a check after the write is a check after the damage.
            if info.file_size > _ZIP_MAX_MEMBER_BYTES or info.file_size > budget:
                dropped.append(safe)
                continue
            body = zf.read(info)[:_ZIP_MAX_MEMBER_BYTES]
            budget -= len(body)
            os.makedirs(out, exist_ok=True)
            with open(os.path.join(out, safe), "wb") as fh:
                fh.write(body)
            written.append(safe)
    return written, ", ".join(dropped[:5])


async def _stage_one(
    dest: str, base: str, project_id: str, eid: str, att: dict[str, Any], token: str,
) -> StagedAttachment:
    """Download one attachment, or say why not. Never raises."""
    filename = str(att.get("filename", ""))
    if filename.lower().endswith(".zip"):
        return await _stage_zip(dest, base, project_id, eid, filename, token)
    if filename.lower().endswith(_UNREADABLE_EXTS):
        return StagedAttachment(
            eid, filename,
            "an archive or office format the agent's Read cannot parse — ask a human for "
            "its contents if the ticket turns on it",
        )
    # basename strips any path components — no traversal out of ``dest``.
    safe = os.path.basename(filename)
    if not safe:
        return StagedAttachment(eid, filename, "its name is not a usable file name")

    url = (
        f"{base}/api/v1/projects/{project_id}/tickets/{eid}"
        f"/attachments/{urllib.parse.quote(filename)}"
    )
    st, data = await asyncio.to_thread(_http_get, url, token, 30.0)
    if st != 200:
        return StagedAttachment(eid, filename, f"the download failed (HTTP {st or 'no response'})")
    if not data:
        return StagedAttachment(eid, filename, "the download returned an empty body")
    if len(data) > _MAX_ATTACHMENT_BYTES:
        return StagedAttachment(
            eid, filename, f"larger than the {_MAX_ATTACHMENT_BYTES // (1024 * 1024)} MiB limit",
        )

    os.makedirs(dest, exist_ok=True)
    with open(os.path.join(dest, safe), "wb") as fh:
        fh.write(data)
    return StagedAttachment(eid, safe)


#: Why a ticket got no agent run. It names who answered and what happens next, because a person
#: reads it in the binding's journal: the sweep writes a pending ticket's node from the tracker
#: before it hands that ticket to distillation again.
_NOT_IN_THE_GRAPH = (
    "the ticket is not in this project's graph (the gateway answered 404 for it), so the agent "
    "was not run for it; the next sweep writes its node from the tracker before distilling it again"
)


def _in_order(job: TicketDistillInput, results: list[TicketDistillResult]) -> list[TicketDistillResult]:
    """The results in the order the job asked for the tickets."""
    position = {str(t.get("external_id", "")): i for i, t in enumerate(job.tickets)}
    return sorted(results, key=lambda r: position.get(r.external_id, len(position)))


@register_host_activity
@activity.defn(name="run_ticket_distill")
async def run_ticket_distill(job: TicketDistillInput) -> list[TicketDistillResult]:
    """Distill one binding's freshly-synced tickets into the knowledge base.

    ``tickets`` are lightweight REFERENCES (``external_id`` + ``subject``) — the
    agent reads each ticket in full itself via ``get_ticket``. Attachments are
    staged locally (see ``_stage_ticket_attachments``) so the agent can Read them.
    ``mcp_token`` is the owner-scoped session token minted in-stack by the
    orchestrator; the worker renders the agent's MCP config from it. An empty token
    (misconfigured/deactivated owner upstream) fails every ticket closed rather
    than spawning an agent whose ``store_knowledge`` calls would all 401.
    """
    require_contract(job.contract_version, activity="run_ticket_distill")
    project_id = job.project_id
    source_id = job.source_id
    provider = job.provider
    mcp_token = job.mcp_token
    tickets = job.tickets

    external_ids = [
        str(t.get("external_id", "")) for t in tickets if t.get("external_id")
    ]
    if not external_ids:
        return []
    if not mcp_token:
        logger.error(
            "run_ticket_distill: empty distill token (source=%s)", source_id,
        )
        return [
            TicketDistillResult(
                external_id=eid, status="failed",
                error="no distill token minted (owner unresolved or secret unset)",
            )
            for eid in external_ids
        ]

    cwd = tempfile.mkdtemp(prefix="ticket-distill-")
    # Stage each ticket's attachments as local files so the agent can Read whichever
    # it needs — screenshots/diagrams and CSV/log/text dumps often carry the real
    # content the ticket text doesn't. Best-effort: a failed download never blocks
    # the distill.
    staged_attachments = await _stage_ticket_attachments(
        cwd, project_id, external_ids, mcp_token,
    )
    # A ticket the project's graph does not hold is answered here, without the agent: its
    # `get_ticket` would ask the same route with the same token and get the same 404. Handed
    # on, it cost a run and came back failed, or as a note written from the subject line and
    # reported `distilled` — which nothing ever distils again (2026-09-30/10-01, 807 tickets).
    absent = {a.ticket_id for a in staged_attachments if a.ticket_absent}
    withheld = [
        TicketDistillResult(external_id=eid, status="failed", error=_NOT_IN_THE_GRAPH)
        for eid in external_ids if eid in absent
    ]
    if withheld:
        logger.info(
            "run_ticket_distill: %d ticket(s) are not in the graph of project %s (the gateway "
            "answered 404) and are not handed to the agent: %s",
            len(withheld), project_id, ", ".join(f"#{r.external_id}" for r in withheld),
        )
    external_ids = [eid for eid in external_ids if eid not in absent]
    if not external_ids:
        shutil.rmtree(cwd, ignore_errors=True)
        return withheld
    tickets = [t for t in tickets if str(t.get("external_id", "")) not in absent]
    prompt = build_ticket_distill_prompt(
        project_id, provider, tickets,
        staged_attachments=[a for a in staged_attachments if a.ticket_id not in absent],
    )
    mcp_config_path = write_mcp_config(
        mcp_token, prefix="ticket-distill-mcp-", session_id=_run_session_id("ticket-distill"),
    )
    logger.info(
        "run_ticket_distill: source=%s provider=%s tickets=%d cwd=%s",
        source_id, provider, len(external_ids), cwd,
    )
    def _validate(stdout: str) -> tuple[list[TicketDistillResult] | None, str | None]:
        """The parser IS the validator, so a malformed envelope cannot travel further.

        A problem is raised ONLY when the summary is wholly missing or garbled — the case that
        costs every ticket in the batch at once. A summary that merely omits some of the
        requested ids is left to `parse_ticket_distill_results`, which marks those `failed`;
        they are re-armed by the next sweep, so a correction would buy ~15 minutes at the price
        of another agent run. How often each happens is not measured yet; the journal's
        `corrected` column is what will say.
        """
        if agent_runner.find_summary(stdout, _SUMMARY_KEY) is None:
            return None, "the run finished without a usable JSON summary of what it did"
        return parse_ticket_distill_results(stdout, external_ids), None

    try:
        refused: list[str] = []
        outcome = await agent_runner.run_agent(
            claude_binary=settings.claude_binary,
            # The project's choice, named by the sweep (KC-2.18); a sweep older than the setting
            # names none, and this host's own model answers as it always did.
            model=job.model or settings.claude_model,
            mcp_config_path=mcp_config_path,
            allowed_tools=TICKET_DISTILL_ALLOWED_TOOLS,
            cwd=cwd,
            prompt=prompt,
            timeout_seconds=settings.ingest_timeout_seconds,
            validate=_validate,
            # NEVER a plain re-run: this agent holds knowledge-WRITE tools, so a second full
            # pass would distil the same tickets into the base twice. The correction is a
            # no-tools restatement of the summary over the transcript of work already done.
            correct=agent_runner.restate_summary(_SUMMARY_KEY),
            # Collected across attempts so the journal can say what the agent
            # wanted and did not get — see `agent_runner.run_agent`.
            refusals_out=refused,
        )
        if outcome.problem:
            return _in_order(job, [*withheld, *(
                TicketDistillResult(
                    external_id=eid, status="failed", error=outcome.problem,
                    corrected=outcome.corrected, attempts=outcome.attempts,
                    refused_tools=list(refused),
                )
                for eid in external_ids
            )])
        results: list[TicketDistillResult] = outcome.value
        # The correction is a property of the RUN, so every row it produced carries it.
        for r in results:
            r.corrected = outcome.corrected
            r.attempts = outcome.attempts
            r.refused_tools = list(refused)
        if outcome.corrected:
            logger.info(
                "run_ticket_distill: the summary was restated after a rejected first pass",
            )
        return _in_order(job, [*withheld, *results])
    finally:
        # The config file holds a bearer token — remove it as soon as the run
        # ends; and drop the throwaway working dir.
        try:
            os.unlink(mcp_config_path)
        except OSError:
            logger.warning(
                "run_ticket_distill: could not remove %s", mcp_config_path,
            )
        shutil.rmtree(cwd, ignore_errors=True)


__all__ = [
    "TICKET_DISTILL_ALLOWED_TOOLS",
    "TicketDistillResult",
    "build_ticket_distill_prompt",
    "parse_ticket_distill_results",
    "run_ticket_distill",
]
