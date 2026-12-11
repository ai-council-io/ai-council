"""Unit tests for file_discovery module (.gitignore support, ALWAYS_SKIP)."""

from __future__ import annotations

from pathlib import Path

from ai_council_shared.file_discovery import (
    ALWAYS_SKIP,
    SmellIgnoreSet,
    derive_directory_paths,
    detect_csharp_build_profile,
    detect_languages,
    detect_repo_dirs,
    is_ignored,
    load_smellignore_set,
    resolve_language_extensions,
    walk_all_files,
    walk_source_files,
)

# ---------------------------------------------------------------------------
# ALWAYS_SKIP constant
# ---------------------------------------------------------------------------


class TestAlwaysSkip:
    """Verify ALWAYS_SKIP contains expected directories."""

    def test_contains_git(self) -> None:
        assert ".git" in ALWAYS_SKIP

    def test_contains_claude(self) -> None:
        assert ".claude" in ALWAYS_SKIP

    def test_contains_svn(self) -> None:
        assert ".svn" in ALWAYS_SKIP

    def test_contains_hg(self) -> None:
        assert ".hg" in ALWAYS_SKIP

    def test_is_frozenset(self) -> None:
        assert isinstance(ALWAYS_SKIP, frozenset)


# ---------------------------------------------------------------------------
# walk_source_files — skipping .claude
# ---------------------------------------------------------------------------


class TestWalkSourceFiles:
    """walk_source_files skips ALWAYS_SKIP directories and respects .gitignore."""

    def test_skips_dot_claude_directory(self, tmp_path: Path) -> None:
        """Files inside .claude/ must NOT appear in results."""
        # Create a normal Python file
        src = tmp_path / "src"
        src.mkdir()
        (src / "main.py").write_text("print('hello')")

        # Create .claude directory with Python files
        claude_dir = tmp_path / ".claude"
        claude_dir.mkdir()
        (claude_dir / "hook.py").write_text("# hook")

        results = walk_source_files(tmp_path, ".py")
        result_names = [p.name for p in results]

        assert "main.py" in result_names
        assert "hook.py" not in result_names

    def test_skips_dot_git_directory(self, tmp_path: Path) -> None:
        (tmp_path / "app.py").write_text("x = 1")
        git_dir = tmp_path / ".git"
        git_dir.mkdir()
        (git_dir / "config.py").write_text("# git internal")

        results = walk_source_files(tmp_path, ".py")
        assert len(results) == 1
        assert results[0].name == "app.py"

    def test_collects_matching_suffix(self, tmp_path: Path) -> None:
        (tmp_path / "file.py").write_text("")
        (tmp_path / "file.ts").write_text("")
        (tmp_path / "file.txt").write_text("")

        results = walk_source_files(tmp_path, ".py")
        assert len(results) == 1
        assert results[0].name == "file.py"

    def test_respects_gitignore(self, tmp_path: Path) -> None:
        (tmp_path / ".gitignore").write_text("ignored.py\n")
        (tmp_path / "kept.py").write_text("")
        (tmp_path / "ignored.py").write_text("")

        results = walk_source_files(tmp_path, ".py")
        result_names = [p.name for p in results]
        assert "kept.py" in result_names
        assert "ignored.py" not in result_names

    def test_nested_directories(self, tmp_path: Path) -> None:
        pkg = tmp_path / "pkg" / "sub"
        pkg.mkdir(parents=True)
        (pkg / "module.py").write_text("")
        (tmp_path / "top.py").write_text("")

        results = walk_source_files(tmp_path, ".py")
        assert len(results) == 2

    def test_empty_directory(self, tmp_path: Path) -> None:
        results = walk_source_files(tmp_path, ".py")
        assert results == []

    def test_sorted_output(self, tmp_path: Path) -> None:
        (tmp_path / "b.py").write_text("")
        (tmp_path / "a.py").write_text("")
        (tmp_path / "c.py").write_text("")

        results = walk_source_files(tmp_path, ".py")
        names = [p.name for p in results]
        assert names == sorted(names)


# ---------------------------------------------------------------------------
# walk_all_files — skipping .claude
# ---------------------------------------------------------------------------


