"""Tests for rag-service.export_project_knowledge (T12.1).

The handler chains state-service ``GetProject`` + graph-service
subgraph fetch + state-service ``BatchGetUsers`` + envelope build.
Tests pin:

  * happy path produces a canonical bundle with ``exporter.mode =
    "user_export"`` and the counts the response advertises;
  * empty project still produces a valid bundle (counts zero, no
    BatchGetUsers call — saves the round trip);
  * NOT_FOUND from state-service surfaces as ``ProjectNotFoundError``
    (caller maps to 404);
  * graph-service / state-service transport failures surface as
    ``ExportFailedError`` (caller maps to 503);
  * canonical_url derivation prefers the project's real URL and only
    falls back to ``local://<path>`` when the field is empty —
    forge-backed projects must export their actual URL, not a
    placeholder;
  * input validation rejects empty project_id.
"""
from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import pytest
from ai_council_proto.ai_council.state.v1 import (
    BatchGetUsersResponse,
    GetProjectResponse,
    Project,
    Repository,
    UserInfo,
)
from ai_council_shared.export import (
    FORMAT_VERSION,
    RawConvention,
    RawKnowledgeEntry,
    SubgraphExportResult,
)
from rag_service.export_project_knowledge import (
    ExportFailedError,
    ExportResult,
    ProjectNotFoundError,
    export_project_knowledge,
)

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _project(
    *,
    project_id: str = "p1",
    name: str = "AI Council",
    canonical_url: str = "https://gitlab.com/team/ai-council",
    path: str = "",
) -> Project:
    return Project(
        id=project_id,
        name=name,
        path=path,
        canonical_url=canonical_url,
    )


def _make_state_factory(
    project: Project | None,
    users: list[UserInfo] | None = None,
    *,
    get_project_error: Exception | None = None,
    batch_get_users_error: Exception | None = None,
):
    """Build a state-service stub factory returning (stub, channel)."""
    stub = MagicMock()
    if get_project_error is not None:
        stub.get_project = AsyncMock(side_effect=get_project_error)
    else:
        stub.get_project = AsyncMock(
            return_value=GetProjectResponse(project=project or Project()),
        )
    if batch_get_users_error is not None:
        stub.batch_get_users = AsyncMock(side_effect=batch_get_users_error)
    else:
        stub.batch_get_users = AsyncMock(
            return_value=BatchGetUsersResponse(users=users or []),
        )
    channel = MagicMock()
    channel.close = MagicMock()
    return lambda: (stub, channel), stub, channel


def _make_graph_factory(
    subgraph: SubgraphExportResult,
    *,
    error: Exception | None = None,
):
    """Build a graph-service stub factory wired to return the given subgraph."""
    stub = MagicMock()
    channel = MagicMock()
    channel.close = MagicMock()
    # Replace the shared `fetch_export_subgraph` via injection instead of
    # mocking the stub's query method — keeps the test focused on handler
    # orchestration vs Cypher-level mechanics (covered separately by
    # test_orchestrator/test_export_subgraph.py).
    if error is not None:
        async def _raise(*_args: object, **_kwargs: object) -> SubgraphExportResult:
            raise error
        return lambda: (stub, channel), _raise
    async def _ok(*_args: object, **_kwargs: object) -> SubgraphExportResult:
        return subgraph
    return lambda: (stub, channel), _ok


def _kn(
    fqn: str = "p1::knowledge/note/x",
    *,
    deleted: bool = False,
    author: str = "u1",
) -> RawKnowledgeEntry:
    """RawKnowledgeEntry fixture with optional deleted_at."""
    return RawKnowledgeEntry(
        fqn=fqn,
        type="note",
        title="X",
        content="",
        format="markdown",
        tags="[]",
        affected_patterns="[]",
        author_ids=json.dumps([author]) if author else "[]",
        created_at="2026-04-01T10:00:00.000000+00:00",
        updated_at="2026-04-01T10:00:00.000000+00:00",
        deleted_at="2026-04-05T10:00:00.000000+00:00" if deleted else "",
        is_draft="",
        draft_owner_id="",
        documents=[],
    )


