"""Unit tests for L1 Python Structure Plugin."""

from __future__ import annotations

from pathlib import Path

import pytest
from ai_council_plugins.context import AnalysisContext, Language
from ai_council_plugins.l1_structure.python import PythonStructurePlugin


@pytest.fixture
def plugin() -> PythonStructurePlugin:
    return PythonStructurePlugin()


def _make_project(tmp_path: Path, files: dict[str, str]) -> tuple[Path, list[Path]]:
    """Create a project structure and return (project_path, file_list)."""
    paths = []
    for rel, content in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content)
        paths.append(p)
    return tmp_path, sorted(paths)


class TestPythonPackageDetection:
    def test_detects_package_with_init(self, plugin: PythonStructurePlugin, tmp_path: Path) -> None:
        project_path, files = _make_project(tmp_path, {
            "src/myapp/__init__.py": "",
            "src/myapp/main.py": "print('hello')",
        })
        ctx = AnalysisContext("proj1", project_path, Language.PYTHON, files)
        result = plugin.analyze_structure(context=ctx)
        assert result is not None

        assert result is not None
        pkg_nodes = [n for n in result.nodes if n.label == "PythonPackage"]
        pkg_names = {n.properties["name"] for n in pkg_nodes}
        assert "src.myapp" in pkg_names

    def test_has_init_property(self, plugin: PythonStructurePlugin, tmp_path: Path) -> None:
        project_path, files = _make_project(tmp_path, {
            "pkg/__init__.py": "",
            "pkg/mod.py": "x = 1",
        })
        ctx = AnalysisContext("proj1", project_path, Language.PYTHON, files)
        result = plugin.analyze_structure(context=ctx)
        assert result is not None

        pkg_nodes = [n for n in result.nodes if n.label == "PythonPackage"]
        assert len(pkg_nodes) == 1
        assert pkg_nodes[0].properties["has_init"] is True
        assert pkg_nodes[0].properties["is_namespace_pkg"] is False

    def test_namespace_package_detection(self, plugin: PythonStructurePlugin, tmp_path: Path) -> None:
        """Directory with .py files but no __init__.py → namespace package."""
        project_path, files = _make_project(tmp_path, {
            "ns_pkg/module_a.py": "x = 1",
            "ns_pkg/module_b.py": "y = 2",
        })
        ctx = AnalysisContext("proj1", project_path, Language.PYTHON, files)
        result = plugin.analyze_structure(context=ctx)
        assert result is not None

        pkg_nodes = [n for n in result.nodes if n.label == "PythonPackage"]
        assert len(pkg_nodes) == 1
        assert pkg_nodes[0].properties["is_namespace_pkg"] is True
        assert pkg_nodes[0].properties["has_init"] is False


class TestPythonModuleDetection:
    def test_creates_module_for_each_py_file(self, plugin: PythonStructurePlugin, tmp_path: Path) -> None:
        project_path, files = _make_project(tmp_path, {
            "src/myapp/__init__.py": "",
            "src/myapp/models.py": "class User: pass",
            "src/myapp/service.py": "class Service: pass",
        })
        ctx = AnalysisContext("proj1", project_path, Language.PYTHON, files)
        result = plugin.analyze_structure(context=ctx)
        assert result is not None

        mod_nodes = [n for n in result.nodes if n.label == "PythonModule"]
        mod_names = {n.properties["name"] for n in mod_nodes}
        assert mod_names == {"src.myapp.models", "src.myapp.service"}

    def test_no_module_for_init(self, plugin: PythonStructurePlugin, tmp_path: Path) -> None:
        project_path, files = _make_project(tmp_path, {
            "pkg/__init__.py": "# init",
        })
        ctx = AnalysisContext("proj1", project_path, Language.PYTHON, files)
        result = plugin.analyze_structure(context=ctx)
        assert result is not None

        mod_nodes = [n for n in result.nodes if n.label == "PythonModule"]
        assert len(mod_nodes) == 0


