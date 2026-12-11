"""Shared L3 metrics for the C family (C and C++).

The C and C++ tree-sitter grammars are near-identical (C++ is a superset),
so both languages reuse this module.  Records (``struct``/``union``/``enum``
and C++ ``class``) become ``Class`` nodes, ``function_definition`` and
in-class method declarations become ``Function`` nodes.

Entity scope differs by language:
  * C++  — enclosing ``namespace`` chain (empty at global scope), and the enclosing class for a nested
    class and a method.
  * C    — the file's dotted path (C has no namespaces; ``base_scope`` carries it).

A record is a class where it is DEFINED: a forward declaration (`class Cart;`, `typedef struct list
list_t;`) names a record defined elsewhere, and writing a node for it put a second, empty node under the
definition's name — the graph keeps whichever of the two is written last.

A C++ name written qualified — `void Cart::add(int x) { ... }`, `struct Widget::Impl { ... };` — belongs
to a class or a namespace only C++'s name lookup can tell apart, so this module does not name it: it
records it in `qualified_definitions` / `qualified_records`, and the C++ plugin names it with the
project's declarations (`add_definition`, `add_record`).

Attribute macros make tree-sitter misread a declaration, and `parse_cfamily` erases them — spaces for
every character but a line break, so lines and columns stay where they were — and reads the file again.
Such a macro is a visibility, packing, deprecation or thread-safety attribute the preprocessor expands to
nothing that names anything. It recognises the misreading, not the macro's name:

- in a record head, `class LEVELDB_EXPORT Status { ... };` read as a FUNCTION `Status` returning
  `class LEVELDB_EXPORT`: a function definition whose declarator declares no function, or a declaration
  whose record head is followed by a stray name. A record nested in a class with a macro in its head and
  an empty body stays unread: `class API Inner {};` is the same syntax as a member `struct timespec now_{};`;
- after a declarator, `port::CondVar cv GUARDED_BY(mu);` / `void Foo() EXCLUSIVE_LOCKS_REQUIRED(mu);`
  read as a function named after the macro, the real declarator left in an error node: erased when the
  error node holds a function's declarator, or for a member when the macro's arguments are bare names
  and one of them is a member of the same class (`mu`). Anything else of that shape is a macro BEFORE
  a function's name — `int JSON_API format(char* out, int n)`, `void WINAPI Close(HANDLE);` — where
  the declarator is the function's own, and stays as it is (found 2026-09-24 on jsoncpp: a first cut
  erased the function and the rest of the file went with it). At namespace scope `Status s GUARDED_BY(mu);`
  stays unread;
- after a function's declarator in its definition, `void Add(int n) LOCKS_EXCLUDED(mu) { ... }` read as a
  declaration of `Add` with no `;` and a definition of a function `LOCKS_EXCLUDED`: a definition with
  no type right after a function declaration nothing closed;
- before a declaration's type, `LEVELDB_EXPORT const FilterPolicy* NewBloomFilterPolicy(int);` read as a
  pointer to a member `FilterPolicy::*`: a qualified name with no `::` in its text. Where the leading
  macro leaves the declarator whole (`LEVELDB_EXPORT Status DestroyDB(...)`) the function is read
  right and the macro stays, taken for its return type, which nothing reads;
- before a declaration, an attribute with a message — `JSONCPP_DEPRECATED("Use x instead.")`,
  `ABSL_DEPRECATED("...")`: a name called with nothing but string literals, in an error node or as an
  expression statement where only declarations stand.

What no rule recognises can still break a file's braces — found 2026-09-24 on jsoncpp:
`JSONCPP_DEPRECATED("...")` before a member closed `namespace Json` at the class's `};`, and the rest of
the file was read at the global scope. `unsound_from` is where that happens: the first brace tree-sitter
inserted as missing, or the first error node a brace belongs to. What is declared after it keeps its node
under the name the parse gives, and the C++ call resolver takes no name, type or call from it.

A C++ definition with no return type and a plain name — `TEST_F(CartTest, Adds) { ... }` — is written
by a macro: C++ has no such function (a constructor is qualified or inside its class). It is named by
the invocation, `TEST_F(CartTest,Adds)`, so each such body is a function of its own (found 2026-09-24:
every gtest body of a namespace was one node `TEST_F`), and it is marked `macro`: what the body's names
mean depends on what the macro wraps it in.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from ai_council_plugins.context import EdgeData, NodeData

from ._common import avg_complexity, is_get_set_accessor
from ._identity import overload_base, overload_names
from ._treesitter_base import (
    compute_cognitive,
    compute_cyclomatic,
    count_parameters,
    declaration_loc,
    effective_loc,
    find_child,
    find_children,
    node_text,
    parse_source,
)

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence

    from tree_sitter import Node

# Record-like specifiers -> (is_struct, is_enum, is_union)
_RECORD_KINDS: dict[str, tuple[bool, bool, bool]] = {
    "class_specifier":  (False, False, False),
    "struct_specifier": (True,  False, False),
    "union_specifier":  (False, False, True),
    "enum_specifier":   (False, True,  False),
}

_NAME_LEAVES = ("identifier", "field_identifier", "type_identifier",
                "destructor_name", "operator_name")

# Container nodes to descend into when looking for records / functions.
# Preprocessor wrappers matter: an ``#ifndef`` include guard nests the whole
# file under ``preproc_ifdef`` (and a valueless ``#define`` guard absorbs the
# following declarations into ``preproc_def`` in tree-sitter-c/cpp). So does
# ``template_declaration``: it wraps a template function or class, and without
# it every C++ template — free function, class and member — was absent from
# the graph (found 2026-09-23).
_RECURSE_TYPES = frozenset({
    "declaration_list", "translation_unit", "linkage_specification",
    "preproc_ifdef", "preproc_if", "preproc_else", "preproc_elif", "preproc_def",
    "template_declaration",
})

_PARAMETERS = frozenset({"parameter_declaration", "optional_parameter_declaration", "variadic_parameter_declaration"})
_NAMESPACE_QUALIFIERS = re.compile(r"(?:::)?\b(?:\w+::)+")
_ARRAY_EXTENT = re.compile(r"\[[^\]]*\]")
_TOP_LEVEL_CV = re.compile(r"(?:const|volatile)+$")


@dataclass(frozen=True, slots=True)
class Record:
    """A class node's syntax: where its members are read from."""

    node: Node
    dotted: str
    namespace: str
    """The innermost namespace around it — for a nested class, its enclosing class's."""
    enclosing: str | None
    """The dotted name of the class it is nested in."""


