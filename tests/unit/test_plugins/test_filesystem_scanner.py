"""Unit tests for the filesystem scanner (L0_filesystem)."""

from __future__ import annotations

from pathlib import Path

from ai_council_plugins.l1_structure.filesystem import scan_file, scan_filesystem
from ai_council_shared.file_discovery import (
    derive_directory_paths,
    detect_repo_dirs,
    walk_all_files,
)


def _make_project(tmp_path: Path, files: dict[str, str | None]) -> Path:
    """Create a project structure and return project path.

    A ``None`` value for a key produces a binary file (PNG signature
    bytes); a ``str`` value writes that text content.
    """
    for rel, content in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        if content is not None:
            p.write_text(content)
        else:
            p.write_bytes(b"\x89PNG\r\n")
    return tmp_path


class TestFilesystemScannerBasic:
    def test_creates_file_nodes_for_all_files(self, tmp_path: Path) -> None:
        project = _make_project(tmp_path, {
            "main.py": "print('hello')",
            "README.md": "# readme",
            "config.yml": "key: value",
            "scripts/deploy.sh": "#!/bin/bash",
        })
        result = scan_filesystem("proj1", project)

        file_fqns = {n.fqn for n in result.nodes if n.label == "File"}
        assert "proj1::file/main.py" in file_fqns
        assert "proj1::file/README.md" in file_fqns
        assert "proj1::file/config.yml" in file_fqns
        assert "proj1::file/scripts/deploy.sh" in file_fqns

    def test_creates_directory_nodes(self, tmp_path: Path) -> None:
        project = _make_project(tmp_path, {
            "src/app/main.py": "x = 1",
            "docs/guide.md": "# guide",
        })
        result = scan_filesystem("proj1", project)

        dir_fqns = {n.fqn for n in result.nodes if n.label == "Directory"}
        assert "proj1::directory/src" in dir_fqns
        assert "proj1::directory/src/app" in dir_fqns
        assert "proj1::directory/docs" in dir_fqns

    def test_creates_contains_edges(self, tmp_path: Path) -> None:
        project = _make_project(tmp_path, {
            "src/main.py": "x = 1",
        })
        result = scan_filesystem("proj1", project)

        edges = [(e.source_fqn, e.target_fqn, e.edge_type) for e in result.edges]
        # Directory → File
        assert ("proj1::directory/src", "proj1::file/src/main.py", "CONTAINS") in edges
        # No Directory → Directory for root-level dir (parent is ".")

    def test_directory_to_directory_contains(self, tmp_path: Path) -> None:
        project = _make_project(tmp_path, {
            "a/b/c.txt": "content",
        })
        result = scan_filesystem("proj1", project)

        edges = [(e.source_fqn, e.target_fqn, e.edge_type) for e in result.edges]
        assert ("proj1::directory/a", "proj1::directory/a/b", "CONTAINS") in edges
        assert ("proj1::directory/a/b", "proj1::file/a/b/c.txt", "CONTAINS") in edges

    def test_file_properties(self, tmp_path: Path) -> None:
        project = _make_project(tmp_path, {
            "script.sh": "#!/bin/bash\necho hello\n",
        })
        result = scan_filesystem("proj1", project)

        file_nodes = [n for n in result.nodes if n.label == "File"]
        assert len(file_nodes) == 1
        props = file_nodes[0].properties
        assert props["path"] == "script.sh"
        assert props["name"] == "script.sh"
        assert props["extension"] == ".sh"
        assert props["loc"] == 2

    def test_binary_files_no_loc(self, tmp_path: Path) -> None:
        project = _make_project(tmp_path, {
            "logo.png": None,
        })
        result = scan_filesystem("proj1", project)

        file_nodes = [n for n in result.nodes if n.label == "File"]
        assert len(file_nodes) == 1
        assert "loc" not in file_nodes[0].properties


