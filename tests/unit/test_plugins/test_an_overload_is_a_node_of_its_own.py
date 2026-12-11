"""An overload is a method of its own and a node of its own, through the real L1 and L3 plugins.

Measured 2026-10-01: the plugins keyed a method by class and name, so every overload of a name was
one node carrying the LAST overload's lines, signature and metrics. On keycloak that was 3 006
overload sets and 7 125 methods; in the live graph `KeycloakSession.getProvider` had one node with
the signature of the third of its three declarations. graph-service counted it only as "fewer nodes
written than sent" in 4 642 of 14 597 node batches.

Now a name declared once keeps `{class}.{name}`; a name declared several times in one scope — a
class, or one Kotlin file's top level — gives each declaration `{class}.{name}@{hash of its parameter
types}` (`_identity`). A call the arity names one
overload of is an EXTRACTED edge to it; a call several overloads of one arity could mean is an edge
to each, marked `candidates` and INFERRED (owner's decision).
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

from ai_council_plugins.context import AnalysisContext, AnalysisResult, Language, NodeData
from ai_council_plugins.l1_structure.cpp import CppStructurePlugin
from ai_council_plugins.l1_structure.csharp import CSharpStructurePlugin
from ai_council_plugins.l1_structure.java import JavaStructurePlugin
from ai_council_plugins.l1_structure.kotlin import KotlinStructurePlugin
from ai_council_plugins.l1_structure.php import PHPStructurePlugin
from ai_council_plugins.l1_structure.python import PythonStructurePlugin
from ai_council_plugins.l1_structure.typescript import TypeScriptStructurePlugin
from ai_council_plugins.l3_metrics._cfamily import cpp_parameter_types
from ai_council_plugins.l3_metrics._csharp_names import csharp_parameter_types
from ai_council_plugins.l3_metrics._kotlin_names import kotlin_parameter_types
from ai_council_plugins.l3_metrics.cpp import CppMetricsPlugin
from ai_council_plugins.l3_metrics.csharp import CSharpMetricsPlugin
from ai_council_plugins.l3_metrics.java import JavaMetricsPlugin, java_parameter_types
from ai_council_plugins.l3_metrics.kotlin import KotlinMetricsPlugin
from ai_council_plugins.l3_metrics.php import PHPMetricsPlugin
from ai_council_plugins.l3_metrics.python import PythonMetricsPlugin
from ai_council_plugins.l3_metrics.typescript import TypeScriptMetricsPlugin
from ai_council_shared.call_coverage import call_coverage
from ai_council_shared.edge_provenance import resolve_provenance
from analysis_worker.reanalyze import _with_own_l1
from tree_sitter_language_pack import get_parser

_JAVA = "p::java_function/"
_KOTLIN = "p::kotlin_function/"
_CSHARP = "p::csharp_function/"
_CPP = "p::cpp_function/"
_PHP = "p::php_function/"
_PHP_CLASS = "p::php_class/"


def _write(tmp_path: Path, files: dict[str, str]) -> list[Path]:
    paths = []
    for rel, content in files.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
        paths.append(path)
    return sorted(paths)


def _layer3(
    tmp_path: Path, language: Language, structure, metrics, paths: list[Path], only: str | None = None,  # noqa: ANN001
) -> AnalysisResult:
    """L1 then L3 over the whole project — or over one file the way the edit hook runs it
    (`reanalyze._run_plugins_for_file`): the project's L1 metadata with the file's own laid over it."""
    l1 = structure.analyze_structure(context=AnalysisContext("p", tmp_path, language, paths))
    assert l1 is not None
    if only is not None:
        paths = [tmp_path / only]
        own = structure.analyze_structure(context=AnalysisContext("p", tmp_path, language, paths))
        l1 = AnalysisResult(
            layer="L1_structure", language=language, nodes=own.nodes if own else [], edges=own.edges if own else [],
            metadata=_with_own_l1(l1.metadata, own),
        )
    l3 = metrics.compute_metrics(context=AnalysisContext(
        "p", tmp_path, language, paths, previous_results={"L1_structure": l1},
    ))
    assert l3 is not None
    assert l3.errors == []
    return l3


def _java(tmp_path: Path, files: dict[str, str]) -> AnalysisResult:
    return _layer3(tmp_path, Language.JAVA, JavaStructurePlugin(), JavaMetricsPlugin(), _write(tmp_path, files))


def _kotlin(tmp_path: Path, files: dict[str, str], *, only: str | None = None) -> AnalysisResult:
    paths = _write(tmp_path, files)
    return _layer3(tmp_path, Language.KOTLIN, KotlinStructurePlugin(), KotlinMetricsPlugin(), paths, only)


def _csharp(tmp_path: Path, files: dict[str, str], *, only: str | None = None) -> AnalysisResult:
    paths = _write(tmp_path, files)
    return _layer3(tmp_path, Language.CSHARP, CSharpStructurePlugin(), CSharpMetricsPlugin(), paths, only)


def _cpp(tmp_path: Path, files: dict[str, str], *, only: str | None = None) -> AnalysisResult:
    paths = _write(tmp_path, files)
    return _layer3(tmp_path, Language.CPP, CppStructurePlugin(), CppMetricsPlugin(), paths, only)


def _python(tmp_path: Path, files: dict[str, str], *, only: str | None = None) -> AnalysisResult:
    paths = _write(tmp_path, files)
    return _layer3(tmp_path, Language.PYTHON, PythonStructurePlugin(), PythonMetricsPlugin(), paths, only)


def _php(tmp_path: Path, files: dict[str, str], *, only: str | None = None) -> AnalysisResult:
    paths = _write(tmp_path, files)
    return _layer3(tmp_path, Language.PHP, PHPStructurePlugin(), PHPMetricsPlugin(), paths, only)


def _functions(result: AnalysisResult, prefix: str) -> dict[str, NodeData]:
    return {
        n.fqn.removeprefix(prefix): n for n in result.nodes
        if n.label == "Function" and n.fqn.startswith(prefix)
    }


def _assert_named_alike(whole: AnalysisResult, alone: AnalysisResult, rel: str) -> None:
    """The edit hook re-analyses one file and replaces that file's nodes: a name it computed differently
    from the full analysis would swap the node — and every edge into it — on each edit. So the file
    alone names nothing the whole project does not, and names the file's own nodes as the whole does.
    (Not equality: a C++ header alone keeps declarations the whole project replaced by definitions.)"""
    whole_fqns = {n.fqn for n in whole.nodes if n.label in ("Class", "Function")}
    alone_fqns = {n.fqn for n in alone.nodes if n.label in ("Class", "Function")}
    assert alone_fqns <= whole_fqns, (rel, sorted(alone_fqns - whole_fqns))
    own = {n.fqn for n in whole.nodes if n.label in ("Class", "Function") and n.properties.get("file_path") == rel}
    assert own <= alone_fqns, (rel, sorted(own - alone_fqns))


def _calls_from(result: AnalysisResult, prefix: str, caller: str) -> dict[str, dict]:
    return {
        e.target_fqn.removeprefix(prefix): e.properties for e in result.edges
        if e.edge_type == "CALLS" and e.source_fqn == prefix + caller
    }


_OWNER = """\
package app;

