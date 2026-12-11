"""Canonical v1.0 export envelope builder.

The single source of truth for the output shape is ``knowledge/note/b1f9404e39d64bfab20365ec3b29e08a``.
The invariants enforced here mirror §2 of that document:

1. No Neo4j internal ids in the output.
2. Authors keyed by email (``id`` is the source-project UUID, kept for
   traceability only).
3. Bindings expressed by target FQN.
4. Byte-deterministic JSON — ``sort_keys=True`` plus explicit sort of every
   external array, so identical input always produces identical bytes.
5. UTF-8 without BOM, LF line endings, trailing newline.
6. Timestamps normalised to ``YYYY-MM-DDTHH:MM:SSZ`` (microseconds dropped,
   ``+00:00`` rewritten as ``Z``).
7. ``format_version`` always present.

The builder is deliberately I/O-free: callers resolve UUIDs via an injected
``author_resolver`` so tests and production share one code path.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol

from ai_council_shared.export.fields import (
    CONVENTION_FIELDS,
    KNOWLEDGE_FIELDS,
    REVISION_FIELDS,
    Kind,
    NodeField,
    carried,
    user_id_fields,
)

logger = logging.getLogger(__name__)


#: 1.1 over 1.0: the bundle gained the properties that say how an entry stands
#: (deletion, retirement, provisional and archive stamps, provenance) and the
#: branch anchors of a knowledge entry — optional, so a 1.0 bundle still parses
#: (AF-28). 1.2: a path rule's `path_globs` travel as an array. A 1.1 bundle
#: rendered 2026-09-17..23 carries `null` there, and the parser reads that as
#: absent (ADR-148, `knowledge/note/b1f9404e39d64bfab20365ec3b29e08a` §6). 1.3: `source.repositories`
#: names the repositories the bundle's FQNs and paths are spelled in, so an
#: import into a project whose repository is named differently can rewrite them
#: (ADR-215). Absent from older bundles, which the import then reports. 1.4: a
#: knowledge entry carries its revisions (ADR-233, BR-D4) — every other text of
#: the entry, each with its own anchors — and the head's `based_on`; both are
#: omitted when empty, and `exported_count.knowledge_revisions` counts them.
FORMAT_VERSION = "1.4"
EXPORTER_NAME = "ai-council"
#: Who WROTE a bundle. Two values, one per live writer: ``apoc_on_mutation``
#: (orchestrator's on-mutation backup) and ``user_export`` (the user-facing export).
#:
#: ``dr_restore`` was declared here by the format's founding decision, which listed
#: "DR restore (T12.4) — same bundle" as a third writer. It never became one:
#: The disaster-recovery procedure CONSUMES APOC bundles (§A.6 replays them) and
#: produces none, so no production path could ever set it. Removed 2026-08-26 rather
#: than left as vocabulary nobody writes (AF-157).
#:
#: Removal narrows the WRITE path only. The parser does not check membership — an
#: existing bundle stamped ``dr_restore`` still imports, and ``exporter.mode`` is
#: diagnostic, so nothing downstream branches on it. If a DR restore ever gains its
#: own export step, this is where its mode goes back.
VALID_EXPORTER_MODES = frozenset({"apoc_on_mutation", "user_export"})

# Matches an optional fractional-second part followed by either ``+00:00``
# or ``Z``. Replacement is always ``Z``, making the transform idempotent.
_TIMESTAMP_SUFFIX_RE = re.compile(r"(\.\d+)?(\+00:00|Z)$")


AuthorResolver = Callable[[list[str]], dict[str, str]]


@dataclass(frozen=True)
class ExportRepository:
    """One repository of the source project, as the bundle names it (format 1.3).

    ``name`` is the directory name every FQN and path of that repository carries
    (`file/<name>/…`, ADR-046); ``canonical_url`` recognises the same repository
    under another name in another Council.
    """

    name: str
    canonical_url: str = ""


@dataclass(frozen=True)
class ExportSource:
    """Identifies the source project for the bundle envelope.

    ``repositories`` has no default on purpose: an empty list says "this project
    has no repositories", which is a different fact from "the writer did not
    look", and a default would let a caller say the first while meaning the second.
    """

    project_id: str
    project_name: str
    canonical_url: str
    repositories: tuple[ExportRepository, ...]


class _RepositoryOfProject(Protocol):
    @property
    def name(self) -> str: ...
    @property
    def canonical_url(self) -> str: ...


class _ProjectOfState(Protocol):
    """A project as state-service answers it — only what the envelope's source reads."""

    @property
    def name(self) -> str: ...
    @property
    def repositories(self) -> Sequence[_RepositoryOfProject]: ...