class TestFilesystemScannerGitignore:
    def test_respects_gitignore(self, tmp_path: Path) -> None:
        project = _make_project(tmp_path, {
            ".gitignore": "*.log\nbuild/\n",
            "main.py": "x = 1",
            "debug.log": "log data",
            "build/output.js": "compiled",
        })
        result = scan_filesystem("proj1", project)

        file_fqns = {n.fqn for n in result.nodes if n.label == "File"}
        assert "proj1::file/main.py" in file_fqns
        assert "proj1::file/.gitignore" in file_fqns
        assert "proj1::file/debug.log" not in file_fqns
        assert "proj1::file/build/output.js" not in file_fqns

    def test_skips_dot_git(self, tmp_path: Path) -> None:
        project = _make_project(tmp_path, {
            "main.py": "x = 1",
        })
        (project / ".git").mkdir()
        (project / ".git" / "HEAD").write_text("ref: refs/heads/main")

        result = scan_filesystem("proj1", project)

        file_fqns = {n.fqn for n in result.nodes if n.label == "File"}
        assert not any("/.git/" in fqn or fqn.endswith("/.git") for fqn in file_fqns)


class TestFilesystemScannerMetadata:
    def test_metadata_counts(self, tmp_path: Path) -> None:
        project = _make_project(tmp_path, {
            "a.py": "x",
            "b.md": "y",
            "sub/c.sh": "z",
        })
        result = scan_filesystem("proj1", project)

        assert result.metadata["total_files"] == 3
        # 2 directories: the synthetic project root (".") + "sub". The
        # root anchor lets the tree query always find a single root for
        # a project, even one whose files all sit at the top level.
        assert result.metadata["total_dirs"] == 2

    def test_empty_project(self, tmp_path: Path) -> None:
        result = scan_filesystem("proj1", tmp_path)

        assert result.metadata["total_files"] == 0
        # The synthetic project-root Directory is emitted unconditionally,
        # so an empty project still has one Directory node and one node
        # in total. Edges remain zero because nothing nests inside it.
        assert result.metadata["total_dirs"] == 1
        assert len(result.nodes) == 1
        assert len(result.edges) == 0
        root = result.nodes[0]
        assert root.label == "Directory"
        assert root.properties.get("path") == "."

    def test_top_level_files_attach_to_synthetic_root(self, tmp_path: Path) -> None:
        """Top-level files must have an incoming CONTAINS edge from the
        project-root Directory — without that edge the tree query would
        return zero roots for repos like ``git_test`` (only ``.txt`` files
        at the top).
        """
        project = _make_project(tmp_path, {
            "1.txt": "hello",
            "2.txt": "world",
        })
        result = scan_filesystem("proj1", project)

        root_fqn = "proj1::directory/."
        contains_to_files = [
            e for e in result.edges
            if e.edge_type == "CONTAINS" and e.source_fqn == root_fqn
        ]
        targets = {e.target_fqn for e in contains_to_files}
        assert "proj1::file/1.txt" in targets
        assert "proj1::file/2.txt" in targets

    def test_top_level_subdirs_attach_to_synthetic_root(self, tmp_path: Path) -> None:
        """Top-level subdirectories also anchor on the project root."""
        project = _make_project(tmp_path, {
            "src/main.py": "x = 1",
            "docs/notes.md": "# Notes",
        })
        result = scan_filesystem("proj1", project)

        root_fqn = "proj1::directory/."
        edges_from_root = [
            e for e in result.edges
            if e.edge_type == "CONTAINS" and e.source_fqn == root_fqn
        ]
        targets = {e.target_fqn for e in edges_from_root}
        assert "proj1::directory/src" in targets
        assert "proj1::directory/docs" in targets