class TestWalkAllFiles:
    """walk_all_files skips ALWAYS_SKIP and respects .gitignore."""

    def test_skips_dot_claude(self, tmp_path: Path) -> None:
        (tmp_path / "readme.md").write_text("")
        claude_dir = tmp_path / ".claude"
        claude_dir.mkdir()
        (claude_dir / "settings.json").write_text("{}")

        results = walk_all_files(tmp_path)
        result_names = [p.name for p in results]

        assert "readme.md" in result_names
        assert "settings.json" not in result_names

    def test_collects_all_extensions(self, tmp_path: Path) -> None:
        (tmp_path / "file.py").write_text("")
        (tmp_path / "file.ts").write_text("")
        (tmp_path / "file.json").write_text("{}")

        results = walk_all_files(tmp_path)
        assert len(results) == 3

    def test_respects_gitignore(self, tmp_path: Path) -> None:
        (tmp_path / ".gitignore").write_text("*.log\n")
        (tmp_path / "app.py").write_text("")
        (tmp_path / "debug.log").write_text("")

        results = walk_all_files(tmp_path)
        result_names = [p.name for p in results]
        assert "app.py" in result_names
        assert "debug.log" not in result_names
        # .gitignore itself is collected
        assert ".gitignore" in result_names


# ---------------------------------------------------------------------------
# is_ignored — single-path counterpart of the walk's exclusion rules
# ---------------------------------------------------------------------------


class TestIsIgnored:
    """is_ignored answers, for ONE path, what the walk decides for the tree.

    The incremental path only ever sees a single edited file, so it cannot
    re-walk the tree to learn whether that file is part of the project. Both
    sides must agree or the graph drifts from the full-analysis truth.
    """

    def test_plain_file_not_ignored(self, tmp_path: Path) -> None:
        (tmp_path / "app.py").write_text("")
        assert is_ignored(tmp_path, "app.py") is False

    def test_gitignored_file(self, tmp_path: Path) -> None:
        (tmp_path / ".gitignore").write_text("*.log\n")
        (tmp_path / "debug.log").write_text("")
        assert is_ignored(tmp_path, "debug.log") is True

    def test_file_inside_ignored_directory(self, tmp_path: Path) -> None:
        (tmp_path / ".gitignore").write_text("build/\n")
        build = tmp_path / "build"
        build.mkdir()
        (build / "out.js").write_text("")
        assert is_ignored(tmp_path, "build/out.js") is True

    def test_always_skip_directory(self, tmp_path: Path) -> None:
        assert is_ignored(tmp_path, ".git/config") is True
        assert is_ignored(tmp_path, ".claude/settings.json") is True

    def test_nested_gitignore_is_base_relative(self, tmp_path: Path) -> None:
        """An anchored pattern anchors to its own .gitignore's directory."""
        pkg = tmp_path / "pkg"
        pkg.mkdir()
        (pkg / ".gitignore").write_text("/dist\n")
        dist = pkg / "dist"
        dist.mkdir()
        (dist / "bundle.js").write_text("")
        (tmp_path / "dist").mkdir()
        (tmp_path / "dist" / "root-bundle.js").write_text("")

        # Anchored to pkg/ — hides pkg/dist but NOT the root-level dist.
        assert is_ignored(tmp_path, "pkg/dist/bundle.js") is True
        assert is_ignored(tmp_path, "dist/root-bundle.js") is False

    def test_deleted_file_still_evaluated(self, tmp_path: Path) -> None:
        """A path that no longer exists on disk is still classifiable.

        Deletions arrive through the same incremental trigger, and the
        cleanup must know whether the vanished file was ever in the graph.
        """
        (tmp_path / ".gitignore").write_text("*.log\n")
        assert is_ignored(tmp_path, "gone.log") is True
        assert is_ignored(tmp_path, "gone.py") is False

    def test_agrees_with_walk_all_files(self, tmp_path: Path) -> None:
        """The invariant: is_ignored is the exact complement of the walk."""
        (tmp_path / ".gitignore").write_text("*.log\nbuild/\nsecret.env\n")
        (tmp_path / "app.py").write_text("")
        (tmp_path / "debug.log").write_text("")
        (tmp_path / "secret.env").write_text("")
        pkg = tmp_path / "pkg"
        pkg.mkdir()
        (pkg / "mod.ts").write_text("")
        (pkg / "notes.md").write_text("")
        build = tmp_path / "build"
        build.mkdir()
        (build / "out.js").write_text("")
        git = tmp_path / ".git"
        git.mkdir()
        (git / "config").write_text("")

        walked = {
            str(p.relative_to(tmp_path)) for p in walk_all_files(tmp_path)
        }
        all_on_disk = {
            str(p.relative_to(tmp_path))
            for p in tmp_path.rglob("*")
            if p.is_file()
        }

        for rel in all_on_disk:
            assert is_ignored(tmp_path, rel) is (rel not in walked), rel


