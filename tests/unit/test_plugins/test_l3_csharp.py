"""Unit tests for L3 C# Metrics Plugin."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from ai_council_plugins.context import AnalysisContext, AnalysisResult, Language
from ai_council_plugins.l1_structure.csharp import CSharpStructurePlugin
from ai_council_plugins.l3_metrics.csharp import CSharpMetricsPlugin


@pytest.fixture
def l1_plugin() -> CSharpStructurePlugin:
    return CSharpStructurePlugin()


@pytest.fixture
def l3_plugin() -> CSharpMetricsPlugin:
    return CSharpMetricsPlugin()


def _make_project(tmp_path: Path, files: dict[str, str]) -> tuple[Path, list[Path]]:
    paths = []
    for rel, content in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content)
        paths.append(p)
    return tmp_path, sorted(paths)


def _run_l1_l3(
    l1_plugin: CSharpStructurePlugin,
    l3_plugin: CSharpMetricsPlugin,
    tmp_path: Path,
    files: dict[str, str],
    project_id: str = "proj1",
) -> AnalysisResult:
    project_path, file_list = _make_project(tmp_path, files)
    ctx_l1 = AnalysisContext(project_id, project_path, Language.CSHARP, file_list)
    l1_result = l1_plugin.analyze_structure(context=ctx_l1)
    assert l1_result is not None
    ctx_l3 = AnalysisContext(
        project_id, project_path, Language.CSHARP, file_list,
        previous_results={"L1_structure": l1_result},
    )
    l3_result = l3_plugin.compute_metrics(context=ctx_l3)
    assert l3_result is not None
    return l3_result


SAMPLE = """\
using System;
namespace App.Domain;

[Serializable]
public abstract class Base : IThing
{
    public int Id { get; set; }
    public string Name { get; set; }
    private int _hidden;

    public virtual int Compute(int a, int b)
    {
        if (a > 0 && b > 0) { return a + b; }
        return 0;
    }
}

public interface IThing { void Do(); }
public record Point(int X, int Y);
public enum Color { Red, Green }
public struct V { public int x; }
"""


class TestClassDetection:
    def test_all_type_kinds(
        self, l1_plugin: CSharpStructurePlugin, l3_plugin: CSharpMetricsPlugin, tmp_path: Path,
    ) -> None:
        result = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {"src/Domain.cs": SAMPLE})
        classes = {n.properties["name"]: n for n in result.nodes if n.label == "Class"}
        assert {"Base", "IThing", "Point", "Color", "V"} <= set(classes)
        assert classes["Base"].properties["is_abstract"] is True
        assert classes["IThing"].properties["is_interface"] is True
        assert classes["Point"].properties["is_record"] is True
        assert classes["Color"].properties["is_enum"] is True
        assert classes["V"].properties["is_struct"] is True

    def test_class_fqn(
        self, l1_plugin: CSharpStructurePlugin, l3_plugin: CSharpMetricsPlugin, tmp_path: Path,
    ) -> None:
        result = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {"src/Domain.cs": SAMPLE})
        base = next(n for n in result.nodes if n.label == "Class" and n.properties["name"] == "Base")
        assert base.fqn == "proj1::csharp_class/App.Domain.Base"
        assert base.properties["language"] == "csharp"

    def test_decorators_and_attributes(
        self, l1_plugin: CSharpStructurePlugin, l3_plugin: CSharpMetricsPlugin, tmp_path: Path,
    ) -> None:
        result = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {"src/Domain.cs": SAMPLE})
        base = next(n for n in result.nodes if n.label == "Class" and n.properties["name"] == "Base")
        assert "Serializable" in json.loads(base.properties["decorators"])

    def test_public_attributes_count(
        self, l1_plugin: CSharpStructurePlugin, l3_plugin: CSharpMetricsPlugin, tmp_path: Path,
    ) -> None:
        result = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {"src/Domain.cs": SAMPLE})
        base = next(n for n in result.nodes if n.label == "Class" and n.properties["name"] == "Base")
        # Id + Name public properties; _hidden is private
        assert base.properties["public_attributes_count"] == 2


class TestMethodMetrics:
    def test_method_node_and_complexity(
        self, l1_plugin: CSharpStructurePlugin, l3_plugin: CSharpMetricsPlugin, tmp_path: Path,
    ) -> None:
        result = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {"src/Domain.cs": SAMPLE})
        compute = next(
            n for n in result.nodes
            if n.label == "Function" and n.properties["name"] == "Compute"
        )
        # base 1 + if + && => 3
        assert compute.properties["cyclomatic_complexity"] == 3
        assert compute.properties["params_count"] == 2
        assert compute.properties["visibility"] == "public"
        assert compute.properties["is_method"] is True

    def test_has_method_edge(
        self, l1_plugin: CSharpStructurePlugin, l3_plugin: CSharpMetricsPlugin, tmp_path: Path,
    ) -> None:
        result = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {"src/Domain.cs": SAMPLE})
        has_method = [e for e in result.edges if e.edge_type == "HAS_METHOD"]
        assert any("Compute" in e.target_fqn for e in has_method)


class TestInheritanceEdges:
    def test_implements_interface(
        self, l1_plugin: CSharpStructurePlugin, l3_plugin: CSharpMetricsPlugin, tmp_path: Path,
    ) -> None:
        result = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {"src/Domain.cs": SAMPLE})
        implements = [e for e in result.edges if e.edge_type == "IMPLEMENTS"]
        # Base : IThing — IThing resolves to the interface class
        assert any(e.target_fqn.endswith("App.Domain.IThing") for e in implements)

    def test_inherits_base_class(
        self, l1_plugin: CSharpStructurePlugin, l3_plugin: CSharpMetricsPlugin, tmp_path: Path,
    ) -> None:
        result = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "src/Domain.cs": (
                "namespace App;\n"
                "public class Animal {}\n"
                "public class Dog : Animal {}\n"
            ),
        })
        inherits = [e for e in result.edges if e.edge_type == "INHERITS"]
        assert any(e.target_fqn.endswith("App.Animal") for e in inherits)


class TestDefinesEdges:
    def test_defines_edge(
        self, l1_plugin: CSharpStructurePlugin, l3_plugin: CSharpMetricsPlugin, tmp_path: Path,
    ) -> None:
        result = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {"src/Domain.cs": SAMPLE})
        defines = [e for e in result.edges if e.edge_type == "DEFINES"]
        assert any("csharp_class/App.Domain.Base" in e.target_fqn for e in defines)


class TestSkipsNonCSharp:
    def test_skips_python(self, l3_plugin: CSharpMetricsPlugin, tmp_path: Path) -> None:
        ctx = AnalysisContext("proj1", tmp_path, Language.PYTHON, [])
        assert l3_plugin.compute_metrics(context=ctx) is None