def source_of_project(
    project_id: str, project: _ProjectOfState, *, canonical_url: str,
) -> ExportSource:
    """The envelope's source for a project: its name, and the repositories every FQN and path in
    the bundle is spelled in — so an import into a project whose repository is named differently
    can rewrite them (format 1.3). One projection for every writer of a bundle."""
    return ExportSource(
        project_id=project_id,
        project_name=project.name,
        canonical_url=canonical_url,
        repositories=tuple(
            ExportRepository(name=r.name, canonical_url=r.canonical_url) for r in project.repositories
        ),
    )


@dataclass(frozen=True)
class BranchAnchor:
    """One ``ANCHORED_IN`` edge, flattened for the bundle (ADR-061).

    Carries the branch's identity plus the properties that decide visibility,
    so the export policy can tell a default-branch entry from a private
    feature-branch one without a second query.

    ``incarnation`` is the ANCHOR's, not the branch node's: a branch whose name
    was reused after deletion is a different line of work, and restoring an
    anchor with its original incarnation is what keeps the predecessor's
    knowledge from coming back to life on it.
    """

    name: str
    repo_id: str = ""
    is_default: str = ""
    status: str = ""
    incarnation: str = "1"
    commit_sha: str = ""
    anchor_state: str = ""
    task_id: str = ""


@dataclass(frozen=True)
class RawConvention:
    """Thin typed view of a ``:Convention`` node's properties.

    Fields mirror the Neo4j property schema verbatim — JSON-stringified
    arrays/objects stay as strings, boolean-like properties stay as
    ``"true"``/``"false"`` strings. Canonicalisation happens in the builder.

    The field set is not free-form: it must match the carried properties of
    ``fields.CONVENTION_FIELDS``, and ``test_export_field_registry`` fails the
    build when it drifts.
    """

    fqn: str
    name: str
    description: str
    severity: str
    category: str
    binding_conditions: str
    scope: str
    enabled: str
    author_ids: str
    created_at: str
    updated_at: str
    audience: str = ""
    is_draft: str = ""
    draft_owner_id: str = ""
    deleted_at: str = ""
    deleted_by: str = ""
    retired_by: str = ""
    superseded_by_fqn: str = ""
    seeded_default: str = ""
    seeded_content_hash: str = ""
    # ``list`` (not ``tuple``) because Temporal's default data converter
    # round-trips JSON — tuple fields come back as lists, and the type
    # annotation has to match reality for pyright and for workflow code
    # that routes this dataclass across activity boundaries.
    bindings: list[str] = field(default_factory=list)
    #: `scope="path"` globs, JSON (ADR-111). Empty on every rule that binds
    #: another way, and ABSENT from a bundle written before the field existed —
    #: which is what `omit_when_empty` in the registry promises. The default
    #: serves that parser; the graph decode is pinned complete by its own
    #: registry-derived gate, not by this signature.
    path_globs: str = ""



@dataclass(frozen=True)
class RawKnowledgeRevision:
    """Thin typed view of a ``:KnowledgeRevision`` node — one other text of an entry (ADR-233, BR-D4).

    Its field set matches the carried properties of ``fields.REVISION_FIELDS``, like the entry's.
    """

    revision: str
    title: str
    content: str
    format: str
    tags: str
    author_ids: str
    based_on: str
    tombstone: str
    created_at: str
    provenance_source: str = ""
    provenance_files: str = ""
    provenance_basis: str = ""
    branches: list[BranchAnchor] = field(default_factory=list)