# ---------------------------------------------------------------------------
# detect_languages
# ---------------------------------------------------------------------------


class TestDetectLanguages:
    """detect_languages identifies supported languages by file extension."""

    def test_detects_python(self, tmp_path: Path) -> None:
        (tmp_path / "main.py").write_text("")
        assert detect_languages(tmp_path) == ["python"]

    def test_detects_multiple_languages(self, tmp_path: Path) -> None:
        (tmp_path / "app.py").write_text("")
        (tmp_path / "index.ts").write_text("")
        assert detect_languages(tmp_path) == ["python", "typescript"]

    def test_ignores_unsupported_extensions(self, tmp_path: Path) -> None:
        (tmp_path / "data.csv").write_text("")
        (tmp_path / "readme.md").write_text("")
        assert detect_languages(tmp_path) == []

    def test_respects_gitignore(self, tmp_path: Path) -> None:
        (tmp_path / ".gitignore").write_text("*.py\n")
        (tmp_path / "app.py").write_text("")
        (tmp_path / "index.ts").write_text("")
        assert detect_languages(tmp_path) == ["typescript"]

    def test_skips_always_skip_dirs(self, tmp_path: Path) -> None:
        git_dir = tmp_path / ".git"
        git_dir.mkdir()
        (git_dir / "hooks.py").write_text("")
        assert detect_languages(tmp_path) == []

    def test_empty_directory(self, tmp_path: Path) -> None:
        assert detect_languages(tmp_path) == []

    def test_nested_files(self, tmp_path: Path) -> None:
        sub = tmp_path / "src" / "lib"
        sub.mkdir(parents=True)
        (sub / "utils.php").write_text("")
        assert detect_languages(tmp_path) == ["php"]

    def test_all_supported_languages(self, tmp_path: Path) -> None:
        (tmp_path / "app.py").write_text("")
        (tmp_path / "app.ts").write_text("")
        (tmp_path / "app.js").write_text("")
        (tmp_path / "app.php").write_text("")
        result = detect_languages(tmp_path)
        assert result == ["javascript", "php", "python", "typescript"]


class TestAmbiguousHeaderResolution:
    """`.h` is C++ when C++ sources exist, C when only C sources exist, and
    C++ by default for header-only repos (cpp grammar is a superset of C)."""

    def _owner(self, tmp_path: Path, files: list[str]) -> str | None:
        for name in files:
            p = tmp_path / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("")
        ext_map = resolve_language_extensions(tmp_path)
        owners = [lang for lang, exts in ext_map.items() if ".h" in exts]
        assert len(owners) <= 1
        return owners[0] if owners else None

    def test_c_source_present(self, tmp_path: Path) -> None:
        assert self._owner(tmp_path, ["a.c", "a.h"]) == "c"
        assert detect_languages(tmp_path) == ["c"]

    def test_cpp_source_present(self, tmp_path: Path) -> None:
        assert self._owner(tmp_path, ["a.cpp", "a.h"]) == "cpp"

    def test_both_present_prefers_cpp(self, tmp_path: Path) -> None:
        assert self._owner(tmp_path, ["a.c", "b.cpp", "a.h"]) == "cpp"

    def test_header_only_defaults_to_cpp(self, tmp_path: Path) -> None:
        # No .c/.cpp — header-only repo defaults to C++ (superset-safe).
        assert self._owner(tmp_path, ["only.h"]) == "cpp"
        assert detect_languages(tmp_path) == ["cpp"]


