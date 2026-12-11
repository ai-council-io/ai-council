"""Rust CALLS edges: drawn only where rustc's own rules name one function — known answers through the
real L1 and L3, on sources rustc accepts.

Every control is a form where guessing — by the method's name, by the one type that has it, by the
last binding of a name — would draw an edge the program does not have.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ai_council_plugins.runner import run_analysis

if TYPE_CHECKING:
    from pathlib import Path

    from ai_council_plugins.context import AnalysisResult

_CARGO = {"Cargo.toml": '[package]\nname = "app"\n'}


def _l3(tmp_path: Path, files: dict[str, str]) -> AnalysisResult:
    for rel, text in {**_CARGO, **files}.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return run_analysis(tmp_path, "p", ["rust"], layers=["L1", "L3"])["L3_metrics"]


def _short(fqn: str) -> str:
    return fqn.removeprefix("p::rust_function/").split("@", 1)[0]


def _calls(tmp_path: Path, files: dict[str, str]) -> set[tuple[str, str]]:
    result = _l3(tmp_path, files)
    edges = {(_short(e.source_fqn), _short(e.target_fqn)) for e in result.edges if e.edge_type == "CALLS"}
    assert all(e.properties.get("confidence") == 1.0 for e in result.edges if e.edge_type == "CALLS")
    return edges


def _reasons(tmp_path: Path, files: dict[str, str]) -> dict[str, int]:
    calls = _l3(tmp_path, files).metadata["calls"]
    assert isinstance(calls, dict)
    return dict(calls["unresolved"])


_TWO_GOS = "pub struct A;\npub struct B;\nimpl A { pub fn go(&self) {} }\nimpl B { pub fn go(&self) {} }\n"


class TestMethodsOfSelf:
    def test_an_inherent_method(self, tmp_path: Path) -> None:
        assert _calls(tmp_path, {"src/lib.rs": (
            "pub struct A;\nimpl A {\n    fn a(&self) { self.b(); }\n    fn b(&self) {}\n}\n"
        )}) == {("app.A.a", "app.A.b")}

    def test_a_trait_impl_s_method(self, tmp_path: Path) -> None:
        assert _calls(tmp_path, {"src/lib.rs": (
            "pub trait T { fn t(&self); }\npub struct A;\n"
            "impl T for A { fn t(&self) {} }\nimpl A { fn a(&self) { self.t(); } }\n"
        )}) == {("app.A.a", "app.A.t")}

    def test_an_inherent_method_wins_over_a_trait_s(self, tmp_path: Path) -> None:
        edges = _calls(tmp_path, {"src/lib.rs": (
            "pub trait T { fn m(&self); }\npub struct A;\n"
            "impl T for A { fn m(&self) {} }\nimpl A {\n    fn m(&self) {}\n    fn a(&self) { self.m(); }\n}\n"
        )})
        targets = [target for caller, target in edges if caller == "app.A.a"]
        assert targets == ["app.A.m"]

    def test_two_trait_impls_with_the_name_are_ambiguous(self, tmp_path: Path) -> None:
        files = {"src/lib.rs": (
            "pub trait T { fn m(&self); }\npub trait U { fn m(&self); }\npub struct A;\n"
            "impl T for A { fn m(&self) {} }\nimpl U for A { fn m(&self) {} }\n"
            "impl A { fn a(&self) { self.m(); } }\n"
        )}
        assert _calls(tmp_path / "x", files) == set()
        assert _reasons(tmp_path / "y", files) == {"ambiguous": 1}

    def test_a_trait_s_default_method(self, tmp_path: Path) -> None:
        assert _calls(tmp_path, {"src/lib.rs": (
            "pub trait T {\n    fn t(&self) {}\n    fn u(&self) { self.t(); }\n}\n"
            "pub struct A;\nimpl T for A {}\nimpl A { fn a(&self) { self.t(); } }\n"
        )}) == {("app.T.u", "app.T.t"), ("app.A.a", "app.T.t")}

    def test_a_name_no_project_impl_gives_is_the_library_s(self, tmp_path: Path) -> None:
        files = {"src/lib.rs": "#[derive(Clone)]\npub struct A;\nimpl A { fn a(&self) { self.clone(); } }\n"}
        assert _calls(tmp_path / "x", files) == set()
        assert _reasons(tmp_path / "y", files) == {"library": 1}


class TestFunctionsByName:
    def test_a_function_of_the_module(self, tmp_path: Path) -> None:
        assert _calls(tmp_path, {"src/lib.rs": "fn f() {}\nfn g() { f(); }\n"}) == {("app.g", "app.f")}

    def test_a_local_of_the_name_is_a_value_not_the_function(self, tmp_path: Path) -> None:
        files = {"src/lib.rs": (
            "fn f() {}\nfn by_param(f: fn()) { f(); }\nfn by_let() { let f = || {}; f(); }\n"
            "fn by_closure() { let c = |f: fn()| f(); }\nfn by_nested() { fn f() {} f(); }\n"
        )}
        assert _calls(tmp_path / "x", files) == set()
        assert _reasons(tmp_path / "y", files) == {"unknown_receiver": 4}

    def test_an_import_and_an_alias(self, tmp_path: Path) -> None:
        assert _calls(tmp_path, {
            "src/lib.rs": "pub mod util;\nuse crate::util::f;\nuse util::f as g;\nfn a() { f(); g(); }\n",
            "src/util.rs": "pub fn f() {}\n",
        }) == {("app.a", "app.util.f")}

    def test_a_test_module_s_glob_of_its_parent(self, tmp_path: Path) -> None:
        assert _calls(tmp_path, {"src/lib.rs": (
            "pub fn f() {}\n#[cfg(test)]\nmod tests {\n    use super::*;\n    #[test]\n    fn t() { f(); }\n}\n"
        )}) == {("app.tests.t", "app.f")}

    def test_two_globs_naming_it_are_ambiguous(self, tmp_path: Path) -> None:
        files = {
            "src/lib.rs": "pub mod a;\npub mod b;\nuse a::*;\nuse b::*;\nfn g() { f(); }\n",
            "src/a.rs": "pub fn f() {}\n", "src/b.rs": "pub fn f() {}\n",
        }
        assert _calls(tmp_path / "x", files) == set()
        assert _reasons(tmp_path / "y", files) == {"ambiguous": 1}

    def test_a_glob_of_another_crate_makes_a_project_match_ambiguous(self, tmp_path: Path) -> None:
        files = {
            "src/lib.rs": "pub mod a;\nuse a::*;\nuse rayon::prelude::*;\nfn g() { f(); }\n",
            "src/a.rs": "pub fn f() {}\n",
        }
        assert _calls(tmp_path, files) == set()

    def test_an_item_one_by_one_wins_over_a_glob(self, tmp_path: Path) -> None:
        assert _calls(tmp_path, {
            "src/lib.rs": "pub mod a;\npub mod b;\nuse a::*;\nuse b::f;\nfn g() { f(); }\n",
            "src/a.rs": "pub fn f() {}\n", "src/b.rs": "pub fn f() {}\n",
        }) == {("app.g", "app.b.f")}

    def test_globs_that_import_each_other_end_and_still_answer(self, tmp_path: Path) -> None:
        """`use super::*` beside a parent's `use child::*` is a cycle rustc resolves; a lookup that
        walked it until its depth ran out reported the module as not read."""
        files = {
            "src/lib.rs": "pub mod child;\npub use child::*;\npub fn top() {}\n",
            "src/child.rs": "use super::*;\npub fn c() { top(); missing(); }\n",
        }
        assert _calls(tmp_path / "x", files) == {("app.child.c", "app.top")}
        assert _reasons(tmp_path / "y", files) == {"library": 1}, "`missing` is visible from nowhere: the prelude's"

    def test_a_prelude_function_is_the_library_s(self, tmp_path: Path) -> None:
        assert _reasons(tmp_path, {"src/lib.rs": "fn g(x: String) { drop(x); }\n"}) == {"library": 1}


class TestPaths:
    def test_module_paths(self, tmp_path: Path) -> None:
        assert _calls(tmp_path, {
            "src/lib.rs": "pub mod util;\nfn a() { util::f(); crate::util::f(); }\n",
            "src/util.rs": "pub fn f() {}\npub mod deep;\n",
            "src/util/deep.rs": "pub fn d() { super::f(); }\n",
        }) == {("app.a", "app.util.f"), ("app.util.deep.d", "app.util.f")}

    def test_an_associated_function_and_self(self, tmp_path: Path) -> None:
        assert _calls(tmp_path, {"src/lib.rs": (
            "pub struct A;\nimpl A {\n    pub fn new() -> Self { A }\n    fn other() -> Self { Self::new() }\n}\n"
            "fn make() -> A { A::new() }\n"
        )}) == {("app.A.other", "app.A.new"), ("app.make", "app.A.new")}

    def test_a_re_export_names_the_declaration(self, tmp_path: Path) -> None:
        assert _calls(tmp_path, {
            "src/lib.rs": "pub mod model;\npub use model::User;\npub mod ops;\n",
            "src/model.rs": "pub struct User;\nimpl User { pub fn new() -> Self { User } }\n",
            "src/ops.rs": "use crate::User;\nfn make() -> User { User::new() }\n",
        }) == {("app.ops.make", "app.model.User.new")}

    def test_a_crate_of_the_workspace(self, tmp_path: Path) -> None:
        result_edges = _calls(tmp_path, {
            "Cargo.toml": '[workspace]\nmembers = ["core", "cli"]\n',
            "core/Cargo.toml": '[package]\nname = "my-core"\n', "core/src/lib.rs": "pub fn run() {}\n",
            "cli/Cargo.toml": '[package]\nname = "cli"\n', "cli/src/main.rs": "fn main() { my_core::run(); }\n",
        })
        assert result_edges == {("cli.main", "my_core.run")}

    def test_a_constructor_is_no_call_site(self, tmp_path: Path) -> None:
        reasons = _reasons(tmp_path, {"src/lib.rs": (
            "pub struct P(u8);\npub enum E { A(u8) }\n"
            "fn make() -> Option<P> { let _e = E::A(1); let _r: Result<(), ()> = Ok(()); Some(P(1)) }\n"
        )})
        assert reasons == {}, "a tuple struct, a variant or `Some` built as a call is not a call"

    def test_a_use_inside_a_block_shadows_the_module_s(self, tmp_path: Path) -> None:
        """Found on tokio: `use crate::sync::semaphore::*;` in a test function beside the module's
        `use crate::sync::batch_semaphore::Semaphore;` — the inner scope wins, even through a glob."""
        assert _calls(tmp_path, {"src/lib.rs": (
            "pub mod a { pub struct S; impl S { pub fn new() -> Self { S } } pub fn helper() {} }\n"
            "pub mod b { pub struct S; impl S { pub fn new() -> Self { S } } pub fn helper() {} }\n"
            "use a::S;\nuse a::helper;\n"
            "fn by_glob() { use crate::b::*; S::new(); helper(); }\n"
            "fn outer() { S::new(); }\n"
            "fn nested() { { use crate::b::S; let s: S = S::new(); } S::new(); }\n"
        )}) == {
            ("app.by_glob", "app.b.S.new"), ("app.by_glob", "app.b.helper"),
            ("app.outer", "app.a.S.new"),
            ("app.nested", "app.b.S.new"), ("app.nested", "app.a.S.new"),
        }

    def test_a_trait_path_call_names_the_impl_for_its_receiver_s_type(self, tmp_path: Path) -> None:
        """Found on tokio-util: `Encoder::<&[u8]>::encode(self, …)` — the compiler calls the impl of
        the trait for `self`'s type, not the trait's declaration, and not an inherent method of the name."""
        result = _l3(tmp_path, {"src/lib.rs": (
            "pub trait Enc { fn enc(&self); fn make() -> Self; }\npub struct C;\n"
            "impl Enc for C { fn enc(&self) {} fn make() -> Self { C } }\nimpl C { fn enc(&self) {} }\n"
            "fn concrete(c: &C) { Enc::enc(c); }\nfn generic<T: Enc>(t: &T) { Enc::enc(t); }\n"
            "fn object(x: &dyn Enc) { Enc::enc(x); }\nfn inferred() { let _c: C = Enc::make(); }\n"
        )})
        targets = {
            e.source_fqn.removeprefix("p::rust_function/"): e.target_fqn.removeprefix("p::rust_function/")
            for e in result.edges if e.edge_type == "CALLS"
        }
        assert targets["app.concrete"].startswith("app.C.enc@"), targets
        assert targets["app.generic"] == targets["app.object"] == "app.Enc.enc"
        assert "app.inferred" not in targets, "`Self` is what the caller's context infers: no type is written"

    def test_written_trait_arguments_pick_one_of_a_generic_trait_s_impls(self, tmp_path: Path) -> None:
        """Found on tokio-util: `impl Encoder<Bytes>` delegates to `Encoder::<&[u8]>::encode(self, …)` —
        the turbofish names one impl; without it the call is one of two (candidates)."""
        result = _l3(tmp_path, {"src/lib.rs": (
            "pub trait Enc<T> { fn enc(&self, t: T); }\npub struct C;\n"
            "impl Enc<u8> for C { fn enc(&self, t: u8) {} }\n"
            "impl Enc<u16> for C { fn enc(&self, t: u16) { Enc::<u8>::enc(self, 1); } }\n"
            "fn either(c: &C) { Enc::enc(c, 1); }\n"
        )})
        calls = [e for e in result.edges if e.edge_type == "CALLS"]
        named = {e.target_fqn for e in calls if e.properties.get("confidence") == 1.0}
        u8_impl = next(
            n.fqn for n in result.nodes
            if n.label == "Function" and n.properties["signature"] == "enc(&self, t: u8)"
        )
        assert named == {u8_impl}
        either = [e for e in calls if e.source_fqn.endswith("app.either")]
        assert len(either) == 2 and all(e.properties.get("candidates") == 2 for e in either)

    def test_a_library_path_is_the_library_s(self, tmp_path: Path) -> None:
        assert _reasons(tmp_path, {"src/lib.rs": "fn s() -> String { String::new() }\n"}) == {"library": 1}


class TestTypedReceivers:
    def test_a_parameter_s_written_type(self, tmp_path: Path) -> None:
        assert _calls(tmp_path, {"src/lib.rs": (
            _TWO_GOS + "fn by_ref(a: &A) { a.go(); }\nfn by_box(b: Box<B>) { b.go(); }\n"
        )}) == {("app.by_ref", "app.A.go"), ("app.by_box", "app.B.go")}

    def test_a_receiver_of_no_written_type_has_no_edge(self, tmp_path: Path) -> None:
        """The control for the name: two types have `go`; an untyped value picks neither."""
        files = {"src/lib.rs": _TWO_GOS + "fn pick<X>(x: X) -> X { x }\nfn f() { let a = pick(A); a.go(); }\n"}
        assert _calls(tmp_path / "x", files) == {("app.f", "app.pick")}
        assert _reasons(tmp_path / "y", files) == {"unknown_receiver": 1}, (
            "`X` is whatever the caller passes: a generic return type names no type at the call"
        )

    def test_a_let_takes_its_type_from_what_is_written(self, tmp_path: Path) -> None:
        assert _calls(tmp_path, {"src/lib.rs": (
            _TWO_GOS + "impl A { pub fn new() -> Self { A } }\nfn make_b() -> B { B }\n"
            "fn f() {\n    let a = A::new();\n    a.go();\n    let b: B = make_b();\n    b.go();\n"
            "    let c = A {};\n    c.go();\n}\n"
        )}) == {("app.f", "app.A.new"), ("app.f", "app.A.go"), ("app.f", "app.make_b"), ("app.f", "app.B.go")}

    def test_a_question_mark_unwraps_a_written_result(self, tmp_path: Path) -> None:
        assert ("app.f", "app.A.go") in _calls(tmp_path, {"src/lib.rs": (
            _TWO_GOS + "impl A { pub fn load() -> Result<A, ()> { Ok(A) } }\n"
            "fn f() -> Result<(), ()> { let a = A::load()?; a.go(); Ok(()) }\n"
        )})

    def test_an_option_is_the_library_s_until_unwrapped_by_question_mark(self, tmp_path: Path) -> None:
        assert _reasons(tmp_path, {"src/lib.rs": _TWO_GOS + "fn f(a: Option<A>) { a.unwrap(); }\n"}) == {
            "library": 1,
        }

    def test_a_field_s_written_type(self, tmp_path: Path) -> None:
        assert _calls(tmp_path, {"src/lib.rs": (
            _TWO_GOS + "pub struct Holder { b: B }\nimpl Holder { fn f(&self) { self.b.go(); } }\n"
        )}) == {("app.Holder.f", "app.B.go")}

    def test_a_chain_follows_declared_return_types(self, tmp_path: Path) -> None:
        assert _calls(tmp_path, {"src/lib.rs": (
            _TWO_GOS + "impl A { pub fn new() -> Self { A } pub fn to_b(&self) -> B { B } }\n"
            "fn f() { A::new().to_b().go(); }\n"
        )}) == {("app.f", "app.A.new"), ("app.f", "app.A.to_b"), ("app.f", "app.B.go")}

    def test_a_generic_bound_and_trait_objects_name_the_trait(self, tmp_path: Path) -> None:
        assert _calls(tmp_path, {"src/lib.rs": (
            "pub trait T { fn t(&self); }\n"
            "fn g<X: T>(x: X) { x.t(); }\nfn w<X>(x: &X) where X: T { x.t(); }\n"
            "fn d(x: &dyn T) { x.t(); }\nfn i(x: impl T) { x.t(); }\n"
        )}) == {("app.g", "app.T.t"), ("app.w", "app.T.t"), ("app.d", "app.T.t"), ("app.i", "app.T.t")}

    def test_an_inner_block_s_binding_shadows_only_inside_it(self, tmp_path: Path) -> None:
        assert _calls(tmp_path, {"src/lib.rs": (
            _TWO_GOS + "fn f(x: &A) {\n    {\n        let x: &B = &B;\n        x.go();\n    }\n    x.go();\n}\n"
        )}) == {("app.f", "app.B.go"), ("app.f", "app.A.go")}

    def test_a_pattern_s_binding_has_no_type_and_shadows(self, tmp_path: Path) -> None:
        files = {"src/lib.rs": (
            _TWO_GOS + "fn f(x: &A, o: Option<B>) {\n    if let Some(x) = o { x.go(); }\n"
            "    match o { Some(x) => x.go(), None => {} }\n}\n"
        )}
        assert _calls(tmp_path / "x", files) == set()
        assert _reasons(tmp_path / "y", files) == {"unknown_receiver": 2}

    def test_a_destructured_value_s_parts_have_no_type(self, tmp_path: Path) -> None:
        """The tuple's type is written, its parts' are not read from it: `a` is unknown, not the tuple."""
        assert _reasons(tmp_path, {"src/lib.rs": (
            _TWO_GOS + "fn f(pair: (A, B)) { let (a, b) = pair; a.go(); }\n"
        )}) == {"unknown_receiver": 1}

    def test_a_blanket_impl_makes_its_names_ambiguous(self, tmp_path: Path) -> None:
        assert _reasons(tmp_path, {"src/lib.rs": (
            "pub trait Shout { fn shout(&self); }\nimpl<X: std::fmt::Debug> Shout for X { fn shout(&self) {} }\n"
            "pub struct A;\nimpl A { fn a(&self) { self.shout(); } }\n"
        )}) == {"ambiguous": 1}


def test_a_call_s_line_is_the_line_of_its_name(tmp_path: Path) -> None:
    result = _l3(tmp_path, {"src/lib.rs": (
        "pub struct A;\nimpl A {\n    pub fn new() -> Self { A }\n    pub fn go(&self) {}\n}\n"
        "fn f() {\n    A::new()\n        .go();\n}\n"
    )})

    lines = {_short(e.target_fqn): e.properties["line"] for e in result.edges if e.edge_type == "CALLS"}
    assert lines == {"app.A.new": 7, "app.A.go": 8}


def test_a_call_inside_a_macro_is_not_seen(tmp_path: Path) -> None:
    result = _l3(tmp_path, {"src/lib.rs": "fn f() -> u8 { 1 }\nfn g() { println!(\"{}\", f()); }\n"})

    assert [e for e in result.edges if e.edge_type == "CALLS"] == []
    assert result.metadata["calls"]["sites"] == 0
