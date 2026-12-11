"""MCP tools for storing, updating, deleting and listing project knowledge."""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass
from typing import Any, cast

import httpx
from ai_council_shared.embedding_model import (
    EmbeddingModel,
    model_for,
    model_named,
)
from ai_council_shared.subject_terms import title_is_judgeable
from ai_council_shared.text_script import script_of

# The one reading of a list argument; the stored-data repairs parse call markup with it too.
from ai_council_shared.tool_arguments import FILTER_NOT_APPLIED
from ai_council_shared.tool_arguments import to_list as _to_list
from ai_council_shared.vector_collections import KNOWLEDGE_COLLECTION

from mcp_server.caller_paths import OutsidePath, outside_lines, place_caller_paths
from mcp_server.client import (
    current_task_id,
    get_client,
    project_named_by_an_address,
    resolve_project,
    resolve_repo,
)
from mcp_server.enforcement import gateway_refusal_detail
from mcp_server.gateway_client import AsyncHTTPClient
from mcp_server.knowledge_body import (
    WHOLE_BODY,
    AlreadyApplied,
    Ambiguous,
    BodyRead,
    NotFound,
    Replaced,
    compose_replacement,
    find_in_body,
    resolve_offset,
)
from mcp_server.knowledge_origin import KNOWLEDGE_ORIGIN
from mcp_server.read_versions import (
    READ_VERSIONS,
    Guard,
    checked_attr,
    choose_guard,
    guard_for_a_store_by_title,
    remember_write,
    seen_from_entry,
    stale_read_report,
)
from mcp_server.server import mcp
from mcp_server.tools.branch_anchors import (
    AnchorResolution,
    measured_line,
    measured_writer_line,
    read_line,
)
from mcp_server.tools.branch_placement import _move_entry, line_for_edit
from mcp_server.tools.duplicate_check import (
    WrittenEntry,
    check_neighbours,
    render_neighbours,
    similarity_query_text,
)
from mcp_server.tools.formatters import (
    assembled_badge,
    clean_fqn,
    fmt_assembled,
    fmt_bound_anchors,
    fmt_contradictions,
    fmt_dead_anchors,
    fmt_degraded,
    fmt_history,
    fmt_review,
    fmt_uncommitted,
    history_badge,
    review_badge,
    uncommitted_badge,
)
from mcp_server.tools.held_choice import asked_move
from mcp_server.tools.knowledge_store import (
    remember_a_stored_entry,
    store_refusal,
    title_guarded,
)
from mcp_server.tools.line_marks import fmt_held, fmt_line_unmeasured, unmeasured_badge
from mcp_server.tools.origin_line import place_new_entry
from mcp_server.tools.revision_marks import conflict_badge, fmt_revision_conflict, fmt_revision_text
from mcp_server.tools.script_hint import out_of_script_count, out_of_script_hint
from mcp_server.tools.tag_hint import tag_filter_hints, tags_unmatched
from mcp_server.tools.unmeasured_write import derived_line, placement_fields, receipt_lines
from mcp_server.tools.upsert_notices import upsert_notices
from mcp_server.tools.write_receipt_attrs import (
    retired_on_your_branch_attr,
    retired_sentence,
    revision_attr,
    written_hash_attr,
)
from mcp_server.writer_line import WriterLine
from mcp_server.xml_text import from_xml, xml_attr, xml_text

logger = logging.getLogger(__name__)


def _schema_refusal(errors: list[object]) -> str:
    """The gateway's request-schema refusal (FastAPI's 422 list), one line per refused field.

    Field, rule, and — for a length cap — how long the sent value was, so the caller knows how
    much to cut. The value itself is NOT repeated: it is the caller's own text, and echoing a
    500-character title back buried the one sentence that mattered (2026-10-21, 36 refused
    `update_knowledge` calls in 30 days, each an amended title over the 500-character cap).
    """
    lines = ["The request was refused before anything was written:"]
    for error in errors:
        if not isinstance(error, dict):
            lines.append(f"- {error}")
            continue
        field = ".".join(str(part) for part in error.get("loc") or () if part != "body") or "request"
        rule = str(error.get("msg") or error.get("type") or "invalid value")
        sent = error.get("input")
        raw_context = error.get("ctx")
        context = raw_context if isinstance(raw_context, dict) else {}
        size = (
            f" (sent {len(sent)} characters)"
            if isinstance(sent, str) and ("max_length" in context or "min_length" in context)
            else ""
        )
        lines.append(f"- {field}: {rule}{size}")
    lines.append("Nothing was written. Fix the field and send the call again.")
    return "\n".join(lines)


def _rejection_report(exc: httpx.HTTPStatusError) -> str | None:
    """Render a rejection from api-gateway as something the model can act on.

    Without this the tool raises ``httpx.HTTPStatusError`` and the model is handed
    ``Client error '400 Bad Request' for url '…'`` — the diagram's actual error,
    with its line and its fix, dies one hop short of the only reader who can use
    it. Returns ``None`` for anything that is a real fault rather than a verdict.
    """
    if exc.response.status_code not in (400, 409, 422):
        return None
    try:
        detail = exc.response.json().get("detail", "")
    except ValueError:
        detail = exc.response.text
    if isinstance(detail, list):
        message = _schema_refusal(detail)
    elif isinstance(detail, dict):
        message = detail.get("message", str(detail))
    else:
        message = str(detail)
    if exc.response.status_code == 409:
        # The gateway's one table names the status (`detail.error`): `aborted` — the entry changed
        # between this caller's read and the write (a stale compare-and-set, AF-82, or an entry
        # found and gone by the write); `already_exists` — a number or name another entry holds
        # (KC-2.13); `failed_precondition` — the entry's state refuses the call (deleted, not a
        # draft). Only the first is cured by reading again.
        kind = str(detail.get("error") or "") if isinstance(detail, dict) else ""
        if kind == "aborted":
            # Not a fault and not a malformed request — an instruction: read the entry again and
            # compose over what is there now. Rendered as a plain error it would invite a retry of
            # the SAME stale body.
            return (
                f'<knowledge_conflict kind="changed_since_read">\n{xml_text(str(message))}\n'
                f"Nothing was written. Re-read the entry, redo your edit on top of the "
                f"current body, and send it again.\n</knowledge_conflict>"
            )
        # Any other conflict carries its own remedy in the sentence — re-reading this entry would
        # not resolve it.
        return (
            f'<knowledge_conflict kind="{xml_text(kind or "conflict")}">\n{xml_text(str(message))}\n'
            f"Nothing was written.\n</knowledge_conflict>"
        )
    return f"<knowledge_error>\n{xml_text(str(message))}\n</knowledge_error>"


def _repair_notice(result: dict[str, Any]) -> list[str]:
    """Report what the server had to fix, so the next write does not need fixing.

    A silent auto-repair would leave the author writing the same broken mermaid
    forever — the point is to close the loop without a rejection round-trip.
    """
    fixes = result.get("fixes") or []
    state = result.get("validation_state", "")

    lines: list[str] = []
    if fixes:
        lines.append(f'  <auto_repaired count="{len(fixes)}">')
        lines.append("    The body was repaired before storing. Write it this way next time:")
        lines.extend(
            f"    - {xml_text(str(fix.get('message', fix.get('rule', ''))))}" for fix in fixes
        )
        lines.append("  </auto_repaired>")
    if state == "unvalidated":
        lines.append(
            "  <validation_warning>The diagram validator was unreachable, so the body "
            "was stored WITHOUT being checked. It may not render.</validation_warning>",
        )
    return lines

@dataclass
class PreparedEntry:
    """One knowledge entry, ready to send, plus what the sender has to report about it.

    The single place a create request is BUILT. There are two tools that write knowledge —
    one entry and many — and until AF-158 the many-entry one was a degraded copy: no branch
    anchors, so an agent working on a branch published its whole batch to everyone; no cited
    files; no duplicate check. Two doors into one store with different rules is not a
    feature set, it is a defect waiting to be found by whoever used the second door.
    """

    data: dict[str, object]
    patterns: list[str]
    resolution: AnchorResolution
    #: Files the author cited that are not this project's. They link nothing, and the report says so.
    cited_outside: tuple[OutsidePath, ...] = ()
    #: The repository the caller named, if any — the second half of the writer's line (BR-1.1).
    repo_id: str = ""

    @property
    def line(self) -> WriterLine:
        """The line the write goes out from: the same measurement that placed the anchors."""
        return self.resolution.writer_line(self.repo_id)


async def _prepare_entry(
    client: AsyncHTTPClient,
    project_id: str,
    *,
    type: str,  # noqa: A002 — mirrors the tool argument the caller typed
    title: str,
    content: str,
    format: str,  # noqa: A002 — same
    tags: str | list[str] | None,
    affected_patterns: str | list[str] | None,
    cited_files: str | list[str] | None,
    repo_id: str,
) -> PreparedEntry:
    """Build the create request every writing tool sends.

    Every step here used to exist only on the single-entry path.

    ``content`` arrives as it is to be STORED. A tool whose body the model typed decodes it with
    ``from_xml`` before calling (AF-229, below); ``store_knowledge_files`` does not, because its body
    is assembled from files on disk, and a file that says ``&lt;`` must keep saying it.
    """
    # AF-229. This server escapes these values on the way OUT (mcp_server.xml_text), and the
    # agent's normal loop is read → edit → store, so what comes back has been through the
    # renderer. Decoding one layer here is what makes that loop an identity instead of a
    # ratchet that added `&lt;` to the stored title on every pass. Before pattern inference
    # on purpose: a pattern derived from escaped prose is a pattern that matches nothing.
    title = from_xml(title)
    # None and [] are DIFFERENT answers and must stay different all the way to the domain:
    # `_to_list` maps both to [], which is why an author asking for no anchors used to get a
    # guess. Mirrors the `cited_files` rule below.
    patterns = (
        None
        if affected_patterns is None
        else [from_xml(p) for p in _to_list(affected_patterns)]
    )
    # No inference here. `create_knowledge` in graph-service guesses anchors when the author
    # gave none, and it does so for EVERY caller — REST and the UI included, which is the
    # half that had neither a guess nor a warning. Guessing here as well would leave the
    # domain seeing a non-empty list, so its `patterns_inferred` flag would report False for
    # a guess that did happen, and this tool would be the only surface able to say otherwise.
    # Same rule as the branch report below: what the SERVER confirmed, not what this side did.

    data: dict[str, object] = {
        "type": type,
        "title": title,
        "content": content,
        "format": format,
        "tags": [from_xml(t) for t in _to_list(tags)],
        # Omitted entirely when the caller said nothing, so the gateway's own default (None)
        # decides — sending an explicit [] here would ask for "no anchors" on their behalf.
        **({} if patterns is None else {"affected_patterns": patterns}),
        # Idempotent re-store: update/restore an existing (title, type) entry
        # rather than creating a duplicate (see docstring).
        "upsert_by_title": True,
    }

    # AM-10.1 provenance. Sent only when the caller named files: an empty list here would
    # record "this entry cites nothing", which is a DIFFERENT claim from "nobody said yet"
    # (`provenance_recorded`) and would stop the backfill from ever filling it. The
    # `knowledge-provenance` hook fills the silent case in from session activity.
    cited = await place_caller_paths(client, project_id, _to_list(cited_files))
    if cited.asked:
        data["cited_files"] = list(cited.asked)

    # The branch is MEASURED, never asked for (AF-345). `resolve_anchors` reads the caller
    # from the request itself, so the session it asks about is the one the caller's hooks
    # report under — never telemetry's `-resumed-N` rename of it.
    resolution = await place_new_entry(client, project_id, repo_id)
    data.update(placement_fields(resolution))  # HK-D25: never refused; marked, and held if it proves tied to code
    if resolution.anchors:
        # Stamp the stand this was written in. Until the work is committed the
        # entry is readable only from here — including by its own author, who
        # would otherwise be unable to read back what they just wrote.
        data["anchors"] = [{**a, "task_id": current_task_id()} for a in resolution.anchors]

    # The tri-state ends HERE. Downstream, `patterns` answers one question — "which anchors
    # did the AUTHOR name" — and for both `None` (say nothing, let the write guess) and `[]`
    # (bind to nothing) the answer is the same empty list. The distinction lives in `data`,
    # which carries the key only when the caller supplied one, and it is the WIRE that has to
    # keep it: what the write actually anchored comes back in the result, not from here.
    return PreparedEntry(data, patterns or [], resolution, cited.outside, repo_id)


def _as_list(val: object) -> list[object]:
    """A list from a response field, whatever an older server sent instead.

    Kept separate from :func:`_to_list`: that one parses what a CALLER typed
    (JSON string, comma-separated, list) and is allowed to raise on malformed
    JSON. This one reads what a server returned, where the honest failure mode
    is "this deployment predates the field" — and a missing field must degrade
    to "nothing to say", never to an exception on the write path.
    """
    return val if isinstance(val, list) else []


@mcp.tool()
async def store_knowledge(
    title: str,
    content: str,
    project: str,
    type: str = "note",
    format: str = "markdown",
    tags: str | list[str] | None = None,
    affected_patterns: str | list[str] | None = None,
    repo: str = "",
    cited_files: str | list[str] | None = None,
) -> str:
    """Call after completing significant work — a decision made, a bug root-caused, a feature shipped — so future
    sessions
    inherit it. Stores a typed entry linked to code entities via affected_patterns.

    Knowledge entries are linked to code entities and delivered automatically
    when working with related code in future sessions.

    Entries with the same title+type are automatically updated (upsert), not duplicated.
    After storing, existing entries of the same type are shown — review them to avoid
    creating semantically similar entries with different titles.

    For explicit partial updates (changing individual fields of an existing entry),
    use update_knowledge instead.

    Args:
        title: Entry title (e.g. "Convention System Architecture")
        content: Full content — markdown text, mermaid diagram, etc.
        project: Project name or UUID
        type: "decision" (ADR), "diagram" (mermaid/plantuml), "note" (documentation), "changelog"
        format: "markdown", "mermaid", or "plantuml"
        tags: Tags — list, JSON string, or comma-separated. E.g. ["arch", "hooks"] or "arch, hooks"
        affected_patterns: Substring patterns matched against entity FQNs — list, JSON string,
            or comma-separated. Each pattern is treated as a substring by default, so all of
            these work and bind to the same entities:
              - "BookRepository"                          (class name)
              - "services.foo.bar"                        (dotted Python path / module)
              - "services/foo/bar.py"                     (file path)
              - "**/repository.py"                        (glob, ** matches any path)
              - "*Service*"                               (glob, * matches a single segment)
              - ".*Repository.*"                          (explicit regex)
              - "^services/foo/.*$"                       (anchored regex — power-user opt-out
                                                           of substring wrapping)
            Entries will appear in context when reading linked files. If linked_count comes
            back as 0, the response includes a <pattern_warning> with hints.
        repo: Repository id, when the project has several and the branch should
            bind to exactly one of them. Omitted, a branch name binds to every
            repository that has one by that name — which is what a task branch
            spanning several repositories needs.
        cited_files: The files this claim actually rests on, repo-relative
            (`services/graph-service/.../provenance.py`, not an absolute path).
            Each becomes a TOUCHED link, so the entry reaches whoever later reads
            or edits that file.
            Omit it and the files this session read and edited since its previous
            write are recorded instead, as files the work TOUCHED — they reach
            TOUCHED links but are never taken as what the entry is about, so they
            give it no "written over uncommitted work" mark. Pass cited_files when
            the claim rests on particular files. A path the project does not hold
            links to nothing.
    """
    project_id = await resolve_project(project)
    repo_id = await resolve_repo(project_id, repo)
    client = get_client()

    prepared = await _prepare_entry(
        client, project_id,
        type=type, title=title, content=from_xml(content), format=format,
        tags=tags, affected_patterns=affected_patterns, cited_files=cited_files,
        repo_id=repo_id,
    )
    # HK-7.31: a title match is an EDIT, and this road carries the same compare-and-set as
    # `update_knowledge` — against the version this session read of (type, title). None means the
    # session read nothing under that title, and the write goes out unguarded as it always did. The
    # confirmation is the same one the refusal names: read the entry again (get_knowledge remembers
    # that read), then repeat — the tool has no hash argument of its own because the ratchet refuses
    # to let its signature grow, and this road needs none.
    guard = guard_for_a_store_by_title(
        project_id, str(prepared.data.get("type") or type),
        str(prepared.data.get("title") or title), caller_hash="",
    )
    return (await _store_prepared(client, project_id, prepared, entry_type=type, guard=guard))[1]


async def _store_prepared(
    client: AsyncHTTPClient, project_id: str, prepared: PreparedEntry, *, entry_type: str,
    guard: Guard | None = None,
) -> tuple[dict[str, Any] | None, str]:
    """Write a prepared entry and report it: ``(the server's answer, the report)``.

    The answer is ``None`` when the gateway refused and nothing was written; the report then says why.
    An unmeasured branch is not a refusal (HK-D25). The one write path of the single-entry tools.
    """
    data = prepared.data if guard is None else {**prepared.data, "expected_content_hash": guard.expected}
    try:
        result = await client.create_knowledge(project_id, data, line=prepared.line)
    except httpx.HTTPStatusError as exc:
        report = await store_refusal(client, project_id, guard, exc, _rejection_report)
        if report is None:
            raise
        return None, report
    if guard is not None:
        remember_a_stored_entry(project_id, guard, data, result)
    return result, _with_citations_outside(prepared, await _render_stored(
        client, project_id, result,
        # What was STORED, not what was typed: `_prepare_entry` decodes one layer of
        # this server's own XML escaping (AF-229), so echoing the argument would report
        # `&lt;repo&gt;` back at an author whose entry now reads `<repo>` — the report
        # would be describing a value that no longer exists anywhere.
        title=str(data.get("title", "")),
        content=str(data.get("content", "")),
        entry_type=entry_type,
        patterns=prepared.patterns, resolution=prepared.resolution,
        tags=cast("list[str]", data.get("tags") or []),
    ))


def _with_citations_outside(prepared: PreparedEntry, report: str) -> str:
    """The write report, and which cited files it did not link: dropped in silence, a citation of a
    foreign file reads as a citation that landed."""
    return "\n".join((report, *outside_lines(prepared.cited_outside)))


def _link_error_notice(result: dict[str, Any]) -> list[str]:
    """Said when the entry's links could not be replaced (ADR-193, graph-service `link_error`).

    The replacement is one statement, so a failed one changed nothing: the count printed beside
    this is the links the entry KEPT, and the patterns sent in this call are not applied yet.
    Without the line that count reads as those patterns' answer. Empty when the links were written.
    """
    error = str(result.get("link_error") or "")
    if not error:
        return []
    return [
        f"  WARNING: linking this entry to code FAILED ({xml_text(error)}). It keeps the links "
        "it had — the count above — and the patterns sent now are not applied yet: the rebind "
        "after the next analysis applies them, or send this write again to retry now.",
    ]


