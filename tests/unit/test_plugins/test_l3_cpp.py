"""Unit tests for L3 C++ Metrics Plugin."""

from __future__ import annotations

from pathlib import Path

import pytest
from ai_council_plugins.context import AnalysisContext, AnalysisResult, Language
from ai_council_plugins.l1_structure.cpp import CppStructurePlugin
from ai_council_plugins.l3_metrics._identity import overload_base
from ai_council_plugins.l3_metrics.cpp import CppMetricsPlugin


@pytest.fixture
def l1_plugin() -> CppStructurePlugin:
    return CppStructurePlugin()


@pytest.fixture
def l3_plugin() -> CppMetricsPlugin:
    return CppMetricsPlugin()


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
    ctx_l1 = AnalysisContext("proj1", project_path, Language.CPP, file_list)
    l1 = l1_plugin.analyze_structure(context=ctx_l1)
    ctx_l3 = AnalysisContext(
        "proj1", project_path, Language.CPP, file_list,
        previous_results={"L1_structure": l1},
    )
    l3 = l3_plugin.compute_metrics(context=ctx_l3)
    assert l3 is not None
    return l3


SAMPLE = """\
namespace App {
class Animal {
public:
  int legs;
  virtual int speak(int volume) { if (volume > 0 && volume < 11) return volume; return 0; }
};
class Dog : public Animal {
public:
  int breed;
};
struct Point { int x; int y; };
}
int freeFn(int a) { return a; }
"""


class TestClasses:
    def test_class_and_struct(self, l1_plugin, l3_plugin, tmp_path: Path) -> None:
        result = _run(l1_plugin, l3_plugin, tmp_path, {"src/a.cpp": SAMPLE})
        classes = {n.properties["name"]: n for n in result.nodes if n.label == "Class"}
        assert {"Animal", "Dog", "Point"} <= set(classes)
        assert classes["Point"].properties["is_struct"] is True
        assert classes["Animal"].fqn == "proj1::cpp_class/App.Animal"
        assert classes["Animal"].properties["language"] == "cpp"

    def test_public_attributes(self, l1_plugin, l3_plugin, tmp_path: Path) -> None:
        result = _run(l1_plugin, l3_plugin, tmp_path, {"src/a.cpp": SAMPLE})
        animal = next(n for n in result.nodes if n.label == "Class" and n.properties["name"] == "Animal")
        # public: legs (speak is a method, not a field)
        assert animal.properties["public_attributes_count"] == 1

    def test_inherits(self, l1_plugin, l3_plugin, tmp_path: Path) -> None:
        result = _run(l1_plugin, l3_plugin, tmp_path, {"src/a.cpp": SAMPLE})
        inherits = [e for e in result.edges if e.edge_type == "INHERITS"]
        assert any(e.target_fqn.endswith("cpp_class/App.Animal") for e in inherits)

    def test_namespace_contains_class(self, l1_plugin, l3_plugin, tmp_path: Path) -> None:
        result = _run(l1_plugin, l3_plugin, tmp_path, {"src/a.cpp": SAMPLE})
        contains = [
            e for e in result.edges
            if e.edge_type == "CONTAINS"
            and e.source_fqn.endswith("cpp_namespace/App")
            and "cpp_class" in e.target_fqn
        ]
        assert contains


class TestFunctions:
    def test_method_complexity(self, l1_plugin, l3_plugin, tmp_path: Path) -> None:
        result = _run(l1_plugin, l3_plugin, tmp_path, {"src/a.cpp": SAMPLE})
        speak = next(n for n in result.nodes if n.label == "Function" and n.properties["name"] == "speak")
        # base 1 + if + 2 boolean ops (&&, <) => actually && only counts as boolean op
        assert speak.properties["cyclomatic_complexity"] >= 2
        assert speak.properties["is_method"] is True
        assert speak.properties["params_count"] == 1

    def test_free_function(self, l1_plugin, l3_plugin, tmp_path: Path) -> None:
        result = _run(l1_plugin, l3_plugin, tmp_path, {"src/a.cpp": SAMPLE})
        free = [n for n in result.nodes if n.label == "Function" and n.properties["name"] == "freeFn"]
        assert free and free[0].properties["is_method"] is False


