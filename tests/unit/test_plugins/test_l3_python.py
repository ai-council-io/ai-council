"""Unit tests for L3 Python Metrics Plugin."""

from __future__ import annotations

from pathlib import Path

import pytest
from ai_council_plugins.context import AnalysisContext, AnalysisResult, Language
from ai_council_plugins.l1_structure.python import PythonStructurePlugin
from ai_council_plugins.l3_metrics.python import PythonMetricsPlugin


@pytest.fixture
def l1_plugin() -> PythonStructurePlugin:
    return PythonStructurePlugin()


@pytest.fixture
def l3_plugin() -> PythonMetricsPlugin:
    return PythonMetricsPlugin()


def _make_project(tmp_path: Path, files: dict[str, str]) -> tuple[Path, list[Path]]:
    paths = []
    for rel, content in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content)
        paths.append(p)
    return tmp_path, sorted(paths)


def _run_l1_l3(
    l1_plugin: PythonStructurePlugin,
    l3_plugin: PythonMetricsPlugin,
    tmp_path: Path,
    files: dict[str, str],
    project_id: str = "proj1",
) -> tuple[AnalysisResult, AnalysisResult]:
    project_path, file_list = _make_project(tmp_path, files)
    ctx_l1 = AnalysisContext(project_id, project_path, Language.PYTHON, file_list)
    l1_result = l1_plugin.analyze_structure(context=ctx_l1)
    assert l1_result is not None

    ctx_l3 = AnalysisContext(
        project_id, project_path, Language.PYTHON, file_list,
        previous_results={"L1_structure": l1_result},
    )
    l3_result = l3_plugin.compute_metrics(context=ctx_l3)
    assert l3_result is not None
    return l1_result, l3_result


class TestClassDetection:
    def test_simple_class(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/models.py": "class User:\n    pass\n",
        })
        classes = [n for n in l3.nodes if n.label == "Class"]
        assert len(classes) == 1
        assert classes[0].fqn == "proj1::python_class/pkg.models.User"
        assert classes[0].properties["name"] == "User"
        assert classes[0].properties["language"] == "python"

    def test_multiple_classes(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/models.py": "class User:\n    pass\n\nclass Book:\n    pass\n",
        })
        classes = [n for n in l3.nodes if n.label == "Class"]
        assert len(classes) == 2
        names = {c.properties["name"] for c in classes}
        assert names == {"User", "Book"}

    def test_class_fqn_format(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/sub/__init__.py": "",
            "pkg/sub/models.py": "class Order:\n    pass\n",
        })
        classes = [n for n in l3.nodes if n.label == "Class"]
        assert len(classes) == 1
        assert classes[0].fqn == "proj1::python_class/pkg.sub.models.Order"


class TestFunctionDetection:
    def test_top_level_function(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/utils.py": "def helper(x: int) -> str:\n    return str(x)\n",
        })
        funcs = [n for n in l3.nodes if n.label == "Function"]
        assert len(funcs) == 1
        assert funcs[0].fqn == "proj1::python_function/pkg.utils.helper"
        assert funcs[0].properties["is_method"] is False

    def test_method_detection(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/service.py": (
                "class Service:\n"
                "    def process(self) -> None:\n"
                "        pass\n"
            ),
        })
        funcs = [n for n in l3.nodes if n.label == "Function"]
        assert len(funcs) == 1
        assert funcs[0].fqn == "proj1::python_function/pkg.service.Service.process"
        assert funcs[0].properties["is_method"] is True

    def test_async_function(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/handler.py": "async def handle():\n    pass\n",
        })
        funcs = [n for n in l3.nodes if n.label == "Function"]
        assert len(funcs) == 1
        assert funcs[0].properties["is_async"] is True

    def test_static_method(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/service.py": (
                "class Service:\n"
                "    @staticmethod\n"
                "    def create() -> None:\n"
                "        pass\n"
            ),
        })
        funcs = [n for n in l3.nodes if n.label == "Function"]
        assert len(funcs) == 1
        assert funcs[0].properties["is_static"] is True

    def test_private_function(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/utils.py": "def _helper():\n    pass\n",
        })
        funcs = [n for n in l3.nodes if n.label == "Function"]
        assert funcs[0].properties["is_private"] is True

    def test_dunder_not_private(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/service.py": (
                "class S:\n"
                "    def __init__(self):\n"
                "        pass\n"
            ),
        })
        funcs = [n for n in l3.nodes if n.label == "Function"]
        assert funcs[0].properties["is_private"] is False

    def test_name_mangled_is_private(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        """`__secret` is name-mangled — Python's own "private"; only `__x__` is a public dunder.

        The old rule read "starts with `__`" as public, so every mangled method was asked for a
        docstring by L6 and counted as public API by L8.
        """
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/service.py": (
                "class S:\n"
                "    def __secret(self):\n"
                "        pass\n"
            ),
        })
        funcs = [n for n in l3.nodes if n.label == "Function"]
        assert funcs[0].properties["is_private"] is True


