"""Canonical-bundle parser + envelope validator (T12.2.a, P12.2).

Inverse of :mod:`ai_council_shared.export.envelope`.  Validates a
``knowledge/note/b1f9404e39d64bfab20365ec3b29e08a`` v1.0 bundle's structure, version, and count
invariants; returns a typed :class:`ParsedBundle` ready for the
import pipeline (FQN rekeying, author resolution, graph mutations —
T12.2.b/c).

Pure Python: no network, no Neo4j, no Temporal.  Exhaustively
testable against the spec.

Design rationale
----------------

The output dataclasses (:class:`ImportedConvention` /
:class:`ImportedKnowledgeEntry`) intentionally differ from the
serialiser-side :class:`RawConvention` / :class:`RawKnowledgeEntry`:

* The Raw* views mirror Neo4j storage (booleans as ``"true"`` strings,
  arrays as JSON-encoded strings, no resolved author emails).
* The Imported* views carry the **decoded** runtime representation
  (real ``bool``, ``list[str]``, author **emails** already extracted
  from ``authors[]``) — what the import pipeline actually needs.

The boundary is sharp: the parser hands the importer values it can
write directly; the importer does not re-parse the bundle a second
time.

Versioning policy (spec §6)
---------------------------

* **Major mismatch** (e.g. parser supports ``1.x`` but bundle is
  ``2.0``) → reject with :class:`InvalidBundleError` code
  ``UnsupportedFormatVersion``.
* **Minor forward** (parser is ``1.0``, bundle is ``1.99``) →
  accepted; unknown top-level fields surface in
  ``ParsedBundle.unknown_top_level_fields`` for the caller to log at
  INFO; unknown per-entry fields are silently dropped.
* **Unknown enum values** (e.g. ``severity = "future-severity"``) →
  accepted verbatim.  The parser is a structural validator, not a
  domain-rules validator — downstream consumers decide what to do
  with new enum members.

Count consistency (spec §7 step 1)
----------------------------------

The bundle's ``source.exported_count`` is checked against the actual
array lengths.  A mismatch raises :class:`InvalidBundleError` code
``ExportedCountMismatch``.  This is **durability-critical**: silently
accepting a truncated backup would let a missing convention go
undetected until the DR scenario C re-import, at which point the
data is gone forever (cf. ADR-023).
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from typing import Any

from ai_council_shared.export.fields import (
    CONVENTION_FIELDS,
    KNOWLEDGE_FIELDS,
    REVISION_FIELDS,
    Kind,
    NodeField,
    carried,
    required_bundle_keys,
)

logger = logging.getLogger(__name__)


# The major-version this parser understands.  Bump together with the
# format spec's `format_version` major component.  Minor-version
# advances do NOT require a parser bump per §6.
SUPPORTED_MAJOR_VERSION = 1


# Reason codes — machine-friendly for the caller (api-gateway maps to
# HTTP statuses, MCP tool surfaces in the error envelope).
_CODE_INVALID_JSON = "InvalidJSON"
_CODE_NOT_AN_OBJECT = "NotAnObject"
_CODE_MISSING_FIELD = "MissingRequiredField"
_CODE_WRONG_TYPE = "WrongType"
_CODE_UNSUPPORTED_VERSION = "UnsupportedFormatVersion"
_CODE_COUNT_MISMATCH = "ExportedCountMismatch"
# DuplicateFqn caught by self-review (T12.2.a closing).  The envelope
# builder does not de-dup the input list; a bundle containing two
# entries with the same FQN would silently overwrite during the
# downstream upsert step.  Detecting at parse time fails loud rather
# than risking silent data loss at import.
_CODE_DUPLICATE_FQN = "DuplicateFqn"


# Top-level fields required by the spec; everything else is permitted
# and surfaced in `unknown_top_level_fields` for caller-side logging.
_REQUIRED_TOP_LEVEL = (
    "format_version",
    "exported_at",
    "exporter",
    "source",
    "authors",
    "conventions",
    "knowledge_entries",
)
_REQUIRED_SOURCE = (
    "project_id",
    "project_name",
    "canonical_url",
    "exported_count",
)
#: ``knowledge_branch_anchors`` arrived with format 1.1 and is therefore NOT
#: required: a 1.0 bundle has no anchors to count, and demanding the key would
#: reject every bundle written before branches reached this seam.
_REQUIRED_EXPORTED_COUNT = (
    "conventions",
    "knowledge_entries",
    "convention_bindings",
    "knowledge_documents",
)
_OPTIONAL_EXPORTED_COUNT = ("knowledge_branch_anchors", "knowledge_revisions")
_REQUIRED_EXPORTER = ("name", "version", "mode")
# Derived from the field registry, not listed: a key is mandatory exactly when
# the renderer always emits it. Everything introduced after 1.0 is omitted when
# empty and is therefore optional here, which is what keeps 1.0 bundles
# readable (AF-28).
_REQUIRED_CONVENTION = required_bundle_keys(CONVENTION_FIELDS)
_REQUIRED_KNOWLEDGE = required_bundle_keys(KNOWLEDGE_FIELDS)
_REQUIRED_REVISION = required_bundle_keys(REVISION_FIELDS)


class InvalidBundleError(Exception):
    """Bundle failed validation.

    ``code`` is a stable machine-readable identifier (e.g.
    ``UnsupportedFormatVersion`` or ``ExportedCountMismatch``); callers
    branch on this to surface domain-specific HTTP statuses without
    parsing the human-readable ``detail``.
    """

    def __init__(self, code: str, detail: str) -> None:
        self.code = code
        self.detail = detail
        super().__init__(f"{code}: {detail}")


@dataclass(frozen=True)
class ImportedAuthor:
    """Author entry decoded from the bundle's ``authors[]`` array."""

    id: str
    email: str