@dataclass(frozen=True, slots=True)
class Definition:
    """A function definition that became a node: where its calls are read from."""

    node: Node
    dotted: str
    namespace: str
    owner: str | None
    """The dotted name of the class it is a method of."""
    data: NodeData
    macro: bool = False
    """A macro writes the definition (`TEST_F(Fixture, Name) { ... }`): its context is the macro's."""


class CFamilyAnalysis:
    """One file's nodes and edges, and the syntax the call resolver reads next to them."""

    __slots__ = (
        "root", "lang", "layer", "project_id", "file_fqn", "file_path", "nodes", "edges", "class_fqns",
        "records", "definitions", "qualified_definitions", "qualified_records", "unsound_from",
        "local_names", "free_dotted",
    )

    def __init__(self, root: Node, *, lang: str, layer: str, project_id: str, file_fqn: str, file_path: str) -> None:
        self.root = root
        self.lang = lang
        self.layer = layer
        self.project_id = project_id
        self.file_fqn = file_fqn
        self.file_path = file_path
        self.nodes: list[NodeData] = []
        self.edges: list[EdgeData] = []
        self.class_fqns: dict[str, str] = {}
        self.records: list[Record] = []
        self.definitions: list[Definition] = []
        self.qualified_definitions: list[tuple[Node, str]] = []
        """C++ function definitions named `Owner::name`, with the namespace they are written in."""
        self.qualified_records: list[tuple[Node, str]] = []
        """C++ records named `Owner::Name`, with the namespace they are written in."""
        self.unsound_from = brace_break(root)
        """The byte where the file's braces stop being read as written, or None (see the module)."""
        self.local_names: dict[int, str] = {}
        """A class member's name in its class, keyed by its node's id — `name@hash` for one of several
        overloads (C++). The resolver names what the builder named by reading it."""
        self.free_dotted: dict[int, str] = {}
        """A C++ function defined at namespace scope without a qualifier, keyed by its node's id -> its
        dotted name: `ns.name@hash` for one of several overloads the file defines."""

    def class_fqn(self, dotted: str) -> str:
        return f"{self.project_id}::{self.layer}_class/{dotted}"

    def function_fqn(self, dotted: str) -> str:
        return f"{self.project_id}::{self.layer}_function/{dotted}"

    def add_record(self, decl: Node, dotted: str, namespace: str, enclosing: str | None) -> None:
        """A Class node for a record with a body, its members, and — in C++ — its nested records."""
        is_struct, is_enum, is_union = _RECORD_KINDS[decl.type]
        name = dotted.rsplit(".", 1)[-1]
        cls_fqn = self.class_fqn(dotted)
        self.class_fqns[name] = cls_fqn
        self.records.append(Record(decl, dotted, namespace, enclosing))

        body = decl.child_by_field_name("body")
        methods = self._members(body, dotted, cls_fqn, namespace) if body is not None else []
        is_class_keyword = decl.type == "class_specifier"
        self.nodes.append(NodeData(
            fqn=cls_fqn, label="Class",
            properties={
                "name": name, "language": self.lang,
                "is_abstract": _is_abstract(methods),
                "is_interface": False, "is_trait": False,
                "is_enum": is_enum, "is_struct": is_struct, "is_union": is_union,
                "methods_count": len(methods),
                "complexity_avg": avg_complexity(methods),
                "loc": declaration_loc(decl),
                "start_line": _declared_start(decl),
                "end_line": decl.end_point[0] + 1,
                "file_path": self.file_path,
                "decorators": json.dumps([]),
                "base_names": json.dumps(_base_names(decl)),
                "public_attributes_count": _count_public_fields(body, default_public=not is_class_keyword),
            },
        ))
        self._defines(cls_fqn)

    def add_definition(
        self, fn: Node, dotted: str, namespace: str, owner: str | None, *, defines: bool, macro: str | None = None,
    ) -> NodeData:
        """A Function node for a function definition — a method of `owner` when it has one. A file DEFINES
        a function written at its namespace scope, a method defined outside its class included; a method
        defined in its class body is reached through the class. `macro` is the invocation that writes it."""
        name = macro or overload_base(dotted).rsplit(".", 1)[-1]
        func_fqn = self.function_fqn(dotted)
        data = _build_function_node(fn, name, func_fqn, self.lang, self.file_path, is_method=owner is not None)
        self.nodes.append(data)
        self.definitions.append(Definition(fn, dotted, namespace, owner, data, macro=macro is not None))
        if owner is not None:
            self.edges.append(EdgeData(self.class_fqn(owner), func_fqn, "HAS_METHOD"))
        if defines:
            self._defines(func_fqn)
        return data

    def _defines(self, fqn: str) -> None:
        self.edges.append(EdgeData(self.file_fqn, fqn, "DEFINES"))
        physical = f"{self.project_id}::file/{self.file_path}"
        if physical != self.file_fqn:
            self.edges.append(EdgeData(physical, fqn, "DEFINES"))

    def _members(self, body: Node, cls_dotted: str, cls_fqn: str, namespace: str) -> list[NodeData]:
        """The class body's methods — definitions, declarations, member templates — in source order; in
        C++ an overload is a method of its own, `name@hash` of its parameter types (`cpp_parameter_types`).
        A nested record (C++) becomes its own class."""
        found: list[tuple[Node, Node, str, str]] = []
        """(member, its function declarator, its name, what it is: `definition` | `declaration` — both
        nodes — or `special`: a constructor, destructor or conversion declared here, which is no node but
        names its definition outside the class)."""
        for child in body.children:
            members = child.named_children if child.type == "template_declaration" else [child]
            for member in members:
                if member.type == "function_definition":
                    declarator = _find_func_declarator(member)
                    name = _name_from_declarator(declarator) if declarator is not None else ""
                    if declarator is not None and name:
                        found.append((member, declarator, name, "definition"))
                elif member.type in ("field_declaration", "declaration"):
                    template = member is not child
                    declarator = _method_declarator(member, template=template)
                    special = (
                        _declared_function(member) if declarator is None and member.type == "declaration" else None
                    )
                    if declarator is not None:
                        found.append((member, declarator, _name_from_declarator(declarator), "declaration"))
                    elif special is not None and _name_from_declarator(special):
                        found.append((member, special, _name_from_declarator(special), "special"))
                    elif self.lang == "cpp":
                        self._nested_record(member.child_by_field_name("type"), cls_dotted, namespace)
                elif self.lang == "cpp":
                    self._nested_record(member, cls_dotted, namespace)
        locals_ = (
            overload_names([(name, cpp_parameter_types(declarator)) for _, declarator, name, _ in found])
            if self.lang == "cpp" else [name for _, _, name, _ in found]
        )
        methods: list[NodeData] = []
        for (member, declarator, name, kind), local in zip(found, locals_, strict=True):
            self.local_names[member.id] = local
            if kind == "definition":
                methods.append(
                    self.add_definition(member, f"{cls_dotted}.{local}", namespace, cls_dotted, defines=False),
                )
            elif kind == "declaration":
                func_fqn = self.function_fqn(f"{cls_dotted}.{local}")
                node = _build_decl_method_node(member, declarator, name, func_fqn, self.lang, self.file_path)
                self.nodes.append(node)
                self.edges.append(EdgeData(cls_fqn, func_fqn, "HAS_METHOD"))
                methods.append(node)
        return methods

    def _nested_record(self, decl: Node | None, cls_dotted: str, namespace: str) -> None:
        if decl is None or decl.type not in _RECORD_KINDS or decl.child_by_field_name("body") is None:
            return
        name = _record_name(decl)
        if name:
            self.add_record(decl, f"{cls_dotted}.{name}", namespace, cls_dotted)


