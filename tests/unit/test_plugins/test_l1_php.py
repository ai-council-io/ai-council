"""Unit tests for L1 PHP Structure Plugin."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from ai_council_plugins.context import AnalysisContext, AnalysisResult, Language
from ai_council_plugins.l1_structure.php import PHPStructurePlugin


@pytest.fixture
def plugin() -> PHPStructurePlugin:
    return PHPStructurePlugin()


def _make_project(tmp_path: Path, files: dict[str, str]) -> tuple[Path, list[Path]]:
    paths = []
    for rel, content in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content)
        paths.append(p)
    return tmp_path, sorted(paths)


def _run_l1(
    plugin: PHPStructurePlugin,
    tmp_path: Path,
    files: dict[str, str],
    project_id: str = "proj1",
) -> AnalysisResult:
    project_path, file_list = _make_project(tmp_path, files)
    ctx = AnalysisContext(project_id, project_path, Language.PHP, file_list)
    result = plugin.analyze_structure(context=ctx)
    assert result is not None
    return result


class TestNamespaceDetection:
    def test_detects_namespace(self, plugin: PHPStructurePlugin, tmp_path: Path) -> None:
        result = _run_l1(plugin, tmp_path, {
            "composer.json": json.dumps({"autoload": {"psr-4": {"App\\": "src/"}}}),
            "src/Service.php": "<?php\nnamespace App;\nclass Service {}",
        })
        ns_nodes = [n for n in result.nodes if n.label == "PHPNamespace"]
        assert len(ns_nodes) == 1
        assert ns_nodes[0].properties["name"] == "App"

    def test_nested_namespaces(self, plugin: PHPStructurePlugin, tmp_path: Path) -> None:
        result = _run_l1(plugin, tmp_path, {
            "composer.json": json.dumps({"autoload": {"psr-4": {"App\\": "src/"}}}),
            "src/Domain/Model/User.php": "<?php\nnamespace App\\Domain\\Model;\nclass User {}",
        })
        ns_nodes = [n for n in result.nodes if n.label == "PHPNamespace"]
        ns_names = {n.properties["name"] for n in ns_nodes}
        # Should have App, App\Domain, App\Domain\Model
        assert ns_names == {"App", "App\\Domain", "App\\Domain\\Model"}

    def test_namespace_hierarchy(self, plugin: PHPStructurePlugin, tmp_path: Path) -> None:
        result = _run_l1(plugin, tmp_path, {
            "composer.json": json.dumps({"autoload": {"psr-4": {"App\\": "src/"}}}),
            "src/Domain/Model/User.php": "<?php\nnamespace App\\Domain\\Model;\nclass User {}",
        })
        contains = [
            e for e in result.edges
            if e.edge_type == "CONTAINS"
            and "php_namespace" in e.source_fqn
            and "php_namespace" in e.target_fqn
        ]
        # App→Domain, Domain→Model = 2 edges
        assert len(contains) == 2


class TestPHPFileDetection:
    def test_creates_php_file_node(self, plugin: PHPStructurePlugin, tmp_path: Path) -> None:
        result = _run_l1(plugin, tmp_path, {
            "composer.json": json.dumps({"autoload": {"psr-4": {"App\\": "src/"}}}),
            "src/Service.php": "<?php\nnamespace App;\nclass Service {}",
        })
        php_files = [n for n in result.nodes if n.label == "PHPFile"]
        assert len(php_files) == 1
        assert php_files[0].properties["name"] == "Service"
        assert php_files[0].properties["qualified_name"] == "App\\Service"

    def test_declares_strict(self, plugin: PHPStructurePlugin, tmp_path: Path) -> None:
        result = _run_l1(plugin, tmp_path, {
            "composer.json": "{}",
            "src/A.php": "<?php\ndeclare(strict_types=1);\nnamespace App;\nclass A {}",
            "src/B.php": "<?php\nnamespace App;\nclass B {}",
        })
        php_files = {n.properties["name"]: n for n in result.nodes if n.label == "PHPFile"}
        assert php_files["A"].properties["declares_strict"] is True
        assert php_files["B"].properties["declares_strict"] is False


class TestFQNFormat:
    def test_namespace_fqn(self, plugin: PHPStructurePlugin, tmp_path: Path) -> None:
        result = _run_l1(plugin, tmp_path, {
            "composer.json": "{}",
            "src/Service.php": "<?php\nnamespace App;\nclass Service {}",
        })
        ns_nodes = [n for n in result.nodes if n.label == "PHPNamespace"]
        assert ns_nodes[0].fqn == "proj1::php_namespace/App"

    def test_php_file_fqn(self, plugin: PHPStructurePlugin, tmp_path: Path) -> None:
        """A file is named by its path; a namespaced one is also found by its class (`php_namespace`)."""
        result = _run_l1(plugin, tmp_path, {
            "composer.json": "{}",
            "src/Domain/User.php": "<?php\nnamespace App\\Domain;\nclass User {}",
        })
        php_files = [n for n in result.nodes if n.label == "PHPFile"]
        assert php_files[0].fqn == "proj1::php_file/src/Domain/User.php"
        assert result.metadata["named_file_fqns"] == {"App.Domain.User": "proj1::php_file/src/Domain/User.php"}


class TestMappedToEdges:
    def test_php_file_mapped_to_file(self, plugin: PHPStructurePlugin, tmp_path: Path) -> None:
        result = _run_l1(plugin, tmp_path, {
            "composer.json": "{}",
            "src/Service.php": "<?php\nnamespace App;\nclass Service {}",
        })
        mapped = [e for e in result.edges if e.edge_type == "MAPPED_TO" and "php_file" in e.source_fqn]
        assert len(mapped) == 1
        assert mapped[0].properties["rule"] == "single_file"

    def test_namespace_mapped_to_dir(self, plugin: PHPStructurePlugin, tmp_path: Path) -> None:
        result = _run_l1(plugin, tmp_path, {
            "composer.json": json.dumps({"autoload": {"psr-4": {"App\\": "src/"}}}),
            "src/Service.php": "<?php\nnamespace App;\nclass Service {}",
        })
        mapped = [e for e in result.edges if e.edge_type == "MAPPED_TO" and "php_namespace" in e.source_fqn]
        assert len(mapped) >= 1
        assert mapped[0].properties["rule"] == "composer_psr4"


class TestContainsEdges:
    def test_namespace_contains_file(self, plugin: PHPStructurePlugin, tmp_path: Path) -> None:
        result = _run_l1(plugin, tmp_path, {
            "composer.json": "{}",
            "src/Service.php": "<?php\nnamespace App;\nclass Service {}",
        })
        contains = [
            e for e in result.edges
            if e.edge_type == "CONTAINS"
            and "php_namespace" in e.source_fqn
            and "php_file" in e.target_fqn
        ]
        assert len(contains) == 1


class TestMetadata:
    def test_metadata_has_fqn_maps(self, plugin: PHPStructurePlugin, tmp_path: Path) -> None:
        result = _run_l1(plugin, tmp_path, {
            "composer.json": "{}",
            "src/Service.php": "<?php\nnamespace App;\nclass Service {}",
        })
        assert "namespace_fqns" in result.metadata
        assert "file_fqns" in result.metadata
        assert "psr4_map" in result.metadata


class TestDirectoryContainsDirectory:
    def test_parent_dir_contains_child_dir(self, plugin: PHPStructurePlugin, tmp_path: Path) -> None:
        result = _run_l1(plugin, tmp_path, {
            "composer.json": "{}",
            "src/Domain/User.php": "<?php\nnamespace App\\Domain;\nclass User {}",
            "src/Domain/Model/Entity.php": "<?php\nnamespace App\\Domain\\Model;\nclass Entity {}",
        })
        dir_contains = [
            e for e in result.edges
            if e.edge_type == "CONTAINS"
            and "::directory/" in e.source_fqn
            and "::directory/" in e.target_fqn
        ]
        pairs = {(e.source_fqn, e.target_fqn) for e in dir_contains}
        assert ("proj1::directory/src/Domain", "proj1::directory/src/Domain/Model") in pairs


class TestSkipsNonPHP:
    def test_skips_python(self, plugin: PHPStructurePlugin, tmp_path: Path) -> None:
        ctx = AnalysisContext("proj1", tmp_path, Language.PYTHON, [])
        result = plugin.analyze_structure(context=ctx)
        assert result is None
