"""MCP tool: a knowledge entry assembled from files on the agent's machine, their text never typed.

What it does not do, first. It reads no file itself: the stdio bridge on the agent's machine reads
them (the hook program's `council-hooks mcp-bridge`), refuses what it may not send, and puts the text beside the
call. A client without that bridge — the direct HTTP registration, a chat, a job, a VM agent — gets a
refusal in words, never an empty body. It does not judge a file's content: the bridge scanned it for
secrets before it left the machine, and its doubts arrive here only as notes to print.

Why it exists: the only other way into the base was `store_knowledge`, whose body the model types, so
every file crossed the model twice — read, then retyped — and a typing slip showed only after the
write (knowledge/note/75d0195a2980492e8a8da414fde8c949).
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from ai_council_shared.content_hash import knowledge_content_hash
from ai_council_shared.mcp_config import KNOWLEDGE_FILES_META, SESSION_SOURCE_SPAWNER
from pydantic import BaseModel, ConfigDict, Field

from mcp_server.caller import caller_identity
from mcp_server.client import get_client, project_named_by_an_address, resolve_project, resolve_repo
from mcp_server.gateway_client import AsyncHTTPClient
from mcp_server.incoming import incoming_context
from mcp_server.knowledge_files import (
    EntryHead,
    FilePart,
    ReadFile,
    RenderRefusedError,
    render_entry,
    short,
)
from mcp_server.server import mcp

# The module, not its names: `knowledge_tool` imports `mcp_server.server`, which imports this module,
# so when `knowledge_tool` is imported first its names do not exist yet. They are read at call time.
from mcp_server.tools import knowledge_tool as kt
from mcp_server.xml_text import from_xml, xml_attr, xml_text

#: The largest body one call writes, in UTF-8 bytes. A body past it is refused with both numbers —
#: never cut: a raw record that lost its tail reads as whole.
ENTRY_BODY_LIMIT_BYTES = 8 * 1024 * 1024


class EntryHeader(BaseModel):
    """The entry's own fields and the quoted header the body starts with."""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(default="", description="Entry title; required for a new entry, empty keeps an updated one's.")
    lead: str = Field(..., min_length=1, description="Opening sentence, printed in bold.")
    about: str = Field(..., min_length=1, description="What these files are, after the lead.")
    refs: str = Field(..., min_length=1, description="Where they are analysed, printed after 'Analysis:'.")
    also: str = Field(default="", description="Optional remark between the file list and refs.")
    type: Literal["note", "decision", "changelog"] = Field(default="note", description="Entry type of a new entry.")
    tags: list[str] | None = Field(
        default=None, description="Tags; omitted keeps an updated entry's, none for a new one.",
    )
    affected_patterns: list[str] | None = Field(
        default=None,
        description="As in store_knowledge; omitted keeps an updated entry's and lets a new one's be inferred.",
    )
    repo: str = Field(default="", description="Repository id, when the project has several (as in store_knowledge).")


class KnowledgeFile(BaseModel):
    """One file of the entry, as the bridge on the agent's machine will read it."""

    model_config = ConfigDict(extra="forbid")

    path: str = Field(..., min_length=1, description="Absolute, ~/…, or relative to the client's directory.")
    mode: Literal["raw", "diff"] = Field(
        default="raw", description="raw: the file itself; diff: its unified diff against `against`.",
    )
    against: str = Field(default="", description="mode diff only: the file this one differs from.")
    lines: list[int] | None = Field(
        default=None, min_length=2, max_length=2,
        description="[first, last], counted from 1; last 0 means the end. Not with mode diff.",
    )
    what: str = Field(default="", description="With lines: what that part is, printed in the file's line.")
    lang: str = Field(default="", description="Fence language; by default from the extension.")


class UpdateTarget(BaseModel):
    """An existing entry to write into instead of storing by title."""

    model_config = ConfigDict(extra="forbid")

    fqn: str = Field(..., min_length=1, description="The entry's FQN (from list_knowledge).")
    expected_content_hash: str = Field(
        default="", description="The content_hash you read off it: the write is refused if the body moved since.",
    )
    append: bool = Field(
        default=False, description="Add the assembled part after the current body, not replace it.",
    )


@dataclass(frozen=True)
class _Arrived:
    """What the bridge sent, checked: the files by path, and its doubts about their content."""

    read: dict[str, ReadFile]
    problems: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