# ---------------------------------------------------------------------------
# detect_csharp_build_profile — Linux `dotnet` vs Windows `dotnet-fw`
# ---------------------------------------------------------------------------


class TestDetectCsharpBuildProfile:
    """Classify a C# tree as cross-platform (`core`) or Windows-only (`framework`)."""

    @staticmethod
    def _write(root: Path, rel: str, body: str) -> None:
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body)

    def test_empty_when_no_project_files(self, tmp_path: Path) -> None:
        self._write(tmp_path, "src/app.cs", "class A {}")  # source but no .csproj
        assert detect_csharp_build_profile(tmp_path) == ""

    def test_core_for_cross_platform_sdk_project(self, tmp_path: Path) -> None:
        self._write(
            tmp_path, "App/App.csproj",
            "<Project Sdk='Microsoft.NET.Sdk'><PropertyGroup>"
            "<TargetFramework>net8.0</TargetFramework></PropertyGroup></Project>")
        assert detect_csharp_build_profile(tmp_path) == "core"

    def test_framework_for_classic_non_sdk_project(self, tmp_path: Path) -> None:
        # Classic non-SDK .NET Framework uses <TargetFrameworkVersion>.
        self._write(
            tmp_path, "Legacy/Legacy.csproj",
            "<Project><PropertyGroup>"
            "<TargetFrameworkVersion>v4.8</TargetFrameworkVersion>"
            "</PropertyGroup></Project>")
        assert detect_csharp_build_profile(tmp_path) == "framework"

    def test_framework_for_net4x_tfm(self, tmp_path: Path) -> None:
        self._write(
            tmp_path, "A/A.csproj",
            "<Project Sdk='Microsoft.NET.Sdk'><PropertyGroup>"
            "<TargetFramework>net48</TargetFramework></PropertyGroup></Project>")
        assert detect_csharp_build_profile(tmp_path) == "framework"

    def test_framework_for_windows_tfm(self, tmp_path: Path) -> None:
        self._write(
            tmp_path, "Gui/Gui.csproj",
            "<Project Sdk='Microsoft.NET.Sdk'><PropertyGroup>"
            "<TargetFramework>net8.0-windows10.0.19041.0</TargetFramework>"
            "</PropertyGroup></Project>")
        assert detect_csharp_build_profile(tmp_path) == "framework"

    def test_framework_for_wpf_flag(self, tmp_path: Path) -> None:
        self._write(
            tmp_path, "Wpf/Wpf.csproj",
            "<Project Sdk='Microsoft.NET.Sdk'><PropertyGroup>"
            "<TargetFramework>net8.0</TargetFramework>"
            "<UseWPF>true</UseWPF></PropertyGroup></Project>")
        assert detect_csharp_build_profile(tmp_path) == "framework"

    def test_mixed_solution_promotes_to_framework(self, tmp_path: Path) -> None:
        # One cross-platform lib + one Windows app → the whole repo needs Windows.
        self._write(
            tmp_path, "Lib/Lib.csproj",
            "<Project Sdk='Microsoft.NET.Sdk'><PropertyGroup>"
            "<TargetFramework>net8.0</TargetFramework></PropertyGroup></Project>")
        self._write(
            tmp_path, "App/App.csproj",
            "<Project Sdk='Microsoft.NET.Sdk'><PropertyGroup>"
            "<TargetFramework>net8.0-windows</TargetFramework>"
            "<UseWindowsForms>true</UseWindowsForms></PropertyGroup></Project>")
        assert detect_csharp_build_profile(tmp_path) == "framework"

    def test_vbproj_counts_as_a_csharp_family_project(self, tmp_path: Path) -> None:
        self._write(
            tmp_path, "Vb/Vb.vbproj",
            "<Project Sdk='Microsoft.NET.Sdk'><PropertyGroup>"
            "<TargetFramework>net8.0</TargetFramework></PropertyGroup></Project>")
        assert detect_csharp_build_profile(tmp_path) == "core"


