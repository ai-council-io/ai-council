"""Unit tests for orphan purge domain logic.

The purge enforces an invariant: no node in Neo4j may reference a
``file_path`` (or ``path``) that does not exist on disk. It also removes
``Package`` and ``ArchGroup`` nodes that have no remaining children, since
aggregate smells would otherwise stick to them forever.

These tests use an in-memory fake Neo4j to simulate the graph, so the
purge queries are exercised exactly as they run in production.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from graph_service.domain.purge import PurgeOrphansStats, purge_orphaned_nodes

# ---------------------------------------------------------------------------
# Fake Neo4j repository
# ---------------------------------------------------------------------------


@dataclass
class _FakeNode:
    fqn: str
    labels: set[str]
    props: dict[str, Any] = field(default_factory=dict)


@dataclass
class _FakeEdge:
    source: str
    target: str
    rel_type: str


class _FakeNeo4j:
    """Minimal in-memory Neo4j that understands the purge queries.

    Only the specific Cypher patterns issued by ``purge_orphaned_nodes``
    are supported. Anything else raises AssertionError so tests fail loudly
    on query drift.
    """

    def __init__(self) -> None:
        self.nodes: dict[str, _FakeNode] = {}
        self.edges: list[_FakeEdge] = []

    def add_node(self, fqn: str, labels: list[str], **props: Any) -> None:
        self.nodes[fqn] = _FakeNode(fqn=fqn, labels=set(labels), props=props)

    def add_edge(self, source: str, target: str, rel_type: str) -> None:
        self.edges.append(_FakeEdge(source=source, target=target, rel_type=rel_type))

    # --- repository.query surface -----------------------------------------

    async def query(
        self, cypher: str, **params: Any,
    ) -> list[dict[str, Any]]:
        # Tests pass real values for both — assert + cast at the
        # boundary so the dispatch path below sees the narrow types.
        pid_val = params.get("pid")
        paths_val = params.get("paths")
        dir_paths_val = params.get("dir_paths")
        assert isinstance(pid_val, str)
        assert paths_val is None or isinstance(paths_val, list)
        assert dir_paths_val is None or isinstance(dir_paths_val, list)
        pid: str = pid_val
        paths: list[str] = paths_val or []
        dir_paths: list[str] = dir_paths_val or []

        if "DELETE_ORPHAN_FILE_LIKE" in cypher:
            return self._delete_orphan_file_like(pid, paths, params.get("batch_size", 5000))
        if "DELETE_ORPHAN_DIRECTORIES" in cypher:
            return self._delete_orphan_directories(
                pid, dir_paths, params.get("batch_size", 5000),
            )
        if "DELETE_ORPHAN_PACKAGES" in cypher:
            return self._delete_orphan_containers(pid, is_arch_group=False)
        if "DELETE_ORPHAN_ARCH_GROUPS" in cypher:
            return self._delete_orphan_containers(pid, is_arch_group=True)
        if "COUNT_PATH_BEARING" in cypher:
            return self._count_path_bearing(pid)
        if "LIST_REPOSITORY_DIRS" in cypher:
            return self._list_repository_dirs(pid)
        raise AssertionError(f"Unexpected cypher: {cypher[:80]}")

    def _delete_orphan_directories(
        self, pid: str, authoritative: list[str], batch_size: int,
    ) -> list[dict[str, Any]]:
        auth = set(authoritative)
        to_delete: list[_FakeNode] = []
        for node in list(self.nodes.values()):
            if node.props.get("project_id") != pid:
                continue
            if "Directory" not in node.labels:
                continue
            path = node.props.get("path")
            if not path or path in auth:
                continue
            to_delete.append(node)
            if len(to_delete) >= batch_size:
                break

        rows = []
        for n in to_delete:
            rows.append({"fqn": n.fqn, "label": "Directory"})
            self.nodes.pop(n.fqn, None)
            self.edges = [
                e for e in self.edges if e.source != n.fqn and e.target != n.fqn
            ]
        return rows

    def _count_path_bearing(self, pid: str) -> list[dict[str, Any]]:
        families = {
            "File", "PythonModule", "TSModule", "PHPFile",
            "Class", "Function", "ArchSmell", "CodeSmell",
        }
        count = sum(
            1 for n in self.nodes.values()
            if n.props.get("project_id") == pid
            and (n.labels & families)
            and (n.props.get("path") or n.props.get("file_path"))
        )
        return [{"c": count}]

    def _list_repository_dirs(self, pid: str) -> list[dict[str, Any]]:
        return [
            {"path": n.props.get("path")}
            for n in self.nodes.values()
            if n.props.get("project_id") == pid
            and "Directory" in n.labels
            # The store holds the STRING the graph proto carried; read it as the query does
            # (`graph_labels.repository_flag`).
            and str(n.props.get("is_repository")).lower() == "true"
        ]

    # --- query implementations --------------------------------------------

    def _delete_orphan_file_like(
        self, pid: str, authoritative: list[str], batch_size: int,
    ) -> list[dict[str, Any]]:
        auth = set(authoritative or [])
        to_delete: list[_FakeNode] = []
        for node in list(self.nodes.values()):
            if node.props.get("project_id") != pid:
                continue
            file_path = node.props.get("file_path")
            path = node.props.get("path")
            # File-like nodes identified by their label family.
            label_family = {
                "File", "PythonModule", "TSModule", "PHPFile",
                "Class", "Function", "ArchSmell", "CodeSmell",
            }
            if not (node.labels & label_family):
                continue
            # For label families that use "path" (File/Module) we use path,
            # for Class/Function/Smell we use file_path. Either absent = skip.
            candidate = file_path or path
            if not candidate:
                continue
            if candidate in auth:
                continue
            to_delete.append(node)
            if len(to_delete) >= batch_size:
                break

        rows = []
        for n in to_delete:
            # classify by primary label for the counters
            primary = self._primary_label(n.labels)
            rows.append({"fqn": n.fqn, "label": primary})
            # drop node and its edges
            self.nodes.pop(n.fqn, None)
            self.edges = [e for e in self.edges if e.source != n.fqn and e.target != n.fqn]
        return rows

    def _delete_orphan_containers(
        self, pid: str, *, is_arch_group: bool,
    ) -> list[dict[str, Any]]:
        target_families = (
            {"ArchGroup"} if is_arch_group
            else {"PythonPackage", "TSPackage", "PHPNamespace"}
        )
        to_delete: list[_FakeNode] = []
        for node in list(self.nodes.values()):
            if node.props.get("project_id") != pid:
                continue
            if not (node.labels & target_families):
                continue
            # Orphanhood criterion mirrors the real cypher (M16):
            # packages own children via outgoing CONTAINS; ArchGroups are
            # owned via INCOMING BELONGS_TO from member packages.
            if is_arch_group:
                has_child = any(
                    e.target == node.fqn and e.rel_type == "BELONGS_TO"
                    and e.source in self.nodes
                    for e in self.edges
                )
            else:
                has_child = any(
                    e.source == node.fqn and e.rel_type == "CONTAINS"
                    and e.target in self.nodes
                    for e in self.edges
                )
            if has_child:
                continue
            to_delete.append(node)
        rows = []
        for n in to_delete:
            primary = self._primary_label(n.labels)
            rows.append({"fqn": n.fqn, "label": primary})
            self.nodes.pop(n.fqn, None)
            self.edges = [e for e in self.edges if e.source != n.fqn and e.target != n.fqn]
        return rows

    @staticmethod
    def _primary_label(labels: set[str]) -> str:
        priority = [
            "File", "PythonModule", "TSModule", "PHPFile",
            "Class", "Function", "ArchSmell", "CodeSmell",
            "PythonPackage", "TSPackage", "PHPNamespace", "ArchGroup",
        ]
        for lbl in priority:
            if lbl in labels:
                return lbl
        return next(iter(labels))


def _wrap_repo(fake: _FakeNeo4j) -> MagicMock:
    repo = MagicMock()
    repo.query = AsyncMock(side_effect=fake.query)
    return repo


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class TestPurgeOrphanedNodes:
    """End-to-end purge behaviour against an in-memory fake graph."""

    @pytest.mark.asyncio
    async def test_deletes_nodes_referencing_missing_files(self) -> None:
        fake = _FakeNeo4j()
        pid = "proj-1"
        # A kept file with its module/class chain
        fake.add_node("proj-1::file/kept.py", ["File"], project_id=pid, path="kept.py")
        fake.add_node(
            "proj-1::mod/kept", ["PythonModule"],
            project_id=pid, path="kept.py",
        )
        fake.add_node(
            "proj-1::class/Kept", ["Class"],
            project_id=pid, file_path="kept.py",
        )
        fake.add_node(
            "proj-1::pkg/kept_pkg", ["PythonPackage"],
            project_id=pid, path="kept_pkg",
        )
        fake.add_edge("proj-1::pkg/kept_pkg", "proj-1::mod/kept", "CONTAINS")

        # An orphaned file + its children
        fake.add_node(
            "proj-1::file/gone.py", ["File"], project_id=pid, path="gone.py",
        )
        fake.add_node(
            "proj-1::mod/gone", ["PythonModule"],
            project_id=pid, path="gone.py",
        )
        fake.add_node(
            "proj-1::class/Gone", ["Class"],
            project_id=pid, file_path="gone.py",
        )
        fake.add_node(
            "proj-1::func/gone_func", ["Function"],
            project_id=pid, file_path="gone.py",
        )
        fake.add_node(
            "proj-1::smell/large_gone", ["ArchSmell"],
            project_id=pid, file_path="gone.py",
        )
        # Orphaned package with no children (once gone module is deleted)
        fake.add_node(
            "proj-1::pkg/gone_pkg", ["PythonPackage"],
            project_id=pid, path="gone_pkg",
        )
        fake.add_edge("proj-1::pkg/gone_pkg", "proj-1::mod/gone", "CONTAINS")
        # Orphaned arch group with no children
        fake.add_node(
            "proj-1::arch/empty", ["ArchGroup"], project_id=pid,
        )

        repo = _wrap_repo(fake)
        stats = await purge_orphaned_nodes(repo, pid, ["kept.py", "kept_pkg"])

        assert isinstance(stats, PurgeOrphansStats)
        # File / Module / Class / Function / Smell counted
        assert stats.files_deleted == 1
        assert stats.modules_deleted == 1
        assert stats.classes_deleted == 1
        assert stats.functions_deleted == 1
        assert stats.smells_deleted == 1
        # Package gone_pkg and empty arch group removed in fixpoint passes
        assert stats.packages_deleted == 1
        assert stats.arch_groups_deleted == 1

        deleted_set = set(stats.deleted_fqns)
        assert "proj-1::file/gone.py" in deleted_set
        assert "proj-1::mod/gone" in deleted_set
        assert "proj-1::class/Gone" in deleted_set
        assert "proj-1::func/gone_func" in deleted_set
        assert "proj-1::smell/large_gone" in deleted_set
        assert "proj-1::pkg/gone_pkg" in deleted_set
        assert "proj-1::arch/empty" in deleted_set

        # Kept nodes survive
        assert "proj-1::file/kept.py" in fake.nodes
        assert "proj-1::mod/kept" in fake.nodes
        assert "proj-1::class/Kept" in fake.nodes
        assert "proj-1::pkg/kept_pkg" in fake.nodes

    @pytest.mark.asyncio
    async def test_project_isolation(self) -> None:
        """Purging project A must not touch project B."""
        fake = _FakeNeo4j()
        # Project A has an orphan file
        fake.add_node(
            "A::file/gone.py", ["File"], project_id="A", path="gone.py",
        )
        fake.add_node(
            "A::pkg/empty", ["PythonPackage"], project_id="A", path="empty",
        )
        # Project B has an orphan file too — must stay intact
        fake.add_node(
            "B::file/gone.py", ["File"], project_id="B", path="gone.py",
        )
        fake.add_node(
            "B::pkg/empty", ["PythonPackage"], project_id="B", path="empty",
        )

        repo = _wrap_repo(fake)
        # A non-empty authoritative walk (ADR-046: an EMPTY set is refused
        # as a wipe guard) that does not contain A's stale file.
        stats = await purge_orphaned_nodes(
            repo, "A", existing_file_paths=["kept.py"],
        )

        assert stats.files_deleted == 1
        assert stats.packages_deleted == 1
        assert "A::file/gone.py" not in fake.nodes
        assert "A::pkg/empty" not in fake.nodes

        # Project B untouched
        assert "B::file/gone.py" in fake.nodes
        assert "B::pkg/empty" in fake.nodes

    @pytest.mark.asyncio
    async def test_empty_authoritative_set_refuses_to_wipe(self) -> None:
        """ADR-046 guard: an empty walk against a populated graph means the
        root is missing/unmounted — refusing beats wiping the project."""
        fake = _FakeNeo4j()
        fake.add_node("p::f/a.py", ["File"], project_id="p", path="a.py")
        fake.add_node("p::f/b.py", ["File"], project_id="p", path="b.py")
        fake.add_node("p::c/X", ["Class"], project_id="p", file_path="a.py")

        repo = _wrap_repo(fake)
        stats = await purge_orphaned_nodes(repo, "p", [])
        assert stats.total() == 0
        assert "refusing full-graph wipe" in stats.skipped_reason
        assert len(fake.nodes) == 3

    @pytest.mark.asyncio
    async def test_empty_set_on_empty_graph_is_noop(self) -> None:
        fake = _FakeNeo4j()
        repo = _wrap_repo(fake)
        stats = await purge_orphaned_nodes(repo, "p", [])
        assert stats.total() == 0
        assert stats.skipped_reason == ""

    @pytest.mark.asyncio
    async def test_node_without_path_is_ignored(self) -> None:
        """Nodes with neither file_path nor path are not file-backed; leave them."""
        fake = _FakeNeo4j()
        fake.add_node(
            "p::qa/root", ["QualityAssessment"], project_id="p",
        )
        repo = _wrap_repo(fake)
        stats = await purge_orphaned_nodes(repo, "p", [])
        assert stats.files_deleted == 0
        assert "p::qa/root" in fake.nodes

    @pytest.mark.asyncio
    async def test_package_iterated_to_fixpoint(self) -> None:
        """Deleting a child package should orphan its parent package,
        which must also be deleted in a subsequent pass."""
        fake = _FakeNeo4j()
        fake.add_node("p::pkg/root", ["PythonPackage"], project_id="p", path="root")
        fake.add_node("p::pkg/mid", ["PythonPackage"], project_id="p", path="root/mid")
        fake.add_node("p::pkg/leaf", ["PythonPackage"], project_id="p", path="root/mid/leaf")
        fake.add_node("p::mod/x", ["PythonModule"], project_id="p", path="root/mid/leaf/x.py")
        fake.add_edge("p::pkg/root", "p::pkg/mid", "CONTAINS")
        fake.add_edge("p::pkg/mid", "p::pkg/leaf", "CONTAINS")
        fake.add_edge("p::pkg/leaf", "p::mod/x", "CONTAINS")

        fake.add_node("p::f/keep.py", ["File"], project_id="p", path="keep.py")

        repo = _wrap_repo(fake)
        # Non-empty walk (ADR-046 wipe guard) that keeps only keep.py.
        stats = await purge_orphaned_nodes(repo, "p", ["keep.py"])
        # Module gone → leaf empty → mid empty → root empty
        assert stats.modules_deleted == 1
        assert stats.packages_deleted == 3
        assert set(fake.nodes) == {"p::f/keep.py"}


@pytest.mark.asyncio
async def test_arch_group_with_members_survives_purge() -> None:
    """M16 regression: ArchGroups are owned via INCOMING BELONGS_TO — the
    old CONTAINS-based criterion matched EVERY group, so each pre-analysis
    purge deleted all 24 groups and they only survived when L4 re-created
    them in the same run."""
    pid = "proj-1"
    fake = _FakeNeo4j()
    fake.add_node(
        "proj-1::pkg/member", ["PythonPackage"],
        project_id=pid, path="kept_pkg",
    )
    fake.add_node("proj-1::mod/kept", ["PythonModule"], project_id=pid, path="kept.py")
    fake.add_edge("proj-1::pkg/member", "proj-1::mod/kept", "CONTAINS")
    fake.add_node("proj-1::arch/populated", ["ArchGroup"], project_id=pid)
    fake.add_edge("proj-1::pkg/member", "proj-1::arch/populated", "BELONGS_TO")
    fake.add_node("proj-1::arch/empty", ["ArchGroup"], project_id=pid)

    repo = _wrap_repo(fake)
    stats = await purge_orphaned_nodes(repo, pid, ["kept.py", "kept_pkg"])

    assert stats.arch_groups_deleted == 1
    assert "proj-1::arch/populated" in fake.nodes
    assert "proj-1::arch/empty" not in fake.nodes


@pytest.mark.asyncio
class TestMultiRepoPurgeGuard:
    """ADR-046 purge invariant: a partial-root walk must not cross-delete."""

    @staticmethod
    def _two_repo_graph() -> _FakeNeo4j:
        fake = _FakeNeo4j()
        fake.add_node(
            "p::directory/repo_a", ["Directory"],
            project_id="p", path="repo_a", is_repository="true",
        )
        fake.add_node(
            "p::directory/repo_b", ["Directory"],
            project_id="p", path="repo_b", is_repository="true",
        )
        fake.add_node(
            "p::f/repo_a/src/main.py", ["File"],
            project_id="p", path="repo_a/src/main.py",
        )
        fake.add_node(
            "p::f/repo_b/src/main.py", ["File"],
            project_id="p", path="repo_b/src/main.py",
        )
        return fake

    async def test_subdir_walk_is_refused(self) -> None:
        """A walk run from inside repo_a offers UNPREFIXED paths — treating
        them as authoritative would delete BOTH repos' nodes. Refused."""
        fake = self._two_repo_graph()
        repo = _wrap_repo(fake)
        stats = await purge_orphaned_nodes(repo, "p", ["src/main.py"])
        assert stats.total() == 0
        assert "known repositories" in stats.skipped_reason
        assert "p::f/repo_a/src/main.py" in fake.nodes
        assert "p::f/repo_b/src/main.py" in fake.nodes

    async def test_full_root_walk_purges_removed_repo(self) -> None:
        """Legit repo removal: the remaining repo's prefix is present, so
        the removed repo's nodes purge normally."""
        fake = self._two_repo_graph()
        repo = _wrap_repo(fake)
        stats = await purge_orphaned_nodes(
            repo, "p", ["repo_a/src/main.py"],
        )
        assert stats.skipped_reason == ""
        assert "p::f/repo_a/src/main.py" in fake.nodes
        assert "p::f/repo_b/src/main.py" not in fake.nodes
        assert stats.files_deleted == 1

    async def test_single_repo_project_unaffected_by_guard(self) -> None:
        """Legacy/single-repo projects (<2 repo markers) keep the historical
        behaviour — unprefixed walks are their normal shape."""
        fake = _FakeNeo4j()
        fake.add_node("p::f/a.py", ["File"], project_id="p", path="a.py")
        fake.add_node("p::f/gone.py", ["File"], project_id="p", path="gone.py")
        repo = _wrap_repo(fake)
        stats = await purge_orphaned_nodes(repo, "p", ["a.py"])
        assert stats.skipped_reason == ""
        assert stats.files_deleted == 1
        assert "p::f/a.py" in fake.nodes


