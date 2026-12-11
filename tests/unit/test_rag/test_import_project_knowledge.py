"""Tests for rag-service import_project_knowledge (T12.2.c.1; dispatched and bound per entry since ADR-215).

The import composes:
  * `bundle_for_target` — the parsed bundle in the TARGET's repository names
  * `resolve_authors_to_uuids` (T12.2.b) — target-Council user resolution + placeholder creation
  * `rekey_fqn` (T12.2.b) — per-entry namespace rewrite
  * graph.ImportConvention / ImportKnowledge — atomic rename-on-conflict AND the entry's binding,
    in the same call; the receipt says whether it bound and how many edges left

There is no project-wide rebind at the end any more: an import cut short used to leave every entry
it wrote without an edge, and a repeat whose entries all came back unchanged skipped the rebind for
good. The graph stub below answers `relinked` / `link_count` the way graph-service's
`_import_receipt` does — the domain half is pinned against a real Neo4j by
`tests/integration/test_an_imported_entry_arrives_bound_neo4j.py`.
"""
from __future__ import annotations

import dataclasses
import json
from datetime import UTC, datetime
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_proto.ai_council.graph.v1 import (
    CountPatternReachResponse,
    ImportConventionRequest,
    ImportConventionResponse,
    ImportKnowledgeRequest,
    ImportKnowledgeResponse,
)
from ai_council_proto.ai_council.state.v1 import GetProjectResponse, Project, Repository
from ai_council_shared.export import (
    ExportRepository,
    ExportSource,
    ParsedBundle,
    RawConvention,
    RawKnowledgeEntry,
    build_export_envelope,
    parse_bundle,
)
from rag_service.import_project_knowledge import (
    ImportFailedError,
    ImportProgress,
    ImportResult,
    ImportServices,
    import_project_knowledge,
)

# ---------------------------------------------------------------------------
# Bundle fixture
# ---------------------------------------------------------------------------


def _bundle(
    *,
    source_project_id: str = "src-pid",
    conventions: list[RawConvention] | None = None,
    knowledge: list[RawKnowledgeEntry] | None = None,
    authors_map: dict[str, str] | None = None,
    repositories: tuple[ExportRepository, ...] = (),
) -> ParsedBundle:
    return parse_bundle(build_export_envelope(
        source=ExportSource(
            project_id=source_project_id,
            project_name="Src",
            canonical_url="https://gitlab.example/src",
            repositories=repositories,
        ),
        exporter_mode="user_export",
        exporter_version="0.1.0",
        exported_at=datetime(2026, 4, 20, 12, 0, 0, tzinfo=UTC),
        conventions=conventions or [],
        knowledge_entries=knowledge or [],
        author_resolver=lambda ids: {
            i: (authors_map or {}).get(i, "") for i in ids
        },
    ))


def _conv(
    *,
    name: str = "no-smart-gateway",
    fqn_suffix: str = "convention/no-smart-gateway",
    bindings: list[str] | None = None,
    authors: list[str] | None = None,
) -> RawConvention:
    return RawConvention(
        fqn=f"src-pid::{fqn_suffix}",
        name=name,
        description="d",
        severity="must",
        category="arch",
        binding_conditions="",
        scope="entity",
        enabled="true",
        author_ids=json.dumps(authors or []),
        created_at="2026-04-01T10:00:00Z",
        updated_at="2026-04-01T10:00:00Z",
        is_draft="",
        draft_owner_id="",
        bindings=bindings or [],
    )


def _knowledge(
    *,
    title: str = "use-temporal",
    fqn_suffix: str = "knowledge/decision/use-temporal",
    authors: list[str] | None = None,
    docs: list[str] | None = None,
    patterns: list[str] | None = None,
) -> RawKnowledgeEntry:
    return RawKnowledgeEntry(
        fqn=f"src-pid::{fqn_suffix}",
        type="decision",
        title=title,
        content="content",
        format="markdown",
        tags=json.dumps([]),
        affected_patterns=json.dumps(patterns or []),
        author_ids=json.dumps(authors or []),
        created_at="2026-04-01T10:00:00Z",
        updated_at="2026-04-01T10:00:00Z",
        deleted_at="",
        is_draft="",
        draft_owner_id="",
        documents=docs or [],
    )