class TestMultiRepoRoot:
    """ADR-046 (M2.3): the walk root is a container of repo subdirs/symlinks."""

    def test_symlinked_repo_dir_is_walked(self, tmp_path: Path) -> None:
        live = tmp_path / "live" / "web"
        live.mkdir(parents=True)
        (live / "app.py").write_text("x = 1")
        root = tmp_path / "root"
        root.mkdir()
        (root / "web").symlink_to(live, target_is_directory=True)
        files = walk_source_files(root, ".py")
        assert [f.name for f in files] == ["app.py"]
        assert walk_all_files(root) != []

    def test_symlink_cycle_does_not_hang(self, tmp_path: Path) -> None:
        root = tmp_path / "root"
        (root / "repo").mkdir(parents=True)
        (root / "repo" / "a.py").write_text("x = 1")
        # Cycle: repo/loop -> root (which contains repo ...).
        (root / "repo" / "loop").symlink_to(root, target_is_directory=True)
        files = walk_source_files(root, ".py")
        assert [f.name for f in files] == ["a.py"]

    def test_two_symlinks_to_same_target_walked_once(self, tmp_path: Path) -> None:
        live = tmp_path / "live"
        live.mkdir()
        (live / "a.py").write_text("x = 1")
        root = tmp_path / "root"
        root.mkdir()
        (root / "one").symlink_to(live, target_is_directory=True)
        (root / "two").symlink_to(live, target_is_directory=True)
        files = walk_source_files(root, ".py")
        # Deduped by real path — the same tree must not be indexed twice.
        assert len(files) == 1

    def test_subrepo_gitignore_applies_inside_that_repo(self, tmp_path: Path) -> None:
        root = tmp_path / "root"
        repo_a = root / "repo_a"
        repo_b = root / "repo_b"
        (repo_a / "node_modules").mkdir(parents=True)
        repo_b.mkdir(parents=True)
        (repo_a / ".gitignore").write_text("node_modules/\n")
        (repo_a / "node_modules" / "dep.py").write_text("x = 1")
        (repo_a / "main.py").write_text("x = 1")
        (repo_b / "node_modules_keep.py").write_text("x = 1")
        files = {str(f.relative_to(root)) for f in walk_source_files(root, ".py")}
        assert files == {"repo_a/main.py", "repo_b/node_modules_keep.py"}

    def test_anchored_pattern_in_subrepo_gitignore_is_repo_relative(
        self, tmp_path: Path,
    ) -> None:
        # "/dist" anchored in repo_a/.gitignore must ignore repo_a/dist
        # (repo-relative anchor), NOT require a root-level dist.
        root = tmp_path / "root"
        dist = root / "repo_a" / "dist"
        dist.mkdir(parents=True)
        (root / "repo_a" / ".gitignore").write_text("/dist\n")
        (dist / "bundle.py").write_text("x = 1")
        (root / "repo_a" / "src.py").write_text("x = 1")
        files = {str(f.relative_to(root)) for f in walk_source_files(root, ".py")}
        assert files == {"repo_a/src.py"}

    def test_gitignore_in_symlinked_repo_applies(self, tmp_path: Path) -> None:
        live = tmp_path / "live"
        (live / "vendor").mkdir(parents=True)
        (live / ".gitignore").write_text("vendor/\n")
        (live / "vendor" / "lib.py").write_text("x = 1")
        (live / "app.py").write_text("x = 1")
        root = tmp_path / "root"
        root.mkdir()
        (root / "web").symlink_to(live, target_is_directory=True)
        files = {str(f.relative_to(root)) for f in walk_source_files(root, ".py")}
        assert files == {"web/app.py"}

    def test_detect_languages_through_symlink(self, tmp_path: Path) -> None:
        live = tmp_path / "live"
        live.mkdir()
        (live / "x.py").write_text("x = 1")
        root = tmp_path / "root"
        root.mkdir()
        (root / "repo").symlink_to(live, target_is_directory=True)
        assert detect_languages(root) == ["python"]


