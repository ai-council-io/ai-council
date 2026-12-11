"""Unit tests for L3 PHP Metrics Plugin."""

from __future__ import annotations

from pathlib import Path

import pytest
from ai_council_plugins.context import AnalysisContext, Language
from ai_council_plugins.l1_structure.php import PHPStructurePlugin
from ai_council_plugins.l3_metrics._identity import file_suffix
from ai_council_plugins.l3_metrics.php import PHPMetricsPlugin


@pytest.fixture
def l1_plugin() -> PHPStructurePlugin:
    return PHPStructurePlugin()


@pytest.fixture
def l3_plugin() -> PHPMetricsPlugin:
    return PHPMetricsPlugin()


def _make_project(tmp_path: Path, files: dict[str, str]) -> tuple[Path, list[Path]]:
    paths = []
    for rel, content in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content)
        paths.append(p)
    return tmp_path, sorted(paths)


def _run_l1_l3(
    l1_plugin: PHPStructurePlugin,
    l3_plugin: PHPMetricsPlugin,
    tmp_path: Path,
    files: dict[str, str],
    project_id: str = "proj1",
) -> tuple:
    project_path, file_list = _make_project(tmp_path, files)
    ctx_l1 = AnalysisContext(project_id, project_path, Language.PHP, file_list)
    l1_result = l1_plugin.analyze_structure(context=ctx_l1)
    assert l1_result is not None

    ctx_l3 = AnalysisContext(
        project_id, project_path, Language.PHP, file_list,
        previous_results={"L1_structure": l1_result},
    )
    l3_result = l3_plugin.compute_metrics(context=ctx_l3)
    assert l3_result is not None
    return l1_result, l3_result


SIMPLE_CLASS = """\
<?php
declare(strict_types=1);
namespace App\\Model;

class User
{
    public function __construct(
        public readonly int $id,
        public readonly string $name,
    ) {}

    public function getName(): string
    {
        return $this->name;
    }
}
"""

INTERFACE_FILE = """\
<?php
declare(strict_types=1);
namespace App\\Port;

use App\\Model\\User;

interface UserRepositoryInterface
{
    public function findById(int $id): ?User;
    public function save(User $user): void;
}
"""

IMPL_FILE = """\
<?php
declare(strict_types=1);
namespace App\\Infra;

use App\\Model\\User;
use App\\Port\\UserRepositoryInterface;

class InMemoryUserRepository implements UserRepositoryInterface
{
    private array $users = [];

    public function findById(int $id): ?User
    {
        return $this->users[$id] ?? null;
    }

    public function save(User $user): void
    {
        $this->users[$user->id] = $user;
    }
}
"""

COMPLEX_METHOD = """\
<?php
declare(strict_types=1);
namespace App\\Service;

class Calculator
{
    public function calculate(int $x, int $y, string $op): int
    {
        if ($x < 0 || $y < 0) {
            throw new \\InvalidArgumentException("Negative");
        }
        if ($op === 'add') {
            return $x + $y;
        } elseif ($op === 'sub') {
            return $x - $y;
        } elseif ($op === 'mul') {
            return $x * $y;
        } else {
            throw new \\InvalidArgumentException("Unknown op");
        }
    }
}
"""

ABSTRACT_CLASS = """\
<?php
declare(strict_types=1);
namespace App\\Base;

abstract class BaseService
{
    abstract public function execute(): void;

    public function log(string $msg): void
    {
        echo $msg;
    }
}
"""

EXTENDS_CLASS = """\
<?php
declare(strict_types=1);
namespace App\\Service;

use App\\Base\\BaseService;

class ConcreteService extends BaseService
{
    public function execute(): void
    {
        $this->log("done");
    }
}
"""