class TestRepositoryMarking:
    """ADR-046 (M2.4): top-level repo dirs get ``is_repository`` property."""

    @staticmethod
    def _dir_node(result: object, path: str) -> dict:
        for n in result.nodes:  # type: ignore[attr-defined]
            if n.label == "Directory" and n.properties.get("path") == path:
                return n.properties
        raise AssertionError(f"no Directory node for {path!r}")

    def test_top_level_git_dirs_marked(self, tmp_path: Path) -> None:
        _make_project(tmp_path, {
            "repo_a/src/main.py": "x = 1",
            "repo_b/app.py": "x = 1",
            "notes/readme.md": "hi",
        })
        (tmp_path / "repo_a" / ".git").mkdir()
        (tmp_path / "repo_b" / ".git").mkdir()
        result = scan_filesystem("proj", tmp_path)
        assert self._dir_node(result, "repo_a")["is_repository"] is True
        assert self._dir_node(result, "repo_b")["is_repository"] is True
        assert "is_repository" not in self._dir_node(result, "notes")

    def test_symlinked_repo_marked(self, tmp_path: Path) -> None:
        live = tmp_path / "live"
        (live / ".git").mkdir(parents=True)
        (live / "app.py").write_text("x = 1")
        root = tmp_path / "root"
        root.mkdir()
        (root / "web").symlink_to(live, target_is_directory=True)
        result = scan_filesystem("proj", root)
        assert self._dir_node(result, "web")["is_repository"] is True

    def test_empty_repo_dir_still_gets_node_and_edge(self, tmp_path: Path) -> None:
        # A just-cloned empty repo has .git but no walkable files — the tree
        # must still show it under the project root.
        (tmp_path / "empty_repo" / ".git").mkdir(parents=True)
        (tmp_path / "other.py").write_text("x = 1")
        result = scan_filesystem("proj", tmp_path)
        assert self._dir_node(result, "empty_repo")["is_repository"] is True
        edge_pairs = {(e.source_fqn, e.target_fqn) for e in result.edges}
        assert (
            "proj::directory/.", "proj::directory/empty_repo",
        ) in edge_pairs

    def test_nested_git_dir_not_marked(self, tmp_path: Path) -> None:
        # Only TOP-LEVEL dirs are repositories; a vendored nested git repo
        # must not surface as a Repository in the tree.
        _make_project(tmp_path, {"repo_a/vendor/dep/lib.py": "x = 1"})
        (tmp_path / "repo_a" / ".git").mkdir()
        (tmp_path / "repo_a" / "vendor" / "dep" / ".git").mkdir(parents=True)
        result = scan_filesystem("proj", tmp_path)
        assert self._dir_node(result, "repo_a")["is_repository"] is True
        nested = self._dir_node(result, "repo_a/vendor/dep")
        assert "is_repository" not in nested


class TestDirectorySetMatchesPurgeTruth:
    """The scan and the orphan purge MUST agree on the directory set.

    The purge deletes every ``Directory`` node whose path is not in
    ``derive_directory_paths(...)``. If that helper ever drifts from what
    ``scan_filesystem`` writes, the purge would delete directories the scan
    just created (or keep phantoms alive forever). This pins them together.
    """

    @staticmethod
    def _scanned_dir_paths(result: object) -> set[str]:
        return {
            str(n.properties["path"])
            for n in result.nodes  # type: ignore[attr-defined]
            if n.label == "Directory"
        }

    def test_agrees_on_multi_repo_tree(self, tmp_path: Path) -> None:
        _make_project(tmp_path, {
            "repo_a/src/deep/mod.py": "x = 1",
            "repo_a/README.md": "doc",
            "repo_b/main.py": "y = 2",
            "top_level.txt": "z",
        })
        (tmp_path / "repo_a" / ".git").mkdir()
        (tmp_path / "repo_b" / ".git").mkdir()
        # An empty, just-cloned repo: no walkable files at all.
        (tmp_path / "empty_repo" / ".git").mkdir(parents=True)

        result = scan_filesystem("proj", tmp_path)
        scanned = self._scanned_dir_paths(result)

        rel_files = [
            str(p.relative_to(tmp_path)) for p in walk_all_files(tmp_path)
        ]
        derived = derive_directory_paths(rel_files, detect_repo_dirs(tmp_path))

        assert scanned == derived
        assert "empty_repo" in derived
        assert "." in derived


