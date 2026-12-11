"""Unit tests for L1 Kotlin Structure Plugin."""

from __future__ import annotations

from pathlib import Path

import pytest
from ai_council_plugins.context import AnalysisContext, AnalysisResult, Language
from ai_council_plugins.l1_structure.kotlin import KotlinStructurePlugin


@pytest.fixture
def plugin() -> KotlinStructurePlugin:
    return KotlinStructurePlugin()


def _make_project(tmp_path: Path, files: dict[str, str]) -> tuple[Path, list[Path]]:
    paths = []
    for rel, content in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content)
        paths.append(p)
    return tmp_path, sorted(paths)


def _run_l1(
    plugin: KotlinStructurePlugin,
    tmp_path: Path,
    files: dict[str, str],
    project_id: str = "proj1",
) -> AnalysisResult:
    project_path, file_list = _make_project(tmp_path, files)
    ctx = AnalysisContext(project_id, project_path, Language.KOTLIN, file_list)
    result = plugin.analyze_structure(context=ctx)
    assert result is not None
    return result


class TestPackageDetection:
    def test_detects_package(self, plugin: KotlinStructurePlugin, tmp_path: Path) -> None:
        result = _run_l1(plugin, tmp_path, {
            "src/Service.kt": "package app\nclass Service",
        })
        pkg_nodes = [n for n in result.nodes if n.label == "KotlinPackage"]
        assert [n.properties["name"] for n in pkg_nodes] == ["app"]

    def test_package_ancestors(self, plugin: KotlinStructurePlugin, tmp_path: Path) -> None:
        result = _run_l1(plugin, tmp_path, {
            "src/Service.kt": "package app.domain.model\nclass Service",
        })
        pkg_names = {n.properties["name"] for n in result.nodes if n.label == "KotlinPackage"}
        assert pkg_names == {"app", "app.domain", "app.domain.model"}


class TestKotlinFileDetection:
    def test_creates_kotlin_file_node(self, plugin: KotlinStructurePlugin, tmp_path: Path) -> None:
        result = _run_l1(plugin, tmp_path, {
            "src/Service.kt": "package app\nclass Service",
        })
        kt_files = [n for n in result.nodes if n.label == "KotlinFile"]
        assert len(kt_files) == 1
        assert kt_files[0].properties["name"] == "Service"
        assert kt_files[0].properties["qualified_name"] == "app.Service"

    def test_fqn_format(self, plugin: KotlinStructurePlugin, tmp_path: Path) -> None:
        result = _run_l1(plugin, tmp_path, {
            "src/domain/User.kt": "package app.domain\nclass User",
        })
        pkg = [n for n in result.nodes if n.label == "KotlinPackage" and n.properties["name"] == "app.domain"]
        kf = [n for n in result.nodes if n.label == "KotlinFile"]
        assert pkg[0].fqn == "proj1::kotlin_package/app.domain"
        assert kf[0].fqn == "proj1::kotlin_file/src/domain/User.kt"


class TestEdgesAndMetadata:
    def test_package_contains_file(self, plugin: KotlinStructurePlugin, tmp_path: Path) -> None:
        result = _run_l1(plugin, tmp_path, {
            "src/Service.kt": "package app\nclass Service",
        })
        contains = [
            e for e in result.edges
            if e.edge_type == "CONTAINS"
            and "kotlin_package" in e.source_fqn
            and "kotlin_file" in e.target_fqn
        ]
        assert len(contains) == 1

    def test_file_node_language(self, plugin: KotlinStructurePlugin, tmp_path: Path) -> None:
        result = _run_l1(plugin, tmp_path, {
            "src/Service.kt": "package app\nclass Service",
        })
        files = [n for n in result.nodes if n.label == "File"]
        assert files[0].properties["language"] == "kotlin"
        assert files[0].properties["extension"] == ".kt"

    def test_metadata_has_fqn_maps(self, plugin: KotlinStructurePlugin, tmp_path: Path) -> None:
        result = _run_l1(plugin, tmp_path, {
            "src/Service.kt": "package app\nclass Service",
        })
        assert "package_fqns" in result.metadata
        assert "file_fqns" in result.metadata


class TestSkipsNonKotlin:
    def test_skips_python(self, plugin: KotlinStructurePlugin, tmp_path: Path) -> None:
        ctx = AnalysisContext("proj1", tmp_path, Language.PYTHON, [])
        assert plugin.analyze_structure(context=ctx) is None