class TestIncludeGuard:
    def test_classes_inside_include_guard(self, l1_plugin, l3_plugin, tmp_path: Path) -> None:
        # #ifndef guards wrap the file in preproc nodes — classes must still be found.
        guarded = (
            "#ifndef SHAPE_H\n#define SHAPE_H\n"
            "namespace geo { class Shape { public: virtual double area() const; }; }\n"
            "#endif\n"
        )
        result = _run(l1_plugin, l3_plugin, tmp_path, {"include/shape.hpp": guarded})
        names = {n.properties["name"] for n in result.nodes if n.label == "Class"}
        assert "Shape" in names


class TestEveryRecordIsOneNode:
    """Each class of the program is one Class node, named where C++ puts it. Found 2026-09-24: a forward
    declaration wrote a second, empty node under the definition's name (the graph keeps whichever
    is written last), and a class nested in a class, defined outside its class, declared together with
    a variable, or in a C++17 `namespace A::B` was missing or misnamed."""

    def test_a_forward_declaration_is_not_a_class(self, l1_plugin, l3_plugin, tmp_path: Path) -> None:
        result = _run(l1_plugin, l3_plugin, tmp_path, {
            "src/cart.h": (
                "namespace shop {\nclass Cart {\npublic:\n    void add(int x) {}\n"
                "    int size() const { return 0; }\n};\n}\n"
            ),
            "src/z_user.h": "namespace shop {\nclass Cart;\n}\nnamespace lib {\nclass Opaque;\n}\n",
        })

        carts = [n for n in result.nodes if n.label == "Class" and n.fqn.endswith("/shop.Cart")]
        assert [(n.properties["methods_count"], n.properties["file_path"]) for n in carts] == [(2, "src/cart.h")]
        assert not [n for n in result.nodes if n.label == "Class" and n.fqn.endswith("/lib.Opaque")]

    def test_nested_classes_and_their_methods(self, l1_plugin, l3_plugin, tmp_path: Path) -> None:
        result = _run(l1_plugin, l3_plugin, tmp_path, {
            "src/o.h": (
                "namespace ui {\nclass Outer {\n    class Inner {\n        void a() {}\n    };\n"
                "    struct Leaf { int v; } leaf_;\n};\n}\n"
            ),
        })

        fqns = {n.fqn.split("/", 1)[1] for n in result.nodes if n.label in ("Class", "Function")}
        assert {"ui.Outer", "ui.Outer.Inner", "ui.Outer.Leaf", "ui.Outer.Inner.a"} <= fqns
        assert ("proj1::cpp_class/ui.Outer.Inner", "proj1::cpp_function/ui.Outer.Inner.a") in {
            (e.source_fqn, e.target_fqn) for e in result.edges if e.edge_type == "HAS_METHOD"
        }

    def test_a_class_defined_outside_its_enclosing_class(self, l1_plugin, l3_plugin, tmp_path: Path) -> None:
        """The pimpl idiom: `struct Widget::Impl { ... };` in the source file."""
        result = _run(l1_plugin, l3_plugin, tmp_path, {
            "src/w.h": "namespace ui {\nclass Widget {\n    struct Impl;\n    Impl* impl_;\n};\n}\n",
            "src/w.cpp": '#include "w.h"\nnamespace ui {\nstruct Widget::Impl {\n    void draw() {}\n};\n}\n',
        })

        fqns = {n.fqn.split("/", 1)[1] for n in result.nodes if n.label in ("Class", "Function")}
        assert {"ui.Widget.Impl", "ui.Widget.Impl.draw"} <= fqns

    def test_a_record_declared_with_a_variable_and_a_cpp17_namespace(
        self, l1_plugin, l3_plugin, tmp_path: Path,
    ) -> None:
        result = _run(l1_plugin, l3_plugin, tmp_path, {
            "src/p.cpp": "namespace geo::flat {\nstruct Point {\n    int x;\n} origin;\nvoid move() {}\n}\n",
        })

        fqns = {n.fqn.split("/", 1)[1] for n in result.nodes if n.label in ("Class", "Function")}
        assert {"geo.flat.Point", "geo.flat.move"} <= fqns

    def test_a_member_template_is_a_method(self, l1_plugin, l3_plugin, tmp_path: Path) -> None:
        result = _run(l1_plugin, l3_plugin, tmp_path, {
            "src/b.h": (
                "class Box {\npublic:\n    template <typename T> void put(T v);\n"
                "    template <typename T> T get() const;\n};\n"
            ),
            "src/b.cpp": (
                '#include "b.h"\ntemplate <typename T>\nvoid Box::put(T v) {\n    if (v) {\n        return;\n    }\n}\n'
            ),
        })

        methods = {n.fqn.rsplit("/", 1)[1]: n.properties for n in result.nodes if n.label == "Function"}
        assert set(methods) == {"Box.put", "Box.get"}
        assert (methods["Box.put"]["cyclomatic_complexity"], methods["Box.get"]["is_abstract"]) == (2, False)

    def test_a_class_whose_head_carries_an_export_macro(self, l1_plugin, l3_plugin, tmp_path: Path) -> None:
        """`class LEVELDB_EXPORT Status { ... };` — found 2026-09-24 on leveldb: read as a FUNCTION `Status` whose
        return type is `class LEVELDB_EXPORT`; the class, its methods and its bases were missing. The macro
        (a visibility attribute) is what the preprocessor removes, and so does the reader."""
        result = _run(l1_plugin, l3_plugin, tmp_path, {
            "include/db.h": (
                "namespace leveldb {\nclass Base {};\nclass LEVELDB_EXPORT Status {\n public:\n"
                "  bool ok() const { return true; }\n};\nclass LEVELDB_EXPORT DB : public Base {\n public:\n"
                "  virtual ~DB();\n  virtual Status Put(int k) = 0;\n};\ntemplate <typename T>\nclass API Box {\n"
                "  T get() const;\n};\nclass API Final final {\n  void f();\n};\n}\n"
            ),
        })

        classes = {n.fqn.split("/", 1)[1] for n in result.nodes if n.label == "Class"}
        functions = {n.fqn.split("/", 1)[1] for n in result.nodes if n.label == "Function"}
        assert {"leveldb.Status", "leveldb.DB", "leveldb.Box", "leveldb.Final"} <= classes
        assert functions == {"leveldb.Status.ok", "leveldb.DB.Put", "leveldb.Box.get", "leveldb.Final.f"}
        assert ("leveldb.DB", "leveldb.Base") in {
            (e.source_fqn.split("/", 1)[1], e.target_fqn.split("/", 1)[1])
            for e in result.edges if e.edge_type == "INHERITS"
        }
        status = next(n for n in result.nodes if n.fqn.endswith("/leveldb.Status"))
        assert (status.properties["start_line"], status.properties["end_line"]) == (3, 6)

    def test_a_declaration_with_a_trailing_annotation_macro(self, l1_plugin, l3_plugin, tmp_path: Path) -> None:
        """`port::CondVar cv GUARDED_BY(mu);`, `void Foo() EXCLUSIVE_LOCKS_REQUIRED(mu);` — found 2026-09-24 on
        leveldb: read as a method named after the macro (`GUARDED_BY`, 19 such nodes), the field or the
        method it annotates lost."""
        result = _run(l1_plugin, l3_plugin, tmp_path, {
            "src/state.h": (
                "namespace port {\nclass Mutex {};\nclass CondVar {\npublic:\n    void Wait();\n};\n}\n"
                "class Status {};\nstruct SharedState {\n    port::Mutex mu;\n    port::CondVar cv GUARDED_BY(mu);\n"
                "    int total GUARDED_BY(mu);\n    Status last GUARDED_BY(mu);\n"
                "    Status* const first GUARDED_BY(mu);\n"
                "    void Foo() EXCLUSIVE_LOCKS_REQUIRED(mu);\n"
                "    Status Bar() LOCKS_EXCLUDED(mu) { return Status(); }\n"
                "    void Add(int count) LOCKS_EXCLUDED(mu) {\n"
                "        if (count) {\n            return;\n        }\n    }\n"
                "    void AssertHeld() ASSERT_EXCLUSIVE_LOCK() {}\n"
                "    explicit SharedState(port::Mutex* m) EXCLUSIVE_LOCK_FUNCTION(m) : total(0) {}\n"
                "    ~SharedState() UNLOCK_FUNCTION() {}\n};\n"
            ),
        })

        functions = {n.fqn.split("/", 1)[1]: n.properties for n in result.nodes if n.label == "Function"}
        assert set(functions) == {
            "port.CondVar.Wait", "SharedState.Foo", "SharedState.Bar", "SharedState.Add", "SharedState.AssertHeld",
            "SharedState.SharedState", "SharedState.~SharedState",
        }
        assert functions["SharedState.Add"]["cyclomatic_complexity"] == 2
        state = next(n for n in result.nodes if n.fqn.endswith("/SharedState"))
        assert state.properties["public_attributes_count"] == 5

    def test_control_a_macro_between_a_type_and_a_function_name_leaves_the_function(
        self, l1_plugin, l3_plugin, tmp_path: Path,
    ) -> None:
        """`int JSON_API snprintf_(char* out, size_t size, ...) { ... }` (jsoncpp), `void WINAPI Foo(HANDLE);`:
        the same shape as `int total GUARDED_BY(mu);`, but the declarator is the function — found 2026-09-24
        erased by the first cut of the annotation rule, which turned the rest of the file to rubble."""
        result = _run(l1_plugin, l3_plugin, tmp_path, {
            "src/v.cpp": (
                "int JSON_API format(char* out, int size) {\n    return size;\n}\nvoid WINAPI Close(HANDLE);\n"
                "namespace Json {\nclass Value {\n    void init() {}\n"
                "    HANDLE handle_;\n    void WINAPI Close(HANDLE);\n};\n}\n"
            ),
        })

        functions = {n.fqn.split("/", 1)[1]: n.properties for n in result.nodes if n.label == "Function"}
        assert set(functions) == {"format", "Json.Value.init", "Json.Value.Close"}
        assert functions["Json.Value.init"]["start_line"] == 7

    def test_an_erased_annotation_keeps_every_line_where_it_was(self, l1_plugin, l3_plugin, tmp_path: Path) -> None:
        result = _run(l1_plugin, l3_plugin, tmp_path, {
            "src/s.h": (
                "class Mutex {};\nstruct State {\n    Mutex mu;\n    int total GUARDED_BY(\n        mu);\n"
                "    void Foo() EXCLUSIVE_LOCKS_REQUIRED(\n        mu);\n    void Bar() {}\n};\n"
            ),
        })

        bar = next(n for n in result.nodes if n.fqn.endswith("/State.Bar"))
        assert (bar.properties["start_line"], bar.properties["end_line"]) == (8, 8)

    def test_control_a_constructor_after_a_misread_one_keeps_its_declarator(
        self, l1_plugin, l3_plugin, tmp_path: Path,
    ) -> None:
        """A constructor has no type either: after one tree-sitter could not close (leveldb's `Limiter`, an `#if`
        inside its initializer list), `Limiter(const Limiter&) = delete;` is not an annotation to erase."""
        from ai_council_plugins.l3_metrics._cfamily import _misread_macros
        from ai_council_plugins.l3_metrics._treesitter_base import parse_source

        source = (
            b"class Limiter {\n public:\n  Limiter(int max)\n      :\n#if !defined(NDEBUG)\n        max_(max),\n"
            b"#endif\n        allowed_(max) {}\n\n  Limiter(Token) {}\n  Limiter(const Limiter&) = delete;\n"
            b"  void Acquire() {}\n};\n"
        )

        erased = [source[start:end] for start, end in _misread_macros(parse_source(source, "cpp").root_node)]
        assert not [text for text in erased if text.startswith(b"Limiter")]

    def test_a_deprecation_macro_before_a_declaration(self, l1_plugin, l3_plugin, tmp_path: Path) -> None:
        """`JSONCPP_DEPRECATED("Use setComment(String const&) instead.")` before a member (jsoncpp's `value.h`):
        the class head became an error node, `namespace Json` closed at the class's `};`, and `Path`
        was read at the global scope."""
        result = _run(l1_plugin, l3_plugin, tmp_path, {
            "include/value.h": (
                "namespace Json {\nclass Value {\npublic:\n"
                "  JSONCPP_DEPRECATED(\"Use setComment(String const&) instead.\")\n"
                "  void setComment(const char* comment, int placement);\n"
                "  void setComment(const char* comment, int len, int placement) {\n    setComment(comment, len);\n  }\n"
                "};\nclass Path {\npublic:\n  void makePath() {}\n};\n"
                "JSONCPP_DEPRECATED(\"old\")\nvoid helper(int a);\n}\n"
            ),
        })

        classes = {n.fqn.split("/", 1)[1] for n in result.nodes if n.label == "Class"}
        functions = {n.fqn.split("/", 1)[1] for n in result.nodes if n.label == "Function"}
        assert classes == {"Json.Value", "Json.Path"}
        assert {overload_base(f) for f in functions} == {"Json.Value.setComment", "Json.Path.makePath"}
        assert len([f for f in functions if f.startswith("Json.Value.setComment@")]) == 2, "two overloads, two nodes"

    def test_control_a_variable_of_an_elaborated_type_stays_a_variable(
        self, l1_plugin, l3_plugin, tmp_path: Path,
    ) -> None:
        result = _run(l1_plugin, l3_plugin, tmp_path, {
            "src/t.cpp": "#include <ctime>\nstruct timespec ts{};\nclass Clock {\n    struct timespec now_{};\n};\n",
        })

        assert {n.properties["name"] for n in result.nodes if n.label == "Class"} == {"Clock"}

    def test_a_function_pointer_member_is_data_not_a_method(self, l1_plugin, l3_plugin, tmp_path: Path) -> None:
        result = _run(l1_plugin, l3_plugin, tmp_path, {
            "src/o.h": "struct Ops {\n    int (*run)(void);\n    int count() const;\n};\n",
        })

        assert [n.fqn.rsplit("/", 1)[1] for n in result.nodes if n.label == "Function"] == ["Ops.count"]
        ops = next(n for n in result.nodes if n.label == "Class")
        assert (ops.properties["methods_count"], ops.properties["public_attributes_count"]) == (1, 1)

    def test_each_function_is_one_node(self, l1_plugin, l3_plugin, tmp_path: Path) -> None:
        """A method declared in its class and defined outside it is one node, and it is the definition
        that carries the body. Overloads of one name are nodes of their own (node identity, 2026-10-01:
        this test used to assert that `add(int)` and `add(double)` were one node — the defect itself)."""
        result = _run(l1_plugin, l3_plugin, tmp_path, {
            # The header sorts first: the declaration is read before the definition.
            "include/cart.h": (
                "class Cart {\npublic:\n    void add(int x);\n    void add(double x);\n    void clear() {}\n};\n"
            ),
            "src/cart.cpp": (
                '#include "cart.h"\nvoid Cart::add(int x) {\n    if (x) {\n        return;\n    }\n}\n'
                "void Cart::add(double x) {}\n"
            ),
        })

        functions = {n.fqn.rsplit("/", 1)[1]: n for n in result.nodes if n.label == "Function"}
        adds = sorted(f for f in functions if f.startswith("Cart.add@"))
        assert sorted(functions) == sorted([*adds, "Cart.clear"]) and len(adds) == 2
        by_signature = {functions[f].properties["signature"]: functions[f] for f in adds}
        add_int = by_signature["add(int x)"]
        assert (add_int.properties["file_path"], add_int.properties["cyclomatic_complexity"]) == ("src/cart.cpp", 2)
        assert by_signature["add(double x)"].properties["cyclomatic_complexity"] == 1
        assert ("proj1::cpp_file/src/cart.cpp", add_int.fqn) in {
            (e.source_fqn, e.target_fqn) for e in result.edges if e.edge_type == "DEFINES"
        }