# ---------------------------------------------------------------------------
# Stub builders
# ---------------------------------------------------------------------------


def _final(req: ImportConventionRequest | ImportKnowledgeRequest) -> str:
    return f"tgt-pid::{req.target_fqn.split('::', 1)[1]}"


def _make_graph_stub(*, unchanged: bool = False, links: int = 2) -> tuple[Any, MagicMock]:
    """Graph stub for the import RPCs, answering as graph-service's receipt does.

    A written entry comes back bound (`relinked`, `link_count=links`); ``unchanged=True`` is the
    replay import, where graph-service wrote nothing and an entry that already carried its binding
    is not bound again.
    """
    stub = MagicMock()

    async def _import_conv(req: ImportConventionRequest) -> ImportConventionResponse:
        return ImportConventionResponse(
            final_fqn=_final(req), was_unchanged=unchanged,
            relinked=not unchanged, link_count=0 if unchanged else links,
        )

    async def _import_kn(req: ImportKnowledgeRequest) -> ImportKnowledgeResponse:
        return ImportKnowledgeResponse(
            final_fqn=_final(req), was_unchanged=unchanged,
            relinked=not unchanged, link_count=0 if unchanged else links,
        )

    stub.import_convention = AsyncMock(side_effect=_import_conv)
    stub.import_knowledge = AsyncMock(side_effect=_import_kn)
    # A target with no analysed code: it settles nothing the bundle cannot, as graph-service answers
    # for a project before its first analysis (`CountPatternReach`).
    stub.count_pattern_reach = AsyncMock(return_value=CountPatternReachResponse(holds_code=False))
    return lambda: (stub, MagicMock()), stub


def _make_state_stub(
    *,
    users: dict[str, str] | None = None,
    repositories: list[str] | None = None,
) -> tuple[Any, MagicMock]:
    """State stub: resolves authors via GetUserByEmail and names the target's repositories."""
    from ai_council_proto.ai_council.state.v1 import (
        CreateUserResponse,
        GetUserByEmailResponse,
        UserInfo,
    )

    stub = MagicMock()

    async def _get_user(req):  # type: ignore[no-untyped-def]
        if users and req.email in users:
            return GetUserByEmailResponse(
                found=True,
                user=UserInfo(id=users[req.email], email=req.email),
            )
        return GetUserByEmailResponse(found=False)

    async def _create_user(req):  # type: ignore[no-untyped-def]
        return CreateUserResponse(
            user=UserInfo(id=f"placeholder-{req.email}", email=req.email),
        )

    stub.get_user_by_email = AsyncMock(side_effect=_get_user)
    stub.create_user = AsyncMock(side_effect=_create_user)
    stub.get_project = AsyncMock(return_value=GetProjectResponse(project=Project(
        id="tgt-pid", repositories=[Repository(name=n) for n in repositories or []],
    )))
    return lambda: (stub, MagicMock()), stub


def _fake_indexer() -> MagicMock:
    """A KnowledgeIndexer test double with an async ``index`` method."""
    idx = MagicMock()
    idx.index = AsyncMock(return_value="point-id")
    return idx


def _services(graph: Any, state: Any, indexer: MagicMock | None = None) -> ImportServices:
    return ImportServices(graph=graph, state=state, indexer=indexer or _fake_indexer())


async def _import(
    bundle: ParsedBundle,
    *,
    graph: Any,
    state: Any,
    indexer: MagicMock | None = None,
    target: str = "tgt-pid",
    progress: ImportProgress | None = None,
) -> ImportResult:
    return await import_project_knowledge(
        bundle=bundle, target_project_id=target,
        services=_services(graph, state, indexer), progress=progress,
    )