public class Owner {
    public Pet getPet(String name) { return null; }
    public Pet getPet(Integer id) { return null; }
    public Pet getPet(String name, boolean ignoreNew) { return null; }
    public void addPet(Pet pet) {}
    public Owner() {}
    public Owner(String name) {}
}
"""

_USER = """\
package app;

public class User {
    private Owner owner;
    void byNameAndFlag() { owner.getPet("x", true); }
    void byOne() { owner.getPet("x"); }
    void adds() { owner.addPet(null); }
}
"""


class TestJava:
    def test_each_overload_is_a_node_and_a_single_method_keeps_its_name(self, tmp_path: Path) -> None:
        result = _java(tmp_path, {"src/app/Owner.java": _OWNER, "src/app/Pet.java": "package app;\nclass Pet {}\n"})

        functions = _functions(result, _JAVA)
        get_pets = sorted(f for f in functions if f.startswith("app.Owner.getPet"))
        assert len(get_pets) == 3, get_pets
        assert all("@" in f for f in get_pets), "every member of an overload set carries its hash"
        assert {functions[f].properties["signature"] for f in get_pets} == {
            "getPet(String name)", "getPet(Integer id)", "getPet(String name, boolean ignoreNew)",
        }
        assert {functions[f].properties["start_line"] for f in get_pets} == {4, 5, 6}
        assert "app.Owner.addPet" in functions, "a name declared once keeps the fqn it always had"
        constructors = [f for f in functions if f.startswith("app.Owner.Owner")]
        assert len(constructors) == 2 and all("@" in f for f in constructors)
        has_method = {e.target_fqn for e in result.edges if e.edge_type == "HAS_METHOD"}
        assert {_JAVA + f for f in functions} <= has_method

    def test_the_arity_names_one_overload_and_two_of_one_arity_are_candidates(self, tmp_path: Path) -> None:
        result = _java(tmp_path, {
            "src/app/Owner.java": _OWNER, "src/app/Pet.java": "package app;\nclass Pet {}\n",
            "src/app/User.java": _USER,
        })
        functions = _functions(result, _JAVA)

        (exact_target, exact), = _calls_from(result, _JAVA, "app.User.byNameAndFlag").items()
        assert functions[exact_target].properties["signature"] == "getPet(String name, boolean ignoreNew)"
        assert resolve_provenance("CALLS", exact) == "EXTRACTED"

        candidates = _calls_from(result, _JAVA, "app.User.byOne")
        assert {functions[t].properties["signature"] for t in candidates} == {
            "getPet(String name)", "getPet(Integer id)",
        }
        for properties in candidates.values():
            assert properties["candidates"] == 2
            assert resolve_provenance("CALLS", properties) == "INFERRED"

    def test_the_note_a_reader_of_exact_calls_gets_says_what_a_candidate_edge_is(self, tmp_path: Path) -> None:
        # "an edge only where the language names one function" stopped being true the day a call ambiguous
        # by arity was drawn to each overload: the note names the mark those edges carry, read off them.
        result = _java(tmp_path, {
            "src/app/Owner.java": _OWNER, "src/app/Pet.java": "package app;\nclass Pet {}\n",
            "src/app/User.java": _USER,
        })
        marks = {key for e in result.edges if e.edge_type == "CALLS" for key in e.properties if key == "candidates"}
        assert marks == {"candidates"}

        (told,) = call_coverage(["java"], [("java", "exact", 1)])

        assert "`candidates`" in told["note"] and "INFERRED" in told["note"], told["note"]
        assert "no edge" in told["note"], "a call it could not resolve still has none"

        assert list(_calls_from(result, _JAVA, "app.User.adds")) == ["app.Owner.addPet"]

    def test_every_call_names_a_node_the_layer_wrote(self, tmp_path: Path) -> None:
        # The builder names an overload and the resolver names the target: they must agree, or the
        # edge points at a node nobody wrote.
        result = _java(tmp_path, {
            "src/app/Owner.java": _OWNER, "src/app/Pet.java": "package app;\nclass Pet {}\n",
            "src/app/User.java": _USER,
        })
        written = {n.fqn for n in result.nodes}

        targets = {e.target_fqn for e in result.edges if e.edge_type == "CALLS"}
        assert targets and targets <= written

    def test_a_chain_reads_the_return_type_of_the_overload_it_reached(self, tmp_path: Path) -> None:
        result = _java(tmp_path, {
            "src/app/A.java": "package app;\npublic class A { public void go() {} }\n",
            "src/app/B.java": "package app;\npublic class B { public void go() {} }\n",
            "src/app/Maker.java": """\
package app;
public class Maker {
    public A make(String name) { return null; }
    public B make(int id) { return null; }
    public A make() { return null; }
    public A same(String s) { return null; }
    public A same(Integer i) { return null; }
}
""",
            "src/app/User.java": """\
package app;
public class User {
    private Maker maker;
    void noArgs() { maker.make().go(); }
    void byOne() { maker.make("x").go(); }
    void agreeing() { maker.same("x").go(); }
}
""",
        })

        assert "app.A.go" in _calls_from(result, _JAVA, "app.User.noArgs"), "make() is one overload, returning A"
        assert not {"app.A.go", "app.B.go"} & set(_calls_from(result, _JAVA, "app.User.byOne")), (
            "make(String) and make(int) both take one argument and return different types: the chain ends"
        )
        assert "app.A.go" in _calls_from(result, _JAVA, "app.User.agreeing"), (
            "both overloads of one argument return A, so what the call returns is known"
        )


_KT_OWNER = """\
package app

class Owner {
    fun getPet(name: String): Pet? = null
    fun getPet(id: Int): Pet? = null
    fun getPet(name: String, ignoreNew: Boolean): Pet? = null
    fun addPet(pet: Pet) {}
}

class Pet
"""

_KT_USER = """\
package app

class User(private val owner: Owner) {
    fun byNameAndFlag() { owner.getPet("x", true) }
    fun byOne() { owner.getPet("x") }
    fun adds() { owner.addPet(Pet()) }
}
"""

_KT_TOP = """\
package app