class TestFQNFormat:
    def test_module_fqn_format(self, plugin: PythonStructurePlugin, tmp_path: Path) -> None:
        project_path, files = _make_project(tmp_path, {
            "src/app/__init__.py": "",
            "src/app/core.py": "x = 1",
        })
        ctx = AnalysisContext("myproj", project_path, Language.PYTHON, files)
        result = plugin.analyze_structure(context=ctx)
        assert result is not None

        mod_nodes = [n for n in result.nodes if n.label == "PythonModule"]
        assert len(mod_nodes) == 1
        assert mod_nodes[0].fqn == "myproj::python_module/src.app.core"

    def test_package_fqn_format(self, plugin: PythonStructurePlugin, tmp_path: Path) -> None:
        project_path, files = _make_project(tmp_path, {
            "src/app/__init__.py": "",
        })
        ctx = AnalysisContext("myproj", project_path, Language.PYTHON, files)
        result = plugin.analyze_structure(context=ctx)
        assert result is not None

        pkg_nodes = [n for n in result.nodes if n.label == "PythonPackage"]
        assert any(n.fqn == "myproj::python_package/src.app" for n in pkg_nodes)

    def test_file_fqn_format(self, plugin: PythonStructurePlugin, tmp_path: Path) -> None:
        project_path, files = _make_project(tmp_path, {
            "main.py": "print(1)",
        })
        ctx = AnalysisContext("myproj", project_path, Language.PYTHON, files)
        result = plugin.analyze_structure(context=ctx)
        assert result is not None

        file_nodes = [n for n in result.nodes if n.label == "File"]
        assert len(file_nodes) == 1
        assert file_nodes[0].fqn == "myproj::file/main.py"


class TestMappedToEdges:
    def test_module_mapped_to_file(self, plugin: PythonStructurePlugin, tmp_path: Path) -> None:
        project_path, files = _make_project(tmp_path, {
            "pkg/__init__.py": "",
            "pkg/mod.py": "x = 1",
        })
        ctx = AnalysisContext("proj1", project_path, Language.PYTHON, files)
        result = plugin.analyze_structure(context=ctx)
        assert result is not None

        mapped = [e for e in result.edges if e.edge_type == "MAPPED_TO"]
        mod_to_file = [e for e in mapped if "python_module" in e.source_fqn]
        assert len(mod_to_file) == 1
        assert mod_to_file[0].source_fqn == "proj1::python_module/pkg.mod"
        assert mod_to_file[0].target_fqn == "proj1::file/pkg/mod.py"

    def test_package_mapped_to_directory(self, plugin: PythonStructurePlugin, tmp_path: Path) -> None:
        project_path, files = _make_project(tmp_path, {
            "pkg/__init__.py": "",
        })
        ctx = AnalysisContext("proj1", project_path, Language.PYTHON, files)
        result = plugin.analyze_structure(context=ctx)
        assert result is not None

        mapped = [e for e in result.edges if e.edge_type == "MAPPED_TO"]
        pkg_to_dir = [e for e in mapped if "python_package" in e.source_fqn]
        assert len(pkg_to_dir) == 1
        assert pkg_to_dir[0].target_fqn == "proj1::directory/pkg"


class TestContainsHierarchy:
    def test_package_contains_subpackage(self, plugin: PythonStructurePlugin, tmp_path: Path) -> None:
        project_path, files = _make_project(tmp_path, {
            "src/app/__init__.py": "",
            "src/app/sub/__init__.py": "",
        })
        ctx = AnalysisContext("proj1", project_path, Language.PYTHON, files)
        result = plugin.analyze_structure(context=ctx)
        assert result is not None

        contains = [e for e in result.edges if e.edge_type == "CONTAINS"]
        pkg_contains = [
            e for e in contains
            if "python_package" in e.source_fqn and "python_package" in e.target_fqn
        ]
        assert len(pkg_contains) == 1
        assert pkg_contains[0].source_fqn == "proj1::python_package/src.app"
        assert pkg_contains[0].target_fqn == "proj1::python_package/src.app.sub"

    def test_package_contains_module(self, plugin: PythonStructurePlugin, tmp_path: Path) -> None:
        project_path, files = _make_project(tmp_path, {
            "pkg/__init__.py": "",
            "pkg/mod.py": "x = 1",
        })
        ctx = AnalysisContext("proj1", project_path, Language.PYTHON, files)
        result = plugin.analyze_structure(context=ctx)
        assert result is not None

        contains = [e for e in result.edges if e.edge_type == "CONTAINS"]
        pkg_to_mod = [
            e for e in contains
            if "python_package" in e.source_fqn and "python_module" in e.target_fqn
        ]
        assert len(pkg_to_mod) == 1
        assert pkg_to_mod[0].source_fqn == "proj1::python_package/pkg"
        assert pkg_to_mod[0].target_fqn == "proj1::python_module/pkg.mod"


