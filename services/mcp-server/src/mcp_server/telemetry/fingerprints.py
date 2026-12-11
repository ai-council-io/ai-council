"""Per-tool PII-safe args fingerprint extractors.

Each MCP tool registers one extractor. Extractors return **only** whitelisted
categorical fields (booleans, lengths, counts, type names) — never raw
strings, file contents, patterns, paths, or user prompt text.

The automated PII gate (``tests/unit/test_mcp_server/test_pii_gate.py``)
enforces two invariants:

1. Every tool known to ``mcp._tool_manager._tools`` has a registered
   extractor in :data:`REGISTRY` — the open tools' from this module, the build
   extension's from ``McpExtension.fingerprint_extractors``.
2. Given a synthetic args dict containing obvious secrets, no extractor
   leaks any of those literal strings into its output.
"""
from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from typing import get_args

from ai_council_shared.convention_binding import (
    ConventionAudience,
    ConventionCategory,
    ConventionScope,
    ConventionSeverity,
)
from ai_council_shared.telemetry.mcp_middleware import ToolRegistry
from ai_council_shared.vector_collections import SEARCHABLE_COLLECTIONS

from mcp_server.extension import build_extension

# ---------------------------------------------------------------------------
# Extractor helpers
# ---------------------------------------------------------------------------


def _has(val: object) -> str:
    return "true" if val not in (None, "", 0, False, [], {}) else "false"


def _len(val: object) -> str:
    if val is None:
        return "0"
    try:
        return str(len(val))  # type: ignore[arg-type]
    except Exception:
        return "0"


def _int(val: object) -> str:
    if val is None:
        return "0"
    try:
        return str(int(val))  # type: ignore[arg-type]
    except Exception:
        return "0"


def _bool(val: object) -> str:
    return "true" if bool(val) else "false"


# ---------------------------------------------------------------------------
# Extractor class
# ---------------------------------------------------------------------------


_ExtractFn = Callable[[dict[str, object]], dict[str, str]]


class _Lambda:
    """Tiny adapter so plain functions satisfy the ``ToolArgsFingerprintExtractor`` protocol."""

    def __init__(self, fn: _ExtractFn) -> None:
        self._fn = fn

    def extract(self, args: dict[str, object]) -> dict[str, str]:
        result = self._fn(args)
        return {str(k): str(v) for k, v in (result or {}).items()}


# ---------------------------------------------------------------------------
# Per-tool extractors
# ---------------------------------------------------------------------------


def _list_projects(_args: dict[str, object]) -> dict[str, str]:
    return {"has_args": "false"}


def _get_project_overview(args: dict[str, object]) -> dict[str, str]:
    return {"project_provided": _has(args.get("project"))}


def _explore_entity(args: dict[str, object]) -> dict[str, str]:
    fqn = args.get("fqn") or ""
    fqn_str = str(fqn)
    return {
        "has_fqn": _has(fqn),
        "fqn_depth": str(fqn_str.count(".")) if fqn_str else "0",
        "project_provided": _has(args.get("project")),
        "snippet_lines": _int(args.get("snippet_lines")),
        "include_tests": _bool(args.get("include_tests")),
    }


_DEP_GRAPH_LEVELS = frozenset({"module", "package", "class", "function"})


def _get_dependency_graph(args: dict[str, object]) -> dict[str, str]:
    level = str(args.get("level") or "module")
    return {
        "project_provided": _has(args.get("project")),
        "level": level if level in _DEP_GRAPH_LEVELS else "other",
        "depth": _int(args.get("depth")),
        "has_start_fqn": _has(args.get("start_fqn")),
        "include_tests": _bool(args.get("include_tests")),
    }


def _find_usages(args: dict[str, object]) -> dict[str, str]:
    fqn_str = str(args.get("fqn") or "")
    return {
        "has_fqn": _has(args.get("fqn")),
        "fqn_depth": str(fqn_str.count(".")) if fqn_str else "0",
        "project_provided": _has(args.get("project")),
        "limit": _int(args.get("limit")),
        "include_tests": _bool(args.get("include_tests")),
    }


def _find_path(args: dict[str, object]) -> dict[str, str]:
    return {
        "has_from": _has(args.get("from_fqn")),
        "has_to": _has(args.get("to_fqn")),
        "project_provided": _has(args.get("project")),
        "max_depth": _int(args.get("max_depth")),
        "rels_provided": _has(args.get("rels")),
    }


#: Collection values this fingerprint records verbatim; anything else becomes "other".
#: Derived from the shared registry rather than listed: the hand-written version was one
#: of four independent omissions of the knowledge collection (AF-144), and here the cost
#: was silent — a search of it would have been fingerprinted as an unknown value, so the
#: telemetry would have shown the capability as unused rather than as missing.
_SEARCH_COLLECTIONS = frozenset({"all", *SEARCHABLE_COLLECTIONS})


def _search_code(args: dict[str, object]) -> dict[str, str]:
    collection = str(args.get("collection") or "all")
    return {
        "query_length": _len(args.get("query") or ""),
        "project_provided": _has(args.get("project")),
        "semantic": _bool(args.get("semantic")),
        "collection": collection if collection in _SEARCH_COLLECTIONS else "other",
        "limit": _int(args.get("limit")),
        "has_label": _has(args.get("label")),
        "has_endpoint_type": _has(args.get("endpoint_type")),
        "has_direction": _has(args.get("direction")),
        "has_protocol": _has(args.get("protocol")),
    }


_GREP_CASE_MODES = frozenset({"smart", "sensitive", "insensitive"})


def _grep_code(args: dict[str, object]) -> dict[str, str]:
    case = str(args.get("case") or "smart")
    return {
        "pattern_length": _len(args.get("pattern") or ""),
        "project_provided": _has(args.get("project")),
        "has_glob": _has(args.get("glob")),
        "limit": _int(args.get("limit")),
        "context_lines": _int(args.get("context_lines")),
        "regex": _bool(args.get("regex")),
        "case_mode": case if case in _GREP_CASE_MODES else "other",
        "max_matches_per_file": _int(args.get("max_matches_per_file")),
    }


def _ask_question(args: dict[str, object]) -> dict[str, str]:
    return {
        "question_length": _len(args.get("question") or ""),
        "project_provided": _has(args.get("project")),
    }


def _start_analysis(args: dict[str, object]) -> dict[str, str]:
    layers = args.get("layers") or []
    try:
        layer_count = len(layers)  # type: ignore[arg-type]
    except Exception:
        layer_count = 0
    return {
        "project_provided": _has(args.get("project")),
        "layers_count": str(layer_count),
    }