fun fmt(x: Int): String = ""
fun fmt(x: String): String = ""
fun fmt(): String = ""
fun String.shout(): String = this
fun Int.shout(): String = ""
fun main() {
    fmt()
    fmt(1)
}
"""


class TestKotlin:
    def test_each_overload_is_a_node_and_a_single_method_keeps_its_name(self, tmp_path: Path) -> None:
        result = _kotlin(tmp_path, {"app/Owner.kt": _KT_OWNER})

        functions = _functions(result, _KOTLIN)
        get_pets = sorted(f for f in functions if f.startswith("app.Owner.getPet"))
        assert len(get_pets) == 3, get_pets
        assert all("@" in f for f in get_pets), "every member of an overload set carries its hash"
        assert {functions[f].properties["start_line"] for f in get_pets} == {4, 5, 6}
        assert {functions[f].properties["name"] for f in get_pets} == {"getPet"}, "the name stays the name"
        assert "app.Owner.addPet" in functions, "a name declared once keeps the fqn it always had"
        has_method = {e.target_fqn for e in result.edges if e.edge_type == "HAS_METHOD"}
        assert {_KOTLIN + f for f in functions} <= has_method

    def test_overloads_and_extensions_of_one_file_s_top_level_are_nodes_of_their_own(self, tmp_path: Path) -> None:
        result = _kotlin(tmp_path, {"app/Top.kt": _KT_TOP})

        functions = _functions(result, _KOTLIN)
        assert len([f for f in functions if f.startswith("app.fmt@")]) == 3
        shouts = [f for f in functions if f.startswith("app.shout")]
        assert len(shouts) == 2 and all("@" in f for f in shouts), (
            "String.shout() and Int.shout() differ only by their receiver, and the receiver is part of them"
        )
        assert "app.main" in functions

    def test_the_arity_names_one_overload_and_two_of_one_arity_are_candidates(self, tmp_path: Path) -> None:
        result = _kotlin(tmp_path, {"app/Owner.kt": _KT_OWNER, "app/User.kt": _KT_USER, "app/Top.kt": _KT_TOP})
        functions = _functions(result, _KOTLIN)

        (exact_target, exact), = _calls_from(result, _KOTLIN, "app.User.byNameAndFlag").items()
        assert functions[exact_target].properties["signature"] == "getPet(name: String, ignoreNew: Boolean)"
        assert resolve_provenance("CALLS", exact) == "EXTRACTED"

        candidates = _calls_from(result, _KOTLIN, "app.User.byOne")
        assert {functions[t].properties["signature"] for t in candidates} == {"getPet(name: String)", "getPet(id: Int)"}
        for properties in candidates.values():
            assert properties["candidates"] == 2
            assert resolve_provenance("CALLS", properties) == "INFERRED"
        assert list(_calls_from(result, _KOTLIN, "app.User.adds")) == ["app.Owner.addPet"]

        from_main = _calls_from(result, _KOTLIN, "app.main")
        assert {functions[t].properties["signature"]: p.get("candidates") for t, p in from_main.items()} == {
            "fmt()": None, "fmt(x: Int)": 2, "fmt(x: String)": 2,
        }, "fmt() is one overload; fmt(1) is either of the two that take one argument"

    def test_every_call_names_a_node_the_layer_wrote(self, tmp_path: Path) -> None:
        result = _kotlin(tmp_path, {"app/Owner.kt": _KT_OWNER, "app/User.kt": _KT_USER, "app/Top.kt": _KT_TOP})
        written = {n.fqn for n in result.nodes}

        targets = {e.target_fqn for e in result.edges if e.edge_type == "CALLS"}
        callers = {e.source_fqn for e in result.edges if e.edge_type == "CALLS"}
        assert targets and targets <= written
        assert callers <= written, "the resolver names a caller the way the builder named its node"

    def test_a_file_analysed_alone_names_its_functions_as_the_whole_project_does(self, tmp_path: Path) -> None:
        # The edit hook re-analyses one file and replaces that file's nodes: an identity it computed
        # differently would swap the node — and every edge into it — on each edit. Overloads of one
        # top-level name split over two files of one package are therefore not told apart (`_identity`).
        files = {
            "app/Owner.kt": _KT_OWNER, "app/Top.kt": _KT_TOP,
            "app/Log1.kt": "package app\n\nfun log(x: Int) {}\n",
            "app/Log2.kt": "package app\n\nfun log(x: String) {}\n",
        }
        whole = _kotlin(tmp_path, files)

        for rel in files:
            _assert_named_alike(whole, _kotlin(tmp_path, files, only=rel), rel)


_CS_OWNER = """\
namespace App
{
    public interface IPets { Pet Find(); }

    public class Owner : IPets
    {
        static Owner() {}
        public Owner() {}
        public Owner(string name) {}
        public Pet GetPet(string name) { return null; }
        public Pet GetPet(int id) { return null; }
        public Pet GetPet(string name, bool ignoreNew) { return null; }
        public void AddPet(Pet pet) {}
        Pet IPets.Find() { return null; }
        public Pet Find() { return null; }
    }