class TestSmellIgnoreSet:
    """Per-repo .smellignore aggregation (ADR-046)."""

    def test_root_and_subrepo_specs_combine(self, tmp_path: Path) -> None:
        root = tmp_path / "root"
        (root / "repo_a").mkdir(parents=True)
        (root / "repo_b").mkdir(parents=True)
        (root / ".smellignore").write_text("legacy/**\n")
        (root / "repo_a" / ".smellignore").write_text("/generated\n")
        ignore = load_smellignore_set(root)
        assert ignore is not None
        # Root-level pattern matches root-relative path.
        assert ignore.match_file("legacy/old.py")
        # Repo-level anchored pattern matches repo-relative part.
        assert ignore.match_file("repo_a/generated/gen.py")
        # Same path in another repo is NOT suppressed.
        assert not ignore.match_file("repo_b/generated/gen.py")

    def test_none_when_no_files(self, tmp_path: Path) -> None:
        root = tmp_path / "root"
        (root / "repo").mkdir(parents=True)
        assert load_smellignore_set(root) is None

    def test_symlinked_repo_smellignore_loaded(self, tmp_path: Path) -> None:
        live = tmp_path / "live"
        live.mkdir()
        (live / ".smellignore").write_text("skip.py\n")
        root = tmp_path / "root"
        root.mkdir()
        (root / "web").symlink_to(live, target_is_directory=True)
        ignore = load_smellignore_set(root)
        assert ignore is not None
        assert ignore.match_file("web/skip.py")
        assert not ignore.match_file("web/keep.py")


class TestSettingsSmellExclusions:
    """Patterns from the project settings, applied alongside the files."""

    def test_none_when_neither_file_nor_patterns(self, tmp_path: Path) -> None:
        root = tmp_path / "root"
        root.mkdir()
        assert load_smellignore_set(root, ()) is None

    def test_patterns_apply_without_any_file(self, tmp_path: Path) -> None:
        root = tmp_path / "root"
        root.mkdir()
        ignore = load_smellignore_set(root, ["vendor"])
        assert ignore is not None
        assert ignore.match_file("vendor/lib.py")
        assert not ignore.match_file("src/lib.py")

    def test_patterns_union_with_the_files(self, tmp_path: Path) -> None:
        root = tmp_path / "root"
        root.mkdir()
        (root / ".smellignore").write_text("legacy/**\n")
        ignore = load_smellignore_set(root, ["vendor"])
        assert ignore is not None
        assert ignore.match_file("legacy/old.py")
        assert ignore.match_file("vendor/lib.py")

    def test_anchored_pattern_also_resolves_per_repo(self, tmp_path: Path) -> None:
        # ADR-046: graph paths are "<repo>/<rel>", but the operator types the
        # pattern repo-relative ("tests/reference"). Anchored against the
        # container root alone it would match nothing at all.
        root = tmp_path / "root"
        for repo in ("repo_a", "repo_b"):
            (root / repo / ".git").mkdir(parents=True)
        ignore = load_smellignore_set(root, ["tests/reference"])
        assert ignore is not None
        assert ignore.match_file("repo_a/tests/reference/fixture.py")
        assert ignore.match_file("repo_b/tests/reference/fixture.py")
        assert not ignore.match_file("repo_a/tests/unit/test_x.py")

    def test_non_repo_subdirectory_is_not_a_base(self, tmp_path: Path) -> None:
        # Only top-level REPOSITORIES are scan bases; a plain subdirectory of a
        # single-repo project must not silently re-anchor the pattern.
        root = tmp_path / "root"
        (root / "src").mkdir(parents=True)
        ignore = load_smellignore_set(root, ["/vendor"])
        assert ignore is not None
        assert ignore.match_file("vendor/lib.py")
        assert not ignore.match_file("src/vendor/lib.py")