@dataclass(frozen=True)
class ImportedRepository:
    """One repository of the SOURCE project, from ``source.repositories`` (format 1.3).

    ``name`` is the directory name FQNs and paths carry (`file/<name>/…`, ADR-046), which is what an
    import into a project whose repository is named differently has to rewrite;
    ``canonical_url`` is what recognises the same repository under another name in another
    Council.
    """

    name: str
    canonical_url: str = ""


@dataclass(frozen=True)
class ImportedConvention:
    """Parsed convention ready for the import pipeline.

    All values are decoded into their runtime forms — caller does not
    need to re-parse JSON strings or `"true"`/`"false"` markers.  FQN
    is the ORIGINAL source FQN; T12.2.b rekeys it to the target
    project.  Bindings are flat lists of target FQNs (the bundle's
    ``[{"target_fqn": "..."}]`` envelope shape is collapsed here).
    """

    fqn: str
    name: str
    description: str
    severity: str
    category: str
    binding_conditions: dict[str, Any] | None
    scope: str
    enabled: bool
    author_emails: list[str]
    created_at: str
    updated_at: str
    is_draft: bool
    # Who the rule is written for. Absent in a 1.0 bundle and decoded to the
    # registry default there — the same value the delivery filter coalesces to.
    audience: str = "authoring"
    draft_owner_email: str = ""
    # The three distinct reasons a rule can be inactive. Collapsing them into
    # ``enabled`` is what let a policy re-sync revive an operator's deletion.
    deleted_at: str = ""
    deleted_by_email: str = ""
    retired_by: str = ""
    superseded_by_fqn: str = ""
    seeded_default: str = ""
    seeded_content_hash: str = ""
    # `scope="path"` globs (ADR-111). Absent in a bundle written before the
    # field, which is what `omit_when_empty` promises; empty then means the rule
    # binds another way, never "every path".
    path_globs: list[str] = field(default_factory=list)
    binding_target_fqns: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class ImportedBranchAnchor:
    """One branch anchor decoded from a knowledge entry's ``branches[]``.

    ``name`` is the only field that identifies anything in the target project:
    ``repo_id`` is a source-project UUID and is kept for diagnostics, not for
    matching.
    """

    name: str
    repo_id: str = ""
    is_default: bool = False
    status: str = ""
    incarnation: str = "1"
    commit_sha: str = ""
    anchor_state: str = ""
    task_id: str = ""


