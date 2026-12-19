"""L6 Convention & Style Analysis — every language measured by its own grammar.

What it does NOT do:

* resolve inherited documentation. Java coverage counts explicit Javadoc on each declaration;
* report a zero for something it could not measure. JavaScript cannot state a type, so its type
  coverage is `None` ("not measured"); a private entity is not asked to be documented, so it is
  `None` there too; an aggregate over nothing measurable is `None`, not 0.0;
* see a type a language INFERS. Java, Kotlin, C#, C and C++ are fully typed by construction (the
  compiler checks every declared and inferred type), so they score 1.0 — the language's guarantee,
  not a measurement of the author's diligence. A TypeScript parameter with only a default value
  (`a = 1`) is inferred, not annotated, and counts as untyped;
* know a TypeScript setter from a method: the signature L3 writes does not say `set`, and a setter
  cannot declare a return type, so a setter scores at most 0.5 (measured by construction, not seen
  on a live project yet);
* exempt test code from either denominator — a test method without a Javadoc counts as
  undocumented like any other;
* know privacy beyond what L3 says. `is_private` comes from L3, and for C and C++ that is a
  leading underscore only — access sections are not read — so a C++ `private:` method is asked
  for documentation. Classes carry no privacy flag in any language, so every class is asked.

Analyzes naming conventions, type hint coverage, and docstring coverage on L3 Class/Function
nodes. Outputs augmentation nodes (same FQN, new properties) and one aggregate per language run,
each score beside the number of entities it stands on.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Callable, Iterable, Iterator
from functools import cached_property
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ai_council_plugins.context import (
    AnalysisResult,
    Language,
    NodeData,
    language_metadata_views,
)
from ai_council_plugins.hookspecs import hookimpl
from ai_council_plugins.l3_metrics.java import NO_JAVADOC, javadoc_offsets_by_line

if TYPE_CHECKING:
    from ai_council_plugins.context import AnalysisContext

# ---------------------------------------------------------------------------
# Naming style detection
# ---------------------------------------------------------------------------

# Patterns to identify naming styles
_UPPER_CASE_RE = re.compile(r"^[A-Z][A-Z0-9]*(_[A-Z0-9]+)*$")
_SNAKE_CASE_RE = re.compile(r"^[a-z][a-z0-9]*(_[a-z0-9]+)*$")
_CAMEL_CASE_RE = re.compile(r"^[a-z][a-zA-Z0-9]*$")
_PASCAL_CASE_RE = re.compile(r"^[A-Z][a-zA-Z0-9]*$")
_KEBAB_CASE_RE = re.compile(r"^[a-z][a-z0-9]*(-[a-z0-9]+)+$")

# Python dunder / PHP magic methods that should be excluded from naming checks
_DUNDER_RE = re.compile(r"^__\w+__$")
# PHP magic methods
_PHP_MAGIC_RE = re.compile(r"^__\w+$")
# TS/JS special names
_TS_SPECIAL = {"constructor"}

# Ordered list of (regex, style_name) for pattern matching
_STYLE_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (_UPPER_CASE_RE, "UPPER_CASE"),
    (_SNAKE_CASE_RE, "snake_case"),
    (_KEBAB_CASE_RE, "kebab-case"),
    (_PASCAL_CASE_RE, "PascalCase"),
    (_CAMEL_CASE_RE, "camelCase"),
]


def detect_naming_style(name: str) -> str:
    """Detect naming style of a given identifier.

    Returns: 'snake_case', 'camelCase', 'PascalCase', 'UPPER_CASE',
             'kebab-case', or 'unknown'.
    """
    if not isinstance(name, str) or not name:
        return "unknown"
    if name.startswith("_"):
        stripped = name.lstrip("_")
        return "unknown" if not stripped else detect_naming_style(stripped)

    for pattern, style in _STYLE_PATTERNS:
        if pattern.match(name):
            return style

    # Mixed case with underscores (e.g., mixed_Style)
    return "snake_case" if "_" in name else "unknown"


# Language-specific naming rules: entity_type → set of allowed styles
_NAMING_RULES: dict[str, dict[str, set[str]]] = {
    "python": {
        "class": {"PascalCase"},
        "function": {"snake_case"},
        "method": {"snake_case"},
    },
    "php": {
        "class": {"PascalCase"},
        "function": {"camelCase"},
        "method": {"camelCase"},
    },
    "typescript": {
        "class": {"PascalCase"},
        "function": {"camelCase"},
        "method": {"camelCase"},
    },
    "javascript": {
        "class": {"PascalCase"},
        "function": {"camelCase"},
        "method": {"camelCase"},
    },
    # C# uses PascalCase for types and members (methods, public properties).
    "csharp": {
        "class": {"PascalCase"},
        "function": {"PascalCase"},
        "method": {"PascalCase"},
    },
    # C and C++ have no single dominant convention; allow the common styles
    # to avoid false-positive naming violations.
    "cpp": {
        "class": {"PascalCase"},
        "function": {"camelCase", "snake_case"},
        "method": {"camelCase", "snake_case"},
    },
    "c": {
        "class": {"PascalCase", "snake_case"},
        "function": {"snake_case"},
        "method": {"snake_case"},
    },
    # Java: PascalCase types, camelCase methods.
    "java": {
        "class": {"PascalCase"},
        "function": {"camelCase"},
        "method": {"camelCase"},
    },
    # Kotlin: PascalCase types, camelCase functions.
    "kotlin": {
        "class": {"PascalCase"},
        "function": {"camelCase"},
        "method": {"camelCase"},
    },
    # Rust (RFC 430): UpperCamelCase types and traits, snake_case functions and methods.
    "rust": {
        "class": {"PascalCase"},
        "function": {"snake_case"},
        "method": {"snake_case"},
    },
}


def _is_special_name(name: str, lang_key: str) -> bool:
    """Check if name is a language-specific special name (always compliant)."""
    if _DUNDER_RE.match(name):
        return True
    if lang_key == "php" and _PHP_MAGIC_RE.match(name):
        return True
    return lang_key in ("typescript", "javascript") and name in _TS_SPECIAL


def check_naming_compliance(
    name: str,
    entity_type: str,
    language: str,
) -> bool:
    """Check if name matches language+entity conventions."""
    lang_key = language.lower()
    if _is_special_name(name, lang_key):
        return True

    style = detect_naming_style(name)
    allowed = _NAMING_RULES.get(lang_key, {}).get(entity_type, set())

    if not allowed:
        return True  # no rules -> compliant

    # Single lowercase words are ambiguous: both snake_case and camelCase
    if style == "snake_case" and "_" not in name and "camelCase" in allowed:
        return True

    return style in allowed


# ---------------------------------------------------------------------------
# Type annotations — each language by its own grammar
# ---------------------------------------------------------------------------

#: A function's type facts. Every value is `None` when there is nothing to measure — a language
#: with no type syntax, a constructor with nothing declarable, a signature L3 did not write —
#: because "not measured" is a different fact from "no types written", and a zero states the second.
TypeHintInfo = dict[str, Any]

_NOT_MEASURED: TypeHintInfo = {
    "has_type_hints": None, "type_hint_coverage": None, "return_type_annotated": None,
}


def _statically_typed(_signature: str) -> TypeHintInfo:
    """Java, Kotlin, C#, C, C++, Rust: every parameter and return has a static type, by construction.

    1.0 is the language's own guarantee — code without the types does not compile. Kotlin and C++
    may INFER a declared type (`fun f() = 1`, `auto`); an inferred type is still a static type the
    compiler checks. A Rust `fn` must write every parameter's type; an omitted return type is `()`.
    """
    return {"has_type_hints": True, "type_hint_coverage": 1.0, "return_type_annotated": True}


def _no_type_syntax(_signature: str) -> TypeHintInfo:
    """JavaScript cannot state a type, so its coverage is NOT MEASURED — never zero."""
    return dict(_NOT_MEASURED)


def _python_type_hints(signature: str) -> TypeHintInfo:
    """`def f(a: int, /, *args: str) -> T`: a parameter is typed by `: T`, the return by `-> T`.

    `self` / `cls` are not parameters to annotate; `/` and a bare `*` are separators. `__init__`
    is NOT exempt from the return: `-> None` is declarable there, and mypy asks for it.
    """
    return _gradual_hints(
        signature, returns=_ARROW_RETURN, skip=frozenset({"self", "cls"}),
        undeclarable_return=frozenset(), is_typed=_colon_typed, angles=False,
    )


def _typescript_type_hints(signature: str) -> TypeHintInfo:
    """`name(a: T, b?: U, ...rest: V[]): R`: typed by a top-level `:`, the return by `): R`.

    A destructured `{ a, b }: Props` is typed by the `:` after its braces; `{ a: b }` alone renames
    and types nothing. `this: T` is a type-only pseudo-parameter, not one to count. A constructor
    cannot declare a return type, so its return is not counted against it.
    """
    return _gradual_hints(
        _without_comments(signature), returns=_COLON_RETURN, skip=frozenset({"this"}),
        undeclarable_return=frozenset({"constructor"}), is_typed=_colon_typed, angles=True,
    )


def _php_type_hints(signature: str) -> TypeHintInfo:
    """`function f(int $a, ?Foo &$b = null): string`: typed by a type before `$name`.

    Attributes (`#[X]`) and promoted-constructor modifiers (`private readonly`) are not a type.
    `__construct` and `__destruct` cannot declare a return type, so theirs is not counted.
    """
    return _gradual_hints(
        _without_comments(signature), returns=_COLON_RETURN, skip=frozenset(),
        undeclarable_return=frozenset({"__construct", "__destruct"}), is_typed=_php_typed,
        angles=False,
    )


#: How each language states a type. A language missing here is refused by name rather than read
#: as Python — which is exactly the defect this table replaced.
TYPE_HINT_GRAMMARS: dict[str, Callable[[str], TypeHintInfo]] = {
    Language.PYTHON.value: _python_type_hints,
    Language.TYPESCRIPT.value: _typescript_type_hints,
    Language.PHP.value: _php_type_hints,
    Language.JAVASCRIPT.value: _no_type_syntax,
    Language.JAVA.value: _statically_typed,
    Language.KOTLIN.value: _statically_typed,
    Language.CSHARP.value: _statically_typed,
    Language.C.value: _statically_typed,
    Language.CPP.value: _statically_typed,
    Language.RUST.value: _statically_typed,
}


def extract_type_hint_info(signature: str, language: str) -> TypeHintInfo:
    """Type facts of one signature, read by the grammar of the language it is written in."""
    grammar = TYPE_HINT_GRAMMARS.get(language)
    if grammar is None:
        msg = f"no type-hint grammar for language {language!r}; add it to TYPE_HINT_GRAMMARS"
        raise ValueError(msg)
    return grammar(signature)


_ARROW_RETURN = re.compile(r"^\s*->\s*\S")
_COLON_RETURN = re.compile(r"^\s*:\s*\S")
_PHP_MODIFIERS = re.compile(r"^(?:(?:public|protected|private|readonly|var)\s+)+")


def _gradual_hints(
    signature: str, *, returns: re.Pattern[str], skip: frozenset[str],
    undeclarable_return: frozenset[str], is_typed: Callable[[str], bool], angles: bool,
) -> TypeHintInfo:
    """Coverage of a gradually typed signature: the parameters' share, averaged with the return.

    Without parameters to annotate, the return alone decides. A function whose return the language
    forbids declaring is judged by its parameters alone — and with none of those either, there is
    nothing to measure.
    """
    parts = _signature_parts(signature)
    if parts is None:
        return dict(_NOT_MEASURED)
    name, params_str, tail = parts
    params = [
        param for param in (p.strip() for p in _split_params(params_str, angles=angles))
        if param and param not in ("/", "*") and _param_name(param) not in skip
    ]
    typed = sum(1 for param in params if is_typed(param))

    if name in undeclarable_return:
        if not params:
            return dict(_NOT_MEASURED)
        return {
            "has_type_hints": typed > 0, "type_hint_coverage": round(typed / len(params), 2),
            "return_type_annotated": None,
        }

    return_annotated = bool(returns.search(tail))
    returned = 1.0 if return_annotated else 0.0
    coverage = (typed / len(params) + returned) / 2.0 if params else returned
    return {
        "has_type_hints": typed > 0 or return_annotated,
        "type_hint_coverage": round(coverage, 2),
        "return_type_annotated": return_annotated,
    }


def _signature_parts(signature: str) -> tuple[str, str, str] | None:
    """`(name, parameters, text after the parameter list)`, or None without a parameter list.

    The closing parenthesis is found by DEPTH, outside string literals: a return type may hold
    parentheses of its own (`f(): (x: number) => void`) and a default may hold one in a string.
    """
    start = signature.find("(") if signature else -1
    if start == -1:
        return None
    head = signature[:start].split()
    depth = 0
    for i, ch in _outside_strings(signature, start):
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
            if depth == 0:
                return (head[-1] if head else ""), signature[start + 1:i], signature[i + 1:]
    return None


def _outside_strings(text: str, start: int = 0) -> Iterator[tuple[int, str]]:
    """Each character of `text` from `start` that is not inside a string literal."""
    quote = ""
    escaped = False
    for i in range(start, len(text)):
        ch = text[i]
        if quote:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == quote:
                quote = ""
            continue
        if ch in "\"'`":
            quote = ch
            continue
        yield i, ch


def _at_top_level(text: str, *, angles: bool) -> Iterator[tuple[int, str]]:
    """Characters outside string literals and brackets. `=>` and `->` are arrows, not brackets."""
    depth = 0
    for i, ch in _outside_strings(text):
        if ch in "([{" or (angles and ch == "<"):
            depth += 1
        elif ch in ")]}" or (angles and ch == ">" and text[i - 1:i] not in ("=", "-")):
            depth -= 1
        elif depth == 0:
            yield i, ch


def _split_params(params_str: str, *, angles: bool) -> list[str]:
    """Split a parameter list at its top-level commas."""
    if not params_str.strip():
        return []
    cuts = [i for i, ch in _at_top_level(params_str, angles=angles) if ch == ","]
    bounds = [-1, *cuts, len(params_str)]
    return [params_str[a + 1:b] for a, b in zip(bounds, bounds[1:], strict=False)]


def _param_name(param: str) -> str:
    match = re.match(r"[*.]*(\w+)", param)
    return match.group(1) if match else ""


def _colon_typed(param: str) -> bool:
    """Typed when a top-level `:` comes before any top-level `=` (`a: int = 1`, not `a=lambda x: x`)."""
    first = {ch: i for i, ch in reversed(list(_at_top_level(param, angles=False))) if ch in ":="}
    return ":" in first and first[":"] < first.get("=", len(param))


def _php_typed(param: str) -> bool:
    """Typed when something other than a modifier stands before the `$name`."""
    bare = _without_php_attributes(param).strip()
    dollar = bare.find("$")
    if dollar == -1:
        return False
    head = _PHP_MODIFIERS.sub("", bare[:dollar].strip())
    return bool(head.replace("&", "").replace("...", "").strip())


def _without_php_attributes(text: str) -> str:
    """`text` with every `#[...]` attribute removed, nested brackets included."""
    out: list[str] = []
    i = 0
    while i < len(text):
        if text.startswith("#[", i):
            depth = 0
            j = i + 1
            while j < len(text):
                depth += {"[": 1, "]": -1}.get(text[j], 0)
                if depth == 0:
                    break
                j += 1
            i = j + 1
            continue
        out.append(text[i])
        i += 1
    return "".join(out)


def _without_comments(text: str) -> str:
    """`text` with `//` and `/* */` comments removed, string literals left intact.

    A multi-line parameter list carries comments, and a comment may hold a comma, a colon or an
    apostrophe — each of which would otherwise be read as syntax. Not applied to Python, where
    `//` is floor division and L3 writes the signature through `ast.unparse` without comments.
    """
    out: list[str] = []
    i = 0
    quote = ""
    while i < len(text):
        ch = text[i]
        if quote:
            out.append(ch)
            if ch == "\\" and i + 1 < len(text):
                out.append(text[i + 1])
                i += 2
                continue
            if ch == quote:
                quote = ""
            i += 1
            continue
        if ch in "\"'`":
            quote = ch
        elif text.startswith("//", i):
            end = text.find("\n", i)
            i = len(text) if end == -1 else end
            continue
        elif text.startswith("/*", i):
            end = text.find("*/", i + 2)
            i = len(text) if end == -1 else end + 2
            out.append(" ")
            continue
        out.append(ch)
        i += 1
    return "".join(out)


# ---------------------------------------------------------------------------
# Documentation — where each language keeps it
# ---------------------------------------------------------------------------

# Docstring format markers
_GOOGLE_RE = re.compile(r"\b(Args|Returns|Raises|Yields|Note|Example):", re.MULTILINE)
_NUMPY_RE = re.compile(
    r"\b(Parameters|Returns|Raises|Yields|Notes|Examples)\s*\n\s*-+",
    re.MULTILINE,
)
_SPHINX_RE = re.compile(r":(param|returns|rtype|raises|type)\s", re.MULTILINE)
_JSDOC_RE = re.compile(r"@(param|returns|return|throws|type)\s", re.MULTILINE)


def detect_docstring_format(docstring: str) -> str:
    """Detect docstring format from content."""
    if _SPHINX_RE.search(docstring):
        return "sphinx"
    if _NUMPY_RE.search(docstring):
        return "numpy"
    if _GOOGLE_RE.search(docstring):
        return "google"
    if _JSDOC_RE.search(docstring):
        return "jsdoc"
    return "plain"


#: Java uses the comment token attached to the declaration, including inline Javadoc.
DOC_POSITIONS: dict[str, str] = {
    Language.PYTHON.value: "body",
    Language.PHP.value: "above",
    Language.TYPESCRIPT.value: "above",
    Language.JAVASCRIPT.value: "above",
    Language.CSHARP.value: "above",
    Language.CPP.value: "above",
    Language.C.value: "above",
    Language.JAVA.value: "javadoc",
    Language.KOTLIN.value: "above",
    Language.RUST.value: "above",
}


_MARKDOWN_JAVADOC = re.compile(rb"///[^\n]*(?:\n[ \t]*///(?!/)[^\n]*)*")


class SourceFile:
    """Source and its lazy documentation lookups, kept for one file at a time."""

    def __init__(self, text: str) -> None:
        self._text = text
        self.lines = text.splitlines()
        self._docstrings: dict[int, str | None] | None = None
        self._parse_failed = False

    def documentation(
        self, start_line: int, language: str, *, javadoc_start_byte: int | None = None,
    ) -> tuple[bool, str] | None:
        """Whether the declaration on 1-based `start_line` is documented, and in what format.

        `None` when the question cannot be answered here — the line holds no declaration the
        language's parser knows, or the file does not parse. "Cannot tell" is not "undocumented".
        """
        position = DOC_POSITIONS.get(language)
        if position is None:
            msg = f"no documentation position for language {language!r}; add it to DOC_POSITIONS"
            raise ValueError(msg)
        if not 1 <= start_line <= len(self.lines):
            return None
        if position == "body":
            docstrings = self._python_docstrings()
            if docstrings is None or start_line not in docstrings:
                return None
            doc = docstrings[start_line]
            doc = doc if doc and doc.strip() else None
        elif position == "javadoc":
            return self._javadoc(start_line, javadoc_start_byte)
        else:
            doc = _doc_comment_above(self.lines, start_line)
        return (True, detect_docstring_format(doc)) if doc is not None else (False, "none")

    @cached_property
    def _utf8(self) -> bytes:
        return self._text.encode("utf-8")

    @cached_property
    def _javadoc_offsets(self) -> dict[int, int | None]:
        """Only line-only callers need a parse. L3 already supplies the exact offset."""
        return javadoc_offsets_by_line(self._utf8)

    def _javadoc(self, line: int, start: int | None) -> tuple[bool, str] | None:
        """A missing delimiter at L3's offset means the source no longer matches the parse."""
        if start is None:
            start = self._javadoc_offsets.get(line)
        if start == NO_JAVADOC:
            return False, "none"
        if start is None or start < 0:
            return None
        if self._utf8.startswith(b"/**", start):
            end = self._utf8.find(b"*/", start + 2)
            if end < 0:
                return None
            doc = self._utf8[start:end + 2]
        elif match := _MARKDOWN_JAVADOC.match(self._utf8, start):
            doc = match.group()
        else:
            return None
        return True, detect_docstring_format(doc.decode("utf-8"))

    def _python_docstrings(self) -> dict[int, str | None] | None:
        """`def`/`class` line → its docstring, by Python's own parser.

        It replaced a text scan that gave up five lines below the `def` and on the second line of a
        multi-line signature — the common shape of a function with several typed parameters.
        """
        if self._docstrings is None and not self._parse_failed:
            try:
                tree = ast.parse(self._text)
            except (SyntaxError, ValueError):
                self._parse_failed = True
                return None
            self._docstrings = {
                node.lineno: ast.get_docstring(node, clean=False)
                for node in ast.walk(tree)
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            }
        return self._docstrings