class TestEdges:
    def test_defines_class(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/models.py": "class User:\n    pass\n",
        })
        defines = [e for e in l3.edges if e.edge_type == "DEFINES"]
        assert len(defines) == 1
        assert defines[0].source_fqn == "proj1::file/pkg/models.py"
        assert defines[0].target_fqn == "proj1::python_class/pkg.models.User"

    def test_defines_top_level_function(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/utils.py": "def helper():\n    pass\n",
        })
        defines = [e for e in l3.edges if e.edge_type == "DEFINES"]
        assert len(defines) == 1
        assert "python_function" in defines[0].target_fqn

    def test_has_method(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/service.py": (
                "class Service:\n"
                "    def run(self) -> None:\n"
                "        pass\n"
                "    def stop(self) -> None:\n"
                "        pass\n"
            ),
        })
        has_method = [e for e in l3.edges if e.edge_type == "HAS_METHOD"]
        assert len(has_method) == 2
        assert all(e.source_fqn == "proj1::python_class/pkg.service.Service" for e in has_method)

    def test_inherits(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/models.py": (
                "class Animal:\n"
                "    pass\n"
                "\n"
                "class Dog(Animal):\n"
                "    pass\n"
            ),
        })
        inherits = [e for e in l3.edges if e.edge_type == "INHERITS"]
        assert len(inherits) == 1
        assert inherits[0].source_fqn == "proj1::python_class/pkg.models.Dog"
        assert inherits[0].target_fqn == "proj1::python_class/pkg.models.Animal"

    def test_implements_abc(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/ports.py": (
                "from abc import ABC, abstractmethod\n"
                "\n"
                "class Repository(ABC):\n"
                "    @abstractmethod\n"
                "    def save(self) -> None: ...\n"
            ),
            "pkg/impl.py": (
                "from pkg.ports import Repository\n"
                "\n"
                "class InMemoryRepo(Repository):\n"
                "    def save(self) -> None:\n"
                "        pass\n"
            ),
        })
        # Repository inherits ABC → IMPLEMENTS edge to external ABC
        implements = [e for e in l3.edges if e.edge_type == "IMPLEMENTS"]
        assert any(
            e.source_fqn == "proj1::python_class/pkg.ports.Repository"
            and e.target_fqn == "external::python_class/abc.ABC"
            for e in implements
        )
        # InMemoryRepo inherits Repository → INHERITS
        inherits = [e for e in l3.edges if e.edge_type == "INHERITS"]
        assert any(
            e.source_fqn == "proj1::python_class/pkg.impl.InMemoryRepo"
            and e.target_fqn == "proj1::python_class/pkg.ports.Repository"
            for e in inherits
        )


class TestAbstractAndEnum:
    def test_abc_is_abstract(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/ports.py": (
                "from abc import ABC, abstractmethod\n"
                "\n"
                "class Repository(ABC):\n"
                "    @abstractmethod\n"
                "    def save(self) -> None: ...\n"
            ),
        })
        classes = [n for n in l3.nodes if n.label == "Class"]
        assert classes[0].properties["is_abstract"] is True

    def test_abstractmethod_marks_abstract(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/ports.py": (
                "from abc import abstractmethod\n"
                "\n"
                "class Base:\n"
                "    @abstractmethod\n"
                "    def do(self) -> None: ...\n"
            ),
        })
        classes = [n for n in l3.nodes if n.label == "Class"]
        assert classes[0].properties["is_abstract"] is True

    def test_concrete_not_abstract(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/models.py": "class User:\n    pass\n",
        })
        classes = [n for n in l3.nodes if n.label == "Class"]
        assert classes[0].properties["is_abstract"] is False

    def test_enum_detection(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/enums.py": (
                "from enum import Enum\n"
                "\n"
                "class Color(Enum):\n"
                "    RED = 1\n"
                "    GREEN = 2\n"
            ),
        })
        classes = [n for n in l3.nodes if n.label == "Class"]
        assert classes[0].properties["is_enum"] is True


class TestMetrics:
    def test_params_count(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/utils.py": "def calc(a: int, b: int, c: float) -> float:\n    return a + b + c\n",
        })
        funcs = [n for n in l3.nodes if n.label == "Function"]
        assert funcs[0].properties["params_count"] == 3

    def test_method_params_exclude_self(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/service.py": (
                "class S:\n"
                "    def run(self, x: int) -> None:\n"
                "        pass\n"
            ),
        })
        funcs = [n for n in l3.nodes if n.label == "Function"]
        assert funcs[0].properties["params_count"] == 1

    def test_loc(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        code = "def long_func():\n    a = 1\n    b = 2\n    c = 3\n    return a + b + c\n"
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/utils.py": code,
        })
        funcs = [n for n in l3.nodes if n.label == "Function"]
        assert funcs[0].properties["loc"] == 5

    def test_cyclomatic_complexity_simple(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/utils.py": "def simple():\n    return 1\n",
        })
        funcs = [n for n in l3.nodes if n.label == "Function"]
        assert funcs[0].properties["cyclomatic_complexity"] == 1

    def test_cyclomatic_complexity_branches(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        code = (
            "def branchy(x):\n"
            "    if x > 0:\n"
            "        return 1\n"
            "    elif x < 0:\n"
            "        return -1\n"
            "    else:\n"
            "        return 0\n"
        )
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/utils.py": code,
        })
        funcs = [n for n in l3.nodes if n.label == "Function"]
        assert funcs[0].properties["cyclomatic_complexity"] >= 3

    def test_cognitive_complexity_nested(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        code = (
            "def nested(items):\n"
            "    for item in items:\n"        # +1
            "        if item > 0:\n"           # +1 + 1(nesting)
            "            for sub in item:\n"   # +1 + 2(nesting)
            "                pass\n"
        )
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/utils.py": code,
        })
        funcs = [n for n in l3.nodes if n.label == "Function"]
        assert funcs[0].properties["cognitive_complexity"] >= 3

    def test_class_methods_count(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/service.py": (
                "class S:\n"
                "    def a(self): pass\n"
                "    def b(self): pass\n"
                "    def c(self): pass\n"
            ),
        })
        classes = [n for n in l3.nodes if n.label == "Class"]
        assert classes[0].properties["methods_count"] == 3

    def test_class_complexity_avg(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/service.py": (
                "class S:\n"
                "    def simple(self):\n"
                "        return 1\n"
                "    def branchy(self, x):\n"
                "        if x > 0:\n"
                "            return 1\n"
                "        return 0\n"
            ),
        })
        classes = [n for n in l3.nodes if n.label == "Class"]
        assert classes[0].properties["complexity_avg"] > 0

    def test_signature(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/utils.py": "def calc(a: int, b: int) -> float:\n    return a + b\n",
        })
        funcs = [n for n in l3.nodes if n.label == "Function"]
        assert "calc" in funcs[0].properties["signature"]
        assert "int" in funcs[0].properties["signature"]
        assert "float" in funcs[0].properties["signature"]


