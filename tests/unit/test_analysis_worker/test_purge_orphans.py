"""Tests for analysis-worker orphan purge activity.

These tests mock the gRPC clients and the filesystem walk, so we can
verify the contract with graph-service / vector-service without spinning
up either service.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from analysis_worker.activities.purge_orphans import (
    PurgeOrphansActivityStats,
    purge_orphaned_file_nodes,
)

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture()
def fake_graph_stub() -> AsyncMock:
    """Graph-service stub returning a canned purge response."""
    from ai_council_proto.ai_council.graph.v1 import PurgeOrphanedNodesResponse

    stub = AsyncMock()
    stub.purge_orphaned_nodes = AsyncMock(
        return_value=PurgeOrphanedNodesResponse(
            files_deleted=2,
            modules_deleted=2,
            classes_deleted=3,
            functions_deleted=4,
            smells_deleted=1,
            packages_deleted=1,
            arch_groups_deleted=0,
            deleted_fqns=[
                "p::file/gone.py",
                "p::mod/gone",
                "p::class/Gone",
                "p::func/gone_func",
                "p::smell/x",
                "p::pkg/empty",
            ],
            deleted_labels=[
                "File",
                "PythonModule",
                "Class",
                "Function",
                "ArchSmell",
                "PythonPackage",
            ],
        ),
    )
    return stub


@pytest.fixture()
def fake_vector_stub() -> AsyncMock:
    """Vector-service stub with a mocked ``delete_points``."""
    from ai_council_proto.ai_council.vector.v1 import DeletePointsResponse

    stub = AsyncMock()
    stub.delete_points = AsyncMock(return_value=DeletePointsResponse(deleted_count=6))
    return stub


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class TestPurgeOrphanedFileNodes:
    """Activity-level behaviour of ``purge_orphaned_file_nodes``."""

    @pytest.mark.asyncio
    async def test_calls_graph_with_relative_file_paths(
        self, fake_graph_stub: AsyncMock, fake_vector_stub: AsyncMock,
    ) -> None:
        """Walk results are converted to project-relative paths before gRPC."""
        project_root = Path("/tmp/fake-proj")
        walk_result = [
            project_root / "src" / "kept.py",
            project_root / "README.md",
        ]

        with (
            patch(
                "analysis_worker.activities.purge_orphans.walk_all_files",
                return_value=walk_result,
            ),
            patch(
                "analysis_worker.activities.purge_orphans._open_graph_stub",
                return_value=(fake_graph_stub, MagicMock()),
            ),
            patch(
                "analysis_worker.activities.purge_orphans._open_vector_stub",
                return_value=(fake_vector_stub, MagicMock()),
            ),
        ):
            stats = await purge_orphaned_file_nodes("p", str(project_root))

        assert isinstance(stats, PurgeOrphansActivityStats)
        assert stats.files_deleted == 2
        assert stats.packages_deleted == 1

        # Verify graph-service received project-relative paths.
        call = fake_graph_stub.purge_orphaned_nodes.call_args
        req = call[0][0]
        assert req.project_id == "p"
        assert set(req.existing_file_paths) == {"src/kept.py", "README.md"}

    @pytest.mark.asyncio
    async def test_forwards_deleted_fqns_to_vector_service(
        self, fake_graph_stub: AsyncMock, fake_vector_stub: AsyncMock,
    ) -> None:
        """Any FQN returned from graph is sent to vector-service for cleanup."""
        with (
            patch(
                "analysis_worker.activities.purge_orphans.walk_all_files",
                return_value=[],
            ),
            patch(
                "analysis_worker.activities.purge_orphans._open_graph_stub",
                return_value=(fake_graph_stub, MagicMock()),
            ),
            patch(
                "analysis_worker.activities.purge_orphans._open_vector_stub",
                return_value=(fake_vector_stub, MagicMock()),
            ),
        ):
            await purge_orphaned_file_nodes("p", "/tmp/fake")

        fake_vector_stub.delete_points.assert_called()
        # A DeletePoints call happens for every vectorized label collection.
        # Verify the hashed point IDs match ``analysis_point_id`` for the
        # (fqn, label) pairs we know graph-service returned.
        from ai_council_shared.vector_point_ids import analysis_point_id
        from analysis_worker.storage import LABEL_TO_COLLECTION

        all_ids: set[str] = set()
        for c in fake_vector_stub.delete_points.call_args_list:
            req = c[0][0]
            all_ids.update(req.point_ids)

        expected_pairs = [
            ("p::file/gone.py", "File"),
            ("p::mod/gone", "PythonModule"),
            ("p::class/Gone", "Class"),
            ("p::func/gone_func", "Function"),
            ("p::smell/x", "ArchSmell"),
            ("p::pkg/empty", "PythonPackage"),
        ]
        for fqn, label in expected_pairs:
            if label not in LABEL_TO_COLLECTION:
                continue  # label is not vectorized — won't appear
            assert analysis_point_id(fqn, label) in all_ids, (
                f"missing point id for ({fqn}, {label})"
            )

    @pytest.mark.asyncio
    async def test_vector_failure_does_not_break_activity(
        self, fake_graph_stub: AsyncMock,
    ) -> None:
        """Vector failure must be logged and swallowed; graph purge is the invariant."""
        broken_vector = AsyncMock()
        broken_vector.delete_points = AsyncMock(side_effect=RuntimeError("qdrant down"))

        with (
            patch(
                "analysis_worker.activities.purge_orphans.walk_all_files",
                return_value=[],
            ),
            patch(
                "analysis_worker.activities.purge_orphans._open_graph_stub",
                return_value=(fake_graph_stub, MagicMock()),
            ),
            patch(
                "analysis_worker.activities.purge_orphans._open_vector_stub",
                return_value=(broken_vector, MagicMock()),
            ),
        ):
            # Must NOT raise
            stats = await purge_orphaned_file_nodes("p", "/tmp/fake")

        assert stats.files_deleted == 2  # graph stats still returned

    @pytest.mark.asyncio
    async def test_no_deleted_fqns_skips_vector_call(
        self, fake_vector_stub: AsyncMock,
    ) -> None:
        """When graph returns zero FQNs, vector service should not be contacted."""
        from ai_council_proto.ai_council.graph.v1 import PurgeOrphanedNodesResponse

        empty_graph = AsyncMock()
        empty_graph.purge_orphaned_nodes = AsyncMock(
            return_value=PurgeOrphanedNodesResponse(deleted_fqns=[]),
        )

        with (
            patch(
                "analysis_worker.activities.purge_orphans.walk_all_files",
                return_value=[],
            ),
            patch(
                "analysis_worker.activities.purge_orphans._open_graph_stub",
                return_value=(empty_graph, MagicMock()),
            ),
            patch(
                "analysis_worker.activities.purge_orphans._open_vector_stub",
                return_value=(fake_vector_stub, MagicMock()),
            ),
        ):
            stats = await purge_orphaned_file_nodes("p", "/tmp/fake")

        assert stats.total() == 0
        fake_vector_stub.delete_points.assert_not_called()

    @pytest.mark.asyncio
    async def test_sends_authoritative_directory_set(
        self,
        fake_graph_stub: AsyncMock,
        fake_vector_stub: AsyncMock,
        tmp_path: Path,
    ) -> None:
        """graph-service needs directory truth to purge phantom repositories."""
        (tmp_path / "repo_a" / "src").mkdir(parents=True)
        (tmp_path / "repo_a" / "src" / "main.py").write_text("x = 1")
        (tmp_path / "repo_a" / ".git").mkdir()
        # A just-cloned empty repo must still be offered as a live directory.
        (tmp_path / "empty_repo" / ".git").mkdir(parents=True)

        with (
            patch(
                "analysis_worker.activities.purge_orphans._open_graph_stub",
                return_value=(fake_graph_stub, MagicMock()),
            ),
            patch(
                "analysis_worker.activities.purge_orphans._open_vector_stub",
                return_value=(fake_vector_stub, MagicMock()),
            ),
        ):
            await purge_orphaned_file_nodes("p", str(tmp_path))

        req = fake_graph_stub.purge_orphaned_nodes.call_args[0][0]
        assert set(req.existing_dir_paths) == {
            ".", "repo_a", "repo_a/src", "empty_repo",
        }

    @pytest.mark.asyncio
    async def test_missing_root_offers_no_directory_truth(
        self, fake_graph_stub: AsyncMock, fake_vector_stub: AsyncMock,
    ) -> None:
        """An absent tree must not let graph-service wipe every Directory."""
        with (
            patch(
                "analysis_worker.activities.purge_orphans.walk_all_files",
                return_value=[],
            ),
            patch(
                "analysis_worker.activities.purge_orphans._open_graph_stub",
                return_value=(fake_graph_stub, MagicMock()),
            ),
            patch(
                "analysis_worker.activities.purge_orphans._open_vector_stub",
                return_value=(fake_vector_stub, MagicMock()),
            ),
        ):
            await purge_orphaned_file_nodes("p", "/tmp/definitely-not-here")

        req = fake_graph_stub.purge_orphaned_nodes.call_args[0][0]
        assert list(req.existing_dir_paths) == []
