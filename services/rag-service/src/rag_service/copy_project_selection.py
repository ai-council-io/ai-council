"""Cross-project selective copy of conventions/knowledge (in-app, no file).

Reuses the export→import machinery instead of a parallel copy path: builds a FILTERED canonical
bundle from the source project and lands the selected subset into the target through the same
import (idempotency, provenance, author resolution, FQN rekey, repository rename, binding in the
same call, Qdrant re-index — all inherited).

Two things the whole-project file import doesn't need are added here:

  * **Selective export** — only the FQNs the user picked (``export_project_knowledge`` FQN
    filters).
  * **Per-conflict resolution** — :func:`preview_selection_copy` classifies each selected entry's
    rekeyed target FQN as ``clean`` / ``own_copy`` / ``identical`` / ``foreign``, so the UI can
    ask which FOREIGN same-name entries to overwrite; :func:`copy_selection` then applies
    ``overwrite`` / ``skip`` per the user's approvals. Own prior copies are always updated in
    place (idempotent), never a conflict.

The preview answers in the call; the copy is DISPATCHED (ADR-215), because it imports entry by
entry and its length grows with the selection — a copy waited on by its own connection was cut at
nginx's 60 s and then cancelled at the stub's 120 s.

Both compare the selection in the TARGET's repository names (:func:`bundle_for_target`): the body
the preview hashes is the body the import writes, so a same-name entry imported earlier reads as
identical rather than as a conflict.

Classification asks graph-service ``ClassifyImportTargets`` (AF-124). The domain returns the facts
about each candidate FQN — occupied, whose copy, what body, what name — and the verdict stays here,
because "conflict / identical / own copy / clean" is this feature's vocabulary.

Error model (surfaced to the RPC servicer):
  * ``CopySelectionError`` — bad request (self-copy, empty selection) → INVALID_ARGUMENT.
  * ``ProjectNotFoundError`` (from export) — NOT_FOUND.
  * ``ExportFailedError`` / ``ImportFailedError`` — UNAVAILABLE.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field

from ai_council_proto.ai_council.graph.v1 import ClassifyImportTargetsRequest
from ai_council_shared.content_hash import (
    convention_content_hash,
    knowledge_content_hash,
)
from ai_council_shared.export import ParsedBundle, parse_bundle, rekey_fqn
from ai_council_shared.grpc_client import close_channel_safely

from rag_service.export_policy import ExportPolicy
from rag_service.export_project_knowledge import ExportFailedError, export_project_knowledge
from rag_service.import_project_knowledge import (
    ImportProgress,
    ImportResult,
    ImportServices,
    TargetBundle,
    bundle_for_target,
    import_project_knowledge,
)

logger = logging.getLogger(__name__)


class CopySelectionError(Exception):
    """Invalid copy request (self-copy or empty selection) → INVALID_ARGUMENT."""


@dataclass(frozen=True)
class CopySelection:
    """What to copy where, and the user's answers to the preview's conflicts."""

    source_project_id: str
    target_project_id: str
    convention_fqns: list[str] = field(default_factory=list)
    knowledge_fqns: list[str] = field(default_factory=list)
    #: Source FQNs the user approved for overwrite when they collide with a FOREIGN same-name
    #: entry in the target. Foreign conflicts not listed are skipped.
    overwrite_source_fqns: list[str] = field(default_factory=list)
    #: Who is copying. The export behind the copy hands over the caller's own drafts and nobody
    #: else's (AF-123), so the identity has to travel or the user's own selection loses rows.
    caller_user_id: str = ""


@dataclass(frozen=True)
class ConflictItem:
    """A selected entry whose rekeyed target FQN holds a FOREIGN node."""

    source_fqn: str
    kind: str  # "convention" | "knowledge"
    source_label: str
    target_fqn: str
    existing_label: str


@dataclass(frozen=True)
class CopyPreview:
    """Where each selected entry would land, and the repositories its references are read in."""

    conflicts: list[ConflictItem] = field(default_factory=list)
    own_copy_source_fqns: list[str] = field(default_factory=list)
    clean_source_fqns: list[str] = field(default_factory=list)
    # Same-name entries in the target whose BODY is identical to the selected one — not
    # conflicts, nothing to overwrite; the import adopts the existing node in place.
    identical_source_fqns: list[str] = field(default_factory=list)
    repository_renames: dict[str, str] = field(default_factory=dict)
    unmapped_repositories: tuple[str, ...] = ()


@dataclass(frozen=True)
class CopyOutcome:
    """What a copy did with each selected entry, beside what its import reported."""

    copied: int = 0
    updated: int = 0
    overwritten: int = 0
    skipped: int = 0
    adopted: int = 0
    unchanged: int = 0
    imported: ImportResult = field(default_factory=ImportResult)


@dataclass(frozen=True)
class _Candidate:
    source_fqn: str
    kind: str
    source_label: str
    target_fqn: str
    # Body hash of the selected entry IN THE TARGET'S NAMES, with the shared canonical helper —
    # the function graph-service stamps onto its nodes, so the two are directly comparable.
    content_hash: str


def selection_refusal(selection: CopySelection) -> str:
    """Why this selection cannot be copied, or ``""``.

    One place for the rules, because the dispatching RPC must refuse at the call — before a run
    exists — what the copy itself would refuse once it ran.
    """
    if not selection.source_project_id or not selection.target_project_id:
        return "source and target project ids are required"
    if selection.source_project_id == selection.target_project_id:
        return "cannot copy a project's selection onto itself"
    if not selection.convention_fqns and not selection.knowledge_fqns:
        return "selection is empty: pick at least one entry"
    return ""


async def preview_selection_copy(
    selection: CopySelection, *, services: ImportServices | None = None,
) -> CopyPreview:
    """Classify the selection against the target without changing anything."""
    services = services or ImportServices()
    target, candidates = await _selected(selection, services)
    preview = _partition(candidates, await _targets_of(selection.target_project_id, candidates, services))
    logger.info(
        "Copy preview %s -> %s: clean=%d own=%d identical=%d conflicts=%d",
        selection.source_project_id, selection.target_project_id,
        len(preview.clean_source_fqns), len(preview.own_copy_source_fqns),
        len(preview.identical_source_fqns), len(preview.conflicts),
    )
    return _with_repositories(preview, target)


async def copy_selection(
    selection: CopySelection,
    *,
    services: ImportServices | None = None,
    progress: ImportProgress | None = None,
) -> CopyOutcome:
    """Copy the selection: approved foreign conflicts overwritten, the others skipped."""
    services = services or ImportServices()
    target, candidates = await _selected(selection, services)
    preview = _partition(candidates, await _targets_of(selection.target_project_id, candidates, services))
    approved = set(selection.overwrite_source_fqns)
    policy = {
        c.source_fqn: ("overwrite" if c.source_fqn in approved else "skip")
        for c in preview.conflicts
    }
    result = await import_project_knowledge(
        bundle=target.bundle,
        target_project_id=selection.target_project_id,
        on_conflict_by_source_fqn=policy,
        services=services,
        progress=progress,
    )
    outcome = _outcome(result, own=len(preview.own_copy_source_fqns))
    logger.info(
        "Copy executed %s -> %s: %s",
        selection.source_project_id, selection.target_project_id, outcome,
    )
    return outcome


async def _selected(
    selection: CopySelection, services: ImportServices,
) -> tuple[TargetBundle, list[_Candidate]]:
    """The selection as a bundle in the target's names, and one candidate per entry it holds."""
    refusal = selection_refusal(selection)
    if refusal:
        raise CopySelectionError(refusal)
    # ``SELECTIVE_COPY``, not the portable-export policy: the list the user picked from was already
    # branch-filtered by the read that produced it. Explicit (possibly empty) sets — an empty set
    # means "none of that kind", not "all".
    export = await export_project_knowledge(
        selection.source_project_id,
        convention_fqns=set(selection.convention_fqns),
        knowledge_fqns=set(selection.knowledge_fqns),
        policy=ExportPolicy.SELECTIVE_COPY,
        caller_user_id=selection.caller_user_id,
        state_stub_factory=services.state,
        graph_stub_factory=services.graph,
    )
    target = await bundle_for_target(
        parse_bundle(export.bundle), selection.target_project_id, services.state, services.graph,
    )
    return target, _candidates(target.bundle, selection.target_project_id)


