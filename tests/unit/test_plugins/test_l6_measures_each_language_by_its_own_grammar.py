"""L6 measures a language by that language's own grammar — with answers known before the run.

Two Python-specific assumptions used to apply to every language:

* a parameter counted as typed only when it contained `:`, a return only after `->` — a Java
  signature `greet(String name)` scored 0 however it was written;
* a function's source was found by NAME through an index of `class|interface|function|…`
  keywords, and its line by `def`/`function` — a Java method has neither, so the search looked
  at line 1 of whatever file matched and found no doc comment.

So these tests do not hand-build nodes: every signature, line and privacy flag comes from the REAL
L1 and L3 plugins run over a tiny source per language, and L6 is judged on what it makes of them.
A hand-built fixture is how the defect survived — it held what its author believed L3 writes.

The answers are known in advance: a statically typed language is fully typed by construction; a
gradually typed one is judged per parameter by its own syntax; JavaScript cannot state a type at
all, so its coverage is NOT MEASURED (None), never zero; a doc comment above an annotated method
is found; a private function is not asked to be documented.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from ai_council_plugins.context import AffectedScope, AnalysisContext, Language
from ai_council_plugins.l6_conventions.common import (
    DOC_POSITIONS,
    TYPE_HINT_GRAMMARS,
    ConventionPlugin,
    has_docstring,
)
from ai_council_plugins.runner import run_analysis

from tests.scale_profile import HEADROOM, JAVA_FILE_BYTES_LARGEST


def _run(root: Path, language: str, files: dict[str, str]) -> dict[str, Any]:
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return run_analysis(root, "p", [language], layers=["L1", "L3", "L6"])


def _entity(results: dict[str, Any], label: str, name: str) -> dict[str, Any]:
    """The L6 properties of the one Class/Function whose FQN ends in `name`."""
    found = [
        n.properties for n in results["L6_conventions"].nodes
        if n.label == label and _tail(n.fqn) == name
    ]
    assert len(found) == 1, f"expected one {label} {name}, got {len(found)}"
    return found[0]


def _tail(fqn: str) -> str:
    for sep in ("::", "/", ".", ":"):
        fqn = fqn.rsplit(sep, 1)[-1]
    return fqn


def _package(results: dict[str, Any]) -> dict[str, Any]:
    packages = [
        n.properties for n in results["L6_conventions"].nodes
        if n.label not in ("Class", "Function")
    ]
    assert len(packages) == 1, f"expected one package aggregate, got {len(packages)}"
    return packages[0]


# ---------------------------------------------------------------------------
# The registries are complete — a new Language cannot fall through to Python's rules
# ---------------------------------------------------------------------------


def test_every_language_has_a_type_grammar() -> None:
    assert set(TYPE_HINT_GRAMMARS) == {language.value for language in Language}


def test_every_language_says_where_its_documentation_lives() -> None:
    assert set(DOC_POSITIONS) == {language.value for language in Language}


# ---------------------------------------------------------------------------
# Java — the case that was measured wrong
# ---------------------------------------------------------------------------

_JAVA = {
    "src/main/java/org/acme/Greeter.java": """package org.acme;

import java.util.List;
import java.util.Map;

/**
 * Greets people.
 */
public class Greeter extends Base {

    /**
     * Builds a greeting.
     * @param name who
     */
    @Override
    public String greet(String name, Map<String, List<Integer>> extras) {
        return "hi " + name;
    }

    public int undocumented(int a) {
        return a;
    }

    /** Documented across a blank line, which Javadoc allows. */

    public int spaced(int a) {
        return a;
    }

    /* A plain block comment: Javadoc does not read it. */
    public int plain(int a) {
        return a;
    }

    private void helper() {
    }
}
""",
    "src/main/java/org/acme/Base.java": """package org.acme;