@dataclass(frozen=True)
class ImportedRevision:
    """One revision decoded from a knowledge entry's ``revisions[]`` (format 1.4; ADR-233, BR-D4).

    ``revision`` is the source's number: the order of the entry's texts, not an address in the target.
    """

    revision: str
    title: str
    content: str
    format: str
    tags: list[str]
    author_emails: list[str]
    based_on: list[str]
    tombstone: bool
    created_at: str
    provenance_source: str = ""
    provenance_files: list[str] = field(default_factory=list)
    provenance_basis: str = ""
    branch_anchors: list[ImportedBranchAnchor] = field(default_factory=list)


@dataclass(frozen=True)
class ImportedKnowledgeEntry:
    """Parsed knowledge entry ready for the import pipeline."""

    fqn: str
    type: str
    title: str
    content: str
    format: str
    tags: list[str]
    affected_patterns: list[str]
    author_emails: list[str]
    created_at: str
    updated_at: str
    deleted_at: str
    is_draft: bool
    draft_owner_email: str = ""
    # How the entry stands, as opposed to what it says. Absent from a 1.0
    # bundle, in which case the entry genuinely carries no such state.
    provisional_until: str = ""
    promoted_at: str = ""
    promoted_from_hash: str = ""
    held_reason: str = ""
    held_at: str = ""
    held_lines: str = ""
    held_author_lines: str = ""
    line_unmeasured: str = ""
    archived_at: str = ""
    archived_by_email: str = ""
    archive_reason: str = ""
    applies_when: str = ""
    #: Titles this entry used to answer to. Carried across a copy for the reason the
    #: registry gives: an import that drops it reproduces on the target project the exact
    #: loss the property exists to prevent — every path that reached the entry by its
    #: former wording, gone, silently, on arrival.
    former_titles: str = ""
    provenance_source: str = ""
    provenance_files: list[str] = field(default_factory=list)
    provenance_basis: str = ""
    provenance_work_ref: str = ""
    # AF-232: an assembled entry stays labelled an assembly across the boundary.
    assembled_at: str = ""
    assembled_from_count: str = ""
    #: Hashes of the texts the head was edited from (ADR-233, BR-D5); absent before format 1.4.
    based_on: list[str] = field(default_factory=list)
    document_target_fqns: list[str] = field(default_factory=list)
    branch_anchors: list[ImportedBranchAnchor] = field(default_factory=list)
    #: The entry's other texts, by number; absent before format 1.4.
    revisions: list[ImportedRevision] = field(default_factory=list)


@dataclass(frozen=True)
class ParsedBundle:
    """Top-level decoded bundle ready for the import pipeline."""

    format_version: str
    exported_at: str
    exporter_mode: str
    exporter_version: str
    source_project_id: str
    source_project_name: str
    source_canonical_url: str
    exported_count: dict[str, int]
    authors: list[ImportedAuthor]
    conventions: list[ImportedConvention]
    knowledge_entries: list[ImportedKnowledgeEntry]
    # Surfaced for INFO logging — minor-bump bundles may add new
    # top-level arrays the current parser does not understand yet
    # (spec §6).  Operator-facing tooling shows these so versioned
    # gaps are visible without grepping logs.
    unknown_top_level_fields: list[str] = field(default_factory=list)
    #: The source project's repositories (format 1.3). ``None`` when the bundle predates them:
    #: "the bundle did not say" is a different answer from "the project had none", and only the
    #: first one means an import cannot tell which repository a reference was in.
    source_repositories: list[ImportedRepository] | None = None


