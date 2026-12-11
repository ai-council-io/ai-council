"""CALLS for PHP: an edge only where PHP's own name rules name one method or function (ADR-158).

Every case runs the real L1 + L3 over PHP the engine accepts. A control is a shape where guessing — a
class found by its short name in another namespace, a parent's method where a trait's wins, a
variable typed by its first assignment, `$this` inside an anonymous class — would draw an edge the
program does not have.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ai_council_plugins.l3_metrics._identity import file_suffix
from ai_council_plugins.runner import run_analysis

if TYPE_CHECKING:
    from pathlib import Path

    from ai_council_plugins.context import AnalysisResult


def _l3(tmp_path: Path, files: dict[str, str]) -> AnalysisResult:
    for rel, source in files.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding="utf-8")
    return run_analysis(tmp_path, "p", ["php"], layers=["L1", "L3"])["L3_metrics"]


def _short(fqn: str) -> str:
    return fqn.split("::", 1)[1].split("/", 1)[1]


def _edges(l3: AnalysisResult, edge_type: str = "CALLS") -> set[tuple[str, str]]:
    return {(_short(e.source_fqn), _short(e.target_fqn)) for e in l3.edges if e.edge_type == edge_type}


def _calls(tmp_path: Path, files: dict[str, str]) -> set[tuple[str, str]]:
    return _edges(_l3(tmp_path, files))


def _unresolved(l3: AnalysisResult) -> dict[str, int]:
    return l3.metadata["calls"]["unresolved"]


class TestTheCallersClass:
    def test_this_calls_a_method_of_its_class(self, tmp_path: Path) -> None:
        source = (
            "<?php\nnamespace App;\n\nclass A {\n    public function a() {\n        $this->b();\n    }\n"
            "    public function b() {}\n}\n"
        )
        l3 = _l3(tmp_path, {"src/A.php": source})

        (edge,) = [e for e in l3.edges if e.edge_type == "CALLS"]
        assert (_short(edge.source_fqn), _short(edge.target_fqn)) == ("App.A.a", "App.A.b")
        assert edge.properties == {"line": 6, "resolution": "this", "confidence": 1.0}

    def test_method_names_are_case_insensitive(self, tmp_path: Path) -> None:
        source = "<?php\nnamespace App;\nclass A {\n    function a() { $this->DoIt(); }\n    function doIt() {}\n}\n"

        assert _calls(tmp_path, {"src/A.php": source}) == {("App.A.a", "App.A.doIt")}

    def test_an_inherited_method_and_parent(self, tmp_path: Path) -> None:
        files = {
            "src/Base.php": "<?php\nnamespace App;\nclass Base {\n    function log() {}\n    function run() {}\n}\n",
            "src/Svc.php": (
                "<?php\nnamespace App;\nclass Svc extends Base {\n"
                "    function run() {\n        $this->log();\n        parent::run();\n    }\n}\n"
            ),
        }

        assert _calls(tmp_path, files) == {("App.Svc.run", "App.Base.log"), ("App.Svc.run", "App.Base.run")}

    def test_self_and_static_name_the_callers_class(self, tmp_path: Path) -> None:
        source = (
            "<?php\nnamespace App;\nclass A {\n    static function make() {}\n"
            "    function a() {\n        self::make();\n        static::make();\n    }\n}\n"
        )
        l3 = _l3(tmp_path, {"src/A.php": source})

        assert _edges(l3) == {("App.A.a", "App.A.make")}
        assert l3.metadata["calls"]["resolved"] == 2


class TestClassNames:
    def test_a_class_named_through_use_its_alias_and_its_full_name(self, tmp_path: Path) -> None:
        files = {
            "src/Util/Fmt.php": "<?php\nnamespace App\\Util;\nclass Fmt {\n    static function format() {}\n}\n",
            "src/Svc.php": (
                "<?php\nnamespace App;\nuse App\\Util\\Fmt;\nuse App\\Util\\Fmt as F;\n"
                "class Svc {\n    function run() {\n        Fmt::format();\n        F::format();\n"
                "        \\App\\Util\\Fmt::format();\n    }\n}\n"
            ),
        }
        l3 = _l3(tmp_path, files)

        assert _edges(l3) == {("App.Svc.run", "App.Util.Fmt.format")}
        assert l3.metadata["calls"]["resolved"] == 3

    def test_a_group_use_imports_each_class(self, tmp_path: Path) -> None:
        files = {
            "src/Util/Fmt.php": "<?php\nnamespace App\\Util;\nclass Fmt {\n    static function format() {}\n}\n",
            "src/Svc.php": (
                "<?php\nnamespace App;\nuse App\\Util\\{Fmt as F};\n"
                "class Svc {\n    function run() {\n        F::format();\n    }\n}\n"
            ),
        }

        assert _calls(tmp_path, files) == {("App.Svc.run", "App.Util.Fmt.format")}

    def test_an_unqualified_class_is_the_current_namespaces_not_one_found_elsewhere(self, tmp_path: Path) -> None:
        files = {
            "src/Other/Fmt.php": "<?php\nnamespace Other;\nclass Fmt {\n    static function format() {}\n}\n",
            "src/Svc.php": (
                "<?php\nnamespace App;\nclass Svc {\n    function run() {\n        Fmt::format();\n    }\n}\n"
            ),
        }
        l3 = _l3(tmp_path, files)

        assert _edges(l3) == set()
        assert _unresolved(l3) == {"library": 1}


class TestTypedReceivers:
    def test_a_typed_parameter_a_new_object_a_typed_property_and_a_promoted_one(self, tmp_path: Path) -> None:
        files = {
            "src/Repo.php": "<?php\nnamespace App;\nclass Repo {\n    function find() {}\n    function save() {}\n}\n",
            "src/Svc.php": (
                "<?php\nnamespace App;\nclass Svc {\n    private Repo $repo;\n"
                "    public function __construct(private ?Repo $other) {}\n"
                "    function run(Repo $r) {\n        $r->find();\n        $x = new Repo();\n        $x->save();\n"
                "        $this->repo->find();\n        $this->other?->save();\n"
                "        (new Repo())->find();\n    }\n}\n"
            ),
        }
        l3 = _l3(tmp_path, files)

        assert _edges(l3) == {("App.Svc.run", "App.Repo.find"), ("App.Svc.run", "App.Repo.save")}
        assert l3.metadata["calls"]["resolved"] == 5

    def test_a_variable_assigned_two_classes_is_not_typed(self, tmp_path: Path) -> None:
        source = (
            "<?php\nnamespace App;\nclass A {\n    function go() {}\n}\nclass B {\n    function go() {}\n}\n"
            "class Svc {\n    function run($flag) {\n        $x = new A();\n        if ($flag) {\n"
            "            $x = new B();\n"
            "        }\n        $x->go();\n    }\n}\n"
        )
        l3 = _l3(tmp_path, {"src/Svc.php": source})

        assert _edges(l3) == set()
        assert _unresolved(l3) == {"unknown_receiver": 1}

    def test_a_caught_exception_is_typed(self, tmp_path: Path) -> None:
        source = (
            "<?php\nnamespace App;\nclass Oops extends \\Exception {\n    function why() {}\n}\n"
            "class Svc {\n    function run() {\n        try {\n        } catch (Oops $e) {\n            $e->why();\n"
            "        }\n    }\n}\n"
        )

        assert _calls(tmp_path, {"src/Svc.php": source}) == {("App.Svc.run", "App.Oops.why")}

    def test_an_interface_typed_receiver_names_the_interface_method(self, tmp_path: Path) -> None:
        source = (
            "<?php\nnamespace App;\ninterface Store {\n    public function put();\n}\n"
            "class Svc {\n    function run(Store $s) {\n        $s->put();\n    }\n}\n"
        )

        assert _calls(tmp_path, {"src/Svc.php": source}) == {("App.Svc.run", "App.Store.put")}


class TestALibraryParent:
    def test_a_library_parent_is_asked_before_a_project_interface(self, tmp_path: Path) -> None:
        source = (
            "<?php\nnamespace App;\ninterface Task {\n    function done();\n}\n"
            "abstract class Job extends \\Vendor\\Base implements Task {\n    function go() {\n        $this->done();\n"
            "    }\n}\n"
        )
        l3 = _l3(tmp_path, {"src/Job.php": source})

        assert _edges(l3) == set()
        assert _unresolved(l3) == {"library": 1}

    def test_control_a_library_interface_leaves_the_project_interface_answering(self, tmp_path: Path) -> None:
        source = (
            "<?php\nnamespace App;\ninterface Task {\n    function done();\n}\n"
            "abstract class Job implements Task, \\Countable {\n    function go() {\n        $this->done();\n"
            "    }\n}\n"
        )

        assert _calls(tmp_path, {"src/Job.php": source}) == {("App.Job.go", "App.Task.done")}


class TestTraits:
    def test_a_trait_method_beats_the_parents(self, tmp_path: Path) -> None:
        source = (
            "<?php\nnamespace App;\ntrait Logs {\n    function log() {}\n}\nclass Base {\n    function log() {}\n}\n"
            "class Svc extends Base {\n    use Logs;\n    function run() {\n        $this->log();\n    }\n}\n"
        )
        l3 = _l3(tmp_path, {"src/Svc.php": source})

        assert _edges(l3) == {("App.Svc.run", "App.Logs.log")}
        assert _edges(l3, "USES_TRAIT") == {("App.Svc", "App.Logs")}

    def test_the_classs_own_method_beats_its_trait(self, tmp_path: Path) -> None:
        source = (
            "<?php\nnamespace App;\ntrait Logs {\n    function log() {}\n}\n"
            "class Svc {\n    use Logs;\n    function log() {}\n    function run() {\n        $this->log();\n    }\n}\n"
        )

        assert _calls(tmp_path, {"src/Svc.php": source}) == {("App.Svc.run", "App.Svc.log")}

    def test_insteadof_and_an_alias_choose_between_two_traits(self, tmp_path: Path) -> None:
        source = (
            "<?php\nnamespace App;\ntrait A {\n    function hello() {}\n}\ntrait B {\n    function hello() {}\n}\n"
            "class C {\n    use A, B {\n        A::hello insteadof B;\n        B::hello as helloB;\n    }\n"
            "    function run() {\n        $this->hello();\n        $this->helloB();\n    }\n}\n"
        )

        assert _calls(tmp_path, {"src/C.php": source}) == {("App.C.run", "App.A.hello"), ("App.C.run", "App.B.hello")}

    def test_two_traits_answering_one_name_name_neither(self, tmp_path: Path) -> None:
        source = (
            "<?php\nnamespace App;\ntrait A {\n    function hello() {}\n}\ntrait B {\n    function hello() {}\n}\n"
            "class C {\n    use A, B;\n    function run() {\n        $this->hello();\n    }\n}\n"
        )
        l3 = _l3(tmp_path, {"src/C.php": source})

        assert _edges(l3) == set()
        assert _unresolved(l3) == {"ambiguous": 1}

    def test_a_library_trait_may_answer_any_name_the_class_does_not_declare(self, tmp_path: Path) -> None:
        source = (
            "<?php\nnamespace App;\nuse Vendor\\Pkg\\Helpers;\nclass Base {\n    function help() {}\n}\n"
            "class Svc extends Base {\n    use Helpers;\n    function own() {}\n"
            "    function run() {\n        $this->help();\n        $this->own();\n    }\n}\n"
        )
        l3 = _l3(tmp_path, {"src/Svc.php": source})

        assert _edges(l3) == {("App.Svc.run", "App.Svc.own")}
        assert _unresolved(l3) == {"library": 1}

    def test_this_inside_a_trait(self, tmp_path: Path) -> None:
        """A trait's `$this` is whatever class uses it: only the trait's own members are named."""
        source = (
            "<?php\nnamespace App;\ntrait Greets {\n    function greet() {\n"
            "        $this->name();\n        $this->hi();\n"
            "    }\n    function hi() {}\n}\n"
        )
        l3 = _l3(tmp_path, {"src/Greets.php": source})

        assert _edges(l3) == {("App.Greets.greet", "App.Greets.hi")}
        assert _unresolved(l3) == {"unknown_receiver": 1}


class TestFunctions:
    def test_a_namespaced_function_then_the_global_one(self, tmp_path: Path) -> None:
        files = {
            "helpers.php": "<?php\nfunction helper() {}\nfunction only_global() {}\n",
            "src/fns.php": "<?php\nnamespace App;\nfunction helper() {}\n",
            "src/Svc.php": (
                "<?php\nnamespace App;\nclass Svc {\n    function run() {\n        helper();\n        only_global();\n"
                "        \\helper();\n        strlen('x');\n    }\n}\n"
            ),
        }
        l3 = _l3(tmp_path, files)

        # A global-namespace function is an entity of its file (`_php_names.php_entity_name`).
        helpers = file_suffix("helpers.php")
        assert _edges(l3) == {
            ("App.Svc.run", "App.helper"), ("App.Svc.run", f"helper{helpers}"),
            ("App.Svc.run", f"only_global{helpers}"),
        }
        assert _unresolved(l3) == {"library": 1}

    def test_use_function_and_its_alias(self, tmp_path: Path) -> None:
        files = {
            "src/Util/fmt.php": "<?php\nnamespace App\\Util;\nfunction fmt() {}\n",
            "src/Svc.php": (
                "<?php\nnamespace App;\nuse function App\\Util\\fmt;\nuse function App\\Util\\fmt as f2;\n"
                "class Svc {\n    function run() {\n        fmt();\n        f2();\n    }\n}\n"
            ),
        }
        l3 = _l3(tmp_path, files)

        assert _edges(l3) == {("App.Svc.run", "App.Util.fmt")}
        assert l3.metadata["calls"]["resolved"] == 2

    def test_a_function_calls_a_conditionally_defined_function(self, tmp_path: Path) -> None:
        source = "<?php\nif (!function_exists('x')) {\n    function x() {}\n}\nfunction y() {\n    x();\n}\n"

        lib = file_suffix("lib.php")
        assert _calls(tmp_path, {"lib.php": source}) == {(f"y{lib}", f"x{lib}")}


class TestWhatIsNotANamedCall:
    def test_dynamic_calls_have_no_edge(self, tmp_path: Path) -> None:
        source = (
            "<?php\nnamespace App;\nclass A {\n    function b() {}\n"
            "    function a($cb, $m, $x) {\n        $this->{$m}();\n        $cb();\n        $x::b();\n    }\n}\n"
        )
        l3 = _l3(tmp_path, {"src/A.php": source})

        assert _edges(l3) == set()
        assert _unresolved(l3) == {"unknown_receiver": 3}

    def test_new_is_not_a_call(self, tmp_path: Path) -> None:
        source = (
            "<?php\nnamespace App;\nclass A {\n    function __construct() {}\n"
            "    function a() {\n        new A();\n    }\n}\n"
        )
        l3 = _l3(tmp_path, {"src/A.php": source})

        assert _edges(l3) == set()
        assert l3.metadata["calls"]["sites"] == 0

    def test_this_inside_an_anonymous_class_is_not_the_outer_class(self, tmp_path: Path) -> None:
        source = (
            "<?php\nnamespace App;\nclass A {\n    function n() {}\n"
            "    function a() {\n        return new class {\n            function m() {\n                $this->n();\n"
            "            }\n            function n() {}\n        };\n    }\n}\n"
        )
        l3 = _l3(tmp_path, {"src/A.php": source})

        assert _edges(l3) == set()

    def test_a_closure_calls_as_its_method(self, tmp_path: Path) -> None:
        source = (
            "<?php\nnamespace App;\nclass A {\n    function b() {}\n"
            "    function a() {\n        $f = function () {\n            $this->b();\n        };\n"
            "        $g = fn() => $this->b();\n    }\n}\n"
        )
        l3 = _l3(tmp_path, {"src/A.php": source})

        assert _edges(l3) == {("App.A.a", "App.A.b")}
        assert l3.metadata["calls"]["resolved"] == 2


def test_each_function_carries_its_call_sites_and_how_many_have_an_edge(tmp_path: Path) -> None:
    source = (
        "<?php\nnamespace App;\nclass A {\n    function a() {\n        $this->b();\n        strlen('x');\n    }\n"
        "    function b() {}\n}\n"
    )
    l3 = _l3(tmp_path, {"src/A.php": source})

    functions = {_short(n.fqn): n.properties for n in l3.nodes if n.label == "Function"}
    assert (functions["App.A.a"]["call_sites"], functions["App.A.a"]["calls_resolved"]) == (2, 1)
    assert (functions["App.A.b"]["call_sites"], functions["App.A.b"]["calls_resolved"]) == (0, 0)
    assert l3.metadata["calls"] == {"sites": 2, "resolved": 1, "candidates": 0, "unresolved": {"library": 1}}