async def _render_stored(
    client: AsyncHTTPClient,
    project_id: str,
    result: dict[str, Any],
    *,
    title: str,
    content: str,
    entry_type: str,
    patterns: list[str] | None,
    resolution: AnchorResolution,
    tags: list[str] | None = None,
) -> str:
    """The write report both writing tools print.

    Extracted with `_prepare_entry` and for the same reason: the batch tool used to render a
    shorter, quieter version of this — no branch, no duplicate check, no word about a dead
    anchor — so the very tool used to write three entries at once was the one that said
    least about them.
    """
    linked = result.get("linked_count", 0)
    fqn = result.get("fqn", "")
    neighbours = await check_neighbours(
        client, project_id, WrittenEntry(fqn=str(fqn), title=title, content=content, tags=tags or []),
        line=resolution.writer_line(),
    )
    unread = neighbours.unread

    is_draft = result.get("is_draft", False)
    draft_marker = " [DRAFT]" if is_draft else ""

    # CREATED or REPLACED, in the first sentence.
    #
    # `store_knowledge` upserts by (title, type): an existing entry's body is overwritten
    # whole. The domain has always returned `upserted: True` and this renderer never printed
    # it, so both outcomes read identically — same element, same `linked_count`, same
    # "stored in knowledge base".
    #
    # It cost a body on 2026-08-23. A session probing its own fix reused a live title, the
    # probe string replaced a real entry written the day before, and nothing in the answer
    # said an entry had been replaced. Unrecoverable then: `audit_log.payload_before` was null on
    # this path until BR-1.6, the Qdrant point had already been re-indexed with the probe text,
    # and the install keeps no graph backup.
    #
    # The word is in the sentence rather than an attribute because that sentence is what a
    # reader takes in — the sixth signal of the day that was computed, carried, and never
    # rendered, and the first that destroyed data.
    verb = "replaced (upsert by title+type)" if result.get("upserted") else "stored"
    replaced = result.get("upserted") and not result.get("restored")

    lines = [
        f'<knowledge_stored fqn="{xml_attr(fqn)}"{revision_attr(result)} linked_count="{linked}" '
        f'upserted="{str(bool(result.get("upserted"))).lower()}"{written_hash_attr(result)}>',
        f'  {draft_marker}"{xml_text(title)}" ({xml_text(entry_type)}) '
        f"{verb} in knowledge base.",
        *fmt_degraded({"degraded": unread}),
        *([
            f"  NOTE: an entry with this exact title and type already existed and its body "
            f"was OVERWRITTEN — {int(result.get('previous_length') or 0)} characters replaced "
            f"by {len(content)}. To add a separate entry, store it under a different title. Only "
            f"this write's row in the audit log keeps the previous body, and no tool reads it back.",
        ] if replaced else []),
        # Said separately and in plain words, because the sizes alone are a fact and this is
        # a judgement. Appending to an entry and flattening a long one with a short one are
        # the same operation and opposite outcomes; only the second is an emergency, and the
        # reader should not have to do the arithmetic to notice.
        *([
            "  WARNING: the replacement is far shorter than what it replaced. If that was "
            "not deliberate, the previous body is gone and no backup holds it.",
        ] if replaced and len(content) * 4 < int(result.get("previous_length") or 0) else []),
        f"  Linked to {linked} code entities.",
        *_link_error_notice(result),
        *upsert_notices(result),
        *_promotion_notice(result),
        *_repair_notice(result),
        *_correction_placement_notice(result),
        *_delivery_crossing_notice(result),
    ]

    # What the SERVER confirmed, never what this side asked for. Printing
    # `len(resolution.anchors)` said "anchored to one branch" whenever the
    # request named one — including when the graph wrote no edge at all, which
    # is the one case the author had to know about (AF-125). The server also
    # answers for the entries that named no branch, so an entry landing on the
    # project's defaults now says where it landed instead of saying nothing.
    anchored = [str(b) for b in _as_list(result.get("anchored_branches"))]
    if anchored:
        branches = ", ".join(sorted(set(anchored)))
        lines.append(
            f'  <branches count="{len(anchored)}">{xml_text(branches)}</branches>',
        )
    for failure in _as_list(result.get("anchor_failures")):
        if not isinstance(failure, dict):
            continue
        # Whole, INCLUDING the repository segment: a failure is per (repository, branch),
        # the same branch name can exist in several repositories, and which one refused is
        # the reader's next question. Splitting also ate a segment of any name containing
        # one — the renderer cannot know a shape it was not told (AF-322).
        branch = str(failure.get("branch", ""))
        lines.append(
            f'  <branch_not_anchored branch="{xml_attr(branch)}" '
            f'reason="{xml_attr(str(failure.get("reason", "")))}"/>',
        )
    # A branch the caller's tree is on and the entry is not, because the entry already existed.
    #
    # An EDIT never moves a live entry — an edit from a feature branch must not drag a settled
    # entry out of the view its readers have. That is deliberate, and until 2026-08-23 it was
    # also silent: the response said only "stored". Found by storing from
    # `research/associative-memory`, finding the entry on `stable`, re-storing, and watching
    # nothing change.
    #
    # Said here, WITH the call that does move it (ADR-116), rather than moved automatically:
    # the caller has a real choice — leave the entry where its readers already find it, or
    # move it — and cannot make it without being told. The advice used to be "store it under a
    # different title", i.e. make a duplicate; the move is the repair that advice stood in for.
    fqn_for_move = str(result.get("fqn") or "")
    for branch_name in _as_list(result.get("anchor_request_ignored")):
        # Echoed EXACTLY as the caller's tree reported it — this line exists so they
        # recognise their own branch, and `fix/x` reported back as `x` names a branch that
        # does not exist (AF-322).
        short = str(branch_name)
        lines.append(
            f'  <branch_not_changed branch="{xml_attr(short)}" '
            f'reason="the entry already existed, and an edit never moves an entry to '
            f'another branch. To move it onto {xml_attr(short)}, call '
            f'update_knowledge(fqn={xml_attr(repr(fqn_for_move))}, '
            f'move_to_current_branch=True) from this checkout — its author or a project '
            f'admin may."/>',
        )
    # ADR-116: this write revived a DELETED entry, and a revival is placed where the writer's
    # tree is, exactly as a new entry would be. Said, because a writer who revived the entry to
    # repair its branch needs to see the repair — and one who did not needs to see that the
    # placement changed under them.
    revived_from = [str(b) for b in _as_list(result.get("reanchored_from"))]
    if revived_from:
        lines.append(
            f'  <branch_moved from="{xml_attr(", ".join(revived_from))}" '
            f'to="{xml_attr(", ".join(sorted(set(anchored))))}" reason="this write revived '
            f'a deleted entry, and a revived entry is placed where the writer&apos;s working '
            f'tree is, like a new one"/>',
        )
    if resolution.warning:
        # Never silent, and NOT only when the anchoring failed. A branch Council
        # has not seen yet is anchored from the author's word — the entry lands
        # where they meant it to, and they still need to know the placement rests
        # on something Council cannot check yet. Making this an `elif` swallowed
        # exactly that message the day anchors started coming back with it
        # (found in the e2e run that introduced it, 2026-08-05).
        lines.append(f"  <branch_warning>{xml_text(resolution.warning)}</branch_warning>")
    lines.extend(receipt_lines(resolution, result))
    if resolution.derived_branch:
        # Said out loud because the caller did not choose it: a silent derivation is how a reader stops telling a
        # measurement from a default (AF-345).
        lines.append(derived_line(resolution))

    # Both of these read the SERVER's answer, not this side's guess. The facts — "the anchors
    # were inferred" and "there are none" — belong to the write operation, which is the only
    # place that knows what was finally stored; computing them again here is how two surfaces
    # start disagreeing several edits later, quietly, with both still answering.
    if result.get("patterns_inferred"):
        # The guesses this write MADE and then withdrew, named with their reason. Rendered
        # inside the same element rather than beside it: "we guessed, and here is what we
        # threw away" is one fact, and splitting it invites a reader to act on half.
        withdrawn = _as_list(result.get("guesses_dropped"))
        note = ""
        if withdrawn:
            named = ", ".join(
                f"{str(d.get('pattern', ''))!r} ({d.get('verdict', '')})"
                for d in withdrawn if isinstance(d, dict)
            )
            note = (
                f" {len(withdrawn)} guess(es) were withdrawn because this project can never "
                f"deliver them: {named} — over-broad gets worse as the graph grows and an "
                "uncompilable pattern never compiles. A guess that merely matched nothing was "
                "KEPT: code written minutes ago is not in the graph yet."
            )
        lines.append(
            "  <auto_detected_patterns>"
            "No affected_patterns were given, so they were inferred from the title and body "
            f"— they reached {linked} code entities.{note} Review and correct with "
            "update_knowledge if the guess is wrong."
            "</auto_detected_patterns>"
        )
    elif result.get("delivery_reach") == "unanchored":
        # `unanchored` is the server's verdict for "no anchors, and the guess found none
        # either". Nothing else reported it: `fmt_dead_anchors` reads `pattern_bindings`,
        # which is empty here, and it "renders nothing when every anchor is live" — at zero
        # anchors they are all live vacuously. The author got a clean success report for an
        # entry no hook can ever deliver.
        #
        # Measured on this project 2026-08-23: 27 of 994 live entries (2.7 %) are in that
        # state, every one of them with zero DOCUMENTS edges. Three are `decision` and two
        # are `procedure` — the types written specifically to arrive at the right moment.
        # Saying it here rather than in the rebind log is deliberate: the rebind notices a
        # day later, this notices while the author still remembers what they meant.
        lines.append(
            "  <no_anchors>"
            "This entry has no affected_patterns, and inference from its title and body "
            "found none either — so no hook will deliver it and it is reachable only by "
            "explicit search. Add anchors with "
            "update_knowledge(affected_patterns=[...])."
            "</no_anchors>"
        )

    # The words an agent would type to find this entry again — always rendered, including when
    # there are none.
    #
    # Rendered rather than merely computed, because a signal that reaches the payload and never
    # reaches the reader is dead code reporting itself as a feature. And rendered
    # UNCONDITIONALLY: with no header carrying a count, a section that appears only sometimes
    # leaves "the title names its subject" indistinguishable from "nobody looked".
    #
    # It is INFORMATION, not a verdict, and that is a design decision with a number behind it.
    # A title carries one of its body's commonest identifiers about 15% of the time, so a
    # warning would fire on five writes out of six — and this base already records what happens
    # to a rule that speaks on every occasion: it is read as noise within hours. Naming the
    # terms lets the author see the gap without being told off for it.
    # Counts ride along, and a tie says so — but the two are NOT split into strong and weak.
    #
    # That split was proposed, implemented here, and retracted within the hour. It rested on
    # 20.1 separation for terms used three or more times against 5.2 for the rest; session f2
    # then measured the TERMS instead of the cell and found the rare ones are the better
    # handles — median corpus frequency 0.6 % against 1.4 %, distinctive 71.3 % against 59.8 %.
    # The 5.2 was a fact about TITLES (authors rarely put a rare name in one), which is the very
    # thing this hint exists to report. Marking those terms weak would have suppressed the
    # better half of the answer using a number about the other side of the pair.
    term_payload = result.get("search_terms") or []
    raw_terms = [t for t in term_payload if isinstance(t, dict)]
    #: Rows ARRIVED and none survived the filter above. Kept as its own fact because the
    #: `n/a` branch below names two causes, both of them statements ABOUT THE BODY — so
    #: without this, a payload the renderer could not read is reported as one of them.
    terms_unreadable = bool(term_payload) and not raw_terms
    #: PARTIAL loss, which the flag above cannot see: it requires that NOTHING survived.
    #: A mixed payload is the likelier shape — a type change upstream reaches one
    #: conversion path before it reaches both — and it is the more damaging one, because
    #: the surviving rows still render and nothing says the list is short.
    unreadable_rows = len(term_payload) - len(raw_terms)
    def _shown(t: dict) -> str:
        tie = ", tied" if t.get("tied") else ""
        return f"{t.get('term')} ({t.get('count')}{tie})"

    # A tie wider than what is shown is the body saying it has no pronounced subject, and it is
    # measured: those entries score 6.9 against 14.2 for the rest. Saying so beats printing
    # three of twelve equals as though they were the answer.
    #
    # NOT computed when the filter dropped anything. `widest` is a property of the BODY;
    # `len(raw_terms)` is a property of what SURVIVED the filter. While nothing is dropped
    # they coincide; the moment something is, the comparison's denominator is corrupted by
    # the failure itself and the claim about the body is PRODUCED BY THE LOSS — the more
    # rows lost, the more confidently the surface says the entry has no subject.
    #
    # Repairing the denominator to `len(term_payload)` was considered and declined: `widest`
    # is a max over SURVIVORS, so a true widest sitting on a dropped row makes it
    # under-report. Both sides are damaged, not one, so the honest move is to not compute a
    # body-property claim from a damaged population at all. (That alternative would have
    # erred toward SILENCE, which is the safe direction and still not the correct one.)
    widest = max((int(t.get("tie_width") or 1) for t in raw_terms), default=1)
    crowded = (
        f" This body uses {widest} identifiers equally often, so it leans on none of them —"
        " which usually means the entry itself has no single subject."
        if widest > len(raw_terms) and raw_terms and not unreadable_rows else ""
    )

    search_terms = [str(t.get("term")) for t in raw_terms]

    # Rendered beside the terms that DID survive, because dropping them too would throw away
    # measured, correct data in order to avoid a claim we simply stop making. The verdict
    # stays yes/no/n-a — this is a disclosure attached to the list, not a fourth verdict.
    incomplete = (
        f" {unreadable_rows} of {len(term_payload)} term rows could not be read, so this"
        " list is incomplete — that is the reader of the payload failing, and it says"
        " nothing about the body."
        if unreadable_rows and raw_terms else ""
    )

    if terms_unreadable:
        # The THIRD silence, and the only one that is not about the body at all. Without its
        # own branch it falls into the one below, which names two causes and would therefore
        # assert something nobody measured — a false statement in the voice of a true one,
        # which this base's own rule forbids for any value that could not be computed.
        #
        # Latent by construction on 2026-09-11: nothing upstream sends anything but dicts.
        # It is written now because the cost of it becoming reachable is a WRONG verdict
        # rather than a missing one, and because the filter is invisible from the surface.
        lines.append(
            "  <search_terms carried_by_title=\"n/a\">"
            f"{len(term_payload)} term row(s) arrived and could not be read, so the title was "
            "not checked against anything. This says nothing about the body: it is the reader "
            "of the payload that failed, not the measure."
            "</search_terms>"
        )
    elif not search_terms:
        # Two different silences, and a reader must be able to tell them apart. A body with no
        # identifiers has nothing to offer; a body whose top identifiers are all tied has too
        # many to name, and picking three of them alphabetically would invent a subject.
        lines.append(
            "  <search_terms carried_by_title=\"n/a\">"
            "No searchable term to check the title against: this body either names no "
            "identifiers at all, or names so many equally often that no one of them is the "
            "term it leans on."
            "</search_terms>"
        )
    elif result.get("title_carries_subject"):
        lines.append(
            f"  <search_terms carried_by_title=\"yes\">"
            f"{', '.join(_shown(t) for t in raw_terms)}{incomplete}</search_terms>"
        )
    elif not title_is_judgeable(title):
        # The third door out of the same defect the `no` branch below was scoped for, opened by
        # session `ai-council-4f` on 2026-09-08 after the first fix shipped. Every branch of the
        # shape rule needs a Latin letter, so a title written entirely in another script returns
        # `False` for a structural reason and never for an editorial one. Rendering that `False`
        # in the `no` branch reports a verdict nobody reached, and then prescribes a rename.
        #
        # Measured on the live base 2026-09-09: 115 of 3122 titles (3.68 %) carry no Latin
        # letter, and 109 of those have bodies that DO yield identifiers — so 109 authors were
        # in that branch. That is the same order as the 3.5 % that bought `L1..L11` a refusal in
        # `subject_terms.py`, and the comparison does NOT transfer: that trade cost separation,
        # this one costs nothing but a sentence.
        #
        # `n/a` rather than a fourth verdict, because it is the same fact as the branch above —
        # the measure could not be computed — and this base's own rule is that such a value says
        # so instead of reporting a number. The two reasons differ and the prose carries them.
        #
        # What is still said, because it is true and actionable: the lexical index reads TITLES,
        # so a title with no Latin token is unreachable by any identifier search. It is offered
        # as a fact, not as a fault — an identifier does not translate, and 16.7 % of this base's
        # Russian-titled entries already carry one
        # (`knowledge/decision/b0eca9996ed04284aa739ed7f0b523f6`, 444 entries, against 23.0 %
        # for English titles). The gap is a third, not a wall.
        lines.append(
            "  <search_terms carried_by_title=\"n/a\">"
            "This title carries no Latin letter, and every form the rule recognises needs one "
            "(snake_case, camelCase, PascalCase, acronym-led names, ADR/AM/AF/T tags) — so "
            "whether it names the subject was NOT measured here, in either direction. "
            "Worth knowing rather than fixing: the lexical index reads titles, so no "
            "identifier search reaches this entry by name; one Latin handle in the title — an "
            "ADR tag, an FQN, a class or function name — is what makes it findable, and it "
            "does not have to be the whole title. "
            f"(What the body leans on most: {', '.join(_shown(t) for t in raw_terms)}.)"
            + crowded
            + incomplete
            + "</search_terms>"
        )
    else:
        # Phrased as a QUESTION, not as a list to copy — and the distinction was found the hard
        # way, on the first day this shipped.
        #
        # The earlier wording named the three terms and said to put them in the title. Session
        # 0d stored an entry ABOUT this mechanism and was told to add `ask_question` and
        # `architecture_insights` — words from an EXAMPLE inside their entry, not its subject,
        # which was extractability. They were right to ignore it: following that advice makes
        # the entry worse.
        #
        # The terms are the body's most FREQUENT identifiers, and frequency is not subjecthood.
        # That is measured, not suspected: over 1555 entries a most-frequent rule over ordinary
        # words scores 32.4% against 31.4% on deliberately mismatched pairs. The identifier
        # composition rescues the measure; it does not make the commonest word the subject.
        #
        # So the terms stay, as EVIDENCE of what the body leans on, and the instruction becomes
        # "name the subject yourself". 0d's formulation of why: information handed over as a
        # ready-made solution is obeyed like a warning — without thinking — and a ready-made
        # WRONG answer is worse than a question.
        # The claim is scoped to the vocabulary that produced it, and the scope is stated
        # HERE, where it is read, rather than in this module's docstring. Reported by
        # session `ai-council-4f`, 2026-09-08: an entry whose title carried
        # `typescript:S3735`, `tsc` and `eslint` — all three in the body — was told it
        # carried "no identifier this body uses" and advised to rename. The advice would
        # have made the title worse.
        #
        # None of the three is an identifier under `_IDENTIFIER`, and that is deliberate:
        # bare lowercase words cannot match, which is the whole reason the measure
        # separates from chance. Measured rather than reasoned about — and the colon is
        # NOT the cause, a bare `S3735` is equally unmatched, one capital short of the
        # acronym branch:
        #
        #     S3735 -> []   typescript:S3735 -> []   TS6133 -> ['TS6133']
        #     tsc   -> []   eslint           -> []   SonarQube -> ['SonarQube']
        #
        # Widening the vocabulary was considered and declined on a number: 11 of 3117 live
        # bodies carry a SonarQube rule id (0.35%), against the 3.5% that already bought
        # `L1..L11` a measured refusal in `subject_terms.py`. So the fix is not a branch —
        # it is that a verdict about ONE vocabulary must not be rendered as a verdict about
        # the title.
        lines.append(
            "  <search_terms carried_by_title=\"no\">"
            "The title carries none of the identifier-SHAPED terms this body uses — "
            "snake_case, camelCase, PascalCase, acronym-led names like SonarQube, and "
            "ADR/AM/AF/T tags. Bare and dotted lowercase names (tsc, eslint, context.sh, "
            "safe.directory) and single-capital codes (S3735) are not in that "
            "vocabulary, so a title naming the subject only "
            "in those reads here exactly like one naming nothing. If that is your case, "
            "there is nothing to fix. Otherwise: the lexical index reads titles, so "
            "an agent who does not already know this entry exists will search for the subject "
            "by name and not find it — name the subject in the title yourself. "
            f"(What the body leans on most, as evidence rather than as the answer: "
            f"{', '.join(_shown(t) for t in raw_terms)}"
            ". The commonest term is often not the subject — it may come from an example.)"
            + crowded
            + incomplete
            + " update_knowledge(title=...)"
            "</search_terms>"
        )


    # `patterns or []`: this block reports the anchors the AUTHOR named that reached nothing,
    # and "named none" and "named an empty set" are the same empty report — the guess, when
    # one ran, is judged by what came back in `result`, not by what was sent.
    lines.extend(
        fmt_dead_anchors(result, linked=int(cast("Any", linked)), patterns=patterns or []),
    )
    # And what the LIVE anchors of several caught, by name. The block above says which
    # anchors reach nothing; this one says WHICH entities the working ones reached, which
    # is the only question left — measured 2026-09-09, neither fan nor directory spread
    # tells a legitimately wide pattern from an under-specified one, so the author is the
    # last instrument there is. Silent for a pattern that bound exactly one entity.
    lines.extend(fmt_bound_anchors(result))

    lines.extend(render_neighbours(
        neighbours, fqn=str(fqn), title=title, project_id=project_id, treeless=resolution.treeless,
    ))

    # OUTSIDE the neighbour rendering on purpose — see the helper's docstring. An empty
    # list is the input that reads as "nothing like this exists", so it is the one that most
    # needs to say what the search could not reach.
    # The SAME text the search was given, not the title. The caution is a statement about
    # what that search could reach, so judging a different string prints a fact about the
    # title where the reader is owed a fact about the check.
    lines.extend(_similarity_blind_spot(
        similarity_query_text(title, content), model_named(neighbours.model),
    ))

    lines.append("</knowledge_stored>")
    return "\n".join(lines)