def _doc_comment_above(lines: list[str], start_line: int) -> str | None:
    """The doc comment directly above the declaration on 1-based `start_line`, or None.

    L3's `start_line` includes annotations, decorators, attributes and `template <…>` heads.
    The line scanner skips only blank lines and excludes comments trailing code.
    """
    i = start_line - 2
    while i >= 0 and not lines[i].strip():
        i -= 1
    if i < 0:
        return None
    end = i
    last = lines[end].strip()
    if _is_line_doc(last):
        first = i
        while first > 0 and _is_line_doc(lines[first - 1].strip()):
            first -= 1
        return "\n".join(lines[first:end + 1])
    if not last.endswith("*/"):
        return None
    if not last.startswith("/*"):
        if "/*" in last:
            return None  # `code(); /* note */` — a comment trailing code, not a doc comment
        i -= 1
        while i >= 0 and not lines[i].strip().startswith("/*"):
            if "*/" in lines[i]:
                return None  # left the comment without finding where it opened
            i -= 1
        if i < 0:
            return None
    opening = lines[i].strip()
    is_doc = opening.startswith(("/**", "/*!")) and not opening.startswith("/**/")
    return "\n".join(lines[i:end + 1]) if is_doc else None


def _is_line_doc(line: str) -> bool:
    """`///` or `//!` — but not a `////…` separator line."""
    return line.startswith(("///", "//!")) and not line.startswith("////")


