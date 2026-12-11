"""Unit tests for L1 C Structure Plugin."""

from __future__ import annotations

from pathlib import Path

import pytest
from ai_council_plugins.context import AnalysisContext, AnalysisResult, Language
from ai_council_plugins.l1_structure.c import CStructurePlugin


@pytest.fixture
def plugin() -> CStructurePlugin:
    return CStructurePlugin()


def _make_project(tmp_path: Path, files: dict[str, str]) -> tuple[Path, list[Path]]:
    paths = []
    for rel, content in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content)
        paths.append(p)
    return tmp_path, sorted(paths)


def _run_l1(plugin: CStructurePlugin, tmp_path: Path, files: dict[str, str]) -> AnalysisResult:
    project_path, file_list = _make_project(tmp_path, files)
    ctx = AnalysisContext("proj1", project_path, Language.C, file_list)
    result = plugin.analyze_structure(context=ctx)
    assert result is not None
    return result


class TestCFiles:
    def test_cfile_nodes(self, plugin: CStructurePlugin, tmp_path: Path) -> None:
        result = _run_l1(plugin, tmp_path, {
            "src/math.c": "int add(int a, int b){return a+b;}",
            "src/math.h": "int add(int, int);",
        })
        cfiles = {n.fqn for n in result.nodes if n.label == "CFile"}
        assert cfiles == {"proj1::c_file/src/math.c", "proj1::c_file/src/math.h"}

    def test_mapped_to_and_metadata(self, plugin: CStructurePlugin, tmp_path: Path) -> None:
        result = _run_l1(plugin, tmp_path, {"src/math.c": "int x;"})
        mapped = [e for e in result.edges if e.edge_type == "MAPPED_TO" and "c_file" in e.source_fqn]
        assert mapped and mapped[0].properties["rule"] == "single_file"
        assert "file_fqns" in result.metadata
        assert result.metadata["file_fqns"]["src/math.c"] == "proj1::c_file/src/math.c"

    def test_file_node_language(self, plugin: CStructurePlugin, tmp_path: Path) -> None:
        result = _run_l1(plugin, tmp_path, {"src/math.c": "int x;"})
        files = [n for n in result.nodes if n.label == "File"]
        assert files[0].properties["language"] == "c"


class TestSkips:
    def test_skips_python(self, plugin: CStructurePlugin, tmp_path: Path) -> None:
        ctx = AnalysisContext("proj1", tmp_path, Language.PYTHON, [])
        assert plugin.analyze_structure(context=ctx) is None
