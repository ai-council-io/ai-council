"""Unit tests for L2 Kotlin Dependency Plugin."""

from __future__ import annotations

from pathlib import Path

import pytest
from ai_council_plugins.context import AnalysisContext, AnalysisResult, Language
from ai_council_plugins.l1_structure.kotlin import KotlinStructurePlugin
from ai_council_plugins.l2_dependencies.kotlin import KotlinDependencyPlugin


@pytest.fixture
def l1_plugin() -> KotlinStructurePlugin:
    return KotlinStructurePlugin()


@pytest.fixture
def l2_plugin() -> KotlinDependencyPlugin:
    return KotlinDependencyPlugin()


def _make_project(tmp_path: Path, files: dict[str, str]) -> tuple[Path, list[Path]]:
    paths = []
    for rel, content in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content)
        paths.append(p)
    return tmp_path, sorted(paths)


def _run_l1_l2(
    l1_plugin: KotlinStructurePlugin,
    l2_plugin: KotlinDependencyPlugin,
    tmp_path: Path,
    files: dict[str, str],
    project_id: str = "proj1",
) -> AnalysisResult:
    project_path, file_list = _make_project(tmp_path, files)
    ctx_l1 = AnalysisContext(project_id, project_path, Language.KOTLIN, file_list)
    l1_result = l1_plugin.analyze_structure(context=ctx_l1)
    assert l1_result is not None
    ctx_l2 = AnalysisContext(
        project_id, project_path, Language.KOTLIN, file_list,
        previous_results={"L1_structure": l1_result},
    )
    l2_result = l2_plugin.analyze_dependencies(context=ctx_l2)
    assert l2_result is not None
    return l2_result


class TestImportExtraction:
    def test_internal_import(
        self, l1_plugin: KotlinStructurePlugin, l2_plugin: KotlinDependencyPlugin, tmp_path: Path,
    ) -> None:
        l2 = _run_l1_l2(l1_plugin, l2_plugin, tmp_path, {
            "src/model/User.kt": "package app.model\nclass User",
            "src/Service.kt": "package app\nimport app.model.User\nclass Service",
        })
        imports = [e for e in l2.edges if e.edge_type == "IMPORTS"]
        internal = [e for e in imports if e.properties["is_external"] is False]
        assert any(e.properties["import_name"] == "app.model.User" for e in internal)
        depends = [e for e in l2.edges if e.edge_type == "DEPENDS_ON"]
        assert any("kotlin_package/app.model" in e.target_fqn for e in depends)

    def test_external_import(
        self, l1_plugin: KotlinStructurePlugin, l2_plugin: KotlinDependencyPlugin, tmp_path: Path,
    ) -> None:
        l2 = _run_l1_l2(l1_plugin, l2_plugin, tmp_path, {
            "src/Service.kt": "package app\nimport kotlin.collections.List\nclass Service",
        })
        imports = [e for e in l2.edges if e.edge_type == "IMPORTS"]
        external = [e for e in imports if e.properties["is_external"] is True]
        assert any(e.target_fqn.startswith("external::kotlin_package/") for e in external)

    def test_wildcard_import(
        self, l1_plugin: KotlinStructurePlugin, l2_plugin: KotlinDependencyPlugin, tmp_path: Path,
    ) -> None:
        l2 = _run_l1_l2(l1_plugin, l2_plugin, tmp_path, {
            "src/model/User.kt": "package app.model\nclass User",
            "src/Service.kt": "package app\nimport app.model.*\nclass Service",
        })
        wildcard = [e for e in l2.edges if e.edge_type == "IMPORTS" and e.properties["is_wildcard"]]
        assert len(wildcard) == 1
        assert wildcard[0].properties["is_external"] is False

    def test_aliased_import(
        self, l1_plugin: KotlinStructurePlugin, l2_plugin: KotlinDependencyPlugin, tmp_path: Path,
    ) -> None:
        l2 = _run_l1_l2(l1_plugin, l2_plugin, tmp_path, {
            "src/model/User.kt": "package app.model\nclass User",
            "src/Service.kt": "package app\nimport app.model.User as Account\nclass Service",
        })
        imports = [e for e in l2.edges if e.edge_type == "IMPORTS"]
        assert any(e.properties["import_name"] == "app.model.User" for e in imports)


class TestSkipsNonKotlin:
    def test_skips_python(self, l2_plugin: KotlinDependencyPlugin, tmp_path: Path) -> None:
        ctx = AnalysisContext("proj1", tmp_path, Language.PYTHON, [])
        assert l2_plugin.analyze_dependencies(context=ctx) is None