def has_docstring(source: str, start_line: int, language: str) -> tuple[bool, str] | None:
    """Whether the declaration on 1-based `start_line` of `source` is documented.

    One-off form of `SourceFile.documentation`; the plugin reads each file once instead.
    """
    return SourceFile(source).documentation(start_line, language)


# ---------------------------------------------------------------------------
# Plugin
# ---------------------------------------------------------------------------


class ConventionPlugin:
    """L6: Analyze naming conventions, type hints, docstrings.

    Language-agnostic in its INPUT — works with L3 Class/Function nodes — and language-specific in
    its judgement: `TYPE_HINT_GRAMMARS` and `DOC_POSITIONS`. Outputs augmentation nodes (same FQN,
    convention properties) and one aggregate per language run.
    """

    @hookimpl
    def check_conventions(self, context: AnalysisContext) -> AnalysisResult | None:
        l3 = context.previous_results.get("L3_metrics")
        if not l3:
            return AnalysisResult(
                layer="L6_conventions",
                language=context.language,
                errors=["L3_metrics results required"],
            )

        l1 = context.previous_results.get("L1_structure")
        nodes, class_stats, func_stats = _collect_entity_stats(
            l3.nodes, context.language.value, context.project_path,
        )

        # A per-file run sees ONE file: an aggregate it wrote would replace the project's numbers
        # with that file's on every save (invariant 1, `knowledge/decision/e147e8af…`).
        project_rollup = context.affected_scope is None
        if project_rollup:
            nodes.extend(_aggregate_packages(context, l1, class_stats, func_stats))

        return AnalysisResult(
            layer="L6_conventions",
            language=context.language,
            nodes=nodes,
            metadata={
                **_convention_totals(class_stats, func_stats),
                "project_rollup": project_rollup,
                "class_count": len(class_stats),
                "function_count": len(func_stats),
            },
        )