    public class Pet {}
}
"""

_CS_USER = """\
namespace App
{
    public class User
    {
        private Owner owner;
        void ByNameAndFlag() { owner.GetPet("x", true); }
        void ByOne() { owner.GetPet("x"); }
        void Adds() { owner.AddPet(null); }
        void Finds() { owner.Find(); }
    }
}
"""


class TestCSharp:
    def test_each_overload_and_constructor_is_a_node_and_a_single_method_keeps_its_name(
        self, tmp_path: Path,
    ) -> None:
        result = _csharp(tmp_path, {"App/Owner.cs": _CS_OWNER})

        functions = _functions(result, _CSHARP)
        get_pets = sorted(f for f in functions if f.startswith("App.Owner.GetPet"))
        assert len(get_pets) == 3 and all("@" in f for f in get_pets), get_pets
        assert {functions[f].properties["name"] for f in get_pets} == {"GetPet"}, "the name stays the name"
        constructors = [f for f in functions if f.startswith("App.Owner.Owner")]
        assert len(constructors) == 3, "a static constructor and two instance ones are three"
        assert "App.Owner.AddPet" in functions, "a name declared once keeps the fqn it always had"

    def test_an_explicit_interface_implementation_is_a_method_of_its_own(self, tmp_path: Path) -> None:
        result = _csharp(tmp_path, {"App/Owner.cs": _CS_OWNER})

        finds = sorted(f for f in _functions(result, _CSHARP) if f.startswith("App.Owner.Find"))
        assert len(finds) == 2, "`Pet IPets.Find()` and `public Pet Find()` are two methods"

    def test_the_arity_names_one_overload_and_two_of_one_arity_are_candidates(self, tmp_path: Path) -> None:
        result = _csharp(tmp_path, {"App/Owner.cs": _CS_OWNER, "App/User.cs": _CS_USER})
        functions = _functions(result, _CSHARP)

        (exact_target, exact), = _calls_from(result, _CSHARP, "App.User.ByNameAndFlag").items()
        assert functions[exact_target].properties["signature"] == "GetPet(string name, bool ignoreNew)"
        assert resolve_provenance("CALLS", exact) == "EXTRACTED"

        candidates = _calls_from(result, _CSHARP, "App.User.ByOne")
        assert {functions[t].properties["signature"] for t in candidates} == {"GetPet(string name)", "GetPet(int id)"}
        for properties in candidates.values():
            assert properties["candidates"] == 2
            assert resolve_provenance("CALLS", properties) == "INFERRED"
        assert list(_calls_from(result, _CSHARP, "App.User.Adds")) == ["App.Owner.AddPet"]

    def test_a_call_through_the_class_never_reaches_an_explicit_implementation(self, tmp_path: Path) -> None:
        # C#: `IPets.Find` is reachable only through the interface; through the class there is one Find.
        result = _csharp(tmp_path, {"App/Owner.cs": _CS_OWNER, "App/User.cs": _CS_USER})
        functions = _functions(result, _CSHARP)

        lines = _CS_OWNER.splitlines()
        public_find = lines.index("        public Pet Find() { return null; }") + 1
        explicit_find = lines.index("        Pet IPets.Find() { return null; }") + 1

        (target, properties), = _calls_from(result, _CSHARP, "App.User.Finds").items()
        assert functions[target].properties["start_line"] == public_find != explicit_find
        assert resolve_provenance("CALLS", properties) == "EXTRACTED"

    def test_every_call_names_a_node_the_layer_wrote(self, tmp_path: Path) -> None:
        result = _csharp(tmp_path, {"App/Owner.cs": _CS_OWNER, "App/User.cs": _CS_USER})
        written = {n.fqn for n in result.nodes}

        targets = {e.target_fqn for e in result.edges if e.edge_type == "CALLS"}
        callers = {e.source_fqn for e in result.edges if e.edge_type == "CALLS"}
        assert targets and targets <= written
        assert callers <= written, "the resolver names a caller the way the builder named its node"

    def test_a_partial_class_is_one_class_of_all_its_parts(self, tmp_path: Path) -> None:
        # v2rayN, 2026-10-01: `partial class CoreConfigSingboxService` in nine files was nine rows of one fqn.
        result = _csharp(tmp_path, {
            "App/Part1.cs": "namespace App {\n[Serializable]\npublic partial class Both : IOne {\n"
                            "    public int A;\n    public void Run(int x) { if (x > 0) { return; } }\n}\n}\n",
            "App/Part2.cs": "namespace App {\npublic partial class Both : ITwo {\n    public int B;\n"
                            "    public void Stop() {}\n    public void Go() {}\n}\n}\n",
        })

        rows = [n for n in result.nodes if n.fqn == "p::csharp_class/App.Both"]
        assert len(rows) == 1
        both = rows[0].properties
        assert both["file_path"] == "App/Part1.cs" and both["start_line"] == 2
        assert both["methods_count"] == 3 and both["public_attributes_count"] == 2
        assert both["declarations"] == 2
        assert json.loads(str(both["file_paths"])) == ["App/Part1.cs", "App/Part2.cs"]
        assert set(json.loads(str(both["base_names"]))) == {"IOne", "ITwo"}
        assert both["complexity_avg"] == round((2 + 1 + 1) / 3, 2)
        defines = {e.source_fqn for e in result.edges if e.edge_type == "DEFINES" and e.target_fqn == rows[0].fqn}
        assert {"p::file/App/Part1.cs", "p::file/App/Part2.cs"} <= defines

    def test_a_file_analysed_alone_names_its_methods_as_the_whole_project_does(self, tmp_path: Path) -> None:
        # Overloads split over two parts of a partial class are not told apart (`_identity`): each part
        # is read whole by the edit hook, the class is not.
        files = {
            "App/Owner.cs": _CS_OWNER, "App/User.cs": _CS_USER,
            "App/Part1.cs": "namespace App { public partial class Both { public void Run(int x) {} } }\n",
            "App/Part2.cs": "namespace App { public partial class Both { public void Run(string x) {} } }\n",
        }
        whole = _csharp(tmp_path, files)

        for rel in files:
            _assert_named_alike(whole, _csharp(tmp_path, files, only=rel), rel)


_CPP_CART_H = """\
#pragma once
namespace shop {
class Item {};
class Cart {
public:
    Cart();
    Cart(int capacity);
    void add(int x);
    void add(double x);
    void add(const Item& item, int count);
    int& at(int i);
    int at(int i) const;
    void clear() {}
};
void log(int x, int level = 0);
void log(const char* a, const char* b);
}
"""

_CPP_CART_CC = """\
#include "cart.h"
namespace shop {
Cart::Cart() {}
Cart::Cart(int capacity) {}
void Cart::add(int value) {
    if (value) {
        return;
    }
}
void Cart::add(const double x) {}
void Cart::add(const shop::Item& thing, int n) {}
int& Cart::at(int i) { static int x; return x; }
int Cart::at(int i) const { return i; }
void log(int x, int level) {}
void log(const char* a, const char* b) {}
}
"""

_CPP_USER_CC = """\
#include "cart.h"
namespace shop {
void use(Cart& cart, const Item& item) {
    cart.add(1, 2);
    cart.add(1);
    cart.clear();
    log(1);
}
}
"""


class TestCpp:
    def test_each_overload_is_a_node_and_a_single_method_keeps_its_name(self, tmp_path: Path) -> None:
        result = _cpp(tmp_path, {"include/cart.h": _CPP_CART_H, "src/cart.cc": _CPP_CART_CC})

        functions = _functions(result, _CPP)
        adds = sorted(f for f in functions if f.startswith("shop.Cart.add"))
        assert len(adds) == 3 and all("@" in f for f in adds), adds
        assert {functions[f].properties["name"] for f in adds} == {"add"}, "the name stays the name"
        assert len([f for f in functions if f.startswith("shop.Cart.Cart@")]) == 2
        assert len([f for f in functions if f.startswith("shop.Cart.at@")]) == 2, "`at` and `at const` are two"
        assert len([f for f in functions if f.startswith("shop.log@")]) == 2
        assert "shop.Cart.clear" in functions, "a name declared once keeps the fqn it always had"

    def test_a_declaration_and_its_definition_outside_the_class_are_one_node(self, tmp_path: Path) -> None:
        # Parameter names, `const` on a value and a namespace qualifier do not make a different function:
        # each definition finds its declaration, and its node carries the body.
        result = _cpp(tmp_path, {"include/cart.h": _CPP_CART_H, "src/cart.cc": _CPP_CART_CC})

        functions = _functions(result, _CPP)
        defined = {f: n for f, n in functions.items() if n.properties["file_path"] == "src/cart.cc"}
        assert len(defined) == len([f for f in functions if f != "shop.Cart.clear"]), sorted(functions)
        add_int = next(n for n in defined.values() if n.properties["signature"] == "add(int value)")
        assert add_int.properties["cyclomatic_complexity"] == 2

    def test_the_arity_names_one_overload_and_two_of_one_arity_are_candidates(self, tmp_path: Path) -> None:
        result = _cpp(tmp_path, {
            "include/cart.h": _CPP_CART_H, "src/cart.cc": _CPP_CART_CC, "src/user.cc": _CPP_USER_CC,
        })
        functions = _functions(result, _CPP)

        from_use = _calls_from(result, _CPP, "shop.use")
        signatures = {functions[t].properties["signature"]: p.get("candidates") for t, p in from_use.items()}
        assert signatures == {
            "add(const shop::Item& thing, int n)": None,
            "add(int value)": 2, "add(const double x)": 2,
            "clear()": None,
            "log(int x, int level)": None,
        }, "add(1, 2) takes two; add(1) is either one-argument add; log(1) is the one a default lets take one"
        for target, properties in from_use.items():
            expected = "INFERRED" if "candidates" in properties else "EXTRACTED"
            assert resolve_provenance("CALLS", properties) == expected, target

    def test_a_definition_spelling_a_type_another_way_finds_its_declaration(self, tmp_path: Path) -> None:
        # The types do not read alike; the declaration is the only one taking one parameter.
        result = _cpp(tmp_path, {
            "include/sink.h": "#include <cstdint>\nclass Sink {\npublic:\n    void put(uint32_t v);\n"
                              "    void put(const char* s, int n);\n};\n",
            "src/sink.cc": '#include "sink.h"\nvoid Sink::put(unsigned int v) { if (v) { return; } }\n'
                           "void Sink::put(const char* s, int n) {}\n",
        })

        puts = {f: n for f, n in _functions(result, _CPP).items() if f.startswith("Sink.put@")}
        assert len(puts) == 2, sorted(puts)
        assert {n.properties["file_path"] for n in puts.values()} == {"src/sink.cc"}, "each definition is its node"

    def test_two_branches_of_an_if_defining_one_function_are_one_with_its_plain_name(self, tmp_path: Path) -> None:
        # jsoncpp `InRange`: one function per `#if` branch, parameters alike — one function, no overload.
        source = "#if defined(A)\nstatic bool in_range(double d) { return d > 0; }\n#else\n" \
                 "static bool in_range(double d) { return d < 1; }\n#endif\nvoid f(int x) {}\nvoid f(char c) {}\n"
        result = _cpp(tmp_path, {"src/range.cc": source})

        functions = _functions(result, _CPP)
        assert "in_range" in functions, sorted(functions)
        assert len([f for f in functions if f.startswith("f@")]) == 2, "a real overload still is one"

    def test_every_call_names_a_node_the_layer_wrote(self, tmp_path: Path) -> None:
        result = _cpp(tmp_path, {
            "include/cart.h": _CPP_CART_H, "src/cart.cc": _CPP_CART_CC, "src/user.cc": _CPP_USER_CC,
        })
        written = {n.fqn for n in result.nodes}

        targets = {e.target_fqn for e in result.edges if e.edge_type == "CALLS"}
        callers = {e.source_fqn for e in result.edges if e.edge_type == "CALLS"}
        assert targets and targets <= written
        assert callers <= written, "the resolver names a caller the way the builder named its node"

    def test_a_file_analysed_alone_names_its_functions_as_the_whole_project_does(self, tmp_path: Path) -> None:
        files = {
            "include/cart.h": _CPP_CART_H, "src/cart.cc": _CPP_CART_CC, "src/user.cc": _CPP_USER_CC,
            "src/more.cc": '#include "cart.h"\nnamespace shop {\nvoid more(int x) {}\nvoid more(char c) {}\n}\n',
        }
        whole = _cpp(tmp_path, files)

        for rel in files:
            _assert_named_alike(whole, _cpp(tmp_path, files, only=rel), rel)


_PHP_TEMPLATE = "<?php\nnamespace DoctrineMigration;\nclass Template { function up() {} }\n"

# SugarCRM: legacy code in the global namespace, where each module declares its own `Popup_Picker`.
_PHP_FILES = {
    "modules/Accounts/Popup_picker.php": (
        "<?php\nclass Popup_Picker {\n    function display() {}\n}\n"
        "function get_body() { return 1; }\n"
        "function local_use() { get_body(); $p = new Popup_Picker(); $p->display(); }\n"
        "class Child_Here extends Popup_Picker {}\n"
    ),
    "modules/Contacts/Popup_picker.php": (
        "<?php\nclass Popup_Picker {\n    function display() {}\n}\nfunction get_body() { return 2; }\n"
    ),
    "modules/Common/Popup.php": (
        "<?php\nfunction remote_use() { get_body(); only_once(); $p = new Popup_Picker(); $p->display(); }\n"
        "class Child_There extends Popup_Picker {\n"
        "    function go() { $this->display(); parent::display(); }\n}\n"
    ),
    "modules/Common/once.php": "<?php\nfunction only_once() {}\n",
    "modules/Accounts/language/ru_ru.lang.php": "<?php\n$mod_strings = array();\n",
    "modules/Contacts/language/ru_ru.lang.php": "<?php\n$mod_strings = array();\n",
    "src/Migrations/Version1/Template.php": _PHP_TEMPLATE,
    "src/Migrations/Version2/Template.php": _PHP_TEMPLATE,
}


class TestPhpGlobalNamespace:
    def test_each_file_is_a_file_of_its_own(self, tmp_path: Path) -> None:
        # Named `{namespace}.{stem}` before, two `ru_ru.lang.php` of the global namespace were one node,
        # and so were two copies of one template in `namespace DoctrineMigration` (`php_namespace`).
        paths = _write(tmp_path, _PHP_FILES)
        l1 = PHPStructurePlugin().analyze_structure(context=AnalysisContext("p", tmp_path, Language.PHP, paths))
        assert l1 is not None

        files = sorted(n.fqn for n in l1.nodes if n.label == "PHPFile")
        assert files == sorted(f"p::php_file/{rel}" for rel in _PHP_FILES)
        assert l1.metadata["file_fqns"] == {rel: f"p::php_file/{rel}" for rel in _PHP_FILES}
        assert l1.metadata["named_file_fqns"] == {
            "DoctrineMigration.Template": "p::php_file/src/Migrations/Version1/Template.php",
        }, "a `use` finds a namespaced file by its class: of two copies, the first in path order"

    def test_a_global_class_and_function_are_entities_of_their_files(self, tmp_path: Path) -> None:
        result = _php(tmp_path, _PHP_FILES)

        classes = {n.fqn: n for n in result.nodes if n.label == "Class"}
        pickers = [f for f in classes if f.startswith(_PHP_CLASS + "Popup_Picker@")]
        assert len(pickers) == 2, sorted(classes)
        assert {classes[f].properties["file_path"] for f in pickers} == {
            "modules/Accounts/Popup_picker.php", "modules/Contacts/Popup_picker.php",
        }
        assert {classes[f].properties["name"] for f in pickers} == {"Popup_Picker"}, "the name stays the name"
        functions = _functions(result, _PHP)
        assert len([f for f in functions if f.startswith("get_body@")]) == 2
        defines = {(e.source_fqn, e.target_fqn) for e in result.edges if e.edge_type == "DEFINES"}
        for fqn in pickers:
            assert (f"p::file/{classes[fqn].properties['file_path']}", fqn) in defines, "its own file defines it"
        assert len([f for f in classes if f.startswith(_PHP_CLASS + "DoctrineMigration.Template")]) == 1

    def test_one_class_two_files_declare_in_a_namespace_is_one_row(self, tmp_path: Path) -> None:
        # A copied template: PHP's name rules give one class, and the resolver merges it (`_merge`).
        result = _php(tmp_path, _PHP_FILES)

        rows = [n for n in result.nodes if n.fqn == _PHP_CLASS + "DoctrineMigration.Template"]
        assert len(rows) == 1

    def test_the_caller_s_own_file_wins_and_two_other_files_are_candidates(self, tmp_path: Path) -> None:
        result = _php(tmp_path, _PHP_FILES)
        functions = _functions(result, _PHP)
        own_body = next(f for f in functions if f.startswith("get_body@")
                        and functions[f].properties["file_path"].startswith("modules/Accounts"))

        local = _calls_from(result, _PHP, next(f for f in functions if f.startswith("local_use@")))
        assert local[own_body].get("candidates") is None, "the function the caller's own file declares"
        own_display = next(t for t in local if t.endswith(".display") and "Popup_Picker@" in t)
        assert functions[own_display].properties["file_path"] == "modules/Accounts/Popup_picker.php"
        assert resolve_provenance("CALLS", local[own_display]) == "EXTRACTED"

        remote = _calls_from(result, _PHP, next(f for f in functions if f.startswith("remote_use@")))
        bodies = {t: p for t, p in remote.items() if t.startswith("get_body@")}
        displays = {t: p for t, p in remote.items() if t.endswith(".display")}
        assert len(bodies) == 2 and len(displays) == 2, sorted(remote)
        for properties in [*bodies.values(), *displays.values()]:
            assert properties["candidates"] == 2
            assert resolve_provenance("CALLS", properties) == "INFERRED"
        once = [t for t in remote if t.startswith("only_once@")]
        assert len(once) == 1 and remote[once[0]].get("candidates") is None, "declared once in the project"

    def test_a_parent_two_files_declare_is_one_of_them(self, tmp_path: Path) -> None:
        result = _php(tmp_path, _PHP_FILES)
        inherits = [(e.source_fqn, e.target_fqn, e.properties) for e in result.edges if e.edge_type == "INHERITS"]

        here = [(t, p) for s, t, p in inherits if "Child_Here@" in s]
        assert len(here) == 1 and "candidates" not in here[0][1], "the parent its own file declares"
        there = [(t, p) for s, t, p in inherits if "Child_There@" in s]
        assert len(there) == 2
        for _, properties in there:
            assert properties["candidates"] == 2 and properties["provenance"] == "INFERRED"

    def test_a_method_inherited_from_a_parent_two_files_declare_is_each_of_theirs(self, tmp_path: Path) -> None:
        result = _php(tmp_path, _PHP_FILES)
        go = next(f for f in _functions(result, _PHP) if f.startswith("Child_There@") and f.endswith(".go"))

        displays = _calls_from(result, _PHP, go)
        assert len(displays) == 2 and all(t.endswith(".display") for t in displays), sorted(displays)
        for properties in displays.values():
            assert properties["candidates"] == 2 and resolve_provenance("CALLS", properties) == "INFERRED"

    def test_names_two_files_spell_in_two_cases_are_one_name(self, tmp_path: Path) -> None:
        # huge-crm, 2026-10-01: `Translate()` and `translate()` in two files; PHP names are case-insensitive.
        result = _php(tmp_path, {
            "a.php": "<?php\nfunction Translate() {}\n",
            "b.php": "<?php\nfunction translate() {}\n",
            "c.php": "<?php\nfunction caller() { translate(); }\n",
        })
        caller = next(f for f in _functions(result, _PHP) if f.startswith("caller@"))

        calls = _calls_from(result, _PHP, caller)
        assert len(calls) == 2 and all(p["candidates"] == 2 for p in calls.values()), calls

    def test_a_class_is_never_its_own_parent_and_parents_that_lead_back_end(self, tmp_path: Path) -> None:
        # big-crm, 2026-10-01: the lookup recursed without end through parents that lead back to each other.
        result = _php(tmp_path, {
            "x1.php": "<?php\nclass Foo { function base() {} }\n",
            "x2.php": "<?php\nclass Foo extends Foo { function z() { $this->base(); } }\n",
            "a1.php": "<?php\nclass A extends B {}\n",
            "a2.php": "<?php\nclass A extends B {}\n",
            "b1.php": "<?php\nclass B extends A {}\n",
            "b2.php": "<?php\nclass B extends A { function m() {} }\n",
            "c.php": "<?php\nfunction caller() { $a = new A(); $a->m(); $a->nothing(); }\n",
        })
        classes = {n.properties["file_path"]: n.fqn for n in result.nodes if n.label == "Class"}

        inherits = {(e.source_fqn, e.target_fqn) for e in result.edges if e.edge_type == "INHERITS"}
        assert (classes["x2.php"], classes["x1.php"]) in inherits
        assert not any(source == target for source, target in inherits)
        z = classes["x2.php"].removeprefix(_PHP_CLASS) + ".z"
        assert list(_calls_from(result, _PHP, z)) == [classes["x1.php"].removeprefix(_PHP_CLASS) + ".base"]
        caller = next(f for f in _functions(result, _PHP) if f.startswith("caller@"))
        assert list(_calls_from(result, _PHP, caller)) == [classes["b2.php"].removeprefix(_PHP_CLASS) + ".m"]

    def test_every_call_names_a_node_the_layer_wrote(self, tmp_path: Path) -> None:
        result = _php(tmp_path, _PHP_FILES)
        written = {n.fqn for n in result.nodes}

        for kind in ("CALLS", "INHERITS", "DEFINES"):
            edges = [e for e in result.edges if e.edge_type == kind]
            assert {e.target_fqn for e in edges} <= written | {e.target_fqn for e in edges if "::file/" in e.target_fqn}
        callers = {e.source_fqn for e in result.edges if e.edge_type == "CALLS"}
        assert callers <= written

    def test_a_file_analysed_alone_names_its_entities_as_the_whole_project_does(self, tmp_path: Path) -> None:
        whole = _php(tmp_path, _PHP_FILES)

        for rel in _PHP_FILES:
            _assert_named_alike(whole, _php(tmp_path, _PHP_FILES, only=rel), rel)


_PY_MODULE = """\
from typing import overload