@dataclass(frozen=True)
class RawKnowledgeEntry:
    """Thin typed view of a ``:KnowledgeEntry`` node's properties."""

    fqn: str
    type: str
    title: str
    content: str
    format: str
    tags: str
    affected_patterns: str
    author_ids: str
    created_at: str
    updated_at: str
    deleted_at: str = ""
    is_draft: str = ""
    draft_owner_id: str = ""
    provisional_until: str = ""
    promoted_at: str = ""
    promoted_from_hash: str = ""
    held_reason: str = ""
    held_at: str = ""
    held_lines: str = ""
    held_author_lines: str = ""
    line_unmeasured: str = ""
    archived_at: str = ""
    archived_by: str = ""
    archive_reason: str = ""
    applies_when: str = ""
    #: JSON list of titles this entry used to answer to — see `NODE_FIELDS`. Declared HERE as
    #: well because the registry and this dataclass are two hops of one path, and a field named
    #: in one and not the other does not go missing quietly: it raises `TypeError` on every
    #: export. That noise is the good case; the quiet one is a `response_model` two services
    #: over, which drops what it does not name and tells nobody.
    former_titles: str = ""
    provenance_source: str = ""
    provenance_files: str = ""
    provenance_basis: str = ""
    provenance_work_ref: str = ""
    # AF-232: that this entry was assembled out of others, and out of how many.
    assembled_at: str = ""
    assembled_from_count: str = ""
    #: JSON list of the hashes of the texts the head was edited from (ADR-233, BR-D5).
    based_on: str = ""
    documents: list[str] = field(default_factory=list)
    branches: list[BranchAnchor] = field(default_factory=list)
    revisions: list[RawKnowledgeRevision] = field(default_factory=list)


def _raw_value(record: object, prop: str) -> str:
    """One property off a ``Raw*`` record, as the string Neo4j stores.

    ``or ""`` because a caller may still hand over ``None`` for an absent
    optional property; downstream encoders all expect a string.
    """
    return str(getattr(record, prop, "") or "")


def _users_referenced(record: object, fields: tuple[NodeField, ...]) -> set[str]:
    """User UUIDs one record refers to, by the registry.

    Derived from ``Kind.USER_ID`` / ``Kind.USER_ID_LIST`` rather than from a
    list of names, so a new user-bearing field (``deleted_by``, ``archived_by``)
    is resolved to an email without anyone remembering to extend this. Missed,
    such a field would silently render as an empty email — the bundle keys
    authorship by email (spec §2.3) and a UUID means nothing in another Council.
    """
    used: set[str] = set()
    for f in user_id_fields(fields):
        if f.emit_if and not _neo4j_bool(_raw_value(record, f.emit_if)):
            continue
        value = _raw_value(record, f.prop)
        if not value:
            continue
        if f.kind is Kind.USER_ID_LIST:
            used.update(_parse_json_array_of_strings(value))
        else:
            used.add(value)
    return used


def _knowledge_users(entry: RawKnowledgeEntry) -> set[str]:
    """User UUIDs one entry refers to — its own and those of each of its revisions."""
    used = _users_referenced(entry, KNOWLEDGE_FIELDS)
    for revision in entry.revisions:
        used.update(_users_referenced(revision, REVISION_FIELDS))
    return used


def collect_author_ids(
    conventions: list[RawConvention],
    knowledge_entries: list[RawKnowledgeEntry],
) -> list[str]:
    """Return the sorted, de-duplicated UUIDs referenced by the subgraph.

    Every user reference the field registry declares, not just ``author_ids``:
    a draft's owner, the operator who deleted a convention, the one who
    archived an entry. Used by the APOC debouncer workflow (P0.3.e) to feed
    ``resolve_authors_to_emails`` before invoking the envelope builder.
    """
    used: set[str] = set()
    for conv in conventions:
        used.update(_users_referenced(conv, CONVENTION_FIELDS))
    for ke in knowledge_entries:
        used.update(_knowledge_users(ke))
    return sorted(used)


def build_export_envelope(
    *,
    source: ExportSource,
    exporter_mode: str,
    exporter_version: str,
    exported_at: datetime,
    conventions: list[RawConvention],
    knowledge_entries: list[RawKnowledgeEntry],
    author_resolver: AuthorResolver,
) -> bytes:
    """Return canonical v1.0 bundle as UTF-8 bytes with trailing newline."""
    if exporter_mode not in VALID_EXPORTER_MODES:
        raise ValueError(
            f"unsupported exporter_mode: {exporter_mode!r}; "
            f"expected one of {sorted(VALID_EXPORTER_MODES)}"
        )
    exported_at_str = _format_exported_at(exported_at)

    used_author_ids, parsed_conventions = _collect_conventions(conventions)
    used_from_knowledge, parsed_knowledge = _collect_knowledge(knowledge_entries)
    used_author_ids.update(used_from_knowledge)

    resolved = author_resolver(sorted(used_author_ids)) if used_author_ids else {}

    authors_envelope = [
        {"id": uid, "email": resolved.get(uid, "")}
        for uid in sorted(used_author_ids)
    ]

    convention_objs = [
        _render_convention(conv, author_ids, parsed_bc, resolved)
        for conv, author_ids, parsed_bc in parsed_conventions
    ]
    convention_objs.sort(key=lambda obj: obj["fqn"])

    knowledge_objs = [
        _render_knowledge(ke, author_ids, resolved)
        for ke, author_ids in parsed_knowledge
    ]
    knowledge_objs.sort(key=lambda obj: obj["fqn"])

    envelope: dict[str, Any] = {
        "format_version": FORMAT_VERSION,
        "exported_at": exported_at_str,
        "exporter": {
            "name": EXPORTER_NAME,
            "version": exporter_version,
            "mode": exporter_mode,
        },
        "source": _render_source(source, convention_objs, knowledge_objs),
        "authors": authors_envelope,
        "conventions": convention_objs,
        "knowledge_entries": knowledge_objs,
    }

    text = json.dumps(
        envelope,
        sort_keys=True,
        ensure_ascii=False,
        indent=2,
    )
    return (text + "\n").encode("utf-8")