# ---------------------------------------------------------------------------
# Happy path
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestHappyPath:
    async def test_empty_bundle_produces_zero_counts(self) -> None:
        graph_factory, graph_stub = _make_graph_stub()
        state_factory, _ = _make_state_stub()
        result = await _import(_bundle(), graph=graph_factory, state=state_factory)
        # A format-1.3 bundle names its repositories even when it has none.
        assert result == ImportResult(repositories_named=True)
        graph_stub.import_convention.assert_not_awaited()
        graph_stub.import_knowledge.assert_not_awaited()

    async def test_populated_bundle_imports_and_counts(self) -> None:
        graph_factory, graph_stub = _make_graph_stub(links=3)
        state_factory, _ = _make_state_stub(users={"alice@example.com": "uid-alice"})
        bundle = _bundle(
            conventions=[_conv(authors=["uid-a"]), _conv(name="x", fqn_suffix="convention/x")],
            knowledge=[_knowledge(authors=["uid-a"])],
            authors_map={"uid-a": "alice@example.com"},
        )
        result = await _import(bundle, graph=graph_factory, state=state_factory)
        assert result.imported_conventions == 2
        assert result.imported_knowledge == 1
        # Each convention/knowledge → one graph RPC, and that call is also its binding.
        assert graph_stub.import_convention.await_count == 2
        assert graph_stub.import_knowledge.await_count == 1

    async def test_target_fqn_is_rekeyed(self) -> None:
        """Per-entry rekey: `src-pid::convention/x` → `tgt-pid::convention/x`."""
        graph_factory, graph_stub = _make_graph_stub()
        state_factory, _ = _make_state_stub()
        await _import(
            _bundle(conventions=[_conv(fqn_suffix="convention/x")]),
            graph=graph_factory, state=state_factory,
        )
        req = graph_stub.import_convention.await_args.args[0]
        assert req.target_fqn == "tgt-pid::convention/x"
        assert req.source_fqn == "src-pid::convention/x"
        # exported_at flows through as the hash input.
        assert req.exported_at == "2026-04-20T12:00:00Z"

    async def test_author_emails_resolved_to_target_uuids(self) -> None:
        """Bundle author UID (source) → email → target UUID."""
        graph_factory, graph_stub = _make_graph_stub()
        state_factory, _ = _make_state_stub(users={"alice@example.com": "uid-alice-target"})
        await _import(
            _bundle(
                conventions=[_conv(authors=["uid-a-source"])],
                authors_map={"uid-a-source": "alice@example.com"},
            ),
            graph=graph_factory, state=state_factory,
        )
        req = graph_stub.import_convention.await_args.args[0]
        assert json.loads(req.author_ids) == ["uid-alice-target"]

    async def test_placeholder_authors_counted(self) -> None:
        """An author whose email the target does not know → placeholder created and counted."""
        graph_factory, _ = _make_graph_stub()
        state_factory, _ = _make_state_stub(users={})
        result = await _import(
            _bundle(conventions=[_conv(authors=["uid-a"])], authors_map={"uid-a": "newcomer@example.com"}),
            graph=graph_factory, state=state_factory,
        )
        assert result.placeholder_users_created == 1

    async def test_blank_email_authors_counted_as_missing(self) -> None:
        graph_factory, _ = _make_graph_stub()
        state_factory, _ = _make_state_stub()
        result = await _import(
            _bundle(conventions=[_conv(authors=["uid-a"])], authors_map={"uid-a": ""}),
            graph=graph_factory, state=state_factory,
        )
        assert result.missing_authors == 1

    async def test_rename_counters_track_was_renamed(self) -> None:
        """Two conventions, one collides at the target → renamed_conventions == 1."""
        graph_factory, graph_stub = _make_graph_stub()
        state_factory, _ = _make_state_stub()
        responses = [
            ImportConventionResponse(final_fqn="tgt-pid::convention/a-imported-deadbeef", was_renamed=True),
            ImportConventionResponse(final_fqn="tgt-pid::convention/b"),
        ]
        graph_stub.import_convention = AsyncMock(side_effect=lambda _req: responses.pop(0))
        result = await _import(
            _bundle(conventions=[
                _conv(name="a", fqn_suffix="convention/a"),
                _conv(name="b", fqn_suffix="convention/b"),
            ]),
            graph=graph_factory, state=state_factory,
        )
        assert result.renamed_conventions == 1


