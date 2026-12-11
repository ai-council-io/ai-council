"""L3 for Rust: types, traits, functions and methods, and the edges between them, through the real L1."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ai_council_plugins.context import AnalysisContext, AnalysisResult, Language, NodeData
from ai_council_plugins.l1_structure.rust import RustStructurePlugin
from ai_council_plugins.l3_metrics.rust import RustMetricsPlugin

if TYPE_CHECKING:
    from pathlib import Path

_CARGO = {"Cargo.toml": '[package]\nname = "app"\n'}


def _write(tmp_path: Path, files: dict[str, str]) -> list[Path]:
    paths = []
    for rel, text in files.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        if path.suffix == ".rs":
            paths.append(path)
    return sorted(paths)


def _run(tmp_path: Path, files: dict[str, str], only: str | None = None) -> AnalysisResult:
    paths = _write(tmp_path, files)
    l1 = RustStructurePlugin().analyze_structure(context=AnalysisContext("p", tmp_path, Language.RUST, paths))
    assert l1 is not None
    analysed = [p for p in paths if only is None or str(p.relative_to(tmp_path)) == only]
    result = RustMetricsPlugin().compute_metrics(context=AnalysisContext(
        "p", tmp_path, Language.RUST, analysed, previous_results={"L1_structure": l1},
    ))
    assert result is not None
    return result


def _nodes(result: AnalysisResult, label: str) -> dict[str, dict]:
    return {n.fqn.removeprefix("p::"): n.properties for n in result.nodes if n.label == label}


def _edges(result: AnalysisResult, edge_type: str) -> set[tuple[str, str]]:
    return {
        (e.source_fqn.removeprefix("p::"), e.target_fqn.removeprefix("p::"))
        for e in result.edges if e.edge_type == edge_type
    }


def _one(nodes: dict[str, dict], prefix: str) -> tuple[str, dict]:
    found = [(fqn, props) for fqn, props in nodes.items() if fqn.startswith(prefix)]
    assert len(found) == 1, f"{prefix}: {sorted(nodes)}"
    return found[0]


_MODEL = """\
/// A user of the service.
#[derive(Debug, Clone)]
pub struct User {
    pub name: String,
    age: u8,
}

pub enum Role { Admin, Guest(u8) }

pub union Bits { i: u32, f: f32 }

pub trait Named: Base {
    fn name(&self) -> String;
    fn shout(&self) -> String { self.name() }
}