def _candidates(bundle: ParsedBundle, target_project_id: str) -> list[_Candidate]:
    source = bundle.source_project_id
    return [
        _Candidate(
            source_fqn=conv.fqn, kind="convention", source_label=conv.name,
            target_fqn=rekey_fqn(source, target_project_id, conv.fqn),
            content_hash=convention_content_hash(
                name=conv.name, description=conv.description, severity=conv.severity,
                category=conv.category, scope=conv.scope,
                binding_conditions=conv.binding_conditions, path_globs=conv.path_globs,
            ),
        )
        for conv in bundle.conventions
    ] + [
        _Candidate(
            source_fqn=ke.fqn, kind="knowledge", source_label=ke.title,
            target_fqn=rekey_fqn(source, target_project_id, ke.fqn),
            content_hash=knowledge_content_hash(
                entry_type=ke.type, title=ke.title, content=ke.content, fmt=ke.format,
                tags=ke.tags, affected_patterns=ke.affected_patterns,
            ),
        )
        for ke in bundle.knowledge_entries
    ]


async def _targets_of(
    target_project_id: str, candidates: list[_Candidate], services: ImportServices,
) -> list[dict[str, object]]:
    """What the target holds at each candidate's FQN — graph-service's facts, no verdict."""
    stub, channel = services.graph_stub()
    try:
        resp = await stub.classify_import_targets(
            ClassifyImportTargetsRequest(
                project_id=target_project_id,
                target_fqns=[c.target_fqn for c in candidates],
                source_fqns=[c.source_fqn for c in candidates],
            ),
        )
        return list(json.loads(resp.json_payload or "{}").get("targets", []))
    except Exception as exc:
        raise ExportFailedError(f"graph-service classify failed: {exc}") from exc
    finally:
        await close_channel_safely(channel)