def _conv(fqn: str = "p1::convention/x", author: str = "u1") -> RawConvention:
    return RawConvention(
        fqn=fqn,
        name="X",
        description="",
        severity="must",
        category="architecture",
        binding_conditions="",
        scope="entity",
        enabled="true",
        author_ids=json.dumps([author]) if author else "[]",
        created_at="2026-04-01T10:00:00.000000+00:00",
        updated_at="2026-04-01T10:00:00.000000+00:00",
        is_draft="",
        draft_owner_id="",
        bindings=[],
    )


def _fixed_now() -> datetime:
    return datetime(2026, 5, 26, 12, 0, 0, tzinfo=UTC)


# ---------------------------------------------------------------------------
# Happy path
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestHappyPath:
    async def test_returns_bundle_with_counts_for_populated_project(
        self,
    ) -> None:
        subgraph = SubgraphExportResult(
            conventions=[_conv("p1::convention/a"), _conv("p1::convention/b")],
            knowledge_entries=[],
        )
        state_factory, state_stub, _ = _make_state_factory(
            _project(canonical_url="https://gitlab.com/t/ai-council"),
            users=[UserInfo(id="u1", email="alice@example.com")],
        )
        graph_factory, fetch_stub = _make_graph_factory(subgraph)

        result = await export_project_knowledge(
            "p1",
            state_stub_factory=state_factory,
            graph_stub_factory=graph_factory,
            fetch_subgraph=fetch_stub,
            now=_fixed_now,
        )

        assert isinstance(result, ExportResult)
        assert result.convention_count == 2
        assert result.knowledge_entry_count == 0

        bundle = json.loads(result.bundle.decode("utf-8"))
        assert bundle["format_version"] == FORMAT_VERSION
        assert bundle["exporter"]["mode"] == "user_export"
        assert bundle["source"]["project_id"] == "p1"
        assert bundle["source"]["canonical_url"] == "https://gitlab.com/t/ai-council"
        assert bundle["source"]["exported_count"]["conventions"] == 2
        assert bundle["source"]["exported_count"]["knowledge_entries"] == 0
        # BatchGetUsers was called once with the deduped author ids.
        state_stub.batch_get_users.assert_awaited_once()
        # GetProject was called once.
        state_stub.get_project.assert_awaited_once()

    async def test_empty_project_skips_batch_get_users(self) -> None:
        """No conventions or knowledge → no author ids → no BatchGetUsers."""
        subgraph = SubgraphExportResult(conventions=[], knowledge_entries=[])
        state_factory, state_stub, _ = _make_state_factory(_project())
        graph_factory, fetch_stub = _make_graph_factory(subgraph)

        result = await export_project_knowledge(
            "p1",
            state_stub_factory=state_factory,
            graph_stub_factory=graph_factory,
            fetch_subgraph=fetch_stub,
            now=_fixed_now,
        )
        assert result.convention_count == 0
        assert result.knowledge_entry_count == 0
        state_stub.batch_get_users.assert_not_awaited()

    async def test_a_failed_author_lookup_still_exports_and_logs_its_cause(
        self, caplog: pytest.LogCaptureFixture,
    ) -> None:
        """The export degrades to empty e-mails, and the cause lands in the log with its traceback.

        Defect f11e9d32: the degrade path returned ``{}`` with no log line, so a refused
        ``BatchGetUsers`` blanked every author of the bundle and left no trace anywhere.
        """
        subgraph = SubgraphExportResult(conventions=[_conv(author="u1")], knowledge_entries=[])
        state_factory, _, _ = _make_state_factory(
            _project(), batch_get_users_error=RuntimeError("invalid UUID 'curator'"),
        )
        graph_factory, fetch_stub = _make_graph_factory(subgraph)

        with caplog.at_level("WARNING", logger="rag_service.export_project_knowledge"):
            result = await export_project_knowledge(
                "p1",
                state_stub_factory=state_factory,
                graph_stub_factory=graph_factory,
                fetch_subgraph=fetch_stub,
                now=_fixed_now,
            )

        bundle = json.loads(result.bundle.decode("utf-8"))
        assert bundle["authors"] == [{"id": "u1", "email": ""}]
        [record] = [r for r in caplog.records if r.name == "rag_service.export_project_knowledge"]
        assert record.levelname == "WARNING"
        assert "BatchGetUsers" in record.getMessage()
        assert record.exc_info is not None
        assert "invalid UUID 'curator'" in str(record.exc_info[1])