def parse_bundle(raw: bytes) -> ParsedBundle:
    """Parse + validate a canonical-JSON bundle.

    Raises :class:`InvalidBundleError` on any structural / version /
    count violation.  Returns a fully-decoded :class:`ParsedBundle`
    otherwise.

    The caller is responsible for downstream semantics:
    project-ownership gate (api-gateway), FQN rekeying (T12.2.b),
    author resolution against the target instance (T12.2.b),
    and graph mutations (T12.2.c).
    """
    obj = _load_json(raw)
    if not isinstance(obj, dict):
        raise InvalidBundleError(
            _CODE_NOT_AN_OBJECT,
            f"top-level value must be a JSON object, got {type(obj).__name__}",
        )

    _require_fields(obj, _REQUIRED_TOP_LEVEL, "")
    format_version = _require_str(obj, "format_version", "")
    _validate_format_version(format_version)

    exported_at = _require_str(obj, "exported_at", "")

    exporter = _require_dict(obj, "exporter", "")
    _require_fields(exporter, _REQUIRED_EXPORTER, "exporter")
    exporter_mode = _require_str(exporter, "mode", "exporter")
    exporter_version = _require_str(exporter, "version", "exporter")

    source = _require_dict(obj, "source", "")
    _require_fields(source, _REQUIRED_SOURCE, "source")
    project_id = _require_nonempty_str(source, "project_id", "source")
    project_name = _require_str(source, "project_name", "source")
    canonical_url = _require_nonempty_str(source, "canonical_url", "source")

    exported_count = _parse_exported_count(source)

    authors = _parse_authors(_require_list(obj, "authors", ""))
    conventions = _parse_conventions(_require_list(obj, "conventions", ""))
    knowledge_entries = _parse_knowledge_entries(
        _require_list(obj, "knowledge_entries", ""),
    )

    _validate_counts(conventions, knowledge_entries, exported_count)
    _check_unique_fqns(conventions, knowledge_entries)

    unknown = sorted(set(obj.keys()) - set(_REQUIRED_TOP_LEVEL))
    if unknown:
        logger.info(
            "parse_bundle: ignoring unknown top-level fields (forward-compat): %s",
            unknown,
        )

    return ParsedBundle(
        format_version=format_version,
        exported_at=exported_at,
        exporter_mode=exporter_mode,
        exporter_version=exporter_version,
        source_project_id=project_id,
        source_project_name=project_name,
        source_canonical_url=canonical_url,
        exported_count=exported_count,
        authors=authors,
        conventions=conventions,
        knowledge_entries=knowledge_entries,
        unknown_top_level_fields=unknown,
        source_repositories=_parse_source_repositories(source),
    )


def _parse_exported_count(source: dict[str, Any]) -> dict[str, int]:
    exported_count_raw = _require_dict(source, "exported_count", "source")
    _require_fields(
        exported_count_raw, _REQUIRED_EXPORTED_COUNT, "source.exported_count",
    )
    exported_count = {
        k: _require_int(exported_count_raw, k, "source.exported_count")
        for k in _REQUIRED_EXPORTED_COUNT
    }
    # Counts a later minor version added. Read when present, absent without
    # complaint when the bundle predates them (spec §6).
    exported_count.update({
        k: _require_int(exported_count_raw, k, "source.exported_count")
        for k in _OPTIONAL_EXPORTED_COUNT
        if k in exported_count_raw
    })
    return exported_count


def _parse_source_repositories(
    source: dict[str, Any],
) -> list[ImportedRepository] | None:
    """``source.repositories`` (format 1.3), or ``None`` for a bundle that predates it."""
    if "repositories" not in source:
        return None
    out: list[ImportedRepository] = []
    for idx, item in enumerate(_require_list(source, "repositories", "source")):
        path = f"source.repositories[{idx}]"
        if not isinstance(item, dict):
            raise InvalidBundleError(
                _CODE_WRONG_TYPE, f"{path} must be an object, got {type(item).__name__}",
            )
        _require_fields(item, ("name",), path)
        out.append(ImportedRepository(
            name=_require_nonempty_str(item, "name", path),
            canonical_url=str(item.get("canonical_url", "") or ""),
        ))
    return out


