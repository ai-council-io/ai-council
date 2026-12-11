"""Unit tests for L3 Kotlin Metrics Plugin."""

from __future__ import annotations

from pathlib import Path

import pytest
from ai_council_plugins.context import AnalysisContext, AnalysisResult, Language
from ai_council_plugins.l1_structure.kotlin import KotlinStructurePlugin
from ai_council_plugins.l3_metrics.kotlin import KotlinMetricsPlugin


@pytest.fixture
def l1_plugin() -> KotlinStructurePlugin:
    return KotlinStructurePlugin()


@pytest.fixture
def l3_plugin() -> KotlinMetricsPlugin:
    return KotlinMetricsPlugin()


def _make_project(tmp_path: Path, files: dict[str, str]) -> tuple[Path, list[Path]]:
    paths = []
    for rel, content in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content)
        paths.append(p)
    return tmp_path, sorted(paths)


def _run_l1_l3(
    l1_plugin: KotlinStructurePlugin,
    l3_plugin: KotlinMetricsPlugin,
    tmp_path: Path,
    files: dict[str, str],
    project_id: str = "proj1",
) -> AnalysisResult:
    project_path, file_list = _make_project(tmp_path, files)
    ctx_l1 = AnalysisContext(project_id, project_path, Language.KOTLIN, file_list)
    l1_result = l1_plugin.analyze_structure(context=ctx_l1)
    assert l1_result is not None
    ctx_l3 = AnalysisContext(
        project_id, project_path, Language.KOTLIN, file_list,
        previous_results={"L1_structure": l1_result},
    )
    l3_result = l3_plugin.compute_metrics(context=ctx_l3)
    assert l3_result is not None
    return l3_result


class TestTypeDeclarations:
    def test_class_interface_enum_data_object(
        self, l1_plugin: KotlinStructurePlugin, l3_plugin: KotlinMetricsPlugin, tmp_path: Path,
    ) -> None:
        l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "src/A.kt": "package app\nclass A",
            "src/B.kt": "package app\ninterface B",
            "src/C.kt": "package app\nenum class C { X, Y }",
            "src/D.kt": "package app\ndata class D(val x: Int)",
            "src/E.kt": "package app\nobject E",
        })
        by_name = {n.properties["name"]: n for n in l3.nodes if n.label == "Class"}
        assert set(by_name) == {"A", "B", "C", "D", "E"}
        assert by_name["B"].properties["is_interface"] is True
        assert by_name["C"].properties["is_enum"] is True
        assert by_name["D"].properties["is_record"] is True
        assert by_name["E"].properties["is_object"] is True
        assert by_name["A"].properties["language"] == "kotlin"


class TestSupertypes:
    def test_superclass_is_inherits(
        self, l1_plugin: KotlinStructurePlugin, l3_plugin: KotlinMetricsPlugin, tmp_path: Path,
    ) -> None:
        l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "src/Base.kt": "package app\nopen class Base",
            "src/Derived.kt": "package app\nclass Derived : Base()",
        })
        inherits = [e for e in l3.edges if e.edge_type == "INHERITS"]
        assert any(e.target_fqn.endswith("app.Base") for e in inherits)

    def test_interface_is_implements(
        self, l1_plugin: KotlinStructurePlugin, l3_plugin: KotlinMetricsPlugin, tmp_path: Path,
    ) -> None:
        l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "src/Named.kt": "package app\ninterface Named",
            "src/User.kt": "package app\nclass User : Named",
        })
        implements = [e for e in l3.edges if e.edge_type == "IMPLEMENTS"]
        assert any(e.target_fqn.endswith("app.Named") for e in implements)


class TestFunctions:
    def test_method_complexity(
        self, l1_plugin: KotlinStructurePlugin, l3_plugin: KotlinMetricsPlugin, tmp_path: Path,
    ) -> None:
        src = (
            "package app\n"
            "class Calc {\n"
            "  fun run(a: Int): Int {\n"
            "    for (i in 0 until a) {\n"
            "      if (i > 2) { return i }\n"
            "    }\n"
            "    return 0\n"
            "  }\n"
            "}\n"
        )
        l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {"src/Calc.kt": src})
        run = next(n for n in l3.nodes if n.label == "Function" and n.properties["name"] == "run")
        # base 1 + for + if => 3
        assert run.properties["cyclomatic_complexity"] == 3
        assert run.properties["is_method"] is True
        assert run.properties["params_count"] == 1

    def test_top_level_function(
        self, l1_plugin: KotlinStructurePlugin, l3_plugin: KotlinMetricsPlugin, tmp_path: Path,
    ) -> None:
        l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "src/Util.kt": "package app\nfun helper(x: Int): Int { return x }",
        })
        helper = next(n for n in l3.nodes if n.label == "Function" and n.properties["name"] == "helper")
        assert helper.properties["is_method"] is False
        assert helper.fqn == "proj1::kotlin_function/app.helper"


class TestSkipsNonKotlin:
    def test_skips_python(self, l3_plugin: KotlinMetricsPlugin, tmp_path: Path) -> None:
        ctx = AnalysisContext("proj1", tmp_path, Language.PYTHON, [])
        assert l3_plugin.compute_metrics(context=ctx) is None