def _render_source(
    source: ExportSource,
    convention_objs: list[dict[str, Any]],
    knowledge_objs: list[dict[str, Any]],
) -> dict[str, Any]:
    """The ``source`` section: who the bundle came from and how much it holds."""
    return {
        "project_id": source.project_id,
        "project_name": source.project_name,
        "canonical_url": source.canonical_url,
        "repositories": [
            {"name": r.name, "canonical_url": r.canonical_url}
            for r in sorted(source.repositories, key=lambda r: r.name)
        ],
        "exported_count": {
            "conventions": len(convention_objs),
            "knowledge_entries": len(knowledge_objs),
            "convention_bindings": sum(len(c["bindings"]) for c in convention_objs),
            "knowledge_documents": sum(len(k["documents"]) for k in knowledge_objs),
            "knowledge_branch_anchors": sum(len(k["branches"]) for k in knowledge_objs),
            "knowledge_revisions": sum(len(k.get("revisions", [])) for k in knowledge_objs),
        },
    }


# ---------------------------------------------------------------------------
# Parsing + normalisation helpers
# ---------------------------------------------------------------------------


def _collect_conventions(
    conventions: list[RawConvention],
) -> tuple[set[str], list[tuple[RawConvention, list[str], dict[str, Any] | None]]]:
    used: set[str] = set()
    parsed: list[tuple[RawConvention, list[str], dict[str, Any] | None]] = []
    for conv in conventions:
        author_ids = _parse_json_array_of_strings(conv.author_ids)
        used.update(_users_referenced(conv, CONVENTION_FIELDS))
        parsed.append((conv, author_ids, _parse_binding_conditions(conv.binding_conditions)))
    return used, parsed


def _collect_knowledge(
    entries: list[RawKnowledgeEntry],
) -> tuple[set[str], list[tuple[RawKnowledgeEntry, list[str]]]]:
    used: set[str] = set()
    parsed: list[tuple[RawKnowledgeEntry, list[str]]] = []
    for ke in entries:
        author_ids = _parse_json_array_of_strings(ke.author_ids)
        used.update(_knowledge_users(ke))
        parsed.append((ke, author_ids))
    return used, parsed


def _render_convention(
    conv: RawConvention,
    author_ids: list[str],
    binding_conditions: dict[str, Any] | None,
    resolved: dict[str, str],
) -> dict[str, Any]:
    obj = _render_properties(conv, CONVENTION_FIELDS, resolved)
    # Pre-parsed by the collector so the author scan and the render agree on one
    # decode of the same JSON string.
    obj["binding_conditions"] = binding_conditions
    obj["authors"] = [resolved.get(a, "") for a in author_ids]
    obj["bindings"] = [{"target_fqn": t} for t in sorted(conv.bindings)]
    return obj


def _render_knowledge(
    ke: RawKnowledgeEntry,
    author_ids: list[str],
    resolved: dict[str, str],
) -> dict[str, Any]:
    obj = _render_properties(ke, KNOWLEDGE_FIELDS, resolved)
    obj["authors"] = [resolved.get(a, "") for a in author_ids]
    obj["documents"] = [{"target_fqn": t} for t in sorted(ke.documents)]
    obj["branches"] = _render_branch_anchors(ke.branches)
    if ke.revisions:
        obj["revisions"] = [
            _render_revision(revision, resolved)
            for revision in sorted(ke.revisions, key=lambda r: (len(r.revision), r.revision))
        ]
    return obj


def _render_revision(revision: RawKnowledgeRevision, resolved: dict[str, str]) -> dict[str, Any]:
    """One revision of an entry, by the registry, with its own anchors."""
    obj = _render_properties(revision, REVISION_FIELDS, resolved)
    obj["branches"] = _render_branch_anchors(revision.branches)
    return obj