# ---------------------------------------------------------------------------
# Helpers — structural validation
# ---------------------------------------------------------------------------


def _load_json(raw: bytes) -> Any:  # noqa: ANN401 — JSON is heterogeneous
    if not raw:
        raise InvalidBundleError(_CODE_INVALID_JSON, "bundle is empty")
    try:
        # ``utf-8-sig`` silently strips a UTF-8 BOM if present.  Bundles
        # written by some Windows tools / editors prepend one; without
        # this, ``json.loads`` would surface a cryptic «Unexpected
        # UTF-8 BOM» error.  Plain UTF-8 input is unaffected (the
        # codec is a strict superset).
        return json.loads(raw.decode("utf-8-sig"))
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise InvalidBundleError(
            _CODE_INVALID_JSON, f"could not parse bundle JSON: {exc}",
        ) from exc


def _require_fields(
    obj: dict[str, Any], required: tuple[str, ...], path: str,
) -> None:
    missing = [k for k in required if k not in obj]
    if missing:
        # Prefix with `path.` when reporting nested missing fields so
        # the caller can pinpoint the exact location in the bundle.
        prefix = f"{path}." if path else ""
        raise InvalidBundleError(
            _CODE_MISSING_FIELD,
            f"missing required field(s): {[prefix + m for m in missing]}",
        )


def _require_str(obj: dict[str, Any], key: str, path: str) -> str:
    val = obj[key]
    if not isinstance(val, str):
        prefix = f"{path}." if path else ""
        raise InvalidBundleError(
            _CODE_WRONG_TYPE,
            f"{prefix}{key} must be a string, got {type(val).__name__}",
        )
    return val


def _require_nonempty_str(obj: dict[str, Any], key: str, path: str) -> str:
    val = _require_str(obj, key, path)
    if not val:
        prefix = f"{path}." if path else ""
        raise InvalidBundleError(
            _CODE_MISSING_FIELD, f"{prefix}{key} must be non-empty",
        )
    return val


def _require_int(obj: dict[str, Any], key: str, path: str) -> int:
    val = obj[key]
    # bool is an int subclass in Python — disambiguate so an accidental
    # `true` in a count slot doesn't masquerade as 1.
    if isinstance(val, bool) or not isinstance(val, int):
        prefix = f"{path}." if path else ""
        raise InvalidBundleError(
            _CODE_WRONG_TYPE,
            f"{prefix}{key} must be an int, got {type(val).__name__}",
        )
    return val


def _require_dict(obj: dict[str, Any], key: str, path: str) -> dict[str, Any]:
    val = obj[key]
    if not isinstance(val, dict):
        prefix = f"{path}." if path else ""
        raise InvalidBundleError(
            _CODE_WRONG_TYPE,
            f"{prefix}{key} must be an object, got {type(val).__name__}",
        )
    return val


def _require_list(obj: dict[str, Any], key: str, path: str) -> list[Any]:
    val = obj[key]
    if not isinstance(val, list):
        prefix = f"{path}." if path else ""
        raise InvalidBundleError(
            _CODE_WRONG_TYPE,
            f"{prefix}{key} must be an array, got {type(val).__name__}",
        )
    return val


def _optional_list_of_str(obj: dict[str, Any], key: str, path: str) -> list[str]:
    val = obj.get(key, [])
    if not isinstance(val, list):
        prefix = f"{path}." if path else ""
        raise InvalidBundleError(
            _CODE_WRONG_TYPE,
            f"{prefix}{key} must be an array, got {type(val).__name__}",
        )
    return [str(v) for v in val]


