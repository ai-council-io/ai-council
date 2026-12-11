"""Unit tests for L2 C++ Dependency Plugin."""

from __future__ import annotations

from pathlib import Path

import pytest
from ai_council_plugins.context import AnalysisContext, AnalysisResult, Language
from ai_council_plugins.l1_structure.cpp import CppStructurePlugin
from ai_council_plugins.l2_dependencies.cpp import CppDependencyPlugin


@pytest.fixture
def l1_plugin() -> CppStructurePlugin:
    return CppStructurePlugin()


@pytest.fixture
def l2_plugin() -> CppDependencyPlugin:
    return CppDependencyPlugin()


def _make_project(tmp_path: Path, files: dict[str, str]) -> tuple[Path, list[Path]]:
    paths = []
    for rel, content in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content)
        paths.append(p)
    return tmp_path, sorted(paths)


def _run(l1_plugin, l2_plugin, tmp_path, files) -> AnalysisResult:
    project_path, file_list = _make_project(tmp_path, files)
    ctx_l1 = AnalysisContext("proj1", project_path, Language.CPP, file_list)
    l1 = l1_plugin.analyze_structure(context=ctx_l1)
    ctx_l2 = AnalysisContext(
        "proj1", project_path, Language.CPP, file_list,
        previous_results={"L1_structure": l1},
    )
    l2 = l2_plugin.analyze_dependencies(context=ctx_l2)
    assert l2 is not None
    return l2


class TestIncludes:
    def test_internal_include(self, l1_plugin, l2_plugin, tmp_path: Path) -> None:
        l2 = _run(l1_plugin, l2_plugin, tmp_path, {
            "src/util.h": "namespace Util { int helper(); }",
            "src/main.cpp": '#include "util.h"\nnamespace App { void run(){} }',
        })
        imports = [e for e in l2.edges if e.edge_type == "IMPORTS"]
        internal = [e for e in imports if not e.properties["is_external"]]
        assert any(e.target_fqn == "proj1::cpp_file/src/util.h" for e in internal)

    def test_system_include_external(self, l1_plugin, l2_plugin, tmp_path: Path) -> None:
        l2 = _run(l1_plugin, l2_plugin, tmp_path, {
            "src/main.cpp": "#include <vector>\nint main(){return 0;}",
        })
        imports = [e for e in l2.edges if e.edge_type == "IMPORTS"]
        assert imports and imports[0].properties["is_external"] is True
        assert imports[0].properties["is_system"] is True

    def test_namespace_depends_on(self, l1_plugin, l2_plugin, tmp_path: Path) -> None:
        l2 = _run(l1_plugin, l2_plugin, tmp_path, {
            "src/util.h": "namespace Util { int helper(); }",
            "src/main.cpp": '#include "util.h"\nnamespace App { void run(){} }',
        })
        deps = [e for e in l2.edges if e.edge_type == "DEPENDS_ON"]
        assert any(
            e.source_fqn.endswith("cpp_namespace/App")
            and e.target_fqn.endswith("cpp_namespace/Util")
            for e in deps
        )


class TestSkips:
    def test_skips_python(self, l2_plugin, tmp_path: Path) -> None:
        ctx = AnalysisContext("proj1", tmp_path, Language.PYTHON, [])
        assert l2_plugin.analyze_dependencies(context=ctx) is None
