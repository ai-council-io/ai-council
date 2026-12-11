"""The knowledge import road, DISPATCHED (ADR-215): import a bundle, preview and run a copy, read a run.

`ImportProjectKnowledge` and `CopyProjectSelection` answer at once with the run they started — or
the run already doing the same work for the same project — and the work runs in this process;
`GetKnowledgeImportRun` reads how far it has got and, once it is done, what it did.

Why: an import costs a fraction of a second per entry (0.1 s unchanged, 0.4–1.0 s new, measured on
keycloak-bench 2026-10-23) and grows with the bundle, so carrying its answer on the call put a
transport deadline on it. 3 361 entries were cut at 569 s, 1 640 were left written with no edge,
and the person read "The service refused the request (DEADLINE_EXCEEDED) without saying why". The
copy was worse: no scoped proxy location at all, so nginx's 60 s, then the stub's 120 s.

What is refused AT THE CALL, before a run exists: a bundle that does not parse, and a copy whose
selection is unusable. What fails INSIDE a run is read back as FAILED with the cause.

What this does NOT do: survive a restart of rag-service. A run is a task in this process
(`ai_council_shared.run_registry`); a poll after a restart reads UNKNOWN, and the caller sends the
same bundle again — entries already written come back unchanged and cheap. For the same reason
rag-service must run as ONE replica, held for every dispatching service by
`tests/unit/test_contracts/test_a_dispatched_review_can_be_polled_back.py`.
"""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Callable, Coroutine
from dataclasses import dataclass, field, fields
from typing import Any

from ai_council_proto.ai_council.rag.v1 import (
    CopyConflictItem,
    CopyProjectSelectionPreview,
    CopyProjectSelectionRequest,
    CopyProjectSelectionResult,
    GetKnowledgeImportRunRequest,
    ImportProjectKnowledgeRequest,
    ImportProjectKnowledgeResult,
    KnowledgeImportRun,
    KnowledgeImportRunState,
)
from ai_council_shared.export import InvalidBundleError, ParsedBundle, parse_bundle
from ai_council_shared.run_registry import RunRecord, RunRegistry, RunState
from grpclib import GRPCError
from grpclib.const import Status as GRPCStatus

from rag_service.copy_project_selection import (
    CopyOutcome,
    CopyPreview,
    CopySelection,
    CopySelectionError,
    copy_selection,
    preview_selection_copy,
    selection_refusal,
)
from rag_service.export_project_knowledge import ExportFailedError, ProjectNotFoundError
from rag_service.import_authors import AuthorResolutionError
from rag_service.import_project_knowledge import (
    ImportFailedError,
    ImportProgress,
    ImportResult,
    import_project_knowledge,
)

KIND_IMPORT = "import"
KIND_COPY = "copy"

#: `ImportResult` fields the import's own result does not carry on the wire, each for a reason:
#: only a copy overwrites or skips (a file import has no per-conflict decisions), and a copy's
#: outcome carries both as `CopyProjectSelectionResult.overwritten` / `.skipped`.
CARRIED_BY_THE_COPY = frozenset({
    "overwritten_conventions", "overwritten_knowledge", "skipped_conventions", "skipped_knowledge",
})


@dataclass(frozen=True)
class ImportRunOutcome:
    """What a finished run did: its import, and — for a copy — its own outcome per entry."""

    result: ImportResult
    copy: CopyOutcome | None = None


@dataclass
class ImportRunRecord(RunRecord[ImportRunOutcome]):
    """One dispatched import or copy: the shared record, its kind, and how far it has got."""

    kind: str = KIND_IMPORT
    progress: ImportProgress = field(default_factory=ImportProgress)


def import_run_id(kind: str, request: bytes) -> str:
    """The id of the run a request asks for — a digest of the request's own bytes.

    A repeat of the same bundle into the same project (or of the same selection) while the run is
    going re-attaches to it instead of starting a second import of the same entries.
    """
    return hashlib.sha256(b"knowledge-import/v1\0" + kind.encode() + b"\0" + request).hexdigest()[:32]