pub trait Base {}
"""


def test_types_and_traits_are_classes_with_their_kind(tmp_path: Path) -> None:
    classes = _nodes(_run(tmp_path, {**_CARGO, "src/lib.rs": _MODEL}), "Class")

    assert set(classes) == {
        "rust_class/app.User", "rust_class/app.Role", "rust_class/app.Bits",
        "rust_class/app.Named", "rust_class/app.Base",
    }
    user = classes["rust_class/app.User"]
    assert (user["kind"], user["is_struct"], user["is_interface"], user["language"]) == ("struct", True, False, "rust")
    assert user["public_attributes_count"] == 1
    assert user["start_line"] == 2, (
        "the declaration starts at its first attribute (ADR-152); the doc comment is above it"
    )
    assert user["loc"] == 4, "attributes stand beside the item and are not its length"
    assert '"derive"' in user["decorators"]
    assert classes["rust_class/app.Role"]["is_enum"] is True
    assert classes["rust_class/app.Bits"]["kind"] == "union"
    named = classes["rust_class/app.Named"]
    assert (named["kind"], named["is_interface"], named["is_abstract"]) == ("trait", True, True)


def test_a_free_function_is_defined_by_its_file(tmp_path: Path) -> None:
    result = _run(tmp_path, {**_CARGO, "src/util.rs": (
        "pub async fn fetch(url: &str, retries: u8) -> u8 { 0 }\nfn helper() {}\n"
        "pub(crate) fn shared() {}\n"
    )})
    functions = _nodes(result, "Function")

    fetch = functions["rust_function/app.util.fetch"]
    assert (fetch["is_method"], fetch["is_async"]) == (False, True)
    assert (fetch["params_count"], fetch["visibility"]) == (2, "public")
    helper = functions["rust_function/app.util.helper"]
    assert (helper["visibility"], helper["is_private"]) == ("private", True)
    assert functions["rust_function/app.util.shared"]["visibility"] == "crate"
    assert ("rust_file/src/util.rs", "rust_function/app.util.fetch") in _edges(result, "DEFINES")


def test_an_inherent_method_belongs_to_its_type(tmp_path: Path) -> None:
    result = _run(tmp_path, {**_CARGO, "src/lib.rs": (
        "pub struct User { name: String }\n\n"
        "impl User {\n    pub fn new(name: String) -> Self { User { name } }\n"
        "    pub fn name(&self) -> &str { &self.name }\n}\n"
    )})
    functions = _nodes(result, "Function")

    new = functions["rust_function/app.User.new"]
    assert (new["is_method"], new["is_static"], new["params_count"]) == (True, True, 1)
    name = functions["rust_function/app.User.name"]
    assert (name["is_static"], name["params_count"]) == (False, 0), (
        "`self` is not counted, as no language counts `this`"
    )
    assert ("rust_class/app.User", "rust_function/app.User.name") in _edges(result, "HAS_METHOD")
    assert _nodes(result, "Class")["rust_class/app.User"]["methods_count"] == 2


def test_a_trait_s_methods_and_its_impls(tmp_path: Path) -> None:
    result = _run(tmp_path, {**_CARGO, "src/lib.rs": _MODEL + (
        "\nimpl Base for User {}\n"
        "impl Named for User {\n    fn name(&self) -> String { String::new() }\n}\n"
        "impl std::fmt::Display for User {\n"
        "    fn fmt(&self, f: &mut std::fmt::Formatter) -> std::fmt::Result { Ok(()) }\n}\n"
    )})
    functions = _nodes(result, "Function")
    has_method = _edges(result, "HAS_METHOD")

    assert functions["rust_function/app.Named.name"]["is_abstract"] is True
    assert functions["rust_function/app.Named.shout"]["is_abstract"] is False
    assert ("rust_class/app.Named", "rust_function/app.Named.shout") in has_method
    impl_name, _ = _one(functions, "rust_function/app.User.name@")
    impl_fmt, _ = _one(functions, "rust_function/app.User.fmt@")
    assert ("rust_class/app.User", impl_name) in has_method
    assert ("rust_class/app.User", impl_fmt) in has_method
    assert _edges(result, "IMPLEMENTS") == {
        ("rust_class/app.User", "rust_class/app.Named"), ("rust_class/app.User", "rust_class/app.Base"),
    }, "`Display` is not project code: no edge"
    assert _edges(result, "INHERITS") == {("rust_class/app.Named", "rust_class/app.Base")}


def test_a_trait_impl_method_is_named_the_same_when_its_file_is_analysed_alone(tmp_path: Path) -> None:
    files = {
        **_CARGO,
        "src/lib.rs": "pub mod model;\npub mod show;\n",
        "src/model.rs": "pub struct User;\nimpl std::fmt::Debug for User {\n"
                        "    fn fmt(&self, f: &mut std::fmt::Formatter) -> std::fmt::Result { Ok(()) }\n}\n",
        "src/show.rs": "use crate::model::User;\nimpl std::fmt::Display for User {\n"
                       "    fn fmt(&self, f: &mut std::fmt::Formatter) -> std::fmt::Result { Ok(()) }\n}\n",
    }
    whole = {f for f in _nodes(_run(tmp_path, files), "Function") if f.startswith("rust_function/app.show.")}
    alone = {f for f in _nodes(_run(tmp_path, files, only="src/show.rs"), "Function")}

    assert len(whole) == 1
    assert whole == alone, "the edit hook analyses one file; a name it computed differently would replace the node"


def test_an_impl_in_another_module_is_written_where_it_stands_and_hangs_under_its_type(tmp_path: Path) -> None:
    result = _run(tmp_path, {
        **_CARGO,
        "src/lib.rs": "pub mod model;\npub mod ops;\n",
        "src/model.rs": "pub struct User;\n",
        "src/ops.rs": "use crate::model::User;\nimpl User {\n    pub fn greet(&self) {}\n}\n",
    })

    assert ("rust_class/app.model.User", "rust_function/app.ops.User.greet") in _edges(result, "HAS_METHOD")
    assert ("rust_file/src/ops.rs", "rust_function/app.ops.User.greet") in _edges(result, "DEFINES")


def test_a_method_of_a_type_the_project_does_not_contain_is_its_file_s(tmp_path: Path) -> None:
    result = _run(tmp_path, {**_CARGO, "src/lib.rs": (
        "pub trait Shout { fn shout(&self) -> String; }\n"
        "impl Shout for String {\n    fn shout(&self) -> String { self.to_uppercase() }\n}\n"
    )})
    fqn, _ = _one(_nodes(result, "Function"), "rust_function/app.String.shout@")

    assert ("rust_file/src/lib.rs", fqn) in _edges(result, "DEFINES")
    assert not any(target == fqn for _, target in _edges(result, "HAS_METHOD"))


def test_tests_are_marked_and_inline_modules_name_their_items(tmp_path: Path) -> None:
    functions = _nodes(_run(tmp_path, {**_CARGO, "src/lib.rs": (
        "pub mod outer {\n    pub fn f() {}\n}\n\n"
        "#[cfg(test)]\nmod tests {\n    #[test]\n    fn it_works() {}\n    fn helper() {}\n}\n"
        "#[tokio::test]\nasync fn async_case() {}\n"
    )}), "Function")

    assert "rust_function/app.outer.f" in functions
    assert functions["rust_function/app.tests.it_works"]["is_test"] is True
    assert functions["rust_function/app.async_case"]["is_test"] is True
    assert functions["rust_function/app.outer.f"].get("is_test") is None


def test_complexity_counts_rust_s_branches(tmp_path: Path) -> None:
    functions = _nodes(_run(tmp_path, {**_CARGO, "src/lib.rs": (
        "pub fn decide(a: bool, b: bool, n: u8) -> u8 {\n"
        "    if a && b { return 1; }\n"
        "    match n { 0 => 0, 1 => 1, _ => 2 }\n"
        "}\n"
        "pub fn spin() { loop { break; } }\n"
    )}), "Function")

    assert functions["rust_function/app.decide"]["cyclomatic_complexity"] == 1 + 1 + 1 + 3
    assert functions["rust_function/app.spin"]["cyclomatic_complexity"] == 1


def test_every_file_is_measured(tmp_path: Path) -> None:
    files = _nodes(_run(tmp_path, {**_CARGO, "src/lib.rs": "// a comment\npub fn f() {}\n"}), "File")

    assert files["file/src/lib.rs"]["effective_loc"] == 1


def test_other_languages_are_not_answered(tmp_path: Path) -> None:
    ctx = AnalysisContext("p", tmp_path, Language.KOTLIN, [])
    assert RustMetricsPlugin().compute_metrics(context=ctx) is None


def test_without_l1_the_layer_says_so(tmp_path: Path) -> None:
    result = RustMetricsPlugin().compute_metrics(context=AnalysisContext("p", tmp_path, Language.RUST, []))
    assert result is not None
    assert result.errors == ["L1_structure results not available"]
    assert result.nodes == list[NodeData]()