class TestClassDetection:
    def test_detects_class(
        self, l1_plugin: PHPStructurePlugin,
        l3_plugin: PHPMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "src/Model/User.php": SIMPLE_CLASS,
        })
        classes = [n for n in l3.nodes if n.label == "Class"]
        assert len(classes) == 1
        assert classes[0].properties["name"] == "User"
        assert classes[0].properties["language"] == "php"

    def test_detects_interface(
        self, l1_plugin: PHPStructurePlugin,
        l3_plugin: PHPMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "src/Model/User.php": SIMPLE_CLASS,
            "src/Port/UserRepositoryInterface.php": INTERFACE_FILE,
        })
        classes = [n for n in l3.nodes if n.label == "Class"]
        ifaces = [c for c in classes if c.properties["is_interface"]]
        assert len(ifaces) == 1
        assert ifaces[0].properties["name"] == "UserRepositoryInterface"
        assert ifaces[0].properties["is_abstract"] is True

    def test_detects_abstract_class(
        self, l1_plugin: PHPStructurePlugin,
        l3_plugin: PHPMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "src/Base/BaseService.php": ABSTRACT_CLASS,
        })
        classes = [n for n in l3.nodes if n.label == "Class"]
        assert len(classes) == 1
        assert classes[0].properties["is_abstract"] is True


class TestMethodDetection:
    def test_detects_methods(
        self, l1_plugin: PHPStructurePlugin,
        l3_plugin: PHPMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "src/Model/User.php": SIMPLE_CLASS,
        })
        functions = [n for n in l3.nodes if n.label == "Function"]
        assert len(functions) == 2  # __construct + getName
        names = {f.properties["name"] for f in functions}
        assert names == {"__construct", "getName"}

    def test_has_method_edges(
        self, l1_plugin: PHPStructurePlugin,
        l3_plugin: PHPMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "src/Model/User.php": SIMPLE_CLASS,
        })
        has_method = [e for e in l3.edges if e.edge_type == "HAS_METHOD"]
        assert len(has_method) == 2

    def test_methods_count_property(
        self, l1_plugin: PHPStructurePlugin,
        l3_plugin: PHPMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "src/Model/User.php": SIMPLE_CLASS,
        })
        cls = [n for n in l3.nodes if n.label == "Class"][0]
        assert cls.properties["methods_count"] == 2


class TestEdges:
    def test_defines_edge(
        self, l1_plugin: PHPStructurePlugin,
        l3_plugin: PHPMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "src/Model/User.php": SIMPLE_CLASS,
        })
        defines = [e for e in l3.edges if e.edge_type == "DEFINES"]
        # Two DEFINES edges: PHPFile → Class (logical) + File → Class (physical)
        assert len(defines) == 2
        logical = [e for e in defines if "::php_file/" in e.source_fqn]
        physical = [e for e in defines if "::file/" in e.source_fqn]
        assert len(logical) == 1
        assert len(physical) == 1
        assert "php_class" in logical[0].target_fqn
        assert "php_class" in physical[0].target_fqn

    def test_implements_edge(
        self, l1_plugin: PHPStructurePlugin,
        l3_plugin: PHPMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "src/Model/User.php": SIMPLE_CLASS,
            "src/Port/UserRepositoryInterface.php": INTERFACE_FILE,
            "src/Infra/InMemoryUserRepository.php": IMPL_FILE,
        })
        implements = [e for e in l3.edges if e.edge_type == "IMPLEMENTS"]
        assert len(implements) == 1
        assert "InMemoryUserRepository" in implements[0].source_fqn
        assert "UserRepositoryInterface" in implements[0].target_fqn

    def test_inherits_edge(
        self, l1_plugin: PHPStructurePlugin,
        l3_plugin: PHPMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "src/Base/BaseService.php": ABSTRACT_CLASS,
            "src/Service/ConcreteService.php": EXTENDS_CLASS,
        })
        inherits = [e for e in l3.edges if e.edge_type == "INHERITS"]
        assert len(inherits) == 1
        assert "ConcreteService" in inherits[0].source_fqn
        assert "BaseService" in inherits[0].target_fqn


class TestMetrics:
    def test_params_count(
        self, l1_plugin: PHPStructurePlugin,
        l3_plugin: PHPMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "src/Service/Calculator.php": COMPLEX_METHOD,
        })
        funcs = {f.properties["name"]: f for f in l3.nodes if f.label == "Function"}
        assert funcs["calculate"].properties["params_count"] == 3

    def test_cyclomatic_complexity(
        self, l1_plugin: PHPStructurePlugin,
        l3_plugin: PHPMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "src/Service/Calculator.php": COMPLEX_METHOD,
        })
        funcs = {f.properties["name"]: f for f in l3.nodes if f.label == "Function"}
        # if + || + if + elseif + elseif + else = base 1 + 5 control + 1 || = 7
        cc = funcs["calculate"].properties["cyclomatic_complexity"]
        assert cc >= 5  # At least 5 decision points

    def test_loc(
        self, l1_plugin: PHPStructurePlugin,
        l3_plugin: PHPMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "src/Model/User.php": SIMPLE_CLASS,
        })
        cls = [n for n in l3.nodes if n.label == "Class"][0]
        assert cls.properties["loc"] > 0

    def test_signature(
        self, l1_plugin: PHPStructurePlugin,
        l3_plugin: PHPMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "src/Model/User.php": SIMPLE_CLASS,
        })
        funcs = {f.properties["name"]: f for f in l3.nodes if f.label == "Function"}
        sig = funcs["getName"].properties["signature"]
        assert "getName" in sig
        assert "string" in sig