# ---------------------------------------------------------------------------
# Soft-deleted knowledge filtering (user-facing REST contract)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestSoftDeletedFiltering:
    """The REST export must drop tombstones — the orchestrator's APOC
    S3 export still includes them (for restore parity).  See
    ``_drop_soft_deleted`` in export_project_knowledge.py for the why.
    """

    async def test_soft_deleted_knowledge_entries_excluded(self) -> None:
        subgraph = SubgraphExportResult(
            conventions=[],
            knowledge_entries=[
                _kn("p1::knowledge/note/live-a"),
                _kn("p1::knowledge/note/tombstone-b", deleted=True),
                _kn("p1::knowledge/note/live-c"),
            ],
        )
        state_factory, _, _ = _make_state_factory(_project())
        graph_factory, fetch_stub = _make_graph_factory(subgraph)

        result = await export_project_knowledge(
            "p1",
            state_stub_factory=state_factory,
            graph_stub_factory=graph_factory,
            fetch_subgraph=fetch_stub,
            now=_fixed_now,
        )

        # Counts and bundle agree — both reflect post-filter state.
        assert result.knowledge_entry_count == 2
        bundle = json.loads(result.bundle.decode("utf-8"))
        assert bundle["source"]["exported_count"]["knowledge_entries"] == 2
        titles = [e["fqn"] for e in bundle["knowledge_entries"]]
        assert "p1::knowledge/note/tombstone-b" not in str(titles)

    async def test_all_soft_deleted_produces_empty_export(self) -> None:
        subgraph = SubgraphExportResult(
            conventions=[],
            knowledge_entries=[
                _kn("p1::knowledge/note/ghost-1", deleted=True),
                _kn("p1::knowledge/note/ghost-2", deleted=True),
            ],
        )
        state_factory, _, _ = _make_state_factory(_project())
        graph_factory, fetch_stub = _make_graph_factory(subgraph)

        result = await export_project_knowledge(
            "p1",
            state_stub_factory=state_factory,
            graph_stub_factory=graph_factory,
            fetch_subgraph=fetch_stub,
            now=_fixed_now,
        )

        assert result.knowledge_entry_count == 0
        bundle = json.loads(result.bundle.decode("utf-8"))
        assert bundle["knowledge_entries"] == []