def _partition(candidates: list[_Candidate], targets: list[dict[str, object]]) -> CopyPreview:
    """Conflicts (foreign, DIFFERENT body) / identical (foreign, same body) / own copies / clean.

    ``identical`` exists so the user is not asked to resolve a "conflict" that is not one: a
    same-name entry whose body is byte-identical to the selected one IS the selected one, just
    authored locally.
    """
    by_source = {c.source_fqn: c for c in candidates}
    preview = CopyPreview()
    for row in targets:
        cand = by_source.get(str(row.get("source_fqn", "")))
        if cand is None:
            continue
        if not row.get("occupied"):
            preview.clean_source_fqns.append(cand.source_fqn)
        elif row.get("existing_source_fqn", "") == cand.source_fqn:
            preview.own_copy_source_fqns.append(cand.source_fqn)
        elif row.get("existing_content_hash", "") == cand.content_hash:
            preview.identical_source_fqns.append(cand.source_fqn)
        else:
            preview.conflicts.append(ConflictItem(
                source_fqn=cand.source_fqn, kind=cand.kind, source_label=cand.source_label,
                target_fqn=cand.target_fqn, existing_label=str(row.get("existing_label", "")),
            ))
    return preview


def _with_repositories(preview: CopyPreview, target: TargetBundle) -> CopyPreview:
    return CopyPreview(
        conflicts=preview.conflicts,
        own_copy_source_fqns=preview.own_copy_source_fqns,
        clean_source_fqns=preview.clean_source_fqns,
        identical_source_fqns=preview.identical_source_fqns,
        repository_renames=dict(target.mapping.renames),
        unmapped_repositories=target.mapping.unmapped,
    )


def _outcome(result: ImportResult, *, own: int) -> CopyOutcome:
    """Every dispatched entry lands in exactly one outcome, and the graph's word decides which.

    ``copied`` is what is left after the graph-reported outcomes are removed — a "clean" candidate
    can still end up ADOPTED when the target holds a knowledge twin under another UUID, which the
    preview cannot see. An unchanged entry is an own prior copy with nothing to update, so it is
    not also counted as "updated".
    """
    dispatched = result.imported_conventions + result.imported_knowledge
    overwritten = result.overwritten_conventions + result.overwritten_knowledge
    adopted = result.adopted_conventions + result.adopted_knowledge
    unchanged = result.unchanged_conventions + result.unchanged_knowledge
    renamed = result.renamed_conventions + result.renamed_knowledge
    return CopyOutcome(
        copied=max(dispatched - own - adopted - overwritten - renamed, 0),
        updated=max(own - unchanged, 0),
        overwritten=overwritten,
        skipped=result.skipped_conventions + result.skipped_knowledge,
        adopted=adopted,
        unchanged=unchanged,
        imported=result,
    )


__all__ = [
    "ConflictItem",
    "CopyOutcome",
    "CopyPreview",
    "CopySelection",
    "CopySelectionError",
    "copy_selection",
    "preview_selection_copy",
    "selection_refusal",
]
