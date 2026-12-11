"""Shared tree-sitter utilities for L3 metrics plugins (PHP + TypeScript)."""

from __future__ import annotations

import re

import tree_sitter_language_pack as ts_pack
from tree_sitter import Node, Parser, Tree

# ---------------------------------------------------------------------------
# Parser caching
# ---------------------------------------------------------------------------

_parsers: dict[str, Parser] = {}


def get_parser(language: str) -> Parser:
    """Get or create a cached parser for *language*."""
    if language not in _parsers:
        # ``ts_pack.get_language`` is typed against a Literal union; we
        # accept any plugin-registered language string here.
        _parsers[language] = Parser(
            ts_pack.get_language(language),  # pyright: ignore[reportArgumentType]
        )
    return _parsers[language]


def parse_source(source: bytes, language: str) -> Tree:
    """Parse *source* bytes and return the tree-sitter AST."""
    return get_parser(language).parse(source)


# ---------------------------------------------------------------------------
# Node helpers
# ---------------------------------------------------------------------------


def find_child(node: Node, type_name: str) -> Node | None:
    """Return the first child of *node* whose type equals *type_name*."""
    for c in node.children:
        if c.type == type_name:
            return c
    return None


def find_children(node: Node, *type_names: str) -> list[Node]:
    """Return all children whose type is in *type_names*."""
    types = set(type_names)
    return [c for c in node.children if c.type in types]


def has_child(node: Node, type_name: str) -> bool:
    """Check whether *node* has at least one child of *type_name*."""
    return any(c.type == type_name for c in node.children)


def node_text(node: Node) -> str:
    """Decode text of a tree-sitter node."""
    return node.text.decode("utf-8", errors="replace") if node.text else ""


_COMMENT_PREFIXES = ("//", "#", "/*", "*", "*/")


def _is_code_line(line: str) -> bool:
    stripped = line.strip()
    return bool(stripped) and not stripped.startswith(_COMMENT_PREFIXES)


def effective_loc(node: Node) -> int:
    """Count non-blank, non-comment-only lines in a tree-sitter node.

    More meaningful than line-span LOC: blank lines and comment-only lines
    don't contribute to code complexity. A declaration's length is
    ``declaration_loc``, which also leaves out the annotations above it.
    """
    return sum(1 for line in node_text(node).splitlines() if _is_code_line(line))


#: Node types that ANNOTATE a declaration rather than declare anything: Java and Kotlin
#: annotations, C# and PHP attribute lists, TypeScript and JavaScript decorators, C and C++
#: attributes. `tests/unit/test_plugins/test_a_declaration_length_does_not_count_its_annotations.py`
#: runs every language's real L3 over a declaration with and without its annotations, so a
#: grammar whose annotation node is missing here fails there instead of being counted unseen.
#: Rust needs no entry: its `#[…]` is a SIBLING of the item it annotates, never inside the item's
#: node, so `l3_metrics/rust.py` takes it into `start_line` and `loc` never reaches it.
ANNOTATION_NODE_TYPES: frozenset[str] = frozenset({
    "marker_annotation", "annotation", "attribute_list", "decorator",
    "attribute_declaration", "attribute_specifier",
})


def declaration_loc(node: Node) -> int:
    """``effective_loc`` of a declaration, counted from its first line that is not an annotation.

    What it leaves out: the LEADING annotations — every line above the declaration's first token
    that belongs to neither an annotation nor a comment (`@Override`, `@Operation(…)`,
    `[HttpGet]`, `#[Route(…)]`, a decorator, `[[nodiscard]]`, `__attribute__((…))`). They are
    metadata about the declaration, not its signature or body: a JAX-RS method under a
    four-line annotation stack is not four lines longer, and `long_method` read it as if it were
    wherever the grammar nests annotations inside the declaration node.
    What it still counts: an annotation after that first token — a parameter annotation on its own
    line is part of the signature — and a member's annotations inside a class body, which are the
    class's body. `start_line` is not moved: it keeps the first annotation (ADR-152), because L6
    looks for the doc comment above it.
    """
    first_row = _first_declaring_row(node)
    if first_row is None:
        return effective_loc(node)
    lines = node_text(node).splitlines()[first_row - node.start_point[0]:]
    return sum(1 for line in lines if _is_code_line(line))


def _first_declaring_row(node: Node) -> int | None:
    """Row of the first token of *node* inside neither an annotation nor a comment."""
    stack = [node]
    while stack:
        current = stack.pop()
        if current.type in ANNOTATION_NODE_TYPES or "comment" in current.type:
            continue
        if current.child_count == 0:
            return current.start_point[0]
        stack.extend(reversed(current.children))
    return None


# ---------------------------------------------------------------------------
# Cyclomatic complexity — count decision points in AST subtree
# ---------------------------------------------------------------------------

_PHP_CC_TYPES: frozenset[str] = frozenset({
    "if_statement", "else_if_clause", "while_statement",
    "for_statement", "foreach_statement", "catch_clause",
})

_TS_CC_TYPES: frozenset[str] = frozenset({
    "if_statement", "while_statement", "for_statement",
    "for_in_statement", "catch_clause",
})

_CSHARP_CC_TYPES: frozenset[str] = frozenset({
    "if_statement", "while_statement", "for_statement",
    "foreach_statement", "do_statement", "catch_clause",
})

_CPP_CC_TYPES: frozenset[str] = frozenset({
    "if_statement", "while_statement", "for_statement",
    "for_range_loop", "do_statement", "catch_clause",
})

_C_CC_TYPES: frozenset[str] = frozenset({
    "if_statement", "while_statement", "for_statement", "do_statement",
})

