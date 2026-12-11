"""User-facing project knowledge import (T12.2.c.1, P12.2; dispatched since ADR-215).

Counterpart to :mod:`rag_service.export_project_knowledge` — lands a parsed canonical bundle in
the target project. The caller (``knowledge_import_rpcs``) has already parsed the bundle, so a
structurally broken one is refused at the call; this module runs as a DISPATCHED run and reports
how far it has got through an :class:`ImportProgress`.

Pipeline:

  1. :func:`bundle_for_target` — the bundle in the TARGET's repository names. FQNs and paths carry
     the repository's directory name (`file/keycloak/…`), the bundle names its repositories
     (format 1.3), the target's come from state-service, and
     `ai_council_shared.export.repositories` rewrites what names code. Until 2026-10-23 a keycloak
     bundle imported into `keycloak-bench` kept every such reference and bound nothing by it.
  2. ``resolve_authors_to_uuids`` — target-Council user resolution.
  3. Per entry: ``graph.ImportConvention`` / ``graph.ImportKnowledge`` — rekeyed, written with
     rename-on-conflict, AND bound to the target's code in the same call (graph-service links the
     entry it writes, ADR-215); then the knowledge entry's vector is indexed.

Each entry is complete when its step returns: written, bound, indexed. There used to be ONE rebind
of the whole project after the last entry, and an import cut short — by a transport deadline,
3 361 entries at 569 s — left every entry it wrote with no edge; a repeat whose entries all came
back unchanged then skipped that rebind for good. What is NOT done per entry: a reference between
two entries of the same bundle (a knowledge pattern naming a convention imported later) binds on
the next analysis's rebind, not here.

Error model
-----------

* ``AuthorResolutionError`` (from author resolution) and ``ImportFailedError`` (graph-service or
  state-service transport) stop the run; the run's ``failure_reason`` carries the message.
* Entries written before the stop stay written AND bound. Re-import is idempotent: each node is
  stamped with ``imported_source_fqn``, so a repeat updates its own prior copies in place, and an
  unchanged entry an earlier import left unbound is bound on the repeat.

Channel lifecycle
-----------------

One graph-service stub for the whole run, closed in ``finally``; a channel per entry would be
chatty IPC. The state-service stub is opened per question (target repositories, authors).
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

from ai_council_proto.ai_council.graph.v1 import (
    CountPatternReachRequest,
    GraphServiceStub,
    ImportConventionRequest,
    ImportConventionResponse,
    ImportKnowledgeRequest,
    ImportKnowledgeResponse,
    KnowledgeBranchAnchor,
    KnowledgeRevisionImport,
)
from ai_council_proto.ai_council.state.v1 import GetProjectRequest, StateServiceStub
from ai_council_shared.export import (
    CONVENTION_FIELDS,
    KNOWLEDGE_FIELDS,
    TARGET_REACH_SLICE,
    ImportedConvention,
    ImportedKnowledgeEntry,
    ImportedRevision,
    Kind,
    NodeField,
    ParsedBundle,
    RepositoryMapping,
    TargetReach,
    TranslationReport,
    map_repositories,
    readings_to_judge,
    rekey_carried_fqns,
    rekey_fqn,
    state_properties,
    translate_bundle,
)
from ai_council_shared.grpc_client import close_channel_safely, create_stub, deadline_for_budget
from grpclib import GRPCError
from grpclib.exceptions import StreamTerminatedError

from rag_service.config import settings
from rag_service.import_authors import (
    AuthorResolution,
    resolve_authors_to_uuids,
)
from rag_service.knowledge_index import KnowledgeIndexer

if TYPE_CHECKING:
    from grpclib.client import Channel

logger = logging.getLogger(__name__)


class ImportFailedError(Exception):
    """A graph-service / state-service transport failure that stopped the import."""


GraphStubFactory = Callable[[], tuple[GraphServiceStub, "Channel | Any"]]
StateStubFactory = Callable[[], tuple[Any, "Channel | Any"]]


def _default_graph_stub() -> tuple[GraphServiceStub, Channel | Any]:
    return create_stub(GraphServiceStub, settings.graph_service_host)


def _default_state_stub() -> tuple[StateServiceStub, Channel | Any]:
    return create_stub(StateServiceStub, settings.state_service_host)


@dataclass(frozen=True)
class ImportServices:
    """Where the import reaches other services. Each `None` is the production default."""

    graph: GraphStubFactory | None = None
    state: StateStubFactory | None = None
    indexer: KnowledgeIndexer | None = None

    def graph_stub(self) -> tuple[GraphServiceStub, Channel | Any]:
        return (self.graph or _default_graph_stub)()


@dataclass
class ImportProgress:
    """How far a dispatched import has got — read by `GetKnowledgeImportRun` while it runs.

    Counts ENTRIES, conventions and knowledge alike, because that is what a person waiting
    compares with the bundle they chose. It does not count time: an entry can take a few
    milliseconds or a second, depending on how much code its patterns reach.
    """

    phase: str = "queued"
    done: int = 0
    total: int = 0


@dataclass(frozen=True)
class TargetBundle:
    """A bundle in the target's repository names, and what the translation took."""

    bundle: ParsedBundle
    mapping: RepositoryMapping
    report: TranslationReport


