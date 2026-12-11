"""CALLS for C++: an edge only where C++'s own lookup names one function (ADR-158).

Every case runs the real L1 + L3 over C++ a compiler accepts. A control is a shape where guessing — a
constructor read as a call, a template parameter read as the class of its name, a call whose argument
drags another namespace in through argument-dependent lookup, a member a library base may declare —
would draw an edge the program does not have.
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
    return run_analysis(tmp_path, "p", ["cpp"], layers=["L1", "L3"])["L3_metrics"]


def _short(fqn: str) -> str:
    return fqn.split("::", 1)[1].split("/", 1)[1]


def _edges(l3: AnalysisResult) -> set[tuple[str, str]]:
    return {(_short(e.source_fqn), _short(e.target_fqn)) for e in l3.edges if e.edge_type == "CALLS"}


def _calls(tmp_path: Path, files: dict[str, str]) -> set[tuple[str, str]]:
    return _edges(_l3(tmp_path, files))


def _unresolved(l3: AnalysisResult) -> dict[str, int]:
    return l3.metadata["calls"]["unresolved"]


_CART_H = (
    "#pragma once\nnamespace shop {\nclass Cart {\npublic:\n    static Cart make();\n    void add(int x);\n"
    "    int size() const;\nprivate:\n    int n;\n};\nvoid helper(int x);\n}\n"
)


class TestMembers:
    def test_a_method_calls_a_method_of_its_class(self, tmp_path: Path) -> None:
        l3 = _l3(tmp_path, {"src/a.cpp": "class A {\n    void a() {\n        b();\n    }\n    void b() {}\n};\n"})

        (edge,) = [e for e in l3.edges if e.edge_type == "CALLS"]
        assert (_short(edge.source_fqn), _short(edge.target_fqn)) == ("A.a", "A.b")
        assert edge.properties == {"line": 3, "resolution": "implicit", "confidence": 1.0}

    def test_a_definition_outside_the_class_calls_as_its_method(self, tmp_path: Path) -> None:
        files = {
            "src/cart.h": _CART_H,
            "src/cart.cpp": (
                '#include "cart.h"\nnamespace shop {\nvoid Cart::add(int x) {\n    size();\n    this->size();\n'
                "    (*this).size();\n}\nint Cart::size() const { return n; }\n}\n"
            ),
        }
        l3 = _l3(tmp_path, files)

        assert _edges(l3) == {("shop.Cart.add", "shop.Cart.size")}
        assert l3.metadata["calls"]["resolved"] == 3

    def test_a_base_method_its_qualified_call_and_arity(self, tmp_path: Path) -> None:
        """`using Base::log;` keeps the base's overload visible beside `D::log()`: which one a call names
        is decided by its argument count."""
        source = (
            "class Base {\npublic:\n    virtual void run() {}\n    void log(int level, int code = 0) {}\n};\n"
            "class D : public Base {\npublic:\n    using Base::log;\n    void run() override {\n        Base::run();\n"
            "        log(1);\n        log(1, 2);\n        log();\n    }\n    void log() {}\n};\n"
        )
        l3 = _l3(tmp_path, {"src/d.cpp": source})

        assert _edges(l3) == {("D.run", "Base.run"), ("D.run", "Base.log"), ("D.run", "D.log")}
        assert l3.metadata["calls"]["resolved"] == 4

    def test_each_edge_says_how_the_call_named_its_target(self, tmp_path: Path) -> None:
        source = (
            "class Cart {\npublic:\n    static Cart make() { return Cart(); }\n    int size() const { return 0; }\n"
            "    int a() const { return size(); }\n    int b() const { return this->size(); }\n"
            "    int c() const { return (*this).size(); }\n    int d(const Cart& o) const { return o.size(); }\n"
            "    int e() const { return Cart::make().size(); }\n};\n"
        )
        l3 = _l3(tmp_path, {"src/c.cpp": source})

        resolution = {_short(e.source_fqn): e.properties["resolution"] for e in l3.edges if e.edge_type == "CALLS"}
        assert resolution == {
            "Cart.a": "implicit", "Cart.b": "this", "Cart.c": "this", "Cart.d": "typed", "Cart.e": "static",
        }

    def test_two_bases_declaring_one_name_name_neither(self, tmp_path: Path) -> None:
        source = (
            "class A {\npublic:\n    void go() {}\n};\nclass B {\npublic:\n    void go() {}\n};\n"
            "class C : public A, public B {\n    void run() {\n        go();\n    }\n};\n"
        )
        l3 = _l3(tmp_path, {"src/c.cpp": source})

        assert _edges(l3) == set()
        assert _unresolved(l3) == {"ambiguous": 1}

    def test_a_data_member_hides_a_base_method_of_its_name(self, tmp_path: Path) -> None:
        source = (
            "#include <functional>\nclass Base {\npublic:\n    void notify() {}\n};\nclass D : public Base {\n"
            "    std::function<void()> notify;\n    void run() {\n        notify();\n    }\n};\n"
        )
        l3 = _l3(tmp_path, {"src/d.cpp": source})

        assert _edges(l3) == set()
        assert _unresolved(l3) == {"unknown_receiver": 1}

    def test_a_base_that_depends_on_a_template_parameter_may_declare_any_name(self, tmp_path: Path) -> None:
        """A specialization of `Base<T>` may declare anything: `this->g()` is looked up when `T` is known."""
        source = (
            "template <typename T>\nclass Base {\npublic:\n    void g() {}\n};\n"
            "template <typename T>\nclass D : public Base<T> {\n    void f() {\n        this->g();\n    }\n};\n"
        )
        l3 = _l3(tmp_path, {"src/d.h": source, "src/d.cpp": '#include "d.h"\n'})

        assert _edges(l3) == set()
        assert _unresolved(l3) == {"library": 1}

    def test_a_library_base_may_declare_any_name(self, tmp_path: Path) -> None:
        source = (
            "void show() {}\nclass W : public QWidget {\n    void a() {\n        show();\n    }\n};\n"
        )
        l3 = _l3(tmp_path, {"src/w.cpp": source})

        assert _edges(l3) == set()
        assert _unresolved(l3) == {"library": 1}


class TestTypedReceivers:
    def test_locals_pointers_references_auto_fields_and_smart_pointers(self, tmp_path: Path) -> None:
        files = {
            "src/cart.h": _CART_H,
            "src/use.cpp": (
                '#include <memory>\n#include "cart.h"\nnamespace shop {\nclass User {\n    Cart cart_;\n'
                "    void run(Cart& ref, const Cart* cp) {\n        Cart c;\n        c.size();\n"
                "        Cart* p = new Cart();\n        p->size();\n        ref.add(1);\n        cp->size();\n"
                "        auto a = Cart();\n        a.size();\n        cart_.size();\n        this->cart_.size();\n"
                "        std::unique_ptr<Cart> up;\n        up->size();\n        up.get();\n"
                "        Cart::make();\n    }\n};\n}\n"
            ),
        }
        l3 = _l3(tmp_path, files)

        assert _edges(l3) == {
            ("shop.User.run", "shop.Cart.size"), ("shop.User.run", "shop.Cart.add"),
            ("shop.User.run", "shop.Cart.make"),
        }
        assert (l3.metadata["calls"]["resolved"], _unresolved(l3)) == (9, {"library": 1})

    def test_an_arrow_on_a_class_calls_what_its_operator_returns(self, tmp_path: Path) -> None:
        source = (
            "class Cart {\npublic:\n    int size() const { return 0; }\n};\nclass Handle {\npublic:\n"
            "    Cart* operator->() { return nullptr; }\n    int size() const { return 1; }\n};\n"
            "int run(Handle h) {\n    return h->size();\n}\n"
        )
        l3 = _l3(tmp_path, {"src/h.cpp": source})

        assert _edges(l3) == set()
        assert _unresolved(l3) == {"unknown_receiver": 1}

    def test_an_alias_is_followed_and_a_library_type_is_not_a_project_class_of_its_name(
        self, tmp_path: Path,
    ) -> None:
        files = {
            "src/cart.h": _CART_H,
            "src/u.cpp": (
                '#include <vector>\n#include "cart.h"\nnamespace util {\nusing Cart = std::vector<int>;\n'
                "int count(const Cart& c) {\n    return c.size();\n}\n}\n"
                "namespace shop {\nusing CartRef = Cart*;\nint total(CartRef p) {\n    return p->size();\n}\n}\n"
            ),
            "src/lib_user.cpp": "#include <thirdparty/cart.h>\nint use(Cart& c) {\n    return c.size();\n}\n",
        }
        l3 = _l3(tmp_path, files)

        assert _edges(l3) == {("shop.total", "shop.Cart.size")}
        assert _unresolved(l3) == {"library": 2}

    def test_a_class_exported_through_a_macro_is_a_receiver_type(self, tmp_path: Path) -> None:
        files = {
            "include/status.h": (
                "namespace leveldb {\nclass LEVELDB_EXPORT Status {\n"
                " public:\n  bool ok() const { return true; }\n};\n}\n"
            ),
            "src/use.cpp": (
                '#include "status.h"\nnamespace leveldb {\nbool run(const Status& s) {\n  return s.ok();\n}\n}\n'
            ),
        }

        assert _calls(tmp_path, files) == {("leveldb.run", "leveldb.Status.ok")}

    def test_an_element_of_a_pointer_or_an_array(self, tmp_path: Path) -> None:
        source = (
            "#include <vector>\nclass Stats {\npublic:\n    void Add() {}\n};\nclass Db {\n    Stats stats_[7];\n"
            "    void run(Stats* arg, std::vector<Stats> all, int i) {\n        arg[0].Add();\n        arg[i].Add();\n"
            "        stats_[i].Add();\n        stats_->Add();\n        all[i].Add();\n    }\n};\n"
        )
        l3 = _l3(tmp_path, {"src/db.cpp": source})

        assert _edges(l3) == {("Db.run", "Stats.Add")}
        assert (l3.metadata["calls"]["resolved"], _unresolved(l3)) == (4, {"unknown_receiver": 1})

    def test_a_local_built_from_a_variable_is_an_object_not_a_function(self, tmp_path: Path) -> None:
        """`SharedState shared(n);` reads like a declaration of a function `shared` taking a `n`; with `n` a
        variable it is an object built from it."""
        source = (
            "class CondVar {\npublic:\n    void Wait() {}\n};\nstruct SharedState {\n    CondVar cv;\n"
            "    explicit SharedState(int n) {}\n};\nvoid run(int n) {\n    SharedState shared(n);\n"
            "    shared.cv.Wait();\n}\n"
        )

        assert _calls(tmp_path, {"src/s.cpp": source}) == {("run", "CondVar.Wait")}

    def test_a_function_declared_behind_an_export_macro(self, tmp_path: Path) -> None:
        """`LEVELDB_EXPORT const FilterPolicy* NewBloomFilterPolicy(int bits);` — found 2026-09-24 on leveldb:
        read as a pointer to a member `FilterPolicy::*`, the function declared as a variable."""
        files = {
            "include/policy.h": (
                "namespace leveldb {\nclass FilterPolicy {};\n"
                "LEVELDB_EXPORT const FilterPolicy* NewBloomFilterPolicy(int bits_per_key);\n}\n"
            ),
            "src/bloom.cc": (
                '#include "policy.h"\nnamespace leveldb {\n'
                'const FilterPolicy* NewBloomFilterPolicy(int bits_per_key) {\n'
                "    return nullptr;\n}\n}\n"
            ),
            "src/use.cc": (
                '#include "policy.h"\nnamespace leveldb {\nvoid run() {\n    NewBloomFilterPolicy(10);\n}\n}\n'
            ),
        }

        assert _calls(tmp_path, files) == {("leveldb.run", "leveldb.NewBloomFilterPolicy")}

    def test_a_member_behind_an_annotation_macro(self, tmp_path: Path) -> None:
        # leveldb's `SharedState`: after the first macro is erased, the one past the comments is read as a
        # field no `;` closes and a declaration `GUARDED_BY(mu);` of its own.
        source = (
            "class Mutex {};\nclass CondVar {\npublic:\n    void Wait() {}\n};\nstruct SharedState {\n    Mutex mu;\n"
            "    CondVar cv GUARDED_BY(mu);\n    int total GUARDED_BY(mu);\n"
            "\n    // (1) initializing\n    // (2) waiting\n\n"
            "    CondVar done GUARDED_BY(mu);\n    int num_done GUARDED_BY(mu);\n"
            "    void Foo() EXCLUSIVE_LOCKS_REQUIRED(mu) {}\n};\nvoid run() {\n"
            "    SharedState shared;\n    shared.cv.Wait();\n    shared.done.Wait();\n    shared.Foo();\n}\n"
        )
        l3 = _l3(tmp_path, {"src/s.cpp": source})

        assert _edges(l3) == {("run", "CondVar.Wait"), ("run", "SharedState.Foo")}
        assert l3.metadata["calls"]["resolved"] == 3
        functions = {_short(n.fqn) for n in l3.nodes if n.label == "Function"}
        assert functions == {"CondVar.Wait", "SharedState.Foo", "run"}

    def test_a_typedef_naming_its_own_record_is_the_record(self, tmp_path: Path) -> None:
        """`typedef struct opts_t opts_t;` (the C idiom a C API header uses) names the struct it declares."""
        files = {
            "include/c.h": "typedef struct opts_t opts_t;\n",
            "include/options.h": "namespace db {\nstruct Options {\n"
            "    int level;\n};\nvoid destroy(const Options& o);\n}\n",
            "src/c.cc": (
                '#include "c.h"\n#include "options.h"\nstruct opts_t {\n    db::Options rep;\n};\n'
                "void close(const opts_t* o) {\n    destroy(o->rep);\n}\n"
            ),
            "src/db.cc": '#include "options.h"\nnamespace db {\nvoid destroy(const Options& o) {}\n}\n',
        }

        assert _calls(tmp_path, files) == {("close", "db.destroy")}

    def test_a_namespace_variable_is_typed_by_its_declaration(self, tmp_path: Path) -> None:
        files = {
            "src/cart.h": _CART_H,
            "src/g.cpp": (
                '#include "cart.h"\nnamespace shop {\nextern Cart g_cart;\nint total() {\n'
                "    return g_cart.size();\n}\n}\n"
            ),
        }

        assert _calls(tmp_path, files) == {("shop.total", "shop.Cart.size")}

    def test_a_template_parameter_is_not_the_class_of_its_name(self, tmp_path: Path) -> None:
        files = {
            "src/cart.h": _CART_H,
            "src/t.cpp": (
                '#include "cart.h"\nnamespace shop {\ntemplate <typename Cart>\nvoid use(Cart& c) {\n'
                "    c.size();\n}\n}\n"
            ),
        }
        l3 = _l3(tmp_path, files)

        assert _edges(l3) == set()
        assert _unresolved(l3) == {"unknown_receiver": 1}


class TestFreeFunctions:
    def test_qualified_calls_name_their_namespace(self, tmp_path: Path) -> None:
        files = {
            "src/cart.h": _CART_H,
            "src/util.cpp": (
                '#include "cart.h"\nvoid tick() {}\nnamespace shop {\nvoid helper(int x) {}\n}\n'
                "namespace app {\nvoid run() {\n    shop::helper(1);\n    ::tick();\n}\n}\n"
            ),
        }

        assert _calls(tmp_path, files) == {("app.run", "shop.helper"), ("app.run", "tick")}

    def test_an_unqualified_call_whose_arguments_bring_in_no_namespace(self, tmp_path: Path) -> None:
        files = {
            "src/cart.h": _CART_H,
            "src/a.cpp": (
                '#include "cart.h"\nnamespace shop {\nvoid helper(int x) {}\nvoid run(int n) {\n    helper(1);\n'
                "    helper(n + 2);\n}\n}\n"
            ),
        }
        l3 = _l3(tmp_path, files)

        assert _edges(l3) == {("shop.run", "shop.helper")}
        assert l3.metadata["calls"]["resolved"] == 2

    def test_an_argument_of_a_library_type_may_bring_its_namespace_in(self, tmp_path: Path) -> None:
        """`size(v)` with a `std::vector` argument: argument-dependent lookup adds `std::size`."""
        files = {
            "src/a.cpp": (
                "#include <vector>\nnamespace shop {\nint size(const std::vector<int>& v) { return 0; }\n"
                "void run() {\n    std::vector<int> v;\n    size(v);\n}\n}\n"
            ),
        }
        l3 = _l3(tmp_path, files)

        assert _edges(l3) == set()
        assert _unresolved(l3) == {"ambiguous": 1}

    def test_control_an_argument_of_a_project_class_of_the_same_namespace(self, tmp_path: Path) -> None:
        files = {
            "src/cart.h": _CART_H,
            "src/a.cpp": (
                '#include "cart.h"\nnamespace shop {\nint count(const Cart& c) { return 0; }\n'
                "void run() {\n    Cart c;\n    count(c);\n}\n}\n"
            ),
        }

        assert _calls(tmp_path, files) == {("shop.run", "shop.count")}

    def test_a_using_directive_brings_a_namespace_in(self, tmp_path: Path) -> None:
        files = {
            "src/cart.h": _CART_H,
            "src/main.cpp": (
                '#include "cart.h"\nusing namespace shop;\nint main() {\n    helper(1);\n    return 0;\n}\n'
            ),
            "src/cart.cpp": '#include "cart.h"\nnamespace shop {\nvoid helper(int x) {}\n}\n',
        }

        assert _calls(tmp_path, files) == {("main", "shop.helper")}


class TestLookup:
    """Where an unqualified name is found: the innermost namespace declaring it, in the translation unit,
    with what the using directives written so far make appear there."""

    def test_the_innermost_namespace_and_a_directive_from_where_it_is_written(self, tmp_path: Path) -> None:
        source = (
            "void helper(int x) {}\nnamespace app {\nnamespace inner {\nvoid helper(int x) {}\n}\n"
            "void run() {\n    helper(1);\n}\nusing namespace inner;\nvoid later() {\n    helper(1);\n}\n}\n"
            "namespace own {\nvoid helper(int x) {}\nvoid run() {\n    helper(1);\n}\n}\n"
        )

        assert _calls(tmp_path, {"src/a.cpp": source}) == {
            ("app.run", "helper"), ("app.later", "app.inner.helper"), ("own.run", "own.helper"),
        }

    def test_a_directive_makes_names_appear_where_both_namespaces_meet(self, tmp_path: Path) -> None:
        """`using namespace lib;` in `app` puts lib's names at the global level: app's own `helper` hides them."""
        source = (
            "namespace lib {\nvoid helper(int x) {}\n}\nnamespace app {\nvoid helper(int x) {}\nusing namespace lib;\n"
            "void run() {\n    helper(1);\n}\n}\n"
        )

        assert _calls(tmp_path, {"src/a.cpp": source}) == {("app.run", "app.helper")}

    def test_a_declaration_the_translation_unit_does_not_include_is_not_seen(self, tmp_path: Path) -> None:
        files = {
            "src/log.h": "namespace app {\nvoid log(int level);\n}\n",
            "src/log.cpp": '#include "log.h"\nnamespace app {\nvoid log(int level) {}\n}\n',
            "src/b.cpp": "#include <cmath>\nnamespace app {\ndouble run(double x) {\n    return log(x);\n}\n}\n",
        }
        l3 = _l3(tmp_path, files)

        assert _edges(l3) == set()
        assert _unresolved(l3) == {"library": 1}

    def test_a_function_with_internal_linkage_answers_only_its_own_file(self, tmp_path: Path) -> None:
        files = {
            "src/util.h": "void helper();\n",
            "src/a.cpp": "static void helper() {}\nvoid a() {\n    helper();\n}\n",
            "src/b.cpp": '#include "util.h"\nvoid b() {\n    helper();\n}\n',
        }
        l3 = _l3(tmp_path, files)

        assert _edges(l3) == {("a", "helper")}
        assert _unresolved(l3) == {"library": 1}

    def test_inline_namespaces_and_namespace_aliases(self, tmp_path: Path) -> None:
        source = (
            "namespace lib {\ninline namespace v1 {\nvoid helper(int x) {}\n"
            "}\nnamespace files {\nvoid open(int x) {}\n}\n}\n"
            "namespace fs = lib::files;\nvoid run() {\n    lib::helper(1);\n    fs::open(1);\n}\n"
        )

        assert _calls(tmp_path, {"src/a.cpp": source}) == {("run", "lib.v1.helper"), ("run", "lib.files.open")}

    def test_block_scope_using_declarations_and_directives(self, tmp_path: Path) -> None:
        source = (
            "void helper(int x) {}\nnamespace util {\nvoid helper(int x) {}\n"
            "}\nnamespace app {\nvoid helper(int x) {}\n"
            "void run() {\n    using util::helper;\n    helper(1);\n}\n}\n"
            "void both() {\n    using namespace util;\n    helper(1);\n}\n"
        )
        l3 = _l3(tmp_path, {"src/a.cpp": source})

        assert _edges(l3) == {("app.run", "util.helper")}
        assert _unresolved(l3) == {"ambiguous": 1}

    def test_namespace_std_is_open_even_where_the_project_specializes_in_it(self, tmp_path: Path) -> None:
        """`using namespace std;` may bring in a `count` the project cannot see: `std` belongs to the library."""
        source = (
            "#include <functional>\nnamespace shop {\nclass Cart {};\n}\nnamespace std {\n"
            "template <> struct hash<shop::Cart> {\n"
            "    size_t operator()(const shop::Cart& c) const { return 0; }\n};\n}\n"
            "using namespace std;\nint count(int x) { return x; }\nint run() {\n    return count(1);\n}\n"
        )
        l3 = _l3(tmp_path, {"src/a.cpp": source})

        assert _edges(l3) == set()
        assert _unresolved(l3) == {"ambiguous": 1}


class TestArgumentDependentLookup:
    def test_a_hidden_friend_of_an_arguments_class_is_a_candidate(self, tmp_path: Path) -> None:
        source = (
            "namespace shop {\nclass Cart {\n    friend void touch(Cart& c, int n) {}\n};\n}\n"
            "void touch(shop::Cart& c, double n) {}\nvoid run(shop::Cart& c) {\n    touch(c, 1);\n}\n"
        )
        l3 = _l3(tmp_path, {"src/a.cpp": source})

        assert _edges(l3) == set()
        assert _unresolved(l3) == {"ambiguous": 1}

    def test_an_enumerator_brings_its_enums_namespace_in(self, tmp_path: Path) -> None:
        source = (
            "namespace shop {\nenum Mode { kFast, kSlow };\nvoid apply(Mode m) {}\n}\n"
            "void run() {\n    apply(shop::kFast);\n}\n"
        )

        assert _calls(tmp_path, {"src/a.cpp": source}) == {("run", "shop.apply")}

    def test_an_argument_whose_type_is_not_written_may_bring_any_namespace_in(self, tmp_path: Path) -> None:
        source = "int make();\nvoid helper(int x) {}\nvoid run() {\n    helper(make());\n}\n"
        l3 = _l3(tmp_path, {"src/a.cpp": source})

        assert _edges(l3) == set()
        assert _unresolved(l3) == {"library": 1, "ambiguous": 1}


class TestWhatIsNotAFunctionCall:
    def test_a_constructor_and_a_lambda_are_not_calls_of_a_function(self, tmp_path: Path) -> None:
        source = (
            "class Cart {\npublic:\n    Cart(int n) {}\n};\nvoid f() {}\nvoid run() {\n    Cart c = Cart(1);\n"
            "    auto f = []() {};\n    f();\n}\n"
        )
        l3 = _l3(tmp_path, {"src/a.cpp": source})

        assert _edges(l3) == set()
        assert l3.metadata["calls"]["sites"] == 1
        assert _unresolved(l3) == {"unknown_receiver": 1}

    def test_a_macro_is_expanded_not_called(self, tmp_path: Path) -> None:
        source = (
            "#define CHECK(x) do_check(x)\nint twice(int x) { return 2 * x; }\n#define twice(x) ((x) * 2)\n"
            "void run() {\n    CHECK(1);\n    twice(2);\n}\n"
        )
        l3 = _l3(tmp_path, {"src/a.cpp": source})

        assert _edges(l3) == set()
        assert _unresolved(l3) == {"macro": 1, "ambiguous": 1}

    def test_a_nested_class_reaches_its_enclosing_classs_static_method(self, tmp_path: Path) -> None:
        source = (
            "class Outer {\n    static void helper() {}\npublic:\n    class Inner {\n        void a() {\n"
            "            helper();\n        }\n    public:\n        static void build() {}\n    };\n};\n"
            "void run() {\n    Outer::Inner::build();\n}\n"
        )

        assert _calls(tmp_path, {"src/o.cpp": source}) == {
            ("Outer.Inner.a", "Outer.helper"), ("run", "Outer.Inner.build"),
        }

    def test_a_pack_expansion_is_any_number_of_arguments(self, tmp_path: Path) -> None:
        source = (
            "namespace util {\nvoid helper(int x) {}\n}\ntemplate <typename... A>\nvoid forward(A... a) {\n"
            "    util::helper(a...);\n}\n"
        )
        l3 = _l3(tmp_path, {"src/a.cpp": source})

        assert _edges(l3) == set()
        assert _unresolved(l3) == {"ambiguous": 1}


class TestADefinitionAMacroWrites:
    """`TEST_F(CartTest, Adds) { ... }` is a macro: the body becomes a method of a class the macro derives
    from `CartTest`. Found 2026-09-24 on leveldb: every such body in a namespace was one node `TEST_F`,
    and a name the fixture declares was looked up as if the body were a free function."""

    SOURCE = (
        "namespace shop {\nclass CartTest {\nprotected:\n"
        "    void Fill() {}\n};\nvoid Fill() {}\nclass Cart {\npublic:\n"
        "    int size() const { return 0; }\n};\nTEST_F(CartTest, Adds) {\n    Fill();\n    Cart c;\n    c.size();\n}\n"
        "TEST_F(CartTest, Removes) {\n    Fill();\n}\n}\n"
    )

    def test_each_body_is_a_function_of_its_own(self, tmp_path: Path) -> None:
        l3 = _l3(tmp_path, {"src/cart_test.cpp": self.SOURCE})

        functions = {_short(n.fqn) for n in l3.nodes if n.label == "Function"}
        assert {"shop.TEST_F(CartTest,Adds)", "shop.TEST_F(CartTest,Removes)"} <= functions
        assert "shop.TEST_F" not in functions

    def test_a_name_the_macro_may_bring_into_scope_has_no_edge(self, tmp_path: Path) -> None:
        l3 = _l3(tmp_path, {"src/cart_test.cpp": self.SOURCE})

        assert _edges(l3) == {("shop.TEST_F(CartTest,Adds)", "shop.Cart.size")}
        assert _unresolved(l3) == {"macro": 2}


class TestAFileWhoseBracesAreNotRead:
    """Syntax tree-sitter cannot read can break a file's braces. Found 2026-09-24 against clang: in jsoncpp's
    `value.h` a macro before a member closed `namespace Json` at the class's `};`, and eleven edges named a
    `Path` read at the global scope. The same happens with `#ifdef` branches that each close a brace: both
    are read, the extra `}` closes the namespace, and the break shows only at the end of the file."""

    BRANCHES = "#ifdef A\n      g();\n    }\n#else\n      h();\n    }\n#endif\n"
    FILES = {
        "include/value.h": (
            "namespace Json {\nclass Value {\npublic:\n  void f(int a) {\n    if (a) {\n" + BRANCHES + "  }\n"
            "  void g() {}\n};\nclass Path {\npublic:\n  void makePath() {\n"
            "    helper();\n  }\n};\nvoid helper() {}\n}\n"
        ),
        "src/use.cpp": (
            '#include "value.h"\nnamespace Json {\nvoid run(Path& p) {\n  p.makePath();\n  helper();\n}\n}\n'
        ),
    }

    def test_what_follows_the_break_takes_part_in_no_edge(self, tmp_path: Path) -> None:
        l3 = _l3(tmp_path, self.FILES)

        assert _edges(l3) == set()
        assert _unresolved(l3) == {"library": 2, "unparsed": 1}

    def test_a_definition_of_a_class_past_the_break_is_named_as_written(self, tmp_path: Path) -> None:
        """`void Path::makePath()` in another file must not take the misplaced global `Path` for its owner."""
        files = {
            **self.FILES,
            "include/value.h": self.FILES["include/value.h"].replace(
                "  void makePath() {\n    helper();\n  }\n", "  void makePath();\n",
            ),
            "src/path.cpp": '#include "value.h"\nnamespace Json {\nvoid Path::makePath() {\n  helper();\n}\n}\n',
        }
        l3 = _l3(tmp_path, files)

        functions = {
            _short(n.fqn) for n in l3.nodes if n.label == "Function" and n.properties["file_path"] == "src/path.cpp"
        }
        assert functions == {"Json.Path.makePath"}
        assert _edges(l3) == set()

    def test_control_the_same_files_read_whole(self, tmp_path: Path) -> None:
        balanced = "#ifdef A\n      g();\n#else\n      h();\n#endif\n    }\n"
        files = {**self.FILES, "include/value.h": self.FILES["include/value.h"].replace(self.BRANCHES, balanced)}

        assert _calls(tmp_path, files) == {
            ("Json.run", "Json.Path.makePath"), ("Json.run", "Json.helper"), ("Json.Path.makePath", "Json.helper"),
            ("Json.Value.f", "Json.Value.g"),
        }


def test_each_function_carries_its_call_sites_and_how_many_have_an_edge(tmp_path: Path) -> None:
    source = '#include <cstdio>\nvoid b() {}\nvoid a() {\n    b();\n    printf("x");\n}\n'
    l3 = _l3(tmp_path, {"src/a.cpp": source})

    functions = {_short(n.fqn): n.properties for n in l3.nodes if n.label == "Function"}
    assert (functions["a"]["call_sites"], functions["a"]["calls_resolved"]) == (2, 1)
    assert (functions["b"]["call_sites"], functions["b"]["calls_resolved"]) == (0, 0)
    assert l3.metadata["calls"] == {"sites": 2, "resolved": 1, "candidates": 0, "unresolved": {"library": 1}}