def _get_analysis_progress(args: dict[str, object]) -> dict[str, str]:
    return {"has_job_id": _has(args.get("job_id"))}


def _glob_count(raw: object) -> int:
    """How many path globs were supplied — never a character of them.

    `_len` cannot be used here, and the difference is a leak rather than an
    inaccuracy: `path_globs` also arrives as ONE glob typed bare (the tool's
    `_coerce_globs` accepts a list, a JSON array in a string, or a single
    pattern), and `len()` over that string reports the PATH's length. A path can
    name a customer, a person's home directory or an internal product.

    The shapes are mirrored from `_coerce_globs` rather than imported: importing a
    tool module here would register every tool as a side effect of importing the
    fingerprint registry. The two readers are pinned against each other by
    `tests/unit/test_mcp_server/test_a_path_rule_is_created_with_the_globs_its_author_typed.py`,
    so the duplication cannot drift unnoticed.
    """
    if isinstance(raw, (list, tuple)):
        return len([g for g in raw if str(g).strip()])
    if isinstance(raw, str):
        text = raw.strip()
        if not text or text.startswith("{"):
            return 0
        if text.startswith("["):
            try:
                parsed = json.loads(text)
            except json.JSONDecodeError:
                return 0
            if not isinstance(parsed, list):
                return 0
            return len([g for g in parsed if str(g).strip()])
        if text.startswith('"'):
            # One glob rendered as a JSON scalar: the tool unquotes it and stores one.
            try:
                one = json.loads(text)
            except json.JSONDecodeError:
                return 0
            text = str(one).strip()
            if not text:
                return 0
        if "," in text:
            # The tool refuses a bare glob with a comma (`_COMMA_IN_ONE_GLOB`): it is a list
            # typed as one string, and the rule would match nothing. Nothing is stored, so
            # nothing is counted — the mirror has to move with the refusal or the two readers
            # of this argument disagree about what the call did.
            return 0
        return 1
    return 0


#: A convention's closed vocabularies, read off the one contract the tools and the gateway validate
#: against (`ai_council_shared.convention_binding`). Restated here they had drifted: this copy listed
#: `code-quality`, `testing`, `documentation` and a `global` scope nobody can send, and filed the real
#: `code` and `performance` categories under "other" — measured 2026-09-23 against the Literals.
_CONVENTION_SEVERITIES = frozenset(get_args(ConventionSeverity))
_CONVENTION_CATEGORIES = frozenset(get_args(ConventionCategory))
_CONVENTION_SCOPES = frozenset(get_args(ConventionScope))
_CONVENTION_AUDIENCES = frozenset(get_args(ConventionAudience))


def _create_convention(args: dict[str, object]) -> dict[str, str]:
    bc = args.get("binding_conditions")
    severity = str(args.get("severity") or "should")
    category = str(args.get("category") or "architecture")
    scope = str(args.get("scope") or "entity")
    audience = str(args.get("audience") or "authoring")
    return {
        "name_length": _len(args.get("name") or ""),
        "description_length": _len(args.get("description") or ""),
        "project_provided": _has(args.get("project")),
        "severity": severity if severity in _CONVENTION_SEVERITIES else "other",
        "category": category if category in _CONVENTION_CATEGORIES else "other",
        "scope": scope if scope in _CONVENTION_SCOPES else "other",
        # A closed vocabulary, so this is a categorical the panel can group by;
        # an unrecognised value collapses to "other" rather than echoing input.
        "audience": audience if audience in _CONVENTION_AUDIENCES else "other",
        "has_binding_conditions": _has(bc),
        # A COUNT, never the globs. A glob is a path pattern the author typed, and
        # a path can name a customer, a person's home directory or an internal
        # product — the same reason `name` travels here as a length.
        "path_globs_count": str(_glob_count(args.get("path_globs"))),
    }


def _update_convention(args: dict[str, object]) -> dict[str, str]:
    """Which fields an edit touched — never their text (ADR-148).

    An unsent field reads "unchanged", apart from every value, so a wording fix and a rebinding
    are told apart. The compare-and-set hash travels as presence: whether agents sign their edits
    is the question, and the hash itself names a body nobody here needs to see.
    """
    def closed(key: str, vocabulary: frozenset[str]) -> str:
        value = args.get(key)
        if value is None:
            return "unchanged"
        return str(value) if str(value) in vocabulary else "other"

    globs = args.get("path_globs")
    return {
        "project_provided": _has(args.get("project")),
        "has_convention_fqn": _has(args.get("convention_fqn")),
        "has_expected_content_hash": _has(str(args.get("expected_content_hash") or "").strip()),
        "name_length": _len(args.get("name") or ""),
        "description_length": _len(args.get("description") or ""),
        "severity": closed("severity", _CONVENTION_SEVERITIES),
        "category": closed("category", _CONVENTION_CATEGORIES),
        "scope": closed("scope", _CONVENTION_SCOPES),
        "audience": closed("audience", _CONVENTION_AUDIENCES),
        "has_binding_conditions": _has(args.get("binding_conditions")),
        # A COUNT, never the globs — the reason `_create_convention` gives. "0" is an instruction
        # (clear them), "unchanged" is its absence.
        "path_globs_count": "unchanged" if globs is None else str(_glob_count(globs)),
    }


def _list_conventions(args: dict[str, object]) -> dict[str, str]:
    return {"project_provided": _has(args.get("project"))}


def _delete_convention(args: dict[str, object]) -> dict[str, str]:
    return {
        "project_provided": _has(args.get("project")),
        "has_convention_fqn": _has(args.get("convention_fqn")),
    }


def _store_knowledge(args: dict[str, object]) -> dict[str, str]:
    affected = args.get("affected_patterns") or []
    try:
        affected_count = len(affected)  # type: ignore[arg-type]
    except Exception:
        affected_count = 0
    tags = args.get("tags") or []
    try:
        tags_count = len(tags)  # type: ignore[arg-type]
    except Exception:
        tags_count = 0
    # AM-10.1 cited files: the COUNT only, never the paths. `mcp_tool_call` carries no user
    # content, and a repo-relative source path is exactly that — it names the project's
    # structure and, in a branch-shaped repo, sometimes a ticket. What is worth knowing is
    # how often callers cite anything at all.
    cited = args.get("cited_files") or []
    try:
        cited_count = len(cited)  # type: ignore[arg-type]
    except Exception:
        cited_count = 0
    return {
        "knowledge_type": str(args.get("type") or "note"),
        "cited_files_count": str(cited_count),
        "format": str(args.get("format") or "markdown"),
        "title_length": _len(args.get("title") or ""),
        "content_length": _len(args.get("content") or ""),
        "affected_patterns_count": str(affected_count),
        "tags_count": str(tags_count),
        "project_provided": _has(args.get("project")),
        # No branch signal at all, and the absence is deliberate. Until 2026-08-26
        # this recorded `branch_provided` — how often callers scoped their writes.
        # There is no such choice any more: the branch is measured from the working
        # tree and cannot be stated, so the field would read `false` on every row
        # for ever. A counter with no producer is furniture, not observability.
    }


