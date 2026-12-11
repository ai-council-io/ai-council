"""Unit tests for L1 C# Structure Plugin."""

from __future__ import annotations

from pathlib import Path

import pytest
from ai_council_plugins.context import AnalysisContext, AnalysisResult, Language
from ai_council_plugins.l1_structure.csharp import CSharpStructurePlugin


@pytest.fixture
def plugin() -> CSharpStructurePlugin:
    return CSharpStructurePlugin()


def _make_project(tmp_path: Path, files: dict[str, str]) -> tuple[Path, list[Path]]:
    paths = []
    for rel, content in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content)
        paths.append(p)
    return tmp_path, sorted(paths)


def _run_l1(
    plugin: CSharpStructurePlugin,
    tmp_path: Path,
    files: dict[str, str],
    project_id: str = "proj1",
) -> AnalysisResult:
    project_path, file_list = _make_project(tmp_path, files)
    ctx = AnalysisContext(project_id, project_path, Language.CSHARP, file_list)
    result = plugin.analyze_structure(context=ctx)
    assert result is not None
    return result


class TestNamespaceDetection:
    def test_detects_namespace(self, plugin: CSharpStructurePlugin, tmp_path: Path) -> None:
        result = _run_l1(plugin, tmp_path, {
            "src/Service.cs": "namespace App;\npublic class Service {}",
        })
        ns_nodes = [n for n in result.nodes if n.label == "CSharpNamespace"]
        assert [n.properties["name"] for n in ns_nodes] == ["App"]

    def test_block_scoped_namespace(self, plugin: CSharpStructurePlugin, tmp_path: Path) -> None:
        result = _run_l1(plugin, tmp_path, {
            "src/Service.cs": "namespace App.Domain {\n public class Service {}\n}",
        })
        ns_names = {n.properties["name"] for n in result.nodes if n.label == "CSharpNamespace"}
        assert ns_names == {"App", "App.Domain"}

    def test_namespace_hierarchy(self, plugin: CSharpStructurePlugin, tmp_path: Path) -> None:
        result = _run_l1(plugin, tmp_path, {
            "src/Domain/Model/User.cs": "namespace App.Domain.Model;\npublic class User {}",
        })
        contains = [
            e for e in result.edges
            if e.edge_type == "CONTAINS"
            and "csharp_namespace" in e.source_fqn
            and "csharp_namespace" in e.target_fqn
        ]
        assert len(contains) == 2


class TestCSharpFileDetection:
    def test_creates_csharp_file_node(self, plugin: CSharpStructurePlugin, tmp_path: Path) -> None:
        result = _run_l1(plugin, tmp_path, {
            "src/Service.cs": "namespace App;\npublic class Service {}",
        })
        cs_files = [n for n in result.nodes if n.label == "CSharpFile"]
        assert len(cs_files) == 1
        assert cs_files[0].properties["name"] == "Service"
        assert cs_files[0].properties["qualified_name"] == "App.Service"

    def test_fqn_format(self, plugin: CSharpStructurePlugin, tmp_path: Path) -> None:
        result = _run_l1(plugin, tmp_path, {
            "src/Domain/User.cs": "namespace App.Domain;\npublic class User {}",
        })
        ns = [n for n in result.nodes if n.label == "CSharpNamespace" and n.properties["name"] == "App.Domain"]
        cs = [n for n in result.nodes if n.label == "CSharpFile"]
        assert ns[0].fqn == "proj1::csharp_namespace/App.Domain"
        # CSharpFile is keyed by relative path (not namespace.stem) to avoid
        # collisions between same-named files in different folders.
        assert cs[0].fqn == "proj1::csharp_file/src/Domain/User.cs"
        assert cs[0].properties["qualified_name"] == "App.Domain.User"

    def test_same_named_files_distinct(self, plugin: CSharpStructurePlugin, tmp_path: Path) -> None:
        # Two files with the same name + same namespace in different dirs must
        # produce two distinct CSharpFile nodes (regression for key collision).
        result = _run_l1(plugin, tmp_path, {
            "Models/Config.cs": "namespace App;\npublic class ModelConfig {}",
            "Api/Config.cs": "namespace App;\npublic class ApiConfig {}",
        })
        cs_fqns = {n.fqn for n in result.nodes if n.label == "CSharpFile"}
        assert cs_fqns == {"proj1::csharp_file/Models/Config.cs", "proj1::csharp_file/Api/Config.cs"}


class TestEdgesAndMetadata:
    def test_namespace_contains_file(self, plugin: CSharpStructurePlugin, tmp_path: Path) -> None:
        result = _run_l1(plugin, tmp_path, {
            "src/Service.cs": "namespace App;\npublic class Service {}",
        })
        contains = [
            e for e in result.edges
            if e.edge_type == "CONTAINS"
            and "csharp_namespace" in e.source_fqn
            and "csharp_file" in e.target_fqn
        ]
        assert len(contains) == 1

    def test_csharp_file_mapped_to_file(self, plugin: CSharpStructurePlugin, tmp_path: Path) -> None:
        result = _run_l1(plugin, tmp_path, {
            "src/Service.cs": "namespace App;\npublic class Service {}",
        })
        mapped = [e for e in result.edges if e.edge_type == "MAPPED_TO" and "csharp_file" in e.source_fqn]
        assert len(mapped) == 1
        assert mapped[0].properties["rule"] == "single_file"

    def test_namespace_mapped_to_dir(self, plugin: CSharpStructurePlugin, tmp_path: Path) -> None:
        result = _run_l1(plugin, tmp_path, {
            "src/Service.cs": "namespace App;\npublic class Service {}",
        })
        mapped = [e for e in result.edges if e.edge_type == "MAPPED_TO" and "csharp_namespace" in e.source_fqn]
        assert len(mapped) == 1
        assert mapped[0].properties["rule"] == "csharp_namespace_convention"

    def test_metadata_has_fqn_maps(self, plugin: CSharpStructurePlugin, tmp_path: Path) -> None:
        result = _run_l1(plugin, tmp_path, {
            "src/Service.cs": "namespace App;\npublic class Service {}",
        })
        assert "namespace_fqns" in result.metadata
        assert "file_fqns" in result.metadata

    def test_file_node_language(self, plugin: CSharpStructurePlugin, tmp_path: Path) -> None:
        result = _run_l1(plugin, tmp_path, {
            "src/Service.cs": "namespace App;\npublic class Service {}",
        })
        files = [n for n in result.nodes if n.label == "File"]
        assert files[0].properties["language"] == "csharp"
        assert files[0].properties["extension"] == ".cs"


class TestSkipsNonCSharp:
    def test_skips_python(self, plugin: CSharpStructurePlugin, tmp_path: Path) -> None:
        ctx = AnalysisContext("proj1", tmp_path, Language.PYTHON, [])
        assert plugin.analyze_structure(context=ctx) is None