def analyze_cfamily_file(
    source: bytes,
    *,
    lang: str,
    layer: str,
    project_id: str,
    file_fqn: str,
    file_path_str: str,
    base_scope: str,
) -> CFamilyAnalysis:
    """Parse one C/C++ file and return its analysis."""
    root = parse_cfamily(source, lang)
    analysis = CFamilyAnalysis(
        root, lang=lang, layer=layer, project_id=project_id, file_fqn=file_fqn, file_path=file_path_str,
    )
    declarations = list(_scoped_declarations(root, base_scope))
    if lang == "cpp":
        analysis.free_dotted = _free_function_names(declarations)
    for child, scope in declarations:
        _process_declaration(child, scope, analysis)

    analysis.nodes.append(NodeData(
        fqn=f"{project_id}::file/{file_path_str}", label="File",
        properties={"effective_loc": effective_loc(root), "path": file_path_str},
    ))
    return analysis


def parse_cfamily(source: bytes, lang: str) -> Node:
    """The syntax tree of a C or C++ file, with the attribute macros tree-sitter misreads erased (see the
    module)."""
    for _ in range(4):
        root = parse_source(source, lang).root_node
        spans = _misread_macros(root)
        if not spans:
            return root
        erased = bytearray(source)
        for start, end in spans:
            erased[start:end] = bytes(byte if byte in b"\r\n" else 0x20 for byte in source[start:end])
        source = bytes(erased)
    return parse_source(source, lang).root_node