public abstract class Base {
    public abstract String greet(String name, java.util.Map<String, Integer> extras);
}
""",
}


class TestJava:
    @pytest.fixture(scope="class")
    def results(self, tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
        return _run(tmp_path_factory.mktemp("java"), "java", _JAVA)

    def test_every_function_is_fully_typed(self, results: dict[str, Any]) -> None:
        functions = [n.properties for n in results["L6_conventions"].nodes if n.label == "Function"]
        assert functions
        assert all(f["type_hint_coverage"] == 1.0 for f in functions)

    def test_a_javadoc_above_an_annotated_method_is_found(self, results: dict[str, Any]) -> None:
        greet = [
            n.properties for n in results["L6_conventions"].nodes
            if n.label == "Function" and n.fqn.endswith("Greeter.greet")
        ]
        assert greet[0]["has_docstring"] is True
        assert greet[0]["docstring_format"] == "jsdoc"

    def test_an_undocumented_public_method_is_not(self, results: dict[str, Any]) -> None:
        assert _entity(results, "Function", "undocumented")["has_docstring"] is False

    def test_a_private_method_is_not_asked_for_documentation(
        self, results: dict[str, Any],
    ) -> None:
        assert _entity(results, "Function", "helper")["has_docstring"] is None

    def test_class_documentation_is_read_from_its_own_file(self, results: dict[str, Any]) -> None:
        assert _entity(results, "Class", "Greeter")["has_docstring"] is True
        assert _entity(results, "Class", "Base")["has_docstring"] is False

    def test_a_blank_line_does_not_detach_a_javadoc(self, results: dict[str, Any]) -> None:
        assert _entity(results, "Function", "spaced")["has_docstring"] is True

    def test_a_plain_block_comment_is_not_documentation(self, results: dict[str, Any]) -> None:
        assert _entity(results, "Function", "plain")["has_docstring"] is False

    def test_javadoc_survives_ordinary_comments_before_annotations(self, tmp_path: Path) -> None:
        results = _run(tmp_path, "java", {"Example.java": """\
/** API. */
// @FunctionalInterface
public interface Example {
    /** @return the current value */
    // Remove later.
    /* internal note */
    @Deprecated
    int current();
    // No Javadoc.
    int other();
    @Deprecated
    /** Too late. */
    int late();
}
"""})
        assert _entity(results, "Class", "Example")["has_docstring"] is True
        current = _entity(results, "Function", "current")
        assert current["has_docstring"] is True
        assert current["docstring_format"] == "jsdoc"
        assert _entity(results, "Function", "other")["has_docstring"] is False
        assert _entity(results, "Function", "late")["has_docstring"] is False

    def test_javadoc_can_end_on_the_declaration_line(self, tmp_path: Path) -> None:
        results = _run(tmp_path, "java", {"Example.java": """\
/** A class.
 */public class Example {
    /** Constructor. */ public Example() {}
    public void next() {}
}
"""})
        assert _entity(results, "Class", "Example")["has_docstring"] is True
        assert _entity(results, "Function", "Example")["has_docstring"] is True
        assert _entity(results, "Function", "next")["has_docstring"] is False

    def test_each_method_on_one_line_gets_only_its_own_javadoc(self, tmp_path: Path) -> None:
        results = _run(tmp_path, "java", {"Example.java": """\
class Example {
    /** First. */
    public void first() {} public void second() {}
    public void third() {} /** Fourth. */ public void fourth() {}
}
"""})
        documented = [
            _entity(results, "Function", name)["has_docstring"]
            for name in ("first", "second", "third", "fourth")
        ]
        assert documented == [True, False, False, True]
        assert results["L6_conventions"].metadata["docstring_coverage"] == 0.4

    def test_javadoc_at_the_end_of_a_large_utf8_file(self, tmp_path: Path) -> None:
        padding = "/* " + "x" * (JAVA_FILE_BYTES_LARGEST * HEADROOM) + " */\n"
        source = padding + """class Example {
    String currency = "€";
    /** @return an amount in euros */
    // See the currency field.
    int amount() { return 1; }
}
"""
        results = _run(tmp_path, "java", {"Example.java": source})
        assert _entity(results, "Function", "amount")["docstring_format"] == "jsdoc"

    def test_line_lookup_respects_java_syntax_and_declines_ambiguous_lines(self) -> None:
        source = """class Example {
    /** Text. */
    // Not documentation.
    @Deprecated void old() {}
    /** Text. */ void good() {}
    void first() {} /** Text. */ void second() {}
}
"""
        assert has_docstring(source, 4, "java") == (True, "plain")
        assert has_docstring(source, 5, "java") == (True, "plain")
        assert has_docstring(source, 6, "java") is None

    def test_markdown_javadoc_keeps_its_format(self, tmp_path: Path) -> None:
        results = _run(tmp_path, "java", {"Example.java": """\