class TestFileProperties:
    def test_loc_property(self, plugin: PythonStructurePlugin, tmp_path: Path) -> None:
        project_path, files = _make_project(tmp_path, {
            "main.py": "line1\nline2\nline3\n",
        })
        ctx = AnalysisContext("proj1", project_path, Language.PYTHON, files)
        result = plugin.analyze_structure(context=ctx)
        assert result is not None

        file_nodes = [n for n in result.nodes if n.label == "File"]
        assert file_nodes[0].properties["loc"] == 3

    def test_extension_property(self, plugin: PythonStructurePlugin, tmp_path: Path) -> None:
        project_path, files = _make_project(tmp_path, {
            "main.py": "x = 1",
        })
        ctx = AnalysisContext("proj1", project_path, Language.PYTHON, files)
        result = plugin.analyze_structure(context=ctx)
        assert result is not None

        file_nodes = [n for n in result.nodes if n.label == "File"]
        assert file_nodes[0].properties["extension"] == ".py"


class TestDirectoryDeduplication:
    def test_no_duplicate_directories(self, plugin: PythonStructurePlugin, tmp_path: Path) -> None:
        project_path, files = _make_project(tmp_path, {
            "src/app/__init__.py": "",
            "src/app/a.py": "x = 1",
            "src/app/b.py": "y = 2",
        })
        ctx = AnalysisContext("proj1", project_path, Language.PYTHON, files)
        result = plugin.analyze_structure(context=ctx)
        assert result is not None

        dir_nodes = [n for n in result.nodes if n.label == "Directory"]
        dir_fqns = [n.fqn for n in dir_nodes]
        assert len(dir_fqns) == len(set(dir_fqns)), f"Duplicate directories found: {dir_fqns}"


class TestDirectoryContainsDirectory:
    def test_parent_dir_contains_child_dir(self, plugin: PythonStructurePlugin, tmp_path: Path) -> None:
        project_path, files = _make_project(tmp_path, {
            "src/app/__init__.py": "",
            "src/app/sub/__init__.py": "",
            "src/app/sub/mod.py": "x = 1",
        })
        ctx = AnalysisContext("proj1", project_path, Language.PYTHON, files)
        result = plugin.analyze_structure(context=ctx)
        assert result is not None

        dir_contains = [
            e for e in result.edges
            if e.edge_type == "CONTAINS"
            and "::directory/" in e.source_fqn
            and "::directory/" in e.target_fqn
        ]
        # src→src/app, src/app→src/app/sub = 2 edges
        assert len(dir_contains) >= 2
        pairs = {(e.source_fqn, e.target_fqn) for e in dir_contains}
        assert ("proj1::directory/src/app", "proj1::directory/src/app/sub") in pairs

    def test_flat_dirs_no_contains(self, plugin: PythonStructurePlugin, tmp_path: Path) -> None:
        """Sibling directories at root do not contain each other."""
        project_path, files = _make_project(tmp_path, {
            "a/mod.py": "x = 1",
            "b/mod.py": "y = 2",
        })
        ctx = AnalysisContext("proj1", project_path, Language.PYTHON, files)
        result = plugin.analyze_structure(context=ctx)
        assert result is not None

        dir_contains = [
            e for e in result.edges
            if e.edge_type == "CONTAINS"
            and "::directory/" in e.source_fqn
            and "::directory/" in e.target_fqn
        ]
        # a and b are siblings — no dir→dir CONTAINS between them
        for e in dir_contains:
            assert not (
                e.source_fqn.endswith("/a") and e.target_fqn.endswith("/b")
                or e.source_fqn.endswith("/b") and e.target_fqn.endswith("/a")
            )


class TestSkipsNonPython:
    def test_skips_non_python_language(self, plugin: PythonStructurePlugin, tmp_path: Path) -> None:
        project_path, files = _make_project(tmp_path, {"main.py": "x = 1"})
        ctx = AnalysisContext("proj1", project_path, Language.TYPESCRIPT, files)
        result = plugin.analyze_structure(context=ctx)
        assert result is None


class TestMetadata:
    def test_metadata_contains_fqn_maps(self, plugin: PythonStructurePlugin, tmp_path: Path) -> None:
        project_path, files = _make_project(tmp_path, {
            "pkg/__init__.py": "",
            "pkg/mod.py": "x = 1",
        })
        ctx = AnalysisContext("proj1", project_path, Language.PYTHON, files)
        result = plugin.analyze_structure(context=ctx)
        assert result is not None

        assert "module_fqns" in result.metadata
        assert "package_fqns" in result.metadata
        assert "pkg.mod" in result.metadata["module_fqns"]
        assert "pkg" in result.metadata["package_fqns"]
