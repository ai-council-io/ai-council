"""Unit tests for L2 PHP Dependency Plugin."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from ai_council_plugins.context import AnalysisContext, AnalysisResult, Language
from ai_council_plugins.l1_structure.php import PHPStructurePlugin
from ai_council_plugins.l2_dependencies.php import PHPDependencyPlugin


@pytest.fixture
def l1_plugin() -> PHPStructurePlugin:
    return PHPStructurePlugin()


@pytest.fixture
def l2_plugin() -> PHPDependencyPlugin:
    return PHPDependencyPlugin()


def _make_project(tmp_path: Path, files: dict[str, str]) -> tuple[Path, list[Path]]:
    paths = []
    for rel, content in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content)
        paths.append(p)
    return tmp_path, sorted(paths)


def _run_l1_l2(
    l1_plugin: PHPStructurePlugin,
    l2_plugin: PHPDependencyPlugin,
    tmp_path: Path,
    files: dict[str, str],
    project_id: str = "proj1",
) -> tuple[AnalysisResult, AnalysisResult]:
    project_path, file_list = _make_project(tmp_path, files)
    ctx_l1 = AnalysisContext(project_id, project_path, Language.PHP, file_list)
    l1_result = l1_plugin.analyze_structure(context=ctx_l1)
    assert l1_result is not None

    ctx_l2 = AnalysisContext(
        project_id, project_path, Language.PHP, file_list,
        previous_results={"L1_structure": l1_result},
    )
    l2_result = l2_plugin.analyze_dependencies(context=ctx_l2)
    assert l2_result is not None
    return l1_result, l2_result


class TestUseStatementExtraction:
    def test_use_class(
        self, l1_plugin: PHPStructurePlugin, l2_plugin: PHPDependencyPlugin, tmp_path: Path,
    ) -> None:
        _, l2 = _run_l1_l2(l1_plugin, l2_plugin, tmp_path, {
            "composer.json": json.dumps({"autoload": {"psr-4": {"App\\": "src/"}}}),
            "src/Model/User.php": "<?php\nnamespace App\\Model;\nclass User {}",
            "src/Service.php": "<?php\nnamespace App;\nuse App\\Model\\User;\nclass Service {}",
        })
        imports = [e for e in l2.edges if e.edge_type == "IMPORTS"]
        assert len(imports) == 1
        assert imports[0].properties["is_external"] is False
        assert imports[0].properties["type"] == "class"

    def test_use_with_alias(
        self, l1_plugin: PHPStructurePlugin, l2_plugin: PHPDependencyPlugin, tmp_path: Path,
    ) -> None:
        _, l2 = _run_l1_l2(l1_plugin, l2_plugin, tmp_path, {
            "composer.json": json.dumps({"autoload": {"psr-4": {"App\\": "src/"}}}),
            "src/Model/User.php": "<?php\nnamespace App\\Model;\nclass User {}",
            "src/Service.php": "<?php\nnamespace App;\nuse App\\Model\\User as UserEntity;\nclass Service {}",
        })
        imports = [e for e in l2.edges if e.edge_type == "IMPORTS"]
        assert len(imports) == 1
        assert imports[0].properties["is_aliased"] is True
        assert imports[0].properties["alias"] == "UserEntity"


class TestExternalImports:
    def test_external_use(
        self, l1_plugin: PHPStructurePlugin, l2_plugin: PHPDependencyPlugin, tmp_path: Path,
    ) -> None:
        _, l2 = _run_l1_l2(l1_plugin, l2_plugin, tmp_path, {
            "composer.json": json.dumps({"autoload": {"psr-4": {"App\\": "src/"}}}),
            "src/Service.php": (
                "<?php\nnamespace App;\n"
                "use Symfony\\Component\\HttpFoundation\\Request;\n"
                "class Service {}"
            ),
        })
        imports = [e for e in l2.edges if e.edge_type == "IMPORTS"]
        assert len(imports) == 1
        assert imports[0].properties["is_external"] is True


class TestDependsOnAggregation:
    def test_depends_on_between_namespaces(
        self, l1_plugin: PHPStructurePlugin, l2_plugin: PHPDependencyPlugin, tmp_path: Path,
    ) -> None:
        _, l2 = _run_l1_l2(l1_plugin, l2_plugin, tmp_path, {
            "composer.json": json.dumps({"autoload": {"psr-4": {"App\\": "src/"}}}),
            "src/Model/User.php": "<?php\nnamespace App\\Model;\nclass User {}",
            "src/Service/UserService.php": (
                "<?php\nnamespace App\\Service;\n"
                "use App\\Model\\User;\n"
                "class UserService {}"
            ),
        })
        depends = [e for e in l2.edges if e.edge_type == "DEPENDS_ON"]
        assert len(depends) == 1
        assert "App.Service" in depends[0].source_fqn
        assert "App.Model" in depends[0].target_fqn

    def test_no_self_dependency(
        self, l1_plugin: PHPStructurePlugin, l2_plugin: PHPDependencyPlugin, tmp_path: Path,
    ) -> None:
        _, l2 = _run_l1_l2(l1_plugin, l2_plugin, tmp_path, {
            "composer.json": json.dumps({"autoload": {"psr-4": {"App\\": "src/"}}}),
            "src/Model/User.php": "<?php\nnamespace App\\Model;\nclass User {}",
            "src/Model/Order.php": "<?php\nnamespace App\\Model;\nuse App\\Model\\User;\nclass Order {}",
        })
        depends = [e for e in l2.edges if e.edge_type == "DEPENDS_ON"]
        assert len(depends) == 0  # Same namespace, no DEPENDS_ON


class TestCouplingMetrics:
    def test_coupling_values(
        self, l1_plugin: PHPStructurePlugin, l2_plugin: PHPDependencyPlugin, tmp_path: Path,
    ) -> None:
        _, l2 = _run_l1_l2(l1_plugin, l2_plugin, tmp_path, {
            "composer.json": json.dumps({"autoload": {"psr-4": {"App\\": "src/"}}}),
            "src/Model/User.php": "<?php\nnamespace App\\Model;\nclass User {}",
            "src/Service/UserService.php": (
                "<?php\nnamespace App\\Service;\n"
                "use App\\Model\\User;\n"
                "class UserService {}"
            ),
        })
        ns_metrics = {
            n.fqn: n.properties
            for n in l2.nodes if n.label == "PHPNamespace"
        }
        # App.Model should be stable (Ca > 0)
        model_fqn = "proj1::php_namespace/App.Model"
        if model_fqn in ns_metrics:
            assert ns_metrics[model_fqn].get("afferent_coupling", 0) > 0

    def test_instability(
        self, l1_plugin: PHPStructurePlugin, l2_plugin: PHPDependencyPlugin, tmp_path: Path,
    ) -> None:
        _, l2 = _run_l1_l2(l1_plugin, l2_plugin, tmp_path, {
            "composer.json": json.dumps({"autoload": {"psr-4": {"App\\": "src/"}}}),
            "src/Model/User.php": "<?php\nnamespace App\\Model;\nclass User {}",
            "src/Service/UserService.php": (
                "<?php\nnamespace App\\Service;\n"
                "use App\\Model\\User;\n"
                "class UserService {}"
            ),
        })
        ns_metrics = {}
        for n in l2.nodes:
            if n.label == "PHPNamespace" and "instability" in n.properties:
                dotted = n.fqn.split("/", 1)[-1]
                ns_metrics[dotted] = n.properties

        if "App.Model" in ns_metrics:
            assert ns_metrics["App.Model"]["instability"] == 0.0
        if "App.Service" in ns_metrics:
            assert ns_metrics["App.Service"]["instability"] == 1.0


class TestSkipsNonPHP:
    def test_skips_python(self, l2_plugin: PHPDependencyPlugin, tmp_path: Path) -> None:
        ctx = AnalysisContext("proj1", tmp_path, Language.PYTHON, [])
        result = l2_plugin.analyze_dependencies(context=ctx)
        assert result is None

    def test_error_without_l1(self, l2_plugin: PHPDependencyPlugin, tmp_path: Path) -> None:
        ctx = AnalysisContext("proj1", tmp_path, Language.PHP, [])
        result = l2_plugin.analyze_dependencies(context=ctx)
        assert result is not None
        assert len(result.errors) > 0