@mcp.tool()
async def store_knowledge_files(
    project: str,
    header: EntryHeader,
    files: list[KnowledgeFile],
    target: UpdateTarget | None = None,
    dry_run: bool = False,
) -> str:
    """Call to put files from your machine into the knowledge base WITHOUT typing their text — raw measurements,
    logs, JSON records, diffs "moved from disk unedited". You pass paths; the AI Council bridge on your machine
    reads the files wherever they lie — any path you could Read — and the server assembles the body, so a 50 KB
    file costs this call a hundred bytes instead of a read and a retype.

    The body is the raw-data format: a quoted header (lead in bold, about, every file with its sha256, also,
    refs), then each file in a fenced block — whole, a range of its lines, or its unified diff against another
    file. A new entry is stored as store_knowledge stores (upsert by title and type, branch measured, anchors);
    with `target` it updates or appends to an existing one as update_knowledge does.

    The answer names what was stored and proves it: `body_matches` compares the entry read back after the write
    with the assembled body byte for byte, `content_hash` is the server's, `rendered_hash` is the same function
    over the assembled body, and each file carries the sha256 the bridge read, rechecked against the text that
    arrived. `dry_run` assembles and hashes without writing.

    Refused, and nothing written, when: this client has no bridge (direct HTTP registration, chat, job, VM agent
    — use store_knowledge); a path is forbidden by name (~/.ssh, ~/.claude, *.key, *.pem, .env, .netrc,
    .git/config, a file named with token or credential that is not code or prose), binary, over its limit, or
    holds a confident secret (the refusal names file, line and pattern, never the value). An uncertain secret
    is a note in the answer. The body is never cut: past its limit the call is refused with the size.

    Args:
        project: Project name or UUID. May be empty when `target.fqn` names one.
        header: The entry's title, type, tags and anchors, and the header text: lead, about, also, refs.
        files: The files, in the order they appear in the body.
        target: An existing entry to update (replace or append) instead of storing by title.
        dry_run: Assemble, check and hash, write nothing.
    """
    project_id = await resolve_project(project or (project_named_by_an_address(target.fqn) if target else ""))
    sent = _sent_by_the_bridge()
    if sent is None:
        return _no_bridge()
    parts = [_part(f) for f in files]
    arrived = _check(parts, sent)
    if arrived.problems:
        return _refusal(arrived.problems)
    try:
        body = render_entry(_head(header), parts, arrived.read)
    except RenderRefusedError as exc:
        return _refusal([str(exc)])
    size = len(body.encode("utf-8"))
    if size > ENTRY_BODY_LIMIT_BYTES:
        return _refusal([f"the assembled body is {size} bytes, over the limit of {ENTRY_BODY_LIMIT_BYTES}: "
                         "split the files over several entries, or give a long file as ranges of lines"])
    call = _Call(project_id, header, body, arrived, parts)
    if dry_run:
        return await _dry_run(get_client(), call, target)
    if target is None:
        return await _store_new(get_client(), call)
    return await _update(get_client(), call, target)


@dataclass(frozen=True)
class _Call:
    project_id: str
    header: EntryHeader
    body: str
    arrived: _Arrived
    parts: Sequence[FilePart]


def _part(file: KnowledgeFile) -> FilePart:
    lines = (file.lines[0], file.lines[1]) if file.lines else None
    return FilePart(path=file.path, mode=file.mode, against=file.against, lines=lines, what=file.what,
                    lang=file.lang)


def _head(header: EntryHeader) -> EntryHead:
    """The header text as the model typed it, decoded once like every typed field (AF-229)."""
    return EntryHead(lead=from_xml(header.lead), about=from_xml(header.about), refs=from_xml(header.refs),
                     also=from_xml(header.also))


def _sent_by_the_bridge() -> Mapping[str, Any] | None:
    """The files the bridge sent with this call; ``None`` when no bridge read anything."""
    meta = getattr(incoming_context(), "meta", None)
    sent = meta.get(KNOWLEDGE_FILES_META) if isinstance(meta, Mapping) else None
    return sent if isinstance(sent, Mapping) else None


def _no_bridge() -> str:
    source = caller_identity().session_source
    if source and source != SESSION_SOURCE_SPAWNER:
        why = ("the AI Council bridge on your machine forwarded this call without reading the files — it "
               "predates this tool. A running bridge keeps the code it started with: reconnect ai-council "
               "in /mcp; if that does not help, the hooks on this machine are out of date (re-run the "
               "installer from Profile → API Keys).")
    else:
        why = ("this client talks to the server without the AI Council bridge (a direct HTTP registration, "
               "an AI chat, a job or a VM agent), and only that bridge, running where the files are, can "
               "read them. Use store_knowledge with the text, or a client set up by install-hooks.sh.")
    return f"<knowledge_error>Nothing was written: {xml_text(why)}</knowledge_error>"