def brace_break(root: Node) -> int | None:
    """The first byte from which the file's braces may not be read as written: a brace tree-sitter
    inserted as missing, or an error node that a brace belongs to directly — or, in a file with such a
    break, an earlier conditional (`#ifdef`) whose branches do not balance their braces. Both branches are
    read, and the extra `}` closes a scope silently: found 2026-09-24, a namespace closed inside a class
    and nothing looked wrong until the stray brace at the end of the file."""
    first: int | None = None
    stack = [root]
    while stack:
        node = stack.pop()
        broken = (node.is_missing and node.type in ("{", "}")) or (
            node.type == "ERROR" and any(child.type in ("{", "}") for child in node.children)
        )
        if broken:
            first = node.start_byte if first is None else min(first, node.start_byte)
        else:
            stack.extend(node.children)
    if first is None:
        return None
    conditional = _unbalanced_conditional(root.text or b"", first)
    return first if conditional is None else conditional


def _unbalanced_conditional(source: bytes, until: int) -> int | None:
    """The start of the first outermost `#if`...`#endif` group before `until` whose lines, all branches
    together, do not balance their braces. Read as text: inside a function body tree-sitter keeps no
    node for a conditional it could not fit. A brace in a comment or a string counts — this is asked
    only of a file already known to break."""
    offset = 0
    depth = 0
    start = 0
    balance = 0
    for line in source.splitlines(keepends=True):
        if offset >= until:
            return None
        word = line.lstrip()[1:].lstrip().split(b"(")[0].split() if line.lstrip().startswith(b"#") else []
        directive = word[0] if word else b""
        if directive in (b"if", b"ifdef", b"ifndef"):
            if depth == 0:
                start, balance = offset, 0
            depth += 1
        elif directive == b"endif" and depth:
            depth -= 1
            if depth == 0 and balance != 0:
                return start
        elif depth and not directive:
            balance += line.count(b"{") - line.count(b"}")
        offset += len(line)
    return None


def _misread_macros(root: Node) -> list[tuple[int, int]]:
    """The byte spans of the attribute macros tree-sitter misread: `LEVELDB_EXPORT` in
    `class LEVELDB_EXPORT Status { ... }`, `GUARDED_BY(mu)` in `CondVar cv GUARDED_BY(mu);`."""
    spans: list[tuple[int, int]] = []
    stack = [root]
    while stack:
        node = stack.pop()
        attribute = _attribute_with_message(node)
        if attribute is not None:
            spans.append(attribute)
            if node.type != "ERROR":
                continue
        if node.type in ("function_definition", "declaration", "field_declaration"):
            record = node.child_by_field_name("type")
            name = record.child_by_field_name("name") if record is not None and record.type in _RECORD_KINDS else None
            if (
                record is not None and name is not None and name.type == "type_identifier"
                and record.child_by_field_name("body") is None and _misread_head(node, record)
            ):
                spans.append((name.start_byte, name.end_byte))
                continue
            annotation = _trailing_annotation(node) or _split_annotation(node) or _leading_macro(node)
            if annotation is not None:
                spans.append((annotation.start_byte, annotation.end_byte))
                continue
        stack.extend(node.children)
    return spans


_DECLARATOR_LEAVES = frozenset({
    "identifier", "field_identifier", "pointer_declarator", "reference_declarator", "array_declarator",
})


def _trailing_annotation(node: Node) -> Node | None:
    """`GUARDED_BY(mu)` in `CondVar cv GUARDED_BY(mu);`: the declarator tree-sitter read when a macro
    follows the real one, which it left in an error node before it — at the declaration's level or inside
    a pointer's (`MemTable* imm_ GUARDED_BY(mu);`)."""
    level = node
    declarator = node.child_by_field_name("declarator")
    while declarator is not None and declarator.type in ("pointer_declarator", "reference_declarator"):
        level = declarator
        declarator = level.child_by_field_name("declarator")
    error = declarator.prev_named_sibling if declarator is not None else None
    if declarator is None or declarator.type != "function_declarator" or error is None or error.type != "ERROR":
        return None
    if error.parent != level:
        return None
    inner = error.named_children
    if len(inner) != 1:
        return None
    if inner[0].type == "function_declarator":
        return declarator  # `void Foo() EXCLUSIVE_LOCKS_REQUIRED(mu);`
    if node.type != "field_declaration" or inner[0].type not in _DECLARATOR_LEAVES:
        return None
    parameters = declarator.child_by_field_name("parameters")
    arguments = [p for p in parameters.named_children if p.type != "comment"] if parameters is not None else []
    bare = [
        node_text(p.named_children[0]) for p in arguments
        if p.type == "parameter_declaration" and p.child_by_field_name("declarator") is None
        and len(p.named_children) == 1 and p.named_children[0].type in ("type_identifier", "identifier")
    ]
    if not arguments or len(bare) != len(arguments) or not set(bare) & _member_names(node.parent):
        return None
    return declarator  # `port::CondVar cv GUARDED_BY(mu);` where `mu` is a member


def _misread_head(node: Node, record: Node) -> bool:
    """A function definition whose declarator declares no function (`class M Status { ... }` read as a
    function `Status`), or a declaration whose record head is followed by a stray name
    (`class M Final final { ... }`)."""
    if node.type == "function_definition":
        declarator = node.child_by_field_name("declarator")
        return declarator is None or _find_func_declarator(declarator) is None
    following = record.next_named_sibling
    return (
        following is not None and following.type == "ERROR"
        and [child.type for child in following.named_children] == ["identifier"]
    )