class TestDirectoryPurge:
    """``Directory`` nodes outside the authoritative directory set are orphans.

    Regression: a repository removed from a project used to keep its
    ``is_repository`` Directory node forever, surfacing as a phantom
    ``Repository`` in the tree/breadcrumb/overview (``node_type_expr``
    derives the type from the property, not from a label).
    """

    @staticmethod
    def _graph_with_two_repos() -> _FakeNeo4j:
        fake = _FakeNeo4j()
        fake.add_node("p::directory/.", ["Directory"], project_id="p", path=".", name="/")
        fake.add_node(
            "p::directory/live_repo", ["Directory"],
            project_id="p", path="live_repo", is_repository="true",
        )
        fake.add_node(
            "p::directory/live_repo/src", ["Directory"],
            project_id="p", path="live_repo/src",
        )
        fake.add_node(
            "p::file/live_repo/src/main.py", ["File"],
            project_id="p", path="live_repo/src/main.py",
        )
        # A repository that was removed from the project: its clone is gone,
        # so the walk no longer offers its directory.
        fake.add_node(
            "p::directory/gone_repo", ["Directory"],
            project_id="p", path="gone_repo", is_repository="true",
        )
        fake.add_node(
            "p::directory/gone_repo/src", ["Directory"],
            project_id="p", path="gone_repo/src",
        )
        return fake

    async def test_removes_phantom_repository_directory(self) -> None:
        fake = self._graph_with_two_repos()
        repo = _wrap_repo(fake)
        stats = await purge_orphaned_nodes(
            repo, "p",
            ["live_repo/src/main.py"],
            [".", "live_repo", "live_repo/src"],
        )
        assert stats.skipped_reason == ""
        assert stats.directories_deleted == 2  # gone_repo + gone_repo/src
        assert "p::directory/gone_repo" not in fake.nodes
        assert "p::directory/gone_repo/src" not in fake.nodes
        # Live tree survives, root included.
        assert "p::directory/." in fake.nodes
        assert "p::directory/live_repo" in fake.nodes
        assert "p::directory/live_repo/src" in fake.nodes

    async def test_keeps_empty_just_cloned_repository(self) -> None:
        """A freshly cloned repo has no walkable files but IS in the
        directory set — deleting it on a 'has no children' criterion would
        make it vanish from the tree."""
        fake = _FakeNeo4j()
        fake.add_node("p::directory/.", ["Directory"], project_id="p", path=".")
        fake.add_node(
            "p::directory/fresh_repo", ["Directory"],
            project_id="p", path="fresh_repo", is_repository="true",
        )
        repo = _wrap_repo(fake)
        stats = await purge_orphaned_nodes(repo, "p", [], [".", "fresh_repo"])
        assert stats.directories_deleted == 0
        assert "p::directory/fresh_repo" in fake.nodes

    async def test_skips_pass_when_no_directory_truth_offered(self) -> None:
        """No directory list => caller has no truth to offer. Deleting every
        Directory would wipe the tree."""
        fake = self._graph_with_two_repos()
        repo = _wrap_repo(fake)
        stats = await purge_orphaned_nodes(repo, "p", ["live_repo/src/main.py"])
        assert stats.directories_deleted == 0
        assert "p::directory/gone_repo" in fake.nodes

    async def test_directory_counted_in_total(self) -> None:
        fake = _FakeNeo4j()
        fake.add_node("p::directory/.", ["Directory"], project_id="p", path=".")
        fake.add_node("p::directory/x", ["Directory"], project_id="p", path="x")
        repo = _wrap_repo(fake)
        stats = await purge_orphaned_nodes(repo, "p", [], ["."])
        assert stats.directories_deleted == 1
        assert stats.total() == 1
        assert "p::directory/x" in stats.deleted_fqns
        assert "Directory" in stats.deleted_labels