class TestSkipNonPython:
    def test_skip_typescript(
        self, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        ctx = AnalysisContext("proj1", tmp_path, Language.TYPESCRIPT, [])
        result = l3_plugin.compute_metrics(context=ctx)
        assert result is None


class TestPackageMetrics:
    def test_package_num_classes(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/models.py": "class A:\n    pass\n\nclass B:\n    pass\n",
            "pkg/utils.py": "def helper(): pass\n",
        })
        pkg_nodes = [n for n in l3.nodes if n.label == "PythonPackage"]
        assert len(pkg_nodes) >= 1
        pkg = next(n for n in pkg_nodes if "num_classes" in n.properties)
        assert pkg.properties["num_classes"] == 2
        assert pkg.properties["num_functions"] == 1

    def test_package_abstractness(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/models.py": (
                "from abc import ABC, abstractmethod\n"
                "\n"
                "class Base(ABC):\n"
                "    @abstractmethod\n"
                "    def do(self): ...\n"
                "\n"
                "class Impl:\n"
                "    def do(self): pass\n"
            ),
        })
        pkg_nodes = [n for n in l3.nodes if n.label == "PythonPackage"]
        pkg = next(n for n in pkg_nodes if n.properties.get("num_classes", 0) > 0)
        assert pkg.properties["abstractness"] == 0.5

    def test_a_package_with_no_classes_omits_abstractness(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        """Absence, not zero — and OMITTED, not null.

        `abstract / total` has no value when there are no classes, and `0.0` claims "fully
        concrete", a verdict a package of pure functions never earned. It is omitted rather
        than set to None because `stringify_properties` renders None as the STRING "null",
        which every reader coerces back to 0.0 — the absence would arrive as the verdict it
        replaces.

        This is the half that matters for the product: 1 511 of 4 546 stored zeros were
        packages with no classes, and together with the instability default they put 1 370
        packages at D = 1.0, the worst architectural verdict there is, produced by two
        missing inputs rather than by anything in the code.
        """
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/helpers.py": "def one():\n    return 1\n\n\ndef two():\n    return 2\n",
        })
        pkg_nodes = [n for n in l3.nodes if n.label == "PythonPackage"]
        pkg = next(n for n in pkg_nodes if n.properties.get("num_classes") == 0)

        assert "abstractness" not in pkg.properties, (
            "a package of pure functions is not 'fully concrete' — it is unmeasured"
        )
        assert pkg.properties["num_functions"] == 2, "the measurable facts still travel"

    def test_a_package_whose_classes_are_all_concrete_records_a_real_zero(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        """Positive control, and the reason the guard is `num_classes > 0` and not `truthy`.

        "no classes" and "classes, none of them abstract" are DIFFERENT facts. The second is
        a real, measured zero and must survive: a fix that omitted both would look correct
        against the test above and would delete the product's only way of saying "this
        package is entirely concrete, and we checked".
        """
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/models.py": (
                "class One:\n"
                "    def do(self): pass\n"
                "\n"
                "class Two:\n"
                "    def do(self): pass\n"
            ),
        })
        pkg_nodes = [n for n in l3.nodes if n.label == "PythonPackage"]
        pkg = next(n for n in pkg_nodes if n.properties.get("num_classes", 0) > 0)

        assert pkg.properties["abstractness"] == 0.0
        assert "abstractness" in pkg.properties


class TestAttributeCallResolution:
    """Tests for self.attr.method() and module.function() CALLS resolution."""

    def test_self_attr_method_via_annotation(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        """self.client.upload_audio() → CALLS edge when type is from annotation."""
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/service.py": (
                "class Client:\n"
                "    def upload_audio(self, data): pass\n"
                "\n"
                "class Processor:\n"
                "    def __init__(self, client: Client):\n"
                "        self.client = client\n"
                "\n"
                "    def process(self):\n"
                "        self.client.upload_audio(b'data')\n"
            ),
        })
        calls = [e for e in l3.edges if e.edge_type == "CALLS"]
        target_fqns = {e.target_fqn for e in calls}
        assert "proj1::python_function/pkg.service.Client.upload_audio" in target_fqns

    def test_self_attr_method_via_instantiation(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        """self.client = Client() → type inference from instantiation."""
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/service.py": (
                "class Client:\n"
                "    def fetch(self): pass\n"
                "\n"
                "class Service:\n"
                "    def __init__(self):\n"
                "        self.client = Client()\n"
                "\n"
                "    def run(self):\n"
                "        self.client.fetch()\n"
            ),
        })
        calls = [e for e in l3.edges if e.edge_type == "CALLS"]
        # Service.run → Client.fetch
        assert any(
            e.source_fqn == "proj1::python_function/pkg.service.Service.run"
            and e.target_fqn == "proj1::python_function/pkg.service.Client.fetch"
            for e in calls
        )

    def test_self_attr_method_via_annotated_assign(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        """self.client: Client = ... → type from annotated assignment."""
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/service.py": (
                "class Client:\n"
                "    def connect(self): pass\n"
                "\n"
                "class Handler:\n"
                "    def __init__(self):\n"
                "        self.client: Client = Client()\n"
                "\n"
                "    def handle(self):\n"
                "        self.client.connect()\n"
            ),
        })
        calls = [e for e in l3.edges if e.edge_type == "CALLS"]
        target_fqns = {e.target_fqn for e in calls}
        assert "proj1::python_function/pkg.service.Client.connect" in target_fqns

    def test_unresolvable_attr_no_edge(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        """Unknown obj.method() → no CALLS edge (graceful fallback)."""
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/service.py": (
                "class Service:\n"
                "    def __init__(self):\n"
                "        self.unknown = get_something()\n"
                "\n"
                "    def run(self):\n"
                "        self.unknown.do_stuff()\n"
            ),
        })
        calls = [e for e in l3.edges if e.edge_type == "CALLS"]
        # No CALLS edges should be created for unresolvable attribute calls
        assert not any(
            "do_stuff" in e.target_fqn for e in calls
        )

    def test_module_function_call(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        """import utils; utils.helper() → CALLS edge via import resolution."""
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/utils.py": "def helper(): pass\n",
            "pkg/main.py": (
                "from pkg import utils\n"
                "\n"
                "def run():\n"
                "    utils.helper()\n"
            ),
        })
        calls = [e for e in l3.edges if e.edge_type == "CALLS"]
        assert any(
            e.source_fqn == "proj1::python_function/pkg.main.run"
            and e.target_fqn == "proj1::python_function/pkg.utils.helper"
            for e in calls
        )