class TestSkips:
    def test_skips_python(self, l3_plugin, tmp_path: Path) -> None:
        ctx = AnalysisContext("proj1", tmp_path, Language.PYTHON, [])
        assert l3_plugin.compute_metrics(context=ctx) is None


class TestAMethodDefinedOutsideItsClass:
    """C++ declares a method in the class and defines it outside: `void Cart::add(int x) { ... }`.

    Measured 2026-09-24: the definition — the part with the body, the complexity and the calls — became
    a free function `shop.add`, and the class kept a body-less node marked abstract.
    """

    HEADER = (
        "namespace shop {\nclass Cart {\npublic:\n    void add(int x);\n    int size() const { return n; }\n"
        "private:\n    int n;\n};\n}\n"
    )
    SOURCE = (
        '#include "cart.h"\nnamespace shop {\nvoid Cart::add(int x) {\n    if (x > 0) {\n        n += x;\n    }\n}\n}\n'
    )

    def test_the_definition_is_the_method_its_class_declares(self, l1_plugin, l3_plugin, tmp_path: Path) -> None:
        result = _run(l1_plugin, l3_plugin, tmp_path, {"src/cart.h": self.HEADER, "src/cart.cpp": self.SOURCE})

        adds = [n for n in result.nodes if n.label == "Function" and n.fqn == "proj1::cpp_function/shop.Cart.add"]
        assert len(adds) == 1
        props = adds[0].properties
        assert (props["is_method"], props["is_abstract"], props["file_path"]) == (True, False, "src/cart.cpp")
        assert props["cyclomatic_complexity"] == 2
        assert not [n for n in result.nodes if n.label == "Function" and n.fqn.endswith("/shop.add")]
        assert ("proj1::cpp_class/shop.Cart", "proj1::cpp_function/shop.Cart.add") in {
            (e.source_fqn, e.target_fqn) for e in result.edges if e.edge_type == "HAS_METHOD"
        }
        cart = next(n for n in result.nodes if n.fqn == "proj1::cpp_class/shop.Cart")
        assert cart.properties["complexity_avg"] == 1.5  # add's definition (2) and size (1), not add's declaration

    def test_a_qualified_free_function_takes_its_namespace(self, l1_plugin, l3_plugin, tmp_path: Path) -> None:
        result = _run(l1_plugin, l3_plugin, tmp_path, {
            "src/h.h": "namespace shop {\nvoid helper();\n}\n",
            "src/h.cpp": '#include "h.h"\nvoid shop::helper() {}\n',
        })

        helpers = {
            n.fqn: n.properties for n in result.nodes if n.label == "Function" and n.properties["name"] == "helper"
        }
        assert set(helpers) == {"proj1::cpp_function/shop.helper"}
        assert helpers["proj1::cpp_function/shop.helper"]["is_method"] is False

    def test_only_a_pure_virtual_declaration_is_abstract(self, l1_plugin, l3_plugin, tmp_path: Path) -> None:
        result = _run(l1_plugin, l3_plugin, tmp_path, {
            "src/c.h": (
                "class C {\npublic:\n    virtual int total() const = 0;\n    void f();\n};\n"
                "class D {\npublic:\n    void f();\n};\n"
            ),
        })

        functions = {n.fqn.rsplit("/", 1)[1]: n.properties for n in result.nodes if n.label == "Function"}
        classes = {n.properties["name"]: n.properties for n in result.nodes if n.label == "Class"}
        assert (functions["C.total"]["is_abstract"], functions["C.f"]["is_abstract"]) == (True, False)
        assert (classes["C"]["is_abstract"], classes["D"]["is_abstract"]) == (True, False)