def _refusal(problems: Sequence[str]) -> str:
    listed = "\n".join(f"  - {xml_text(p)}" for p in problems)
    return f"<knowledge_error>Nothing was written:\n{listed}\n</knowledge_error>"


def _wanted(parts: Sequence[FilePart]) -> list[str]:
    """Every path the parts name, each once, in order — a diff names two."""
    paths = [p for part in parts for p in (part.path, part.against if part.mode == "diff" else "") if p]
    return list(dict.fromkeys(paths))


def _check(parts: Sequence[FilePart], sent: Mapping[str, Any]) -> _Arrived:
    """Each file the parts need, as the bridge sent it, its digest rechecked here."""
    wanted = _wanted(parts)
    arrived = _Arrived(read={})
    for path in wanted:
        _take(path, sent.get(path), arrived)
    arrived.problems.extend(
        f"the bridge sent {path}, which no part of this call names" for path in sent if path not in wanted
    )
    return arrived


def _take(path: str, entry: object, arrived: _Arrived) -> None:
    if not isinstance(entry, Mapping):
        arrived.problems.append(f"the bridge did not send {path}")
        return
    shown = str(entry.get("shown") or path)
    refused = entry.get("refused")
    if isinstance(refused, Mapping):
        arrived.problems.append(
            f"{shown}: the bridge on your machine would not send it — {refused.get('rule')}: {refused.get('detail')}",
        )
        return
    text, digest = entry.get("text"), str(entry.get("sha256") or "")
    if not isinstance(text, str) or hashlib.sha256(text.encode("utf-8")).hexdigest() != digest:
        arrived.problems.append(f"{shown}: the text that arrived does not hash to the sha256 the bridge read")
        return
    arrived.read[path] = ReadFile(shown=shown, text=text, sha256=digest)
    arrived.notes.extend(_note_lines(shown, entry.get("notes")))


def _note_lines(shown: str, notes: object) -> list[str]:
    if not isinstance(notes, list):
        return []
    return [
        f'  <secret_suspect path="{xml_attr(shown)}" line="{xml_attr(str(n.get("line", "")))}" '
        f'pattern="{xml_attr(str(n.get("pattern", "")))}" value_length="{xml_attr(str(n.get("length", "")))}" '
        f'starts="{xml_attr(str(n.get("starts", "")))}"/>'
        for n in notes if isinstance(n, Mapping)
    ]


async def _store_new(client: AsyncHTTPClient, call: _Call) -> str:
    header = call.header
    if not header.title:
        return _refusal(["a new entry needs header.title (or give target.fqn to update one)"])
    prepared = await kt._prepare_entry(
        client, call.project_id,
        type=header.type, title=header.title, content=call.body, format="markdown",
        tags=header.tags, affected_patterns=header.affected_patterns, cited_files=None,
        repo_id=await resolve_repo(call.project_id, header.repo),
    )
    result, report = await kt._store_prepared(client, call.project_id, prepared, entry_type=header.type)
    if result is None:
        return report
    return await _proven(client, call, (str(result.get("fqn", "")), call.body), report)


async def _update(client: AsyncHTTPClient, call: _Call, target: UpdateTarget) -> str:
    body, read_hash = call.body, ""
    if target.append:
        composed, note, read_hash = await kt._compose_append(client, call.project_id, target.fqn, call.body)
        if composed is None:
            unchanged = "this part is already the tail of the entry" if note == kt._ALREADY_APPENDED else note
            return _refusal([f"nothing to append: {unchanged}"])
        body = composed
    data = _update_data(call.header, body)
    asked = kt.UpdateAsked(
        how=f"appended {len(call.body)} chars; body is now {len(body)} chars" if target.append
        else "updated successfully",
        appended=target.append,
        patterns=[from_xml(p) for p in call.header.affected_patterns or []],
        patterns_given=call.header.affected_patterns is not None,
        caller_hash=from_xml(target.expected_content_hash),
        read_hash=read_hash,
    )
    result, receipt = await kt._send_update(client, call.project_id, target.fqn, data, asked)
    if result is None:
        return receipt
    return await _proven(client, call, (target.fqn, body), receipt)


def _update_data(header: EntryHeader, body: str) -> dict[str, object]:
    """The update's fields. The body as assembled; only the typed fields are decoded.

    No ``expected_content_hash`` here: ``kt._send_update`` chooses it (``read_versions``).
    """
    data: dict[str, object] = {"content": body}
    if header.title:
        data["title"] = from_xml(header.title)
    if header.tags is not None:
        data["tags"] = [from_xml(t) for t in header.tags]
    if header.affected_patterns is not None:
        data["affected_patterns"] = [from_xml(p) for p in header.affected_patterns]
    return data