def _collect_entity_stats(
    l3_nodes: list[NodeData], lang: str, project_path: Path,
) -> tuple[list[NodeData], list[dict[str, Any]], list[dict[str, Any]]]:
    """Analyze all Class/Function nodes and collect convention stats."""
    entities = [node for node in l3_nodes if node.label in ("Class", "Function")]
    docs = _documentation_by_node(entities, lang, project_path)

    nodes: list[NodeData] = []
    class_stats: list[dict[str, Any]] = []
    func_stats: list[dict[str, Any]] = []
    for node in entities:
        has_doc, doc_format = docs[id(node)]
        if node.label == "Class":
            props = _analyze_class(node, lang, has_doc, doc_format)
            class_stats.append(props)
        else:
            props = _analyze_function(node, lang, has_doc, doc_format)
            func_stats.append(props)
        nodes.append(NodeData(fqn=node.fqn, label=node.label, properties=props))

    return nodes, class_stats, func_stats


# ---------------------------------------------------------------------------
# Source access — by the node's own file and line
# ---------------------------------------------------------------------------


def _documentation_by_node(
    entities: list[NodeData], lang: str, project_path: Path,
) -> dict[int, tuple[bool | None, str | None]]:
    """`(documented, format)` per entity, reading each file ONCE and holding one file at a time.

    Java declarations can share a line, so L3 also supplies each one's Javadoc offset.

    `(None, None)` means the question does not apply or cannot be answered: a private entity is
    not asked to be documented, and an unreadable file cannot say "no".
    """
    answers: dict[int, tuple[bool | None, str | None]] = {}
    by_file: dict[str, list[NodeData]] = {}
    for node in entities:
        if node.properties.get("is_private"):
            answers[id(node)] = (None, None)
            continue
        file_path = node.properties.get("file_path")
        by_file.setdefault(file_path if isinstance(file_path, str) else "", []).append(node)

    for file_path, group in by_file.items():
        source = _read_source(project_path, file_path)
        for node in group:
            start = node.properties.get("start_line")
            found = (
                source.documentation(start, lang, javadoc_start_byte=node.properties.get("javadoc_start_byte"))
                if source is not None and isinstance(start, int) and start >= 1 else None
            )
            answers[id(node)] = found if found is not None else (None, None)
    return answers