class TestFQNFormat:
    def test_class_fqn(
        self, l1_plugin: PHPStructurePlugin,
        l3_plugin: PHPMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "src/Model/User.php": SIMPLE_CLASS,
        })
        cls = [n for n in l3.nodes if n.label == "Class"][0]
        assert cls.fqn == "proj1::php_class/App.Model.User"

    def test_function_fqn(
        self, l1_plugin: PHPStructurePlugin,
        l3_plugin: PHPMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "src/Model/User.php": SIMPLE_CLASS,
        })
        funcs = {f.properties["name"]: f for f in l3.nodes if f.label == "Function"}
        assert funcs["getName"].fqn == "proj1::php_function/App.Model.User.getName"


class TestSkipsNonPHP:
    def test_skips_python(
        self, l3_plugin: PHPMetricsPlugin, tmp_path: Path,
    ) -> None:
        ctx = AnalysisContext("proj1", tmp_path, Language.PYTHON, [])
        result = l3_plugin.compute_metrics(context=ctx)
        assert result is None

    def test_error_without_l1(
        self, l3_plugin: PHPMetricsPlugin, tmp_path: Path,
    ) -> None:
        ctx = AnalysisContext("proj1", tmp_path, Language.PHP, [])
        result = l3_plugin.compute_metrics(context=ctx)
        assert result is not None
        assert len(result.errors) > 0


# ---------------------------------------------------------------------------
# L3 enrichment: decorators, base_names, public_attributes_count, is_accessor
# ---------------------------------------------------------------------------


class TestClassBaseNames:
    def test_extends(
        self, l1_plugin: PHPStructurePlugin, l3_plugin: PHPMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "src/Model.php": (
                "<?php\nnamespace App;\n"
                "class Base {}\n"
                "class Child extends Base {}\n"
            ),
        })
        import json
        cls = next(n for n in l3.nodes if n.label == "Class" and n.properties["name"] == "Child")
        base_names = json.loads(cls.properties["base_names"])
        assert "Base" in base_names

    def test_implements(
        self, l1_plugin: PHPStructurePlugin, l3_plugin: PHPMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "src/Model.php": (
                "<?php\nnamespace App;\n"
                "interface Storable { public function save(): void; }\n"
                "class User implements Storable { public function save(): void {} }\n"
            ),
        })
        import json
        cls = next(n for n in l3.nodes if n.label == "Class" and n.properties["name"] == "User")
        base_names = json.loads(cls.properties["base_names"])
        assert "Storable" in base_names

    def test_no_bases(
        self, l1_plugin: PHPStructurePlugin, l3_plugin: PHPMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "src/Model.php": "<?php\nnamespace App;\nclass Plain {}\n",
        })
        import json
        cls = next(n for n in l3.nodes if n.label == "Class")
        assert json.loads(cls.properties["base_names"]) == []


class TestPublicAttributesCount:
    def test_public_properties(
        self, l1_plugin: PHPStructurePlugin, l3_plugin: PHPMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "src/Model.php": (
                "<?php\nnamespace App;\n"
                "class User {\n"
                "    public string $name = '';\n"
                "    public int $age = 0;\n"
                "    private int $id = 0;\n"
                "}\n"
            ),
        })
        cls = next(n for n in l3.nodes if n.label == "Class")
        assert cls.properties["public_attributes_count"] == 2

    def test_no_public_properties(
        self, l1_plugin: PHPStructurePlugin, l3_plugin: PHPMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "src/Model.php": (
                "<?php\nnamespace App;\n"
                "class Internal {\n"
                "    private int $x = 0;\n"
                "    protected int $y = 0;\n"
                "}\n"
            ),
        })
        cls = next(n for n in l3.nodes if n.label == "Class")
        assert cls.properties["public_attributes_count"] == 0

    def test_constructor_promotion(
        self, l1_plugin: PHPStructurePlugin, l3_plugin: PHPMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "src/Model.php": (
                "<?php\nnamespace App;\n"
                "class Config {\n"
                "    public function __construct(\n"
                "        public string $host = 'localhost',\n"
                "        public int $port = 8080,\n"
                "        private string $secret = '',\n"
                "    ) {}\n"
                "}\n"
            ),
        })
        cls = next(n for n in l3.nodes if n.label == "Class")
        assert cls.properties["public_attributes_count"] == 2