_STRINGS = frozenset({"string_literal", "concatenated_string", "raw_string_literal"})
_DECLARATION_LEVELS = frozenset({"translation_unit", "declaration_list", "field_declaration_list"})


def _attribute_with_message(node: Node) -> tuple[int, int] | None:
    """`JSONCPP_DEPRECATED("...")` before a declaration: in an error node, a name followed by a parenthesised
    list of string literals; where only declarations stand, an expression statement calling a name with
    nothing but string literals and no `;` of its own."""
    if node.type == "ERROR":
        children = node.children
        for index, child in enumerate(children[:-2]):
            if child.type not in ("identifier", "type_identifier") or children[index + 1].type != "(":
                continue
            for close in children[index + 2:]:
                if close.type == ")":
                    return child.start_byte, close.end_byte
                if close.type not in _STRINGS and close.type != ",":
                    break
        return None
    parent = node.parent
    if node.type != "expression_statement" or parent is None or (
        parent.type not in _DECLARATION_LEVELS and parent.type not in _RECURSE_TYPES
    ):
        return None
    call = node.named_children[0] if node.named_children else None
    semicolon = node.children[-1] if node.children else None
    if call is None or call.type != "call_expression" or semicolon is None or not semicolon.is_missing:
        return None
    function = call.child_by_field_name("function")
    arguments = call.child_by_field_name("arguments")
    literal = arguments is not None and bool(arguments.named_children) and all(
        argument.type in _STRINGS for argument in arguments.named_children
    )
    if function is None or function.type != "identifier" or not literal:
        return None
    return call.start_byte, call.end_byte


def _enclosing_record_name(node: Node) -> str:
    """The name of the class a member is written in, "" outside one — read from a class head tree-sitter
    left in an error node (`class Limiter {` it could not close) as well."""
    current = node.parent
    while current is not None:
        if current.type in _RECORD_KINDS:
            name = current.child_by_field_name("name")
            return node_text(name) if name is not None else ""
        if current.type == "ERROR":
            head = ""
            children = current.children
            for keyword, name in zip(children, children[1:], strict=False):
                if name.start_byte >= node.start_byte:
                    break
                if keyword.type in ("class", "struct", "union") and name.type == "type_identifier":
                    head = node_text(name)
            if head:
                return head
        if current.type in ("translation_unit", "namespace_definition", "function_definition"):
            return ""
        current = current.parent
    return ""


def _member_names(body: Node | None) -> set[str]:
    """The data members a class body declares."""
    names: set[str] = set()
    for member in body.named_children if body is not None and body.type == "field_declaration_list" else ():
        if member.type == "field_declaration" and _declared_function(member) is None:
            for declarator in member.children_by_field_name("declarator"):
                name = _declarator_name(declarator)
                if name is not None:
                    names.add(name)
    return names


def _split_annotation(node: Node) -> Node | None:
    """`LOCKS_EXCLUDED(mu)` in `void Add(int n) LOCKS_EXCLUDED(mu) { ... }`, which tree-sitter reads as a
    declaration of `Add` that no `;` closes, then a definition of a function `LOCKS_EXCLUDED` with no type."""
    if node.type != "function_definition" or node.child_by_field_name("type") is not None:
        return None
    declarator = node.child_by_field_name("declarator")
    name = declarator.child_by_field_name("declarator") if declarator is not None else None
    if declarator is None or declarator.type != "function_declarator" or name is None or name.type != "identifier":
        return None
    previous = node.prev_named_sibling
    if previous is None or previous.type not in ("declaration", "field_declaration"):
        return None
    last = previous.children[-1] if previous.children else None
    closed = last is not None and last.type == ";" and not last.is_missing  # recovery inserts a missing `;`
    declared = _declared_function(previous)
    if closed or declared is None:
        return None
    # A constructor has no type either: after a sibling tree-sitter could not close,
    # `Limiter(Token) {}` is the class's own, not a macro.
    if node_text(name) in (_enclosing_record_name(node), _name_from_declarator(declared)):
        return None
    return declarator


def _leading_macro(node: Node) -> Node | None:
    """`LEVELDB_EXPORT` in `LEVELDB_EXPORT const FilterPolicy* NewBloomFilterPolicy(int);`, which tree-sitter
    reads as the type of a pointer to a member `FilterPolicy::*` — a qualified name with no `::`."""
    type_node = node.child_by_field_name("type")
    declarator = node.child_by_field_name("declarator")
    if type_node is None or type_node.type != "type_identifier" or declarator is None:
        return None
    stack = [declarator]
    while stack:
        current = stack.pop()
        if current.type == "qualified_identifier" and b"::" not in (current.text or b""):
            return type_node
        stack.extend(current.named_children)
    return None


def namespace_name(definition: Node) -> str:
    """The dotted name a `namespace_definition` opens: `namespace a::b` is `a.b`; an anonymous one is ""."""
    name = definition.child_by_field_name("name")
    if name is None:
        return ""
    if name.type == "nested_namespace_specifier":
        return ".".join(node_text(part) for part in name.named_children if part.type == "namespace_identifier")
    return node_text(name)