@dataclass(frozen=True)
class ImportResult:
    """What one import did — the `ImportProjectKnowledgeResult` of the wire.

    ``indexed_knowledge`` / ``index_failures`` cover the vector index (Qdrant
    ``architecture_insights``): graph import makes an entry listable, the index makes it
    retrievable; a failure leaves the graph write intact. ``relinked_*`` / ``*_links`` are the
    entries this import bound to the target's code and the edges that left; an unchanged entry that
    already carried its binding is not counted, because nothing was done to it.
    ``knowledge_cited_links`` is the edges to the files the entries cite (``:TOUCHED``) written by
    this import, counted the same way. ``revisions_*`` is what became of the branch texts the bundle
    carried with its entries (ADR-233), from graph-service's receipt for each entry.
    """

    imported_conventions: int = 0
    imported_knowledge: int = 0
    renamed_conventions: int = 0
    renamed_knowledge: int = 0
    placeholder_users_created: int = 0
    missing_authors: int = 0
    indexed_knowledge: int = 0
    index_failures: int = 0
    overwritten_conventions: int = 0
    overwritten_knowledge: int = 0
    skipped_conventions: int = 0
    skipped_knowledge: int = 0
    unchanged_conventions: int = 0
    unchanged_knowledge: int = 0
    adopted_conventions: int = 0
    adopted_knowledge: int = 0
    relinked_conventions: int = 0
    convention_links: int = 0
    relinked_knowledge: int = 0
    knowledge_links: int = 0
    knowledge_cited_links: int = 0
    link_failures: int = 0
    repositories_named: bool = False
    repository_renames: dict[str, str] = field(default_factory=dict)
    unmapped_repositories: tuple[str, ...] = ()
    references_rewritten: int = 0
    references_kept_both: int = 0
    references_left_on_unmapped: int = 0
    revisions_written: int = 0
    revisions_not_replayed: int = 0
    revisions_unplaced: int = 0


#: The allowance one `CountPatternReach` request carries: a slice of `TARGET_REACH_SLICE` readings,
#: each a count of milliseconds with the index pinned (ADR-137). The transport deadline is derived
#: from it, so the server's allowance ends first and names what it left uncounted.
TARGET_REACH_BUDGET_S = 60.0


async def bundle_for_target(
    parsed: ParsedBundle,
    target_project_id: str,
    state: StateStubFactory | None = None,
    graph: GraphStubFactory | None = None,
) -> TargetBundle:
    """``parsed`` with every reference to code in the target project's repository names.

    The import and the copy's preview call this BEFORE anything is classified or written, so the
    body a preview compares is the body the import writes. A reference the bundle cannot settle is
    settled by the target's own code (:func:`_target_reach`).
    """
    mapping = map_repositories(
        parsed.source_repositories, await _target_repositories(target_project_id, state),
    )
    reach = await _target_reach(parsed, mapping, target_project_id, graph)
    # Pure CPU over every entry of the bundle (33 610 at ten times keycloak): off the event loop,
    # so the service keeps answering polls while it runs.
    translated = await asyncio.to_thread(translate_bundle, parsed, mapping, reach)
    return TargetBundle(translated.bundle, mapping, translated.report)


