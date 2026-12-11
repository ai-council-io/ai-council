"""Unit tests for L1 C++ Structure Plugin."""

from __future__ import annotations

from pathlib import Path

import pytest
from ai_council_plugins.context import AnalysisContext, AnalysisResult, Language
from ai_council_plugins.l1_structure.cpp import CppStructurePlugin


@pytest.fixture
def plugin() -> CppStructurePlugin:
    return CppStructurePlugin()


def _make_project(tmp_path: Path, files: dict[str, str]) -> tuple[Path, list[Path]]:
    paths = []
    for rel, content in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content)
        paths.append(p)
    return tmp_path, sorted(paths)


def _run_l1(plugin: CppStructurePlugin, tmp_path: Path, files: dict[str, str]) -> AnalysisResult:
    project_path, file_list = _make_project(tmp_path, files)
    ctx = AnalysisContext("proj1", project_path, Language.CPP, file_list)
    result = plugin.analyze_structure(context=ctx)
    assert result is not None
    return result


class TestNamespaces:
    def test_nested_namespaces(self, plugin: CppStructurePlugin, tmp_path: Path) -> None:
        result = _run_l1(plugin, tmp_path, {
            "src/a.cpp": "namespace App { namespace Domain { class A {}; } }",
        })
        ns = {n.properties["name"] for n in result.nodes if n.label == "CppNamespace"}
        assert ns == {"App", "App.Domain"}

    def test_a_cpp17_nested_namespace_opens_each_level(self, plugin: CppStructurePlugin, tmp_path: Path) -> None:
        """`namespace A::B { }` — found 2026-09-24 to be read as a namespace without a name."""
        result = _run_l1(plugin, tmp_path, {"src/a.cpp": "namespace App::Domain { class A {}; }"})

        ns = {n.properties["name"] for n in result.nodes if n.label == "CppNamespace"}
        assert ns == {"App", "App.Domain"}
        assert result.metadata["file_namespaces"]["src/a.cpp"] == ["App.Domain"]

    def test_namespace_hierarchy(self, plugin: CppStructurePlugin, tmp_path: Path) -> None:
        result = _run_l1(plugin, tmp_path, {
            "src/a.cpp": "namespace App { namespace Domain { class A {}; } }",
        })
        contains = [
            e for e in result.edges
            if e.edge_type == "CONTAINS"
            and "cpp_namespace" in e.source_fqn and "cpp_namespace" in e.target_fqn
        ]
        assert len(contains) == 1


class TestCppFile:
    def test_cppfile_per_file_path_keyed(self, plugin: CppStructurePlugin, tmp_path: Path) -> None:
        # foo.cpp and foo.h share a stem — must produce distinct CppFile nodes.
        result = _run_l1(plugin, tmp_path, {
            "src/foo.cpp": "namespace App { void f(){} }",
            "src/foo.h": "namespace App { void f(); }",
        })
        cpp_files = [n for n in result.nodes if n.label == "CppFile"]
        fqns = {n.fqn for n in cpp_files}
        assert fqns == {"proj1::cpp_file/src/foo.cpp", "proj1::cpp_file/src/foo.h"}

    def test_mapped_to_file(self, plugin: CppStructurePlugin, tmp_path: Path) -> None:
        result = _run_l1(plugin, tmp_path, {"src/a.cpp": "int x;"})
        mapped = [e for e in result.edges if e.edge_type == "MAPPED_TO" and "cpp_file" in e.source_fqn]
        assert len(mapped) == 1
        assert mapped[0].properties["rule"] == "single_file"


class TestMetadata:
    def test_metadata_maps(self, plugin: CppStructurePlugin, tmp_path: Path) -> None:
        result = _run_l1(plugin, tmp_path, {"src/a.cpp": "namespace App { class A{}; }"})
        assert "namespace_fqns" in result.metadata
        assert "file_fqns" in result.metadata
        assert "file_namespaces" in result.metadata
        assert result.metadata["file_namespaces"]["src/a.cpp"] == ["App"]


class TestSkips:
    def test_skips_python(self, plugin: CppStructurePlugin, tmp_path: Path) -> None:
        ctx = AnalysisContext("proj1", tmp_path, Language.PYTHON, [])
        assert plugin.analyze_structure(context=ctx) is None