def _batch_store_knowledge(args: dict[str, object]) -> dict[str, str]:
    entries_raw = args.get("entries", "")
    try:
        items = __import__("json").loads(entries_raw) if isinstance(entries_raw, str) else entries_raw
        count = len(items) if isinstance(items, list) else 0
    except Exception:
        count = 0
    return {
        "entries_count": str(count),
        "project_provided": _has(args.get("project")),
    }


def _store_knowledge_files(args: dict[str, object]) -> dict[str, str]:
    """Counts and modes only: the files' PATHS are the caller's machine and never leave the call."""
    files = args.get("files") or []
    items = [_as_plain(f) for f in files] if isinstance(files, list) else []
    header = _as_plain(args.get("header"))
    target = _as_plain(args.get("target"))
    entry_type = header.get("type")
    return {
        "files_count": str(len(items)),
        "diff_count": str(sum(1 for f in items if f.get("mode") == "diff")),
        "lines_count": str(sum(1 for f in items if f.get("lines"))),
        "knowledge_type": entry_type if entry_type in ("note", "decision", "changelog") else "note",
        "has_target": _has(target.get("fqn")),
        "append": "true" if target.get("append") is True else "false",
        "dry_run": "true" if args.get("dry_run") is True else "false",
        "project_provided": _has(args.get("project")),
    }


def _as_plain(value: object) -> dict[str, object]:
    """A pydantic argument or its JSON form, as a dict; anything else as nothing."""
    dump = getattr(value, "model_dump", None)
    plain = dump() if callable(dump) else value
    return plain if isinstance(plain, dict) else {}


def _update_knowledge(args: dict[str, object]) -> dict[str, str]:
    return {
        "has_fqn": _has(args.get("fqn")),
        "project_provided": _has(args.get("project")),
        "has_title": _has(args.get("title")),
        "has_content": _has(args.get("content")),
        "has_format": _has(args.get("format")),
        "has_tags": _has(args.get("tags")),
        "has_affected_patterns": _has(args.get("affected_patterns")),
        # AM-1.4 append mode: the SIZE of the delta, never its text. Worth
        # measuring — it separates "extended a log" from "rewrote a body", and
        # the two have very different meanings for entry churn.
        "append_content_length": _len(args.get("append_content") or ""),
        # ADR-116: how often an entry is moved off a wrong branch. A flag, never the branch —
        # the target is measured server-side and a branch name carries ticket ids and names.
        "move_to_current_branch": _has(args.get("move_to_current_branch")),
        # HK-D25: an agent chose a line for an entry held between lines. A flag, never the line (a branch name).
        "choose_line": _has(args.get("choose_line")),
        # An in-place edit: the SIZES of the piece and of what replaced it, never their text.
        # A cut reads as new_text_length 0 beside a non-zero old_text_length.
        "old_text_length": _len(args.get("old_text")),
        "new_text_length": _len(args.get("new_text")),
    }


def _create_defect(args: dict[str, object]) -> dict[str, str]:
    """PII-safe: the severity is a closed set and travels as itself; the title, symptom and how it was observed are
    prose, so only their sizes travel; the component names a part of the customer's code, so only its presence."""
    return {
        "severity": str(args.get("severity") or ""),
        "has_component": _has(args.get("component")),
        "title_length": _len(args.get("title") or ""),
        "symptom_length": _len(args.get("symptom") or ""),
        "observed_length": _len(args.get("observed") or ""),
        "has_affected_patterns": _has(args.get("affected_patterns")),
        # How often a caller files over the similar open defects it was shown — the duplicate rate's other half.
        "confirm_new": _bool(bool(args.get("confirm_new"))),
        "project_provided": _has(args.get("project")),
    }


def _update_defect(args: dict[str, object]) -> dict[str, str]:
    """PII-safe: the status and severity are closed sets; the note and evidence are prose (sizes only); the
    component, a part of the customer's code (presence only)."""
    return {
        "status": str(args.get("status") or ""),
        "severity": str(args.get("severity") or ""),
        "has_component": _has(args.get("component")),
        "note_length": _len(args.get("note") or ""),
        "evidence_length": _len(args.get("evidence") or ""),
        "has_fqn": _has(args.get("fqn")),
        "project_provided": _has(args.get("project")),
    }


def _list_defects(args: dict[str, object]) -> dict[str, str]:
    """PII-safe: the status filter and severity are closed sets; the component filter names code, so presence only."""
    return {
        "status": str(args.get("status") or "active"),
        "severity": str(args.get("severity") or ""),
        "has_component": _has(args.get("component")),
        "all_branches": _bool(bool(args.get("all_branches"))),
        "offset": _int(args.get("offset") or 0),
        "project_provided": _has(args.get("project")),
    }


def _delete_knowledge(args: dict[str, object]) -> dict[str, str]:
    return {
        "has_fqn": _has(args.get("fqn")),
        "project_provided": _has(args.get("project")),
    }


def _supersede_knowledge(args: dict[str, object]) -> dict[str, str]:
    """PII-safe: `reason` is free prose an author wrote about their own work, and both
    fqns name entries of a private base — so only presence and the reason's SIZE travel."""
    return {
        "has_fqn": _has(args.get("fqn")),
        "has_superseded_by": _has(args.get("superseded_by")),
        "reason_length": _len(args.get("reason") or ""),
        "project_provided": _has(args.get("project")),
    }


def _report_impediment(args: dict[str, object]) -> dict[str, str]:
    """PII-safe: every argument here is free prose an agent wrote about a wall it
    hit, so only the sizes travel. The one thing worth measuring across calls is
    whether the actionable half was filled in — a report that says what would have
    unblocked it is worth more to an operator than one that only complains."""
    return {
        "has_project": _has(args.get("project")),
        "named_self": _has(args.get("reported_by")),
        "could_not_length": str(len(str(args.get("could_not") or ""))),
        "worked_around_length": str(len(str(args.get("worked_around") or ""))),
        "says_what_would_unblock": _has(args.get("would_unblock")),
    }