class Example {
    /// @return the amount
    /// in euros
    int amount() { return 1; }
}
"""})
        assert _entity(results, "Function", "amount")["docstring_format"] == "jsdoc"

    def test_the_aggregate_counts_only_what_could_be_documented(
        self, results: dict[str, Any],
    ) -> None:
        meta = results["L6_conventions"].metadata
        # Documentable: Greeter, Base, Greeter.greet, undocumented, spaced, plain, Base.greet —
        # helper is private and not asked.
        assert meta["docstring_applicable"] == 7
        assert meta["docstring_coverage"] == round(3 / 7, 2)
        assert meta["type_hint_coverage"] == 1.0
        assert meta["type_hint_measured"] == 6


# ---------------------------------------------------------------------------
# Python — the control: its own grammar still judged the way it was
# ---------------------------------------------------------------------------

_PYTHON = {
    "pkg/__init__.py": "",
    "pkg/mod.py": '''"""Module."""


def typed(a: int, /, b: str, *args: int, **kwargs: str) -> None:
    """Fully typed, positional-only and variadics included."""


def untyped(a, b):
    return a


def half(a: int, b):
    """Documented."""
    return b


def _private(a):
    return a


class Thing:
    """A thing."""

    def method(self, x: int) -> int:
        return x


def long_signature(
    first: int,
    second: str,
    third: float,
) -> None:
    """Documented below a signature three lines long."""


def bare():
    return 1


def bare_typed() -> int:
    return 1
''',
}


class TestPython:
    @pytest.fixture(scope="class")
    def results(self, tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
        return _run(tmp_path_factory.mktemp("python"), "python", _PYTHON)

    def test_a_fully_typed_function_is_fully_typed(self, results: dict[str, Any]) -> None:
        typed = _entity(results, "Function", "typed")
        assert typed["type_hint_coverage"] == 1.0, "positional-only or variadic types were lost"
        assert typed["has_docstring"] is True

    def test_an_untyped_function_is_untyped(self, results: dict[str, Any]) -> None:
        assert _entity(results, "Function", "untyped")["type_hint_coverage"] == 0.0
        assert _entity(results, "Function", "untyped")["has_docstring"] is False

    def test_partial_typing_is_partial(self, results: dict[str, Any]) -> None:
        assert _entity(results, "Function", "half")["type_hint_coverage"] == 0.25

    def test_a_private_function_is_not_asked_for_documentation(
        self, results: dict[str, Any],
    ) -> None:
        assert _entity(results, "Function", "_private")["has_docstring"] is None

    def test_self_is_not_a_parameter_to_type(self, results: dict[str, Any]) -> None:
        assert _entity(results, "Function", "method")["type_hint_coverage"] == 1.0

    def test_a_docstring_below_a_long_signature_is_found(self, results: dict[str, Any]) -> None:
        """The text scan this replaced gave up on the second line of a multi-line signature."""
        assert _entity(results, "Function", "long_signature")["has_docstring"] is True

    def test_without_parameters_the_return_alone_decides(self, results: dict[str, Any]) -> None:
        assert _entity(results, "Function", "bare")["type_hint_coverage"] == 0.0
        assert _entity(results, "Function", "bare_typed")["type_hint_coverage"] == 1.0


# ---------------------------------------------------------------------------
# TypeScript, PHP — gradually typed, each by its own syntax
# ---------------------------------------------------------------------------

_TYPESCRIPT = {
    "src/util.ts": """/** Adds two numbers. */
export function add(a: number, b: number): number {
  return a + b;
}

export function loose(a, b) {
  return a;
}

export const double = (x: number): number => x * 2;

export class Box {
  /** Opens the box. */
  open(force: boolean): void {}

  constructor(private readonly size: number, label) {}

  /** Subscribes. */
  on(
    event: string, // the name, e.g. "open", "close"
    handler: (payload: Map<string, number>) => void,
    raw,
  ): void {}
}
""",
    "src/widget.ts": """/** A widget. */
@Component({
  selector: 'app-widget',
})
export class Widget {
  /** Handles a click. */
  @HostListener('click', [
    '$event',
  ])
  onClick(event: MouseEvent): void {}