@mcp.tool()
async def batch_store_knowledge(
    entries: str,
    project: str,
    repo: str = "",
) -> str:
    """Call INSTEAD of several store_knowledge calls when persisting two or more entries at once.

    Use this after completing a task to persist a changelog, decision,
    and/or diagram together — one MCP call instead of three.

    Entries with the same title+type are automatically updated (upsert).

    Every entry goes through the same path as `store_knowledge` — same branch anchoring, same
    provenance, same report — so writing three entries at once no longer means writing them
    with fewer rules than writing them one at a time.

    Args:
        entries: JSON array of entry objects. Each object must have:
            - title (str): Entry title
            - content (str): Full content
            - type (str): "decision", "diagram", "note", or "changelog"
            Optional fields:
            - format (str): "markdown" (default), "mermaid", or "plantuml"
            - tags (list[str]): Tags for categorization
            - affected_patterns (list[str]): FQN patterns for linking — same matching rules
              as store_knowledge. A pattern that reaches no code comes back named, with the
              reason.
            - cited_files (list[str]): repo-relative files the claim rests on (AM-10.1)
        project: Project name or UUID
        repo: Repository id, when the project has several and the branch should bind to
            exactly one of them.
    """
    project_id = await resolve_project(project)
    repo_id = await resolve_repo(project_id, repo)
    client = get_client()

    try:
        items = json.loads(entries)
    except (json.JSONDecodeError, TypeError):
        return "<knowledge_error>Invalid JSON in entries parameter.</knowledge_error>"

    if not isinstance(items, list) or not items:
        return "<knowledge_error>entries must be a non-empty JSON array.</knowledge_error>"

    async def _store_one(item: dict[str, object]) -> dict[str, object]:
        title = str(item.get("title", ""))
        content = str(item.get("content", ""))
        prepared = await _prepare_entry(
            client, project_id,
            type=str(item.get("type", "note")),
            title=title,
            content=from_xml(content),
            format=str(item.get("format", "markdown")),
            tags=cast("Any", item.get("tags")),
            affected_patterns=cast("Any", item.get("affected_patterns")),
            cited_files=cast("Any", item.get("cited_files")),
            repo_id=repo_id,
        )
        guard, body = title_guarded(project_id, prepared)
        try:
            result = await client.create_knowledge(project_id, body, line=prepared.line)
            if guard is not None:
                remember_a_stored_entry(project_id, guard, body, result)
            return {
                "ok": True,
                "report": _with_citations_outside(prepared, await _render_stored(
                    client, project_id, result,
                    # The stored values, for the reason the single-entry path says.
                    title=str(prepared.data.get("title", title)),
                    content=str(prepared.data.get("content", content)),
                    entry_type=str(prepared.data.get("type", "note")),
                    patterns=prepared.patterns,
                    resolution=prepared.resolution,
                    tags=cast("list[str]", prepared.data.get("tags") or []),
                )),
                **result,
            }
        except httpx.HTTPStatusError as exc:
            # str(HTTPStatusError) is "Client error '400 Bad Request' for url '…'",
            # which tells the caller nothing. The body carries the real verdict —
            # which line of which diagram, and how to write it instead.
            report = await store_refusal(client, project_id, guard, exc, _rejection_report)
            reason = report if report is not None else str(exc)
            return {"ok": False, "title": title, "error": reason}
        except Exception as exc:
            return {"ok": False, "title": title, "error": str(exc)}

    results = await asyncio.gather(*[_store_one(item) for item in items])

    succeeded = [r for r in results if r.get("ok")]
    failed = [r for r in results if not r.get("ok")]

    lines = [
        f'<batch_knowledge_stored total="{len(items)}" '
        f'succeeded="{len(succeeded)}" failed="{len(failed)}">',
    ]
    # Each entry's own report, verbatim from the single-entry renderer. Indented rather than
    # summarised: a batch of three is three writes, and a dead anchor in the second one is
    # exactly as worth saying as it would have been on its own.
    for r in succeeded:
        lines.extend(
            f"  {line}" for line in str(r.get("report", "")).split("\n") if line
        )
    for r in failed:
        lines.append(
            f'  <failed title="{xml_attr(r.get("title", ""))}">'
            f'{xml_text(r.get("error", "unknown"))}</failed>'
        )
    lines.append("</batch_knowledge_stored>")
    return "\n".join(lines)


@mcp.tool()
async def update_knowledge(
    fqn: str,
    project: str = "",
    title: str | None = None,
    content: str | None = None,
    format: str | None = None,
    tags: str | list[str] | None = None,
    affected_patterns: str | list[str] | None = None,
    append_content: str = "",
    expected_content_hash: str = "",
    move_to_current_branch: bool = False,
    old_text: str | None = None,
    new_text: str | None = None,
    choose_line: str = "",
) -> str:
    """Call to correct or extend an existing entry INSTEAD of storing a near-duplicate. Only provided fields are
    changed.

    Use this for targeted edits — e.g. fixing a typo in content, adding tags,
    or changing affected_patterns without rewriting the full entry.

    A body is changed one of three ways: `content` replaces it whole, `append_content` adds to
    its end, and `old_text` + `new_text` replace ONE piece of it in place — the way to fix,
    withdraw or cut a passage of a long entry without resending it. The tool reads the entry,
    replaces the piece and writes under the hash it read, so a body that moved meanwhile is
    refused, not overwritten. A piece that stands nowhere, or in more than one place, is
    refused with where it parts from the body or where each copy stands; a replacement already
    applied answers `knowledge_unchanged`.

    Cannot update deleted entries — restore them first.

    The response's ``linked_count`` is the *post-update total* of DOCUMENTS
    edges from this entry to code entities — not just the count linked by
    this call. When ``affected_patterns`` is omitted the existing edges are
    preserved and ``linked_count`` reflects that preserved total.

    Args:
        fqn: The FQN of the entry to update (from list_knowledge)
        project: Project name or UUID. May be omitted when `fqn` already names one — the
            `<project-uuid>::knowledge/…` form list_knowledge prints.
        title: New title (omit to keep current)
        content: New content (omit to keep current)
        format: New format — "markdown", "mermaid", or "plantuml" (omit to keep current)
        tags: New tags — replaces existing tags entirely (omit to keep current)
        affected_patterns: New patterns — replaces existing patterns entirely. Same format as
            store_knowledge: substring by default. Examples that all bind: "BookRepository",
            "services.foo.bar", "services/foo/bar.py", "**/repository.py", ".*Repository.*".
            Use "^…$" for an explicit anchored regex. Omit to keep current patterns and
            edges.
        append_content: Text to add to the END of the current body — the tool reads the
            entry and composes, so a long entry is extended without resending it whole. Give
            this or `content`, never both.
        expected_content_hash: The content_hash you read off this entry (get_knowledge prints
            it on every read). Compared when this call replaces a field whole — content, title,
            tags, affected_patterns or format: the write is REFUSED if the entry moved since
            that version. Omitted, the version THIS session last read with get_knowledge or
            wrote is compared instead, and a refusal names what another session changed;
            repeating the call with the current hash it prints is the confirmation to
            overwrite. A session that never read the entry, or a connection with no MCP
            session, writes unchecked, and the receipt says so (`checked_against`). With only
            old_text or append_content this hash is NOT compared: the tool reads the body
            itself and writes under that fresh read. It is also the proof of reading that
            promotes a provisional draft a content= write replaces (AF-111).
        move_to_current_branch: Move the entry onto the branch YOUR working tree is on, taking
            it off every other branch — the repair for an entry anchored to the wrong branch
            (ADR-116). An edit alone never moves an entry. The branch is MEASURED from your
            tree exactly as store_knowledge measures it; there is no way to name one. Allowed
            to the entry's author or a project admin. With other fields, the body is updated
            first; if the branch cannot be measured, nothing at all is changed.
        old_text: A piece of the current body, copied exactly (from a get_knowledge answer is
            fine — one layer of its escaping is undone), to be replaced by `new_text`. It must
            stand in the body exactly once; widen it with neighbouring text until it does. Not
            together with `content` or `append_content`.
        new_text: What takes the place of `old_text`. Pass new_text='' to cut the piece out.
            Required whenever `old_text` is given, and only then.
        choose_line: For an entry HELD BETWEEN LINES only — its store answer said
            `<held lines="…">`: one of those lines. What the entry was made from lives on branches
            that do not see each other; choosing the one it describes puts it there and releases
            the hold. The server accepts only a line the entry offers, so this is not a way to
            name a branch. Not with move_to_current_branch.
    """
    project_id = await resolve_project(project or project_named_by_an_address(fqn))
    client = get_client()

    # Measured BEFORE anything is written: asked for an edit and a move, a move that cannot
    # be measured must not leave the body changed and the branch not — half a request
    # applied reads as the whole of it.
    move = await asked_move(client, project_id, to_current=move_to_current_branch, chosen=from_xml(choose_line))
    if isinstance(move, str):
        return move

    # AF-229: one layer of this server's own XML escaping comes back off every value it
    # rendered. See `_prepare_entry` for why, and `mcp_server.xml_text` for the pair.
    title = None if title is None else from_xml(title)
    plan = await _plan_body(client, project_id, fqn, BodyEdit.decoded(
        content=content, append=append_content, old=old_text, new=new_text,
    ))
    if isinstance(plan, str):
        return plan

    data: dict[str, object] = {}
    if title is not None:
        data["title"] = title
    if plan.content is not None:
        data["content"] = plan.content
    if format is not None:
        data["format"] = format
    if tags is not None:
        data["tags"] = [from_xml(t) for t in _to_list(tags)]
    patterns_in_update: list[str] = []
    if affected_patterns is not None:
        patterns_in_update = [from_xml(p) for p in _to_list(affected_patterns)]
        data["affected_patterns"] = patterns_in_update

    # There is no `branch` parameter here, and no notice explaining that one was
    # ignored. An earlier version declared the argument ONLY so it could be refused —
    # before that the MCP layer dropped it silently and the call answered "updated
    # successfully", a silent zero handed to the one caller who had noticed the entry
    # was misfiled and was trying to repair it. The repair is `move_to_current_branch`,
    # which MEASURES the target (ADR-116): a named branch would let the recollection
    # AF-345 removed from every write back in through the repair.

    if not data:
        if move is None:
            return '<knowledge_error>No fields provided to update.</knowledge_error>'
        return await _move_entry(client, project_id, fqn, move)

    asked = UpdateAsked(
        how=plan.how,
        appended=plan.appended,
        patterns=patterns_in_update,
        patterns_given=affected_patterns is not None,
        move=move,
        replaced=plan.replaced,
        caller_hash=from_xml(expected_content_hash),
        read_hash=plan.read_hash,
    )
    return (await _send_update(client, project_id, fqn, data, asked))[1]


@dataclass(frozen=True)
class UpdateAsked:
    """What an update asked for beyond its fields — what its receipt has to answer."""

    #: The verb of the receipt: "updated successfully", or what an append added.
    how: str
    appended: bool
    #: The anchors sent in THIS call; empty when none were.
    patterns: list[str]
    #: Whether `affected_patterns` was given at all — an explicit [] clears every anchor.
    patterns_given: bool
    move: AnchorResolution | None = None
    #: Whether one piece of the body was replaced in place (`old_text` → `new_text`).
    replaced: bool = False
    #: The caller's `expected_content_hash`, and the hash of the read this call composed the body
    #: from (AF-82) — `read_versions.choose_guard` decides which one the write carries.
    caller_hash: str = ""
    read_hash: str = ""


@dataclass(frozen=True)
class BodyEdit:
    """How the caller asked for the body to change — at most one of the three ways."""

    content: str | None
    append: str
    old: str | None
    new: str | None

    @classmethod
    def decoded(
        cls, *, content: str | None, append: str, old: str | None, new: str | None,
    ) -> BodyEdit:
        """The arguments with one layer of this server's XML escaping taken off (AF-229)."""
        def back(value: str | None) -> str | None:
            return None if value is None else from_xml(value)

        return cls(back(content), from_xml(append) if append else append, back(old), back(new))


@dataclass(frozen=True)
class BodyWrite:
    """The body an update sends, decided before anything is written.

    ``read_hash`` is the hash of the body this tool READ to compose ``content`` — an append or
    a replacement — and it travels as ``expected_content_hash`` so the write lands on that body
    or is refused (AF-82). Empty when nothing was read: a caller replacing the whole body has
    not necessarily read anything, and claiming a guarantee on its behalf would be a lie.
    """

    content: str | None
    read_hash: str = ""
    how: str = "updated successfully"
    appended: bool = False
    replaced: bool = False


async def _plan_body(
    client: AsyncHTTPClient, project_id: str, fqn: str, edit: BodyEdit,
) -> BodyWrite | str:
    """The body this update writes, or the refusal that stops it before anything is sent."""
    refusal = _body_edit_refusal(edit)
    if refusal is not None:
        return refusal
    if edit.old is not None:
        return await _plan_replacement(client, project_id, fqn, edit.old, edit.new or "")
    if edit.append:
        return await _plan_append(client, project_id, fqn, edit.append)
    return BodyWrite(content=edit.content)


def _body_edit_refusal(edit: BodyEdit) -> str | None:
    """The argument combinations that leave the edit undecided, each named for what it lacks."""
    if edit.old is None:
        if edit.new is not None:
            return _edit_error(
                "new_text needs old_text: name the piece of the body it replaces.",
            )
        if edit.append and edit.content is not None:
            return _edit_error(
                "Pass either content (replace the whole body) or append_content (add to the "
                "end), not both — refusing to guess which one you meant.",
            )
        return None
    if edit.content is not None or edit.append:
        other = "content" if edit.content is not None else "append_content"
        return _edit_error(
            f"old_text replaces one piece of the body and {other} rewrites the body another "
            f"way — pass one of them, not both.",
        )
    return _replacement_refusal(edit.old, edit.new)


def _replacement_refusal(old: str, new: str | None) -> str | None:
    """`old_text` was given: refuse when it says nothing or asks for no change."""
    if new is None:
        return _edit_error(
            "old_text names the piece to replace; say what goes in its place with new_text. "
            "To cut the piece out, pass new_text=''.",
        )
    if not old:
        return _edit_error("old_text is empty — an empty piece stands everywhere in a body.")
    if old == new:
        return _edit_error("old_text and new_text are the same text — there is nothing to change.")
    return None


def _edit_error(sentence: str) -> str:
    return f"<knowledge_error>{xml_text(sentence)} Nothing was written.</knowledge_error>"


async def _plan_append(
    client: AsyncHTTPClient, project_id: str, fqn: str, delta: str,
) -> BodyWrite | str:
    """The entry's body with ``delta`` at its end — see `_compose_append`."""
    composed, note, read_hash = await _compose_append(client, project_id, fqn, delta)
    if composed is None:
        if note == _ALREADY_APPENDED:
            return (
                f'<knowledge_unchanged fqn="{xml_attr(fqn)}">\n'
                f"  This text is already the tail of the entry — already appended, "
                f"nothing written.\n"
                f"</knowledge_unchanged>"
            )
        return f"<knowledge_error>Cannot append: {xml_text(note)}</knowledge_error>"
    return BodyWrite(
        content=composed, read_hash=read_hash, appended=True,
        how=f"appended {len(delta)} chars; body is now {len(composed)} chars",
    )


async def _plan_replacement(
    client: AsyncHTTPClient, project_id: str, fqn: str, old: str, new: str,
) -> BodyWrite | str:
    """The entry's body with its one ``old`` replaced by ``new``, read and composed here.

    Read in the same call that writes, like an append, so the window between the read and the
    write is this call's own and the hash read closes it.
    """
    current = await client.get_knowledge(project_id, fqn)
    if current.get("error"):
        return f"<knowledge_error>Cannot replace: {xml_text(current['error'])}</knowledge_error>"
    body = str(current.get("content", ""))
    outcome = compose_replacement(body, old, new)
    if not isinstance(outcome, Replaced):
        return _unreplaced(fqn, outcome, cut=not new, total=len(body))
    if not outcome.body:
        # graph-service reads an empty `content` as "leave the body" (`req.content or None`),
        # so this write would answer success and change nothing.
        return _edit_error(
            "Cutting old_text would leave the body empty, and an entry cannot be emptied this "
            "way. To remove the entry, use delete_knowledge.",
        )
    return BodyWrite(
        content=outcome.body, read_hash=str(current.get("content_hash", "")), replaced=True,
        how=(
            f"replaced {outcome.removed} characters with {outcome.inserted} at offset "
            f"{outcome.at}; body is now {len(outcome.body)} chars"
        ),
    )