def _read_task_note(args: dict[str, object]) -> dict[str, str]:
    return {"has_task": _has(args.get("task"))}


def _write_task_note(args: dict[str, object]) -> dict[str, str]:
    """PII-safe: a working note is free prose about a task in progress, so only its size
    travels — never the text, and never the task's paths or branch."""
    note = args.get("note")
    return {
        "has_task": _has(args.get("task")),
        "note_length": str(len(str(note))) if note else "0",
        "clearing": "true" if note is not None and not str(note).strip() else "false",
    }


def _architecture_as_of(args: dict[str, object]) -> dict[str, str]:
    """PII-safe: dates and branch names never travel, only their presence and shape.

    A branch name is the one field here that is reliably identifying — `feature/ACME-4417-fix`
    names a customer, a ticket and a person's week — so it reports presence alone, the rule the
    PII gate enforces for every `branch` argument in the registry.

    The dates are withheld for a subtler reason: which release someone is comparing against is
    a fact about their project's timeline, and `at`/`compare_to` together would date a
    deployment. Whether the caller asked for a slice or a diff is the part worth measuring, and
    it needs no values at all.
    """
    return {
        "at_provided": _has(args.get("at")),
        "is_diff": _bool(bool(args.get("compare_to"))),
        # A SCOPE, not a name: the branch itself is measured from the tree and can
        # no longer be stated, so what is worth counting is how often a reader asks
        # to leave their own line of development.
        "all_branches": _bool(bool(args.get("all_branches"))),
        "repo_provided": _has(args.get("repo")),
        "kinds_narrowed": _bool(bool(args.get("kinds"))),
        "project_provided": _has(args.get("project")),
    }


def _why_was_chosen(args: dict[str, object]) -> dict[str, str]:
    """PII-safe: the option name is a technology, but it is still free user text, so only its
    presence and length travel — never the value. No paths, no branch names."""
    option = args.get("option")
    return {
        "has_option": _has(option),
        "option_length": str(len(str(option))) if option else "0",
        "project_provided": _has(args.get("project")),
    }


def _get_knowledge(args: dict[str, object]) -> dict[str, str]:
    max_chars = args.get("max_chars")
    offset = args.get("offset")
    return {
        "has_fqn": _has(args.get("fqn")),
        "project_provided": _has(args.get("project")),
        # How a long entry is read in parts: the LENGTH of what was searched for (never the
        # text), the window asked for (a number), and whether the read counted from the end.
        "find_length": _len(args.get("find") or ""),
        "max_chars": "" if max_chars is None else _int(max_chars),
        "offset_from_end": _bool(isinstance(offset, int) and offset < 0),
    }


def _list_knowledge(args: dict[str, object]) -> dict[str, str]:
    return {
        "project_provided": _has(args.get("project")),
        "has_type_filter": _has(args.get("type")),
        # A SCOPE, not a name. The branch is measured from the working tree; the
        # only branch-shaped choice a caller still makes is whether to widen past
        # it, and that is what this counts.
        "all_branches": _bool(bool(args.get("all_branches"))),
        "repo_provided": _has(args.get("repo")),
        # AM-6.1 / AF-3. A boolean about which SURFACE was asked for, carrying no user text.
        # Worth measuring rather than merely safe: the whole question about the provisional
        # layer is whether anyone ever looks at it, and a queue nobody opens is a queue that
        # should not be filled.
        "include_drafts": str(bool(args.get("include_drafts"))).lower(),
    }


def _export_project_knowledge(args: dict[str, object]) -> dict[str, str]:
    """T12.1 — only the presence-of-project signal is PII-safe.

    The tool returns a full canonical bundle but its INPUT is just
    a project identifier — never user-provided text content.
    """
    return {
        "project_provided": _has(args.get("project")),
    }


def _import_project_knowledge(args: dict[str, object]) -> dict[str, str]:
    """T12.2.d — project presence + bundle byte-length category.

    Bundle CONTENT must NOT leak (it's the full convention/knowledge
    payload).  We surface only:
      * ``project_provided`` — for telemetry correlation
      * ``bundle_size_bucket`` — categorical size hint (s/m/l/xl)
        so operators can see import-volume distribution without
        revealing actual byte counts that could fingerprint bundles
    """
    bundle = args.get("bundle") or ""
    n = len(bundle.encode("utf-8")) if isinstance(bundle, str) and bundle else 0
    if n == 0:
        bucket = "empty"
    elif n < 10_000:
        bucket = "s"  # < 10 KB
    elif n < 100_000:
        bucket = "m"  # 10–100 KB
    elif n < 1_000_000:
        bucket = "l"  # 100 KB – 1 MB
    else:
        bucket = "xl"
    return {
        "project_provided": _has(args.get("project")),
        "bundle_size_bucket": bucket,
    }


def _merge_knowledge(args: dict[str, object]) -> dict[str, str]:
    sources = args.get("source_fqns") or []
    if isinstance(sources, str):
        sources_count = len([s for s in sources.split(",") if s.strip()])
    else:
        try:
            sources_count = len(sources)  # type: ignore[arg-type]
        except Exception:
            sources_count = 0
    return {
        "has_target_fqn": _has(args.get("target_fqn")),
        "sources_count": str(sources_count),
        "merged_content_length": _len(args.get("merged_content") or ""),
        # AM-1.4: size only. A merge that APPENDS a section to a large log is a
        # different act from one that replaces a body, and only the length of
        # the delta distinguishes them without carrying any prose.
        "append_content_length": _len(args.get("append_content") or ""),
        "has_merged_title": _has(args.get("merged_title")),
        "project_provided": _has(args.get("project")),
    }


def _get_quality_dashboard(args: dict[str, object]) -> dict[str, str]:
    return {"project_provided": _has(args.get("project"))}


def _get_requirement_coverage(args: dict[str, object]) -> dict[str, str]:
    return {"project_provided": _has(args.get("project"))}


def _list_problem_kinds(args: dict[str, object]) -> dict[str, str]:
    return {"project_provided": _has(args.get("project"))}


def _get_problems_of_kind(args: dict[str, object]) -> dict[str, str]:
    # ``kind`` is a smell_type / rule_id — not PII, but keep only its shape.
    return {
        "project_provided": _has(args.get("project")),
        "kind_length": _len(args.get("kind") or ""),
        "offset": _int(args.get("offset")),
        "limit": _int(args.get("limit")),
    }