class TestScanSingleFile:
    """``scan_file`` is the per-file form of the full scan.

    Incremental analysis sees one edited file and must place it in the graph
    exactly where a full scan would have — same FQN, same properties, same
    parent chain. Anything else makes the incremental graph diverge from the
    full-analysis graph, which is how non-code files went missing in the
    first place.
    """

    @staticmethod
    def _nodes_by_fqn(result: object) -> dict[str, object]:
        return {
            n.fqn: n
            for n in result.nodes  # type: ignore[attr-defined]
        }

    @staticmethod
    def _edges(result: object) -> set[tuple[str, str, str]]:
        return {
            (e.source_fqn, e.target_fqn, e.edge_type)
            for e in result.edges  # type: ignore[attr-defined]
        }

    def test_creates_file_node_for_unparsed_extension(self, tmp_path: Path) -> None:
        project = _make_project(tmp_path, {
            "scripts/hooks/kb-gate.sh": "#!/bin/bash\necho hi\n",
        })
        result = scan_file("proj1", project, "scripts/hooks/kb-gate.sh")

        node = self._nodes_by_fqn(result)["proj1::file/scripts/hooks/kb-gate.sh"]
        assert node.label == "File"  # type: ignore[attr-defined]
        assert node.properties["name"] == "kb-gate.sh"  # type: ignore[attr-defined]
        assert node.properties["extension"] == ".sh"  # type: ignore[attr-defined]
        assert node.properties["loc"] == 2  # type: ignore[attr-defined]

    def test_creates_ancestor_directories_and_contains_edges(
        self, tmp_path: Path,
    ) -> None:
        project = _make_project(tmp_path, {"a/b/c.sh": "#!/bin/bash"})
        result = scan_file("proj1", project, "a/b/c.sh")

        fqns = set(self._nodes_by_fqn(result))
        assert "proj1::directory/." in fqns
        assert "proj1::directory/a" in fqns
        assert "proj1::directory/a/b" in fqns

        edges = self._edges(result)
        assert ("proj1::directory/.", "proj1::directory/a", "CONTAINS") in edges
        assert ("proj1::directory/a", "proj1::directory/a/b", "CONTAINS") in edges
        assert ("proj1::directory/a/b", "proj1::file/a/b/c.sh", "CONTAINS") in edges

    def test_top_level_file_attaches_to_synthetic_root(self, tmp_path: Path) -> None:
        project = _make_project(tmp_path, {"notes.md": "# notes"})
        result = scan_file("proj1", project, "notes.md")

        assert (
            "proj1::directory/.", "proj1::file/notes.md", "CONTAINS",
        ) in self._edges(result)

    def test_binary_file_has_no_loc(self, tmp_path: Path) -> None:
        project = _make_project(tmp_path, {"assets/logo.png": None})
        result = scan_file("proj1", project, "assets/logo.png")

        node = self._nodes_by_fqn(result)["proj1::file/assets/logo.png"]
        assert "loc" not in node.properties  # type: ignore[attr-defined]

    def test_marks_ancestor_repository_directory(self, tmp_path: Path) -> None:
        project = _make_project(tmp_path, {"repo_a/scripts/run.sh": "#!/bin/bash"})
        (tmp_path / "repo_a" / ".git").mkdir()

        result = scan_file("proj1", project, "repo_a/scripts/run.sh")
        repo_node = self._nodes_by_fqn(result)["proj1::directory/repo_a"]

        assert repo_node.properties.get("is_repository") is True  # type: ignore[attr-defined]

    def test_matches_what_a_full_scan_would_produce(self, tmp_path: Path) -> None:
        """The invariant: one file's inventory is a subset of the full scan's."""
        project = _make_project(tmp_path, {
            "repo_a/src/deep/mod.py": "x = 1",
            "repo_a/scripts/deploy.sh": "#!/bin/bash\nset -e\n",
            "top.txt": "z",
        })
        (tmp_path / "repo_a" / ".git").mkdir()

        full = scan_filesystem("proj", project)
        single = scan_file("proj", project, "repo_a/scripts/deploy.sh")

        full_nodes = self._nodes_by_fqn(full)
        for fqn, node in self._nodes_by_fqn(single).items():
            assert fqn in full_nodes, fqn
            assert node.label == full_nodes[fqn].label  # type: ignore[attr-defined]
            assert node.properties == full_nodes[fqn].properties  # type: ignore[attr-defined]

        assert self._edges(single) <= self._edges(full)

    def test_layer_is_l0_filesystem(self, tmp_path: Path) -> None:
        project = _make_project(tmp_path, {"a.sh": "#!/bin/bash"})
        assert scan_file("proj", project, "a.sh").layer == "L0_filesystem"