@overload
def process(data: str) -> str: ...
@overload
def process(data: int) -> int: ...
def process(data):
    if data:
        return data
    return None


def rebound():
    return 1


def rebound():
    return 2


class Buffer:
    @property
    def contents(self) -> str:
        return self._contents

    @contents.setter
    def contents(self, value: str) -> None:
        if value:
            self._contents = value

    @contents.deleter
    def contents(self) -> None:
        del self._contents

    def other(self):
        pass


class Overwritten:
    pass


class Overwritten:
    def kept(self):
        pass


def make_apps():
    from fastapi import FastAPI

    def first():
        app = FastAPI()

        @app.get("/echo")
        def echo():
            return 1

    def second():
        app = FastAPI()

        @app.get("/echo")
        def echo():
            return 2
"""


class TestPythonOneNamePerBinding:
    """Python binds a name to its last definition: `@overload` stubs yield to the implementation, a
    property's getter, setter and deleter are one property, and a name defined twice is its last."""

    def test_each_name_a_scope_binds_is_one_row(self, tmp_path: Path) -> None:
        result = _python(tmp_path, {"pkg/mod.py": _PY_MODULE})

        rows = [(n.label, n.fqn) for n in result.nodes if n.label in ("Class", "Function", "Endpoint")]
        assert len(rows) == len(set(rows)), sorted(r for r in rows if rows.count(r) > 1)

    def test_the_implementation_stands_for_its_overloads(self, tmp_path: Path) -> None:
        result = _python(tmp_path, {"pkg/mod.py": _PY_MODULE})
        process = _functions(result, "p::python_function/")["pkg.mod.process"]

        assert process.properties["signature"] == "def process(data)"
        lines = _PY_MODULE.splitlines()
        assert process.properties["start_line"] == lines.index("def process(data):") + 1

    def test_a_property_is_one_method_with_all_its_accessors(self, tmp_path: Path) -> None:
        result = _python(tmp_path, {"pkg/mod.py": _PY_MODULE})
        contents = _functions(result, "p::python_function/")["pkg.mod.Buffer.contents"]
        buffer = next(n for n in result.nodes if n.fqn == "p::python_class/pkg.mod.Buffer")

        lines = _PY_MODULE.splitlines()
        assert contents.properties["start_line"] == lines.index("    def contents(self) -> str:") + 1
        assert contents.properties["end_line"] == lines.index("        del self._contents") + 1
        assert buffer.properties["methods_count"] == 2, "contents and other"

    def test_a_name_defined_twice_is_its_last_definition(self, tmp_path: Path) -> None:
        result = _python(tmp_path, {"pkg/mod.py": _PY_MODULE})
        lines = _PY_MODULE.splitlines()

        rebound = _functions(result, "p::python_function/")["pkg.mod.rebound"]
        assert rebound.properties["start_line"] == len(lines) - lines[::-1].index("def rebound():")
        overwritten = next(n for n in result.nodes if n.fqn == "p::python_class/pkg.mod.Overwritten")
        assert overwritten.properties["methods_count"] == 1, "the class that stands is the second"

    def test_a_route_two_functions_of_a_module_declare_is_one_endpoint(self, tmp_path: Path) -> None:
        result = _python(tmp_path, {"pkg/mod.py": _PY_MODULE})

        echoes = [n for n in result.nodes if n.label == "Endpoint" and n.properties.get("path") == "/echo"]
        assert len(echoes) == 1

    def test_a_file_analysed_alone_names_its_entities_as_the_whole_project_does(self, tmp_path: Path) -> None:
        files = {
            "pkg/mod.py": _PY_MODULE, "pkg/other.py": "from pkg.mod import process\n\ndef use():\n    process(1)\n",
        }
        whole = _python(tmp_path, files)

        for rel in files:
            _assert_named_alike(whole, _python(tmp_path, files, only=rel), rel)


