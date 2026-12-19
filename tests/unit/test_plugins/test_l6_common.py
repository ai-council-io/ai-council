"""Unit tests for L6 Convention & Style Analysis plugin.

What L6 makes of REAL L3 output, language by language, is held by
`test_l6_measures_each_language_by_its_own_grammar.py`; these are the units under it.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from ai_council_plugins.context import (
    AnalysisContext,
    AnalysisResult,
    EdgeData,
    Language,
    NodeData,
)
from ai_council_plugins.l6_conventions.common import (
    ConventionPlugin,
    _split_params,
    check_naming_compliance,
    detect_docstring_format,
    detect_naming_style,
    extract_type_hint_info,
    has_docstring,
)

# ---------------------------------------------------------------------------
# Test helpers
# ---------------------------------------------------------------------------


def _make_class(
    fqn: str,
    name: str,
    *,
    is_abstract: bool = False,
    is_interface: bool = False,
) -> NodeData:
    return NodeData(
        fqn=fqn,
        label="Class",
        properties={
            "name": name,
            "is_abstract": is_abstract,
            "is_interface": is_interface,
            "is_enum": False,
            "methods_count": 0,
            "loc": 20,
        },
    )


def _make_function(
    fqn: str,
    name: str,
    *,
    is_method: bool = False,
    is_private: bool = False,
    signature: str = "",
) -> NodeData:
    return NodeData(
        fqn=fqn,
        label="Function",
        properties={
            "name": name,
            "is_method": is_method,
            "is_private": is_private,
            "signature": signature,
            "params_count": 0,
            "loc": 5,
            "cyclomatic_complexity": 1,
        },
    )


def _make_context(
    *,
    l3_nodes: list[NodeData] | None = None,
    l3_edges: list[EdgeData] | None = None,
    l1_metadata: dict | None = None,
    language: Language = Language.PYTHON,
    project_path: Path | None = None,
    files: list[Path] | None = None,
) -> AnalysisContext:
    previous: dict[str, AnalysisResult] = {}
    if l3_nodes is not None or l3_edges is not None:
        previous["L3_metrics"] = AnalysisResult(
            layer="L3_metrics",
            language=language,
            nodes=l3_nodes or [],
            edges=l3_edges or [],
        )
    if l1_metadata is not None:
        # L1 writes a node for every package it names in `package_fqns` (`l1_structure/python.py`);
        # L6 writes its totals onto that node under the label L1 gave it.
        package_nodes = [
            NodeData(fqn=fqn, label="PythonPackage", properties={})
            for fqn in l1_metadata.get("package_fqns", {}).values()
        ]
        previous["L1_structure"] = AnalysisResult(
            layer="L1_structure",
            language=language,
            nodes=package_nodes,
            metadata=l1_metadata,
        )
    return AnalysisContext(
        project_id="proj",
        project_path=project_path or Path("/tmp/fake"),
        language=language,
        files=files or [],
        previous_results=previous,
    )


# ---------------------------------------------------------------------------
# Naming style detection
# ---------------------------------------------------------------------------


class TestDetectNamingStyle:
    def test_snake_case(self) -> None:
        assert detect_naming_style("my_function") == "snake_case"
        assert detect_naming_style("simple") == "snake_case"

    def test_camel_case(self) -> None:
        assert detect_naming_style("myFunction") == "camelCase"
        assert detect_naming_style("getData") == "camelCase"

    def test_pascal_case(self) -> None:
        assert detect_naming_style("MyClass") == "PascalCase"
        assert detect_naming_style("User") == "PascalCase"

    def test_upper_case(self) -> None:
        assert detect_naming_style("MAX_SIZE") == "UPPER_CASE"
        assert detect_naming_style("API") == "UPPER_CASE"

    def test_kebab_case(self) -> None:
        assert detect_naming_style("my-component") == "kebab-case"

    def test_leading_underscore(self) -> None:
        assert detect_naming_style("_private") == "snake_case"
        assert detect_naming_style("__dunder__") == "snake_case"
        assert detect_naming_style("_MyClass") == "PascalCase"

    def test_empty_or_only_underscores(self) -> None:
        assert detect_naming_style("") == "unknown"
        assert detect_naming_style("_") == "unknown"
        assert detect_naming_style("___") == "unknown"

    def test_mixed_with_underscores(self) -> None:
        assert detect_naming_style("mixed_Style") == "snake_case"


# ---------------------------------------------------------------------------
# Naming compliance
# ---------------------------------------------------------------------------


class TestCheckNamingCompliance:
    def test_python_class_pascal(self) -> None:
        assert check_naming_compliance("UserModel", "class", "python") is True
        assert check_naming_compliance("user_model", "class", "python") is False

    def test_python_function_snake(self) -> None:
        assert check_naming_compliance("get_data", "function", "python") is True
        assert check_naming_compliance("getData", "function", "python") is False

    def test_python_dunder_always_compliant(self) -> None:
        assert check_naming_compliance("__init__", "method", "python") is True
        assert check_naming_compliance("__str__", "method", "python") is True

    def test_php_class_pascal(self) -> None:
        assert check_naming_compliance("UserRepository", "class", "php") is True

    def test_php_method_camel(self) -> None:
        assert check_naming_compliance("findById", "method", "php") is True
        assert check_naming_compliance("find_by_id", "method", "php") is False

    def test_csharp_pascal_members(self) -> None:
        assert check_naming_compliance("OrderService", "class", "csharp") is True
        assert check_naming_compliance("ComputeTotal", "method", "csharp") is True
        assert check_naming_compliance("compute_total", "method", "csharp") is False

    def test_cpp_naming(self) -> None:
        assert check_naming_compliance("RenderEngine", "class", "cpp") is True
        # C++ allows both camelCase and snake_case for functions
        assert check_naming_compliance("computeArea", "function", "cpp") is True
        assert check_naming_compliance("compute_area", "function", "cpp") is True

    def test_c_naming(self) -> None:
        assert check_naming_compliance("list_append", "function", "c") is True
        assert check_naming_compliance("listAppend", "function", "c") is False

    def test_ts_class_pascal(self) -> None:
        assert check_naming_compliance("BookService", "class", "typescript") is True

    def test_ts_function_camel(self) -> None:
        assert check_naming_compliance("createOrder", "function", "typescript") is True

    def test_unknown_language_always_compliant(self) -> None:
        assert check_naming_compliance("whatever", "function", "rust") is True

    def test_unknown_entity_always_compliant(self) -> None:
        assert check_naming_compliance("x", "constant", "python") is True

    def test_php_magic_methods_compliant(self) -> None:
        assert check_naming_compliance("__construct", "method", "php") is True
        assert check_naming_compliance("__destruct", "method", "php") is True

    def test_ts_constructor_compliant(self) -> None:
        assert check_naming_compliance("constructor", "method", "typescript") is True

    def test_single_lowercase_word_ambiguous(self) -> None:
        # "execute" is both snake_case and camelCase — should be compliant for TS
        assert check_naming_compliance("execute", "method", "typescript") is True
        assert check_naming_compliance("execute", "method", "php") is True
        # For Python, single lowercase is snake_case → compliant
        assert check_naming_compliance("execute", "method", "python") is True


# ---------------------------------------------------------------------------
# Type hint extraction
# ---------------------------------------------------------------------------


class TestExtractTypeHintInfo:
    def test_an_empty_signature_is_not_measured(self) -> None:
        """No signature is "cannot tell", never "no types written"."""
        result = extract_type_hint_info("", "python")
        assert result["has_type_hints"] is None
        assert result["type_hint_coverage"] is None

    def test_no_parens_is_not_measured(self) -> None:
        result = extract_type_hint_info("broken", "python")
        assert result["type_hint_coverage"] is None

    def test_an_unknown_language_is_refused_not_read_as_python(self) -> None:
        with pytest.raises(ValueError, match="TYPE_HINT_GRAMMARS"):
            extract_type_hint_info("def f(a: int) -> int", "cobol")

    def test_fully_typed_python(self) -> None:
        sig = "def process(self, name: str, count: int) -> bool"
        result = extract_type_hint_info(sig, "python")
        assert result["has_type_hints"] is True
        assert result["return_type_annotated"] is True
        assert result["type_hint_coverage"] == 1.0

    def test_no_types(self) -> None:
        sig = "def process(self, name, count)"
        result = extract_type_hint_info(sig, "python")
        assert result["has_type_hints"] is False
        assert result["type_hint_coverage"] == 0.0

    def test_partial_types(self) -> None:
        sig = "def process(self, name: str, count)"
        result = extract_type_hint_info(sig, "python")
        assert result["has_type_hints"] is True
        assert 0.0 < result["type_hint_coverage"] < 1.0

    def test_return_only(self) -> None:
        sig = "def process(self) -> int"
        result = extract_type_hint_info(sig, "python")
        assert result["return_type_annotated"] is True
        assert result["type_hint_coverage"] == 1.0

    def test_self_cls_excluded(self) -> None:
        sig = "def method(self, x: int) -> None"
        result = extract_type_hint_info(sig, "python")
        assert result["has_type_hints"] is True
        assert result["type_hint_coverage"] == 1.0

    def test_no_params(self) -> None:
        sig = "def run() -> None"
        result = extract_type_hint_info(sig, "python")
        assert result["has_type_hints"] is True
        assert result["type_hint_coverage"] == 1.0

    def test_complex_types(self) -> None:
        sig = "def process(items: Dict[str, List[int]]) -> Optional[str]"
        result = extract_type_hint_info(sig, "python")
        assert result["has_type_hints"] is True
        assert result["return_type_annotated"] is True


# ---------------------------------------------------------------------------
# Split params
# ---------------------------------------------------------------------------


class TestSplitParams:
    def test_simple(self) -> None:
        assert _split_params("a, b, c", angles=False) == ["a", " b", " c"]

    def test_nested_brackets(self) -> None:
        parts = _split_params("x: Dict[str, int], y: int", angles=False)
        assert len(parts) == 2

    def test_generics_and_arrows(self) -> None:
        """TypeScript: `<…>` nests, `=>` does not close anything, a string's comma is text."""
        parts = _split_params('m: Map<K, V>, cb: (x: A) => void, s = "a, b"', angles=True)
        assert [p.strip() for p in parts] == ["m: Map<K, V>", "cb: (x: A) => void", 's = "a, b"']

    def test_empty(self) -> None:
        assert _split_params("", angles=False) == []