def _unreplaced(
    fqn: str, outcome: AlreadyApplied | Ambiguous | NotFound, *, cut: bool, total: int,
) -> str:
    """Why no replacement was written, in the shape of what was found."""
    address = xml_attr(fqn)
    if isinstance(outcome, AlreadyApplied):
        at = xml_text(str(outcome.new_at))
        return (
            f'<knowledge_unchanged fqn="{address}" new_text_at="{xml_attr(str(outcome.new_at))}" '
            f'matched="{xml_attr(str(outcome.miss.matched))}">\n'
            f"  old_text is not in the body and new_text stands at offset {at} — read as "
            f"already applied, nothing written. If that text at {at} is not your edit, "
            f"old_text simply did not match: {_where_it_parts(outcome.miss)}\n"
            f"</knowledge_unchanged>"
        )
    if isinstance(outcome, Ambiguous):
        shown = xml_text(", ".join(str(at) for at in outcome.offsets))
        count = xml_text(str(outcome.count))
        more = "" if outcome.count <= len(outcome.offsets) else f" (the first {len(outcome.offsets)})"
        return (
            f'<knowledge_ambiguous fqn="{address}" count="{xml_attr(str(outcome.count))}">\n'
            f"  old_text stands {count} times in the body, at offsets {shown}{more}. Make it "
            f"longer with the text around the one you mean until it stands once. Nothing was "
            f"written.\n</knowledge_ambiguous>"
        )
    return _not_found_report(fqn, outcome, cut=cut, total=total)


def _where_it_parts(miss: NotFound) -> str:
    """Where the sent piece parts from the body — the first place to look for the typo."""
    if not miss.matched:
        return "not even its first character stands in the body."
    return (
        f"its first {xml_text(str(miss.matched))} characters stand at offset "
        f"{xml_text(str(miss.at))}; there the body goes on «{xml_text(miss.body_next)}» and "
        f"old_text goes on «{xml_text(miss.sent_next)}»."
    )


def _not_found_report(fqn: str, miss: NotFound, *, cut: bool, total: int) -> str:
    """A piece that stands nowhere in the body, and where it parts from it."""
    where = _where_it_parts(miss)
    earlier = (
        " A cut an earlier call already made looks exactly like this — if a call that timed out "
        "cut this piece, the cut is done."
        if cut else ""
    )
    return (
        f'<knowledge_not_found fqn="{xml_attr(fqn)}" matched="{xml_attr(str(miss.matched))}" '
        f'at="{xml_attr(str(miss.at))}" body_chars="{xml_attr(str(total))}">\n'
        f"  old_text is not in the body: {where}{earlier} Nothing was written.\n"
        f"</knowledge_not_found>"
    )


async def _send_update(
    client: AsyncHTTPClient, project_id: str, fqn: str, data: dict[str, object], asked: UpdateAsked,
) -> tuple[dict[str, Any] | None, str]:
    """Send an update and report it: ``(the server's answer, the receipt)``; ``None`` when refused."""
    guard = choose_guard(
        project_id, fqn, sent=data, caller_hash=asked.caller_hash, read_hash=asked.read_hash,
    )
    if guard.expected:
        data = {**data, "expected_content_hash": guard.expected}
    if guard.composed:
        # HK-7.31: the read this call composed over holds the compare-and-set; it is NOT the caller's
        # expectation and the server does not promote a draft on it.
        data = {**data, "composed_over_hash": guard.composed}
    edit = await line_for_edit(client, project_id, fqn, asked.move)  # a move goes first (BR-1.2)
    if edit.refused:
        return None, edit.refused
    try:
        result = await client.update_knowledge(project_id, fqn, data, line=edit.line)
    except httpx.HTTPStatusError as exc:
        report = await stale_read_report(client, project_id, fqn, guard, exc) or _rejection_report(exc)
        if report is None:
            raise
        return None, report
    if result.get("error"):
        return None, f'<knowledge_error>{xml_text(result["error"])}</knowledge_error>'
    remember_write(project_id, fqn, guard, data, result)
    lines = _update_receipt(fqn, result, asked, checked=checked_attr(guard))
    if edit.moved:
        lines.append(edit.moved)
    return result, "\n".join(lines)


def _update_receipt(
    fqn: str, result: dict[str, Any], asked: UpdateAsked, *, checked: str = "",
) -> list[str]:
    linked = result.get("linked_count", 0)
    lines = [
        f'<knowledge_updated fqn="{xml_attr(fqn)}"{revision_attr(result)} linked_count="{xml_attr(str(linked))}" '
        f'appended="{xml_attr(str(asked.appended).lower())}" '
        f'replaced="{xml_attr(str(asked.replaced).lower())}"{written_hash_attr(result)}{checked}>',
        # AF-281: this line prints a knowledge title, so by AF-232 it owes the reader
        # the fact that a merge built the entry. The badge is empty for an ordinary
        # entry, so an edit to a hand-written note reads exactly as before.
        f'  "{xml_text(result.get("title", ""))}"{assembled_badge(result)} {xml_text(asked.how)}.',
        f"  Linked to {xml_text(str(linked))} code entities.",
        *_link_error_notice(result),
        *upsert_notices(result),
        # AF-111: this path promotes now, so it owes the same notice the store path does.
        # Same helper, not a second wording — two spellings of one fact drift silently.
        *_promotion_notice(result),
        *_repair_notice(result),
        *_correction_placement_notice(result),
        *_delivery_crossing_notice(result),
        *_update_anchor_lines(result, int(cast("Any", linked)), asked),
        # And what the LIVE anchors of several caught, by name. The anchor lines above say which
        # anchors reach nothing; this one says WHICH entities the working ones reached, which
        # is the only question left — measured 2026-09-09, neither fan nor directory spread
        # tells a legitimately wide pattern from an under-specified one, so the author is the
        # last instrument there is. Silent for a pattern that bound exactly one entity. After
        # the anchor lines, never inside them: a live anchor's receipt is orthogonal to whether
        # some OTHER anchor of the same entry is dead.
        *fmt_bound_anchors(result),
    ]
    lines.append("</knowledge_updated>")
    return lines


def _update_anchor_lines(result: dict[str, Any], linked: int, asked: UpdateAsked) -> list[str]:
    """What the update did to the entry's anchors, when that needs saying."""
    # The repair tool has to report on the repair: an author fixing one dead pattern needs to
    # know whether it took, and whether the entry has others.
    anchor_lines = fmt_dead_anchors(result, linked=linked, patterns=asked.patterns)
    if anchor_lines:
        return anchor_lines
    if asked.patterns_given and not asked.patterns:
        # An EXPLICIT empty list — `update_knowledge(affected_patterns=[])`. Omitting the
        # argument is a different thing entirely and is safe: the guard above only sends the
        # field when it was given, so the stored anchors and their edges are left alone.
        #
        # Given explicitly, it replaces the anchors with nothing, and `_link_and_record`
        # begins with DELETE_DOCUMENTS_EDGES_CYPHER: every edge this entry had is removed and
        # none is rebuilt. The reply then said `Linked to 0 code entities.` — a number, not a
        # warning — because `fmt_dead_anchors` needs verdicts (there are none) and
        # `links_severed_hint` below needs `has_stored_patterns` (now false). The one case
        # that hint exists for is the one case its condition excludes.
        #
        # This is worse than storing a mute entry, which is warned about at creation: here a
        # working entry is silenced, the loss is of something that existed, and unlike the
        # create path there is no inference fallback — nothing even tries.
        return [
            "  <anchors_cleared>"
            "affected_patterns was set to an empty list, so every DOCUMENTS edge this entry "
            "had has been removed and none was rebuilt: no hook will deliver it any more, "
            "and it is now reachable only by explicit search. If that was not intended, "
            "call update_knowledge again with the anchors it should keep."
            "</anchors_cleared>",
        ]
    if not asked.patterns and linked == 0 and result.get("has_stored_patterns"):
        # No patterns were sent, so nothing was re-linked and there is no per-anchor verdict
        # to report — only the entry-level fact that its edges are gone.
        return [
            '  <links_severed_hint>'
            "The entry has stored affected_patterns but 0 DOCUMENTS edges — "
            "a re-analysis likely recreated the linked entities and severed "
            "the edges. Re-run update_knowledge with the same "
            "affected_patterns to relink now, or wait for the nightly "
            "rebind to heal it."
            '</links_severed_hint>',
        ]
    return []


@mcp.tool()
async def supersede_knowledge(
    fqn: str,
    superseded_by: str,
    reason: str,
    project: str = "",
) -> str:
    """Call when an entry's CONCLUSION was replaced but the entry is still worth reading.

    The old entry stays live and keeps being delivered — its measurements, reproductions
    and history are not lost — and every surface that shows it now says, beside the body,
    that it was superseded and by which entry.

    Use `delete_knowledge(superseded_by=...)` instead when the WHOLE entry is obsolete: that
    one retires it from delivery. The two are not interchangeable. Deleting an entry to
    correct one section throws away the sections that were right.

    Why this has to be asked for rather than detected: "this supersedes X" is written in a
    BODY, and mining bodies for it was measured on this install — 348 such sentences in 179
    live entries, resolving to the wrong entry about half the time. So an author saying it
    is the only reliable source.

    Args:
        fqn: The entry that is now out of date (from list_knowledge).
        superseded_by: The entry that replaced it. Must be a different, live entry of the
            same project.
        reason: Why it was superseded — one sentence, shown to the reader beside the
            warning. Required: "superseded" with no reason leaves whoever meets it with
            nothing to act on.
        project: Project name or UUID. May be omitted when `fqn` already names one — the
            `<project-uuid>::knowledge/…` form list_knowledge prints.
    """
    project_id = await resolve_project(project or project_named_by_an_address(fqn))
    client = get_client()

    result = await client.supersede_knowledge(
        project_id, fqn, superseded_by, reason, line=await measured_writer_line(client, project_id),
    )

    if result.get("error"):
        return f'<knowledge_error>{xml_text(result["error"])}</knowledge_error>'

    # Both TITLES, not the two fqns the caller typed — the same lesson delete_knowledge
    # records below. The fqns are the strings that are wrong when the caller has the pair
    # backwards, so echoing them can never contradict the mistake. Titles can, and this
    # operation is one where backwards is a plausible slip: it retires the entry named
    # first, and "A supersedes B" and "A is superseded by B" read almost alike.
    old_title = str(result.get("superseded_title") or "")
    new_title = str(result.get("superseded_by_title") or "")
    return "\n".join([
        f'<knowledge_superseded fqn="{xml_attr(fqn)}">',
        f'  RETIRED: "{xml_text(old_title)}"',
        f'  Replaced by: "{xml_text(new_title)}" '
        f"({xml_text(clean_fqn(str(result.get('superseded_by_fqn') or '')))})",
        f"  Reason shown to readers: {xml_text(str(result.get('reason') or ''))}",
        "  The retired entry stays readable and still reaches hooks and brief_me_on — it now",
        "  carries this notice beside its body, on every surface that delivers it.",
        "  If that is not what you meant, and the whole entry is obsolete, use",
        "  delete_knowledge instead.",
        "</knowledge_superseded>",
    ])


@mcp.tool()
async def delete_knowledge(
    fqn: str,
    project: str = "",
    superseded_by: str = "",
) -> str:
    """Call when an entry is confirmed wrong or superseded. Soft-deletes: marked deleted but preserved.

    Deleted entries:
    - Are NOT delivered via hooks (Read/Write context)
    - Are NOT included in regular list_knowledge results
    - ARE visible in UI with a "deleted" indicator
    - Can be restored with store_knowledge (re-creating with same title+type)

    Args:
        fqn: The FQN of the entry to delete (from list_knowledge)
        project: Project name or UUID. May be omitted when `fqn` already names one — the
            `<project-uuid>::knowledge/…` form list_knowledge prints.
        superseded_by: The entry that covers this one better, if you are retiring a
            duplicate. A reader arriving on the old FQN is then told where the content
            went, instead of "no successor was recorded".

            Worth passing whenever you know it. A merge stamps this automatically, but
            merging explains only 13 of 568 deletions on this base — the ordinary case is
            a plain delete because something else says it better, and that had nowhere to
            be recorded until 2026-08-23. Leave it empty when there genuinely is no
            successor: an invented one reads as "go and find it".
    """
    project_id = await resolve_project(project or project_named_by_an_address(fqn))
    client = get_client()

    line = await measured_writer_line(client, project_id)
    try:
        result = await client.delete_knowledge(project_id, fqn, superseded_by, line=line)
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == httpx.codes.FORBIDDEN:
            # Named here rather than left to the enforcement wrapper: its 403 message sends the
            # reader to Roles & Permissions, and this one is about WHOSE draft it is, which no
            # administrator can grant away. A 404 (no such entry) and a 409 (removed while this
            # call ran) carry the server's own sentence through that wrapper.
            reason = gateway_refusal_detail(exc.response) or "you may not delete this entry"
            return f"<knowledge_error>{xml_text(reason)}</knowledge_error>"
        raise

    title = str(result.get("title") or "")
    if result.get("already_deleted"):
        # A no-op says it is one: the entry was in the trash already, and its deletion time is
        # the one it had.
        when = str(result.get("deleted_at") or "")
        named = f' "{xml_text(title)}"' if title else ""
        return (
            f'<knowledge_deleted fqn="{xml_attr(fqn)}" already="true">\n'
            f"  Already deleted{named}{f' at {xml_text(when)}' if when else ''} — nothing changed.\n"
            f"</knowledge_deleted>"
        )

    # Name WHAT was deleted, not the fqn the caller typed.
    #
    # The old answer echoed `fqn` and nothing else — the one string that is wrong when the
    # caller aims at the wrong entry, so it could never contradict them. On 2026-08-23 a peer
    # received a command with the SUCCESSOR's fqn in the target slot; executing it literally
    # would have retired a live entry of a third session, and this response would have said
    # "soft-deleted" in exactly the same words. The title is what an executor can check
    # against what they meant.
    into = str(result.get("merged_into") or "")
    into_title = str(result.get("merged_into_title") or "")
    unresolved = str(result.get("superseded_by_unresolved") or "")

    lines = [
        f'<knowledge_deleted fqn="{xml_attr(fqn)}">',
        f'  Deleted: "{xml_text(title)}"' if title else "  Deleted.",
        "  It will no longer appear in hooks or context.",
    ]
    if into:
        lines.append(
            f'  Superseded by "{xml_text(into_title)}" ({xml_text(clean_fqn(into))}) — '
            f"a reader arriving on the old fqn is now sent there.",
        )
    if unresolved:
        # Refused rather than written: a pointer to nothing reads as "go and find it".
        lines.append(
            f"  NOT recorded as superseded by {xml_text(clean_fqn(unresolved))}: no live "
            f"entry of that name exists in this project. Check the fqn and delete again, "
            f"or leave it — this entry now says no successor was recorded.",
        )
    lines.append("  To restore, use store_knowledge with the same title and type.")
    lines.append("</knowledge_deleted>")
    return "\n".join(lines)


#: How much of a body one call returns. Everything past it is reached with `offset`.
#:
#: The client refuses an oversized tool result, and it does so in TWO ways that session 0d
#: separated across 186 truncated calls, with zero overlap on a single `tool_use_id`:
#:
#:     honest refusal    100   "result (66 986 characters) exceeds maximum allowed tokens",
#:                             with the path it was saved to and what to do about it
#:     silent preview     86   the first ~2 KB, presented as the answer, saying nothing
#:
#: Neither the client version nor the tool predicts which branch a call gets. So this cap is
#: not a replacement for the client's behaviour, it is insurance against both: whatever the
#: client would have done, the tool has already decided what it sends and has said so.
#:
#: 40 000 sits under the smallest silently-truncated pull result measured on this install
#: (51 200 characters, session f2, against a largest-intact 49 276) with room for the envelope
#: around the body. Only entries that ACCUMULATE reach it — a curation history, a catalogue, a
#: chronicle — which is precisely the content this exists to protect, because it is the content
#: that grows.
KNOWLEDGE_BODY_WINDOW_CHARS = 40_000

#: How far back a window may reach for a paragraph break rather than cutting a sentence. 5 % of
#: the window: enough to find a break in ordinary prose, small enough that a body without one
#: (a table, a log, a diagram) loses almost nothing and simply gets the hard cut.
_WINDOW_SNAP_BACK = 2_000


@mcp.tool()
async def get_knowledge(
    fqn: str,
    project: str = "",
    offset: int = 0,
    draft_history: bool = False,
    find: str = "",
    max_chars: int | None = None,
) -> str:
    """Call to read the FULL text of one entry when an excerpt (from explore_entity or
    brief_me_on) is not enough. A title from `list_knowledge` is the other way in: that
    listing carries no body text at any length, so there is nothing there to be enough.

    Use this to read the content of a specific entry before merging,
    updating, or reviewing it.

    A body longer than 40 000 characters comes back one window at a time, and the response says
    so in its header before the text starts. Pass the `next_offset` it prints to continue.

    To reach a place inside a long entry without reading it: `find` returns where a text stands
    (offset and line, the offset being what `offset` takes), `max_chars` asks for a smaller
    window (0 — only the header with `content_hash` and the body's size, which is what an editor
    needs before `update_knowledge`), and a negative `offset` reads from the end. Every offset
    counts characters of the stored body, not of this answer's escaped text.

        Response size: the body is read through a WINDOW starting at `offset`, so one call
        returns a page rather than the whole entry — this repository holds a 397 KB
        changelog (audit AF-107).

    Args:
        fqn: The FQN of the entry (from list_knowledge), or a text's own address — a revision's `<entry>@<n>`
            or the head's `<entry>@head`, as a `<revision_conflict>` names it — read only from a branch whose line
            it has reached.
        project: Project name or UUID. May be omitted when `fqn` already names one — the
            `<project-uuid>::knowledge/…` form list_knowledge prints.
        offset: Where to start reading the body. Omit for the beginning. Negative counts from
            the end: offset=-3000 reads the last 3 000 characters.
        draft_history: Read the MACHINE DRAFT this entry was promoted out of, instead of the
            entry's own body. Only meaningful on an entry the `<promotion>` block reports
            drafts for; on any other entry it changes nothing. The drafts are unreviewed text
            a machine wrote — read them as provenance, never as guidance.
        find: Text to look for in the body, literally; an all-lowercase query ignores case,
            one with a capital does not (as grep_code). The answer lists the matches instead
            of the body — offset and line of each, at most 30 per call, searched from
            `offset`; continue with the `next_offset` it prints. find="## " lists the headings.
        max_chars: How many characters of the body to return from `offset`. Omit for the usual
            window; 0 returns only the header (title, tags, anchors, marks, content_hash, body
            size). A window shorter than the body is declared and ends at a paragraph break.
    """
    refusal = _read_refusal(find, max_chars)
    if refusal is not None:
        return refusal
    project_id = await resolve_project(project or project_named_by_an_address(fqn))
    client = get_client()
    # The reader's line, measured: it decides which line's review position and label come with the
    # entry (KC-2.8). The entry itself is read by identity whatever it says.
    data = await client.get_knowledge(project_id, fqn, line=await measured_line(client, project_id))

    if data.get("error"):
        return f'<knowledge_error>{xml_text(data["error"])}</knowledge_error>'
    READ_VERSIONS.remember_by_title(
        project_id, str(data.get("type") or ""), str(data.get("title") or ""),
        str(data.get("fqn") or fqn), seen_from_entry(data),
    )
    KNOWLEDGE_ORIGIN.remember(project_id, fqn, _as_list(data.get("branches")))
    read = BodyRead(offset=offset, max_chars=max_chars, find=from_xml(find))
    return _format_knowledge_entry(fqn, data, read=read, draft_history=draft_history)


def _read_refusal(find: str, max_chars: int | None) -> str | None:
    """A read whose arguments contradict each other, refused before anything is fetched."""
    if max_chars is not None and max_chars < 0:
        return (
            f"<knowledge_error>max_chars is {xml_text(str(max_chars))}: it is how many characters of the body "
            f"to return, so 0 (the header alone) or more. Nothing was read.</knowledge_error>"
        )
    if find and max_chars is not None:
        return (
            "<knowledge_error>find answers with the places a text stands, not with a window of "
            "the body, so max_chars does not apply to it — pass one of them. Nothing was "
            "read.</knowledge_error>"
        )
    return None