class TestSameServicePreference:
    """Tests for same-service preference in cross-service call resolution."""

    def test_resolve_call_same_service_preference(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        """Two services with identical clients/users/client.py — CALLS edge resolves to caller's service."""
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            # Service "logic" with its own clients/users/client.py
            "logic/__init__.py": "",
            "logic/src/__init__.py": "",
            "logic/src/clients/__init__.py": "",
            "logic/src/clients/users/__init__.py": "",
            "logic/src/clients/users/client.py": (
                "def get_account(user_id):\n"
                "    return {'id': user_id}\n"
            ),
            "logic/src/handlers/__init__.py": "",
            "logic/src/handlers/report.py": (
                "from logic.src.clients.users import client as user_client\n"
                "\n"
                "def generate_report(user_id):\n"
                "    user_client.get_account(user_id)\n"
            ),
            # Service "billing" with identical clients/users/client.py
            "billing/__init__.py": "",
            "billing/src/__init__.py": "",
            "billing/src/clients/__init__.py": "",
            "billing/src/clients/users/__init__.py": "",
            "billing/src/clients/users/client.py": (
                "def get_account(user_id):\n"
                "    return {'id': user_id}\n"
            ),
        })
        calls = [e for e in l3.edges if e.edge_type == "CALLS"]
        report_calls = [
            e for e in calls
            if "report.generate_report" in e.source_fqn
        ]
        # The call from logic's generate_report should resolve to logic's get_account,
        # not billing's get_account
        assert len(report_calls) >= 1
        for call in report_calls:
            if "get_account" in call.target_fqn:
                assert "/logic." in call.target_fqn, (
                    f"Expected call to resolve to logic service, got: {call.target_fqn}"
                )

    def test_resolve_call_ambiguous_no_service_prefix(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        """Simple project (no monorepo) — falls back to first match without error."""
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/utils.py": "def helper(): pass\n",
            "pkg/main.py": (
                "from pkg import utils\n"
                "\n"
                "def run():\n"
                "    utils.helper()\n"
            ),
        })
        calls = [e for e in l3.edges if e.edge_type == "CALLS"]
        assert any(
            "helper" in e.target_fqn
            for e in calls
        )

    def test_resolve_imported_function_same_service(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        """Direct imported function call resolves to same-service in monorepo."""
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            # Service "svc_a" with a helper
            "svc_a/__init__.py": "",
            "svc_a/src/__init__.py": "",
            "svc_a/src/lib/__init__.py": "",
            "svc_a/src/lib/utils.py": "def compute(): pass\n",
            "svc_a/src/main.py": (
                "from svc_a.src.lib.utils import compute\n"
                "\n"
                "def run():\n"
                "    compute()\n"
            ),
            # Service "svc_b" with same-named function
            "svc_b/__init__.py": "",
            "svc_b/src/__init__.py": "",
            "svc_b/src/lib/__init__.py": "",
            "svc_b/src/lib/utils.py": "def compute(): pass\n",
        })
        calls = [e for e in l3.edges if e.edge_type == "CALLS"]
        svc_a_calls = [
            e for e in calls if "svc_a" in e.source_fqn
        ]
        for call in svc_a_calls:
            if "compute" in call.target_fqn:
                assert "/svc_a." in call.target_fqn, (
                    f"Expected call to resolve to svc_a, got: {call.target_fqn}"
                )