def _get_riskiest_problems(args: dict[str, object]) -> dict[str, str]:
    return {
        "project_provided": _has(args.get("project")),
        "limit": _int(args.get("limit")),
    }


def _get_architecture_overview(args: dict[str, object]) -> dict[str, str]:
    return {"project_provided": _has(args.get("project"))}


def _get_technology_stack(args: dict[str, object]) -> dict[str, str]:
    return {"project_provided": _has(args.get("project"))}


def _get_stack_guidance(args: dict[str, object]) -> dict[str, str]:
    return {
        "project_provided": _has(args.get("project")),
        "has_focus": _has(args.get("focus")),
    }


# enforcement.py — only safe categorical data, no raw strings/paths/content.

_SCOPES = frozenset({"edit", "review", "explore"})
_ENTITY_TYPES = frozenset({
    "Class", "Function", "Module", "Package", "ArchGroup", "Interface",
})


def _brief_me_on(args: dict[str, object]) -> dict[str, str]:
    scope = str(args.get("scope", ""))
    return {
        "project_provided": _has(args.get("project")),
        "target_length": _len(args.get("target")),
        "scope": scope if scope in _SCOPES else "other",
        # A SCOPE, not a name. The branch is measured from the working tree; the
        # only branch-shaped choice a caller still makes is whether to widen past
        # it, and that is what this counts.
        "all_branches": _bool(bool(args.get("all_branches"))),
        "repo_provided": _has(args.get("repo")),
    }


def _check_conventions_before_editing(args: dict[str, object]) -> dict[str, str]:
    paths = args.get("paths")
    return {
        "project_provided": _has(args.get("project")),
        "paths_count": _len(paths),
        "has_intent": _has(args.get("intent")),
        "intent_length": _len(args.get("intent")),
        # A SCOPE, not a name. The branch is measured from the working tree; the
        # only branch-shaped choice a caller still makes is whether to widen past
        # it, and that is what this counts.
        "all_branches": _bool(bool(args.get("all_branches"))),
        "repo_provided": _has(args.get("repo")),
    }


def _find_similar_implementations(args: dict[str, object]) -> dict[str, str]:
    et = str(args.get("entity_type", ""))
    return {
        "project_provided": _has(args.get("project")),
        "description_length": _len(args.get("description")),
        "entity_type": et if et in _ENTITY_TYPES else ("other" if et else "none"),
        "limit": _int(args.get("limit")),
    }


# ---------------------------------------------------------------------------
# Reflection tools
# ---------------------------------------------------------------------------


def _think_about_whether_you_are_done(args: dict[str, object]) -> dict[str, str]:
    ef = args.get("edited_files")
    return {
        "project_provided": _has(args.get("project")),
        "edited_files_count": _len(ef),
    }


def _switch_mode(args: dict[str, object]) -> dict[str, str]:
    modes = args.get("modes") or []
    return {
        "modes_count": _len(modes),
        "has_context": _has(args.get("context")),
    }


# ---------------------------------------------------------------------------
# Task workspace tools (T-WD-009) — task ids are UUIDs (not secrets), but
# we surface only categorical signals to keep the telemetry surface flat.
# ---------------------------------------------------------------------------


def _get_task_diff(args: dict[str, object]) -> dict[str, str]:
    return {
        "task_id_provided": _has(args.get("task_id")),
        "project_provided": _has(args.get("project")),
        "include_untracked": _bool(args.get("include_untracked")),
        "has_base_commit": _has(args.get("base_commit")),
    }


def _brief_me_on_diff(args: dict[str, object]) -> dict[str, str]:
    return {
        "task_id_provided": _has(args.get("task_id")),
        "project_provided": _has(args.get("project")),
    }


def _check_diff_conventions(args: dict[str, object]) -> dict[str, str]:
    return {
        "task_id_provided": _has(args.get("task_id")),
        "project_provided": _has(args.get("project")),
    }


def _review_supplied_diff(args: dict[str, object]) -> dict[str, str]:
    """Size and presence only — the patch IS the caller's source code.

    Fewer keys than `_review_local_changes` because the request carries fewer
    facts, and the difference is worth having in the data: this road has no
    repository, no base sha and no session, so a run recorded here is a run over
    material Council never measured. That is exactly the population somebody will
    later want to separate when asking how often the unmeasurable road is taken.

    No branch key of any shape, for the same reason as its sibling: the tool takes
    no branch argument, and reporting on a parameter that does not exist is the
    shape `test_no_registered_tool_accepts_a_branch_argument` forbids.
    """
    patch = args.get("patch")
    return {
        "project_provided": _has(args.get("project")),
        "patch_length": str(len(patch) if isinstance(patch, str) else 0),
    }


def _review_local_changes(args: dict[str, object]) -> dict[str, str]:
    """Sizes and presence only — every interesting argument here is content.

    `patch` and `numstat` ARE the user's source code, so only their lengths
    travel. `base_sha`, `remote` and `repo` are reported by presence: a sha names
    a commit, a remote carries a hostname and a repository name can carry a
    customer's, and none is worth a leak to learn that a caller supplied it.

    No `model` key since ADR-165: the tool takes no model — the reviewer is the
    project's setting, and the run records it (`coverage.reviewer_model`).

    There is NO branch key, of any shape. The tool takes no branch argument (it
    measures the line), so a `branch_provided` boolean would report on a
    parameter that does not exist — and the shape of that lie is what
    `test_no_registered_tool_accepts_a_branch_argument` exists to prevent.
    """
    patch = args.get("patch")
    numstat = args.get("numstat")
    return {
        "project_provided": _has(args.get("project")),
        "repo_provided": _has(args.get("repo")),
        "base_sha_provided": _has(args.get("base_sha")),
        "remote_provided": _has(args.get("remote")),
        "patch_length": str(len(patch) if isinstance(patch, str) else 0),
        "numstat_length": str(len(numstat) if isinstance(numstat, str) else 0),
    }


def _run_task_analysis(args: dict[str, object]) -> dict[str, str]:
    return {
        "task_id_provided": _has(args.get("task_id")),
        "project_provided": _has(args.get("project")),
    }


def _get_task_analysis_report(args: dict[str, object]) -> dict[str, str]:
    return {
        "task_id_provided": _has(args.get("task_id")),
        "project_provided": _has(args.get("project")),
    }