def _drafts(data: dict[str, Any]) -> list[dict[str, Any]]:
    """The draft rows the server sent, newest first. Empty on every entry never promoted."""
    return [d for d in (data.get("draft_history") or []) if isinstance(d, dict)]


def _promotion_lines(data: dict[str, Any], *, fqn: str, showing_drafts: bool) -> list[str]:
    """What this entry was before somebody reviewed it — AF-36's reader.

    Silent on an entry with no promotion stamp: most entries were written as knowledge, and a
    line saying "this grew out of no draft" on every read is noise that trains people to skip
    the block on the rare entry where it matters.

    NOT silent when the stamp is there and the text is not. `promoted_from_hash` has been
    written since AM-6.2 and the bodies were only captured from 2026-08-27, so an entry
    promoted before that carries a hash pointing at text nobody kept. Saying nothing there
    would be indistinguishable from "never promoted" — the exact shape this project's rule
    about unmeasurable signals forbids: an absent value must say it is absent rather than
    read as a clean zero.
    """
    promoted_at = str(data.get("promoted_at") or "")
    from_hash = str(data.get("promoted_from_hash") or "")
    drafts = _drafts(data)
    if not promoted_at and not from_hash and not drafts:
        return []

    lines = [
        "  <promotion"
        + (f' at="{xml_attr(promoted_at)}"' if promoted_at else "")
        + (f' from_hash="{xml_attr(from_hash)}"' if from_hash else "")
        + f' drafts="{len(drafts)}">',
        "    This entry is not original text: a machine wrote a draft and somebody reviewed it "
        "out of the provisional layer. What follows below is the REVIEWED text.",
    ]
    for draft in drafts:
        content = str(draft.get("content") or "")
        lines.append(
            f'    <draft content_hash="{xml_attr(str(draft.get("content_hash") or ""))}"'
            f' captured_at="{xml_attr(str(draft.get("captured_at") or ""))}"'
            f' chars="{len(content)}">'
            f"{xml_text(str(draft.get('title') or ''))}</draft>",
        )
    if drafts and not showing_drafts:
        lines.append(
            "    Read the draft text with "
            f'get_knowledge(fqn="{xml_text(clean_fqn(fqn))}", draft_history=True) — it comes '
            "back INSTEAD of the body above, through the same window. It is unreviewed "
            "machine text: provenance, not guidance.",
        )
    if from_hash and not any(str(d.get("content_hash") or "") == from_hash for d in drafts):
        # The measured half: 390 provisional entries exist and none has been promoted, so the
        # first entry to reach this branch will be one promoted before the capture existed.
        lines.append(
            "    The draft TEXT behind that hash was not kept — this entry was promoted "
            "before draft bodies were captured, and no surface can resolve the hash. Nothing "
            "is recoverable; the hash is a name for a text that no longer exists.",
        )
    lines.append("  </promotion>")
    return lines


def _draft_text(data: dict[str, Any]) -> str:
    """Every captured draft body, concatenated, newest first — what `draft_history=True` shows.

    One string rather than one element per draft, because it is then windowed by the SAME
    machinery as a body: an entry promoted three times out of long drafts would otherwise
    hand the client more characters than it accepts, which is the failure the window exists
    to prevent.
    """
    parts = []
    for draft in _drafts(data):
        head = f"{draft.get('captured_at') or ''} {draft.get('content_hash') or ''}".strip()
        parts.append(f"--- draft captured {head} ---\n{draft.get('content') or ''}")
    return "\n\n".join(parts)


def _format_knowledge_entry(
    fqn: str, data: dict[str, Any], *, read: BodyRead = WHOLE_BODY, draft_history: bool = False,
) -> str:
    """One entry, rendered whole. Pulled out of the tool body for the reason
    `_contradiction_section` was: a field computed on the server and dropped before the reader
    has happened repeatedly here, and it cannot be gated while the only way to reach the
    renderer is to stand up a gateway client.
    """
    entry_type = data.get("type", "")
    fmt = data.get("format", "markdown")
    title = data.get("title", "")
    content = data.get("content", "")
    tags = ", ".join(data.get("tags", []))
    patterns = ", ".join(data.get("affected_patterns", []))
    # Per-anchor state, keyed by the author's spelling so it lines up with the list above.
    anchor_state = {
        str(b.get("pattern", "")): b
        for b in (data.get("pattern_bindings") or [])
        if isinstance(b, dict)
    }

    # AF-82: the hash of the body you are about to read. Send it back as
    # `expected_content_hash` on update_knowledge / merge_knowledge and a write that
    # would clobber someone else's newer edit is refused instead. Absent on entries
    # written before ADR-053, and on the list path, which does not read it.
    read_hash = str(data.get("content_hash", ""))

    # The entry FOUND, not the argument: agents pass the short form the hooks print, and
    # telemetry records a delivery only by the project-scoped form (AM-2.2) — so echoing the
    # caller's spelling left half of all reads unrecorded, and the redelivery filter blind to
    # what the agent had just read (ADR-157).
    resolved_fqn = str(data.get("fqn") or fqn)
    lines = [
        f'<knowledge_entry fqn="{xml_attr(resolved_fqn)}" type="{xml_attr(entry_type)}" '
        f'format="{xml_attr(fmt)}"'
        + (f' content_hash="{xml_attr(read_hash)}"' if read_hash else "")
        + ">",
        f"  <title>{xml_text(title)}</title>",
    ]
    # RETIRED — first, above the body.
    #
    # `get_knowledge` rendered a soft-deleted entry exactly like a live one: full body, no
    # marker. The signal existed the whole way — the Cypher projects `deleted_at`, the shaper
    # sets it, the gateway schema declares it (it died there once and the comment is still in
    # that file) — and stopped at this renderer, the one an agent reads.
    #
    # It matters at the scale of the base, not the entry. Measured 2026-08-22 across 223
    # transcripts: of 467 entries an agent had ever opened, **95 (20 %) are deleted today**,
    # and 305 of 318 reads of now-deleted entries happened BEFORE the deletion. The removed
    # set is not what agents stumble onto — it is what they were using.
    #
    # Above the body, for the same reason the contradiction warning is (AF-134): a reader who
    # has taken in a decision has acted on it before a trailing footnote arrives.
    deleted_at = str(data.get("deleted_at") or "")
    if deleted_at:
        merged_into = str(data.get("merged_into") or "")
        followup = (
            f' Its content was merged into {xml_attr(clean_fqn(merged_into))}.'
            if merged_into else
            " No successor was recorded, so this may be the last copy of what it says."
        )
        lines.append(
            f'  <retired at="{xml_attr(deleted_at)}">This entry is DELETED and is no longer '
            f'delivered to anyone.{followup} Treat what follows as history, not as current '
            f'guidance.</retired>',
        )
    # KC-2.8: what knowledge review found for the reader's line — its position and label, that it
    # was replaced, or that it is not verified yet. Right after RETIRED and above the body, for the
    # reason every banner below is: a reader who has read the text has made up their mind.
    # R-KR-47: an entry a ticket's distillation wrote says it is history before the body is read.
    lines.extend(fmt_history(data, indent="  ") + fmt_uncommitted(data, indent="  "))
    lines.extend(fmt_held(data, fqn, indent="  ") + fmt_line_unmeasured(data, indent="  "))
    lines.extend(fmt_revision_text(fqn, data) + fmt_revision_conflict(data) + fmt_review(data, indent="  "))
    if tags:
        lines.append(f"  <tags>{xml_text(tags)}</tags>")
    if patterns:
        lines.append(f"  <affected_patterns>{xml_text(patterns)}</affected_patterns>")
        # An anchor that reaches nothing is why the entry did not show up where its author
        # expected it. Printed on the READ path too, because the 412 entries carrying one
        # were written before any write path could say so — this is where they get seen.
        lines.extend(
            fmt_dead_anchors(data, linked=0, patterns=list(anchor_state), indent="  "),
        )
    # AF-232, above the body for the same reason AF-134's warning is: a reader who has
    # already read the text has made up their mind about it.
    lines.extend(fmt_assembled(data, indent="  "))
    # AF-134. Above the body, never below it: this tool exists to hand over a full text, and a
    # caveat printed after 20 KB of decision record arrives after the reader has decided.
    lines.extend(fmt_contradictions(data, indent="  "))
    # AF-36. Above the body for the same reason as the four banners above it: "this text was
    # a machine draft until somebody reviewed it" changes how the body is read, and a reader
    # who has already read 20 KB has made up their mind.
    lines.extend(_promotion_lines(data, fqn=fqn, showing_drafts=draft_history))
    # The envelope REPEATS in every window, and that is the trade, not an oversight.
    #
    # About 1 400 characters here, so an eleven-window entry re-sends ~15 KB of title, tags,
    # anchors and banners. The alternative — envelope in the first window only — breaks the
    # case the envelope exists for: a reader who lands on window 78 000 of a RETIRED entry
    # would read three thousand characters of a withdrawn body before learning it was retired.
    # A window has to be self-describing or it is a fragment again, one level up. Named here
    # because the duplication is visible and the "optimisation" is obvious. (0d, on reading
    # a retired 81 KB entry through the window.)
    #
    # The envelope is charged against the window, not ignored by it.
    #
    # Third occurrence of one mistake in this codebase: a section bounded while the SUM is not.
    # It ate the MCP response, then the hook delivery (where the omission notices it produced
    # were themselves unbudgeted), and this is the surface it would reach next — an entry with
    # 85 affected_patterns and an 18-line dead-anchor report spends 5 000 characters before the
    # body starts, and a body window that ignored them would hand the client 45 000 where 50 000
    # is refused.
    #
    # AF-36: `draft_history=True` swaps WHICH text goes through the window, rather than adding
    # a second one beside it. Two windowed texts in one response would share one budget, so a
    # long draft would starve the body it is provenance for — and the reader who asked for the
    # origin text would get a truncated version of both. One window, one text, and the
    # `<promotion>` block above says which one is in it.
    windowed = _draft_text(data) if draft_history else content
    resume_args = ", draft_history=True" if draft_history else ""
    if draft_history and not windowed:
        lines.append(
            "  <draft_texts>No draft text is stored for this entry, so draft_history=True has "
            "nothing to show. The body below is the entry's own text.</draft_texts>",
        )
        windowed = content
        resume_args = ""
    elif draft_history:
        lines.append(
            "  <draft_texts>What follows is the UNREVIEWED machine draft this entry was "
            "promoted out of, NOT the entry's own body. Read it as provenance. Call "
            "get_knowledge without draft_history to read the entry itself.</draft_texts>",
        )
    lines.extend(_body_lines(fqn, windowed, read, sum(len(x) + 1 for x in lines), resume_args))
    lines.append("</knowledge_entry>")
    return "\n".join(lines)


def _body_lines(fqn: str, content: str, read: BodyRead, spent: int, resume_args: str) -> list[str]:
    """What of the text goes into this answer: matches, nothing, or a window of it.

    ``spent`` is what the envelope above already costs; the window carries at most the rest of
    the budget, and at most ``read.max_chars`` when the caller asked for fewer.
    """
    start = resolve_offset(read.offset, len(content))
    if read.find:
        return _find_lines(fqn, content, read.find, start, resume_args)
    if read.max_chars == 0:
        return [_omitted_line(fqn, len(content), resume_args)]
    room = max(1_000, KNOWLEDGE_BODY_WINDOW_CHARS - spent)
    if read.max_chars is None or read.max_chars >= room:
        return _body_window_lines(fqn, content, _Span(start, room), resume_args)
    asked = _Span(
        start, read.max_chars,
        f"The window is this wide because max_chars asked for at most "
        f"{xml_text(str(read.max_chars))}.",
    )
    return _body_window_lines(fqn, content, asked, resume_args)


def _attrs(values: dict[str, object]) -> str:
    """Attributes, each value escaped; a ``None`` value is left out rather than printed."""
    return "".join(f' {name}="{xml_attr(str(v))}"' for name, v in values.items() if v is not None)


def _omitted_line(fqn: str, total: int, resume_args: str) -> str:
    """`max_chars=0`: the header was the whole request — say the body's size and the ways in."""
    address = xml_text(clean_fqn(fqn))
    return (
        f"  <body_omitted{_attrs({'chars': total})}>The body ({xml_text(str(total))} characters) "
        f"is not in this answer: max_chars=0 asks for the header alone. Read it with "
        f'get_knowledge(fqn="{address}"{xml_text(resume_args)}), its end with offset=-3000, or search it '
        f'with find="…".</body_omitted>'
    )


def _find_lines(fqn: str, content: str, query: str, start: int, resume_args: str) -> list[str]:
    """The places ``query`` stands from ``start``, in place of the body."""
    found = find_in_body(content, query, start)
    searched = xml_text(str(max(0, len(content) - start)))
    head = "  <body_matches" + _attrs({
        "find": query, "case": "sensitive" if found.case_sensitive else "insensitive",
        "from": start, "of": len(content), "total": found.total, "shown": len(found.shown),
        "next_offset": found.next_offset,
    }) + ">"
    if not found.total:
        return [
            f"{head}0 matches of this text in the {searched} characters searched (offset "
            f"{xml_text(str(start))} to the end).</body_matches>",
        ]
    more = (
        f' More follow: get_knowledge(fqn="{xml_text(clean_fqn(fqn))}"{xml_text(resume_args)}, '
        f'find="{xml_text(query)}", offset={xml_text(str(found.next_offset))}).'
        if found.next_offset is not None else ""
    )
    lines = [
        f"{head}{xml_text(str(found.total))} matches in the {searched} characters searched from "
        f"offset {xml_text(str(start))}; each is shown with its offset — the number offset "
        f"takes.{more}",
    ]
    lines.extend(
        f"    <match{_attrs({'offset': m.offset, 'line_from': m.line_from})}>{xml_text(m.line)}</match>"
        for m in found.shown
    )
    lines.append("  </body_matches>")
    return lines