# ---------------------------------------------------------------------------
# canonical_url derivation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestCanonicalUrlDerivation:
    async def test_forge_project_uses_real_canonical_url(self) -> None:
        """Forge-backed project must export its actual canonical_url —
        NOT silently replaced by a ``local://`` placeholder.  Pre-T12.1
        the orchestrator's APOC pipeline had this fallback always, which
        was a known limitation. The user-facing path gets it right.
        """
        state_factory, _, _ = _make_state_factory(
            _project(canonical_url="https://github.com/org/repo"),
        )
        graph_factory, fetch_stub = _make_graph_factory(
            SubgraphExportResult(conventions=[], knowledge_entries=[]),
        )
        result = await export_project_knowledge(
            "p1",
            state_stub_factory=state_factory,
            graph_stub_factory=graph_factory,
            fetch_subgraph=fetch_stub,
            now=_fixed_now,
        )
        bundle = json.loads(result.bundle.decode("utf-8"))
        assert bundle["source"]["canonical_url"] == "https://github.com/org/repo"

    async def test_the_bundle_names_the_repositories_its_paths_are_spelled_in(self) -> None:
        """Format 1.3: every FQN and path in the bundle carries a repository's directory name,
        and the bundle says which, so an import into a project whose repository is named
        differently can rewrite them (ADR-215). Read off the real `Project.repositories`."""
        project = _project()
        project.repositories = [
            Repository(name="keycloak", canonical_url="https://github.com/keycloak/keycloak.git"),
            Repository(name="docs", canonical_url=""),
        ]
        state_factory, _, _ = _make_state_factory(project)
        graph_factory, fetch_stub = _make_graph_factory(
            SubgraphExportResult(conventions=[], knowledge_entries=[]),
        )
        result = await export_project_knowledge(
            "p1",
            state_stub_factory=state_factory,
            graph_stub_factory=graph_factory,
            fetch_subgraph=fetch_stub,
            now=_fixed_now,
        )
        bundle = json.loads(result.bundle.decode("utf-8"))
        assert bundle["source"]["repositories"] == [
            {"name": "docs", "canonical_url": ""},
            {"name": "keycloak", "canonical_url": "https://github.com/keycloak/keycloak.git"},
        ]

    async def test_local_project_falls_back_to_local_scheme(self) -> None:
        state_factory, _, _ = _make_state_factory(
            _project(canonical_url="", path="/repos/some-local-project"),
        )
        graph_factory, fetch_stub = _make_graph_factory(
            SubgraphExportResult(conventions=[], knowledge_entries=[]),
        )
        result = await export_project_knowledge(
            "p1",
            state_stub_factory=state_factory,
            graph_stub_factory=graph_factory,
            fetch_subgraph=fetch_stub,
            now=_fixed_now,
        )
        bundle = json.loads(result.bundle.decode("utf-8"))
        assert bundle["source"]["canonical_url"] == "local:///repos/some-local-project"

    async def test_empty_everything_falls_back_to_local_root(self) -> None:
        state_factory, _, _ = _make_state_factory(_project(canonical_url="", path=""))
        graph_factory, fetch_stub = _make_graph_factory(
            SubgraphExportResult(conventions=[], knowledge_entries=[]),
        )
        result = await export_project_knowledge(
            "p1",
            state_stub_factory=state_factory,
            graph_stub_factory=graph_factory,
            fetch_subgraph=fetch_stub,
            now=_fixed_now,
        )
        bundle = json.loads(result.bundle.decode("utf-8"))
        # Non-empty per format spec §3 (canonical_url required).
        assert bundle["source"]["canonical_url"] == "local://"


# ---------------------------------------------------------------------------
# Error paths
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestErrorPaths:
    async def test_project_not_found_raises_typed(self) -> None:
        from grpclib import GRPCError
        from grpclib import Status as GRPCStatus
        state_factory, _, _ = _make_state_factory(
            None,
            get_project_error=GRPCError(GRPCStatus.NOT_FOUND, "project not found"),
        )
        # graph_stub should never be opened on this path; build factories
        # but inject a fetch that would explode if reached.
        graph_factory, _ = _make_graph_factory(
            SubgraphExportResult(conventions=[], knowledge_entries=[]),
            error=AssertionError("graph fetch unexpectedly invoked"),
        )
        with pytest.raises(ProjectNotFoundError):
            await export_project_knowledge(
                "p1",
                state_stub_factory=state_factory,
                graph_stub_factory=graph_factory,
                fetch_subgraph=_,
                now=_fixed_now,
            )

    async def test_state_transport_failure_raises_export_failed(self) -> None:
        from grpclib import GRPCError
        from grpclib import Status as GRPCStatus
        state_factory, _, _ = _make_state_factory(
            None,
            get_project_error=GRPCError(GRPCStatus.UNAVAILABLE, "down"),
        )
        graph_factory, fetch_stub = _make_graph_factory(
            SubgraphExportResult(conventions=[], knowledge_entries=[]),
        )
        with pytest.raises(ExportFailedError):
            await export_project_knowledge(
                "p1",
                state_stub_factory=state_factory,
                graph_stub_factory=graph_factory,
                fetch_subgraph=fetch_stub,
                now=_fixed_now,
            )

    async def test_graph_subgraph_failure_raises_export_failed(self) -> None:
        state_factory, _, _ = _make_state_factory(_project())
        graph_factory, fetch_stub = _make_graph_factory(
            SubgraphExportResult(conventions=[], knowledge_entries=[]),
            error=RuntimeError("query failed"),
        )
        with pytest.raises(ExportFailedError):
            await export_project_knowledge(
                "p1",
                state_stub_factory=state_factory,
                graph_stub_factory=graph_factory,
                fetch_subgraph=fetch_stub,
                now=_fixed_now,
            )

    async def test_empty_project_id_rejected(self) -> None:
        with pytest.raises(ValueError, match="project_id"):
            await export_project_knowledge("")