class TestConventionHTTPMatching:
    """Tests for convention-based HTTP client target hint and dynamic REST matching."""

    def test_extract_client_target_hint(self) -> None:
        """Unit test for _extract_client_target_hint with various paths."""
        from ai_council_plugins.l3_metrics.communication import _extract_client_target_hint

        assert _extract_client_target_hint("logic.src.clients.billing.client") == "billing"
        assert _extract_client_target_hint("logic.src.clients.users.api") == "users"
        assert _extract_client_target_hint("api.routes.handler") == ""
        assert _extract_client_target_hint("svc.src.clients.file_collector") == "file_collector"
        assert _extract_client_target_hint("clients.billing") == "billing"  # Matches at start too

    def test_dynamic_rest_with_hint_creates_routes_to(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        """Two services: logic (clients/billing with httpx.post) + billing (FastAPI) → ROUTES_TO."""
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            # logic service — HTTP client under clients/billing/
            "logic/src/__init__.py": "",
            "logic/src/clients/__init__.py": "",
            "logic/src/clients/billing/__init__.py": "",
            "logic/src/clients/billing/client.py": (
                "import httpx\n"
                "\n"
                "async def create_invoice(data):\n"
                "    url = f'http://{HOST}:{PORT}/api/invoices'\n"
                "    async with httpx.AsyncClient() as client:\n"
                "        return await client.post(url, json=data)\n"
            ),
            # billing service — FastAPI inbound endpoint
            "billing/src/__init__.py": "",
            "billing/src/api/__init__.py": "",
            "billing/src/api/routes.py": (
                "from fastapi import APIRouter\n"
                "\n"
                "router = APIRouter()\n"
                "\n"
                "@router.post('/api/invoices')\n"
                "async def create_invoice(data: dict):\n"
                "    return {'status': 'created'}\n"
            ),
        })
        routes_to = [e for e in l3.edges if e.edge_type == "ROUTES_TO"]
        assert len(routes_to) >= 1
        # Should route from logic's outbound to billing's inbound
        for rt in routes_to:
            assert "logic" in rt.source_fqn
            assert "billing" in rt.target_fqn
            assert rt.properties["confidence"] == 0.6

    def test_dynamic_rest_without_hint_no_match(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        """Dynamic REST call outside clients/ convention → no ROUTES_TO (backward compat)."""
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "svc/src/__init__.py": "",
            "svc/src/utils/__init__.py": "",
            "svc/src/utils/notifier.py": (
                "import httpx\n"
                "\n"
                "async def send_webhook(url, payload):\n"
                "    async with httpx.AsyncClient() as client:\n"
                "        return await client.post(url, json=payload)\n"
            ),
            # Another service with a REST endpoint
            "other/src/__init__.py": "",
            "other/src/api/__init__.py": "",
            "other/src/api/routes.py": (
                "from fastapi import APIRouter\n"
                "\n"
                "router = APIRouter()\n"
                "\n"
                "@router.post('/webhook')\n"
                "async def handle_webhook(data: dict):\n"
                "    return {'ok': True}\n"
            ),
        })
        routes_to = [e for e in l3.edges if e.edge_type == "ROUTES_TO"]
        # No match expected: dynamic URL without clients/ convention
        assert routes_to == []


class TestL3WithoutL1:
    """Tests for running L3 independently (no L1 in previous_results)."""

    def test_l3_without_l1_produces_valid_results(
        self, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        """L3 must work when L1 result is not available (partial re-analysis)."""
        project_path, file_list = _make_project(tmp_path, {
            "pkg/__init__.py": "",
            "pkg/models.py": "class User:\n    name: str\n",
            "pkg/utils.py": "def helper(): pass\n",
        })
        ctx = AnalysisContext(
            "proj1", project_path, Language.PYTHON, file_list,
            previous_results={},  # No L1 — simulates partial re-run
        )
        result = l3_plugin.compute_metrics(context=ctx)

        assert result is not None
        classes = [n for n in result.nodes if n.label == "Class"]
        assert len(classes) == 1
        assert classes[0].properties["name"] == "User"

        functions = [n for n in result.nodes if n.label == "Function"]
        assert any(f.properties["name"] == "helper" for f in functions)

        # Package metrics should also work via build_python_fqn_maps fallback
        pkg_nodes = [n for n in result.nodes if n.label == "PythonPackage"]
        assert len(pkg_nodes) >= 1

    def test_l3_with_empty_l1_metadata(
        self, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        """L3 handles L1 result with empty metadata (e.g. loaded from Neo4j)."""
        project_path, file_list = _make_project(tmp_path, {
            "pkg/__init__.py": "",
            "pkg/service.py": "class Service:\n    def run(self): pass\n",
        })
        # Simulate L1 result loaded from Neo4j — has nodes but empty metadata
        fake_l1 = AnalysisResult(
            layer="L1_structure", language=Language.PYTHON,
            metadata={},  # No module_fqns/package_fqns
        )
        ctx = AnalysisContext(
            "proj1", project_path, Language.PYTHON, file_list,
            previous_results={"L1_structure": fake_l1},
        )
        result = l3_plugin.compute_metrics(context=ctx)
        assert result is not None
        classes = [n for n in result.nodes if n.label == "Class"]
        assert len(classes) == 1


class TestBuildSrcLayoutAliasesMonorepo:
    """Tests for _build_src_layout_aliases handling monorepo paths."""

    def test_monorepo_aliases(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        """Monorepo paths like logic.src.X should create aliases for X."""
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "logic/__init__.py": "",
            "logic/src/__init__.py": "",
            "logic/src/app/__init__.py": "",
            "logic/src/app/main.py": "def start(): pass\n",
        })
        # If aliases work correctly, the module should be found
        funcs = [n for n in l3.nodes if n.label == "Function"]
        assert any("start" in f.properties.get("name", "") for f in funcs)


class TestStateMachineExtraction:
    """Tests for python-statemachine DSL extraction."""

    def test_basic_state_machine(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        """Extract states and transitions from a simple state machine."""
        code = (
            "from statemachine import StateMachine, State\n"
            "\n"
            "class TrafficLight(StateMachine):\n"
            "    green = State(initial=True)\n"
            "    yellow = State()\n"
            "    red = State()\n"
            "\n"
            "    cycle = green.to(yellow) | yellow.to(red) | red.to(green)\n"
            "\n"
            "    def on_enter_yellow(self):\n"
            "        pass\n"
        )
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/sm.py": code,
        })
        classes = [n for n in l3.nodes if n.label == "Class"]
        sm = next(c for c in classes if c.properties["name"] == "TrafficLight")
        assert sm.properties.get("is_state_machine") is True

        import json
        flow = json.loads(sm.properties["state_machine_flow"])
        state_names = {s["name"] for s in flow["states"]}
        assert state_names == {"green", "yellow", "red"}
        assert any(s.get("initial") for s in flow["states"])

        transitions = flow["transitions"]
        assert len(transitions) == 3
        pairs = {(t["source"], t["target"]) for t in transitions}
        assert ("green", "yellow") in pairs
        assert ("yellow", "red") in pairs
        assert ("red", "green") in pairs

    def test_state_machine_with_conditions(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        """Extract cond/unless kwargs from transitions."""
        code = (
            "from statemachine import StateMachine, State\n"
            "\n"
            "class CallProcessor(StateMachine):\n"
            "    start = State(initial=True)\n"
            "    summary = State()\n"
            "    finalize = State(final=True)\n"
            "\n"
            "    go = start.to(summary, cond=is_qualifying) | start.to(finalize, unless=is_qualifying)\n"
        )
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/sm.py": code,
        })
        classes = [n for n in l3.nodes if n.label == "Class"]
        sm = next(c for c in classes if c.properties["name"] == "CallProcessor")

        import json
        flow = json.loads(sm.properties["state_machine_flow"])
        # Check final state
        final_states = [s for s in flow["states"] if s.get("final")]
        assert len(final_states) == 1
        assert final_states[0]["name"] == "finalize"
        # Check conditions
        transitions = flow["transitions"]
        cond_trans = [t for t in transitions if t.get("cond")]
        assert len(cond_trans) == 1
        assert cond_trans[0]["cond"] == "is_qualifying"
        unless_trans = [t for t in transitions if t.get("unless")]
        assert len(unless_trans) == 1
        assert unless_trans[0]["unless"] == "is_qualifying"

    def test_non_state_machine_class_ignored(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        """Regular classes do not get state machine properties."""
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/models.py": "class User:\n    pass\n",
        })
        classes = [n for n in l3.nodes if n.label == "Class"]
        assert classes[0].properties.get("is_state_machine") is None
        assert "state_machine_flow" not in classes[0].properties

    def test_state_machine_with_final_states(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        """Multiple final states are extracted correctly."""
        code = (
            "from statemachine import StateMachine, State\n"
            "\n"
            "class Workflow(StateMachine):\n"
            "    start = State(initial=True)\n"
            "    success = State(final=True)\n"
            "    error = State(final=True)\n"
            "\n"
            "    complete = start.to(success)\n"
            "    fail = start.to(error)\n"
        )
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "pkg/__init__.py": "",
            "pkg/sm.py": code,
        })
        classes = [n for n in l3.nodes if n.label == "Class"]
        sm = next(c for c in classes if c.properties["name"] == "Workflow")

        import json
        flow = json.loads(sm.properties["state_machine_flow"])
        final_names = {s["name"] for s in flow["states"] if s.get("final")}
        assert final_names == {"success", "error"}