def _read_source(project_path: Path, file_path: str) -> SourceFile | None:
    if not file_path:
        return None
    path = Path(file_path)
    try:
        text = (path if path.is_absolute() else project_path / path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    return SourceFile(text)


# ---------------------------------------------------------------------------
# Analysis
# ---------------------------------------------------------------------------


def _analyze_class(
    node: NodeData, lang: str, has_doc: bool | None, doc_format: str | None,
) -> dict[str, Any]:
    """Analyze a Class node for conventions."""
    name = node.properties.get("name", "")
    return {
        "naming_style": detect_naming_style(name),
        "naming_compliant": check_naming_compliance(name, "class", lang),
        "has_docstring": has_doc,
        "docstring_format": doc_format,
    }


def _analyze_function(
    node: NodeData, lang: str, has_doc: bool | None, doc_format: str | None,
) -> dict[str, Any]:
    """Analyze a Function node for conventions."""
    name = node.properties.get("name", "")
    entity_type = "method" if node.properties.get("is_method", False) else "function"
    signature = node.properties.get("signature")
    return {
        "naming_style": detect_naming_style(name),
        "naming_compliant": check_naming_compliance(name, entity_type, lang),
        "has_docstring": has_doc, "docstring_format": doc_format,
        **extract_type_hint_info(signature if isinstance(signature, str) else "", lang),
    }


# ---------------------------------------------------------------------------
# Aggregation — three states, and the count each number stands on
# ---------------------------------------------------------------------------


def _share(values: Iterable[float | bool | None]) -> tuple[float | None, int]:
    """Mean over the values that were measured, and how many that was; `None` when none were.

    Replaced `x / (len(items) or 1)` and `... if items else 0.0`, both of which turned "nothing
    here could be measured" into a confident 0.
    """
    measured = [float(v) for v in values if v is not None]
    if not measured:
        return None, 0
    return round(sum(measured) / len(measured), 2), len(measured)


def _convention_totals(
    class_stats: list[dict[str, Any]], func_stats: list[dict[str, Any]],
) -> dict[str, Any]:
    """The run's three scores, each beside the number of entities it stands on.

    `type_hint_coverage` is the MEAN of the per-function coverage — the same quantity under the
    same name at both levels. (It used to be the share of functions with ANY annotation, a
    different metric wearing this one's name.) The counts travel with the scores so that a reader
    combining several runs — languages — weights each by what it measured: an unweighted average of
    averages gives 50 TypeScript functions the same say as 8 000 Java ones.
    """
    entities = class_stats + func_stats
    naming, naming_judged = _share(s.get("naming_compliant") for s in entities)
    types, type_measured = _share(s.get("type_hint_coverage") for s in func_stats)
    docs, doc_applicable = _share(s.get("has_docstring") for s in entities)
    return {
        "naming_style_score": naming, "naming_judged": naming_judged,
        "type_hint_coverage": types, "type_hint_measured": type_measured,
        "docstring_coverage": docs, "docstring_applicable": doc_applicable,
    }


#: Each score L6 reports, beside the count of entities it stands on.
CONVENTION_SCORES: tuple[tuple[str, str], ...] = (
    ("naming_style_score", "naming_judged"),
    ("type_hint_coverage", "type_hint_measured"),
    ("docstring_coverage", "docstring_applicable"),
)


def project_convention_totals(result: AnalysisResult) -> dict[str, Any]:
    """The project's convention scores across every language run L6 made, as one set.

    A merged multi-language result keeps each language's totals under its own key
    (`knowledge/note/6e3c048e…`), so a reader that indexed `result.metadata` directly got nothing —
    and L9 read that nothing as 0.0 on every multi-language project. Each score is combined
    weighted by its count; a run that reports a score WITHOUT a count cannot be weighted and is
    left out rather than guessed at, and a score nothing measured stays `None`.
    """
    views = language_metadata_views(result)
    totals: dict[str, Any] = {}
    for score_key, count_key in CONVENTION_SCORES:
        weighted = 0.0
        count = 0
        for view in views:
            score, n = view.get(score_key), view.get(count_key)
            if isinstance(score, (int, float)) and isinstance(n, int) and n > 0:
                weighted += score * n
                count += n
        totals[score_key] = round(weighted / count, 2) if count else None
        totals[count_key] = count
    return totals


def _determine_consistency(naming_score: float | None) -> str | None:
    """Map naming score to a consistency level label."""
    if naming_score is None:
        return None
    if naming_score >= 0.9:
        return "high"
    if naming_score >= 0.7:
        return "moderate"
    return "low"


def _label_l1_wrote(l1: AnalysisResult, fqn: str) -> str:
    """The label L1 wrote the package node with — the totals are written onto that same node.

    A package L1 named in its metadata but wrote no node for is refused: any label chosen here
    would be a guess written onto a node no layer owns.
    """
    for node in l1.nodes:
        if node.fqn == fqn:
            return node.label
    raise ValueError(f"L1 named the package {fqn} but wrote no node for it")


def _collect_package_fqns(l1: AnalysisResult) -> dict[str, str]:
    """Collect package/namespace FQN mappings from L1 metadata."""
    pkg_fqns: dict[str, str] = {}
    for key in ("package_fqns", "namespace_fqns"):
        if key in l1.metadata:
            pkg_fqns.update(l1.metadata[key])
    return pkg_fqns


def _aggregate_packages(
    context: AnalysisContext,
    l1: AnalysisResult | None,
    class_stats: list[dict[str, Any]],
    func_stats: list[dict[str, Any]],
) -> list[NodeData]:
    """The run's totals, written on the language's root package, where the graph reads them.

    A score that could not be measured is written as `None`, which the store REMOVES — so a value
    an earlier analysis left on the node cannot outlive the measurement that replaced it. The root
    is the shallowest package, ties broken by name, so the same tree always picks the same node.
    """
    if not l1 or not (class_stats + func_stats):
        return []

    totals = _convention_totals(class_stats, func_stats)
    properties = {**totals, "style_consistency": _determine_consistency(totals["naming_style_score"])}

    pkg_fqns = _collect_package_fqns(l1)
    if not pkg_fqns:
        if "package_name" not in l1.metadata:
            return []
        fqn = f"{context.project_id}::ts_package/{l1.metadata['package_name']}"
        return [NodeData(fqn=fqn, label="TSPackage", properties=properties)]

    root_dotted = min(pkg_fqns, key=lambda dotted: (dotted.count("."), dotted))
    root_fqn = pkg_fqns[root_dotted]
    return [NodeData(fqn=root_fqn, label=_label_l1_wrote(l1, root_fqn), properties=properties)]
