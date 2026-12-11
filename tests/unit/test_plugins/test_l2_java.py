"""Unit tests for L2 Java Dependency Plugin."""

from __future__ import annotations

from pathlib import Path

import pytest
from ai_council_plugins.context import AnalysisContext, AnalysisResult, Language
from ai_council_plugins.l1_structure.java import JavaStructurePlugin
from ai_council_plugins.l2_dependencies.java import JavaDependencyPlugin


@pytest.fixture
def l1_plugin() -> JavaStructurePlugin:
    return JavaStructurePlugin()


@pytest.fixture
def l2_plugin() -> JavaDependencyPlugin:
    return JavaDependencyPlugin()


def _make_project(tmp_path: Path, files: dict[str, str]) -> tuple[Path, list[Path]]:
    paths = []
    for rel, content in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content)
        paths.append(p)
    return tmp_path, sorted(paths)


def _run_l1_l2(
    l1_plugin: JavaStructurePlugin,
    l2_plugin: JavaDependencyPlugin,
    tmp_path: Path,
    files: dict[str, str],
    project_id: str = "proj1",
) -> tuple[AnalysisResult, AnalysisResult]:
    project_path, file_list = _make_project(tmp_path, files)
    ctx_l1 = AnalysisContext(project_id, project_path, Language.JAVA, file_list)
    l1_result = l1_plugin.analyze_structure(context=ctx_l1)
    assert l1_result is not None
    ctx_l2 = AnalysisContext(
        project_id, project_path, Language.JAVA, file_list,
        previous_results={"L1_structure": l1_result},
    )
    l2_result = l2_plugin.analyze_dependencies(context=ctx_l2)
    assert l2_result is not None
    return l1_result, l2_result


class TestImportExtraction:
    def test_internal_import(
        self, l1_plugin: JavaStructurePlugin, l2_plugin: JavaDependencyPlugin, tmp_path: Path,
    ) -> None:
        _, l2 = _run_l1_l2(l1_plugin, l2_plugin, tmp_path, {
            "src/model/User.java": "package app.model;\npublic class User {}",
            "src/Service.java": "package app;\nimport app.model.User;\npublic class Service {}",
        })
        imports = [e for e in l2.edges if e.edge_type == "IMPORTS"]
        internal = [e for e in imports if e.properties["is_external"] is False]
        # ``import app.model.User;`` resolves to package ``app.model`` (type dropped).
        assert any(e.properties["import_name"] == "app.model.User" for e in internal)
        depends = [e for e in l2.edges if e.edge_type == "DEPENDS_ON"]
        assert any("java_package/app.model" in e.target_fqn for e in depends)

    def test_external_import(
        self, l1_plugin: JavaStructurePlugin, l2_plugin: JavaDependencyPlugin, tmp_path: Path,
    ) -> None:
        _, l2 = _run_l1_l2(l1_plugin, l2_plugin, tmp_path, {
            "src/Service.java": "package app;\nimport java.util.List;\npublic class Service {}",
        })
        imports = [e for e in l2.edges if e.edge_type == "IMPORTS"]
        external = [e for e in imports if e.properties["is_external"] is True]
        assert any(e.properties["import_name"] == "java.util.List" for e in external)
        assert any(e.target_fqn.startswith("external::java_package/") for e in external)

    def test_wildcard_import(
        self, l1_plugin: JavaStructurePlugin, l2_plugin: JavaDependencyPlugin, tmp_path: Path,
    ) -> None:
        _, l2 = _run_l1_l2(l1_plugin, l2_plugin, tmp_path, {
            "src/model/User.java": "package app.model;\npublic class User {}",
            "src/Service.java": "package app;\nimport app.model.*;\npublic class Service {}",
        })
        imports = [e for e in l2.edges if e.edge_type == "IMPORTS"]
        wildcard = [e for e in imports if e.properties["is_wildcard"]]
        assert len(wildcard) == 1
        assert wildcard[0].properties["is_external"] is False
        assert wildcard[0].properties["symbols"] == ["*"]

    def test_static_import(
        self, l1_plugin: JavaStructurePlugin, l2_plugin: JavaDependencyPlugin, tmp_path: Path,
    ) -> None:
        _, l2 = _run_l1_l2(l1_plugin, l2_plugin, tmp_path, {
            "src/Service.java": (
                "package app;\nimport static java.lang.Math.max;\npublic class Service {}"
            ),
        })
        imports = [e for e in l2.edges if e.edge_type == "IMPORTS"]
        static = [e for e in imports if e.properties["is_static"]]
        assert len(static) == 1
        assert static[0].properties["symbols"] == ["max"]


class TestCoupling:
    def test_coupling_nodes_emitted(
        self, l1_plugin: JavaStructurePlugin, l2_plugin: JavaDependencyPlugin, tmp_path: Path,
    ) -> None:
        _, l2 = _run_l1_l2(l1_plugin, l2_plugin, tmp_path, {
            "src/model/User.java": "package app.model;\npublic class User {}",
            "src/Service.java": "package app;\nimport app.model.User;\npublic class Service {}",
        })
        pkg_nodes = [n for n in l2.nodes if n.label == "JavaPackage"]
        assert pkg_nodes
        assert all("instability" in n.properties for n in pkg_nodes)


class TestSkipsNonJava:
    def test_skips_python(self, l2_plugin: JavaDependencyPlugin, tmp_path: Path) -> None:
        ctx = AnalysisContext("proj1", tmp_path, Language.PYTHON, [])
        assert l2_plugin.analyze_dependencies(context=ctx) is None