  @Input()
  resize(n: number): void {}
}
""",
}


class TestTypeScript:
    @pytest.fixture(scope="class")
    def results(self, tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
        return _run(tmp_path_factory.mktemp("ts"), "typescript", _TYPESCRIPT)

    def test_typed_and_untyped_functions(self, results: dict[str, Any]) -> None:
        assert _entity(results, "Function", "add")["type_hint_coverage"] == 1.0
        assert _entity(results, "Function", "loose")["type_hint_coverage"] == 0.0

    def test_an_arrow_function_keeps_its_return_type(self, results: dict[str, Any]) -> None:
        assert _entity(results, "Function", "double")["type_hint_coverage"] == 1.0

    def test_a_constructor_is_judged_by_its_parameters_alone(
        self, results: dict[str, Any],
    ) -> None:
        """TypeScript forbids a return type on a constructor; half its parameters are typed."""
        ctor = _entity(results, "Function", "constructor")
        assert ctor["type_hint_coverage"] == 0.5
        assert ctor["return_type_annotated"] is None

    def test_callback_types_and_comments_do_not_split_parameters(
        self, results: dict[str, Any],
    ) -> None:
        """`=>` is not a closing bracket and a comment's comma is not a separator: two of the
        three parameters are typed, the return is — (2/3 + 1) / 2."""
        assert _entity(results, "Function", "on")["type_hint_coverage"] == 0.83

    def test_a_decorated_exported_class_exists_and_its_docs_are_found(
        self, results: dict[str, Any],
    ) -> None:
        """The decorator on the `export` statement once hid the whole class from L3."""
        assert _entity(results, "Class", "Widget")["has_docstring"] is True
        assert _entity(results, "Function", "onClick")["has_docstring"] is True
        assert _entity(results, "Function", "resize")["has_docstring"] is False

    def test_jsdoc_is_found(self, results: dict[str, Any]) -> None:
        assert _entity(results, "Function", "add")["has_docstring"] is True
        assert _entity(results, "Function", "open")["has_docstring"] is True
        assert _entity(results, "Function", "loose")["has_docstring"] is False


_PHP = {
    "src/Greeter.php": """<?php
namespace App;

/**
 * Greets.
 */
class Greeter
{
    /**
     * Greets typed.
     */
    #[Route('/greet')]
    public function typed(int $a, ?string $b = null): string
    {
        return "x";
    }

    public function untyped($a, &$b)
    {
        return $a;
    }

    public function __construct(private readonly Clock $clock, #[\\SensitiveParameter] $raw)
    {
    }
}
""",
}


class TestPhp:
    @pytest.fixture(scope="class")
    def results(self, tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
        return _run(tmp_path_factory.mktemp("php"), "php", _PHP)

    def test_typed_and_untyped_methods(self, results: dict[str, Any]) -> None:
        assert _entity(results, "Function", "typed")["type_hint_coverage"] == 1.0
        assert _entity(results, "Function", "untyped")["type_hint_coverage"] == 0.0

    def test_a_constructor_is_judged_by_its_parameters_alone(
        self, results: dict[str, Any],
    ) -> None:
        """PHP forbids a return type on `__construct`; an attribute and modifiers are not a type."""
        ctor = _entity(results, "Function", "__construct")
        assert ctor["type_hint_coverage"] == 0.5
        assert ctor["return_type_annotated"] is None

    def test_phpdoc_is_found(self, results: dict[str, Any]) -> None:
        assert _entity(results, "Function", "typed")["has_docstring"] is True
        assert _entity(results, "Function", "untyped")["has_docstring"] is False


# ---------------------------------------------------------------------------
# JavaScript — a language with no type syntax is NOT MEASURED, never zero
# ---------------------------------------------------------------------------

_JAVASCRIPT = {
    "src/util.js": """/** Adds. */
export function add(a, b) {
  return a + b;
}
""",
}


class TestJavaScript:
    @pytest.fixture(scope="class")
    def results(self, tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
        return _run(tmp_path_factory.mktemp("js"), "javascript", _JAVASCRIPT)

    def test_type_coverage_is_not_measured(self, results: dict[str, Any]) -> None:
        add = _entity(results, "Function", "add")
        assert add["type_hint_coverage"] is None
        assert add["has_type_hints"] is None
        assert results["L6_conventions"].metadata["type_hint_coverage"] is None
        assert results["L6_conventions"].metadata["type_hint_measured"] == 0

    def test_documentation_is_still_measured(self, results: dict[str, Any]) -> None:
        assert _entity(results, "Function", "add")["has_docstring"] is True


# ---------------------------------------------------------------------------
# Kotlin, C#, C, C++ — statically typed, each with its own doc-comment form
# ---------------------------------------------------------------------------

_STATIC = {
    "kotlin": {
        "src/main/kotlin/org/acme/Calc.kt": """package org.acme

/** Calculates. */
class Calc {
    /** Adds. */
    @JvmStatic
    fun add(a: Int, b: Int): Int = a + b