# ---------------------------------------------------------------------------
# Binding — each entry arrives bound, and the answer counts what was bound
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestEachEntryArrivesBound:
    async def test_the_answer_counts_what_graph_service_bound(self) -> None:
        graph_factory, _ = _make_graph_stub(links=4)
        state_factory, _ = _make_state_stub()
        result = await _import(
            _bundle(
                conventions=[_conv()],
                knowledge=[_knowledge(), _knowledge(title="b", fqn_suffix="knowledge/note/b")],
            ),
            graph=graph_factory, state=state_factory,
        )
        assert (result.relinked_conventions, result.convention_links) == (1, 4)
        assert (result.relinked_knowledge, result.knowledge_links) == (2, 8)
        assert result.link_failures == 0

    async def test_an_entry_already_bound_is_not_counted_as_bound_again(self) -> None:
        graph_factory, _ = _make_graph_stub(unchanged=True)
        state_factory, _ = _make_state_stub()
        result = await _import(
            _bundle(conventions=[_conv()], knowledge=[_knowledge()]),
            graph=graph_factory, state=state_factory,
        )
        assert result.unchanged_conventions == result.unchanged_knowledge == 1
        assert result.relinked_conventions == result.relinked_knowledge == 0
        assert result.convention_links == result.knowledge_links == 0

    async def test_the_answer_counts_the_cited_files_graph_service_reached(self) -> None:
        # `cited_link_count` is the TOUCHED edges graph-service wrote from an entry's citation; a
        # rule cites nothing, so only knowledge contributes.
        graph_factory, graph_stub = _make_graph_stub()

        async def _cited(req: ImportKnowledgeRequest) -> ImportKnowledgeResponse:
            return ImportKnowledgeResponse(final_fqn=_final(req), relinked=True, cited_link_count=3)

        graph_stub.import_knowledge = AsyncMock(side_effect=_cited)
        state_factory, _ = _make_state_stub()
        result = await _import(
            _bundle(
                conventions=[_conv()],
                knowledge=[_knowledge(), _knowledge(title="b", fqn_suffix="knowledge/note/b")],
            ),
            graph=graph_factory, state=state_factory,
        )
        assert result.knowledge_cited_links == 6

    async def test_the_answer_counts_the_revisions_graph_service_wrote_and_left(self) -> None:
        # Each entry's receipt says what became of the revisions the bundle carried with it (BR-4.3d-2);
        # the run's answer sums them, each count into its own field.
        graph_factory, graph_stub = _make_graph_stub()
        receipts = iter([(2, 0, 1), (0, 3, 0)])

        async def _revised(req: ImportKnowledgeRequest) -> ImportKnowledgeResponse:
            written, not_replayed, unplaced = next(receipts)
            return ImportKnowledgeResponse(
                final_fqn=_final(req), revisions_written=written, revisions_not_replayed=not_replayed,
                revisions_unplaced=unplaced,
            )

        graph_stub.import_knowledge = AsyncMock(side_effect=_revised)
        state_factory, _ = _make_state_stub()
        result = await _import(
            _bundle(knowledge=[_knowledge(), _knowledge(title="b", fqn_suffix="knowledge/note/b")]),
            graph=graph_factory, state=state_factory,
        )
        assert (result.revisions_written, result.revisions_not_replayed, result.revisions_unplaced) == (2, 3, 1)

    async def test_a_binding_graph_service_could_not_write_is_counted(self) -> None:
        graph_factory, graph_stub = _make_graph_stub()
        graph_stub.import_knowledge = AsyncMock(return_value=ImportKnowledgeResponse(
            final_fqn="tgt-pid::knowledge/decision/use-temporal",
            link_error="Neo4j: transaction timed out",
        ))
        state_factory, _ = _make_state_stub()
        result = await _import(
            _bundle(knowledge=[_knowledge()]), graph=graph_factory, state=state_factory,
        )
        # The entry landed; its binding did not, and the answer says so.
        assert result.imported_knowledge == 1
        assert result.link_failures == 1

    async def test_no_project_wide_rebind_is_asked_for(self) -> None:
        """The old end-of-import rebind is what a cut-short import never reached."""
        graph_factory, graph_stub = _make_graph_stub()
        state_factory, _ = _make_state_stub()
        await _import(
            _bundle(conventions=[_conv()], knowledge=[_knowledge()]),
            graph=graph_factory, state=state_factory,
        )
        graph_stub.rebind_conventions.assert_not_called()
        graph_stub.rebind_knowledge.assert_not_called()


# ---------------------------------------------------------------------------
# Repository names — the bundle's references are read in the target's names
# ---------------------------------------------------------------------------