# ---------------------------------------------------------------------------
# Ticket tools (ADR-056, phase 3-MCP) — external_id is a source ticket number (not a
# secret) but we still surface only categorical shape; query/plan are free user
# text and MUST NOT leak (only their length).
# ---------------------------------------------------------------------------


def _list_tickets(args: dict[str, object]) -> dict[str, str]:
    return {
        "project_provided": _has(args.get("project")),
        "has_source_id": _has(args.get("source_id")),
        "limit": _int(args.get("limit")),
    }


def _get_ticket(args: dict[str, object]) -> dict[str, str]:
    return {
        "project_provided": _has(args.get("project")),
        "has_external_id": _has(args.get("external_id")),
        # Whether the caller is READING FURTHER BACK. Presence only, like every other
        # argument here. Without it, "the history window is one nobody continues" and "the
        # window is the right size" look identical, and only the second means the bound
        # was chosen well.
        "paged": _has(args.get("offset")),
    }


def _find_tickets_for(args: dict[str, object]) -> dict[str, str]:
    return {
        "project_provided": _has(args.get("project")),
        "query_length": _len(args.get("query") or ""),
        "has_source_id": _has(args.get("source_id")),
        "limit": _int(args.get("limit")),
    }


def _recommend_for_ticket(args: dict[str, object]) -> dict[str, str]:
    return {
        "project_provided": _has(args.get("project")),
        "has_external_id": _has(args.get("external_id")),
        "plan_length": _len(args.get("plan") or ""),
    }


# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------


# --- deployment.py ---------------------------------------------------------
#
# These tools handle a project's deployment recipe and the metadata of its
# secrets. NOTHING here may carry a value, a path or a manifest body: a target
# path leaks the shape of someone's private infrastructure, and a manifest is
# free prose that could contain anything. Only presence and size.


def _how_to_run_this_project(args: dict[str, object]) -> dict[str, str]:
    return {"project_provided": _has(args.get("project"))}


def _record_deployment_recipe(args: dict[str, object]) -> dict[str, str]:
    # Length only — the manifest is arbitrary prose about someone's estate.
    return {
        "project_provided": _has(args.get("project")),
        "manifest_len": _len(args.get("manifest")),
    }


def _record_check_commands(args: dict[str, object]) -> dict[str, str]:
    # Neither a command nor the evidence travels. A command carries the flags and module paths
    # of somebody's private tree (`./mvnw -pl internal/billing test`), and the evidence is free
    # prose about their estate. How MANY and how long is the whole of what is safe here.
    commands = args.get("commands")
    return {
        "project_provided": _has(args.get("project")),
        "command_count": str(len(commands) if isinstance(commands, list) else 0),
        "evidence_len": _len(args.get("evidence")),
    }


def _record_deployment_secret_path(args: dict[str, object]) -> dict[str, str]:
    # Neither the item name nor the path travels: both describe private
    # infrastructure layout.
    return {
        "project_provided": _has(args.get("project")),
        "kind": str(args.get("kind") or "file"),
        "path_provided": _has(args.get("target_path")),
    }

_EXTRACTORS: dict[str, _ExtractFn] = {
    # deployment.py
    "how_to_run_this_project": _how_to_run_this_project,
    "record_deployment_recipe": _record_deployment_recipe,
    "record_check_commands": _record_check_commands,
    "record_deployment_secret_path": _record_deployment_secret_path,
    # projects.py
    "list_projects": _list_projects,
    "get_project_overview": _get_project_overview,
    # graph.py
    "explore_entity": _explore_entity,
    "get_dependency_graph": _get_dependency_graph,
    "find_usages": _find_usages,
    "find_path": _find_path,
    "architecture_as_of": _architecture_as_of,
    # search.py
    "search_code": _search_code,
    "grep_code": _grep_code,
    "ask_question": _ask_question,
    # analysis.py
    "start_analysis": _start_analysis,
    "get_analysis_progress": _get_analysis_progress,
    # conventions_tool.py
    "create_convention": _create_convention,
    "list_conventions": _list_conventions,
    "update_convention": _update_convention,
    "delete_convention": _delete_convention,
    # knowledge_tool.py
    "store_knowledge": _store_knowledge,
    "store_knowledge_files": _store_knowledge_files,
    "batch_store_knowledge": _batch_store_knowledge,
    "update_knowledge": _update_knowledge,
    "delete_knowledge": _delete_knowledge,
    "supersede_knowledge": _supersede_knowledge,
    "get_knowledge": _get_knowledge,
    "why_was_chosen": _why_was_chosen,
    "read_task_note": _read_task_note,
    "report_impediment": _report_impediment,
    "write_task_note": _write_task_note,
    "list_knowledge": _list_knowledge,
    "merge_knowledge": _merge_knowledge,
    "export_project_knowledge": _export_project_knowledge,
    "import_project_knowledge": _import_project_knowledge,
    # defects_tool.py
    "create_defect": _create_defect,
    "update_defect": _update_defect,
    "list_defects": _list_defects,
    # metrics.py
    "get_quality_dashboard": _get_quality_dashboard,
    "get_requirement_coverage": _get_requirement_coverage,
    "get_architecture_overview": _get_architecture_overview,
    # problems.py
    "list_problem_kinds": _list_problem_kinds,
    "get_problems_of_kind": _get_problems_of_kind,
    "get_riskiest_problems": _get_riskiest_problems,
    # stack.py
    "get_technology_stack": _get_technology_stack,
    "get_stack_guidance": _get_stack_guidance,
    # dependencies.py
    # enforcement.py
    "brief_me_on": _brief_me_on,
    "check_conventions_before_editing": _check_conventions_before_editing,
    "find_similar_implementations": _find_similar_implementations,
    # reflection.py
    "think_about_whether_you_are_done": _think_about_whether_you_are_done,
    # switch_mode.py
    "switch_mode": _switch_mode,
    # task_workspace.py (T-WD-009)
    "get_task_diff": _get_task_diff,
    "brief_me_on_diff": _brief_me_on_diff,
    "check_diff_conventions": _check_diff_conventions,
    # local_review.py — review of UNCOMMITTED work (source I5)
    "review_local_changes": _review_local_changes,
    "review_supplied_diff": _review_supplied_diff,
    # task_workspace.py task-local analysis (T11.5.c.3.c)
    "run_task_analysis": _run_task_analysis,
    "get_task_analysis_report": _get_task_analysis_report,
    # tickets.py (ADR-056, phase 3-MCP)
    "list_tickets": _list_tickets,
    "get_ticket": _get_ticket,
    "find_tickets_for": _find_tickets_for,
    "recommend_for_ticket": _recommend_for_ticket,
}