_TS_FIELD = """\
export class Field {
    private v = 0;
    get value(): number {
        return this.v;
    }
    set value(next: number) {
        if (next > 0) {
            this.v = next;
        }
    }
    reset(): void {
        this.v = 0;
    }
}
"""


class TestTypeScriptAccessors:
    """`get value()` and `set value(v)` are one property, which TS and JS name once: two method rows of
    one fqn, of which the graph kept the setter (measured 2026-10-06: big-crm 100, huge-crm 12 — all such
    pairs, `BaseField.value`, minified `Ui.dirty`)."""

    def test_a_getter_and_its_setter_are_one_node_spanning_both(self, tmp_path: Path) -> None:
        # The halves alone, in classes of their own, are the measure the pair is held to.
        lines = _TS_FIELD.splitlines(keepends=True)
        halves = {"getter": lines[0] + "".join(lines[2:5]) + "}\n", "setter": lines[0] + "".join(lines[5:10]) + "}\n"}
        for ext, language in (("ts", Language.TYPESCRIPT), ("js", Language.JAVASCRIPT)):
            root = tmp_path / ext
            files = {"src/field": _TS_FIELD, "src/getter": halves["getter"], "src/setter": halves["setter"]}
            if ext == "js":
                files = {rel: text.replace(": number", "").replace(": void", "").replace("private v", "v")
                         for rel, text in files.items()}
            result = _layer3(root, language, TypeScriptStructurePlugin(), TypeScriptMetricsPlugin(),
                             _write(root, {f"{rel}.{ext}": text for rel, text in files.items()}))

            rows = Counter((n.label, n.fqn) for n in result.nodes if n.label == "Function")
            value = "p::ts_function/field.Field.value"
            assert rows[("Function", value)] == 1, (ext, rows)
            node, getter, setter = (
                next(n for n in result.nodes if n.fqn == f"p::ts_function/{module}.Field.value").properties
                for module in ("field", "getter", "setter")
            )
            assert (node["start_line"], node["end_line"]) == (3, 10), ext
            assert node["is_accessor"] is True
            assert setter["cognitive_complexity"] > 0, "the control half must carry something to add"
            for key in ("loc", "cognitive_complexity"):
                assert node[key] == getter[key] + setter[key], (ext, key)
            cls = next(n for n in result.nodes if n.label == "Class" and n.fqn.endswith("field.Field"))
            assert cls.properties["methods_count"] == 2, ext   # value and reset
            members = [e.target_fqn for e in result.edges if e.edge_type == "HAS_METHOD"]
            assert members.count(value) == 1, ext

    def test_a_method_defined_twice_is_the_later_definition(self, tmp_path: Path) -> None:
        # A class body binds a name to its last definition, as Python's does.
        text = "class Box {\n    open() { return 1; }\n    open() {\n        return 2;\n    }\n}\n"
        result = _layer3(tmp_path, Language.JAVASCRIPT, TypeScriptStructurePlugin(), TypeScriptMetricsPlugin(),
                         _write(tmp_path, {"box.js": text}))

        opened = [n for n in result.nodes if n.fqn == "p::ts_function/box.Box.open"]
        assert [(n.properties["start_line"], n.properties["end_line"]) for n in opened] == [(3, 5)]
        members = [e.target_fqn for e in result.edges if e.edge_type == "HAS_METHOD"]
        assert members == ["p::ts_function/box.Box.open"]

    def test_a_function_declared_twice_in_a_module_is_the_later_declaration(self, tmp_path: Path) -> None:
        # big-crm `menu.js` declares `closeMenusOrig` twice (2026-10-06); the later one is what the name holds.
        text = "function close() { return 1; }\nfunction close() {\n    return 2;\n}\nfunction open() { return 3; }\n"
        result = _layer3(tmp_path, Language.JAVASCRIPT, TypeScriptStructurePlugin(), TypeScriptMetricsPlugin(),
                         _write(tmp_path, {"menu.js": text}))

        closed = [n for n in result.nodes if n.fqn == "p::ts_function/menu.close"]
        assert [(n.properties["start_line"], n.properties["end_line"]) for n in closed] == [(2, 4)]
        defined = [e.target_fqn for e in result.edges if e.edge_type == "DEFINES"]
        assert defined.count("p::ts_function/menu.close") == 1, defined
        assert "p::ts_function/menu.open" in defined