_KEYCLOAK = (ExportRepository(name="keycloak", canonical_url="https://github.com/keycloak/keycloak.git"),)


@pytest.mark.asyncio
class TestTheBundleArrivesInTheTargetsRepositoryNames:
    async def test_a_pattern_naming_the_source_repository_reaches_graph_service_renamed(self) -> None:
        graph_factory, graph_stub = _make_graph_stub()
        state_factory, _ = _make_state_stub(repositories=["keycloak-bench"])
        bundle = _bundle(
            knowledge=[_knowledge(
                patterns=["file/keycloak/services/"],
                docs=["src-pid::file/keycloak/services/Auth.java"],
            )],
            repositories=_KEYCLOAK,
        )
        result = await _import(bundle, graph=graph_factory, state=state_factory)
        req = graph_stub.import_knowledge.await_args.args[0]
        assert json.loads(req.affected_patterns) == ["file/keycloak-bench/services/"]
        assert result.repositories_named is True
        assert result.repository_renames == {"keycloak": "keycloak-bench"}
        assert result.unmapped_repositories == ()
        assert result.references_rewritten >= 1

    async def test_a_repository_the_target_cannot_be_matched_to_is_named(self) -> None:
        graph_factory, graph_stub = _make_graph_stub()
        state_factory, _ = _make_state_stub(repositories=["alpha", "beta"])
        bundle = _bundle(
            knowledge=[_knowledge(patterns=["file/keycloak/services/"])],
            repositories=_KEYCLOAK,
        )
        result = await _import(bundle, graph=graph_factory, state=state_factory)
        assert result.unmapped_repositories == ("keycloak",)
        assert result.references_left_on_unmapped >= 1
        req = graph_stub.import_knowledge.await_args.args[0]
        assert json.loads(req.affected_patterns) == ["file/keycloak/services/"]

    async def test_a_bundle_written_before_format_1_3_says_it_named_no_repositories(self) -> None:
        graph_factory, graph_stub = _make_graph_stub()
        state_factory, _ = _make_state_stub(repositories=["keycloak-bench"])
        raw = json.loads(build_export_envelope(
            source=ExportSource(
                project_id="src-pid", project_name="Src", canonical_url="https://gitlab.example/src",
                repositories=_KEYCLOAK,
            ),
            exporter_mode="user_export", exporter_version="0.1.0",
            exported_at=datetime(2026, 4, 20, 12, 0, 0, tzinfo=UTC),
            conventions=[], knowledge_entries=[_knowledge(patterns=["file/keycloak/services/"])],
            author_resolver=lambda ids: dict.fromkeys(ids, ""),
        ))
        del raw["source"]["repositories"]
        raw["format_version"] = "1.2"
        result = await _import(
            parse_bundle(json.dumps(raw).encode()), graph=graph_factory, state=state_factory,
        )
        assert result.repositories_named is False
        assert result.repository_renames == {}
        req = graph_stub.import_knowledge.await_args.args[0]
        assert json.loads(req.affected_patterns) == ["file/keycloak/services/"]

    async def test_the_target_s_repositories_are_read_from_the_target(self) -> None:
        graph_factory, _ = _make_graph_stub()
        state_factory, state = _make_state_stub()
        await _import(_bundle(), graph=graph_factory, state=state_factory)
        assert state.get_project.await_args.args[0].id == "tgt-pid"

    async def test_state_service_unreachable_stops_the_import_before_any_write(self) -> None:
        graph_factory, graph_stub = _make_graph_stub()
        state_factory, state = _make_state_stub()
        state.get_project = AsyncMock(side_effect=OSError("connection refused"))
        with pytest.raises(ImportFailedError, match="repositories"):
            await _import(_bundle(conventions=[_conv()]), graph=graph_factory, state=state_factory)
        graph_stub.import_convention.assert_not_awaited()


