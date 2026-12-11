"""Unit tests for L3 C Metrics Plugin."""

from __future__ import annotations

from pathlib import Path

import pytest
from ai_council_plugins.context import AnalysisContext, AnalysisResult, Language
from ai_council_plugins.l1_structure.c import CStructurePlugin
from ai_council_plugins.l3_metrics.c import CMetricsPlugin


@pytest.fixture
def l1_plugin() -> CStructurePlugin:
    return CStructurePlugin()


@pytest.fixture
def l3_plugin() -> CMetricsPlugin:
    return CMetricsPlugin()


def _make_project(tmp_path: Path, files: dict[str, str]) -> tuple[Path, list[Path]]:
    paths = []
    for rel, content in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content)
        paths.append(p)
    return tmp_path, sorted(paths)


def _run(l1_plugin, l3_plugin, tmp_path, files) -> AnalysisResult:
    project_path, file_list = _make_project(tmp_path, files)
    ctx_l1 = AnalysisContext("proj1", project_path, Language.C, file_list)
    l1 = l1_plugin.analyze_structure(context=ctx_l1)
    ctx_l3 = AnalysisContext(
        "proj1", project_path, Language.C, file_list,
        previous_results={"L1_structure": l1},
    )
    l3 = l3_plugin.compute_metrics(context=ctx_l3)
    assert l3 is not None
    return l3


SAMPLE = """\
struct Point { int x; int y; };
typedef struct { int a; int b; } Pair;
enum Color { RED, GREEN, BLUE };
union Value { int i; float f; };

int add(int a, int b) {
    if (a > 0 && b > 0) {
        return a + b;
    }
    return 0;
}

static void helper(void) {}
"""


class TestRecords:
    def test_struct_union_enum_as_class(self, l1_plugin, l3_plugin, tmp_path: Path) -> None:
        result = _run(l1_plugin, l3_plugin, tmp_path, {"src/m.c": SAMPLE})
        classes = {n.properties["name"]: n for n in result.nodes if n.label == "Class"}
        assert {"Point", "Color", "Value"} <= set(classes)
        assert classes["Point"].properties["is_struct"] is True
        assert classes["Color"].properties["is_enum"] is True
        assert classes["Value"].properties["is_union"] is True

    def test_typedef_struct_named(self, l1_plugin, l3_plugin, tmp_path: Path) -> None:
        result = _run(l1_plugin, l3_plugin, tmp_path, {"src/m.c": SAMPLE})
        names = {n.properties["name"] for n in result.nodes if n.label == "Class"}
        assert "Pair" in names

    def test_struct_public_attributes(self, l1_plugin, l3_plugin, tmp_path: Path) -> None:
        result = _run(l1_plugin, l3_plugin, tmp_path, {"src/m.c": SAMPLE})
        point = next(n for n in result.nodes if n.label == "Class" and n.properties["name"] == "Point")
        assert point.properties["public_attributes_count"] == 2  # x, y (struct = public)

    def test_a_record_is_a_class_where_it_is_defined_not_where_it_is_named(
        self, l1_plugin, l3_plugin, tmp_path: Path,
    ) -> None:
        """Found 2026-09-24: `struct list;` and `typedef struct list list_t;` each made a Class of their own
        file, and a struct defined in the declaration of a variable made none."""
        result = _run(l1_plugin, l3_plugin, tmp_path, {
            "src/list.h": "struct list {\n    int n;\n    struct list *next;\n};\n",
            "src/use.c": (
                '#include "list.h"\nstruct list;\ntypedef struct list list_t;\n'
                "struct point {\n    int x;\n} origin;\n"
            ),
        })

        classes = {n.fqn.split("/", 1)[1]: n.properties for n in result.nodes if n.label == "Class"}
        assert set(classes) == {"src/list.h.list", "src/use.c.point"}
        assert classes["src/list.h.list"]["public_attributes_count"] == 2

    def test_a_struct_whose_head_carries_a_macro(self, l1_plugin, l3_plugin, tmp_path: Path) -> None:
        result = _run(l1_plugin, l3_plugin, tmp_path, {
            "src/p.h": "struct API_EXPORT point {\n    int x;\n    int y;\n};\n",
        })

        classes = {n.properties["name"]: n.properties for n in result.nodes if n.label == "Class"}
        assert set(classes) == {"point"}
        assert classes["point"]["public_attributes_count"] == 2
        assert not [n for n in result.nodes if n.label == "Function"]

    def test_class_fqn_file_scoped(self, l1_plugin, l3_plugin, tmp_path: Path) -> None:
        result = _run(l1_plugin, l3_plugin, tmp_path, {"src/m.c": SAMPLE})
        point = next(n for n in result.nodes if n.label == "Class" and n.properties["name"] == "Point")
        assert point.fqn == "proj1::c_class/src/m.c.Point"
        assert point.properties["language"] == "c"


class TestFunctions:
    def test_function_metrics(self, l1_plugin, l3_plugin, tmp_path: Path) -> None:
        result = _run(l1_plugin, l3_plugin, tmp_path, {"src/m.c": SAMPLE})
        add = next(n for n in result.nodes if n.label == "Function" and n.properties["name"] == "add")
        assert add.properties["cyclomatic_complexity"] == 3  # base + if + &&
        assert add.properties["params_count"] == 2
        assert add.properties["is_method"] is False

    def test_static_function(self, l1_plugin, l3_plugin, tmp_path: Path) -> None:
        result = _run(l1_plugin, l3_plugin, tmp_path, {"src/m.c": SAMPLE})
        helper = next(n for n in result.nodes if n.label == "Function" and n.properties["name"] == "helper")
        assert helper.properties["is_static"] is True

    def test_defines_edge(self, l1_plugin, l3_plugin, tmp_path: Path) -> None:
        result = _run(l1_plugin, l3_plugin, tmp_path, {"src/m.c": SAMPLE})
        defines = [e for e in result.edges if e.edge_type == "DEFINES"]
        assert any("c_function/src/m.c.add" in e.target_fqn for e in defines)


class TestIncludeGuard:
    def test_structs_inside_include_guard(self, l1_plugin, l3_plugin, tmp_path: Path) -> None:
        guarded = (
            "#ifndef LIST_H\n#define LIST_H\n"
            "struct Node { int value; struct Node *next; };\n"
            "int list_sum(const struct Node *head);\n"
            "#endif\n"
        )
        result = _run(l1_plugin, l3_plugin, tmp_path, {"include/list.h": guarded})
        names = {n.properties["name"] for n in result.nodes if n.label == "Class"}
        assert "Node" in names


class TestSkips:
    def test_skips_python(self, l3_plugin, tmp_path: Path) -> None:
        ctx = AnalysisContext("proj1", tmp_path, Language.PYTHON, [])
        assert l3_plugin.compute_metrics(context=ctx) is None