# ---------------------------------------------------------------------------
# Docstring detection — Python
# ---------------------------------------------------------------------------


class TestDocstringPython:
    def test_single_line_docstring(self) -> None:
        source = 'def foo():\n    """Hello."""\n    pass'
        has_doc, fmt = _answered(has_docstring(source, 1, "python"))
        assert has_doc is True
        assert fmt == "plain"

    def test_multiline_docstring(self) -> None:
        source = 'def foo():\n    """Hello.\n\n    Args:\n        x: int\n    """\n    pass'
        has_doc, fmt = _answered(has_docstring(source, 1, "python"))
        assert has_doc is True
        assert fmt == "google"

    def test_no_docstring(self) -> None:
        source = "def foo():\n    x = 1\n    return x"
        has_doc, fmt = _answered(has_docstring(source, 1, "python"))
        assert has_doc is False
        assert fmt == "none"

    def test_sphinx_format(self) -> None:
        source = 'def foo():\n    """Do stuff.\n\n    :param x: the x\n    :returns: result\n    """\n    pass'
        has_doc, fmt = _answered(has_docstring(source, 1, "python"))
        assert has_doc is True
        assert fmt == "sphinx"

    def test_numpy_format(self) -> None:
        source = 'def foo():\n    """Do stuff.\n\n    Parameters\n    ----------\n    x : int\n    """\n    pass'
        has_doc, fmt = _answered(has_docstring(source, 1, "python"))
        assert has_doc is True
        assert fmt == "numpy"

    def test_a_line_outside_the_file_cannot_be_answered(self) -> None:
        assert has_docstring("def foo():\n    pass", 100, "python") is None

    def test_a_line_holding_no_declaration_cannot_be_answered(self) -> None:
        assert has_docstring("x = 1\ny = 2\n", 2, "python") is None

    def test_a_file_that_does_not_parse_cannot_be_answered(self) -> None:
        assert has_docstring("def foo(:\n    pass", 1, "python") is None