async def _target_reach(
    parsed: ParsedBundle, mapping: RepositoryMapping, target_project_id: str, graph: GraphStubFactory | None,
) -> TargetReach | None:
    """What the target's code reaches with each reading the bundle cannot settle; None — not asked.

    No answer is not a failure of the import: those values travel in both readings, as they did
    before anything was asked, and the cause is logged.
    """
    readings = await asyncio.to_thread(readings_to_judge, parsed, mapping)
    if not readings:
        return None
    stub, channel = (graph or _default_graph_stub)()
    try:
        return await _ask_reach(stub, target_project_id, readings)
    except (GRPCError, OSError, TimeoutError, StreamTerminatedError):
        logger.warning(
            "CountPatternReach on project %s did not answer: %d readings its bundle cannot settle "
            "travel in both readings", target_project_id, len(readings), exc_info=True,
        )
        return None
    finally:
        await close_channel_safely(channel)


async def _ask_reach(stub: GraphServiceStub, project_id: str, readings: list[str]) -> TargetReach:
    counts: dict[str, int] = {}
    holds_code = False
    for start in range(0, len(readings), TARGET_REACH_SLICE):
        answer = await stub.count_pattern_reach(
            CountPatternReachRequest(
                project_id=project_id,
                patterns=readings[start:start + TARGET_REACH_SLICE],
                timeout_seconds=TARGET_REACH_BUDGET_S,
            ),
            timeout=deadline_for_budget(TARGET_REACH_BUDGET_S),
        )
        counts.update({c.pattern: c.entities for c in answer.counted})
        holds_code = holds_code or answer.holds_code
    return TargetReach(counts=counts, holds_code=holds_code)


async def _target_repositories(
    target_project_id: str, state: StateStubFactory | None,
) -> list[Any]:
    stub, channel = (state or _default_state_stub)()
    try:
        resp = await stub.get_project(GetProjectRequest(id=target_project_id))
    except Exception as exc:
        raise ImportFailedError(
            f"state-service could not name the target project's repositories: {exc}",
        ) from exc
    finally:
        await close_channel_safely(channel)
    return list(resp.project.repositories)


async def import_project_knowledge(
    *,
    bundle: ParsedBundle,
    target_project_id: str,
    on_conflict_by_source_fqn: dict[str, str] | None = None,
    services: ImportServices | None = None,
    progress: ImportProgress | None = None,
) -> ImportResult:
    """Land a parsed bundle in ``target_project_id``, entry by entry, and say what that did.

    ``on_conflict_by_source_fqn`` maps a bundle entry's SOURCE fqn to ``"rename"`` (the default),
    ``"overwrite"`` or ``"skip"`` — the selective copy's per-conflict decisions; a skipped entry
    is never dispatched to graph-service.
    """
    if not target_project_id:
        raise ValueError("target_project_id must be non-empty")
    services = services or ImportServices()
    progress = progress or ImportProgress()
    progress.total = len(bundle.conventions) + len(bundle.knowledge_entries)
    progress.phase = "reading the target's repositories"
    target = await bundle_for_target(bundle, target_project_id, services.state, services.graph)
    progress.phase = "resolving authors"
    authors = await resolve_authors_to_uuids(target.bundle.authors, state_stub_factory=services.state)
    run = _Run(target.bundle, target_project_id, authors, on_conflict_by_source_fqn or {}, progress)
    graph_stub, channel = services.graph_stub()
    try:
        progress.phase = "importing"
        await run.conventions(graph_stub)
        await run.knowledge(graph_stub, services.indexer or KnowledgeIndexer())
    finally:
        await close_channel_safely(channel)
    progress.phase = "done"
    result = run.result(target)
    logger.info("Import completed: target_project=%s %s", target_project_id, result)
    return result