class KnowledgeImportRuns(RunRegistry[ImportRunRecord]):
    """The dispatched imports and copies of this process."""

    def __init__(self, **kwargs: Any) -> None:  # noqa: ANN401 — retain_seconds / clock, as the base takes them
        super().__init__(noun="knowledge import", **kwargs)

    def dispatch(
        self,
        *,
        kind: str,
        project_id: str,
        request: bytes,
        work: Callable[[ImportProgress], Coroutine[Any, Any, ImportRunOutcome]],
    ) -> ImportRunRecord:
        record = ImportRunRecord(
            run_id=import_run_id(kind, request), project_id=project_id, state=RunState.RUNNING,
            kind=kind,
        )
        return self.start(record, lambda: work(record.progress))


class KnowledgeImportRpcs:
    """`ImportProjectKnowledge`, `PreviewProjectSelectionCopy`, `CopyProjectSelection`,
    `GetKnowledgeImportRun` — mixed into the rag-service servicer, which owns the registry."""

    _knowledge_imports: KnowledgeImportRuns

    async def import_project_knowledge(
        self, import_project_knowledge_request: ImportProjectKnowledgeRequest,
    ) -> KnowledgeImportRun:
        req = import_project_knowledge_request
        if not req.project_id:
            raise GRPCError(GRPCStatus.INVALID_ARGUMENT, "project_id is required")
        try:
            # CPU over the whole bundle (22 MB on keycloak): off the event loop.
            parsed = await asyncio.to_thread(parse_bundle, req.bundle)
        except InvalidBundleError as exc:
            raise GRPCError(GRPCStatus.INVALID_ARGUMENT, f"{exc.code}: {exc.detail}") from exc
        record = self._knowledge_imports.dispatch(
            kind=KIND_IMPORT, project_id=req.project_id, request=bytes(req),
            work=lambda progress: _imported(parsed, req.project_id, progress),
        )
        return run_to_proto(record)

    async def preview_project_selection_copy(
        self, copy_project_selection_request: CopyProjectSelectionRequest,
    ) -> CopyProjectSelectionPreview:
        try:
            preview = await preview_selection_copy(_selection(copy_project_selection_request))
        except CopySelectionError as exc:
            raise GRPCError(GRPCStatus.INVALID_ARGUMENT, str(exc)) from exc
        except InvalidBundleError as exc:
            raise GRPCError(GRPCStatus.INVALID_ARGUMENT, f"{exc.code}: {exc.detail}") from exc
        except ProjectNotFoundError as exc:
            raise GRPCError(GRPCStatus.NOT_FOUND, str(exc)) from exc
        except (ExportFailedError, ImportFailedError, AuthorResolutionError) as exc:
            raise GRPCError(GRPCStatus.UNAVAILABLE, str(exc)) from exc
        return _preview_to_proto(preview)

    async def copy_project_selection(
        self, copy_project_selection_request: CopyProjectSelectionRequest,
    ) -> KnowledgeImportRun:
        req = copy_project_selection_request
        selection = _selection(req)
        refusal = selection_refusal(selection)
        if refusal:
            raise GRPCError(GRPCStatus.INVALID_ARGUMENT, refusal)
        record = self._knowledge_imports.dispatch(
            kind=KIND_COPY, project_id=req.target_project_id, request=bytes(req),
            work=lambda progress: _copied(selection, progress),
        )
        return run_to_proto(record)

    async def get_knowledge_import_run(
        self, get_knowledge_import_run_request: GetKnowledgeImportRunRequest,
    ) -> KnowledgeImportRun:
        req = get_knowledge_import_run_request
        record = self._knowledge_imports.get(req.run_id, project_id=req.project_id)
        if record is None:
            return KnowledgeImportRun(run_id="", state=KnowledgeImportRunState.UNKNOWN)
        return run_to_proto(record)