# ---------------------------------------------------------------------------
# _effective_loc tests
# ---------------------------------------------------------------------------


class TestEffectiveLoc:
    """Tests for _effective_loc — effective LOC counting."""

    def test_simple_function(self):
        """Plain function: all code lines count, blank lines don't."""
        from ai_council_plugins.l3_metrics.python import _effective_loc
        source = (
            "def foo():\n"
            "    x = 1\n"
            "    y = 2\n"
            "\n"
            "    return x + y\n"
        )
        import ast
        tree = ast.parse(source)
        node = tree.body[0]
        # 4 code lines (def, x=1, y=2, return), 1 blank
        assert _effective_loc(source, 1, 5, node) == 4

    def test_function_with_docstring(self):
        """Docstring lines must be excluded from LOC."""
        from ai_council_plugins.l3_metrics.python import _effective_loc
        source = (
            'def foo():\n'
            '    """This is a docstring.\n'
            '\n'
            '    Multi-line.\n'
            '    """\n'
            '    x = 1\n'
            '    return x\n'
        )
        import ast
        tree = ast.parse(source)
        node = tree.body[0]
        # Lines: def(1), docstring(4 lines: 2-5), x=1(6), return(7)
        # Effective: def + x + return = 3
        assert _effective_loc(source, 1, 7, node) == 3

    def test_function_with_comments(self):
        """Comment-only lines must be excluded."""
        from ai_council_plugins.l3_metrics.python import _effective_loc
        source = (
            "def foo():\n"
            "    # comment\n"
            "    x = 1\n"
            "    # another comment\n"
            "    return x\n"
        )
        import ast
        tree = ast.parse(source)
        node = tree.body[0]
        # def + x + return = 3, 2 comments excluded
        assert _effective_loc(source, 1, 5, node) == 3

    def test_real_world_function_with_large_docstring(self):
        """Simulates get_completed_layers: 32 span lines, 9-line docstring."""
        from ai_council_plugins.l3_metrics.python import _effective_loc
        source = (
            'async def get_completed_layers(project_id: str) -> list[str]:\n'
            '    """Query Neo4j for layers that already have a LayerMetadata node.\n'
            '\n'
            '    Used on retry to skip layers that were already stored successfully,\n'
            '    avoiding re-computation and re-storage of completed work.\n'
            '\n'
            '    Returns:\n'
            '        List of layer keys (e.g. ["L1_structure", "L2_dependencies"])\n'
            '        that have data stored in Neo4j for this project.\n'
            '    """\n'
            '    host, port = settings.graph_service_host.rsplit(":", 1)\n'
            '    channel = Channel(host=host, port=int(port))\n'
            '    try:\n'
            '        stub = GraphServiceStub(channel)\n'
            '        resp = await stub.query(QueryRequest(\n'
            '            cypher="""\n'
            '                MATCH (n:LayerMetadata {project_id: $pid})\n'
            '                RETURN n.layer AS layer\n'
            '            """,\n'
            '            parameters={"pid": project_id},\n'
            '            project_id=project_id,\n'
            '        ))\n'
            '        return [\n'
            '            dict(r.values).get("layer", "")\n'
            '            for r in resp.records\n'
            '            if dict(r.values).get("layer")\n'
            '        ]\n'
            '    except Exception:\n'
            '        logger.warning("Failed to query completed layers for %s", project_id)\n'
            '        return []\n'
            '    finally:\n'
            '        channel.close()\n'
        )
        import ast
        tree = ast.parse(source)
        node = tree.body[0]
        # Total span: 32 lines. Docstring: 9 lines (2-10). Blank inside docstring: 2.
        # Code lines: def + 22 code lines = 23. NOT 32.
        loc = _effective_loc(source, 1, 32, node)
        assert loc < 30, f"Expected < 30 but got {loc}"
        assert loc == 23, f"Expected 23 but got {loc}"

    def test_without_node_no_docstring_exclusion(self):
        """Without AST node, docstrings are counted as code (fallback)."""
        from ai_council_plugins.l3_metrics.python import _effective_loc
        source = (
            'def foo():\n'
            '    """docstring"""\n'
            '    return 1\n'
        )
        # Without node: docstring line counts as code
        assert _effective_loc(source, 1, 3) == 3

    def test_integration_loc_in_l3_output(
        self, tmp_path, l1_plugin, l3_plugin,
    ):
        """L3 should report effective LOC (excluding docstrings) in Function nodes."""
        source = (
            'class Base: pass\n'
            '\n'
            'class Foo(Base):\n'
            '    """A class with a docstring.\n'
            '\n'
            '    This is a multi-line docstring.\n'
            '    """\n'
            '    def bar(self):\n'
            '        """Method docstring.\n'
            '\n'
            '        Also multi-line.\n'
            '        """\n'
            '        x = 1\n'
            '        y = 2\n'
            '        return x + y\n'
        )
        project_path, files = _make_project(tmp_path, {"mod.py": source})
        ctx = AnalysisContext(
            project_id="test", project_path=project_path,
            files=files, language=Language.PYTHON,
        )
        l1 = l1_plugin.analyze_structure(ctx)
        ctx.previous_results["L1_structure"] = l1
        l3 = l3_plugin.compute_metrics(ctx)

        func_bar = next(
            n for n in l3.nodes if n.label == "Function" and n.properties["name"] == "bar"
        )
        # bar: span is 8 lines (8-15), docstring is 4 lines (9-12)
        # effective: def + x + y + return = 4
        assert func_bar.properties["loc"] == 4, (
            f"Expected LOC=4 but got {func_bar.properties['loc']}"
        )