# ---------------------------------------------------------------------------
# Docstring detection — PHP/TS
# ---------------------------------------------------------------------------


class TestDocCommentAbove:
    def test_jsdoc_before_function(self) -> None:
        source = "/**\n * @param x The value\n * @returns result\n */\nfunction foo() {"
        has_doc, fmt = _answered(has_docstring(source, 5, "typescript"))  # line 5 (1-indexed)
        assert has_doc is True
        assert fmt == "jsdoc"

    def test_no_doc_comment(self) -> None:
        source = "// just a comment\nfunction foo() {"
        has_doc, _ = _answered(has_docstring(source, 2, "typescript"))
        assert has_doc is False

    def test_phpdoc(self) -> None:
        source = "/**\n * @param string $x\n * @return int\n */\npublic function foo() {"
        has_doc, _ = _answered(has_docstring(source, 5, "php"))
        assert has_doc is True

    def test_a_comment_trailing_code_is_not_documentation_in_the_line_scanner(self) -> None:
        source = "int x; /** not about foo */\nvoid foo() {}"
        has_doc, _ = _answered(has_docstring(source, 2, "cpp"))
        assert has_doc is False

    def test_java_attaches_a_javadoc_after_a_field_to_the_next_method(self) -> None:
        source = "class Example { int x; /** About foo. */\nvoid foo() {} }"
        assert has_docstring(source, 2, "java") == (True, "plain")

    def test_an_empty_block_comment_is_not_documentation(self) -> None:
        has_doc, _ = _answered(has_docstring("/**/\nvoid foo() {}", 2, "java"))
        assert has_doc is False

    def test_a_separator_line_is_not_documentation(self) -> None:
        has_doc, _ = _answered(has_docstring("//////////\nint foo() {}", 2, "cpp"))
        assert has_doc is False

    def test_line_zero_cannot_be_answered(self) -> None:
        assert has_docstring("function foo() {", 0, "typescript") is None

    def test_an_unknown_language_is_refused(self) -> None:
        with pytest.raises(ValueError, match="DOC_POSITIONS"):
            has_docstring("function foo() {", 1, "cobol")