def _validate_format_version(value: str) -> None:
    """Reject everything except ``<SUPPORTED_MAJOR>.<n>`` strings."""
    parts = value.split(".")
    if len(parts) != 2:
        raise InvalidBundleError(
            _CODE_UNSUPPORTED_VERSION,
            f"format_version must be 'MAJOR.MINOR' (got {value!r})",
        )
    try:
        major = int(parts[0])
        int(parts[1])  # minor must parse but value is unconstrained
    except ValueError as exc:
        raise InvalidBundleError(
            _CODE_UNSUPPORTED_VERSION,
            f"format_version must be numeric (got {value!r})",
        ) from exc
    if major != SUPPORTED_MAJOR_VERSION:
        raise InvalidBundleError(
            _CODE_UNSUPPORTED_VERSION,
            f"format_version major {major} not supported "
            f"(parser supports major {SUPPORTED_MAJOR_VERSION}, got {value!r})",
        )


# ---------------------------------------------------------------------------
# Per-element decoders
# ---------------------------------------------------------------------------


def _parse_authors(raw_authors: list[Any]) -> list[ImportedAuthor]:
    result: list[ImportedAuthor] = []
    for idx, item in enumerate(raw_authors):
        if not isinstance(item, dict):
            raise InvalidBundleError(
                _CODE_WRONG_TYPE,
                f"authors[{idx}] must be an object, got {type(item).__name__}",
            )
        _require_fields(item, ("id", "email"), f"authors[{idx}]")
        result.append(
            ImportedAuthor(
                id=_require_str(item, "id", f"authors[{idx}]"),
                email=_require_str(item, "email", f"authors[{idx}]"),
            ),
        )
    return result


def _parse_conventions(raw_list: list[Any]) -> list[ImportedConvention]:
    result: list[ImportedConvention] = []
    for idx, item in enumerate(raw_list):
        if not isinstance(item, dict):
            raise InvalidBundleError(
                _CODE_WRONG_TYPE,
                f"conventions[{idx}] must be an object, got {type(item).__name__}",
            )
        path = f"conventions[{idx}]"
        _require_fields(item, _REQUIRED_CONVENTION, path)

        result.append(
            ImportedConvention(
                **_decode_properties(item, CONVENTION_FIELDS, path),
                binding_target_fqns=_parse_target_fqn_list(
                    _require_list(item, "bindings", path), f"{path}.bindings",
                ),
            ),
        )
    return result


def _decode_properties(
    item: dict[str, Any], fields: tuple[NodeField, ...], path: str,
) -> dict[str, Any]:
    """Decode every carried property of one bundle record, by the registry.

    Mandatory fields are validated with the same specific error codes as before;
    the fields that arrived after 1.0 are read as absent when missing, which is
    the whole reason a minor bump does not break older bundles. The decoder is
    chosen by ``Kind``, so a new timestamp or user reference is decoded here
    without a line of new code — the hop that used to be forgotten (AF-28).
    """
    out: dict[str, Any] = {}
    for f in carried(fields):
        if f.kind is Kind.EDGE:
            continue
        required = not f.omit_when_empty and not f.emit_if
        out[f.attr] = _decode_property(item, f, path, required=required)
    return out


def _decode_property(
    item: dict[str, Any], f: NodeField, path: str, *, required: bool,
) -> str | bool | list[str] | dict[str, Any] | None:
    key = f.key
    if f.kind is Kind.BOOL:
        if not required:
            return bool(item.get(key, False))
        return _require_bool(item, key, path)
    if f.kind in (Kind.JSON_LIST, Kind.USER_ID_LIST):
        if not required and item.get(key) is None:
            # An optional list written as `null` is absent. Bundles rendered between ADR-111 and
            # ADR-148 carry `"path_globs": null` for every path rule — the object encoder's output
            # for a list — and refusing them would refuse a whole week of backups (ADR-148).
            return []
        return _optional_list_of_str(item, key, path)
    if f.kind is Kind.JSON_OBJECT:
        value = item.get(key)
        if value is not None and not isinstance(value, dict):
            raise InvalidBundleError(
                _CODE_WRONG_TYPE,
                f"{path}.{key} must be object or null, got {type(value).__name__}",
            )
        return value
    if f.kind is Kind.IDENTITY:
        return _require_nonempty_str(item, key, path)
    # Every remaining kind is a plain string on the wire. ``nullable`` fields
    # are the ones the 1.0 spec declared "string or null", so they need the
    # explicit type check that ``_require_str`` would fail on a ``None``.
    if f.nullable or not required:
        value = item.get(key)
        if value is not None and not isinstance(value, str):
            raise InvalidBundleError(
                _CODE_WRONG_TYPE,
                f"{path}.{key} must be string or null, got {type(value).__name__}",
            )
        return value or ""
    return _require_str(item, key, path)