def _window_end(content: str, start: int, room: int) -> int:
    """Where a window of at most ``room`` characters from ``start`` stops. Characters — the unit
    both delivery channels count.

    The push channel's cliff was measured to be a character count (312 persisted deliveries;
    the character threshold agreed to within five across ASCII and Cyrillic while the byte
    threshold differed by 2 800). The pull channel was first reported at 51 200 = 50 x 1024,
    which reads like a byte constant, and a4 asked whether it had been separated. Session 0d
    separated it from the SUCCESS side:

        chars     bytes   bytes/char    outcome
        49 445   49 733        1.006    arrived whole
        49 276   72 038        1.462    arrived whole   <- 72 KB of bytes, delivered
        46 724   69 450        1.486    arrived whole
        45 521   68 241        1.499    arrived whole

    Four readings above 51 200 BYTES and below 50 000 CHARACTERS all arrived; no counterexample.
    So both channels count characters, five times apart in value.

    A byte bound was briefly added here as insurance while the unit was unknown, and removed
    once it was known: on a Russian body it halved the window, which costs an extra call on
    exactly the accumulating entries this exists to serve. Insurance against an unknown is
    cheap; insurance against a measured fact is a tax.

    Worth keeping as method, from 0d: the boundary is cheaper to find from the side of the
    deliveries that SUCCEEDED — there are two orders of magnitude more of them, and the
    separating input turns up on its own.
    """
    hard = min(len(content), start + room)
    if hard >= len(content):
        return hard
    # Prefer a paragraph boundary, so a window read ON ITS OWN is readable.
    #
    # Measured on this base's longest entry (406 702 characters, ten cuts): none landed inside
    # a fenced code block or a table row — a prediction f2 declared and it failed — but ALL TEN
    # cut a sentence in half. That is the same reader 0d's repeated envelope exists for: the one
    # who opens one window from the middle rather than reading eleven in a row.
    #
    # Bounded look-back, because an unbounded search for a blank line could shorten a window to
    # almost nothing on a body with no paragraph breaks — a table, a log, a diagram. And never
    # more than half the window: a window of a few hundred characters asked for with max_chars
    # would otherwise shrink to the two after a blank line near its start.
    snapped = content.rfind("\n\n", max(start + 1, hard - min(_WINDOW_SNAP_BACK, room // 2)), hard)
    return snapped + 2 if snapped > start else hard


#: Why a window is shorter than the body, when the budget is the reason — said in the notice.
_BUDGET_REASON = (
    "The window exists because a whole body this long is refused or silently clipped by the "
    "client, which would leave you holding a fragment that reads like the entry."
)


@dataclass(frozen=True)
class _Span:
    """Where a window starts, how many characters it may carry, and why it is that wide."""

    start: int
    room: int
    reason: str = _BUDGET_REASON


def _body_window_lines(
    fqn: str, content: str, span: _Span, resume_args: str = "",
) -> list[str]:
    """The body, and — when it does not all fit — what is missing and how to reach it.

    The notice goes BEFORE the text, not after. This install's client truncates an oversized
    result in one of two ways and neither is predictable per call, so a "there is more" line at
    the END is exactly the line that gets cut. The same lesson the hook's omission notices
    taught one level up: a statement about a loss has to sit where the loss has not happened yet.

    Whole bodies are untouched and unannotated — an entry that fits must read exactly as it did
    before, or every reader learns to skip a header that is usually noise.
    """
    total = len(content)
    start = span.start
    if start == 0 and total <= span.room:
        return [f"  <content>{xml_text(content)}</content>"]

    if start >= total:
        return [
            f'  <body_window from="{start}" of="{total}">This entry ends at character {total}; '
            f"there is nothing at offset {start}.</body_window>",
        ]

    end = _window_end(content, start, span.room)
    more = total - end
    # `next_offset` only where there IS a next one. Printing it on the last window contradicts
    # the sentence beside it, and a reader who trusts the attribute over the prose spends a call
    # to be told the entry ended — found by the test for the last window.
    notice = (
        f'  <body_window from="{start}" to="{end}" of="{total}"'
        + (f' next_offset="{end}"' if more else "")
        + ">"
        f"This entry is {total} characters and this call returns {end - start} of them, "
        f"starting at {start}. "
        + (
            f"{more} characters follow — read them with "
            f'get_knowledge(fqn="{xml_text(clean_fqn(fqn))}"{resume_args}, offset={end}). '
            if more
            else "This is the last window. "
        )
        + span.reason
        + "</body_window>"
    )
    return [notice, f"  <content>{xml_text(content[start:end])}</content>"]


def _partial_match_attr(data: dict[str, Any]) -> str:
    """``partial_total`` as an attribute, when the server sent one."""
    partial = int(data.get("partial_total") or 0)
    return f' partial_total="{partial}"' if partial else ""


def _out_of_scope(data: dict[str, object]) -> dict[str, object] | None:
    """The producer's verdict that this filter DOES match, outside the reader's branches."""
    scoped = data.get("out_of_scope")
    return scoped if isinstance(scoped, dict) and int(cast("Any", scoped.get("total") or 0)) else None


def _out_of_scope_hint(data: dict[str, object]) -> str:
    """Name the branches that hold what this filter matched, and how to read them.

    Carried as its own sentence rather than folded into the "elsewhere" clause because it
    fires in cases that clause does not: a filter whose word appears in no body and no tag
    still renders nothing today, and that silence is exactly where the false statement did
    its damage. Measured by session f2 across the transcripts: 27 % of agents who meet an
    empty listing go and run `git rev-parse --abbrev-ref HEAD` — they already suspect the
    branch, with nothing in the answer to suggest it.
    """
    scoped = _out_of_scope(data)
    if scoped is None:
        return ""
    total = int(cast("Any", scoped.get("total") or 0))
    raw = scoped.get("branches")
    names = [str(b) for b in raw if str(b)] if isinstance(raw, list) else []
    shown = ", ".join(xml_text(n) for n in names)
    every = int(cast("Any", scoped.get("branches_total") or len(names)))
    more = f" and {every - len(names)} more" if every > len(names) else ""
    where = f" on {shown}{more}" if names else " on other branches"
    # Agreement on every clause, not just the noun. One match is the COMMON case for a rare
    # word — the very case this sentence exists for — so "1 entry DO match … were excluded …
    # returns them" would be the reading most people get, in the line that leads the answer.
    one = total == 1
    return (
        f' {total} {"entry" if one else "entries"} {"DOES" if one else "DO"} match this '
        f'filter{where}, and {"was" if one else "were"} excluded because you are reading one '
        f'branch. list_knowledge(all_branches=True) returns {"it" if one else "them"}.'
    ) + _unproven_hint(scoped)


def _unproven_hint(scoped: dict[str, Any]) -> str:
    """Name the hiding branches whose merge into the default nobody could prove (ADR-061 amendment
    2026-10-28) — the one hidden case a reader can resolve by moving the knowledge."""
    raw = scoped.get("unproven")
    names = [str(b) for b in raw if str(b)] if isinstance(raw, list) else []
    if not names:
        return ""
    one = len(names) == 1
    return (
        f" {', '.join(xml_text(n) for n in names)} {'is' if one else 'are'} in the default branch by "
        f"{'its' if one else 'their'} tip, but Council never saw {'it' if one else 'them'} carry a commit "
        "the default lacked, so the merge cannot be proven: a fast-forward made before any branch pass "
        "saw the work, or a branch with no work of its own yet. If the knowledge belongs here, move it: "
        "update_knowledge(fqn, move_to_current_branch=True)."
    )


def _word_hits_hint(data: dict[str, object]) -> str:
    """Name the word that HAS a hit, and the ones that have none.

    `partial_total` alone tells a searcher how big the union is and leaves them to guess which
    word to narrow to. Measured across 35 real retries after an empty listing, scored on
    whether the search ENDED IN AN OPENED ENTRY rather than on whether rows came back:

        narrowed to their OWN words (n=14)   opened an entry  7 %   second zero 36 %
        picked a DIFFERENT word     (n=21)   opened an entry 10 %   second zero 19 %

    and the hint advised narrowing. The first version of this number said "a second zero
    46 % against 23 %"; it was retracted by its own author because a non-empty page is not
    a found entry — two of the four retries it scored as successes went on searching. The
    ORDERING survived both scorings, which is what this hint acts on; the magnitude did not.

    The mechanism, from the case taken apart by hand: `Short-FQN canonicalisation`,
    `partial_total=1`. The agent narrowed to `Short-FQN` — the rarer-LOOKING word, exactly what
    this base's own measurements say agents choose — and got nothing, because the one entry
    matched `canonicalisation`. Naming the hit removes the guess; naming the miss tells them
    their main word is unknown here, which today they cannot learn at all.
    """
    raw_hits = data.get("word_hits")
    raw_list = raw_hits if isinstance(raw_hits, list) else []
    hits = [h for h in raw_list if isinstance(h, dict) and h.get("word")]
    if len(hits) < 2:
        return ""
    with_hits = [h for h in hits if int(h.get("entries") or 0) > 0]
    without = [str(h["word"]) for h in hits if not int(h.get("entries") or 0)]
    if not with_hits:
        return " None of your words appears in any title on its own either."
    named = ", ".join(f'`{h["word"]}` ({h["entries"]})' for h in with_hits)
    miss = f"; `{'`, `'.join(without)}` matches none" if without else ""
    return f" The hit is on {named}{miss}."


def _partial_match_hint(data: dict[str, Any]) -> str:
    """Why a multi-word title filter came back empty, and what to do next (AF-30).

    An empty listing is the answer an agent is most likely to misread: this tool is the first
    call of a KB-first turn, so "no matching entries" gets taken for "the project knows
    nothing about this" and the agent goes off to build a parallel to something that already
    exists. Since a multi-word filter now requires EVERY word, honest emptiness got more
    common — so the reason travels with it.

    The words and the loose count both come from the server. Re-splitting the query here
    would put a second expansion implementation in a second service, and the two would
    eventually describe different questions to the same caller.
    """
    partial = int(data.get("partial_total") or 0)
    words = [str(w) for w in data.get("name_words") or []]
    if not partial or len(words) < 2:
        return ""
    return (
        f" A title must contain every word: {', '.join(words)}."
        f" {partial} entr{'y' if partial == 1 else 'ies'} match at least one of them —"
        f" search a single word, or filter by tags, if that is what you meant."
    )


@mcp.tool()
async def list_knowledge(
    project: str | None = None,
    type: str | None = None,
    name_match: str = "",
    tags: str | list[str] | None = None,
    tags_all: str | list[str] | None = None,
    since: str = "",
    limit: int = 50,
    offset: int = 0,
    all_branches: bool = False,
    repo: str = "",
    include_drafts: bool = False,
    include_history: bool = False,
    line_unmeasured: bool = False,
) -> str:
    """Call to check what the project already knows about a topic BEFORE storing new knowledge or re-deriving facts.
    Returns entries filtered by type, name, or tags.

    Filters (all optional, AND-combined). Use these to avoid scrolling
    through the whole base — the unfiltered set easily exceeds 100 KB.

        Response size: `limit` entries, each one a title, fqn, type, tags and branches.
        No body text, at any length — open an entry with `get_knowledge(fqn)`. The surfaces
        that quote an opening are `explore_entity` and `brief_me_on`, which do it for a few
        entries about ONE subject; a page of fifty openings would be the flood that the
        delivery budget exists to hold back, not a cheaper way to read.
        `limit=0` is deliberately unbounded and is the one way to make this answer
        arbitrarily large — it exists for a caller sweeping the base, and the caller
        asking for it is choosing the size knowingly (audit AF-107).

    Args:
        project: Project name or UUID. Omit to see available projects.
        type: One of "decision", "diagram", "note", "changelog".
        name_match: Case-insensitive match on the title. One word matches as a
            substring, and also matches its known spellings — `k8s` finds an entry
            titled `kubernetes`, `cfg` finds `config`.
            SEVERAL words are read as a conjunction: every word must appear in the
            title, in any order. `response budget` therefore returns entries about
            the response budget, not every entry about budgets. When nothing matches
            all of them, the answer says how many matched some — that is a hint to
            narrow the query, not a claim that the project knows nothing.
        tags: Tags — list, JSON string, or comma-separated, as store_knowledge takes them.
            E.g. ["arch", "hooks"] or "arch, hooks". Any-of match against whole entry tags.
        tags_all: Tags that must ALL be on the entry — list, JSON string, or comma-separated, as `tags`.
            E.g. "defect, defect-status-open" lists the open defects, where `tags` would list every
            defect. Given with `tags`, an entry must satisfy both. When no entry carries them together,
            the answer says how many carry each one apart.
        since: ISO-8601 timestamp (e.g. "2026-04-01"); created_at >= since.
        limit: Page size (default 50, set 0 for unbounded).
        offset: Skip N entries for pagination.
        all_branches: Read EVERY branch instead of your own line of development —
            the view for surveying a project rather than working on it.
            There is no way to NAME a branch, and that is deliberate: yours is
            MEASURED from the working tree (`git rev-parse --abbrev-ref HEAD`,
            run there by the hook), because a branch stated from memory was
            measured wrong nine times in ten. By default you see your own line —
            your branch, whatever it was cut from, and anything merged into
            those; where nothing could be measured you get the default-branch
            view, which is what a reader without a branch has always been given.
            Ask for `all_branches` deliberately: "I want everything" and "nobody
            knows where I am" are different requests, and only the first is a
            choice. Every entry names its branch either way.
        repo: Repository NAME or id, when the project has several and the
            branch should be read in exactly one of them. A branch NAME is not
            an identity: two repositories of one project routinely both have
            `main` (ADR-046), so without this a name is read in every repository
            that has one by it — which serves another repository's private
            knowledge to a reader who is not in it.
        include_drafts: Also show machine-written entries nobody has reviewed
            (AM-6.1) — the drafts automatic capture and the history seed produce.
            They are NOT knowledge: each is a proposal assembled from a merge
            request, and it says so. Ask for them when you are reviewing the
            queue, not when you are looking something up.
            Promoting one needs no separate call: `store_knowledge` with the
            same title, carrying the body you actually stand behind, turns the
            draft into trusted knowledge and keeps where it came from.
        include_history: Also list the entries a ticket's distillation wrote.
            They are left out by default: each is the history of one ticket —
            what was asked and done then — not how the code works now. The
            answer says how many it left out (`ticket_history_hidden`); ask for
            them when the ticket's story is what you need, and read one with
            `get_knowledge(fqn)`.
        line_unmeasured: Only the entries written by a session whose branch Council
            did not measure — placed as knowledge of the project and marked
            [BRANCH NOT MEASURED], so seen more widely than they may hold — and,
            among them, the ones HELD (saved, not delivered) until their branch is
            established, marked [HELD]. Ask for it to find what may need moving.

    Each entry reports the branches it is anchored on. An entry with no
    ``<branches>`` is bound to none, which means everyone sees it — that is the
    shape knowledge had before branches existed, not a missing value. Read the
    element before proposing a merge: joining entries that different readers can
    see is refused by graph-service, and the refusal is easier to understand than
    to discover.
    """
    project_id = await resolve_project(project)
    repo_id = await resolve_repo(project_id, repo)
    client = get_client()
    tag_list = _to_list(tags, if_omitted=FILTER_NOT_APPLIED) or None
    data = await client.list_knowledge(
        project_id,
        entry_type=type,
        name_match=name_match,
        tags=tag_list,
        tags_all=_to_list(tags_all, if_omitted=FILTER_NOT_APPLIED) or None,
        since=since,
        limit=limit,
        offset=offset,
        # Measured, not asked for — the same source the write path uses. A read that
        # cannot be placed falls back to the base layer rather than refusing: narrower
        # than the truth, never wrong, and the caller can widen with `all_branches`.
        line=await read_line(client, project_id, repo_id, all_branches=all_branches),
        include_drafts=include_drafts,
        # CD-1: the history of a ticket is not listed unless asked for; the answer counts it.
        exclude_ticket_history=not include_history, line_unmeasured=line_unmeasured,
    )
    return _format_knowledge_list(data, offset=offset, include_drafts=include_drafts)


def _similarity_blind_spot(query_text: str, model: EmbeddingModel | None = None) -> list[str]:
    """What the duplicate check could not have reached, said where the check is read.

    `similar_entries` and `likely_duplicates` are the SAME vector search `ask_question` runs, and
    the knowledge collection's model is registered for one writing system. `ask_question` declares
    that limit in its own answer (`rag_service.evidence_answer.language_limit_note`); this surface
    did not, and it is the surface where the consequence lands: an author shown a clean list
    concludes there is no duplicate and writes one.

    ## The mechanism, and the wording this got wrong first

    Two sessions caught the same overclaim independently, and the project's own measurement
    settles it (AF-260, `knowledge/decision/803d0ce3…`, one entry ranked out of 1018):

        question in the entry's own script      rank   14
        the same question in the other script   rank  976

    So the model **does** represent the other script — what fails is the CROSSING, which ranks far
    below any practical result limit. "Cannot match in either direction" was stronger than both the
    measurement and the registry comment it was built from, and it predicts the wrong thing on the
    day someone raises `limit` or lowers the floor: it says looking deeper is pointless, and the
    measurement says the entry is down there at 976.

    No rank number is printed. It belongs to `bge-small-en-v1.5` and would quietly become a claim
    about a model nobody measured the moment the registry changes; the sentence states the shape
    and the code comment holds the figures.

    ## The other half

    The boundary cuts BOTH ways, which the first version of this also missed: an English entry's
    duplicate check is exactly as blind to a Russian duplicate. Warning only the unrepresented
    author reads as "English writers are safe" — a cross-surface test derived from the sibling
    caught that within a minute of it being written.

    Rendered **whether or not the list came back empty**, and the empty case is the important
    one: an empty list is the exact input that reads as "nothing like this exists". The facts come
    from the shared model registry rather than from prose here, so a model change cannot leave
    this sentence describing the old one.

    ``model`` is the model that answered the duplicate search (ADR-199) — during a move between
    models it is not the one the registry names. Without one (no answer, or a name this build does
    not declare) the registry's is described, which is what the search would have used before
    generations existed.
    """
    model = model or model_for(KNOWLEDGE_COLLECTION)
    written_in = script_of(query_text)
    unrepresented = bool(written_in) and written_in != "mixed" and not model.represents(written_in)
    if not unrepresented and not model.represents_one_script:
        return []
    covered = ", ".join(sorted(model.scripts))
    opening = (
        f"This entry is written in {xml_text(written_in)} script and the duplicate check above runs on "
        f"an index built by {xml_text(model.name)}, registered for {xml_text(covered)}."
        if unrepresented
        else (
            f"The duplicate check above runs on an index built by {xml_text(model.name)}, registered "
            f"for {xml_text(covered)} script, while entries in this base may be written in another."
        )
    )
    return [
        f'  <similarity_blind_spot script="{xml_attr(written_in or "none")}" '
        f'index_covers="{xml_attr(covered)}">'
        f"{opening} Matching ACROSS that boundary is not impossible — it ranks far below any "
        f"practical result limit, measured on this base — so a short or empty list above is a "
        f"limit of the crossing, NOT evidence that no entry on this subject exists. A duplicate "
        f"written in another script would rank too low to appear here. Tags are compared whole "
        f"in any alphabet, so list_knowledge(tags=...) with this entry's tags lists the entries "
        f"in another script that share one of them — and none that do not."
        f"</similarity_blind_spot>",
    ]


def _ticket_history_left_out(data: dict[str, Any]) -> tuple[str, str]:
    """What the listing says about the ticket histories it left out (CD-1): an attribute for whoever
    reads the header, and the sentence for the reader — how many, that they are history, and how to
    list them. Both empty when none was left out: a caller who asked for history sees nothing new.

    Left out because a ticket's history is rarely what a search wants: of 1 708 history titles this
    listing showed agents on keycloak-bench, 4 were opened (`knowledge/note/1635132d283a4998b1b42301b36887d4`).
    """
    hidden = int(cast("Any", data.get("ticket_history_hidden") or 0))
    if not hidden:
        return "", ""
    one = hidden == 1
    return (
        f' ticket_history_hidden="{hidden}"',
        f"{hidden} {'entry' if one else 'entries'} distilled from tickets {'matches' if one else 'match'}"
        f" this filter and {'is' if one else 'are'} not listed — History, not how the code works now."
        f" list_knowledge(..., include_history=True) lists {'it' if one else 'them'}.",
    )


def _scope_hints(data: dict[str, Any]) -> str:
    """An empty page's account of the reader's branch scope: what it hid (`_out_of_scope_hint`) and what it read
    whole rather than as of the reader's commit (`_cutoff_unknown`)."""
    cutoff = _cutoff_unknown(data)[1]
    return _out_of_scope_hint(data) + (f"\n{cutoff}" if cutoff else "")


def _cutoff_unknown(data: dict[str, Any]) -> tuple[str, str]:
    """What the listing says when some line of the reader's scope could not be read as of the reader's fork
    or base (ADR-233) and was read whole: an attribute for whoever reads the header, and the server's reason
    for the reader. Both empty when every line was cut, or none needed to be."""
    reason = str(data.get("cutoff_unknown") or "")
    if not reason:
        return "", ""
    return (
        ' cutoff_unknown="true"',
        "  <cutoff_unknown>Part of your view is read whole rather than as of the commit you stand on, so it "
        f"may show knowledge written after your branch was cut: {xml_text(reason)}</cutoff_unknown>",
    )


def _empty_page_opening(handed: int, retired: int, history_told: str) -> str:
    """The first sentence of an empty page, which must not be refuted by the answer it opens: entries a
    tag carries lead when there are any, then the ticket histories left out, and "nothing matches" only
    when neither is there."""
    if handed:
        lead = (
            f"{handed} {'entry is' if handed == 1 else 'entries are'} listed below, carried "
            f"by a TAG rather than by the title filter."
        )
        return f"{lead} {history_told}" if history_told else lead
    if history_told:
        return f"{history_told} No other {'LIVE ' if retired else ''}entry matches."
    return "No LIVE entries match." if retired else "No matching entries."


def _branch_scope_lines(hidden_by_branch: int, data: dict[str, Any]) -> list[str]:
    """A full page's account of the reader's branch scope: that it hid part of the filter's matches, and that part
    of it is read whole rather than as of the reader's commit (`_cutoff_unknown`).

    On an EMPTY page this is carried by `_scope_hints`, which names the branches. A FULL page had
    nothing at all: the reader holds rows, believes they are the base, and is never told the view is
    partial.
    """
    cutoff = [_cutoff_unknown(data)[1]] if _cutoff_unknown(data)[1] else []
    if not hidden_by_branch:
        return cutoff
    one = hidden_by_branch == 1
    return cutoff + [
        f'  <branch_scope>{hidden_by_branch} further '
        f'{"entry lives" if one else "entries live"} on branches you are not reading, '
        f'and {"is" if one else "are"} not in this listing — so its `total` is the size '
        f'of your VIEW, not of the base. list_knowledge(all_branches=True) includes '
        f'{"it" if one else "them"}.</branch_scope>',
    ]


def _format_knowledge_list(
    data: dict[str, Any], *, offset: int = 0, include_drafts: bool = False,
) -> str:
    """The listing, rendered. Extracted alongside `_format_knowledge_entry` and for the same
    reason: the badges beside a title are a computed signal, and a signal with no reachable
    renderer is the defect this file keeps being fixed for.
    """
    entries = data.get("entries", [])
    total = int(data.get("total", 0))
    has_more = bool(data.get("has_more", False))

    retired = int(data.get("deleted_matches") or 0)
    _scoped = _out_of_scope(data)
    hidden_by_branch = int(cast("Any", _scoped.get("total") or 0)) if _scoped else 0

    if not entries:
        # Says which surface was asked, so "no drafts" and "no knowledge" stay apart.
        scope = ' scope="drafts+knowledge"' if include_drafts else ""
        # An EMPTY page is where a hidden match does the most damage, and where the first
        # version of this attribute did not reach: the header carrying it is built below,
        # after an early return. "No matching entries" beside a retired entry that matches
        # exactly is not an incomplete answer, it is a false one — and it is the reading an
        # agent acts on. Found by session 0d searching a distinctive token from the title of
        # an entry they had just retired, and being told nothing existed.
        retired_note = (
            f" {retired} retired "
            + ("entry matches this filter — nothing live does. Read it with "
               "get_knowledge(fqn) if you know the fqn; it says it is retired and where "
               "its content went."
               if retired == 1
               else "entries match this filter — nothing live does. Read them with "
               "get_knowledge(fqn); each says it is retired and where its content went.")
            if retired else ""
        )
        # An empty title filter is 29 % of everything this surface answers (122 of 414 real
        # listings), and until now it said four words and stopped. The commonest filter word
        # in this project — `agentmemory`, typed 36 times — matches no TITLE and appears in 27
        # bodies and 10 tag sets, so the wall was standing on top of a full shelf. Twenty-seven
        # of those 36 times the agent dropped the filter and went looking elsewhere.
        in_bodies = int(cast("Any", data.get("word_in_bodies") or 0))
        named_tags = [
            t for t in (data.get("word_in_tags") or []) if isinstance(t, dict) and t.get("tag")
        ]
        elsewhere = ""
        if in_bodies or named_tags:
            parts = []
            if in_bodies:
                parts.append(f"{in_bodies} entries contain it in their BODY")
            # The tags are NAMED, never counted. A count sends the reader to invent a value,
            # and the value they invent is the word they typed — which is precisely the one
            # that matched nothing. Found by session f2 following this line's own advice.
            tag_list = ", ".join(
                f'{t.get("tag")} ({t.get("entries")})' for t in named_tags
            )
            if named_tags:
                parts.append(f"these TAGS carry it: {tag_list}")
            # "that phrase", not "that word", when more than one word was typed — and it is
            # not pedantry. On a multi-word filter this sentence stands beside `partial_total`,
            # which counts entries matching ANY of the words: `response budget` gives 14 there
            # and 10 here, two true numbers about two different questions, adjacent, with
            # nothing saying so. That is the same producer/consumer mismatch this line has
            # already produced twice tonight, this time between two lines of one answer.
            typed = str(cast("Any", data.get("name_match") or "")).strip()
            subject = "that whole phrase" if len(typed.split()) > 1 else "that word"
            # "no title HERE carries it" when the reader is scoped to a branch and titles
            # carrying it exist on another one. The unqualified sentence is FALSE there, and
            # falseness is a different failure from unhelpfulness: a bad suggestion costs a
            # retry, a wrong answer ends the search, because the reader now believes the thing
            # does not exist. Reproduced independently by sessions 0d and f2 on
            # `name_match="verbatim"`: two live entries carry it in their titles, on
            # `research/associative-memory`, and the unqualified sentence denied both. How
            # MANY words this was false about is a separate measurement whose first figure its
            # own author withdrew within the hour — so no count is quoted here. The
            # reproduction is the justification, and it needs no count: one false answer about
            # the base is the defect.
            scoped = _out_of_scope(data)
            here = " on the branches you are reading" if scoped else ""
            elsewhere = (
                f" This filter reads TITLES only, and no title{here} carries {subject} — but "
                + "; and ".join(parts)
                + ". ask_question reads bodies."
            )
        # Handed over, not recommended. A hint to a searcher is taken one time in six on this
        # exact surface, and one time in five the searcher goes and WRITES the entry that was
        # lying beside them. So the entries come back inside the same answer, labelled — the
        # decision stays with the reader and no turn is spent on advice.
        by_tag = [
            e for e in (data.get("entries_by_tag") or []) if isinstance(e, dict) and e.get("fqn")
        ]
        if by_tag:
            # `<by_tag_entry>`, not `<entry>` — a different thing gets a different name.
            #
            # Telemetry's `_knowledge_list_result` counts occurrences of `<entry` in the
            # rendered text to record how many entries a call returned. Reusing the tag would
            # make an empty listing that hands over five tagged entries report as five FOUND,
            # so the "came back empty" column would stop counting the very case this handover
            # exists for — the same `empty` / `entries` confusion recorded two functions below
            # it in that file, which once showed a confident 0/N for a tool that answered
            # empty on every fresh task.
            #
            # Renaming the element rather than teaching the counter a special case: a counter
            # that has to know about exceptions is a registry, and the next element added here
            # would not be in it.
            lines = [
                f'  <by_tag_entry type="{xml_attr(str(e.get("type") or ""))}">'
                f'<title>{xml_text(e.get("title") or "")}</title>'
                f'<fqn>{xml_text(e.get("fqn") or "")}</fqn></by_tag_entry>'
                for e in by_tag
            ]
            elsewhere += (
                f'\n  <by_tag count="{len(by_tag)}">These did NOT match the title filter — '
                "they carry the word as a tag, and are here so the answer costs no second "
                "turn.</by_tag>\n" + "\n".join(lines) + "\n"
            )
        # The opening sentence must not be refuted by the answer it opens.
        #
        # It used to read "No matching entries." and then, two clauses later, hand back real
        # entries carried by a tag — the same shape this base spent the day measuring in
        # knowledge bodies (verdict first, its refutation below), now in a tool result.
        # Session 0d found it live: `count="0" total="0"` with two `<by_tag_entry>` in the
        # body, opening with a negative that reads finished.
        #
        # No frequency is quoted, on purpose. The two figures reached for here — "40 % of empty
        # answers contradict themselves" and "48 % of searchers leave after an empty answer" —
        # were both withdrawn by their author within the hour: the first was a projection over
        # historical vocabulary reported as an observation, and the second was measured on
        # answers whose bodies were EMPTY, where there was nothing to leave. The reproduction
        # is two calls and needs no count. A defect of existence does not shrink because it
        # recurs less often, and a number attached to one invites a negotiation about size.
        #
        # `count` and `total` keep meaning what they have always meant — how many entries
        # matched the FILTER — because a caller computing pagination from them must not get a
        # number that silently includes a handover. The delivery gets its own attribute, and
        # the prose leads with what IS here.
        handed = len(by_tag)
        history_attr, history_told = _ticket_history_left_out(data)
        opening = _empty_page_opening(handed, retired, history_told)
        return (
            f'<knowledge count="0" total="{total}"{scope}'
            + (f' handed_over="{handed}"' if handed else "")
            + (f' deleted_matches="{retired}"' if retired else "")
            + f"{history_attr}{_partial_match_attr(data)}{_cutoff_unknown(data)[0]}>"
            + opening
            # Early, because it corrects the answer rather than adding to it: everything
            # below explains an emptiness that, in this case, is an artifact of scope.
            + _scope_hints(data)
            + out_of_script_hint(data)
            + tag_filter_hints(data, page_has_rows=False)
            + elsewhere
            + retired_note
            + f"{_partial_match_hint(data)}{_word_hits_hint(data)}</knowledge>"
        )

    shown = len(entries)
    next_offset = offset + shown if has_more else None
    # What the order MEANS, said out loud — because it is not what a reader assumes.
    #
    # `list_knowledge` orders by `k.updated_at DESC`. It is a filter, not a search: nothing
    # scores how well an entry answers the words that were typed, so the first row is the one
    # edited most recently among the matches and nothing more.
    #
    # A reader who takes the top of a twenty-row list as "the best match" is reading a
    # recency list as a relevance list, and nothing on the surface says otherwise. Measured
    # by session f2 across 225 transcripts, this is the surface agents actually use: 410
    # calls to `list_knowledge(name_match=...)` against 31 to `ask_question`, and 75 % of
    # those filters are a single ordinary word. So this ambiguity is not a corner — it is
    # where most of the traffic goes.
    #
    # Stated rather than fixed: a better order would need a signal measured on THIS surface,
    # and there is none yet. Saying what the order is costs nothing and stops the misreading
    # today; a ranking invented tonight would be the guess this base keeps refusing.
    order_note = (
        " Ordered by last edit, NOT by how well an entry matches — this is a filter, and "
        "nothing here scores relevance."
        if shown > 1 else ""
    )
    pagination_attrs = (
        f'shown="{shown}" total="{total}" offset="{offset}"'
        + (f' next_offset="{next_offset}"' if next_offset is not None else "")
        # Appended AFTER the pagination attributes, not among them: a sibling gate asserts
        # that quartet as one contiguous string, and an attribute inserted in the middle
        # breaks a check about something else entirely.
        + ' order="updated_at desc"'
        # Retired entries matching this filter.
        #
        # A listing excludes deleted entries, so a searcher looking for what WAS the answer
        # sees a result that is not empty and is silently short. Measured across 223
        # transcripts: 20 % of everything agents have ever opened is deleted today, and 305
        # of 318 reads of now-deleted entries happened BEFORE the deletion — the half-
        # remembered entry someone is searching for is disproportionately in that set.
        #
        # A count, not the bodies: `include_deleted=true` fetches them, and `get_knowledge`
        # renders each with its retirement marker and its successor when one was recorded.
        + (f' deleted_matches="{retired}"' if retired else "")
        # Entries this filter matches that the reader's branch scope hides.
        #
        # On an EMPTY page this is carried by `_out_of_scope_hint`, which names the branches
        # and tells the reader where to look. A FULL page had nothing at all: the reader is
        # holding rows, believes they are the base, and is never told the view is partial.
        #
        # On the header, so a caller computing anything from `total` can see that `total`
        # answers a narrower question than they assume — a line in the body would be read by
        # a human and skipped by everything else.
        + (f' outside_branch_scope="{hidden_by_branch}"' if hidden_by_branch else "")
        # Same reasoning as the attribute above, on the alphabet axis instead of the branch
        # axis: a caller reading `total` as the size of the base must be able to see, without
        # reading prose, that the filter could not address part of it.
        + (
            f' titles_out_of_script="{out_of_script_count(data)}"'
            if out_of_script_count(data) else ""
        )
        # The tag axis, for the same reader: a `total` over ANY-of tags says nothing about which
        # of them matched, and this is the count of those that matched nothing.
        + (
            f' tags_unmatched="{len(tags_unmatched(data))}"'
            if tags_unmatched(data) else ""
        )
        # CD-1: what the listing left out because nobody asked for ticket history.
        + _ticket_history_left_out(data)[0] + _cutoff_unknown(data)[0]
    )

    lines = [f"<knowledge {pagination_attrs}>"]
    lines.extend(_branch_scope_lines(hidden_by_branch, data))
    if _ticket_history_left_out(data)[1]:
        lines.append(f"  <ticket_history>{_ticket_history_left_out(data)[1]}</ticket_history>")
    out_of_script = out_of_script_hint(data)
    if out_of_script:
        lines.append(out_of_script.lstrip("\n"))
    tag_hint = tag_filter_hints(data, page_has_rows=True)
    if tag_hint:
        lines.append(tag_hint.lstrip("\n"))
    if order_note:
        lines.append(f"  <order>{order_note.strip()}</order>")
    for e in entries:
        tags_str = ", ".join(e.get("tags", []))
        draft_badge = " [DRAFT]" if e.get("is_draft") else ""
        # AM-6.1. Rendered right beside the title because the distinction is the whole
        # point: an unreviewed machine proposal must never be read as settled knowledge,
        # and a badge two elements down is a badge that gets skimmed past.
        if e.get("provisional_until"):
            draft_badge += (
                " [UNREVIEWED DRAFT — EXPIRED]" if e.get("provisional_expired")
                else " [UNREVIEWED DRAFT]"
            )
        # AF-134, beside the title for the same reason the draft badge is: a listing is
        # scanned, not read, and an entry another entry replaced must not look identical to
        # the one that replaced it. The full reason travels with `get_knowledge` and
        # `brief_me_on`; here it is a flag. Every row is a declared supersession: the retired
        # side reads SUPERSEDED, the replacement reads SUPERSEDES — the red CONTRADICTED badge
        # was for the judge's undirected pairs, and with the judge gone (KC-2.21) it named
        # exactly one entry: the one the author chose.
        contradictions = [c for c in (e.get("contradictions") or []) if isinstance(c, dict)]
        replaced = sum(1 for c in contradictions if c.get("direction") == "sibling_is_stale")
        if any(c.get("direction") == "this_is_stale" for c in contradictions):
            draft_badge += " [SUPERSEDED ON A POINT]"
        elif replaced:
            draft_badge += " [SUPERSEDES ANOTHER" + (f" ×{replaced}" if replaced > 1 else "") + "]"
        # AF-232, beside the title with the others. A listing is scanned, and an entry
        # a merge composed out of several must not read as one somebody wrote.
        draft_badge += assembled_badge(e)
        # KC-2.8, beside the title with the others: replaced, outdated, not yet verified.
        draft_badge += review_badge(e)
        # R-KR-47: the ticket an entry distilled from a ticket records, beside its title.
        draft_badge += history_badge(e) + uncommitted_badge(e) + unmeasured_badge(e) + conflict_badge(e)
        lines.append(
            f'  <entry type="{xml_attr(e.get("type", ""))}" '
            f'format="{xml_attr(e.get("format", ""))}" '
            f'linked="{e.get("linked_count", 0)}">'
        )
        lines.append(f'    <title>{draft_badge}{xml_text(e.get("title", ""))}</title>')
        lines.append(f'    <fqn>{xml_text(e.get("fqn", ""))}</fqn>')
        if e.get("provisional_until"):
            # Where it came from and what to go and read. A reviewer deciding whether to
            # promote a draft needs the merge request, not just the assembled text.
            lines.append(
                f'    <draft source="{xml_attr(e.get("source", "unknown"))}" '
                f'expires="{xml_attr(e.get("provisional_until", ""))}"'
                + (f' work="{xml_attr(e["work_ref"])}"' if e.get("work_ref") else "")
                + " />"
            )
        # Which branches the entry lives on (ADR-061). Absent from this listing
        # until 2026-08-04, and the omission had a cost: an agent merging on
        # judgement could not see that an entry was private to one branch, and
        # merged a SECRET body from `feat/rewind` into a `master`-anchored entry,
        # publishing it to the whole repository (D21). graph-service now refuses
        # that merge outright, but a reader that cannot see the placement also
        # cannot reason about it — every other conclusion it draws from this list
        # is made on the same missing information.
        branches = ", ".join(str(b) for b in e.get("branches", []) if b)
        if branches:
            lines.append(f"    <branches>{xml_text(branches)}</branches>")
        if tags_str:
            lines.append(f"    <tags>{xml_text(tags_str)}</tags>")
        # BR-4.6c: a text conflicting with another branch's says what to read and what review found, inside the entry.
        lines.extend([*fmt_revision_conflict(e, indent="    "), "  </entry>"])

    lines.append("</knowledge>")
    return "\n".join(lines)


#: Sentinel for "the delta is already the tail of the target" — a retry, not a write.
_ALREADY_APPENDED = "__already_appended__"


# What crossing each line COSTS, in the words of what the reader will actually get.
#
# The `delivered_whole_by_hooks` half was rewritten on 2026-09-09, and the correction is the
# reason this comment exists. Until the renderer grew a middle tier these sentences said the
# entry would be NAMED — title, size and a pointer, no content — which was true when written
# and stopped being true the day the file render's `_by_tier` shipped. A notice that keeps
# describing a consequence that no longer happens is worse than none: it spends an author's
# trim on the wrong urgency, and the next time it is right they have learned to discount it.
#
# It changed again on 2026-10-01 (KC-1.1): the middle tier stopped quoting the opening and names the
# entry by its title and address, so the title is now all a reader of a bound file gets from the
# hook. `brief_me_on` and `explore_entity` still quote the opening, which is why the advice keeps it.
#
# Pinned against what the reader gets rather than against these strings, by
# `TestTheSentenceMatchesTheRenderer` in
# `tests/unit/test_graph_service/test_a_write_that_crosses_a_delivery_threshold_says_so.py`: it puts
# an over-budget entry through the hook's renderer and reads the form with the delivery instrument.
_CROSSING_TEXT = {
    ("delivered_whole_by_hooks", "above"): (
        "hooks can no longer send this entry WHOLE — a reader working on a bound file now gets "
        "its title and a get_knowledge pointer, nothing of the body. The title is the whole of "
        "what that reader acts on, so it must carry the claim, and a correction belongs in it; "
        "brief_me_on still shows the opening, so open the body with the claim too"
    ),
    ("delivered_whole_by_hooks", "below"): (
        "hooks can deliver this entry whole again — it will arrive as text on a bound file "
        "rather than as its title and a pointer"
    ),
    ("readable_in_one_call", "above"): (
        "reading this entry now takes more than one call — get_knowledge returns a declared "
        "window and an offset for the rest"
    ),
    ("readable_in_one_call", "below"): (
        "this entry fits in a single get_knowledge call again"
    ),
    ("delivered_whole_by_hooks", "still_above"): (
        "hooks still send this entry as its title and a pointer rather than whole"
    ),
    ("readable_in_one_call", "still_above"): (
        "reading this entry still takes more than one call"
    ),
    ("delivered_whole_by_hooks", "near"): (
        "one more edit this size and hooks will send this entry as its title and a pointer "
        "rather than whole"
    ),
    ("readable_in_one_call", "near"): (
        "one more edit this size and reading this entry will take more than one call"
    ),
}


def _promotion_notice(result: dict[str, object]) -> list[str]:
    """Say that this write PROMOTED a machine draft, because the writer cannot tell.

    graph-service's ``create_knowledge`` sets ``promoted_from_provisional`` and its own
    comment says why: *"Reported, not silent: the writer needs to know their entry left the
    provisional layer, and by which route."* It was reported to nobody — the key crossed the
    servicer and the gateway (whose create route declares no ``response_model``, so nothing
    filtered it) and stopped here, unread, since AM-6.2. The same graph-service file calls
    the sibling ``promoted_at`` "the cautionary tale — written since AM-6.2, returned by no
    query, rendered nowhere" (AF-36).

    Why the writer cannot infer it: promotion happens by overwriting a draft's body through
    upsert-by-title, which is indistinguishable from overwriting an ordinary entry —
    ``upserted`` is true for both.

    Rendered on BOTH write paths since AF-111. This paragraph used to say "the STORE path
    only, because only ``create_knowledge`` promotes" — true when written and false the moment
    ``update_knowledge`` gained its own promotion branch. A renderer whose docstring explains
    why it is absent is exactly how a signal stays unrendered after its producer appears, which
    is the defect this function was written to close, one turn later.

    WHAT THIS DOES NOT SAY, and it is the half AF-36 leaves open: WHICH draft. The write
    replaces the body, so ``promoted_from_hash`` records a digest of text nothing stores,
    and nothing anywhere resolves it — measured, zero readers. Naming a hash the reader
    cannot look up is worse than silence, so this names the CONSEQUENCE (the stamp is gone,
    delivery has changed) rather than a provenance that does not resolve.
    """
    if not result.get("promoted_from_provisional"):
        return []
    return [
        "  PROMOTED: the entry you just wrote over was a machine DRAFT, and this write "
        "removed its provisional stamp. It is now ordinary knowledge — no longer skipped by "
        "the queries that filter drafts out. Delivery by hooks and brief_me_on ALSO needs "
        "anchors: an entry with no affected_patterns still reaches nobody, and most machine "
        "drafts have none, so send patterns if you want this read. If you did not mean to "
        "promote it, store your text under a different title and delete_knowledge this one.",
    ]


def _delivery_crossing_notice(result: dict[str, object]) -> list[str]:
    """Say when a write moved the body across a delivery threshold — in either direction.

    Session a4's chronicle went 46 231 -> 51 149 -> 53 189 characters while they added
    correction flags to it, and crossed the read threshold in the process. For two hours the
    entry could not be read whole and nothing said so; they found it by measuring by hand and
    cut back to 39 664.

    Both directions, because crossing DOWN is the only confirmation an author gets that the
    trimming they just did was enough.

    ## The number is body + TITLE, and the sentence used to say "body"

    The file render (`hook_delivery.file_context`) spends `len(content) + len(title)`, so that is what
    this counts — but the
    line said "took the BODY from X to Y". Session a4 trimmed the same entry three times in a
    row, missed every time, and blamed their own arithmetic until they checked: the gap was
    168 characters, exactly the length of the title, to the character.

    Naming it costs one clause and removes a whole class of failed repair. It also makes a
    trade visible that nobody had said out loud: **an informative title is bought out of the
    body, character for character.** A title that carries a retraction — the practice this base
    argues for — spends the delivery budget twice, so the entry that is most honest about its
    own state has the least room left to say anything else.

    ## The third state, added after silence cost a4 two edits

    This docstring used to argue for crossings ONLY: "an entry that has been over a limit for
    weeks would otherwise warn on every tag edit, and a line that fires on every write is a
    line nobody reads." The objection was sound and the conclusion was wrong, because silence
    carried two meanings the reader could not separate:

        8841 -> 9378   silence      (no crossing: both ends above)
        9378 -> 7551   "back under 8000"

    Session a4 read the first silence as "I trimmed enough" and left the entry above the
    delivery cliff for two more edits. The mechanism was answering "did you cross?" while its
    reader was asking "where am I?".

    The objection is met by narrowing rather than by ignoring it: `still_above` needs the body
    to have CHANGED SIZE and stayed above. A tag edit does not move the body, and an unchanged
    body returns nothing at all one layer up — so the line fires while an author is working on
    a body already over a threshold, which is exactly who needs it, and never on the entry that
    has simply been long for weeks.
    """
    raw = result.get("delivery_crossing")
    rows = [c for c in raw if isinstance(c, dict)] if isinstance(raw, list) else []
    if not rows:
        return []
    lines = ['  <delivery_crossing>']
    for c in rows:
        limit = str(c.get("limit", ""))
        direction = str(c.get("direction", ""))
        text = _CROSSING_TEXT.get((limit, direction))
        if not text:
            continue
        was = int(cast("Any", c.get("was") or 0))
        now = int(cast("Any", c.get("now") or 0))
        at = int(cast("Any", c.get("at") or 0))
        body = int(cast("Any", c.get("now_body") or 0))
        head = int(cast("Any", c.get("now_title") or 0))
        # Only when the components are actually known: a producer that predates them must not
        # make this print "body 0 + title 0", which reads as a measurement rather than a gap.
        # With the addends: name them. Without: still name the QUANTITY, or an older producer
        # silently loses the fix that made the noun honest in the first place.
        parts = f" (body {body} + title {head})" if body or head else " of body + title"
        if direction == "near":
            # The headroom and the edit, because either alone is unreadable: "10 characters
            # left" invites "left before what, and is that a lot?", and the answer is the size
            # of the thing the author just did. Session a4 landed at 7 990 of 8 000 after an
            # append of 2 209 and had to measure by hand to learn it.
            room = int(cast("Any", c.get("headroom") or 0))
            lines.append(
                f"    This edit took this entry from {was} to {now} characters{parts}, "
                f"leaving {room} under {at} — less than the {abs(now - was)} it just added: "
                f"{text}.",
            )
            continue
        if direction == "still_above":
            # Phrased as a STATE, because that is what it is. Saying "took the body past" of an
            # edit that began above the limit would be false, and a mechanism that misdescribes
            # the thing it just measured teaches its reader to discount it.
            lines.append(
                f"    This edit left this entry at {now} characters{parts}, still above "
                f"{at}: {text}.",
            )
            continue
        moved = "past" if direction == "above" else "back under"
        lines.append(
            f"    This edit took this entry from {was} to {now} characters{parts}, {moved} "
            f"{at}: {text}.",
        )
    lines.append("  </delivery_crossing>")
    return lines if len(lines) > 2 else []


def _correction_placement_notice(result: dict[str, object]) -> list[str]:
    """Tell an author their correction landed where search cannot see it.

    Corrections to a knowledge entry are appended, not rewritten — that is the shape of a
    durable body. The cost is structural: the embedded text is `title | type | body` under a
    character cap, so a withdrawal past the cap is absent from what any vector query matches,
    while the claim it withdraws sits in the head and is fully indexed. The entry stays
    findable by the statement that was taken back and unfindable by the taking back.

    Measured on this base 2026-08-24 across five detector settings — 81 % to 94 % of entries
    carrying correction language carry it OUTSIDE the window, over a sixfold change in what
    counts as a correction. The rule actually shipped gives 86 % of 57. No setting puts it
    under 80 %.

    Addressed to the author rather than to a later reader because that is where hints land:
    on this base a hint offered to an author is acted on, and a hint offered to a searcher
    was taken 4 times in 25. Nothing is moved automatically — where a marker belongs in a
    body is a judgement about meaning, and the author is the one holding it.
    """
    placement = result.get("correction_placement")
    if not isinstance(placement, dict):
        return []
    at = int(cast("Any", placement.get("at", 0)))
    window = int(cast("Any", placement.get("indexed_through", 0)))
    raw_markers = placement.get("markers")
    markers = [str(m) for m in raw_markers if str(m)] if isinstance(raw_markers, list) else []
    quoted = ", ".join(f'"{xml_text(m)}"' for m in markers[:3])
    return [
        f'  <correction_placement at="{at}" indexed_through="{window}">',
        f"    What this edit added reads as a correction ({quoted}) and it landed at "
        f"character {at}. "
        f"Search embeds only the first {window} characters of this body, so these words are "
        f"not in what any query matches — while the claim they correct is. Whoever finds this "
        f"entry will find it by the statement you just took back, and read that statement "
        f"first. Mark it where it stands, or put the correction at the top: "
        f"update_knowledge(old_text=..., new_text=...) replaces one piece of the body in "
        f"place, so neither costs resending the body.",
        *_title_tokens_in_changed_region_line(placement),
        "  </correction_placement>",
    ]


def _title_tokens_in_changed_region_line(placement: dict[str, object]) -> list[str]:
    """Name what the TITLE asserts that this edit also rewrote — and ASK, do not conclude.

    A body is corrected by appending — one cheap call. A title is corrected by replacing it,
    which costs the author a fresh formulation of the subject, and at the moment of
    withdrawing a claim they know the old title is wrong without yet knowing the new one. So
    the title keeps the withdrawn claim, and the title is the only field `list_knowledge`
    filters on: the entry then advertises itself, by name, on the thing it no longer says.
    That happened twice in the mechanism's first hour, which is why the line exists.

    ## The sentence used to state a relation it cannot observe

    It read "the TITLE still asserts X, **which this correction takes back**". What the
    producer sees is narrower and exact:

        the title asserts X
        the CHANGED REGION of this edit also carries X
        X did not arrive in the title with this same edit

    Between that and "the correction takes X back" lies one step nothing here can take:
    **rewriting a statement is not withdrawing it.** Session f2 measured their own real case —
    they retyped sentences carrying `976`, `1018`, `260` while correcting something else
    entirely, and were advised to strip those tokens from the title, which are the only terms
    the entry is found by. Following the advice would have made the entry unreachable to
    remove a claim it was still making.

    The step is unprovable in every case, not only in large edits: three settings measured by
    f2 (7 %, 94 % and 100 % of the body rewritten) showed the trigger depends solely on
    whether the text carrying the token fell in the changed region — never on the write path,
    never on the fraction. So there is no threshold to guard with, and the fix is grammatical.

    ## Why a conditional, and not silence

    This mechanism's founding trade is recorded: *a plausible wrong line costs trust in every
    line after it; a missed one costs a single unflagged entry* — settled toward silence
    twice. A false DIRECTIVE spends that trust. A question does not: on the cases where the
    rewrite withdrew nothing it costs the author a second to dismiss, and on the two real hits
    it does the same work the assertion did.

    The docstring this replaces recorded the promotion in its own words — *"f2 proposed
    asking; the tokens make it a fact to state"*. Kept here rather than deleted: available
    data is what turned a question into an assertion, and that is the move worth recognising
    next time.
    """
    raw = placement.get("title_tokens_in_changed_region")
    tokens = [str(t) for t in raw if str(t)] if isinstance(raw, list) else []
    if not tokens:
        return []
    quoted = ", ".join(f"`{xml_text(t)}`" for t in tokens[:3])
    one = len(tokens[:3]) == 1
    return [
        f"    The TITLE asserts {quoted}, and this edit rewrote text carrying "
        f"{'it' if one else 'them'}. IF your correction withdraws "
        f"{'that claim' if one else 'those claims'}, the title now advertises the entry by "
        f"something it no longer says, and the title is the only field list_knowledge filters "
        f"on: update_knowledge(title=...) replaces it. If it does not, nothing here needs "
        f"doing — rewriting a statement is not withdrawing it, and this check sees token "
        f"overlap, not meaning.",
    ]


async def _compose_append(
    client: AsyncHTTPClient,
    project_id: str,
    fqn: str,
    delta: str,
) -> tuple[str | None, str, str]:
    """Read ``fqn``'s body and return ``(composed_body, note, content_hash)``.

    Returns ``(None, reason)`` when nothing should be written: the target could
    not be read, or the delta is already there.

    Why compose here instead of appending server-side: the caller's boundary is
    the one that cannot carry a large body. The curation log is 272 K characters,
    so a tool that demands the whole body demands the MODEL re-emit all of it —
    impossible in practice. Once composed, the same 272 K crosses only
    mcp-server → gateway → graph-service, where grpclib enforces no message-size
    limit and the write stays a single atomic SET (which is what keeps the
    ADR-053 ``content_hash`` stamped by the same writer that changed the body).

    The read-modify-write window this used to accept is now CLOSED, and the third
    return value is how: the hash read here travels back as ``expected_content_hash``,
    so a writer that landed in between makes the write refuse instead of clobber.
    AF-82 recorded what the open window actually cost — the curation ritual read an
    entry, spent minutes composing a merge, and overwrote an append that landed
    between the two, silently. The retry hazard stays closed as before: an append
    whose text is already the tail of the body is reported as already applied rather
    than duplicating a section of a durable log.

    The hash is empty for an entry written before ADR-053; the server treats that as
    "cannot verify" and writes anyway, rather than making those entries unwritable.
    """
    current = await client.get_knowledge(project_id, fqn)
    if current.get("error"):
        return None, str(current["error"]), ""

    body = str(current.get("content", ""))
    read_hash = str(current.get("content_hash", ""))
    if body.endswith(delta):
        return None, _ALREADY_APPENDED, read_hash

    # Exactly one blank line between the old tail and the new section, so
    # appended markdown headings do not fuse onto the previous line.
    separator = "" if body.endswith("\n\n") or not body else ("\n" if body.endswith("\n") else "\n\n")
    return body + separator + delta, "", read_hash


def _append_refusal(
    *, full_field: str, full_value: object, delta: str,
) -> str | None:
    """Reject the two ambiguous argument combinations, naming which one it was."""
    if delta and full_value:
        return (
            f"<knowledge_error>Pass either {xml_text(full_field)} (replace the whole body) "
            f"or append_content (add to the end), not both — refusing to guess "
            f"which one you meant.</knowledge_error>"
        )
    if not delta and not full_value:
        return (
            f"<knowledge_error>Nothing to write: provide {xml_text(full_field)} to replace "
            f"the body, or append_content to add to the end.</knowledge_error>"
        )
    return None


@mcp.tool()
async def merge_knowledge(
    target_fqn: str,
    source_fqns: str | list[str],
    project: str,
    merged_content: str = "",
    merged_title: str | None = None,
    append_content: str = "",
) -> str:
    """Call when two or more entries say the same thing, to consolidate them into one entry; the others are
    soft-deleted with links preserved.

    Updates the target entry with merged content, computes union of
    affected_patterns and tags from all entries, and soft-deletes
    source entries. All entity links from source entries are preserved.

    For a target that is an append-only LOG (the curation history is 272 K
    characters), pass `append_content` instead of `merged_content` and send only
    the new section — re-emitting the whole body is not feasible. Repeating the
    same append is a no-op, so a retry after a timeout cannot duplicate a
    section. Chunking a very large addition is just several appends in order.

    Args:
        target_fqn: FQN of the entry to keep (from list_knowledge)
        source_fqns: FQNs of entries to merge into target — list, JSON string,
            or comma-separated. These will be soft-deleted after merge.
        project: Project name or UUID
        merged_content: New combined content for the target entry, REPLACING its
            body. Should preserve all unique information from all merged entries.
        merged_title: New title for the merged entry (optional, keeps current if omitted)
        append_content: Text to ADD to the end of the target's body instead of
            replacing it. Mutually exclusive with merged_content.
    """
    project_id = await resolve_project(project)
    client = get_client()

    sources = _to_list(source_fqns)
    if not sources:
        return '<knowledge_error>No source FQNs provided.</knowledge_error>'

    # AF-229: a merged body is usually composed FROM bodies this server just rendered, so
    # it is the write most likely to carry the escaping back. See `_prepare_entry`.
    merged_content = from_xml(merged_content)
    merged_title = None if merged_title is None else from_xml(merged_title)
    append_content = from_xml(append_content) if append_content else append_content

    refusal = _append_refusal(
        full_field="merged_content", full_value=merged_content, delta=append_content,
    )
    if refusal:
        return refusal

    appended = False
    read_hash = ""
    if append_content:
        composed, note, read_hash = await _compose_append(
            client, project_id, target_fqn, append_content,
        )
        if composed is None:
            if note == _ALREADY_APPENDED:
                return (
                    f'<knowledge_unchanged fqn="{xml_attr(target_fqn)}">\n'
                    f"  This text is already the tail of the entry — already appended, "
                    f"nothing written.\n"
                    f"  Sources were NOT deleted; re-run without append_content if the "
                    f"merge itself still has to happen.\n"
                    f"</knowledge_unchanged>"
                )
            return f"<knowledge_error>Cannot append: {xml_text(note)}</knowledge_error>"
        merged_content = composed
        appended = True

    data: dict[str, object] = {
        # AF-82, same rule as the update path: an appended merge composed from a body
        # we just read must land on that body or be refused.
        **({"expected_content_hash": read_hash} if appended and read_hash else {}),
        "target_fqn": target_fqn,
        "source_fqns": sources,
        "merged_content": merged_content,
    }
    if merged_title is not None:
        data["merged_title"] = merged_title

    try:
        result = await client.merge_knowledge(project_id, data, line=await measured_writer_line(client, project_id))
    except httpx.HTTPStatusError as exc:
        report = _rejection_report(exc)
        if report is None:
            raise
        return report

    if result.get("error"):
        return f'<knowledge_error>{xml_text(result["error"])}</knowledge_error>'

    linked = result.get("linked_count", 0)
    deleted = result.get("deleted_count", 0)
    title = result.get("title", "")
    fqn = result.get("fqn", target_fqn)
    how = (
        f"appended {len(append_content)} chars; body is now "
        f"{len(merged_content)} chars"
        if appended
        else "updated with merged content"
    )
    return (
        f'<knowledge_merged fqn="{xml_attr(fqn)}"{revision_attr(result)} linked_count="{linked}" '
        f'sources_deleted="{deleted}"{retired_on_your_branch_attr(result)} appended="{str(appended).lower()}">\n'
        # AF-281: the loudest case of the omission — the caller just ASSEMBLED this
        # entry and the reply said nothing about it. The badge carries the cumulative
        # count, so a second merge reads ×5 rather than ×2.
        f'  "{xml_text(title)}"{assembled_badge(result)} {how}.\n'
        f"  Linked to {linked} code entities.\n"
        + "".join(f"{line}\n" for line in _link_error_notice(result))
        + f"  {retired_sentence(result)}\n"
        f"</knowledge_merged>"
    )


@mcp.tool()
async def why_was_chosen(
    option: str,
    project: str,
) -> str:
    """Call to learn WHY a technology, approach or design was chosen — or why it was rejected.

    Answers from the graph's recorded decisions rather than from prose, so the answer is
    checkable. Ask by the option's NAME, the way a person names it ("Temporal", "polling",
    "Kafka") — not by the FQN of the decision entry.

    Both directions are answered: an option can be chosen by one decision and rejected by
    another, and "why NOT X" is as useful as "why X".

    Args:
        option: The option name, e.g. "Temporal". Matched case-insensitively.
        project: Project name or UUID
    """
    project_id = await resolve_project(project)
    data = await get_client().explain_option(project_id, option)

    if data.get("error"):
        return f'<decision_error>{xml_text(data["error"])}</decision_error>'

    if not data.get("found"):
        # A stated absence, not silence: "nobody wrote a decision down" and "it was never
        # considered" read alike, and only the first is what we actually know.
        return (
            f'<decision_rationale option="{xml_attr(option)}" found="false">\n'
            f"  {xml_text(data.get('summary', ''))}\n"
            f"</decision_rationale>"
        )

    lines = [f'<decision_rationale option="{xml_attr(option)}" found="true">']
    for item in data.get("chosen_by", []):
        lines.append(
            f"  CHOSE — {xml_text(item.get('title', ''))}: "
            f"{xml_text(item.get('reason', ''))}",
        )
        lines.append(f"    entry: {xml_text(item.get('entry_fqn', ''))}")
    for item in data.get("rejected_by", []):
        lines.append(
            f"  REJECTED — {xml_text(item.get('title', ''))}: "
            f"{xml_text(item.get('reason', ''))}",
        )
        lines.append(f"    entry: {xml_text(item.get('entry_fqn', ''))}")
    history = data.get("history", [])
    if history:
        # Reported separately and never as the answer: a retired choice presented as current
        # is what a reader would act on wrongly.
        lines.append(f"  --- no longer current ({len(history)}) ---")
        for item in history:
            lines.append(
                f"  {xml_text(item.get('kind', ''))} — {xml_text(item.get('title', ''))}: "
                f"{xml_text(item.get('reason', ''))} "
                f"(until {xml_text(item.get('valid_until', ''))})",
            )
    lines.append("</decision_rationale>")
    return "\n".join(lines)


@mcp.tool()
async def read_task_note(
    task: str,
) -> str:
    """Call at the START of work on a workspace task to see where the previous session left off.

    The working note is the task's own scratch area — "what is done, what is next, what is
    blocked". It is NOT knowledge: it lives with the task, dies with it, and never enters the
    knowledge base. Write freely; nothing here has to be verified truth.

    Args:
        task: The task id.
    """
    data = await get_client().get_task_note(task)
    note = str(data.get("note") or "")
    if not note:
        # An explicit "(empty)" rather than silence: a blank response reads as a failed call,
        # and "nobody wrote one yet" is a useful answer.
        return '<task_note state="empty">(empty) — no working note for this task yet.</task_note>'
    return (
        f'<task_note updated_at="{xml_attr(data.get("updated_at", ""))}">\n'
        f"{xml_text(note)}\n"
        f"</task_note>"
    )


@mcp.tool()
async def write_task_note(
    task: str,
    note: str,
) -> str:
    """Call before finishing a turn on a workspace task to record where you stopped.

    Replaces the note in full — restructure it rather than appending forever. Bounded, and an
    over-size note is REFUSED with both numbers rather than cut, because you know which half
    matters. Passing an empty string clears it.

    Args:
        task: The task id.
        note: The full new note.
    """
    data = await get_client().set_task_note(task, note)
    stored = str(data.get("note") or "")
    return (
        f'<task_note_saved chars="{len(stored)}" '
        f'updated_at="{xml_attr(data.get("updated_at", ""))}" '
        f'cleared="{"true" if not stored else "false"}" />'
    )