def _answered(found: tuple[bool, str] | None) -> tuple[bool, str]:
    assert found is not None, "the question was answerable here"
    return found


# ---------------------------------------------------------------------------
# Docstring format detection
# ---------------------------------------------------------------------------


class TestDetectDocstringFormat:
    def test_google(self) -> None:
        assert detect_docstring_format("Args:\n    x: int") == "google"

    def test_sphinx(self) -> None:
        assert detect_docstring_format(":param x: the x") == "sphinx"

    def test_jsdoc(self) -> None:
        assert detect_docstring_format("@param x The value") == "jsdoc"

    def test_numpy(self) -> None:
        assert detect_docstring_format("Parameters\n----------") == "numpy"

    def test_plain(self) -> None:
        assert detect_docstring_format("Just a simple doc") == "plain"


# ---------------------------------------------------------------------------
# Plugin integration
# ---------------------------------------------------------------------------


class TestConventionPlugin:
    def test_missing_l3_returns_error(self) -> None:
        ctx = AnalysisContext(
            project_id="proj",
            project_path=Path("/tmp/fake"),
            language=Language.PYTHON,
            previous_results={},
        )
        result = ConventionPlugin().check_conventions(context=ctx)
        assert result is not None
        assert len(result.errors) > 0
        assert "L3_metrics" in result.errors[0]

    def test_empty_l3_returns_empty(self) -> None:
        ctx = _make_context(l3_nodes=[], l3_edges=[])
        result = ConventionPlugin().check_conventions(context=ctx)
        assert result is not None
        assert result.layer == "L6_conventions"
        assert len(result.nodes) == 0

    def test_class_naming_analysis(self) -> None:
        ctx = _make_context(
            l3_nodes=[_make_class("proj::python_class/mod.User", "User")],
        )
        result = ConventionPlugin().check_conventions(context=ctx)
        assert result is not None
        class_nodes = [n for n in result.nodes if n.label == "Class"]
        assert len(class_nodes) == 1
        assert class_nodes[0].properties["naming_style"] == "PascalCase"
        assert class_nodes[0].properties["naming_compliant"] is True

    def test_function_naming_python(self) -> None:
        ctx = _make_context(
            l3_nodes=[
                _make_function(
                    "proj::python_function/mod.get_data",
                    "get_data",
                    signature="def get_data(x: int) -> str",
                ),
            ],
        )
        result = ConventionPlugin().check_conventions(context=ctx)
        assert result is not None
        func_nodes = [n for n in result.nodes if n.label == "Function"]
        assert len(func_nodes) == 1
        assert func_nodes[0].properties["naming_compliant"] is True
        assert func_nodes[0].properties["has_type_hints"] is True

    def test_function_naming_noncompliant(self) -> None:
        ctx = _make_context(
            l3_nodes=[
                _make_function(
                    "proj::python_function/mod.getData",
                    "getData",
                ),
            ],
        )
        result = ConventionPlugin().check_conventions(context=ctx)
        assert result is not None
        func_nodes = [n for n in result.nodes if n.label == "Function"]
        assert func_nodes[0].properties["naming_compliant"] is False

    def test_ts_naming_compliance(self) -> None:
        ctx = _make_context(
            l3_nodes=[
                _make_function(
                    "proj::ts_function/mod.getData",
                    "getData",
                ),
            ],
            language=Language.TYPESCRIPT,
        )
        result = ConventionPlugin().check_conventions(context=ctx)
        assert result is not None
        func_nodes = [n for n in result.nodes if n.label == "Function"]
        assert func_nodes[0].properties["naming_compliant"] is True

    def test_metadata_scores(self) -> None:
        ctx = _make_context(
            l3_nodes=[
                _make_class("proj::python_class/mod.User", "User"),
                _make_function(
                    "proj::python_function/mod.get_data",
                    "get_data",
                    signature="def get_data(x: int) -> str",
                ),
            ],
        )
        result = ConventionPlugin().check_conventions(context=ctx)
        assert result is not None
        assert "naming_style_score" in result.metadata
        assert "type_hint_coverage" in result.metadata
        assert "docstring_coverage" in result.metadata
        assert result.metadata["naming_style_score"] == 1.0
        assert result.metadata["class_count"] == 1
        assert result.metadata["function_count"] == 1

    def test_type_hint_coverage_in_metadata(self) -> None:
        ctx = _make_context(
            l3_nodes=[
                _make_function(
                    "proj::python_function/mod.f1",
                    "f1",
                    signature="def f1(x: int) -> str",
                ),
                _make_function(
                    "proj::python_function/mod.f2",
                    "f2",
                    signature="def f2(y)",
                ),
            ],
        )
        result = ConventionPlugin().check_conventions(context=ctx)
        assert result is not None
        assert result.metadata["type_hint_coverage"] == 0.5

    def test_method_uses_method_entity_type(self) -> None:
        ctx = _make_context(
            l3_nodes=[
                _make_function(
                    "proj::python_function/mod.User.get_name",
                    "get_name",
                    is_method=True,
                    signature="def get_name(self) -> str",
                ),
            ],
        )
        result = ConventionPlugin().check_conventions(context=ctx)
        assert result is not None
        func_nodes = [n for n in result.nodes if n.label == "Function"]
        assert func_nodes[0].properties["naming_compliant"] is True

    def test_php_method_naming(self) -> None:
        ctx = _make_context(
            l3_nodes=[
                _make_function(
                    "proj::php_function/Foo.find_by_id",
                    "find_by_id",
                    is_method=True,
                ),
            ],
            language=Language.PHP,
        )
        result = ConventionPlugin().check_conventions(context=ctx)
        assert result is not None
        func_nodes = [n for n in result.nodes if n.label == "Function"]
        # PHP PSR-12 requires camelCase for methods
        assert func_nodes[0].properties["naming_compliant"] is False

    def test_private_functions_skip_docstring_check(self) -> None:
        """A private function is not asked to be documented: None, and out of the denominator.

        Privacy is L3's `is_private` — the real L3 writes it (held by the known-answer gate).
        """
        ctx = _make_context(
            l3_nodes=[
                _make_function(
                    "proj::python_function/mod._helper",
                    "_helper",
                    is_private=True,
                ),
            ],
        )
        result = ConventionPlugin().check_conventions(context=ctx)
        assert result is not None
        func_nodes = [n for n in result.nodes if n.label == "Function"]
        assert func_nodes[0].properties["has_docstring"] is None
        assert result.metadata["docstring_coverage"] is None
        assert result.metadata["docstring_applicable"] == 0