_JAVA_CC_TYPES: frozenset[str] = frozenset({
    "if_statement", "while_statement", "for_statement",
    "enhanced_for_statement", "do_statement", "catch_clause",
})

# Kotlin ``if``/``when`` are expressions; ``do``-``while`` is ``do_while_statement``
# and a catch is ``catch_block``.
_KOTLIN_CC_TYPES: frozenset[str] = frozenset({
    "if_expression", "while_statement", "for_statement",
    "do_while_statement", "catch_block",
})

# Rust: ``if``/``while``/``for`` are expressions (``if let`` and ``while let`` included); a bare
# ``loop`` has no condition and is not a decision point; ``match`` arms are cases.
_RUST_CC_TYPES: frozenset[str] = frozenset({
    "if_expression", "while_expression", "for_expression",
})

# Per-language decision-point node sets; TypeScript is the default.
_CC_TYPES_BY_LANG: dict[str, frozenset[str]] = {
    "php": _PHP_CC_TYPES,
    "typescript": _TS_CC_TYPES,
    "tsx": _TS_CC_TYPES,
    "javascript": _TS_CC_TYPES,
    "csharp": _CSHARP_CC_TYPES,
    "cpp": _CPP_CC_TYPES,
    "c": _C_CC_TYPES,
    "java": _JAVA_CC_TYPES,
    "kotlin": _KOTLIN_CC_TYPES,
    "rust": _RUST_CC_TYPES,
}

_BOOLEAN_OPS: frozenset[str] = frozenset({"&&", "||"})
_TERNARY_TYPES: frozenset[str] = frozenset({
    "conditional_expression", "ternary_expression",
})
# ``switch_section`` (C#) and ``case_statement`` (C/C++/PHP) each represent a
# distinct switch branch — one decision point apiece. ``switch_label`` (Java),
# ``when_entry`` (Kotlin) and ``match_arm`` (Rust) play the same role for their languages.
_CASE_TYPES: frozenset[str] = frozenset({
    "case_statement", "switch_case", "switch_section",
    "switch_label", "when_entry", "match_arm",
})


def compute_cyclomatic(body_node: Node | None, lang: str) -> int:
    """Cyclomatic complexity = 1 + decision-point count in *body_node*."""
    if body_node is None:
        return 1
    cc_types = _CC_TYPES_BY_LANG.get(lang, _TS_CC_TYPES)
    return 1 + _count_cc(body_node, cc_types)


def _count_cc(node: Node, cc_types: frozenset[str]) -> int:
    count = 0
    if node.type in cc_types or node.type in _CASE_TYPES or node.type in _TERNARY_TYPES:
        count += 1
    elif node.type == "binary_expression":
        for c in node.children:
            if node_text(c) in _BOOLEAN_OPS:
                count += 1
    for c in node.children:
        count += _count_cc(c, cc_types)
    return count


# ---------------------------------------------------------------------------
# Cognitive complexity — regex-based line scanning on body text
#
# Operates on the source text of the body node extracted by tree-sitter.
# Tree-sitter guarantees accurate body boundaries, so the regex approach
# produces correct results (unlike regex on manually brace-matched bodies).
# ---------------------------------------------------------------------------

_COGN_IF_RE = re.compile(r"\b(if|elseif|else\s+if)\b")
_COGN_ELSE_RE = re.compile(r"\b(else)\b")
_COGN_LOOP_RE = re.compile(r"\b(for|foreach|while|do|catch|switch)\b")
# Rust's loops and its switch: `loop` and `match` are keywords there, and nowhere else may they be
# read as such — `loop` and `match` are ordinary identifiers in the other languages.
_COGN_LOOP_RE_BY_LANG: dict[str, re.Pattern[str]] = {
    "rust": re.compile(r"\b(for|while|loop|match)\b"),
}
_COGN_BOOL_RE = re.compile(r"&&|\|\|")


def compute_cognitive(body_node: Node | None, lang: str = "") -> int:
    """Simplified cognitive complexity from body-node text."""
    if body_node is None:
        return 0
    loop_re = _COGN_LOOP_RE_BY_LANG.get(lang, _COGN_LOOP_RE)
    body = node_text(body_node)
    total = 0
    nesting = 0
    for line in body.split("\n"):
        stripped = line.strip()
        opens = stripped.count("{") - stripped.count("}")
        if _COGN_IF_RE.search(stripped):
            total += 1 + nesting
        elif _COGN_ELSE_RE.search(stripped):
            total += 1
        elif loop_re.search(stripped):
            total += 1 + nesting
        total += len(_COGN_BOOL_RE.findall(stripped))
        nesting += opens
        if nesting < 0:
            nesting = 0
    return total


# ---------------------------------------------------------------------------
# Parameter counting
# ---------------------------------------------------------------------------

_PARAM_NODE_TYPES: frozenset[str] = frozenset({
    # PHP
    "simple_parameter", "property_promotion_parameter", "variadic_parameter",
    # TypeScript / JavaScript
    "required_parameter", "optional_parameter",
    # C# (and Rust, whose `self_parameter` is not counted, as no language counts `this`)
    "parameter",
    # C / C++
    "parameter_declaration", "optional_parameter_declaration",
    "variadic_parameter_declaration",
    # Java
    "formal_parameter", "spread_parameter",
    # Kotlin (``parameter`` shared with C# above; primary-constructor properties)
    "class_parameter",
})


def count_parameters(formal_params: Node | None) -> int:
    """Count parameters inside a ``formal_parameters`` node."""
    if formal_params is None:
        return 0
    return sum(1 for c in formal_params.children if c.type in _PARAM_NODE_TYPES)