@dataclass
class _Kind:
    """The outcomes of one kind of entry, counted from graph-service's own receipts."""

    imported: int = 0
    renamed: int = 0
    overwritten: int = 0
    adopted: int = 0
    unchanged: int = 0
    skipped: int = 0
    relinked: int = 0
    links: int = 0
    cited_links: int = 0
    link_failures: int = 0
    revisions_written: int = 0
    revisions_not_replayed: int = 0
    revisions_unplaced: int = 0

    def add(self, response: ImportConventionResponse | ImportKnowledgeResponse) -> None:
        self.imported += 1
        self.renamed += response.was_renamed
        self.overwritten += response.was_overwritten
        self.adopted += response.was_adopted
        self.unchanged += response.was_unchanged
        self.relinked += response.relinked
        self.links += response.link_count
        self.link_failures += bool(response.link_error)
        # Only knowledge cites files and carries revisions; a rule's receipt has no such counts.
        if isinstance(response, ImportKnowledgeResponse):
            self.cited_links += response.cited_link_count
            self.revisions_written += response.revisions_written
            self.revisions_not_replayed += response.revisions_not_replayed
            self.revisions_unplaced += response.revisions_unplaced


@dataclass
class _Run:
    """One import's pass over the bundle: what it writes with, and what it has counted."""

    bundle: ParsedBundle
    target: str
    authors: AuthorResolution
    policy: dict[str, str]
    progress: ImportProgress
    conv: _Kind = field(default_factory=_Kind)
    kn: _Kind = field(default_factory=_Kind)
    indexed: int = 0
    index_failures: int = 0

    async def conventions(self, stub: GraphServiceStub) -> None:
        for conv in self.bundle.conventions:
            conflict = self.policy.get(conv.fqn, "rename")
            if conflict == "skip":
                self.conv.skipped += 1
            else:
                self.conv.add(await _import_one(stub.import_convention, self._convention(conv, conflict)))
            self.progress.done += 1

    async def knowledge(self, stub: GraphServiceStub, indexer: KnowledgeIndexer) -> None:
        for ke in self.bundle.knowledge_entries:
            conflict = self.policy.get(ke.fqn, "rename")
            if conflict == "skip":
                self.kn.skipped += 1
            else:
                response = await _import_one(stub.import_knowledge, self._knowledge(ke, conflict))
                self.kn.add(response)
                _say_unwritten_revisions(response)
                # Skipped when the graph wrote nothing: the point is already there, from this fqn and
                # this body. Tombstones are not searchable.
                if not ke.deleted_at and not response.was_unchanged:
                    await self._index(indexer, response.final_fqn, ke)
            self.progress.done += 1

    def _convention(self, conv: ImportedConvention, conflict: str) -> ImportConventionRequest:
        # The record's OWN fqn stays the source's — the identity the conflict policy and the
        # provenance stamp are keyed on. What is rewritten is the FQNs it POINTS AT.
        conv = replace(conv, **rekey_carried_fqns(
            conv, CONVENTION_FIELDS, self.bundle.source_project_id, self.target,
        ))
        return ImportConventionRequest(
            project_id=self.target,
            target_fqn=rekey_fqn(self.bundle.source_project_id, self.target, conv.fqn),
            source_fqn=conv.fqn,
            exported_at=self.bundle.exported_at,
            name=conv.name, description=conv.description,
            severity=conv.severity, category=conv.category,
            binding_conditions=json.dumps(conv.binding_conditions) if conv.binding_conditions else "",
            scope=conv.scope,
            # What a `scope="path"` rule binds by (ADR-111) — body, so a field of its own.
            path_globs=json.dumps(conv.path_globs) if conv.path_globs else "",
            author_ids=json.dumps(_resolved_author_uuids(conv.author_emails, self.authors)),
            carried_state=_carried_state(conv, CONVENTION_FIELDS, self.authors),
            on_conflict=conflict,
        )

    def _knowledge(self, ke: ImportedKnowledgeEntry, conflict: str) -> ImportKnowledgeRequest:
        ke = replace(ke, **rekey_carried_fqns(
            ke, KNOWLEDGE_FIELDS, self.bundle.source_project_id, self.target,
        ))
        return ImportKnowledgeRequest(
            project_id=self.target,
            target_fqn=rekey_fqn(self.bundle.source_project_id, self.target, ke.fqn),
            source_fqn=ke.fqn,
            exported_at=self.bundle.exported_at,
            entry_type=ke.type, title=ke.title, content=ke.content, format=ke.format,
            tags=json.dumps(ke.tags),
            affected_patterns=json.dumps(ke.affected_patterns),
            author_ids=json.dumps(_resolved_author_uuids(ke.author_emails, self.authors)),
            carried_state=_carried_state(ke, KNOWLEDGE_FIELDS, self.authors),
            # Where the entry lived (ADR-061); without it every branch of the source collapsed
            # onto the target's defaults.
            branches=[_anchor(a) for a in ke.branch_anchors],
            # Its texts on other lines (format 1.4; ADR-233 BR-D4), in the bundle's order.
            revisions=[_revision(r, self.authors) for r in ke.revisions],
            on_conflict=conflict,
        )

    async def _index(self, indexer: KnowledgeIndexer, final_fqn: str, ke: ImportedKnowledgeEntry) -> None:
        """Vector-index one landed entry by the FINAL fqn the graph wrote (point id is derived from it).

        Best-effort: a vector-service hiccup must not roll back the graph write; it is counted, and
        a re-import upserts the same point.
        """
        try:
            await indexer.index(
                project_id=self.target, fqn=final_fqn,
                title=ke.title, content=ke.content, entry_type=ke.type,
            )
        except Exception:  # noqa: BLE001 — counted and logged; the graph write stands
            logger.warning(
                "Vector index failed for imported knowledge %s (graph write kept; re-run import "
                "to backfill)", final_fqn, exc_info=True,
            )
            self.index_failures += 1
        else:
            self.indexed += 1

    def result(self, target: TargetBundle) -> ImportResult:
        return ImportResult(
            imported_conventions=self.conv.imported, imported_knowledge=self.kn.imported,
            renamed_conventions=self.conv.renamed, renamed_knowledge=self.kn.renamed,
            placeholder_users_created=self.authors.placeholders_created,
            missing_authors=self.authors.blank_emails_skipped,
            indexed_knowledge=self.indexed, index_failures=self.index_failures,
            overwritten_conventions=self.conv.overwritten, overwritten_knowledge=self.kn.overwritten,
            skipped_conventions=self.conv.skipped, skipped_knowledge=self.kn.skipped,
            unchanged_conventions=self.conv.unchanged, unchanged_knowledge=self.kn.unchanged,
            adopted_conventions=self.conv.adopted, adopted_knowledge=self.kn.adopted,
            relinked_conventions=self.conv.relinked, convention_links=self.conv.links,
            relinked_knowledge=self.kn.relinked, knowledge_links=self.kn.links,
            knowledge_cited_links=self.kn.cited_links,
            link_failures=self.conv.link_failures + self.kn.link_failures,
            repositories_named=target.mapping.named,
            repository_renames=dict(target.mapping.renames),
            unmapped_repositories=target.mapping.unmapped,
            references_rewritten=target.report.rewritten,
            references_kept_both=target.report.kept_both,
            references_left_on_unmapped=target.report.left_on_unmapped,
            revisions_written=self.kn.revisions_written,
            revisions_not_replayed=self.kn.revisions_not_replayed,
            revisions_unplaced=self.kn.revisions_unplaced,
        )