async def _proven(client: AsyncHTTPClient, call: _Call, written: tuple[str, str], receipt: str) -> str:
    """The write's own answer, read back: is the stored body the assembled one?"""
    fqn, body = written
    stored = await client.get_knowledge(call.project_id, fqn)
    entry = _Entry.of(stored, fallback_title=call.header.title)
    matches = entry.content == body
    head = (f'<knowledge_files fqn="{xml_attr(fqn)}" stored="true" body_matches="{str(matches).lower()}" '
            f'content_hash="{xml_attr(entry.content_hash)}" rendered_hash="{entry.hash_of(body)}" '
            f'body_bytes="{len(body.encode("utf-8"))}">')
    verdict = ("  The entry read back after the write is the assembled body, byte for byte."
               if matches else
               "  WARNING: the entry read back after the write is NOT the assembled body — compare "
               "content_hash with rendered_hash, and read the entry before relying on it.")
    return "\n".join([head, verdict, *_file_lines(call), "</knowledge_files>", receipt])


async def _dry_run(client: AsyncHTTPClient, call: _Call, target: UpdateTarget | None) -> str:
    body, entry = call.body, _Entry.typed(call.header)
    if target is not None:
        current = _Entry.of(await client.get_knowledge(call.project_id, target.fqn), fallback_title="")
        entry = current.overlaid_by(call.header)
        if target.append:
            composed, _note, _hash = await kt._compose_append(client, call.project_id, target.fqn, call.body)
            body = composed if composed is not None else body
    head = (f'<knowledge_files stored="false" dry_run="true" rendered_hash="{entry.hash_of(body)}" '
            f'body_bytes="{len(body.encode("utf-8"))}">')
    caveat = ([] if call.header.affected_patterns is not None or target is not None else
              ["  affected_patterns was not given: a real write may infer anchors, and they enter the hash."])
    return "\n".join([head, "  Nothing was written.", *caveat, *_file_lines(call), "</knowledge_files>"])


def _roles(parts: Sequence[FilePart]) -> dict[str, str]:
    """`path → every part it plays, in order`: a file whole and as a diff is `raw,diff`, a diff's base `against`."""
    roles: dict[str, list[str]] = {}
    for part in parts:
        roles.setdefault(part.path, []).append("lines" if part.lines else part.mode)
        if part.mode == "diff":
            roles.setdefault(part.against, []).append("against")
    return {path: ",".join(dict.fromkeys(played)) for path, played in roles.items()}


def _file_lines(call: _Call) -> list[str]:
    modes = _roles(call.parts)
    rows = [
        f'  <file path="{xml_attr(file.shown)}" mode="{xml_attr(modes.get(path, "against"))}" '
        f'bytes="{len(file.text.encode("utf-8"))}" sha256="{xml_attr(file.sha256)}" '
        f'short="{xml_attr(short(file.sha256))}" received="checked"/>'
        for path, file in call.arrived.read.items()
    ]
    return rows + call.arrived.notes


@dataclass(frozen=True)
class _Entry:
    """The fields the body hash covers, as the server holds them (or as this call would set them)."""

    entry_type: str
    title: str
    fmt: str
    tags: list[str]
    patterns: list[str]
    content: str = ""
    content_hash: str = ""

    @classmethod
    def of(cls, stored: Mapping[str, Any], *, fallback_title: str) -> _Entry:
        return cls(
            entry_type=str(stored.get("type") or "note"), title=str(stored.get("title") or fallback_title),
            fmt=str(stored.get("format") or "markdown"), tags=[str(t) for t in stored.get("tags") or []],
            patterns=[str(p) for p in stored.get("affected_patterns") or []],
            content=str(stored.get("content") or ""), content_hash=str(stored.get("content_hash") or ""),
        )

    @classmethod
    def typed(cls, header: EntryHeader) -> _Entry:
        return cls(entry_type=header.type, title=from_xml(header.title), fmt="markdown",
                   tags=[from_xml(t) for t in header.tags or []],
                   patterns=[from_xml(p) for p in header.affected_patterns or []])

    def overlaid_by(self, header: EntryHeader) -> _Entry:
        return _Entry(
            entry_type=self.entry_type, title=from_xml(header.title) or self.title, fmt=self.fmt,
            tags=[from_xml(t) for t in header.tags] if header.tags is not None else self.tags,
            patterns=([from_xml(p) for p in header.affected_patterns]
                      if header.affected_patterns is not None else self.patterns),
        )

    def hash_of(self, body: str) -> str:
        return knowledge_content_hash(entry_type=self.entry_type, title=self.title, content=body, fmt=self.fmt,
                                      tags=self.tags, affected_patterns=self.patterns)