def _render_properties(
    record: object,
    fields: tuple[NodeField, ...],
    resolved: dict[str, str],
) -> dict[str, Any]:
    """Encode every carried property of one record, by the registry.

    The encoder is chosen by ``Kind``, not by property name, so a new timestamp
    or user reference needs no code here at all. Edges are the caller's job —
    they come from a different part of the record.
    """
    obj: dict[str, Any] = {}
    for f in carried(fields):
        if f.kind is Kind.EDGE:
            continue
        if f.emit_if and not _neo4j_bool(_raw_value(record, f.emit_if)):
            continue
        value = _raw_value(record, f.prop)
        if f.omit_when_empty and not value:
            continue
        obj[f.key] = _encode(f, value, resolved)
    return obj


def _encode(
    f: NodeField, value: str, resolved: dict[str, str],
) -> str | bool | list[str] | dict[str, Any] | None:
    """One property, from its Neo4j string form to its canonical JSON form."""
    if f.kind is Kind.TIMESTAMP:
        if not value and f.nullable:
            return None
        return _normalise_timestamp(value)
    if f.kind is Kind.BOOL:
        return _neo4j_bool(value)
    if f.kind is Kind.JSON_LIST:
        return _parse_json_array_of_strings(value)
    if f.kind is Kind.JSON_OBJECT:
        return _parse_binding_conditions(value)
    if f.kind is Kind.USER_ID:
        return resolved.get(value, "")
    if f.kind is Kind.USER_ID_LIST:
        return [resolved.get(uid, "") for uid in _parse_json_array_of_strings(value)]
    return value


def _render_branch_anchors(anchors: list[BranchAnchor]) -> list[dict[str, Any]]:
    """Flatten the anchors, sorted, so the bundle stays byte-deterministic.

    Every key is always present. An anchor whose ``anchor_state`` or ``task_id``
    were dropped when empty would be indistinguishable from one where the
    exporter could not read them, and the import decides visibility from exactly
    these values.
    """
    return [
        {
            "name": a.name,
            "repo_id": a.repo_id,
            "is_default": _neo4j_bool(a.is_default),
            "status": a.status,
            "incarnation": a.incarnation or "1",
            "commit_sha": a.commit_sha,
            "anchor_state": a.anchor_state,
            "task_id": a.task_id,
        }
        for a in sorted(anchors, key=lambda a: (a.name, a.repo_id))
    ]


def _neo4j_bool(raw: str) -> bool:
    """Neo4j stores boolean-like properties as ``"true"``/``"false"`` strings.

    Missing or any non-``"true"`` value is treated as ``False`` — matches the
    invariant that ``is_draft`` defaults to false (export-format §4) and
    ``enabled`` defaults to false when absent (export-format §2).
    """
    return raw == "true"


def _normalise_timestamp(raw: str) -> str:
    """Map Neo4j ISO-8601 UTC timestamps to ``YYYY-MM-DDTHH:MM:SSZ``.

    Idempotent: ``2026-04-20T12:00:00Z`` stays unchanged.
    """
    if not raw:
        return raw
    return _TIMESTAMP_SUFFIX_RE.sub("Z", raw)


def _format_exported_at(dt: datetime) -> str:
    if dt.tzinfo is None:
        raise ValueError("exported_at must be a timezone-aware datetime (UTC)")
    # Coerce to UTC so a non-UTC tzinfo never produces a local-time string
    # with a misleading ``Z`` suffix.
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_json_array_of_strings(raw: str) -> list[str]:
    """Neo4j stores list-of-strings properties as ``json.dumps([...])``.

    Empty string signals an absent array (that convention is enforced by the
    CRUD helpers in graph-service). Returns an empty list in that case.
    """
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        logger.warning("Invalid JSON array in Neo4j property: %r", raw)
        return []
    if not isinstance(parsed, list):
        logger.warning(
            "Expected JSON array, got %s: %r", type(parsed).__name__, raw,
        )
        return []
    return [str(item) for item in parsed]


def _parse_binding_conditions(raw: str) -> dict[str, Any] | None:
    """Convention ``binding_conditions`` is either empty or a JSON object."""
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        logger.warning("Invalid binding_conditions JSON: %r", raw)
        return None
    if not isinstance(parsed, dict):
        logger.warning(
            "Expected binding_conditions object, got %s", type(parsed).__name__,
        )
        return None
    return parsed