# ---------------------------------------------------------------------------
# Package aggregation
# ---------------------------------------------------------------------------


class TestPackageAggregation:
    def test_python_package_aggregation(self) -> None:
        ctx = _make_context(
            l3_nodes=[
                _make_class("proj::python_class/mod.User", "User"),
                _make_function(
                    "proj::python_function/mod.get_data",
                    "get_data",
                    signature="def get_data(x: int) -> str",
                ),
            ],
            l1_metadata={
                "package_fqns": {
                    "src.bookshop": "proj::python_package/src.bookshop",
                },
            },
        )
        result = ConventionPlugin().check_conventions(context=ctx)
        assert result is not None
        pkg_nodes = [n for n in result.nodes if n.label == "PythonPackage"]
        assert len(pkg_nodes) == 1
        assert "naming_style_score" in pkg_nodes[0].properties
        assert "type_hint_coverage" in pkg_nodes[0].properties
        assert "style_consistency" in pkg_nodes[0].properties

    def test_ts_package_aggregation(self) -> None:
        ctx = _make_context(
            l3_nodes=[
                _make_class("proj::ts_class/mod.User", "User"),
            ],
            l1_metadata={
                "package_name": "bookshop.root",
            },
            language=Language.TYPESCRIPT,
        )
        result = ConventionPlugin().check_conventions(context=ctx)
        assert result is not None
        pkg_nodes = [n for n in result.nodes if n.label == "TSPackage"]
        assert len(pkg_nodes) == 1

    def test_consistency_high(self) -> None:
        ctx = _make_context(
            l3_nodes=[
                _make_class("proj::python_class/mod.User", "User"),
                _make_class("proj::python_class/mod.Order", "Order"),
                _make_function("proj::python_function/mod.get_data", "get_data"),
            ],
            l1_metadata={
                "package_fqns": {
                    "mod": "proj::python_package/mod",
                },
            },
        )
        result = ConventionPlugin().check_conventions(context=ctx)
        assert result is not None
        pkg_nodes = [n for n in result.nodes if n.label == "PythonPackage"]
        assert pkg_nodes[0].properties["style_consistency"] == "high"

    def test_no_l1_returns_no_pkg_nodes(self) -> None:
        ctx = _make_context(
            l3_nodes=[
                _make_class("proj::python_class/mod.User", "User"),
            ],
        )
        result = ConventionPlugin().check_conventions(context=ctx)
        assert result is not None
        pkg_nodes = [
            n
            for n in result.nodes
            if n.label in ("PythonPackage", "PHPNamespace", "TSPackage")
        ]
        assert len(pkg_nodes) == 0