def build_registry() -> ToolRegistry:
    registry = ToolRegistry()
    for name, fn in _EXTRACTORS.items():
        registry.register(name, _Lambda(fn))
    for name, extractor in build_extension().fingerprint_extractors().items():
        if name in registry:
            raise ValueError(f"the build extension brings a second fingerprint extractor for {name!r}")
        registry.register(name, extractor)
    return registry


# Module-level singleton used by the PII gate test and wrap.py.
REGISTRY: ToolRegistry = build_registry()


# ---------------------------------------------------------------------------
# Result-side extractors (AM-2.1)
# ---------------------------------------------------------------------------
#
# The arg extractors above answer "what was this tool asked for". These answer
# "what did it deliver" — the half that tells a useful call from an empty one.
#
# Two rules, both enforced rather than trusted:
#
# * Only counts, booleans and short enum tokens. Whatever an extractor returns
#   passes through `sanitise_result_fingerprint`, which drops anything that could
#   carry prose and reports the drop as `_dropped`. That is structural: a
#   blocklist of markers cannot notice content nobody taught it about, and a
#   response holds knowledge bodies, file content and code.
# * No identifiers yet. A knowledge FQN carries no path or branch and could be
#   written as-is, while a code-entity FQN embeds a path and could not — that rule
#   is decided in AM-2.2, and emitting identifiers before then would build exactly
#   the leak that block exists to close.
#
# Coverage is universal by construction: `result_extractor_for` falls back to
# `default_result_fingerprint`, so a tool added later is measured without its
# author knowing this file exists. The obvious alternative — a "delivering
# tools" set — was measured and rejected: deriving it from rendered markup
# misses `search_code`, which renders through `formatters.py`, and a classifier
# whose false negatives are invisible is the wrong failure direction.

def _as_text(result: object) -> str:
    """Tool answers are strings in practice; nothing in the types guarantees it."""
    if isinstance(result, str):
        return result
    return "" if result is None else str(result)


#: An opening tag that reports a refusal, whatever the tool names it after.
#:
#: The test was `startswith("<error")` until 2026-09-10, and it matched NOTHING this
#: server emits. Tools name a refusal after its SUBJECT — `<knowledge_error>` at 16
#: sites, plus `<ticket_search_error>` and `<decision_error>` — and not one of those
#: starts with `<error`. Measured on the live telemetry table: **0 of 2334**
#: `store_knowledge` / `batch_store_knowledge` calls since April carried `error=true`,
#: which reads as "a knowledge write has never once been refused" and is false. Every
#: refusal — a branch that could not be measured, a mermaid body rejected on write, a
#: pattern that reached nothing — was recorded as a success.
#:
#: The direction is what makes this a defect rather than an imprecision: the metric errs
#: toward HEALTH, so being wrong could not draw attention to it. It surfaced only because
#: somebody asked how often writes are refused and got a zero too clean to believe.
#:
#: Second instance of this class in this file. `knowledge/decision/f1faa90f621940819eba6bffc66ea2b4`
#: records the first, where a result fingerprint counted ANOTHER tool's tag and made a
#: healthy tool look broken — same shape, opposite direction.
#:
#: Matched as a SHAPE, not a list of names, so a tool inventing `<review_error>` tomorrow
#: is counted with nobody editing this constant.
#: `tests/unit/test_mcp_server/test_a_refusal_is_recorded_as_one.py` derives the live
#: vocabulary from the tool sources and fails on any tag this pattern cannot see.
_ERROR_TAG = re.compile(r"<[a-z0-9_]*error[a-z0-9_]*[\s>]")


def default_result_fingerprint(result: object) -> dict[str, object]:
    """What is true of ANY tool answer, without knowing its markup.

    **What this does NOT tell you, stated first because it is the part that misleads.**
    Rows written before 2026-09-10 carry `error=false` whatever actually happened: the
    detector could not match any tag the tools emit (see `_ERROR_TAG`). That history is
    unrecoverable — the answers themselves were never stored — so a refusal rate computed
    across that date mixes two different measurements. Read `error` only over rows newer
    than the fix, and say so wherever the number is shown.

    Deliberately does not report `entries`: counting them needs per-tool knowledge
    of the tags, and a guessed count is worse than no count — in a dashboard a
    wrong number is indistinguishable from a right one.

    `degraded` carries AM-1.6.b-1 into measurement: an incomplete answer used to
    look exactly like a thin one in every metric this table held.
    """
    text = _as_text(result)
    return {
        "chars": len(text),
        "empty": not text.strip(),
        "degraded": "<degraded" in text,
        # `match`, not `search`: a refusal OPENS with its tag. Searching anywhere would
        # count an answer that merely quotes one, and tool answers in this base quote
        # each other constantly — a stored entry's body, for one.
        "error": bool(_ERROR_TAG.match(text.lstrip())),
    }


def _refine(result: object, **extra: object) -> dict[str, object]:
    """A refinement EXTENDS the universal baseline rather than replacing it."""
    return {**default_result_fingerprint(result), **extra}


def _count(pattern: str, text: str) -> int:
    return len(re.findall(pattern, text))


def _header_total(open_tag: str, text: str) -> int:
    """The `total="N"` attribute of an envelope's opening tag, or 0 when absent.

    0 rather than "unknown" only when the envelope IS there and says nothing — an
    unparseable answer (an error body, say) has no envelope and falls through to the
    same 0, which the baseline's `error` flag already tells apart.
    """
    match = re.search(open_tag + r"[^>]*?\btotal=\"(\d+)\"", text)
    return int(match.group(1)) if match else 0


def _knowledge_list_result(result: object) -> dict[str, object]:
    text = _as_text(result)
    return _refine(result, entries=_count(r"<entry\b", text))


def _read_task_note_result(result: object) -> dict[str, object]:
    """Whether a note existed — never the note itself.

    `note_blank`, NOT `empty`. The key used to be `empty`, which every reader of this
    table takes to mean "the tool answered with nothing, i.e. it is broken" — the proto
    says so on `empty_count`, `followup.py` reads it that way, and the panel renders it
    that way. "The note the user saved is blank" is a different and perfectly healthy
    fact, and putting it in that column made the two indistinguishable downstream.

    `entries` says the same thing in the vocabulary the "found nothing" column speaks:
    0 when there is no note for this task, 1 when there is. Before AF-77 this reader
    reported no `entries` at all, and a column counting `entries == 0` therefore showed
    a confident `0/N` — "never came back empty" — for a tool that comes back empty every
    time a session starts on a fresh task.

    Size is left to the baseline's `chars`. A second name for the same measurement
    (`result_chars`) silently splits any query that groups by it.
    """
    text = _as_text(result)
    blank = "(empty)" in text
    return _refine(result, note_blank=blank, entries=0 if blank else 1)