def _join(scope: str, name: str) -> str:
    return f"{scope}.{name}" if scope and name else (name or scope)


def _scoped_declarations(node: Node, scope: str) -> Iterator[tuple[Node, str]]:
    """Each declaration at namespace scope, with the namespace it is written in: namespace bodies are
    opened, and preprocessor, linkage and template wrappers looked through (`_RECURSE_TYPES`)."""
    for child in node.children:
        if child.type == "namespace_definition":
            body = child.child_by_field_name("body")
            if body is not None:
                yield from _scoped_declarations(body, _join(scope, namespace_name(child)))
        elif child.type in _RECURSE_TYPES:
            yield from _scoped_declarations(child, scope)
        else:
            yield child, scope


def _process_declaration(child: Node, scope: str, analysis: CFamilyAnalysis) -> None:
    if child.type in _RECORD_KINDS:
        _process_record(child, scope, analysis)
    elif child.type == "declaration":
        # `struct point { int x; } origin;` — a record defined in the declaration of a variable
        record = child.child_by_field_name("type")
        if record is not None and record.type in _RECORD_KINDS:
            _process_record(record, scope, analysis)
    elif child.type == "type_definition":
        _process_typedef(child, scope, analysis)
    elif child.type == "function_definition":
        _process_free_function(child, scope, analysis)


def _free_function_names(declarations: Sequence[tuple[Node, str]]) -> dict[int, str]:
    """The dotted name of each function a C++ file defines at namespace scope without a qualifier, keyed
    by its node's id: a name the file defines more than once in one namespace is an overload set, and
    each member is `ns.name@hash` of its parameter types. Read per file, because a file analysed alone
    by the edit hook must name its functions as the whole project does (`_identity`)."""
    defined: list[tuple[Node, str, Node]] = []
    for fn, scope in declarations:
        if fn.type != "function_definition" or macro_invocation(fn) is not None:
            continue
        declarator = _find_func_declarator(fn)
        target = declarator.child_by_field_name("declarator") if declarator is not None else None
        name = _name_from_declarator(declarator) if declarator is not None else ""
        if declarator is not None and name and (target is None or target.type != "qualified_identifier"):
            defined.append((fn, _join(scope, name), declarator))
    names = overload_names([(dotted, cpp_parameter_types(declarator)) for _, dotted, declarator in defined])
    return {fn.id: name for (fn, _, _), name in zip(defined, names, strict=True)}


# ---------------------------------------------------------------------------
# Records (struct / union / enum / C++ class)
# ---------------------------------------------------------------------------


def _process_record(decl: Node, scope: str, analysis: CFamilyAnalysis, *, typedef_name: str | None = None) -> None:
    if decl.child_by_field_name("body") is None:
        return  # a forward declaration or an elaborated type: the record is defined elsewhere
    name_node = decl.child_by_field_name("name")
    if name_node is not None and name_node.type == "qualified_identifier" and analysis.lang == "cpp":
        analysis.qualified_records.append((decl, scope))
        return
    name = _record_name(decl) or typedef_name or ""
    if not name:
        return  # an anonymous record without a typedef name, or an explicit specialization `Box<int>`
    analysis.add_record(decl, _join(scope, name), scope, None)


def _record_name(decl: Node) -> str:
    name = decl.child_by_field_name("name")
    return node_text(name) if name is not None and name.type == "type_identifier" else ""


def _process_typedef(decl: Node, scope: str, analysis: CFamilyAnalysis) -> None:
    """Handle ``typedef struct {...} Name;`` — name the inner record."""
    inner = None
    for c in decl.children:
        if c.type in _RECORD_KINDS:
            inner = c
            break
    if inner is None:
        return
    # The typedef alias is the last type_identifier child of the typedef.
    alias_node = None
    for c in decl.children:
        if c.type in ("type_identifier", "primitive_type"):
            alias_node = c
    typedef_name = node_text(alias_node) if alias_node else None
    _process_record(inner, scope, analysis, typedef_name=typedef_name)


# ---------------------------------------------------------------------------
# Functions and methods
# ---------------------------------------------------------------------------


def _process_free_function(fn: Node, scope: str, analysis: CFamilyAnalysis) -> None:
    invocation = macro_invocation(fn) if analysis.lang == "cpp" else None
    if invocation is not None:
        analysis.add_definition(fn, _join(scope, invocation), scope, None, defines=True, macro=invocation)
        return
    decl = _find_func_declarator(fn)
    target = decl.child_by_field_name("declarator") if decl is not None else None
    if target is not None and target.type == "qualified_identifier" and analysis.lang == "cpp":
        analysis.qualified_definitions.append((fn, scope))
        return
    name = _function_name(fn)
    if name:
        analysis.add_definition(fn, analysis.free_dotted.get(fn.id, _join(scope, name)), scope, None, defines=True)