    fun sub(a: Int, b: Int) = a - b
}
""",
    },
    "csharp": {
        "src/Calc.cs": """namespace Acme
{
    /// <summary>Calculates.</summary>
    public class Calc
    {
        /// <summary>Adds.</summary>
        [Obsolete]
        public int Add(int a, int b) { return a + b; }

        public int Sub(int a, int b) { return a - b; }

        // Two slashes: a remark, not documentation.
        public int Mul(int a, int b) { return a * b; }
    }
}
""",
    },
    "c": {
        "src/calc.c": """/** Adds two ints. */
int add(int a, int b) { return a + b; }

int sub(int a, int b) { return a - b; }
""",
    },
    "cpp": {
        "src/calc.cpp": """namespace acme {

/// Calculates.
class Calc {
public:
    /// Adds.
    int add(int a, int b) { return a + b; }

    int sub(int a, int b) { return a - b; }
};

/// Twice anything.
template <typename T>
T twice(T x) { return x + x; }

template <typename T>
class Holder {
public:
    /// Gets.
    template <typename U>
    U get(U u) { return u; }
};

}
""",
    },
}


@pytest.mark.parametrize("language", sorted(_STATIC))
def test_a_statically_typed_language_is_fully_typed_and_its_docs_are_found(
    language: str, tmp_path: Path,
) -> None:
    results = _run(tmp_path, language, _STATIC[language])
    functions = {
        _tail(n.fqn).lower(): n.properties
        for n in results["L6_conventions"].nodes if n.label == "Function"
    }
    assert functions, f"{language}: L3 produced no functions for the probe"
    assert all(f["type_hint_coverage"] == 1.0 for f in functions.values())
    assert functions["add"]["has_docstring"] is True, f"{language}: the doc comment was not found"
    assert functions["sub"]["has_docstring"] is False, f"{language}: a missing doc was invented"


def test_two_slashes_are_not_documentation(tmp_path: Path) -> None:
    """C# documents with `///`; a `//` remark above a method is not a doc comment."""
    results = _run(tmp_path, "csharp", _STATIC["csharp"])
    assert _entity(results, "Function", "Mul")["has_docstring"] is False


def test_a_cpp_template_reaches_the_graph_with_its_documentation(tmp_path: Path) -> None:
    """`template_declaration` once hid every template — free function, class, member — from L3."""
    results = _run(tmp_path, "cpp", _STATIC["cpp"])
    assert _entity(results, "Function", "twice")["has_docstring"] is True
    assert _entity(results, "Function", "get")["has_docstring"] is True
    assert _entity(results, "Class", "Holder")["has_docstring"] is False


# ---------------------------------------------------------------------------
# A per-file run must not write a project-wide aggregate (the M15 invariant)
# ---------------------------------------------------------------------------


def test_a_partial_scope_writes_no_package_aggregate(tmp_path: Path) -> None:
    """Per-file reanalysis runs L6 over ONE file. An aggregate it wrote would overwrite the
    project's numbers with that file's — on every save (`knowledge/decision/e147e8af…`, invariant 1)."""
    full = _run(tmp_path, "java", _JAVA)
    assert _package(full), "the full run must write the aggregate (the control)"

    context = AnalysisContext(
        project_id="p", project_path=tmp_path, language=Language.JAVA,
        files=[tmp_path / "src/main/java/org/acme/Greeter.java"],
        previous_results={"L1_structure": full["L1_structure"], "L3_metrics": full["L3_metrics"]},
        affected_scope=AffectedScope(
            changed_file_paths=frozenset({"src/main/java/org/acme/Greeter.java"}),
            changed_module_fqns=frozenset(), changed_package_fqns=frozenset(),
            affected_class_fqns=frozenset(), affected_function_fqns=frozenset(),
            structural_change=False,
        ),
    )
    partial = ConventionPlugin().check_conventions(context)
    assert partial is not None
    assert [n for n in partial.nodes if n.label not in ("Class", "Function")] == []