def _parse_knowledge_entries(
    raw_list: list[Any],
) -> list[ImportedKnowledgeEntry]:
    result: list[ImportedKnowledgeEntry] = []
    for idx, item in enumerate(raw_list):
        if not isinstance(item, dict):
            raise InvalidBundleError(
                _CODE_WRONG_TYPE,
                f"knowledge_entries[{idx}] must be an object, got "
                f"{type(item).__name__}",
            )
        path = f"knowledge_entries[{idx}]"
        _require_fields(item, _REQUIRED_KNOWLEDGE, path)

        result.append(
            ImportedKnowledgeEntry(
                **_decode_properties(item, KNOWLEDGE_FIELDS, path),
                document_target_fqns=_parse_target_fqn_list(
                    _require_list(item, "documents", path), f"{path}.documents",
                ),
                branch_anchors=_parse_branch_anchors(
                    item.get("branches", []), f"{path}.branches",
                ),
                revisions=_parse_revisions(item.get("revisions", []), f"{path}.revisions"),
            ),
        )
    return result


def _parse_revisions(raw: object, path: str) -> list[ImportedRevision]:
    """Decode ``revisions[]``, absent from every bundle before format 1.4 — by the registry, like the entry."""
    if not raw:
        return []
    if not isinstance(raw, list):
        raise InvalidBundleError(
            _CODE_WRONG_TYPE,
            f"{path} must be an array, got {type(raw).__name__}",
        )
    revisions: list[ImportedRevision] = []
    for idx, item in enumerate(raw):
        if not isinstance(item, dict):
            raise InvalidBundleError(
                _CODE_WRONG_TYPE,
                f"{path}[{idx}] must be an object, got {type(item).__name__}",
            )
        at = f"{path}[{idx}]"
        _require_fields(item, _REQUIRED_REVISION, at)
        revisions.append(
            ImportedRevision(
                **_decode_properties(item, REVISION_FIELDS, at),
                branch_anchors=_parse_branch_anchors(item.get("branches", []), f"{at}.branches"),
            ),
        )
    return revisions


def _parse_branch_anchors(
    raw: object, path: str,
) -> list[ImportedBranchAnchor]:
    """Decode ``branches[]``, absent in every 1.0 bundle.

    An anchor with no branch name is dropped rather than refused: it cannot be
    matched against anything in the target project, and rejecting the whole
    bundle over one unusable anchor would trade real knowledge for tidiness.
    """
    if not raw:
        return []
    if not isinstance(raw, list):
        raise InvalidBundleError(
            _CODE_WRONG_TYPE,
            f"{path} must be an array, got {type(raw).__name__}",
        )
    anchors: list[ImportedBranchAnchor] = []
    for idx, item in enumerate(raw):
        if not isinstance(item, dict):
            raise InvalidBundleError(
                _CODE_WRONG_TYPE,
                f"{path}[{idx}] must be an object, got {type(item).__name__}",
            )
        name = str(item.get("name", ""))
        if not name:
            logger.warning("%s[%d] has no branch name — dropped", path, idx)
            continue
        anchors.append(
            ImportedBranchAnchor(
                name=name,
                repo_id=str(item.get("repo_id", "")),
                is_default=bool(item.get("is_default", False)),
                status=str(item.get("status", "")),
                incarnation=str(item.get("incarnation", "") or "1"),
                commit_sha=str(item.get("commit_sha", "")),
                anchor_state=str(item.get("anchor_state", "")),
                task_id=str(item.get("task_id", "")),
            ),
        )
    return anchors