# ---------------------------------------------------------------------------
# L3 enrichment: decorators, base_names, public_attributes_count, is_accessor
# ---------------------------------------------------------------------------


class TestClassDecorators:
    def test_dataclass_decorator(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "mod.py": (
                "from dataclasses import dataclass\n"
                "@dataclass\n"
                "class Config:\n"
                "    host: str\n"
                "    port: int\n"
            ),
        })
        cls = next(n for n in l3.nodes if n.label == "Class")
        import json
        decorators = json.loads(cls.properties["decorators"])
        assert "dataclass" in decorators

    def test_dataclass_with_args(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "mod.py": (
                "from dataclasses import dataclass\n"
                "@dataclass(frozen=True)\n"
                "class Config:\n"
                "    host: str\n"
            ),
        })
        cls = next(n for n in l3.nodes if n.label == "Class")
        import json
        decorators = json.loads(cls.properties["decorators"])
        assert "dataclass" in decorators

    def test_dotted_decorator(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "mod.py": (
                "import attr\n"
                "@attr.s\n"
                "class Config:\n"
                "    host = attr.ib()\n"
            ),
        })
        cls = next(n for n in l3.nodes if n.label == "Class")
        import json
        decorators = json.loads(cls.properties["decorators"])
        assert "attr.s" in decorators

    def test_no_decorators(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "mod.py": "class Plain:\n    pass\n",
        })
        cls = next(n for n in l3.nodes if n.label == "Class")
        import json
        decorators = json.loads(cls.properties["decorators"])
        assert decorators == []


class TestClassBaseNames:
    def test_pydantic_basemodel(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "mod.py": "class Config(BaseModel):\n    host: str\n",
        })
        cls = next(n for n in l3.nodes if n.label == "Class")
        import json
        base_names = json.loads(cls.properties["base_names"])
        assert "BaseModel" in base_names

    def test_typeddict(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "mod.py": "class Params(TypedDict):\n    x: int\n",
        })
        cls = next(n for n in l3.nodes if n.label == "Class")
        import json
        base_names = json.loads(cls.properties["base_names"])
        assert "TypedDict" in base_names

    def test_no_bases(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "mod.py": "class Plain:\n    pass\n",
        })
        cls = next(n for n in l3.nodes if n.label == "Class")
        import json
        base_names = json.loads(cls.properties["base_names"])
        assert base_names == []


class TestPublicAttributesCount:
    def test_class_level_attrs(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "mod.py": (
                "class Config:\n"
                "    host: str = 'localhost'\n"
                "    port: int = 8080\n"
                "    _secret: str = 'hidden'\n"
            ),
        })
        cls = next(n for n in l3.nodes if n.label == "Class")
        assert cls.properties["public_attributes_count"] == 2

    def test_init_attrs(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "mod.py": (
                "class User:\n"
                "    def __init__(self):\n"
                "        self.name = ''\n"
                "        self.age = 0\n"
                "        self._id = None\n"
            ),
        })
        cls = next(n for n in l3.nodes if n.label == "Class")
        assert cls.properties["public_attributes_count"] == 2

    def test_no_public_attrs(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "mod.py": (
                "class Internal:\n"
                "    _x: int = 0\n"
                "    def __init__(self):\n"
                "        self._y = 1\n"
            ),
        })
        cls = next(n for n in l3.nodes if n.label == "Class")
        assert cls.properties["public_attributes_count"] == 0