class TestIsAccessor:
    def test_getter_is_accessor(
        self, l1_plugin: PHPStructurePlugin, l3_plugin: PHPMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "src/Model.php": (
                "<?php\nnamespace App;\n"
                "class Foo {\n"
                "    private string $name;\n"
                "    public function getName(): string { return $this->name; }\n"
                "}\n"
            ),
        })
        func = next(
            n for n in l3.nodes
            if n.label == "Function" and n.properties["name"] == "getName"
        )
        assert func.properties["is_accessor"] is True

    def test_setter_is_accessor(
        self, l1_plugin: PHPStructurePlugin, l3_plugin: PHPMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "src/Model.php": (
                "<?php\nnamespace App;\n"
                "class Foo {\n"
                "    private string $name;\n"
                "    public function setName(string $v): void { $this->name = $v; }\n"
                "}\n"
            ),
        })
        func = next(
            n for n in l3.nodes
            if n.label == "Function" and n.properties["name"] == "setName"
        )
        assert func.properties["is_accessor"] is True

    def test_regular_method_not_accessor(
        self, l1_plugin: PHPStructurePlugin, l3_plugin: PHPMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "src/Model.php": (
                "<?php\nnamespace App;\n"
                "class Service {\n"
                "    public function process(): void { echo 'work'; }\n"
                "}\n"
            ),
        })
        func = next(
            n for n in l3.nodes
            if n.label == "Function" and n.properties["name"] == "process"
        )
        assert func.properties["is_accessor"] is False

    def test_magic_get_is_accessor(
        self, l1_plugin: PHPStructurePlugin, l3_plugin: PHPMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "src/Model.php": (
                "<?php\nnamespace App;\n"
                "class Magic {\n"
                "    public function __get($name) { return $this->data[$name]; }\n"
                "}\n"
            ),
        })
        func = next(
            n for n in l3.nodes
            if n.label == "Function" and n.properties["name"] == "__get"
        )
        assert func.properties["is_accessor"] is True


class TestDecorators:
    def test_no_attributes(
        self, l1_plugin: PHPStructurePlugin, l3_plugin: PHPMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "src/Model.php": "<?php\nnamespace App;\nclass Plain {}\n",
        })
        import json
        cls = next(n for n in l3.nodes if n.label == "Class")
        assert json.loads(cls.properties["decorators"]) == []


# ---------------------------------------------------------------------------
# File-level effective_loc in L3 output
# ---------------------------------------------------------------------------


class TestFileEffectiveLoc:
    def test_file_node_has_effective_loc(
        self, l1_plugin: PHPStructurePlugin,
        l3_plugin: PHPMetricsPlugin, tmp_path: Path,
    ) -> None:
        source = (
            "<?php\n"
            "// A comment\n"
            "\n"
            "namespace App;\n"
            "\n"
            "class Foo {\n"
            "    /** PHPDoc */\n"
            "    public function bar(): void {}\n"
            "}\n"
        )
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "src/Foo.php": source,
        })
        file_nodes = [n for n in l3.nodes if n.label == "File"]
        assert len(file_nodes) == 1
        eloc = file_nodes[0].properties["effective_loc"]
        # Effective: <?php, namespace, class Foo, public function, closing brace
        # Blank lines and comment lines excluded
        assert eloc > 0
        assert eloc < 9  # raw is 9, effective should be less