def macro_invocation(fn: Node) -> str | None:
    """`TEST_F(CartTest, Adds) { ... }` at namespace scope -> "TEST_F(CartTest,Adds)"; None for a function.

    A C++ definition without a return type whose name is a plain identifier is no function C++ has — a
    constructor, a destructor and a conversion are qualified or in their class — so a macro writes it.
    (C allows it: an implicit `int` return type.)"""
    if fn.child_by_field_name("type") is not None:
        return None
    declarator = fn.child_by_field_name("declarator")
    name = declarator.child_by_field_name("declarator") if declarator is not None else None
    if declarator is None or declarator.type != "function_declarator" or name is None or name.type != "identifier":
        return None
    parameters = declarator.child_by_field_name("parameters")
    arguments = [p for p in parameters.named_children if p.type != "comment"] if parameters is not None else []
    return f"{node_text(name)}({','.join(''.join(node_text(a).split()) for a in arguments)})"


def _build_function_node(
    fn: Node, name: str, func_fqn: str, lang: str, file_path_str: str,
    *, is_method: bool,
) -> NodeData:
    decl = _find_func_declarator(fn)
    params = find_child(decl, "parameter_list") if decl else None
    body = find_child(fn, "compound_statement")
    if body is not None:
        cyclomatic = compute_cyclomatic(body, lang)
        cognitive = compute_cognitive(body)
    else:
        cyclomatic, cognitive = 1, 0
    loc = declaration_loc(fn)
    return NodeData(
        fqn=func_fqn, label="Function",
        properties={
            "name": name, "language": lang,
            "is_method": is_method, "is_async": False,
            "is_static": _has_storage(fn, "static"),
            "is_private": name.startswith("_"),
            "is_abstract": False, "visibility": "public",
            "params_count": count_parameters(params), "loc": loc,
            "cyclomatic_complexity": cyclomatic,
            "cognitive_complexity": cognitive,
            "signature": f"{name}{node_text(params) if params else '()'}",
            "start_line": _declared_start(fn),
            "end_line": fn.end_point[0] + 1,
            "file_path": file_path_str,
            "is_accessor": is_get_set_accessor(name, cyclomatic, loc),
        },
    )


def _build_decl_method_node(
    field: Node, decl: Node, name: str, func_fqn: str, lang: str, file_path_str: str,
) -> NodeData:
    """A member declared without a body. Its lines are the whole declaration.

    The declarator alone starts at the NAME, after the return type and specifiers
    (`virtual std::string\n  name() const = 0;`), which is not where the declaration begins.
    Only a pure virtual method (`= 0`) is abstract: a method declared here and defined in a source
    file is not, and the definition's node replaces this one (`cpp.py`).
    """
    params = find_child(decl, "parameter_list")
    pure = field.child_by_field_name("default_value")
    return NodeData(
        fqn=func_fqn, label="Function",
        properties={
            "name": name, "language": lang,
            "is_method": True, "is_async": False, "is_static": _has_storage(field, "static"),
            "is_private": name.startswith("_"),
            "is_abstract": pure is not None and node_text(pure).strip() == "0",
            "visibility": "public",
            "params_count": count_parameters(params), "loc": 1,
            "cyclomatic_complexity": 1, "cognitive_complexity": 0,
            "signature": f"{name}{node_text(params) if params else '()'}",
            "start_line": _declared_start(field),
            "end_line": field.end_point[0] + 1,
            "file_path": file_path_str,
            "is_accessor": False,
        },
    )


def _declared_start(node: Node) -> int:
    """1-based first line of a declaration — its `template <…>` head included.

    Every language's L3 starts a declaration at its first line of syntax, annotations included,
    and L6 looks for the doc comment on the line above: a Doxygen `///` sits above the template
    head, not above the function under it.
    """
    wrapper = node.parent if node.parent is not None and node.parent.type == "template_declaration" else node
    return wrapper.start_point[0] + 1


# ---------------------------------------------------------------------------
# Name / declarator helpers
# ---------------------------------------------------------------------------


def _method_declarator(member: Node, *, template: bool) -> Node | None:
    """The function declarator of a method declared without a body: `void add(int x);` (a
    `field_declaration`), or a member template `template <typename T> void put(T v);` (a `declaration`
    in a `template_declaration`). A `declaration` outside a template declares a constructor,
    destructor or conversion, which no call names."""
    if member.type == "declaration" and not template:
        return None
    decl = _declared_function(member)
    return decl if decl is not None and _name_from_declarator(decl) else None


def _declared_name(declarator: Node) -> Node | None:
    """The identifier a declarator declares, looked for through pointers, references, arrays and
    parentheses; None for an abstract declarator (`int*`)."""
    node: Node | None = declarator
    while node is not None and node.type not in ("identifier", "field_identifier"):
        inner = node.child_by_field_name("declarator")
        if inner is None:
            inner = next(
                (c for c in node.named_children
                 if c.type.endswith("declarator") or c.type in ("identifier", "field_identifier")),
                None,
            )
        node = inner
    return node


def _parameter_type(parameter: Node) -> str:
    written = parameter.child_by_field_name("type")
    declarator = parameter.child_by_field_name("declarator")
    shape = b""
    if declarator is not None:
        shape = declarator.text or b""
        name = _declared_name(declarator)
        if name is not None:
            start, end = name.start_byte - declarator.start_byte, name.end_byte - declarator.start_byte
            shape = shape[:start] + shape[end:]
    marks = _TOP_LEVEL_CV.sub("", _ARRAY_EXTENT.sub("*", "".join(shape.decode("utf-8", "replace").split())))
    qualifiers = [node_text(c) for c in parameter.children if c.type == "type_qualifier"]
    if "*" not in marks and "&" not in marks:
        qualifiers = []  # `const int x` is `int x`: a value's own cv-qualifier is no part of the signature
    base = "".join(node_text(written).split()) if written is not None else "?"
    return _NAMESPACE_QUALIFIERS.sub("", " ".join([*qualifiers, base]) + marks)