def _require_bool(obj: dict[str, Any], key: str, path: str) -> bool:
    val = obj[key]
    if not isinstance(val, bool):
        prefix = f"{path}." if path else ""
        raise InvalidBundleError(
            _CODE_WRONG_TYPE,
            f"{prefix}{key} must be a boolean, got {type(val).__name__}",
        )
    return val


def _parse_target_fqn_list(items: list[Any], path: str) -> list[str]:
    out: list[str] = []
    for idx, item in enumerate(items):
        if not isinstance(item, dict):
            raise InvalidBundleError(
                _CODE_WRONG_TYPE,
                f"{path}[{idx}] must be an object, got {type(item).__name__}",
            )
        fqn = item.get("target_fqn")
        if not isinstance(fqn, str) or not fqn:
            raise InvalidBundleError(
                _CODE_MISSING_FIELD,
                f"{path}[{idx}].target_fqn must be a non-empty string",
            )
        out.append(fqn)
    return out


# ---------------------------------------------------------------------------
# Cross-cutting invariants
# ---------------------------------------------------------------------------


def _validate_counts(
    conventions: list[ImportedConvention],
    knowledge_entries: list[ImportedKnowledgeEntry],
    declared: dict[str, int],
) -> None:
    """Check that ``source.exported_count`` matches actual array shape.

    Durability-critical (cf. ADR-023, spec §7 step 1).  A truncated
    backup with miscounted exported_count would otherwise be silently
    accepted by the importer.
    """
    actual = {
        "conventions": len(conventions),
        "knowledge_entries": len(knowledge_entries),
        "convention_bindings": sum(len(c.binding_target_fqns) for c in conventions),
        "knowledge_documents": sum(
            len(k.document_target_fqns) for k in knowledge_entries
        ),
        "knowledge_branch_anchors": sum(
            len(k.branch_anchors) for k in knowledge_entries
        ),
        "knowledge_revisions": sum(len(k.revisions) for k in knowledge_entries),
    }
    # A key the bundle does not declare is not a mismatch: format 1.0 knew
    # nothing about branch anchors, and a 1.0 bundle legitimately has none to
    # count. Only what the exporter claimed is checked against what arrived.
    mismatches = [
        f"{k}: expected={declared[k]} actual={actual[k]}"
        for k in actual
        if k in declared and declared[k] != actual[k]
    ]
    if mismatches:
        raise InvalidBundleError(
            _CODE_COUNT_MISMATCH,
            "source.exported_count does not match actual bundle shape — "
            + "; ".join(mismatches),
        )


def _check_unique_fqns(
    conventions: list[ImportedConvention],
    knowledge_entries: list[ImportedKnowledgeEntry],
) -> None:
    """Reject bundles that carry the same FQN twice.

    Spec §2 makes FQN the cross-storage identifier; the envelope
    builder sorts but does not de-dup, so two entries with the same
    FQN would land in the bundle verbatim.  Downstream upsert keys on
    FQN — the second occurrence would silently overwrite the first.
    Pinning this at the parser converts silent data loss to a loud
    operator-actionable error.
    """
    duplicates: list[str] = []
    seen: set[str] = set()
    for conv in conventions:
        if conv.fqn in seen:
            duplicates.append(f"conventions: {conv.fqn}")
        seen.add(conv.fqn)
    seen.clear()
    for ke in knowledge_entries:
        if ke.fqn in seen:
            duplicates.append(f"knowledge_entries: {ke.fqn}")
        seen.add(ke.fqn)
    if duplicates:
        raise InvalidBundleError(
            _CODE_DUPLICATE_FQN,
            "bundle contains duplicate FQNs (downstream upsert would "
            "silently overwrite): " + "; ".join(duplicates),
        )


__all__ = [
    "SUPPORTED_MAJOR_VERSION",
    "ImportedAuthor",
    "ImportedConvention",
    "ImportedKnowledgeEntry",
    "ImportedRevision",
    "InvalidBundleError",
    "ParsedBundle",
    "parse_bundle",
]