async def _import_one(
    rpc: Callable[[Any], Any], request: ImportConventionRequest | ImportKnowledgeRequest,
) -> Any:  # noqa: ANN401 — the response type of whichever import RPC was given
    """Dispatch one Import RPC; a transport failure stops the run and names the entry."""
    try:
        return await rpc(request)
    except Exception as exc:
        kind = "Convention" if isinstance(request, ImportConventionRequest) else "Knowledge"
        raise ImportFailedError(
            f"graph.Import{kind}({request.target_fqn!r}) failed: {exc}",
        ) from exc


def _anchor(a: Any) -> KnowledgeBranchAnchor:  # noqa: ANN401 — an ImportedBranchAnchor
    return KnowledgeBranchAnchor(
        name=a.name,
        repo_id=a.repo_id,
        is_default="true" if a.is_default else "",
        status=a.status,
        incarnation=a.incarnation or "1",
        commit_sha=a.commit_sha,
        anchor_state=a.anchor_state,
        task_id=a.task_id,
    )


def _say_unwritten_revisions(response: ImportKnowledgeResponse) -> None:
    """The revisions graph-service did not write for one entry, in the import's log, by the entry they belong to: the
    run's result counts them (``ImportResult.revisions_*``) and names no entry."""
    if response.revisions_not_replayed or response.revisions_unplaced:
        logger.warning(
            "Imported knowledge %s: %d revision(s) written, %d not replayed (the entry already stood here), "
            "%d unplaced (none of their branches is in the target)",
            response.final_fqn, response.revisions_written, response.revisions_not_replayed,
            response.revisions_unplaced,
        )