def cpp_parameter_types(function: Node) -> tuple[str, ...]:
    """What tells one C++ function from another of its name: the parameter types of a
    `function_declarator`, as the compiler compares them — no parameter names, default values or
    namespace qualifiers; a value's own and a pointer's top-level `const` dropped, a pointee's and a
    referent's kept; an array is a pointer; `(void)` is `()` — then the method's own qualifiers
    (`)const`, `)&`). Overloads are named by these (`_identity`): the builder names a node with them,
    the resolver finds a declaration's definition outside its class by them."""
    parameters = function.child_by_field_name("parameters")
    children = parameters.children if parameters is not None else []
    named = [c for c in children if c.type in _PARAMETERS]
    types: list[str] = []
    if not (
        len(named) == 1 and named[0].type == "parameter_declaration"
        and named[0].child_by_field_name("declarator") is None and node_text(named[0]).strip() == "void"
    ):
        for child in children:
            if child.type in _PARAMETERS:
                types.append(_parameter_type(child))
            elif child.type == "...":
                types.append("...")
    tail = [node_text(c) for c in function.children if c.type in ("type_qualifier", "ref_qualifier")]
    if tail:
        types.append(")" + "".join(tail))
    return tuple(types)


def _find_func_declarator(node: Node) -> Node | None:
    """Descend pointer/reference declarators to the function_declarator."""
    if node.type == "function_declarator":
        return node
    for c in node.children:
        if c.type in ("pointer_declarator", "reference_declarator",
                      "function_declarator", "field_declaration"):
            found = _find_func_declarator(c)
            if found:
                return found
    return None


def _declared_function(declaration: Node) -> Node | None:
    """The function_declarator of a declaration that declares a function — `int run(void);`,
    `char *name(void);` — or None: `int (*run)(void);` declares a pointer, a data member."""
    decl = _find_func_declarator(declaration)
    target = decl.child_by_field_name("declarator") if decl is not None else None
    if target is None or target.type == "parenthesized_declarator":
        return None
    return decl


def _function_name(fn: Node) -> str:
    decl = _find_func_declarator(fn)
    return _name_from_declarator(decl) if decl else ""


def _name_from_declarator(func_decl: Node) -> str:
    """Extract the function/method name from a function_declarator."""
    target = func_decl.child_by_field_name("declarator")
    candidates = [target] if target is not None else list(func_decl.children)
    for node in candidates:
        if node is None:
            continue
        if node.type == "qualified_identifier":
            leaf = _last_name_leaf(node)
            if leaf:
                return node_text(leaf)
        if node.type in _NAME_LEAVES:
            return node_text(node)
        leaf = _last_name_leaf(node)
        if leaf:
            return node_text(leaf)
    return ""


def _last_name_leaf(node: Node) -> Node | None:
    result: Node | None = None
    if node.type in _NAME_LEAVES:
        result = node
    for c in node.children:
        leaf = _last_name_leaf(c)
        if leaf is not None:
            result = leaf
    return result


def _base_names(decl: Node) -> list[str]:
    clause = find_child(decl, "base_class_clause")
    if clause is None:
        return []
    return [node_text(n).split("<")[0].split("::")[-1]
            for n in find_children(clause, "type_identifier")]


def _has_storage(node: Node, keyword: str) -> bool:
    return any(
        c.type == "storage_class_specifier" and node_text(c).strip() == keyword
        for c in node.children
    )


def _is_abstract(methods: list[NodeData]) -> bool:
    """A C++ class is abstract when it has at least one pure-virtual method."""
    return any(m.properties.get("is_abstract") for m in methods)


def _count_public_fields(body: Node | None, *, default_public: bool) -> int:
    """Count public, non-underscore data fields.

    ``struct`` members default to public, ``class`` members to private until
    an ``access_specifier`` (``public:``) flips the section.
    """
    if body is None:
        return 0
    public = default_public
    count = 0
    for child in body.children:
        if child.type == "access_specifier":
            public = node_text(child).strip().startswith("public")
        elif child.type == "field_declaration" and public:
            if _declared_function(child) is not None:
                continue  # method declaration, not a data field
            for declarator in child.children_by_field_name("declarator"):
                name = _declarator_name(declarator)
                if name is not None and not name.startswith("_"):
                    count += 1
    return count


def _declarator_name(declarator: Node) -> str | None:
    """The name an object declarator declares: `x`, `*next`, `&r`, `a[3]`, `(*run)(void)`, `x = 1`."""
    node: Node | None = declarator
    for _ in range(8):
        if node is None:
            return None
        if node.type in ("identifier", "field_identifier", "type_identifier"):
            return node_text(node)
        inner = node.child_by_field_name("declarator")
        node = inner if inner is not None else next(
            (c for c in node.named_children if c.type.endswith("declarator") or c.type in (
                "identifier", "field_identifier", "type_identifier",
            )), None,
        )
    return None