class TestEveryDeclarationIsANode:
    """A free function, a class inside `namespace X { }` or under an `if` is code the graph must hold.

    Measured 2026-09-24 on the first 3 000 PHP files of each local corpus: huge-crm 941 free functions
    beside 4 178 methods, big-crm 539 beside 1 181 — none had a node, so no call could reach
    them and none of theirs was counted.
    """

    def test_a_free_function_is_a_node_its_file_defines(
        self, l1_plugin: PHPStructurePlugin, l3_plugin: PHPMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "src/fns.php": "<?php\nnamespace App\\Util;\n\nfunction fmt(string $s): string\n{\n    return $s;\n}\n",
        })

        functions = {n.fqn: n.properties for n in l3.nodes if n.label == "Function"}
        fqn = "proj1::php_function/App.Util.fmt"
        assert functions[fqn]["is_method"] is False
        assert (functions[fqn]["start_line"], functions[fqn]["params_count"]) == (4, 1)
        defines = {(e.source_fqn, e.target_fqn) for e in l3.edges if e.edge_type == "DEFINES"}
        assert ("proj1::file/src/fns.php", fqn) in defines

    def test_a_global_function_and_a_conditionally_defined_one(
        self, l1_plugin: PHPStructurePlugin, l3_plugin: PHPMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "lib.php": "<?php\nfunction a() {}\nif (!function_exists('b')) {\n    function b() {}\n}\n",
        })

        functions = {n.fqn for n in l3.nodes if n.label == "Function"}
        lib = file_suffix("lib.php")  # the global namespace: an entity of its file
        assert {f"proj1::php_function/a{lib}", f"proj1::php_function/b{lib}"} <= functions

    def test_braced_namespaces_give_each_declaration_its_own(
        self, l1_plugin: PHPStructurePlugin, l3_plugin: PHPMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "src/two.php": (
                "<?php\nnamespace A {\n    class K {}\n}\nnamespace B {\n    class K {}\n    function f() {}\n}\n"
            ),
        })

        declared = {n.fqn for n in l3.nodes if n.label in ("Class", "Function")}
        assert {"proj1::php_class/A.K", "proj1::php_class/B.K", "proj1::php_function/B.f"} <= declared

    def test_a_class_declared_under_an_if(
        self, l1_plugin: PHPStructurePlugin, l3_plugin: PHPMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "src/compat.php": (
                "<?php\nnamespace App;\nif (!class_exists('App\\\\Legacy')) {\n"
                "    class Legacy {\n        function run() {}\n    }\n}\n"
            ),
        })

        declared = {n.fqn for n in l3.nodes if n.label in ("Class", "Function")}
        assert {"proj1::php_class/App.Legacy", "proj1::php_function/App.Legacy.run"} <= declared


class TestBaseClassesByPhpsNameRules:
    def test_extends_a_class_of_the_current_namespace_not_one_found_elsewhere(
        self, l1_plugin: PHPStructurePlugin, l3_plugin: PHPMetricsPlugin, tmp_path: Path,
    ) -> None:
        """`extends Fmt` in namespace App is `App\\Fmt`: PHP never looks a class up by its short name."""
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "src/Other/Fmt.php": "<?php\nnamespace Other;\nclass Fmt {}\n",
            "src/Svc.php": "<?php\nnamespace App;\nclass Svc extends Fmt {}\n",
        })

        assert [e for e in l3.edges if e.edge_type == "INHERITS"] == []

    def test_a_fully_qualified_and_a_group_imported_base(
        self, l1_plugin: PHPStructurePlugin, l3_plugin: PHPMetricsPlugin, tmp_path: Path,
    ) -> None:
        _, l3 = _run_l1_l3(l1_plugin, l3_plugin, tmp_path, {
            "src/Base/A.php": "<?php\nnamespace Base;\nclass A {}\ninterface I {}\n",
            "src/One.php": "<?php\nnamespace App;\nclass One extends \\Base\\A {}\n",
            "src/Two.php": "<?php\nnamespace App;\nuse Base\\{A, I as J};\nclass Two extends A implements J {}\n",
        })

        pairs = {(e.edge_type, e.source_fqn.rsplit("/", 1)[1], e.target_fqn.rsplit("/", 1)[1]) for e in l3.edges
                 if e.edge_type in ("INHERITS", "IMPLEMENTS")}
        assert pairs == {("INHERITS", "App.One", "Base.A"), ("INHERITS", "App.Two", "Base.A"),
                         ("IMPLEMENTS", "App.Two", "Base.I")}
