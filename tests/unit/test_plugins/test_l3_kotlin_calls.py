"""CALLS for Kotlin: an edge only where the language itself names one function (ADR-158).

Every case runs the real L1 + L3 over Kotlin the compiler accepts. A control is a shape where guessing
— by method name, by "the only class with that name", by forgetting that a lambda may carry its own
receiver — would draw an edge the program does not have.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ai_council_plugins.runner import run_analysis

if TYPE_CHECKING:
    from pathlib import Path

    from ai_council_plugins.context import AnalysisResult


def _l3(tmp_path: Path, files: dict[str, str]) -> AnalysisResult:
    for rel, source in files.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding="utf-8")
    return run_analysis(tmp_path, "p", ["kotlin"], layers=["L1", "L3"])["L3_metrics"]


def _short(fqn: str) -> str:
    return fqn.split("::", 1)[1].split("/", 1)[1]


def _edges(l3: AnalysisResult, edge_type: str = "CALLS") -> set[tuple[str, str]]:
    return {(_short(e.source_fqn), _short(e.target_fqn)) for e in l3.edges if e.edge_type == edge_type}


def _calls(tmp_path: Path, files: dict[str, str]) -> set[tuple[str, str]]:
    return _edges(_l3(tmp_path, files))


class TestPackageScope:
    def test_a_function_calls_a_function_of_its_file(self, tmp_path: Path) -> None:
        l3 = _l3(tmp_path, {"app/a.kt": "package app\n\nfun a() {\n    b()\n}\n\nfun b() {}\n"})

        (edge,) = [e for e in l3.edges if e.edge_type == "CALLS"]
        assert (_short(edge.source_fqn), _short(edge.target_fqn)) == ("app.a", "app.b")
        assert edge.properties == {"line": 4, "resolution": "implicit", "confidence": 1.0}

    def test_a_function_of_the_same_package_in_another_file(self, tmp_path: Path) -> None:
        files = {
            "app/a.kt": "package app\n\nfun a() {\n    b()\n}\n",
            "app/b.kt": "package app\n\nfun b() {}\n",
        }

        assert _calls(tmp_path, files) == {("app.a", "app.b")}

    def test_an_imported_function_and_its_alias(self, tmp_path: Path) -> None:
        files = {
            "util/fmt.kt": "package util\n\nfun fmt() {}\n",
            "app/a.kt": "package app\n\nimport util.fmt\nimport util.fmt as f\n\nfun a() {\n    fmt()\n    f()\n}\n",
        }
        l3 = _l3(tmp_path, files)

        assert _edges(l3) == {("app.a", "util.fmt")}
        assert l3.metadata["calls"]["resolved"] == 2

    def test_a_star_import(self, tmp_path: Path) -> None:
        files = {
            "util/fmt.kt": "package util\n\nfun fmt() {}\n",
            "app/a.kt": "package app\n\nimport util.*\n\nfun a() {\n    fmt()\n}\n",
        }

        assert _calls(tmp_path, files) == {("app.a", "util.fmt")}

    def test_two_star_imports_of_one_name_name_neither(self, tmp_path: Path) -> None:
        files = {
            "one/fmt.kt": "package one\n\nfun fmt() {}\n",
            "two/fmt.kt": "package two\n\nfun fmt() {}\n",
            "app/a.kt": "package app\n\nimport one.*\nimport two.*\n\nfun a() {\n    fmt()\n}\n",
        }

        assert _calls(tmp_path, files) == set()

    def test_an_explicit_import_beats_the_same_package(self, tmp_path: Path) -> None:
        files = {
            "util/fmt.kt": "package util\n\nfun fmt() {}\n",
            "app/fmt.kt": "package app\n\nfun fmt() {}\n",
            "app/a.kt": "package app\n\nimport util.fmt\n\nfun a() {\n    fmt()\n}\n",
        }

        assert _calls(tmp_path, files) == {("app.a", "util.fmt")}

    def test_a_default_parameter_may_be_left_out_and_a_vararg_takes_many(self, tmp_path: Path) -> None:
        source = (
            "package app\n\nfun b(x: Int = 1) {}\n\nfun c(vararg xs: Int) {}\n\n"
            "fun a() {\n    b()\n    c(1, 2, 3)\n}\n"
        )

        assert _calls(tmp_path, {"app/a.kt": source}) == {("app.a", "app.b"), ("app.a", "app.c")}

    def test_a_local_function_shadows_the_package_one(self, tmp_path: Path) -> None:
        source = "package app\n\nfun b() {}\n\nfun a() {\n    fun b() {}\n    b()\n}\n"

        assert _calls(tmp_path, {"app/a.kt": source}) == set()

    def test_a_constructor_call_is_instantiation(self, tmp_path: Path) -> None:
        files = {
            "svc/Svc.kt": "package svc\n\nclass Svc\n",
            "app/a.kt": "package app\n\nimport svc.Svc\n\nclass Local\n\nfun a() {\n    Svc()\n    Local()\n}\n",
        }
        l3 = _l3(tmp_path, files)

        assert _edges(l3) == set()
        assert l3.metadata["calls"]["sites"] == 0, "neither an imported class nor the package's own is a call"

    def test_a_library_function_is_code_the_project_does_not_contain(self, tmp_path: Path) -> None:
        l3 = _l3(tmp_path, {"app/a.kt": 'package app\n\nfun a() {\n    println("x")\n}\n'})

        assert _edges(l3) == set()
        assert l3.metadata["calls"]["unresolved"] == {"library": 1}


class TestClasses:
    def test_an_implicit_call_names_a_member(self, tmp_path: Path) -> None:
        source = "package app\n\nclass A {\n    fun a() {\n        b()\n    }\n    fun b() {}\n}\n"

        assert _calls(tmp_path, {"app/a.kt": source}) == {("app.A.a", "app.A.b")}

    def test_a_member_wins_over_a_package_function(self, tmp_path: Path) -> None:
        source = (
            "package app\n\nfun b() {}\n\nclass A {\n    fun a() {\n        b()\n    }\n    fun b() {}\n}\n"
        )

        assert _calls(tmp_path, {"app/a.kt": source}) == {("app.A.a", "app.A.b")}

    def test_a_method_inherited_from_an_imported_base(self, tmp_path: Path) -> None:
        files = {
            "base/Base.kt": "package base\n\nopen class Base {\n    fun run() {}\n}\n",
            "app/A.kt": (
                "package app\n\nimport base.Base\n\nclass A : Base() {\n    fun a() {\n        run()\n    }\n}\n"
            ),
        }

        assert _calls(tmp_path, files) == {("app.A.a", "base.Base.run")}

    def test_a_library_base_may_declare_any_member(self, tmp_path: Path) -> None:
        files = {
            "app/Base.kt": "package app\n\nopen class Base {\n    fun run() {}\n}\n",
            "app/A.kt": (
                "package app\n\nimport lib.Base\n\nclass A : Base() {\n    fun a() {\n        run()\n    }\n}\n"
            ),
        }
        l3 = _l3(tmp_path, files)

        assert _edges(l3) == set()
        assert _edges(l3, "INHERITS") == set(), "the imported Base is not the package's own"

    def test_this_and_super(self, tmp_path: Path) -> None:
        files = {
            "app/Base.kt": "package app\n\nopen class Base {\n    open fun run() {}\n}\n",
            "app/A.kt": (
                "package app\n\nclass A : Base() {\n    override fun run() {\n        super.run()\n"
                "        this.go()\n    }\n    fun go() {}\n}\n"
            ),
        }
        l3 = _l3(tmp_path, files)

        assert _edges(l3) == {("app.A.run", "app.Base.run"), ("app.A.run", "app.A.go")}
        resolutions = {_short(e.target_fqn): e.properties["resolution"] for e in l3.edges if e.edge_type == "CALLS"}
        assert resolutions == {"app.Base.run": "super", "app.A.go": "this"}

    def test_super_of_a_named_interface(self, tmp_path: Path) -> None:
        source = (
            "package app\n\ninterface I {\n    fun m() {}\n}\n\n"
            "class A : I {\n    override fun m() {\n        super<I>.m()\n    }\n}\n"
        )

        assert _calls(tmp_path, {"app/a.kt": source}) == {("app.A.m", "app.I.m")}

    def test_an_inner_class_reaches_its_outer_class(self, tmp_path: Path) -> None:
        source = (
            "package app\n\nclass A {\n    fun g() {}\n    inner class In {\n        fun f() {\n"
            "            g()\n            this@A.g()\n        }\n    }\n}\n"
        )
        l3 = _l3(tmp_path, {"app/a.kt": source})

        assert _edges(l3) == {("app.A.In.f", "app.A.g")}
        assert l3.metadata["calls"]["resolved"] == 2

    def test_a_nested_class_does_not(self, tmp_path: Path) -> None:
        source = (
            "package app\n\nfun g() {}\n\nclass A {\n    fun g() {}\n    class Nested {\n        fun f() {\n"
            "            g()\n        }\n    }\n}\n"
        )

        assert _calls(tmp_path, {"app/a.kt": source}) == {("app.A.Nested.f", "app.g")}

    def test_an_object_method_through_the_object(self, tmp_path: Path) -> None:
        source = "package app\n\nobject Single {\n    fun go() {}\n}\n\nfun a() {\n    Single.go()\n}\n"
        l3 = _l3(tmp_path, {"app/a.kt": source})

        assert _edges(l3) == {("app.a", "app.Single.go")}
        assert {e.properties["resolution"] for e in l3.edges if e.edge_type == "CALLS"} == {"static"}

    def test_a_class_name_reaches_only_its_companion(self, tmp_path: Path) -> None:
        source = (
            "package app\n\nclass A {\n    fun create() {}\n"
            "    companion object {\n        fun create() {}\n    }\n}\n\n"
            "fun a() {\n    A.create()\n}\n"
        )

        assert _calls(tmp_path, {"app/a.kt": source}) == set()

    def test_a_lambda_may_carry_its_own_receiver(self, tmp_path: Path) -> None:
        source = (
            "package app\n\nclass A {\n    fun b() {}\n    fun a(sb: StringBuilder) {\n        b()\n"
            "        with(sb) {\n            b()\n        }\n    }\n}\n"
        )
        l3 = _l3(tmp_path, {"app/a.kt": source})

        assert _edges(l3) == {("app.A.a", "app.A.b")}
        assert l3.metadata["calls"]["resolved"] == 1, "the call inside the lambda is not read as the class's"


_SVC = "package svc\n\nclass Svc {\n    fun run() {}\n}\n"


class TestTypedReceivers:
    def test_a_parameter_typed_with_a_project_class(self, tmp_path: Path) -> None:
        files = {
            "svc/Svc.kt": _SVC,
            "app/a.kt": "package app\n\nimport svc.Svc\n\nfun a(s: Svc) {\n    s.run()\n}\n",
        }
        l3 = _l3(tmp_path, files)

        assert _edges(l3) == {("app.a", "svc.Svc.run")}
        assert {e.properties["resolution"] for e in l3.edges if e.edge_type == "CALLS"} == {"typed"}

    def test_a_val_made_by_a_constructor(self, tmp_path: Path) -> None:
        files = {
            "svc/Svc.kt": _SVC,
            "app/a.kt": (
                "package app\n\nimport svc.Svc\n\nfun a() {\n    val s = Svc()\n    s.run()\n    Svc().run()\n}\n"
            ),
        }
        l3 = _l3(tmp_path, files)

        assert _edges(l3) == {("app.a", "svc.Svc.run")}
        assert l3.metadata["calls"]["resolved"] == 2

    def test_properties_and_constructor_vals(self, tmp_path: Path) -> None:
        files = {
            "svc/Svc.kt": _SVC,
            "app/A.kt": (
                "package app\n\nimport svc.Svc\n\nclass A(private val s: Svc) {\n    private val t: Svc = Svc()\n"
                "    fun a() {\n        s.run()\n        this.t.run()\n    }\n}\n"
            ),
        }
        l3 = _l3(tmp_path, files)

        assert _edges(l3) == {("app.A.a", "svc.Svc.run")}
        assert l3.metadata["calls"]["resolved"] == 2

    def test_nullable_safe_call_and_not_null_assertion(self, tmp_path: Path) -> None:
        files = {
            "svc/Svc.kt": _SVC,
            "app/a.kt": "package app\n\nimport svc.Svc\n\nfun a(s: Svc?) {\n    s?.run()\n    s!!.run()\n}\n",
        }
        l3 = _l3(tmp_path, files)

        assert _edges(l3) == {("app.a", "svc.Svc.run")}
        assert l3.metadata["calls"]["resolved"] == 2

    def test_a_cast(self, tmp_path: Path) -> None:
        files = {
            "svc/Svc.kt": _SVC,
            # The cast opens the body: tree-sitter-kotlin joins a line starting with `(` to the line above.
            "app/a.kt": (
                "package app\n\nimport svc.Svc\n\nfun a(x: Any) {\n    (x as Svc).run()\n    val s = x as Svc\n"
                "    s.run()\n}\n"
            ),
        }
        l3 = _l3(tmp_path, files)

        assert _edges(l3) == {("app.a", "svc.Svc.run")}
        assert l3.metadata["calls"]["resolved"] == 2

    def test_an_untyped_receiver_draws_nothing_even_with_one_candidate(self, tmp_path: Path) -> None:
        files = {
            "svc/Svc.kt": _SVC,
            "app/a.kt": "package app\n\nfun make(): Any = 1\n\nfun a() {\n    val s = make()\n    s.run()\n}\n",
        }
        l3 = _l3(tmp_path, files)

        assert ("app.a", "svc.Svc.run") not in _edges(l3)

    def test_the_import_decides_between_two_same_named_classes(self, tmp_path: Path) -> None:
        files = {
            "one/Svc.kt": _SVC.replace("package svc", "package one"),
            "two/Svc.kt": _SVC.replace("package svc", "package two"),
            "app/a.kt": "package app\n\nimport two.Svc\n\nfun a(s: Svc) {\n    s.run()\n}\n",
        }

        assert _calls(tmp_path, files) == {("app.a", "two.Svc.run")}

    def test_an_interface_default_method(self, tmp_path: Path) -> None:
        source = "package app\n\ninterface Runner {\n    fun run() {}\n}\n\nfun a(r: Runner) {\n    r.run()\n}\n"

        assert _calls(tmp_path, {"app/a.kt": source}) == {("app.a", "app.Runner.run")}

    def test_a_type_parameter_is_not_the_class_it_shadows(self, tmp_path: Path) -> None:
        source = "package app\n\nclass T {\n    fun run() {}\n}\n\nfun <T> a(x: T) {\n    x.run()\n}\n"

        assert _calls(tmp_path, {"app/a.kt": source}) == set()


class TestCountsAndSupertypes:
    def test_a_library_superclass_is_asked_before_a_project_interface(self, tmp_path: Path) -> None:
        files = {
            "app/Task.kt": "package app\n\ninterface Task {\n    fun done()\n}\n",
            "app/Job.kt": (
                "package app\n\nabstract class Job : Thread(), Task {\n"
                "    fun go() {\n        done()\n    }\n}\n"
            ),
        }
        l3 = _l3(tmp_path, files)

        assert _edges(l3) == set()
        assert l3.metadata["calls"]["unresolved"] == {"library": 1}

    def test_control_a_library_interface_leaves_the_project_interface_answering(self, tmp_path: Path) -> None:
        """A class with a primary constructor calls its superclass's: a supertype written without
        parentheses is an interface."""
        files = {
            "app/Task.kt": "package app\n\ninterface Task {\n    fun done()\n}\n",
            "app/Job.kt": (
                "package app\n\nabstract class Job : Runnable, Task {\n"
                "    fun go() {\n        done()\n    }\n}\n"
            ),
        }

        assert _calls(tmp_path, files) == {("app.Job.go", "app.Task.done")}

    def test_a_class_without_a_primary_constructor_may_extend_a_class_without_parentheses(
        self, tmp_path: Path,
    ) -> None:
        files = {
            "app/Task.kt": "package app\n\ninterface Task {\n    fun done()\n}\n",
            "app/Job.kt": (
                "package app\n\nabstract class Job : Thread, Task {\n    constructor() : super()\n"
                "    fun go() {\n        done()\n    }\n}\n"
            ),
        }

        assert _calls(tmp_path, files) == set()

    def test_each_function_carries_its_call_sites(self, tmp_path: Path) -> None:
        source = 'package app\n\nfun b() {}\n\nfun a() {\n    b()\n    println("x")\n}\n'
        l3 = _l3(tmp_path, {"app/a.kt": source})

        (a,) = [n for n in l3.nodes if n.label == "Function" and n.fqn.endswith("/app.a")]
        assert (a.properties["call_sites"], a.properties["calls_resolved"]) == (2, 1)
        assert l3.metadata["calls"] == {"sites": 2, "resolved": 1, "candidates": 0, "unresolved": {"library": 1}}

    def test_supertypes_by_the_file_s_own_names(self, tmp_path: Path) -> None:
        files = {
            "one/Base.kt": "package one\n\nopen class Base\n",
            "two/Base.kt": "package two\n\nopen class Base\n",
            "two/Api.kt": "package two\n\ninterface Api\n",
            "app/A.kt": "package app\n\nimport two.Base\nimport two.Api\n\nclass A : Base(), Api\n",
        }
        l3 = _l3(tmp_path, files)

        assert _edges(l3, "INHERITS") == {("app.A", "two.Base")}
        assert _edges(l3, "IMPLEMENTS") == {("app.A", "two.Api")}