class TestIsAccessor:
    def test_property_is_accessor(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "mod.py": (
                "class Foo:\n"
                "    @property\n"
                "    def name(self):\n"
                "        return self._name\n"
            ),
        })
        func = next(n for n in l3.nodes if n.label == "Function" and n.properties["name"] == "name")
        assert func.properties["is_accessor"] is True

    def test_setter_is_accessor(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "mod.py": (
                "class Foo:\n"
                "    @property\n"
                "    def name(self):\n"
                "        return self._name\n"
                "    @name.setter\n"
                "    def name(self, value):\n"
                "        self._name = value\n"
            ),
        })
        funcs = [n for n in l3.nodes if n.label == "Function" and n.properties["name"] == "name"]
        assert all(f.properties["is_accessor"] for f in funcs)

    def test_normal_method_not_accessor(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "mod.py": (
                "class Foo:\n"
                "    def process(self):\n"
                "        return self.x + 1\n"
            ),
        })
        func = next(n for n in l3.nodes if n.label == "Function" and n.properties["name"] == "process")
        assert func.properties["is_accessor"] is False

    def test_trivial_getter(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "mod.py": (
                "class Foo:\n"
                "    def get_name(self):\n"
                "        return self._name\n"
            ),
        })
        func = next(n for n in l3.nodes if n.label == "Function" and n.properties["name"] == "get_name")
        assert func.properties["is_accessor"] is True

    def test_trivial_setter(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "mod.py": (
                "class Foo:\n"
                "    def set_name(self, value):\n"
                "        self._name = value\n"
            ),
        })
        func = next(n for n in l3.nodes if n.label == "Function" and n.properties["name"] == "set_name")
        assert func.properties["is_accessor"] is True

    def test_standalone_function_not_accessor(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "mod.py": "def get_config():\n    return {}\n",
        })
        func = next(n for n in l3.nodes if n.label == "Function")
        assert func.properties["is_accessor"] is False


# ---------------------------------------------------------------------------
# _file_effective_loc + File node effective_loc in L3 output
# ---------------------------------------------------------------------------


class TestFileEffectiveLoc:
    """Tests for _file_effective_loc — whole-file effective LOC counting."""

    def test_excludes_blanks_and_comments(self) -> None:
        import ast

        from ai_council_plugins.l3_metrics.python import _file_effective_loc
        source = (
            "import os\n"
            "\n"
            "# A comment\n"
            "x = 1\n"
            "\n"
            "y = 2\n"
        )
        tree = ast.parse(source)
        assert _file_effective_loc(source, tree) == 3  # import, x, y

    def test_excludes_module_docstring(self) -> None:
        import ast

        from ai_council_plugins.l3_metrics.python import _file_effective_loc
        source = (
            '"""Module docstring."""\n'
            "import os\n"
            "x = 1\n"
        )
        tree = ast.parse(source)
        assert _file_effective_loc(source, tree) == 2  # import, x

    def test_excludes_all_docstrings(self) -> None:
        import ast

        from ai_council_plugins.l3_metrics.python import _file_effective_loc
        source = (
            '"""Module docstring.\n'
            '\n'
            'Multi-line.\n'
            '"""\n'
            "import os\n"
            "\n"
            "class Foo:\n"
            '    """Class docstring."""\n'
            "    def bar(self):\n"
            '        """Method docstring."""\n'
            "        return 1\n"
        )
        tree = ast.parse(source)
        # Effective: import, class Foo:, def bar(self):, return 1 = 4
        assert _file_effective_loc(source, tree) == 4

    def test_multiline_class_docstring(self) -> None:
        import ast

        from ai_council_plugins.l3_metrics.python import _file_effective_loc
        source = (
            "class Foo:\n"
            '    """Multi\n'
            "    line\n"
            '    docstring."""\n'
            "    x = 1\n"
        )
        tree = ast.parse(source)
        assert _file_effective_loc(source, tree) == 2  # class Foo:, x = 1

    def test_empty_file(self) -> None:
        import ast

        from ai_council_plugins.l3_metrics.python import _file_effective_loc
        assert _file_effective_loc("", ast.parse("")) == 0

    def test_ifexp_body_not_subscriptable(self) -> None:
        """IfExp has .body as a single node, not a list — must not crash."""
        import ast

        from ai_council_plugins.l3_metrics.python import _file_effective_loc
        source = "x = d[key] if cond else default\n"
        tree = ast.parse(source)
        assert _file_effective_loc(source, tree) == 1

    def test_integration_file_node_in_l3(
        self, l1_plugin: PythonStructurePlugin, l3_plugin: PythonMetricsPlugin, tmp_path: Path,
    ) -> None:
        """L3 output should include File nodes with effective_loc."""
        source = (
            '"""Module docstring."""\n'
            "# comment\n"
            "\n"
            "import os\n"
            "\n"
            "class Foo:\n"
            '    """Class doc."""\n'
            "    def bar(self):\n"
            "        return 1\n"
        )
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "mod.py": source,
        })
        file_nodes = [n for n in l3.nodes if n.label == "File"]
        assert len(file_nodes) == 1
        assert "effective_loc" in file_nodes[0].properties
        # Effective: import, class Foo:, def bar, return 1 = 4
        assert file_nodes[0].properties["effective_loc"] == 4
        assert "path" in file_nodes[0].properties
        assert file_nodes[0].properties["path"] == "mod.py"
