"""Unit tests for L2 C# Dependency Plugin."""

from __future__ import annotations

from pathlib import Path

import pytest
from ai_council_plugins.context import AnalysisContext, AnalysisResult, Language
from ai_council_plugins.l1_structure.csharp import CSharpStructurePlugin
from ai_council_plugins.l2_dependencies.csharp import CSharpDependencyPlugin


@pytest.fixture
def l1_plugin() -> CSharpStructurePlugin:
    return CSharpStructurePlugin()


@pytest.fixture
def l2_plugin() -> CSharpDependencyPlugin:
    return CSharpDependencyPlugin()


def _make_project(tmp_path: Path, files: dict[str, str]) -> tuple[Path, list[Path]]:
    paths = []
    for rel, content in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content)
        paths.append(p)
    return tmp_path, sorted(paths)


def _run_l1_l2(
    l1_plugin: CSharpStructurePlugin,
    l2_plugin: CSharpDependencyPlugin,
    tmp_path: Path,
    files: dict[str, str],
    project_id: str = "proj1",
) -> tuple[AnalysisResult, AnalysisResult]:
    project_path, file_list = _make_project(tmp_path, files)
    ctx_l1 = AnalysisContext(project_id, project_path, Language.CSHARP, file_list)
    l1_result = l1_plugin.analyze_structure(context=ctx_l1)
    assert l1_result is not None
    ctx_l2 = AnalysisContext(
        project_id, project_path, Language.CSHARP, file_list,
        previous_results={"L1_structure": l1_result},
    )
    l2_result = l2_plugin.analyze_dependencies(context=ctx_l2)
    assert l2_result is not None
    return l1_result, l2_result


class TestUsingExtraction:
    def test_internal_using(
        self, l1_plugin: CSharpStructurePlugin, l2_plugin: CSharpDependencyPlugin, tmp_path: Path,
    ) -> None:
        _, l2 = _run_l1_l2(l1_plugin, l2_plugin, tmp_path, {
            "src/Model/User.cs": "namespace App.Model;\npublic class User {}",
            "src/Service.cs": "using App.Model;\nnamespace App;\npublic class Service {}",
        })
        imports = [e for e in l2.edges if e.edge_type == "IMPORTS"]
        internal = [e for e in imports if e.properties["is_external"] is False]
        assert any(e.properties["import_name"] == "App.Model" for e in internal)

    def test_external_using(
        self, l1_plugin: CSharpStructurePlugin, l2_plugin: CSharpDependencyPlugin, tmp_path: Path,
    ) -> None:
        _, l2 = _run_l1_l2(l1_plugin, l2_plugin, tmp_path, {
            "src/Service.cs": "using System.Collections.Generic;\nnamespace App;\npublic class Service {}",
        })
        imports = [e for e in l2.edges if e.edge_type == "IMPORTS"]
        external = [e for e in imports if e.properties["is_external"] is True]
        assert any("System.Collections.Generic" in e.properties["import_name"] for e in external)
        assert external[0].target_fqn.startswith("external::csharp_namespace/")

    def test_aliased_using(
        self, l1_plugin: CSharpStructurePlugin, l2_plugin: CSharpDependencyPlugin, tmp_path: Path,
    ) -> None:
        _, l2 = _run_l1_l2(l1_plugin, l2_plugin, tmp_path, {
            "src/Service.cs": "using Json = System.Text.Json;\nnamespace App;\npublic class Service {}",
        })
        imports = [e for e in l2.edges if e.edge_type == "IMPORTS"]
        aliased = [e for e in imports if e.properties["is_aliased"]]
        assert aliased and aliased[0].properties["alias"] == "Json"


class TestDependsOnAndCoupling:
    def test_depends_on_namespaces(
        self, l1_plugin: CSharpStructurePlugin, l2_plugin: CSharpDependencyPlugin, tmp_path: Path,
    ) -> None:
        _, l2 = _run_l1_l2(l1_plugin, l2_plugin, tmp_path, {
            "src/Model/User.cs": "namespace App.Model;\npublic class User {}",
            "src/Service.cs": "using App.Model;\nnamespace App;\npublic class Service {}",
        })
        deps = [e for e in l2.edges if e.edge_type == "DEPENDS_ON"]
        assert len(deps) == 1
        assert deps[0].properties["weight"] == 1

    def test_coupling_metrics(
        self, l1_plugin: CSharpStructurePlugin, l2_plugin: CSharpDependencyPlugin, tmp_path: Path,
    ) -> None:
        _, l2 = _run_l1_l2(l1_plugin, l2_plugin, tmp_path, {
            "src/Model/User.cs": "namespace App.Model;\npublic class User {}",
            "src/Service.cs": "using App.Model;\nnamespace App;\npublic class Service {}",
        })
        ns_nodes = {n.fqn: n for n in l2.nodes if n.label == "CSharpNamespace"}
        app = ns_nodes["proj1::csharp_namespace/App"]
        model = ns_nodes["proj1::csharp_namespace/App.Model"]
        assert app.properties["efferent_coupling"] == 1
        assert model.properties["afferent_coupling"] == 1
        assert app.properties["instability"] == 1.0


class TestSkipsNonCSharp:
    def test_skips_python(self, l2_plugin: CSharpDependencyPlugin, tmp_path: Path) -> None:
        ctx = AnalysisContext("proj1", tmp_path, Language.PYTHON, [])
        assert l2_plugin.analyze_dependencies(context=ctx) is None