_TWO_MODULES = {
    "moda/src/org/x/Utils.{ext}": "{head}\n{body_a}\n",
    "modb/src/org/x/Utils.{ext}": "{head}\n{body_b}\n",
}


def _two_modules(ext: str, head: str, body_a: str, body_b: str) -> dict[str, str]:
    return {rel.format(ext=ext): text.format(head=head, body_a=body_a, body_b=body_b)
            for rel, text in _TWO_MODULES.items()}


def _one_row_each(result: AnalysisResult, cls_fqn: str, members: list[str], first: str, files: list[str]) -> None:
    rows = Counter((n.label, n.fqn) for n in result.nodes if n.label in ("Class", "Function"))
    assert rows[("Class", cls_fqn)] == 1, rows
    for member in members:
        assert rows[("Function", member)] == 1, (member, rows)
    cls = next(n for n in result.nodes if n.label == "Class" and n.fqn == cls_fqn)
    assert cls.properties["file_path"] == first
    definers = {e.source_fqn for e in result.edges if e.edge_type == "DEFINES" and e.target_fqn == cls_fqn}
    assert {f"p::file/{f}" for f in files} <= definers, definers


class TestOneNameInTwoModules:
    """Two Maven modules shipping one class (keycloak `org.keycloak.utils.ServicesUtils` in
    `model/storage` and in `services`), two programs of one C++ tree each defining
    `leveldb::RandomGenerator`: the language names them alike, so they are one node — the first by
    path, which every file declaring it DEFINES — and each of its members one node. Measured
    2026-10-06 before: keycloak 49 functions and 6 classes written twice a run, leveldb 10 classes."""

    def test_a_java_class_two_modules_declare_is_one_row_and_so_is_each_member(self, tmp_path: Path) -> None:
        files = _two_modules(
            "java", "package org.x;",
            "public class Utils {\n    public static int timeBound(int a) { return a; }\n}",
            "public class Utils {\n    public static int timeBound(int a) { return a + 1; }\n"
            "    public static int onlyHere() { return 2; }\n}",
        )

        result = _java(tmp_path, files)

        _one_row_each(result, "p::java_class/org.x.Utils",
                      [_JAVA + "org.x.Utils.timeBound", _JAVA + "org.x.Utils.onlyHere"],
                      "moda/src/org/x/Utils.java", sorted(files))

    def test_a_kotlin_class_two_modules_declare_is_one_row(self, tmp_path: Path) -> None:
        files = _two_modules("kt", "package org.x", "class Utils {\n    fun bound(a: Int) = a\n}",
                             "class Utils {\n    fun bound(a: Int) = a + 1\n}")

        result = _kotlin(tmp_path, files)

        _one_row_each(result, "p::kotlin_class/org.x.Utils", [_KOTLIN + "org.x.Utils.bound"],
                      "moda/src/org/x/Utils.kt", sorted(files))

    def test_a_cpp_class_two_programs_define_is_one_row(self, tmp_path: Path) -> None:
        files = {
            "db/db_bench.cc": "namespace x {\nclass Gen {\n public:\n  int next() { return 1; }\n};\n}\n",
            "util/histogram_bench.cc": "namespace x {\nclass Gen {\n public:\n  int next() { return 2; }\n};\n}\n",
        }

        result = _cpp(tmp_path, files)

        _one_row_each(result, "p::cpp_class/x.Gen", [_CPP + "x.Gen.next"], "db/db_bench.cc", sorted(files))