def _write_task_note_result(result: object) -> dict[str, object]:
    """A write reports no `entries`, and that is a decision rather than an omission.

    A write has no results to find, so "this call found nothing" is not a fact about it
    in any reading. Reporting `entries=0` would put every successful save into the
    "found nothing" column; reporting `entries=1` would claim a search succeeded. The
    honest answer is to say nothing, and the column now renders `—` for tools that say
    nothing instead of a `0` that looks like a measurement.
    """
    text = _as_text(result)
    return _refine(result, note_blank='cleared="true"' in text)


def _rationale_result(result: object) -> dict[str, object]:
    """Whether an answer was found and how much of it — no option names, no entry titles.

    `found="false"` IS "nothing was found", so it reports `entries` too (AF-77): the
    tool asks the base a question and can come back without an answer, which is exactly
    what the column measures.
    """
    text = _as_text(result)
    found = 'found="true"' in text
    return _refine(
        result,
        found=found,
        entries=1 if found else 0,
        chose_count=text.count("CHOSE \u2014"),
        rejected_count=text.count("REJECTED \u2014"),
    )


def _knowledge_entry_result(result: object) -> dict[str, object]:
    text = _as_text(result)
    return _refine(result, entries=_count(r"<knowledge_entry\b", text))


def _convention_check_result(result: object) -> dict[str, object]:
    """Rules, and the same number under the generic name the "found nothing" column reads.

    A check that surfaced no rule is a real "found nothing" — a good outcome, but the
    column is descriptive, not a verdict. `rules` stays because it is the domain word
    and existing queries group by it.
    """
    text = _as_text(result)
    rules = _count(r"<project_convention\b", text) + _count(r"<convention\b(?!_)", text)
    return _refine(
        result,
        rules=rules,
        entries=rules,
        paths=_count(r"<path\b", text),
        omitted=_count(r"<omitted\b", text),
    )


def _brief_result(result: object) -> dict[str, object]:
    """Knowledge items and conventions in a brief, counted by the tags its formatter emits.

    `entries` counts `<knowledge …>`, NOT `<entry …>`. The first version counted `<entry`, which
    belongs to `check_conventions_before_editing`'s `<not_bound_here>` block — a different tool
    with a different extractor. Neither `brief_me_on` nor `brief_me_on_diff` has ever emitted it.

    The cost of that one wrong tag was a metric that lied in the direction of alarm: three briefs
    of 58–77 KB, each carrying real knowledge, recorded `entries: 0`, and when the panel that
    finally displayed the axis was built, its first "finding" was `brief_me_on` returning nothing
    on 4 of 4 calls. The tool was fine; the measurement was not. A wrong number is
    indistinguishable from a right one, which is exactly why `default_result_fingerprint` refuses
    to guess counts at all.

    `test_brief_fingerprint_matches_the_formatter.py` now drives the REAL formatters and asserts
    these counts against what they actually emitted, so the two sides of the contract cannot
    drift apart in silence again.
    """
    text = _as_text(result)
    return _refine(
        result,
        entries=_count(r"<knowledge\b", text),
        rules=_count(r"<convention\b(?!_)", text),
    )


def _conventions_list_result(result: object) -> dict[str, object]:
    text = _as_text(result)
    return _refine(result, rules=_count(r"<convention\b(?!s\b)(?!_)", text))


def _similar_result(result: object) -> dict[str, object]:
    """`entries`, not `matches` — and from the envelope's `total`, not from the rendered results.

    The count was always here; it was filed under a name only this function used, so the
    "found nothing" column — which reads `entries` — saw a search tool as unmeasurable
    and printed `0/N` for it. One name for one idea (AF-77).

    Read off the header for the reason `_search_code_result` gives: since 2026-09-23 the page is
    cut to the response budget (`budget_omitted`), and counting the `<result>` elements that
    survived would report a large answer as a small one.
    """
    return _refine(
        result, entries=_header_total(r"<similar_implementations\b", _as_text(result)),
    )


def _search_code_result(result: object) -> dict[str, object]:
    """`total` from the header, NOT a count of the rendered `<result>` elements.

    The response budget cuts elements off the page (`budget_omitted`), and the per-file
    cap holds more back (`diversified_omitted`). Counting what survived would report a
    saturated search as a small one, and — the direction that matters here — could never
    reach 0 by mistake, but would drift downward silently on every large answer.
    """
    return _refine(result, entries=_header_total(r"<search_results\b", _as_text(result)))


def _grep_code_result(result: object) -> dict[str, object]:
    """Same rule as `search_code`: the header's `total`, not the rendered matches.

    When a literal zero was answered by the regex reading (`read_as="regex"`), the header's
    total is the regex reading's — what the answer delivered.
    """
    return _refine(result, entries=_header_total(r"<code_search\b", _as_text(result)))


#: Refinements only. Absence means the universal default applies, which is why
#: there is no "delivering tools" list to keep in sync — see the gate test.
_RESULT_EXTRACTORS: dict[str, Callable[[object], Mapping[str, object]]] = {
    "brief_me_on": _brief_result,
    "brief_me_on_diff": _brief_result,
    "list_knowledge": _knowledge_list_result,
    "get_knowledge": _knowledge_entry_result,
    "why_was_chosen": _rationale_result,
    "read_task_note": _read_task_note_result,
    "write_task_note": _write_task_note_result,
    "search_code": _search_code_result,
    "grep_code": _grep_code_result,
    "check_conventions_before_editing": _convention_check_result,
    "check_diff_conventions": _convention_check_result,
    "list_conventions": _conventions_list_result,
    "find_similar_implementations": _similar_result,
}


def result_extractor_for(tool_name: str) -> Callable[[object], Mapping[str, object]]:
    """The extractor for a tool — a refinement when registered, else the default.

    Never ``None``: a tool cannot end up unmeasured because someone did not know
    to add it, which is the whole reason there is no classifier here.
    """
    return _RESULT_EXTRACTORS.get(tool_name, default_result_fingerprint)


RESULT_REGISTRY = _RESULT_EXTRACTORS


__all__ = [
    "REGISTRY",
    "RESULT_REGISTRY",
    "build_registry",
    "default_result_fingerprint",
    "result_extractor_for",
]