class TestSmellIgnoreSetFromPatterns:
    """The file-free constructor used where there is no tree to walk."""

    def test_none_when_no_usable_patterns(self) -> None:
        assert SmellIgnoreSet.from_patterns([]) is None
        assert SmellIgnoreSet.from_patterns(["  ", "!keep"]) is None

    def test_default_base_is_the_root(self) -> None:
        ignore = SmellIgnoreSet.from_patterns(["vendor"])
        assert ignore is not None
        assert ignore.match_file("vendor/lib.py")

    def test_extra_bases_resolve_the_pattern_per_unit(self) -> None:
        ignore = SmellIgnoreSet.from_patterns(["tests/reference"], bases=["web"])
        assert ignore is not None
        assert ignore.match_file("web/tests/reference/f.py")
        assert ignore.match_file("tests/reference/f.py")
        assert not ignore.match_file("api/tests/reference/f.py")

    def test_blank_base_is_not_duplicated(self) -> None:
        ignore = SmellIgnoreSet.from_patterns(["vendor"], bases=["", ""])
        assert ignore is not None
        assert ignore.match_file("vendor/lib.py")


# ---------------------------------------------------------------------------
# detect_repo_dirs / derive_directory_paths (ADR-046)
# ---------------------------------------------------------------------------


class TestDetectRepoDirs:
    def test_only_top_level_git_dirs(self, tmp_path: Path) -> None:
        (tmp_path / "repo_a" / ".git").mkdir(parents=True)
        (tmp_path / "repo_b" / ".git").mkdir(parents=True)
        # Nested/vendored repo does not qualify.
        (tmp_path / "repo_a" / "vendor" / "nested" / ".git").mkdir(parents=True)
        # A plain directory does not qualify.
        (tmp_path / "docs").mkdir()
        assert detect_repo_dirs(tmp_path) == {"repo_a", "repo_b"}

    def test_symlinked_repo_detected(self, tmp_path: Path) -> None:
        live = tmp_path / "live"
        (live / ".git").mkdir(parents=True)
        root = tmp_path / "root"
        root.mkdir()
        (root / "web").symlink_to(live, target_is_directory=True)
        assert detect_repo_dirs(root) == {"web"}

    def test_missing_root_is_empty(self, tmp_path: Path) -> None:
        assert detect_repo_dirs(tmp_path / "nope") == set()


class TestDeriveDirectoryPaths:
    """The set must match exactly what the L1 filesystem scan creates."""

    def test_root_always_present(self) -> None:
        assert derive_directory_paths([]) == {"."}

    def test_all_ancestors_of_each_file(self) -> None:
        result = derive_directory_paths(["a/b/c/main.py", "a/other.py"])
        assert result == {".", "a", "a/b", "a/b/c"}

    def test_top_level_file_adds_no_directory(self) -> None:
        assert derive_directory_paths(["README.md"]) == {"."}

    def test_empty_repo_dir_included(self) -> None:
        """A just-cloned repo has no files but still gets a Directory node."""
        result = derive_directory_paths(["live/src/x.py"], {"live", "fresh"})
        assert result == {".", "live", "live/src", "fresh"}


class TestIsIgnoredSymlinks:
    """The walk collects with ``is_file(follow_symlinks=False)``.

    A symlink pointing at a file is therefore never inventoried by a full scan.
    If the single-path helper disagreed, the incremental path would create a
    :File node that the next orphan purge deletes — the two sides must agree.
    """

    def test_symlinked_file_is_ignored(self, tmp_path: Path) -> None:
        (tmp_path / "real.py").write_text("x = 1")
        (tmp_path / "link.py").symlink_to(tmp_path / "real.py")

        assert is_ignored(tmp_path, "link.py") is True
        assert is_ignored(tmp_path, "real.py") is False

    def test_agrees_with_walk_on_a_symlinked_file(self, tmp_path: Path) -> None:
        (tmp_path / "real.py").write_text("x = 1")
        (tmp_path / "link.py").symlink_to(tmp_path / "real.py")

        walked = {str(p.relative_to(tmp_path)) for p in walk_all_files(tmp_path)}

        assert "link.py" not in walked
        assert is_ignored(tmp_path, "link.py") is (("link.py") not in walked)

    def test_symlinked_directory_is_followed(self, tmp_path: Path) -> None:
        """ADR-046 materialises local repos as directory symlinks — keep those."""
        repo = tmp_path / "real_repo"
        repo.mkdir()
        (repo / "mod.py").write_text("x = 1")
        (tmp_path / "linked_repo").symlink_to(repo)

        assert is_ignored(tmp_path, "linked_repo/mod.py") is False