# ---------------------------------------------------------------------------
# Progress — what a person waiting on a dispatched run reads
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestProgress:
    async def test_progress_counts_every_entry_of_the_bundle(self) -> None:
        graph_factory, _ = _make_graph_stub()
        state_factory, _ = _make_state_stub()
        progress = ImportProgress()
        await _import(
            _bundle(
                conventions=[_conv()],
                knowledge=[_knowledge(), _knowledge(title="b", fqn_suffix="knowledge/note/b")],
            ),
            graph=graph_factory, state=state_factory, progress=progress,
        )
        assert (progress.done, progress.total, progress.phase) == (3, 3, "done")

    async def test_progress_stops_where_the_import_stopped(self) -> None:
        graph_factory, graph_stub = _make_graph_stub()
        graph_stub.import_knowledge = AsyncMock(side_effect=RuntimeError("graph down"))
        state_factory, _ = _make_state_stub()
        progress = ImportProgress()
        with pytest.raises(ImportFailedError):
            await _import(
                _bundle(conventions=[_conv()], knowledge=[_knowledge()]),
                graph=graph_factory, state=state_factory, progress=progress,
            )
        assert (progress.done, progress.total, progress.phase) == (1, 2, "importing")


# ---------------------------------------------------------------------------
# Error paths
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestErrorPaths:
    async def test_empty_target_project_id_rejected(self) -> None:
        graph_factory, _ = _make_graph_stub()
        state_factory, _ = _make_state_stub()
        with pytest.raises(ValueError, match="target_project_id"):
            await _import(_bundle(), graph=graph_factory, state=state_factory, target="")

    async def test_graph_failure_wraps_in_import_failed(self) -> None:
        """A graph-service failure during import names the entry it stopped on."""
        graph_factory, graph_stub = _make_graph_stub()
        graph_stub.import_convention = AsyncMock(side_effect=RuntimeError("graph down"))
        state_factory, _ = _make_state_stub()
        stopped_on = r"ImportConvention\('tgt-pid::convention/no-smart-gateway'\).*graph down"
        with pytest.raises(ImportFailedError, match=stopped_on):
            await _import(_bundle(conventions=[_conv()]), graph=graph_factory, state=state_factory)


@pytest.mark.asyncio
class TestRehydration:
    async def test_reimport_to_source_project_passes_source_id_as_target(self) -> None:
        """Restore into the source project: FQNs stay unchanged (rekey is a no-op)."""
        graph_factory, graph_stub = _make_graph_stub()
        state_factory, _ = _make_state_stub()
        await _import(
            _bundle(conventions=[_conv(fqn_suffix="convention/x")]),
            graph=graph_factory, state=state_factory, target="src-pid",
        )
        req = graph_stub.import_convention.await_args.args[0]
        assert req.target_fqn == "src-pid::convention/x"
        assert req.source_fqn == "src-pid::convention/x"


@pytest.mark.asyncio
class TestSelfReviewPins:
    async def test_author_resolution_failure_propagates_unwrapped(self) -> None:
        """AuthorResolutionError propagates as itself, and no graph write runs before it."""
        from grpclib import GRPCError
        from grpclib.const import Status as GRPCStatus
        from rag_service.import_authors import AuthorResolutionError

        graph_factory, graph_stub = _make_graph_stub()
        state_factory, state = _make_state_stub()
        state.get_user_by_email = AsyncMock(
            side_effect=GRPCError(GRPCStatus.UNAVAILABLE, "state-service down"),
        )
        bundle = _bundle(conventions=[_conv(authors=["uid-a"])], authors_map={"uid-a": "alice@example.com"})
        with pytest.raises(AuthorResolutionError):
            await _import(bundle, graph=graph_factory, state=state_factory)
        graph_stub.import_convention.assert_not_awaited()
        graph_stub.import_knowledge.assert_not_awaited()

    async def test_failure_mid_loop_leaves_the_written_entries_written(self) -> None:
        """Entry k fails: 1..k-1 are written AND bound, k+1..N never run. A repeat of the same
        bundle updates its own prior copies in place."""
        graph_factory, graph_stub = _make_graph_stub()
        calls = {"n": 0}

        async def _flaky(req: ImportConventionRequest) -> ImportConventionResponse:
            calls["n"] += 1
            if calls["n"] == 1:
                return ImportConventionResponse(final_fqn=_final(req), relinked=True, link_count=1)
            raise RuntimeError("graph flake on second import")

        graph_stub.import_convention = AsyncMock(side_effect=_flaky)
        state_factory, _ = _make_state_stub()
        bundle = _bundle(conventions=[
            _conv(name="a", fqn_suffix="convention/a"),
            _conv(name="b", fqn_suffix="convention/b"),
            _conv(name="c", fqn_suffix="convention/c"),
        ])
        with pytest.raises(ImportFailedError):
            await _import(bundle, graph=graph_factory, state=state_factory)
        assert graph_stub.import_convention.await_count == 2