def test_cpp_parameter_types_keep_what_overloads_differ_by() -> None:
    source = b"""
void a(void);
void b(const int x, int* const p, const std::string& s, char buf[16], ...);
void c(std::vector<std::string> v, int&& r, const char* const* argv);
struct S { int at(int i) const; void f(int = 3); };
"""
    tree = get_parser("cpp").parse(source)
    declarators = [node for node in _walk(tree.root_node) if node.type == "function_declarator"]
    a, b, c, at, f = declarators

    assert cpp_parameter_types(a) == ()
    assert cpp_parameter_types(b) == ("int", "int*", "const string&", "char*", "...")
    assert cpp_parameter_types(c) == ("vector<string>", "int&&", "const char*const*")
    assert cpp_parameter_types(at) == ("int", ")const")
    assert cpp_parameter_types(f) == ("int",)


def test_csharp_parameter_types_keep_what_overloads_differ_by() -> None:
    source = b"""class A : I {
        static A() {}
        A() {}
        void M<T>([NotNull] ref T x, out int y, params string[] rest) {}
        void M(in int? a, List< int > b, (int, string) c, int d = 3) {}
        void I.N(this string s) {}
    }"""
    tree = get_parser("csharp").parse(source)
    body = tree.root_node.children[0].child_by_field_name("body")
    assert body is not None
    static, instance, generic, plain, explicit = body.named_children

    assert csharp_parameter_types(static) == ("static",)
    assert csharp_parameter_types(instance) == ()
    assert csharp_parameter_types(generic) == ("<1>", "ref T", "out int", "string[]")
    assert csharp_parameter_types(plain) == ("in int?", "List<int>", "(int,string)", "int")
    assert csharp_parameter_types(explicit) == ("I.", "string")


def test_kotlin_parameter_types_read_the_receiver_and_drop_names_defaults_and_annotations() -> None:
    source = (
        b"fun <T> Map<String, T>.pick(@Ann key: String, width: Int = 2, block: (T) -> Unit,"
        b" opt: Int?, vararg rest: List< String >) {}\n"
        b"fun plain() {}\n"
    )
    tree = get_parser("kotlin").parse(source)
    pick, plain = (node for node in tree.root_node.children if node.type == "function_declaration")

    assert kotlin_parameter_types(pick) == (
        "Map<String,T>.", "String", "Int", "(T)->Unit", "Int?", "List<String>...",
    )
    assert kotlin_parameter_types(plain) == ()


def test_java_parameter_types_drop_names_annotations_generics_and_modifiers() -> None:
    source = b"class C { void m(final @NonNull java.util.List<String> a, int b[], Map<K, List<V>>... rest) {} }"
    tree = get_parser("java").parse(source)
    method = next(
        node for node in _walk(tree.root_node) if node.type == "method_declaration"
    )

    assert java_parameter_types(method) == ("java.util.List", "int[]", "Map...")


def _walk(node):  # noqa: ANN001, ANN202
    yield node
    for child in node.children:
        yield from _walk(child)