async def _imported(parsed: ParsedBundle, project_id: str, progress: ImportProgress) -> ImportRunOutcome:
    return ImportRunOutcome(
        await import_project_knowledge(bundle=parsed, target_project_id=project_id, progress=progress),
    )


async def _copied(selection: CopySelection, progress: ImportProgress) -> ImportRunOutcome:
    outcome = await copy_selection(selection, progress=progress)
    return ImportRunOutcome(outcome.imported, copy=outcome)


def _selection(req: CopyProjectSelectionRequest) -> CopySelection:
    return CopySelection(
        source_project_id=req.source_project_id,
        target_project_id=req.target_project_id,
        convention_fqns=list(req.convention_fqns),
        knowledge_fqns=list(req.knowledge_fqns),
        overwrite_source_fqns=list(req.overwrite_source_fqns),
        # The selection was picked from a listing that shows the user their own drafts (AF-123).
        caller_user_id=req.caller_user_id,
    )


_STATES = {
    RunState.RUNNING: KnowledgeImportRunState.RUNNING,
    RunState.COMPLETED: KnowledgeImportRunState.COMPLETED,
    RunState.FAILED: KnowledgeImportRunState.FAILED,
    RunState.UNDETERMINED: KnowledgeImportRunState.UNDETERMINED,
}


def run_to_proto(record: ImportRunRecord) -> KnowledgeImportRun:
    """One run as the wire carries it. `result` and `copy` are set exactly when it is COMPLETED."""
    outcome = record.result if record.state is RunState.COMPLETED else None
    return KnowledgeImportRun(
        run_id=record.run_id,
        state=_STATES[record.state],
        kind=record.kind,
        phase=record.progress.phase,
        entries_done=record.progress.done,
        entries_total=record.progress.total,
        result=None if outcome is None else result_to_proto(outcome.result),
        copy=None if outcome is None or outcome.copy is None else _copy_to_proto(outcome.copy),
        failure_reason=record.failure_reason,
    )


def result_to_proto(result: ImportResult) -> ImportProjectKnowledgeResult:
    """Every field of `ImportResult` by name, but those `CARRIED_BY_THE_COPY`.

    Built from the dataclass rather than listed, so a field added to `ImportResult` and not to the
    proto fails here at the first run instead of vanishing on the wire.
    """
    values = {
        f.name: getattr(result, f.name) for f in fields(ImportResult)
        if f.name not in CARRIED_BY_THE_COPY
    }
    values["unmapped_repositories"] = list(result.unmapped_repositories)
    return ImportProjectKnowledgeResult(**values)


def _copy_to_proto(copy: CopyOutcome) -> CopyProjectSelectionResult:
    return CopyProjectSelectionResult(
        copied=copy.copied, updated=copy.updated, overwritten=copy.overwritten,
        skipped=copy.skipped, adopted=copy.adopted, unchanged=copy.unchanged,
    )


def _preview_to_proto(preview: CopyPreview) -> CopyProjectSelectionPreview:
    return CopyProjectSelectionPreview(
        conflicts=[
            CopyConflictItem(
                source_fqn=c.source_fqn, kind=c.kind, source_label=c.source_label,
                target_fqn=c.target_fqn, existing_label=c.existing_label,
            )
            for c in preview.conflicts
        ],
        own_copy_source_fqns=preview.own_copy_source_fqns,
        clean_source_fqns=preview.clean_source_fqns,
        identical_source_fqns=preview.identical_source_fqns,
        repository_renames=dict(preview.repository_renames),
        unmapped_repositories=list(preview.unmapped_repositories),
    )


__all__ = [
    "CARRIED_BY_THE_COPY",
    "ImportRunOutcome",
    "ImportRunRecord",
    "KnowledgeImportRpcs",
    "KnowledgeImportRuns",
    "import_run_id",
    "result_to_proto",
    "run_to_proto",
]