# ---------------------------------------------------------------------------
# Channel lifecycle
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestChannelLifecycle:
    async def test_channels_closed_on_success(self) -> None:
        state_factory, _, state_channel = _make_state_factory(
            _project(), users=[UserInfo(id="u1", email="a@b.c")],
        )
        graph_factory, fetch_stub = _make_graph_factory(
            SubgraphExportResult(conventions=[_conv()], knowledge_entries=[]),
        )
        # Wrap the factory tuple so we can inspect the channel ref.
        graph_stub_pair = graph_factory()
        graph_channel = graph_stub_pair[1]
        await export_project_knowledge(
            "p1",
            state_stub_factory=state_factory,
            graph_stub_factory=lambda: graph_stub_pair,
            fetch_subgraph=fetch_stub,
            now=_fixed_now,
        )
        # Each channel should be closed exactly once.  We use the
        # close_channel_safely helper which calls .close on both grpclib
        # Channel and the MagicMock; assert presence rather than count
        # because the helper's exact call signature varies.
        assert state_channel.close.called or state_channel.method_calls
        assert graph_channel.close.called or graph_channel.method_calls

    async def test_channels_closed_on_error(self) -> None:
        state_factory, _, state_channel = _make_state_factory(
            None,
            get_project_error=RuntimeError("boom"),
        )
        graph_factory, fetch_stub = _make_graph_factory(
            SubgraphExportResult(conventions=[], knowledge_entries=[]),
        )
        with pytest.raises(ExportFailedError):
            await export_project_knowledge(
                "p1",
                state_stub_factory=state_factory,
                graph_stub_factory=graph_factory,
                fetch_subgraph=fetch_stub,
                now=_fixed_now,
            )
        assert state_channel.close.called or state_channel.method_calls


# ---------------------------------------------------------------------------
# Draft visibility (AF-123)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
class TestTheCallerIdentityReachesTheDomain:
    """A draft belongs to its author, and the domain is what enforces that.

    The handler's only job here is to CARRY the identity: the filter itself is
    Cypher inside graph-service, so a bundle can never contain a row this side
    then has to remember to drop. Which makes "did the identity actually
    travel?" the whole test — an export that quietly sends an empty user id
    would return a bundle that looks perfectly correct and contains nobody's
    drafts, including the caller's own.
    """

    @staticmethod
    def _recording_fetcher(
        subgraph: SubgraphExportResult, seen: list[dict[str, object]],
    ) -> Callable[..., Awaitable[SubgraphExportResult]]:
        async def _fetch(
            project_id: str,
            graph_stub: object,
            caller_user_id: str = "",
            *,
            all_drafts: bool = False,
        ) -> SubgraphExportResult:
            seen.append({
                "project_id": project_id,
                "caller_user_id": caller_user_id,
                "all_drafts": all_drafts,
            })
            return subgraph

        return _fetch

    async def test_the_exporting_user_is_passed_to_the_fetch(self) -> None:
        seen: list[dict[str, object]] = []
        state_factory, _, _ = _make_state_factory(_project())
        graph_factory, _ = _make_graph_factory(
            SubgraphExportResult(conventions=[], knowledge_entries=[]),
        )

        await export_project_knowledge(
            "p1",
            caller_user_id="user-42",
            state_stub_factory=state_factory,
            graph_stub_factory=graph_factory,
            fetch_subgraph=self._recording_fetcher(
                SubgraphExportResult(conventions=[], knowledge_entries=[]), seen,
            ),
            now=_fixed_now,
        )

        assert seen == [{
            "project_id": "p1", "caller_user_id": "user-42", "all_drafts": False,
        }]

    async def test_all_drafts_is_opt_in_and_travels(self) -> None:
        """The backup and the admin migration both go through this flag, and
        neither may be reachable by default."""
        seen: list[dict[str, object]] = []
        state_factory, _, _ = _make_state_factory(_project())
        graph_factory, _ = _make_graph_factory(
            SubgraphExportResult(conventions=[], knowledge_entries=[]),
        )

        await export_project_knowledge(
            "p1",
            caller_user_id="admin-1",
            all_drafts=True,
            state_stub_factory=state_factory,
            graph_stub_factory=graph_factory,
            fetch_subgraph=self._recording_fetcher(
                SubgraphExportResult(conventions=[], knowledge_entries=[]), seen,
            ),
            now=_fixed_now,
        )

        assert seen[0]["all_drafts"] is True

    async def test_withheld_rows_are_reported_not_swallowed(self) -> None:
        subgraph = SubgraphExportResult(
            conventions=[_conv("p1::convention/a")],
            knowledge_entries=[],
            withheld={"draft_of_another_user": 3},
        )
        state_factory, _, _ = _make_state_factory(_project())
        graph_factory, fetch_stub = _make_graph_factory(subgraph)

        result = await export_project_knowledge(
            "p1",
            caller_user_id="user-42",
            state_stub_factory=state_factory,
            graph_stub_factory=graph_factory,
            fetch_subgraph=fetch_stub,
            now=_fixed_now,
        )

        assert result.dropped == {"draft_of_another_user": 3}

    async def test_a_selection_does_not_report_project_wide_withholding(
        self,
    ) -> None:
        """The control case. A selective copy's list was picked from a listing
        that already hid other people's drafts, so a project-wide count would
        describe rows the user never asked for and could not have seen."""
        subgraph = SubgraphExportResult(
            conventions=[_conv("p1::convention/a")],
            knowledge_entries=[],
            withheld={"draft_of_another_user": 3},
        )
        state_factory, _, _ = _make_state_factory(_project())
        graph_factory, fetch_stub = _make_graph_factory(subgraph)

        result = await export_project_knowledge(
            "p1",
            caller_user_id="user-42",
            convention_fqns={"p1::convention/a"},
            state_stub_factory=state_factory,
            graph_stub_factory=graph_factory,
            fetch_subgraph=fetch_stub,
            now=_fixed_now,
        )

        assert result.dropped == {}
        assert result.convention_count == 1