def _revision(r: ImportedRevision, authors: AuthorResolution) -> KnowledgeRevisionImport:
    return KnowledgeRevisionImport(
        title=r.title, content=r.content, format=r.format, tags=list(r.tags),
        author_ids=_resolved_author_uuids(r.author_emails, authors),
        based_on=list(r.based_on), tombstone=r.tombstone,
        branches=[_anchor(a) for a in r.branch_anchors],
        provenance_files=list(r.provenance_files), provenance_source=r.provenance_source,
        provenance_basis=r.provenance_basis,
    )


def _resolved_author_uuids(
    author_emails: list[str], authors: AuthorResolution,
) -> list[str]:
    """Map an entry's author EMAILS to target-Council UUIDs.

    Skips emails that didn't resolve (blank in bundle, or state-service contract violation). The
    imported entry still lands; the gap is surfaced via ``ImportResult.missing_authors``.
    """
    return [
        authors.email_to_uuid[email]
        for email in author_emails
        if email and email in authors.email_to_uuid
    ]


def _carried_state(
    record: object,
    fields: tuple[NodeField, ...],
    authors: AuthorResolution,
) -> dict[str, str]:
    """Encode a parsed record's STANDING back into Neo4j's string forms.

    The mirror of the envelope's renderer, driven by the same registry so the two directions cannot
    disagree about what travels. An empty value is left out entirely: absent means "this state is
    not set", which is a different fact from an empty string. User references resolve through the
    same email→UUID map as ``authors`` — which is what binds a draft's owner on import.
    """
    out: dict[str, str] = {}
    for f in state_properties(fields):
        value = getattr(record, f.attr, None)
        out[f.prop] = _encode_state(f, value, authors)
    return {key: value for key, value in out.items() if value}


def _encode_state(
    f: NodeField, value: object, authors: AuthorResolution,
) -> str:
    if f.kind is Kind.BOOL:
        if value:
            return "true"
        return "false" if f.explicit_false else ""
    if f.kind is Kind.JSON_LIST:
        items = value if isinstance(value, list) else []
        return json.dumps([str(item) for item in items]) if items else ""
    if f.kind is Kind.USER_ID:
        # An email the target Council does not know resolves to nothing, and the stamp loses its
        # "who" while keeping its "when" — counted in ``ImportResult.missing_authors``.
        return authors.email_to_uuid.get(str(value or ""), "")
    return str(value or "")


__all__ = [
    "ImportFailedError",
    "ImportProgress",
    "ImportResult",
    "ImportServices",
    "TargetBundle",
    "bundle_for_target",
    "import_project_knowledge",
]
