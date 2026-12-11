"""Unit tests for L1 Java Structure Plugin."""

from __future__ import annotations

from pathlib import Path

import pytest
from ai_council_plugins.context import AnalysisContext, AnalysisResult, Language
from ai_council_plugins.l1_structure.java import JavaStructurePlugin


@pytest.fixture
def plugin() -> JavaStructurePlugin:
    return JavaStructurePlugin()


def _make_project(tmp_path: Path, files: dict[str, str]) -> tuple[Path, list[Path]]:
    paths = []
    for rel, content in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content)
        paths.append(p)
    return tmp_path, sorted(paths)


def _run_l1(
    plugin: JavaStructurePlugin,
    tmp_path: Path,
    files: dict[str, str],
    project_id: str = "proj1",
) -> AnalysisResult:
    project_path, file_list = _make_project(tmp_path, files)
    ctx = AnalysisContext(project_id, project_path, Language.JAVA, file_list)
    result = plugin.analyze_structure(context=ctx)
    assert result is not None
    return result


class TestPackageDetection:
    def test_detects_package(self, plugin: JavaStructurePlugin, tmp_path: Path) -> None:
        result = _run_l1(plugin, tmp_path, {
            "src/Service.java": "package app;\npublic class Service {}",
        })
        pkg_nodes = [n for n in result.nodes if n.label == "JavaPackage"]
        assert [n.properties["name"] for n in pkg_nodes] == ["app"]

    def test_package_ancestors(self, plugin: JavaStructurePlugin, tmp_path: Path) -> None:
        result = _run_l1(plugin, tmp_path, {
            "src/Service.java": "package app.domain.model;\npublic class Service {}",
        })
        pkg_names = {n.properties["name"] for n in result.nodes if n.label == "JavaPackage"}
        assert pkg_names == {"app", "app.domain", "app.domain.model"}

    def test_package_hierarchy(self, plugin: JavaStructurePlugin, tmp_path: Path) -> None:
        result = _run_l1(plugin, tmp_path, {
            "src/User.java": "package app.domain.model;\npublic class User {}",
        })
        contains = [
            e for e in result.edges
            if e.edge_type == "CONTAINS"
            and "java_package" in e.source_fqn
            and "java_package" in e.target_fqn
        ]
        assert len(contains) == 2


class TestJavaFileDetection:
    def test_creates_java_file_node(self, plugin: JavaStructurePlugin, tmp_path: Path) -> None:
        result = _run_l1(plugin, tmp_path, {
            "src/Service.java": "package app;\npublic class Service {}",
        })
        java_files = [n for n in result.nodes if n.label == "JavaFile"]
        assert len(java_files) == 1
        assert java_files[0].properties["name"] == "Service"
        assert java_files[0].properties["qualified_name"] == "app.Service"

    def test_fqn_format(self, plugin: JavaStructurePlugin, tmp_path: Path) -> None:
        result = _run_l1(plugin, tmp_path, {
            "src/domain/User.java": "package app.domain;\npublic class User {}",
        })
        pkg = [n for n in result.nodes if n.label == "JavaPackage" and n.properties["name"] == "app.domain"]
        jf = [n for n in result.nodes if n.label == "JavaFile"]
        assert pkg[0].fqn == "proj1::java_package/app.domain"
        assert jf[0].fqn == "proj1::java_file/src/domain/User.java"
        assert jf[0].properties["qualified_name"] == "app.domain.User"

    def test_same_named_files_distinct(self, plugin: JavaStructurePlugin, tmp_path: Path) -> None:
        result = _run_l1(plugin, tmp_path, {
            "a/Config.java": "package app;\npublic class ConfigA {}",
            "b/Config.java": "package app;\npublic class ConfigB {}",
        })
        fqns = {n.fqn for n in result.nodes if n.label == "JavaFile"}
        assert fqns == {"proj1::java_file/a/Config.java", "proj1::java_file/b/Config.java"}


class TestEdgesAndMetadata:
    def test_package_contains_file(self, plugin: JavaStructurePlugin, tmp_path: Path) -> None:
        result = _run_l1(plugin, tmp_path, {
            "src/Service.java": "package app;\npublic class Service {}",
        })
        contains = [
            e for e in result.edges
            if e.edge_type == "CONTAINS"
            and "java_package" in e.source_fqn
            and "java_file" in e.target_fqn
        ]
        assert len(contains) == 1

    def test_java_file_mapped_to_file(self, plugin: JavaStructurePlugin, tmp_path: Path) -> None:
        result = _run_l1(plugin, tmp_path, {
            "src/Service.java": "package app;\npublic class Service {}",
        })
        mapped = [e for e in result.edges if e.edge_type == "MAPPED_TO" and "java_file" in e.source_fqn]
        assert len(mapped) == 1
        assert mapped[0].properties["rule"] == "single_file"

    def test_package_mapped_to_dir(self, plugin: JavaStructurePlugin, tmp_path: Path) -> None:
        result = _run_l1(plugin, tmp_path, {
            "src/Service.java": "package app;\npublic class Service {}",
        })
        mapped = [e for e in result.edges if e.edge_type == "MAPPED_TO" and "java_package" in e.source_fqn]
        assert len(mapped) == 1
        assert mapped[0].properties["rule"] == "java_package_convention"

    def test_metadata_has_fqn_maps(self, plugin: JavaStructurePlugin, tmp_path: Path) -> None:
        result = _run_l1(plugin, tmp_path, {
            "src/Service.java": "package app;\npublic class Service {}",
        })
        assert "package_fqns" in result.metadata
        assert "file_fqns" in result.metadata

    def test_file_node_language(self, plugin: JavaStructurePlugin, tmp_path: Path) -> None:
        result = _run_l1(plugin, tmp_path, {
            "src/Service.java": "package app;\npublic class Service {}",
        })
        files = [n for n in result.nodes if n.label == "File"]
        assert files[0].properties["language"] == "java"
        assert files[0].properties["extension"] == ".java"


class TestSkipsNonJava:
    def test_skips_python(self, plugin: JavaStructurePlugin, tmp_path: Path) -> None:
        ctx = AnalysisContext("proj1", tmp_path, Language.PYTHON, [])
        assert plugin.analyze_structure(context=ctx) is None