@pytest.mark.asyncio
class TestTheAllDraftsExportLeavesATrace:
    """The one export that hands over other people's notes is recorded.

    Not because a log line is a control — it is not — but because this is the
    single surface in the product where one person receives another's
    unpublished writing, and "who did that, and when" must be answerable
    afterwards without reconstructing it from HTTP access logs.
    """

    @staticmethod
    def _recorder(
        seen: list[dict[str, object]],
    ) -> Callable[..., Awaitable[None]]:
        async def _record(**kwargs: object) -> None:
            seen.append(kwargs)

        return _record

    async def test_an_all_drafts_export_writes_one_audit_row(self) -> None:
        seen: list[dict[str, object]] = []
        state_factory, _, _ = _make_state_factory(_project())
        graph_factory, fetch_stub = _make_graph_factory(
            SubgraphExportResult(
                conventions=[_conv("p1::convention/a")], knowledge_entries=[],
            ),
        )

        await export_project_knowledge(
            "p1",
            caller_user_id="admin-1",
            all_drafts=True,
            state_stub_factory=state_factory,
            graph_stub_factory=graph_factory,
            fetch_subgraph=fetch_stub,
            record_audit=self._recorder(seen),
            now=_fixed_now,
        )

        assert len(seen) == 1
        assert seen[0]["actor_id"] == "admin-1"
        assert seen[0]["project_id"] == "p1"
        assert seen[0]["action"] == "export_all_drafts"

    async def test_an_ordinary_export_writes_none(self) -> None:
        """The control. An audit row on every export would bury the one row
        that matters in a pile of routine ones."""
        seen: list[dict[str, object]] = []
        state_factory, _, _ = _make_state_factory(_project())
        graph_factory, fetch_stub = _make_graph_factory(
            SubgraphExportResult(conventions=[], knowledge_entries=[]),
        )

        await export_project_knowledge(
            "p1",
            caller_user_id="user-42",
            state_stub_factory=state_factory,
            graph_stub_factory=graph_factory,
            fetch_subgraph=fetch_stub,
            record_audit=self._recorder(seen),
            now=_fixed_now,
        )

        assert seen == []