# ---------------------------------------------------------------------------
# Vector indexing (Qdrant architecture_insights)
# ---------------------------------------------------------------------------


def _deleted_knowledge() -> RawKnowledgeEntry:
    return dataclasses.replace(
        _knowledge(title="old", fqn_suffix="knowledge/note/old"),
        deleted_at="2026-04-10T10:00:00Z",
    )


@pytest.mark.asyncio
class TestVectorIndexing:
    """Imported knowledge is vector-indexed by the FINAL fqn the graph wrote."""

    async def test_indexes_each_entry_by_final_fqn(self) -> None:
        graph_factory, _ = _make_graph_stub()
        state_factory, _ = _make_state_stub()
        indexer = _fake_indexer()
        result = await _import(
            _bundle(knowledge=[_knowledge()]), graph=graph_factory, state=state_factory, indexer=indexer,
        )
        assert (result.indexed_knowledge, result.index_failures) == (1, 0)
        kwargs = indexer.index.call_args.kwargs
        assert kwargs["project_id"] == "tgt-pid"
        assert kwargs["fqn"] == "tgt-pid::knowledge/decision/use-temporal"
        assert kwargs["title"] == "use-temporal"
        assert kwargs["entry_type"] == "decision"

    async def test_skips_soft_deleted_entry(self) -> None:
        graph_factory, _ = _make_graph_stub()
        state_factory, _ = _make_state_stub()
        indexer = _fake_indexer()
        result = await _import(
            _bundle(knowledge=[_deleted_knowledge()]), graph=graph_factory, state=state_factory, indexer=indexer,
        )
        assert result.imported_knowledge == 1
        assert result.indexed_knowledge == 0
        indexer.index.assert_not_awaited()

    async def test_index_failure_does_not_abort_import(self) -> None:
        graph_factory, _ = _make_graph_stub()
        state_factory, _ = _make_state_stub()
        indexer = _fake_indexer()
        indexer.index = AsyncMock(side_effect=RuntimeError("vector down"))
        result = await _import(
            _bundle(knowledge=[_knowledge()]), graph=graph_factory, state=state_factory, indexer=indexer,
        )
        assert (result.imported_knowledge, result.indexed_knowledge, result.index_failures) == (1, 0, 1)

    async def test_unchanged_entries_are_not_reindexed(self) -> None:
        """A replay import embeds nothing: the point is already there, from this fqn and body."""
        graph_factory, _ = _make_graph_stub(unchanged=True)
        state_factory, _ = _make_state_stub()
        indexer = _fake_indexer()
        result = await _import(
            _bundle(knowledge=[_knowledge()]), graph=graph_factory, state=state_factory, indexer=indexer,
        )
        assert result.unchanged_knowledge == 1
        indexer.index.assert_not_awaited()


@pytest.mark.asyncio
class TestTheBindingCrossesTheImport:
    """A path rule binds by its globs — the one half a copy cannot re-derive on the target (ADR-148)."""

    async def test_a_path_rule_arrives_with_its_globs(self) -> None:
        graph_factory, graph_stub = _make_graph_stub()
        state_factory, _ = _make_state_stub()
        globs = ["scripts/hooks/**", "scripts/install-hooks.sh"]
        rule = dataclasses.replace(
            _conv(name="hooks", fqn_suffix="convention/hooks"),
            scope="path", path_globs=json.dumps(globs),
        )
        await _import(_bundle(conventions=[rule]), graph=graph_factory, state=state_factory)
        req = graph_stub.import_convention.await_args.args[0]
        assert req.scope == "path"
        assert json.loads(req.path_globs) == globs

    async def test_a_rule_that_binds_another_way_sends_no_globs(self) -> None:
        graph_factory, graph_stub = _make_graph_stub()
        state_factory, _ = _make_state_stub()
        await _import(_bundle(conventions=[_conv()]), graph=graph_factory, state=state_factory)
        assert graph_stub.import_convention.await_args.args[0].path_globs == ""
