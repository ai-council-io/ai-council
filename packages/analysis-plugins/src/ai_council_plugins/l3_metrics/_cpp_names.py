"""Which function a C++ call names (ADR-158): C++'s own name lookup over what the call's translation unit
declares, or no edge.

## What it does not do

It infers no types. A receiver is typed only by what the source writes: a parameter, a local declared
with a type (in a function body `T x(n);` is an object built from `n`, not a function declaration),
`auto x = T(...)` / `T{...}` / `new T` / a cast / `std::make_unique<T>` / `std::make_shared<T>` /
another typed local, a data member of the class or of a project base, a namespace-scope variable,
`this`, `*p`, `p[i]` on a pointer or an array. A return type (`a.b().c()`), an element of a container, a
structured binding, `decltype` and anything that depends on a template parameter are not read — `t.m()`
on a `T` has no edge (`unknown_receiver`). Of the standard library it models `std::unique_ptr<T>` and
`std::shared_ptr<T>` (`p->m()` calls `T::m`); every other library type is opaque, and a call on one has
no edge (`library`).

An overload is a function of its own (`_cfamily.cpp_parameter_types`): a call is told which by argument
count only, and a call several overloads of one count could take is drawn to each, as a candidate. A
definition outside its class takes the name of the declaration with its parameter types — or, spelled
another way, of the only one taking as many parameters; when several do, it is a node of its own beside
the declaration. A default argument written on a declaration reaches the definition with its types.
Overloads of one name a file defines at namespace scope are told apart; two files defining one name
each give one node. A call that dispatches at run time names the declaration the compiler binds, not
the override that runs. A constructor, a destructor, an operator (`a + b`, `obj(1)`) and a functional
cast (`Cart(1)`, `std::string("x")` when `std` is opaque it counts as a library call) are not calls of
a named function.

Argument-dependent lookup is modelled by the arguments' types as far as the source writes them. A
literal, an arithmetic expression over them, `sizeof` and a braced list bring no namespace in; an
argument of a project class brings in the namespaces of the class, its enclosing classes and project
bases, and a friend of those classes of the called name makes the call ambiguous; an argument whose
type is not read — a call's result, a library type — may bring in any namespace, so a call it could
reach through lookup stays without an edge (`ambiguous`, or `library` when nothing in the project
answers it).

It runs no preprocessor. A name the project defines as a macro anywhere is replaced before the compiler
sees a call, so a call of it has no edge (`macro`, or `ambiguous` beside a function of that name), and a
call inside a macro's body is not seen. A function a macro writes — `TEST_F(Fixture, Name) { ... }`, named
by that invocation — is a member of whatever class the macro wraps it in, so a name its body calls with
no qualifier and no receiver has no edge (`macro`). Includes are followed as `_translation_units` says; a using
directive written earlier in the same file counts from where it is written, one in an included file
counts everywhere. Declarations in headers the project does not contain are not seen, with two
exceptions: namespace `std` is always open (the standard reserves it for the implementation), and so is
a namespace no project file of the unit opens. So a function at the global namespace, or in the
project's own namespace, overloaded by a library function of the same name and argument count, is
named as the project's. A type a LIBRARY base class declares (`QWidget::Policy`) is not seen either:
the name resolves as if the base did not declare it.

A type the unit does not declare is not a project type, even when the project defines one of that name
in a header this unit does not include (the build would not compile such code; a header that is not
self-contained reads as incomplete). Explicit specializations of a class template have no node: a call
on `Box<int>` reads the primary template `Box`. Functions of one name with internal linkage in two
files (`static`, an unnamed namespace) share one node. One file analysed alone (the edit hook) reads
its translation unit from disk and has no nodes for another file's functions: a call into another file
has no edge until the next full analysis (`library`).

## What it does

Names resolve by C++'s rules, over the declarations of the call's translation unit (the file and the
project files it includes). A simple call `f(...)`:

1. a parameter or a local named `f` — a lambda, a function pointer — is a value, not a function
   (`unknown_receiver`);
2. then the caller's class and its bases (a data member named `f` is a value; a nested type or the class
   itself is a construction, not a call); a library base may declare any name (`library`); then the
   enclosing classes;
3. then the namespaces from the innermost outward, the first level declaring `f` ending the search: the
   level's own declarations, its inline namespaces, its using-declarations, and the members of every
   namespace a using directive makes appear there (the nearest namespace enclosing both the directive
   and the namespace it nominates);
4. plus argument-dependent lookup, unless the search found a class member, a type or a variable.

`Q::f(...)` looks `Q` up the same way (a class: its hierarchy; a namespace: its declarations, else the
namespaces its directives nominate). `x.f()` and `x->f()` read the class `x` is declared with; `this->f()`
the caller's class. An edge is written when exactly one function answers, by the core
(`_calls.resolve_calls`): a function with internal linkage only when the unit defines it.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, NamedTuple

from ai_council_plugins.context import EdgeData

from ._c_names import _live, _live_children
from ._calls import (
    ANY_NAME,
    EXTERNAL,
    MACRO,
    CallIndex,
    CallResolution,
    CallSite,
    ClassInfo,
    Foreign,
    MethodInfo,
    Receiver,
    ScopeEntry,
    resolve_calls,
    resolve_targets,
)
from ._cfamily import (
    _RECORD_KINDS,
    _RECURSE_TYPES,
    CFamilyAnalysis,
    Definition,
    Record,
    _declarator_name,
    _declared_function,
    _find_func_declarator,
    _function_name,
    _has_storage,
    _name_from_declarator,
    analyze_cfamily_file,
    cpp_parameter_types,
    macro_invocation,
    namespace_name,
)
from ._identity import overload_names, overload_suffix
from ._translation_units import Include, TranslationUnits
from ._treesitter_base import node_text

if TYPE_CHECKING:
    from collections.abc import Collection, Iterable, Sequence
    from pathlib import Path

    from tree_sitter import Node

_CASTS = frozenset({"static_cast", "dynamic_cast", "reinterpret_cast", "const_cast"})
_OPERATOR_CALLS = frozenset({"typeid", "alignof", "noexcept", "decltype", "sizeof", "__alignof__", "_Alignof"})
_SMART_POINTERS = frozenset({"unique_ptr", "shared_ptr"})
_SMART_FACTORIES = {"make_unique": "unique_ptr", "make_shared": "shared_ptr"}
_LITERALS = frozenset({
    "number_literal", "string_literal", "char_literal", "raw_string_literal", "concatenated_string",
    "true", "false", "null", "nullptr", "sizeof_expression", "alignof_expression",
})
_BLOCK_STOPS = frozenset({"function_definition", "field_declaration_list"})
"""A nested function and a local class's body: their calls are not the enclosing function's."""
_MAX_DEPTH = 8


# ---------------------------------------------------------------------------------------------
# Types as written
# ---------------------------------------------------------------------------------------------

_NAME, _FUNDAMENTAL, _AUTO, _OTHER = "name", "fundamental", "auto", "other"


@dataclass(frozen=True, slots=True)
class _Type:
    """A type as written: a qualified name without its template arguments, or a shape."""

    kind: str
    parts: tuple[str, ...] = ()
    absolute: bool = False
    args: tuple[_Type, ...] = ()
    """Type arguments of the last segment (`unique_ptr<Cart>` -> Cart)."""
    pointer: int = 0


_OTHER_TYPE = _Type(_OTHER)


def _type(node: Node | None, declarator: Node | None = None) -> _Type:
    """The type a declaration writes: its type specifier, and the pointers its declarator adds."""
    pointer = _pointer_depth(declarator)
    if node is None or pointer is None:
        return _OTHER_TYPE
    kind = node.type
    if kind in ("primitive_type", "sized_type_specifier"):
        return _Type(_FUNDAMENTAL, pointer=pointer)
    if kind == "placeholder_type_specifier":
        return _Type(_AUTO, pointer=pointer)
    if kind in _RECORD_KINDS:
        name = node.child_by_field_name("name")
        if name is None:
            return _OTHER_TYPE
        node = name
        kind = node.type
    if kind == "type_identifier":
        return _Type(_NAME, (node_text(node),), pointer=pointer)
    if kind == "template_type":
        name = node.child_by_field_name("name")
        return _Type(_NAME, (node_text(name),), args=_type_args(node), pointer=pointer) if name else _OTHER_TYPE
    if kind == "qualified_identifier":
        parts, absolute, last = qualified_parts(node)
        if parts is None or last is None:
            return _OTHER_TYPE
        args = _type_args(last) if last.type == "template_type" else ()
        return _Type(_NAME, (*parts, _segment(last) or ""), absolute, args, pointer)
    return _OTHER_TYPE


def _descriptor(node: Node | None) -> _Type:
    """A `type_descriptor` — `Cart*` in a cast, `new`, or a template argument."""
    if node is None:
        return _OTHER_TYPE
    if node.type != "type_descriptor":
        return _type(node)
    return _type(node.child_by_field_name("type"), node.child_by_field_name("declarator"))


def _type_args(template: Node) -> tuple[_Type, ...]:
    arguments = template.child_by_field_name("arguments")
    return tuple(_descriptor(a) for a in arguments.named_children if a.type == "type_descriptor") if arguments else ()


def _pointer_depth(declarator: Node | None) -> int | None:
    """How many pointers a declarator adds — an array counts as one, as it decays to a pointer to its
    first element; None for a function (not a class value)."""
    depth = 0
    node = declarator
    while node is not None:
        kind = node.type
        if kind in ("pointer_declarator", "abstract_pointer_declarator", "array_declarator",
                    "abstract_array_declarator"):
            depth += 1
        elif kind in ("function_declarator", "abstract_function_declarator"):
            return None
        elif kind not in ("reference_declarator", "abstract_reference_declarator", "init_declarator",
                          "parenthesized_declarator", "attributed_declarator"):
            return depth
        inner = node.child_by_field_name("declarator")
        node = inner if inner is not None else next(
            (c for c in node.named_children if c.type.endswith("declarator") or c.type in ("identifier",
                                                                                            "field_identifier")),
            None,
        )
    return depth


def qualified_parts(node: Node) -> tuple[tuple[str, ...] | None, bool, Node | None]:
    """`a::b::c` -> (("a", "b"), absolute, the `c` node); parts are None when a qualifier is not a name
    (`decltype(x)::y`, `T::template x`)."""
    parts: list[str] = []
    absolute = False
    current: Node | None = node
    first = True
    while current is not None and current.type == "qualified_identifier":
        scope = current.child_by_field_name("scope")
        if scope is None:
            absolute = absolute or first
        else:
            segment = _segment(scope)
            if segment is None:
                return None, absolute, None
            parts.append(segment)
        first = False
        current = current.child_by_field_name("name")
    return tuple(parts), absolute, current


def _segment(node: Node) -> str | None:
    kind = node.type
    if kind in ("namespace_identifier", "type_identifier", "identifier", "field_identifier", "operator_name"):
        return node_text(node)
    if kind in ("template_type", "template_function", "template_method"):
        name = node.child_by_field_name("name")
        return node_text(name) if name is not None else None
    if kind == "destructor_name":
        return node_text(node).replace(" ", "")
    return None


def _join(scope: str, name: str) -> str:
    return f"{scope}.{name}" if scope and name else (name or scope)


def _chain(namespace: str) -> list[str]:
    """`a.b` -> ["a.b", "a", ""]: the namespaces a lookup from `a.b` visits, innermost first."""
    levels = [namespace]
    while namespace:
        namespace = namespace.rpartition(".")[0]
        levels.append(namespace)
    return levels


def _common(a: str, b: str) -> str:
    common: list[str] = []
    for x, y in zip(a.split(".") if a else [], b.split(".") if b else [], strict=False):
        if x != y:
            break
        common.append(x)
    return ".".join(common)


def _is_std(namespace: str) -> bool:
    return namespace == "std" or namespace.startswith("std.")


def _arity(parameters: Node | None) -> tuple[set[int], int | None]:
    """The argument counts a parameter list accepts, and the fewest a variadic one takes."""
    if parameters is None:
        return {0}, None
    required = total = 0
    variadic: int | None = None
    named = [p for p in parameters.named_children if p.type != "comment"]
    if len(named) == 1 and named[0].type == "parameter_declaration" and named[0].child_by_field_name(
        "declarator",
    ) is None and node_text(named[0]).strip() == "void":
        return {0}, None  # `f(void)`
    for parameter in named:
        if parameter.type == "parameter_declaration":
            total += 1
            required += 1
        elif parameter.type == "optional_parameter_declaration":
            total += 1
        elif parameter.type == "variadic_parameter_declaration":
            variadic = required
    if any(child.type == "..." for child in parameters.children):
        variadic = total if variadic is None else min(variadic, total)
    return set(range(required, total + 1)), variadic


def _merge_arity(known: tuple[set[int], int | None] | None, added: tuple[set[int], int | None]) -> tuple[
    set[int], int | None,
]:
    if known is None:
        return set(added[0]), added[1]
    least = added[1] if known[1] is None else (known[1] if added[1] is None else min(known[1], added[1]))
    return known[0] | added[0], least


class _Overload(NamedTuple):
    """One function of a name, as a declaration or a definition says it."""

    local: str
    """Its name in its class or namespace: `name`, or `name@hash` for one of several (`_cfamily`)."""
    types: tuple[str, ...]
    counts: frozenset[int]
    least: int | None


class _FreeDefinition(NamedTuple):
    """A function defined at namespace scope."""

    path: str
    dotted: str
    """`ns.name`, or `ns.name@hash` for one of several overloads its file defines."""
    types: tuple[str, ...]
    counts: frozenset[int]
    least: int | None
    internal: bool


def _overload(local: str, function: Node) -> _Overload:
    counts, least = _arity(function.child_by_field_name("parameters"))
    return _Overload(local, cpp_parameter_types(function), frozenset(counts), least)


def _joined(known: tuple[frozenset[int], int | None] | None, counts: frozenset[int], least: int | None) -> tuple[
    frozenset[int], int | None,
]:
    if known is None:
        return counts, least
    return known[0] | counts, known[1] if least is None else (least if known[1] is None else min(known[1], least))


def _overloads(entries: Iterable[tuple[str, frozenset[int], int | None]]) -> tuple[MethodInfo, ...]:
    """One `MethodInfo` per fqn, with the argument counts every declaration of it accepts."""
    merged: dict[str, tuple[frozenset[int], int | None]] = {}
    for fqn, counts, least in entries:
        merged[fqn] = _joined(merged.get(fqn), counts, least)
    return tuple(MethodInfo(fqn=fqn, arities=counts, variadic_min=least) for fqn, (counts, least) in merged.items())


def _shape(types: tuple[str, ...]) -> tuple[int, tuple[str, ...]]:
    """How many parameters, and the method's own qualifiers (`)const`)."""
    return sum(1 for t in types if not t.startswith(")")), tuple(t for t in types if t.startswith(")"))


def _declared_local(declared: Sequence[_Overload], name: str, types: tuple[str, ...]) -> str:
    """The name a definition outside its class takes: its declaration's. With one declaration of the
    name, that one; else the only one taking as many parameters with the same qualifiers (a type the
    definition spells another way, `unsigned int` for `uint32_t`); else its own `name@hash` — which is
    its declaration's when the types read alike, and a node of its own when no declaration answers."""
    known = list(dict.fromkeys(o.local for o in declared))
    if len(known) <= 1:
        return known[0] if known else name
    alike = {o.local for o in declared if _shape(o.types) == _shape(types)}
    return next(iter(alike)) if len(alike) == 1 else f"{name}{overload_suffix(types)}"


def _template_params(node: Node) -> frozenset[str]:
    """The template parameters of every `template <...>` head directly around a declaration."""
    names: set[str] = set()
    current = node.parent
    while current is not None and current.type == "template_declaration":
        parameters = current.child_by_field_name("parameters")
        for parameter in parameters.named_children if parameters is not None else ():
            name = parameter.child_by_field_name("name") or parameter.child_by_field_name("declarator")
            if name is None:
                name = next((c for c in parameter.named_children if c.type in ("type_identifier", "identifier")), None)
            if name is not None:
                names.add(node_text(name).lstrip(".").strip())
        current = current.parent
    return frozenset(names)


# ---------------------------------------------------------------------------------------------
# What one file declares
# ---------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Directive:
    """`using namespace X;` — written in namespace `namespace` of `path`, at `offset`."""

    path: str
    namespace: str
    parts: tuple[str, ...]
    absolute: bool
    offset: int


@dataclass
class _Class:
    dotted: str
    namespace: str
    enclosing: str | None
    path: str
    offset: int
    template_params: frozenset[str]
    is_enum: bool
    bases: list[_Type] = field(default_factory=list)
    methods: dict[str, list[_Overload]] = field(default_factory=dict)
    """Name -> its overloads: what a call can name."""
    special: dict[str, list[_Overload]] = field(default_factory=dict)
    """Constructors and the destructor: no call names them, a definition outside the class does."""
    usings: set[str] = field(default_factory=set)
    """Members a `using Base::name;` brings in: methods of a base, looked up there."""
    fields: dict[str, _Type] = field(default_factory=dict)
    """Data members, static ones and enumerators included: a value, not a function."""
    types: dict[str, _Type | None] = field(default_factory=dict)
    """Nested records (None: `dotted.name`), member aliases, and the class's own name."""
    friends: set[str] = field(default_factory=set)
    dependent_bases: set[int] = field(default_factory=set)
    """Indexes of `bases` whose type arguments name a template parameter of the class."""


class CppFileFacts:
    """What one C++ file declares, read from its syntax tree and the classes its L3 analysis found."""

    def __init__(self, analysis: CFamilyAnalysis) -> None:
        self.path = analysis.file_path
        self.analysis = analysis
        self.includes: list[Include] = []
        self.macros: set[str] = set()
        self.names: dict[tuple[str, str], set[str]] = defaultdict(set)
        """(namespace, name) -> what the file declares it as: function, class, alias, variable,
        namespace, ns_alias, using."""
        self.prototypes: dict[tuple[str, str], list[_Overload]] = defaultdict(list)
        """Functions the file declares at namespace scope without defining them there."""
        self.definitions: dict[tuple[str, str], list[_FreeDefinition]] = defaultdict(list)
        """Functions the file defines at namespace scope."""
        self.variables: dict[tuple[str, str], _Type] = {}
        self.aliases: dict[tuple[str, str], _Type] = {}
        self.ns_aliases: dict[tuple[str, str], tuple[tuple[str, ...], bool]] = {}
        self.usings: dict[tuple[str, str], list[tuple[tuple[str, ...], bool]]] = defaultdict(list)
        self.inline_namespaces: set[str] = set()
        self.directives: list[_Directive] = []
        self.classes: list[_Class] = []
        self.unsound_from = analysis.unsound_from if analysis.unsound_from is not None else 1 << 62
        """Declarations from here on may sit in the wrong scope: none is read (see `_cfamily`)."""
        self._read_preprocessor(analysis.root)
        self._read_scope(analysis.root, "", internal=False)
        for record in analysis.records:
            self.add_class(record)

    def _read_preprocessor(self, root: Node) -> None:
        for node in _live(root):
            if node.type == "preproc_include":
                target = node.child_by_field_name("path")
                if target is not None and target.type == "string_literal":
                    self.includes.append((node_text(target).strip().strip('"'), False))
                elif target is not None and target.type == "system_lib_string":
                    self.includes.append((node_text(target).strip().strip("<>"), True))
            elif node.type in ("preproc_def", "preproc_function_def"):
                name = node.child_by_field_name("name")
                if name is not None:
                    self.macros.add(node_text(name))

    def _read_scope(self, node: Node, namespace: str, *, internal: bool) -> None:
        for child in _live_children(node):
            if child.start_byte >= self.unsound_from:
                return
            kind = child.type
            if kind == "namespace_definition":
                name = namespace_name(child)
                inner = _join(namespace, name)
                if name:
                    self._open(namespace, name)
                    if any(c.type == "inline" for c in child.children):
                        self.inline_namespaces.add(inner)
                body = child.child_by_field_name("body")
                if body is not None:
                    self._read_scope(body, inner, internal=internal or not name)
            elif kind == "namespace_alias_definition":
                self._read_namespace_alias(child, namespace)
            elif kind == "using_declaration":
                self._read_using(child, namespace)
            elif kind == "alias_declaration":
                name = child.child_by_field_name("name")
                if name is not None:
                    self._declare(namespace, node_text(name), "alias")
                    self.aliases[(namespace, node_text(name))] = _descriptor(child.child_by_field_name("type"))
            elif kind == "type_definition":
                self._read_typedef(child, namespace)
            elif kind in _RECORD_KINDS:
                self._read_record_name(child, namespace)
            elif kind == "declaration":
                self._read_declaration(child, namespace, internal=internal)
            elif kind == "function_definition":
                self._read_definition(child, namespace, internal=internal)
            elif kind in _RECURSE_TYPES or kind == "linkage_specification":
                self._read_scope(child, namespace, internal=internal)

    def _declare(self, namespace: str, name: str, kind: str) -> None:
        self.names[(namespace, name)].add(kind)

    def _open(self, namespace: str, name: str) -> None:
        """`namespace a::b` opens `a` in the enclosing namespace and `b` in `a`."""
        current = namespace
        for segment in name.split("."):
            self._declare(current, segment, "namespace")
            current = _join(current, segment)

    def _read_namespace_alias(self, node: Node, namespace: str) -> None:
        name = node.child_by_field_name("name")
        target = next((c for c in node.named_children if c != name), None)
        if name is None or target is None:
            return
        if target.type == "nested_namespace_specifier":
            parts = tuple(node_text(c) for c in target.named_children if c.type == "namespace_identifier")
            absolute = node_text(target).lstrip().startswith("::")
        elif target.type == "qualified_identifier":
            qualifier, absolute, last = qualified_parts(target)
            if qualifier is None or last is None:
                return
            parts = (*qualifier, node_text(last))
        else:
            parts, absolute = (node_text(target),), False
        self._declare(namespace, node_text(name), "ns_alias")
        self.ns_aliases[(namespace, node_text(name))] = (parts, absolute)

    def _read_using(self, node: Node, namespace: str) -> None:
        directive = read_directive(node, self.path, namespace)
        if directive is not None:
            self.directives.append(directive)
            return
        target = next((c for c in node.named_children if c.type == "qualified_identifier"), None)
        if target is None:
            return
        qualifier, absolute, last = qualified_parts(target)
        name = _segment(last) if last is not None else None
        if qualifier is None or not name:
            return
        self._declare(namespace, name, "using")
        self.usings[(namespace, name)].append((qualifier, absolute))

    def _read_typedef(self, node: Node, namespace: str) -> None:
        type_node = node.child_by_field_name("type")
        if type_node is not None and type_node.type in _RECORD_KINDS:
            self._read_record_name(type_node, namespace)
        for declarator in node.children_by_field_name("declarator"):
            leaf = _declarator_name(declarator)
            if leaf is None:
                continue
            written = _type(type_node, declarator)
            if written.kind == _OTHER and type_node is not None and type_node.type in _RECORD_KINDS:
                continue  # `typedef struct { ... } Pair;` — the record is the class `Pair`
            self._declare(namespace, leaf, "alias")
            self.aliases[(namespace, leaf)] = written

    def _read_record_name(self, node: Node, namespace: str) -> None:
        name = node.child_by_field_name("name")
        if name is not None and name.type == "type_identifier":
            self._declare(namespace, node_text(name), "class")
        body = node.child_by_field_name("body")
        if node.type == "enum_specifier" and body is not None and not _scoped_enum(node) and name is not None:
            for enumerator in body.named_children:
                value = enumerator.child_by_field_name("name")
                if enumerator.type == "enumerator" and value is not None:
                    self._declare(namespace, node_text(value), "variable")
                    self.variables[(namespace, node_text(value))] = _Type(_NAME, (node_text(name),))

    def _read_declaration(self, node: Node, namespace: str, *, internal: bool) -> None:
        type_node = node.child_by_field_name("type")
        if type_node is not None and type_node.type in _RECORD_KINDS:
            self._read_record_name(type_node, namespace)
        for declarator in node.children_by_field_name("declarator"):
            function = _function_declarator(declarator)
            if function is not None:
                name = _name_from_declarator(function)
                target = function.child_by_field_name("declarator")
                if name and target is not None and target.type != "qualified_identifier":
                    self._declare(namespace, name, "function")
                    self.prototypes[(namespace, name)].append(_overload("", function))
                continue
            leaf = _declarator_name(declarator)
            if leaf is not None:
                self._declare(namespace, leaf, "variable")
                self.variables[(namespace, leaf)] = _type(type_node, declarator)

    def _read_definition(self, fn: Node, namespace: str, *, internal: bool) -> None:
        if macro_invocation(fn) is not None:
            return  # `TEST_F(Fixture, Name) { ... }` declares no function named `TEST_F`
        declarator = _declared_function(fn)
        target = declarator.child_by_field_name("declarator") if declarator is not None else None
        name = _function_name(fn)
        if declarator is None or target is None or target.type == "qualified_identifier" or not name:
            return  # a qualified definition is named by the resolver (`CppNames.name_qualified`)
        self._declare(namespace, name, "function")
        dotted = self.analysis.free_dotted.get(fn.id, _join(namespace, name))
        _, types, counts, least = _overload(dotted, declarator)
        self.definitions[(namespace, name)].append(_FreeDefinition(
            self.path, dotted, types, counts, least, internal or _has_storage(fn, "static"),
        ))

    def add_class(self, record: Record) -> _Class | None:
        decl = record.node
        if decl.start_byte >= self.unsound_from:
            return None
        cls = _Class(
            dotted=record.dotted, namespace=record.namespace, enclosing=record.enclosing, path=self.path,
            offset=decl.start_byte, template_params=_template_params(decl), is_enum=decl.type == "enum_specifier",
        )
        cls.types[record.dotted.rsplit(".", 1)[-1]] = None  # the injected class name
        clause = next((c for c in decl.children if c.type == "base_class_clause"), None)
        for base in clause.named_children if clause is not None else ():
            if base.type in ("type_identifier", "qualified_identifier", "template_type"):
                cls.bases.append(_type(base))
                if _mentions(base, cls.template_params):
                    cls.dependent_bases.add(len(cls.bases) - 1)
        body = decl.child_by_field_name("body")
        if body is not None and cls.is_enum:
            for enumerator in body.named_children:
                value = enumerator.child_by_field_name("name")
                if enumerator.type == "enumerator" and value is not None:
                    cls.fields[node_text(value)] = _Type(_NAME, (record.dotted.rsplit(".", 1)[-1],))
        elif body is not None:
            for child in _live_children(body):
                members = child.named_children if child.type == "template_declaration" else [child]
                for member in members:
                    self._read_member(cls, member)
        self.classes.append(cls)
        return cls

    def _read_member(self, cls: _Class, member: Node) -> None:
        kind = member.type
        leaf = cls.dotted.rsplit(".", 1)[-1]
        if kind in ("field_declaration", "declaration", "function_definition"):
            function = _declared_function(member)
            if function is not None:
                name = _name_from_declarator(function)
                if name:
                    pool = cls.special if name == leaf or name.startswith("~") else cls.methods
                    local = self.analysis.local_names.get(member.id, name)
                    pool.setdefault(name, []).append(_overload(local, function))
                return
            type_node = member.child_by_field_name("type")
            if type_node is not None and type_node.type in _RECORD_KINDS:
                name = type_node.child_by_field_name("name")
                if name is not None and name.type == "type_identifier":
                    cls.types[node_text(name)] = None
                body = type_node.child_by_field_name("body")
                if type_node.type == "enum_specifier" and body is not None and not _scoped_enum(type_node):
                    enum_name = node_text(name) if name is not None else ""
                    for enumerator in body.named_children:
                        value = enumerator.child_by_field_name("name")
                        if enumerator.type == "enumerator" and value is not None:
                            cls.fields[node_text(value)] = _Type(_NAME, (enum_name,)) if enum_name else _OTHER_TYPE
            for declarator in member.children_by_field_name("declarator"):
                name = _declarator_name(declarator)
                if name is not None:
                    cls.fields[name] = _type(type_node, declarator)
        elif kind == "alias_declaration":
            name = member.child_by_field_name("name")
            if name is not None:
                cls.types[node_text(name)] = _descriptor(member.child_by_field_name("type"))
        elif kind == "type_definition":
            type_node = member.child_by_field_name("type")
            for declarator in member.children_by_field_name("declarator"):
                name = _declarator_name(declarator)
                if name is not None:
                    cls.types[name] = _type(type_node, declarator)
        elif kind in _RECORD_KINDS:
            name = member.child_by_field_name("name")
            if name is not None and name.type == "type_identifier":
                cls.types[node_text(name)] = None
        elif kind == "using_declaration":
            target = next((c for c in member.named_children if c.type == "qualified_identifier"), None)
            _, _, last = qualified_parts(target) if target is not None else ((), False, None)
            name = _segment(last) if last is not None else None
            if name and name != leaf:
                cls.usings.add(name)
        elif kind == "friend_declaration":
            inner = next((c for c in member.named_children if c.type in ("declaration", "function_definition")), None)
            function = _declared_function(inner) if inner is not None else None
            name = _name_from_declarator(function) if function is not None else ""
            if name:
                cls.friends.add(name)


def _function_declarator(declarator: Node) -> Node | None:
    """The function_declarator a declarator declares a function with — `f(int)`, `*f(int)` — or None:
    `(*f)(int)` declares a pointer."""
    found = _find_func_declarator(declarator)
    target = found.child_by_field_name("declarator") if found is not None else None
    return found if target is not None and target.type != "parenthesized_declarator" else None


def read_directive(node: Node, path: str, namespace: str) -> _Directive | None:
    """`using namespace X;` as a directive; None for a using-declaration."""
    if not any(child.type == "namespace" for child in node.children):
        return None
    target = next((c for c in node.named_children if c.type in (
        "identifier", "namespace_identifier", "qualified_identifier", "nested_namespace_specifier",
    )), None)
    if target is None:
        return None
    if target.type == "qualified_identifier":
        qualifier, absolute, last = qualified_parts(target)
        if qualifier is None or last is None:
            return None
        parts = (*qualifier, node_text(last))
    elif target.type == "nested_namespace_specifier":
        parts = tuple(node_text(c) for c in target.named_children if c.type == "namespace_identifier")
        absolute = False
    else:
        parts, absolute = (node_text(target),), False
    return _Directive(path, namespace, parts, absolute, node.start_byte)


def _built_from_names(function: Node) -> bool:
    """`SharedState shared(n);` in a block: read as a function `shared` taking a `n`, it is an object built
    from the variable `n` — a block-scope function declaration with nothing but bare names for parameters
    has no use, an object built from variables is everywhere."""
    parameters = function.child_by_field_name("parameters")
    named = [p for p in parameters.named_children if p.type != "comment"] if parameters is not None else []
    return bool(named) and all(
        p.type == "parameter_declaration" and p.child_by_field_name("declarator") is None
        and len(p.named_children) == 1 and p.named_children[0].type in ("type_identifier", "identifier")
        for p in named
    )


def _scoped_enum(node: Node) -> bool:
    """`enum class` / `enum struct`: the enumerators stay inside the enum."""
    return any(child.type in ("class", "struct") for child in node.children)


def _mentions(node: Node, names: frozenset[str]) -> bool:
    if not names:
        return False
    stack = [node]
    while stack:
        current = stack.pop()
        if current.type in ("type_identifier", "identifier") and node_text(current) in names:
            return True
        stack.extend(current.named_children)
    return False


# ---------------------------------------------------------------------------------------------
# Lookup
# ---------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Scope:
    """Where a name is looked up from."""

    path: str
    """The file whose translation unit declares what is visible."""
    namespace: str
    classes: tuple[str, ...] = ()
    """The class and the classes enclosing it, innermost first."""
    template_params: frozenset[str] = frozenset()
    offset: int = 1 << 62
    """Where in `path` the lookup happens: a directive written later does not apply yet."""
    block: tuple[_Directive, ...] = ()
    """Using directives of the function body written before the lookup."""


@dataclass
class _Found:
    """What a name finds at one level of a lookup."""

    functions: set[tuple[str, str]] = field(default_factory=set)
    classes: set[str] = field(default_factory=set)
    aliases: set[tuple[str, str, str]] = field(default_factory=set)
    """(namespace, name, the declaring file)."""
    namespaces: set[str] = field(default_factory=set)
    variables: set[tuple[str, str, str]] = field(default_factory=set)
    foreign: bool = False

    def __bool__(self) -> bool:
        return bool(self.functions or self.classes or self.aliases or self.namespaces or self.variables
                    or self.foreign)

    def merge(self, other: _Found) -> None:
        self.functions |= other.functions
        self.classes |= other.classes
        self.aliases |= other.aliases
        self.namespaces |= other.namespaces
        self.variables |= other.variables
        self.foreign = self.foreign or other.foreign

    def entities(self) -> set[tuple[str, str]]:
        """The types and namespaces found — what a name before `::` or naming a type can mean."""
        found = {("class", c) for c in self.classes} | {("namespace", n) for n in self.namespaces}
        return found | {("alias", f"{ns}\0{name}\0{path}") for ns, name, path in self.aliases}


_FOREIGN_ENTITY = ("foreign", "")


@dataclass(frozen=True, slots=True)
class _Value:
    """The static type of an expression, as far as the source writes it."""

    kind: str
    """class | fundamental | foreign | lambda | braced."""
    cls: str = ""
    pointer: int = 0
    smart: bool = False
    args: tuple[_Value | None, ...] = ()


_FUNDAMENTAL_VALUE = _Value("fundamental")
_FOREIGN_VALUE = _Value("foreign")


class CppNames:
    """Names, classes and call edges across the C++ files of one pass."""

    def __init__(
        self, project_id: str, project_path: Path, analyses: Sequence[CFamilyAnalysis],
        project_files: Collection[str] = (),
    ) -> None:
        """`project_files`: every C++ file of the project (L1 `file_fqns`) — where an include is found."""
        self._pid = project_id
        self._root = project_path
        self._analyses = {analysis.file_path: analysis for analysis in analyses}
        self._files: dict[str, CppFileFacts] = {}
        self._others: dict[str, CppFileFacts | None] = {}
        self._declared_in: dict[tuple[str, str], set[str]] = defaultdict(set)
        self._classes: dict[str, _Class] = {}
        self._prototypes: dict[tuple[str, str], list[_Overload]] = defaultdict(list)
        self._defined: dict[tuple[str, str], list[_FreeDefinition]] = defaultdict(list)
        self._macros: set[str] = set()
        self._directives: dict[str, list[_Directive]] = defaultdict(list)
        """Directives by the namespace they are written in."""
        for analysis in analyses:
            facts = CppFileFacts(analysis)
            self._files[facts.path] = facts
            self._index(facts)
        self._units = TranslationUnits(
            project_path, self._files, lambda path: facts.includes if (facts := self._facts(path)) else None,
            project_files,
        )
        self._unit_sets: dict[str, frozenset[str]] = {}
        self._functions: set[str] = set()
        self._interned: dict[tuple[str, tuple[ScopeEntry, ...]], str] = {}
        self._level_cache: dict[tuple[object, ...], list[_Found]] = {}
        self._nominated_cache: dict[_Directive, tuple[str, bool]] = {}
        self._bases_cache: dict[str, list[tuple[str, bool]]] = {}
        self._resolving: set[tuple[str, str, str]] = set()
        self._nominating: set[_Directive] = set()
        self._following: set[tuple[str, str]] = set()
        """Aliases and using-declarations being resolved: one that names itself resolves to nothing."""

    # -- files ---------------------------------------------------------------------------------

    def _index(self, facts: CppFileFacts) -> None:
        for key in facts.names:
            self._declared_in[key].add(facts.path)
        for key, prototypes in facts.prototypes.items():
            self._prototypes[key].extend(prototypes)
        for key, definitions in facts.definitions.items():
            self._defined[key].extend(definitions)
        for directive in facts.directives:
            self._directives[directive.namespace].append(directive)
        self._macros |= facts.macros
        for cls in facts.classes:
            self._add_class(cls)

    def _add_class(self, cls: _Class) -> None:
        known = self._classes.get(cls.dotted)
        if known is None:
            self._classes[cls.dotted] = cls
            return
        # One class written in several files (two programs, an #ifdef): one node, every part's members.
        for name, overloads in cls.methods.items():
            known.methods.setdefault(name, []).extend(overloads)
        for name, overloads in cls.special.items():
            known.special.setdefault(name, []).extend(overloads)
        known.usings |= cls.usings
        known.friends |= cls.friends
        known.fields.update({k: v for k, v in cls.fields.items() if k not in known.fields})
        known.types.update({k: v for k, v in cls.types.items() if k not in known.types})

    def _facts(self, path: str) -> CppFileFacts | None:
        if path in self._files:
            return self._files[path]
        if path not in self._others:
            try:
                source = (self._root / path).read_bytes()
            except OSError:
                self._others[path] = None
            else:
                analysis = analyze_cfamily_file(
                    source, lang="cpp", layer="cpp", project_id=self._pid, file_fqn="", file_path_str=path,
                    base_scope="",
                )
                facts = CppFileFacts(analysis)
                self._others[path] = facts
                self._index(facts)
        return self._others[path]

    def _unit(self, path: str) -> frozenset[str]:
        unit = self._unit_sets.get(path)
        if unit is None:
            unit = frozenset(self._units.unit(path))
            self._unit_sets[path] = unit
        return unit

    # -- naming what C++ names by a qualified name ----------------------------------------------

    def name_qualified(self) -> None:
        """Give each qualified record and definition (`struct Widget::Impl`, `void Cart::add`) its node:
        a class's member, or a namespace's function."""
        pending = [(path, decl, ns) for path, a in self._analyses.items() for decl, ns in a.qualified_records]
        while pending:
            left = []
            for path, decl, namespace in pending:
                name = decl.child_by_field_name("name")
                qualifier, absolute, last = qualified_parts(name) if name is not None else (None, False, None)
                owner = self._owner(path, namespace, qualifier, absolute, decl.start_byte) if qualifier else None
                leaf = _segment(last) if last is not None else None
                if isinstance(owner, _Class) and leaf:
                    analysis = self._analyses[path]
                    before = len(analysis.records)
                    analysis.add_record(decl, f"{owner.dotted}.{leaf}", owner.namespace, owner.dotted)
                    for record in analysis.records[before:]:
                        added = self._files[path].add_class(record)
                        if added is not None:
                            self._add_class(added)
                else:
                    left.append((path, decl, namespace))
            if len(left) == len(pending):
                break  # an owner no record names: the record keeps no node, as before
            pending = left
        for path, analysis in self._analyses.items():
            owners = [(fn, namespace, self._definition_owner(path, fn, namespace))
                      for fn, namespace in analysis.qualified_definitions]
            # Functions the file defines through a namespace qualifier: one overload set per name.
            free = [(fn, owner) for fn, _, owner in owners if isinstance(owner, str)]
            names = overload_names([
                (_join(owner, _function_name(fn)), cpp_parameter_types(_declared_function(fn) or fn))
                for fn, owner in free
            ])
            free_dotted = {fn.id: dotted for (fn, _), dotted in zip(free, names, strict=True)}
            for fn, namespace, owner in owners:
                self._name_definition(path, analysis, fn, namespace, owner, free_dotted)
        # Classes named here are bases and nested types of classes resolved before them.
        self._bases_cache.clear()
        self._level_cache.clear()

    def _definition_owner(self, path: str, fn: Node, namespace: str) -> _Class | str | None:
        declarator = _declared_function(fn)
        target = declarator.child_by_field_name("declarator") if declarator is not None else None
        if declarator is None or target is None:
            return None
        qualifier, absolute, _ = qualified_parts(target)
        return self._owner(path, namespace, qualifier, absolute, fn.start_byte) if qualifier else None

    def _name_definition(
        self, path: str, analysis: CFamilyAnalysis, fn: Node, namespace: str, owner: _Class | str | None,
        free_dotted: dict[int, str],
    ) -> None:
        declarator = _declared_function(fn)
        target = declarator.child_by_field_name("declarator") if declarator is not None else None
        if declarator is None or target is None:
            return
        qualifier, absolute, last = qualified_parts(target)
        name = _segment(last) if last is not None else None
        if not qualifier or not name:
            return
        if isinstance(owner, _Class):
            pool = owner.special if name == owner.dotted.rsplit(".", 1)[-1] or name.startswith("~") else owner.methods
            types = cpp_parameter_types(declarator)
            local = _declared_local(pool.get(name, []), name, types)
            analysis.add_definition(fn, f"{owner.dotted}.{local}", owner.namespace, owner.dotted, defines=True)
            if all(o.local != local for o in pool.get(name, [])):
                pool.setdefault(name, []).append(_overload(local, declarator))
        elif isinstance(owner, str):
            dotted = free_dotted.get(fn.id, _join(owner, name))
            analysis.add_definition(fn, dotted, owner, None, defines=True)
            key = (owner, name)
            _, types, counts, least = _overload(dotted, declarator)
            self._defined[key].append(_FreeDefinition(path, dotted, types, counts, least, _has_storage(fn, "static")))
            self._declared_in[key].add(path)
            self._files[path].names[key].add("function")
        else:
            # A qualifier no declaration of the project answers: named as written.
            written = _join(namespace, ".".join(qualifier)) if not absolute else ".".join(qualifier)
            analysis.add_definition(fn, _join(written, name), written, None, defines=True)

    def _owner(
        self, path: str, namespace: str, qualifier: tuple[str, ...], absolute: bool, offset: int,
    ) -> _Class | str | None:
        """What a qualifier of a declaration names: a class, a namespace (its dotted name), or None.
        The unit's declarations first, then — a header the include rules did not find — the
        project's, innermost namespace first."""
        entity = self._qualifier(_Scope(path, namespace, offset=offset), qualifier, absolute)
        if entity is not None and entity[0] == "class" and entity[1] in self._classes:
            return self._classes[entity[1]]
        if entity is not None and entity[0] == "namespace":
            return entity[1]
        for level in [""] if absolute else _chain(namespace):
            dotted = _join(level, ".".join(qualifier))
            if dotted in self._classes:
                return self._classes[dotted]
            if self._is_namespace_anywhere(dotted):
                return dotted
        return None

    def _is_namespace_anywhere(self, dotted: str) -> bool:
        parent, _, name = dotted.rpartition(".")
        return any("namespace" in self._file(p).names.get((parent, name), ()) for p in self._declared_in.get(
            (parent, name), (),
        ))

    def _file(self, path: str) -> CppFileFacts:
        facts = self._facts(path)
        assert facts is not None  # every path in `_declared_in` was read
        return facts

    # -- declarations visible in a unit ---------------------------------------------------------

    def _declared(self, path: str, namespace: str, name: str, found: _Found, depth: int = 0) -> None:
        """What the unit of `path` declares `name` as in `namespace`, its inline namespaces included."""
        if depth > _MAX_DEPTH:
            return
        unit = self._unit(path)
        key = (namespace, name)
        for file_path in self._declared_in.get(key, ()):
            if file_path not in unit:
                continue
            facts = self._file(file_path)
            for kind in facts.names.get(key, ()):
                if kind == "function":
                    found.functions.add(key)
                elif kind == "class":
                    found.classes.add(_join(namespace, name))
                elif kind == "alias":
                    found.aliases.add((namespace, name, file_path))
                elif kind == "variable":
                    found.variables.add((namespace, name, file_path))
                elif kind == "namespace":
                    found.namespaces.add(_join(namespace, name))
                elif kind in ("ns_alias", "using"):
                    guard = (file_path, namespace, name)
                    if guard in self._resolving:
                        continue
                    self._resolving.add(guard)
                    try:
                        self._declared_through(facts, file_path, key, kind, found)
                    finally:
                        self._resolving.discard(guard)
        for inline in self._inline_namespaces(path, namespace):
            self._declared(path, inline, name, found, depth + 1)
        if _is_std(namespace):
            found.foreign = True

    def _declared_through(
        self, facts: CppFileFacts, file_path: str, key: tuple[str, str], kind: str, found: _Found,
    ) -> None:
        """What a namespace alias or a using-declaration of the file makes `key` mean."""
        namespace, name = key
        if kind == "ns_alias":
            parts, absolute = facts.ns_aliases[key]
            target = self._qualifier(_Scope(file_path, namespace), parts, absolute)
            if target is not None and target[0] == "namespace":
                found.namespaces.add(target[1])
            else:
                found.foreign = True
            return
        for qualifier, absolute in facts.usings.get(key, ()):
            found.merge(self._qualified_member(_Scope(file_path, namespace), qualifier, absolute, name))

    def _inline_namespaces(self, path: str, namespace: str) -> list[str]:
        unit = self._unit(path)
        found: list[str] = []
        for file_path in unit:
            facts = self._facts(file_path)
            if facts is None:
                continue
            found.extend(ns for ns in facts.inline_namespaces if ns.rpartition(".")[0] == namespace)
        return sorted(set(found))

    def _opens(self, path: str, namespace: str) -> bool:
        """Whether a project file of the unit opens `namespace`."""
        if not namespace:
            return True
        parent, _, name = namespace.rpartition(".")
        unit = self._unit(path)
        return any(
            file_path in unit and "namespace" in self._file(file_path).names.get((parent, name), ())
            for file_path in self._declared_in.get((parent, name), ())
        )

    # -- using directives ------------------------------------------------------------------------

    def _applicable(self, scope: _Scope) -> tuple[_Directive, ...]:
        unit = self._unit(scope.path)
        found: list[_Directive] = []
        for level in _chain(scope.namespace):
            for directive in self._directives.get(level, ()):
                if directive.path not in unit:
                    continue
                if directive.path == scope.path and directive.offset >= scope.offset:
                    continue
                found.append(directive)
        return (*found, *scope.block)

    def _nominated(self, directive: _Directive) -> tuple[str, bool]:
        """The namespace a directive nominates, and whether it is open to library declarations."""
        cached = self._nominated_cache.get(directive)
        if cached is not None:
            return cached
        if directive in self._nominating:
            return ".".join(directive.parts), True  # its own name's lookup reached it: nothing to add
        self._nominating.add(directive)
        try:
            scope = _Scope(directive.path, directive.namespace, offset=directive.offset)
            entity = self._qualifier(scope, directive.parts, directive.absolute)
        finally:
            self._nominating.discard(directive)
        if entity is not None and entity[0] == "namespace" and not _is_std(entity[1]):
            cached = (entity[1], False)
        else:
            cached = (".".join(directive.parts), True)
        self._nominated_cache[directive] = cached
        return cached

    def _appearing(self, scope: _Scope, directives: tuple[_Directive, ...]) -> dict[str, list[tuple[str, bool]]]:
        """Namespace level -> the namespaces whose members the directives make appear there."""
        appearing: dict[str, list[tuple[str, bool]]] = defaultdict(list)
        unit = self._unit(scope.path)
        for directive in directives:
            seen: set[str] = set()
            queue = [self._nominated(directive)]
            while queue:
                nominated, foreign = queue.pop()
                if nominated in seen:
                    continue
                seen.add(nominated)
                level = "" if foreign else _common(directive.namespace, nominated)
                appearing[level].append((nominated, foreign))
                if not foreign:
                    queue.extend(
                        self._nominated(inner) for inner in self._directives.get(nominated, ()) if inner.path in unit
                    )
        return appearing

    # -- unqualified lookup ----------------------------------------------------------------------

    def _levels(self, scope: _Scope, name: str) -> list[_Found]:
        """What `name` finds at each namespace level of an unqualified lookup from `scope`, innermost
        first: the level's declarations and those the applicable using directives make appear there."""
        directives = self._applicable(scope)
        key = (scope.path, scope.namespace, name, directives)
        cached = self._level_cache.get(key)
        if cached is None:
            appearing = self._appearing(scope, directives) if directives else {}
            cached = []
            for level in _chain(scope.namespace):
                found = _Found()
                self._declared(scope.path, level, name, found)
                for nominated, foreign in appearing.get(level, ()):
                    if foreign:
                        found.foreign = True
                    else:
                        self._declared(scope.path, nominated, name, found)
                cached.append(found)
            self._level_cache[key] = cached
        return cached

    def _unqualified(self, scope: _Scope, name: str) -> _Found:
        """Unqualified lookup of `name` through the namespaces (after the classes): the first level
        that declares it."""
        return next((found for found in self._levels(scope, name) if found), _Found())

    def _qualified_member(self, scope: _Scope, qualifier: tuple[str, ...], absolute: bool, name: str) -> _Found:
        """What `Q::name` finds: in a class, its nested types (a member is looked up by the core); in a
        namespace, its declarations, else those of the namespaces its directives nominate."""
        entity = self._qualifier(scope, qualifier, absolute) if qualifier or absolute else ("namespace", "")
        found = _Found()
        if entity is None:
            return found
        if entity[0] == "namespace":
            return self._in_namespace(scope.path, entity[1], name)
        if entity[0] == "class":
            nested = self._nested_type(entity[1], name)
            if nested is not None and nested[0] == "class":
                found.classes.add(nested[1])
            elif nested is not None:
                found.foreign = True
            return found
        found.foreign = True
        return found

    def _in_namespace(self, path: str, namespace: str, name: str) -> _Found:
        found = _Found()
        self._declared(path, namespace, name, found)
        if found:
            return found
        unit = self._unit(path)
        seen = {namespace}
        queue = [d for d in self._directives.get(namespace, ()) if d.path in unit]
        while queue:
            directive = queue.pop()
            nominated, foreign = self._nominated(directive)
            if nominated in seen:
                continue
            seen.add(nominated)
            if foreign:
                found.foreign = True
                continue
            self._declared(path, nominated, name, found)
            queue.extend(d for d in self._directives.get(nominated, ()) if d.path in unit)
        if not found and not self._opens(path, namespace):
            found.foreign = True
        return found

    # -- types and namespaces --------------------------------------------------------------------

    def _qualifier(self, scope: _Scope, parts: tuple[str, ...], absolute: bool) -> tuple[str, str] | None:
        """What a name made of `parts` means as a type or a namespace: ("class", dotted), ("namespace",
        dotted), ("alias", key), _FOREIGN_ENTITY; None when it depends on a template parameter or is
        ambiguous."""
        if not parts:
            return ("namespace", "") if absolute else None
        if absolute:
            entity = self._entity(self._in_namespace(scope.path, "", parts[0]))
        else:
            entity = self._type_or_namespace(scope, parts[0])
        for part in parts[1:]:
            entity = self._follow(entity)
            if entity is None or entity == _FOREIGN_ENTITY:
                return entity
            if entity[0] == "namespace":
                entity = self._entity(self._in_namespace(scope.path, entity[1], part))
            elif entity[0] == "class":
                owner = self._classes.get(entity[1])
                entity = self._nested_type(entity[1], part)
                if entity is None:
                    # Not a type of the class: a library base may declare it; otherwise nothing does.
                    return _FOREIGN_ENTITY if owner is None or self._unknown_bases(owner) else None
            else:
                return _FOREIGN_ENTITY
        return entity

    def _entity(self, found: _Found) -> tuple[str, str] | None:
        entities = found.entities()
        return self._single(entities) if entities else _FOREIGN_ENTITY

    def _single(self, entities: set[tuple[str, str]]) -> tuple[str, str] | None:
        """The one type or namespace several declarations name — `typedef struct X X;` beside `struct X` —
        or None when they name different ones."""
        if len(entities) == 1:
            return next(iter(entities))
        named = {followed for entity in entities if (followed := self._follow(entity)) is not None}
        return next(iter(named)) if len(named) == 1 else None

    def _type_or_namespace(self, scope: _Scope, name: str) -> tuple[str, str] | None:
        if name in scope.template_params:
            return None
        for cls in scope.classes:
            nested = self._nested_type(cls, name)
            if nested is not None:
                return nested
        for found in self._levels(scope, name):
            entities = found.entities()
            if entities:
                return self._single(entities)
            if found.foreign and not found.functions and not found.variables:
                return _FOREIGN_ENTITY
        return _FOREIGN_ENTITY

    def _nested_type(self, dotted: str, name: str) -> tuple[str, str] | None:
        """A type member of a class or of its project bases, breadth first."""
        level = [dotted]
        seen: set[str] = set()
        while level:
            found: set[tuple[str, str]] = set()
            following: list[str] = []
            for current in level:
                cls = self._classes.get(current)
                if cls is None or current in seen:
                    continue
                seen.add(current)
                if name in cls.types:
                    written = cls.types[name]
                    if written is None:
                        target = cls.dotted if name == cls.dotted.rsplit(".", 1)[-1] else f"{cls.dotted}.{name}"
                        found.add(("class", target) if target in self._classes else _FOREIGN_ENTITY)
                    else:
                        found.add(("member_alias", f"{cls.dotted}\0{name}"))
                    continue
                following.extend(base for base, _ in self._bases(cls))
            if found:
                return next(iter(found)) if len(found) == 1 else None
            level = following
        return None

    def _follow(self, entity: tuple[str, str] | None, depth: int = 0) -> tuple[str, str] | None:
        """An alias replaced by what it names."""
        if entity is None or depth > _MAX_DEPTH or entity[0] not in ("alias", "member_alias"):
            return entity
        value = self._alias_value(entity, depth)
        if value is None:
            return None
        if value.kind == "class" and not value.pointer and not value.smart:
            return "class", value.cls
        return _FOREIGN_ENTITY if value.kind == "foreign" else None

    def _alias_value(self, entity: tuple[str, str], depth: int) -> _Value | None:
        if entity in self._following:
            return None  # an alias whose own lookup reaches it: `typedef struct X X;` names the struct
        self._following.add(entity)
        try:
            return self._alias_target(entity, depth)
        finally:
            self._following.discard(entity)

    def _alias_target(self, entity: tuple[str, str], depth: int) -> _Value | None:
        if entity[0] == "alias":
            namespace, name, path = entity[1].split("\0")
            written = self._file(path).aliases.get((namespace, name))
            scope = _Scope(path, namespace)
        else:
            dotted, name = entity[1].split("\0")
            cls = self._classes[dotted]
            written = cls.types.get(name)
            scope = self._class_scope(cls)
        return self._value_of_type(scope, written, depth + 1) if written is not None else None

    def _bases(self, cls: _Class) -> list[tuple[str, bool]]:
        """The project classes `cls` derives from (dotted), each with whether it depends on a template
        parameter of `cls`."""
        cached = self._bases_cache.get(cls.dotted)
        if cached is not None:
            return cached
        self._bases_cache[cls.dotted] = []  # a class deriving from itself through an alias ends here
        scope = _Scope(cls.path, cls.namespace, self._chain_of(cls.enclosing), self._params(cls), cls.offset)
        found: list[tuple[str, bool]] = []
        for index, written in enumerate(cls.bases):
            entity = self._follow(self._qualifier(scope, written.parts, written.absolute))
            if entity is not None and entity[0] == "class" and entity[1] in self._classes and entity[1] != cls.dotted:
                found.append((entity[1], index in cls.dependent_bases))
        self._bases_cache[cls.dotted] = found
        return found

    def _params(self, cls: _Class) -> frozenset[str]:
        """The template parameters in scope in a class: its own and its enclosing classes'."""
        params = cls.template_params
        for dotted in self._chain_of(cls.enclosing):
            params |= self._classes[dotted].template_params
        return params

    def _unknown_bases(self, cls: _Class) -> bool:
        """A base is not project code, or depends on a template parameter: it may declare any name."""
        return len(cls.bases) != len([b for b, dependent in self._bases(cls) if not dependent])

    def _chain_of(self, dotted: str | None) -> tuple[str, ...]:
        chain: list[str] = []
        while dotted is not None and dotted in self._classes and dotted not in chain:
            chain.append(dotted)
            dotted = self._classes[dotted].enclosing
        return tuple(chain)

    def _class_scope(self, cls: _Class) -> _Scope:
        return _Scope(cls.path, cls.namespace, self._chain_of(cls.dotted), self._params(cls), cls.offset)

    def _is_std_name(self, scope: _Scope, written: _Type, names: frozenset[str] | dict[str, str]) -> str | None:
        """The standard-library name a type or function name denotes (`unique_ptr`), when it does."""
        if not written.parts or written.parts[-1] not in names:
            return None
        head = written.parts[:-1]
        if head == ("std",):
            return written.parts[-1]
        if head:
            return None
        name = written.parts[0]
        found = self._unqualified(scope, name)
        if found.classes or found.aliases or found.functions or found.variables:
            return None
        return name if found.foreign else None

    # -- values ----------------------------------------------------------------------------------

    def _value_of_type(self, scope: _Scope, written: _Type | None, depth: int = 0) -> _Value | None:
        if written is None or depth > _MAX_DEPTH:
            return None
        if written.kind == _FUNDAMENTAL:
            return _FUNDAMENTAL_VALUE
        if written.kind != _NAME:
            return None
        smart = self._is_std_name(scope, written, _SMART_POINTERS)
        if smart is not None:
            inner = self._value_of_type(scope, written.args[0], depth + 1) if written.args else None
            if inner is not None and inner.kind == "class" and not inner.pointer and not inner.smart:
                return _Value("class", inner.cls, written.pointer, smart=True)
            return _Value("foreign", pointer=written.pointer)
        entity = self._qualifier(scope, written.parts, written.absolute)
        if entity is not None and entity[0] in ("alias", "member_alias"):
            value = self._alias_value(entity, depth)
            if value is None:
                return None
            return _Value(value.kind, value.cls, value.pointer + written.pointer, value.smart, value.args)
        if entity is None:
            return None
        if entity[0] == "class" and entity[1] in self._classes:
            args = tuple(self._value_of_type(scope, a, depth + 1) for a in written.args)
            return _Value("class", entity[1], written.pointer, args=args)
        if entity[0] == "namespace":
            return None
        return _Value("foreign", pointer=written.pointer)

    def _field(self, dotted: str, name: str) -> tuple[_Type, _Scope] | None | bool:
        """A data member `name` of a class or its project bases: its type and where it is written;
        True when a base the project does not contain may declare it; None when nothing does."""
        level = [dotted]
        seen: set[str] = set()
        unknown = False
        while level:
            following: list[str] = []
            for current in level:
                cls = self._classes.get(current)
                if cls is None or current in seen:
                    continue
                seen.add(current)
                if name in cls.fields:
                    return cls.fields[name], self._class_scope(cls)
                if name in cls.methods or name in cls.types or name in cls.usings:
                    return None
                unknown = unknown or self._unknown_bases(cls)
                following.extend(base for base, dependent in self._bases(cls) if not dependent)
            level = following
        return True if unknown else None

    def _member_kind(self, dotted: str, name: str) -> str | None:
        """What `name` first names in a class's hierarchy: method, nodeless (a method with no node in
        this pass), field, type, ambiguous; None when no project class of it declares the name."""
        level = [dotted]
        seen: set[str] = set()
        while level:
            kinds: set[str] = set()
            following: list[str] = []
            for current in level:
                cls = self._classes.get(current)
                if cls is None or current in seen:
                    continue
                seen.add(current)
                if name in cls.methods or name in cls.usings:
                    has_node = name in cls.usings or any(
                        self._fqn(f"{current}.{o.local}") in self._functions for o in cls.methods.get(name, ())
                    )
                    kinds.add("method" if has_node else "nodeless")
                elif name in cls.fields:
                    kinds.add("field")
                elif name in cls.types:
                    kinds.add("type")
                else:
                    following.extend(base for base, dependent in self._bases(cls) if not dependent)
            if kinds:
                return next(iter(kinds)) if len(kinds) == 1 else "ambiguous"
            level = following
        return None

    # -- inheritance -----------------------------------------------------------------------------

    def inheritance_edges(self) -> list[EdgeData]:
        edges: list[EdgeData] = []
        for dotted, cls in self._classes.items():
            if cls.path not in self._files:
                continue
            for base, _ in self._bases(cls):
                edges.append(EdgeData(self._class_fqn(dotted), self._class_fqn(base), "INHERITS"))
        return edges

    def _class_fqn(self, dotted: str) -> str:
        return f"{self._pid}::cpp_class/{dotted}"

    def _fqn(self, dotted: str) -> str:
        return f"{self._pid}::cpp_function/{dotted}"

    # -- calls -----------------------------------------------------------------------------------

    def resolve_calls(self, functions: set[str]) -> CallResolution:
        self._functions = functions
        classes: dict[str, ClassInfo] = {}
        for dotted, cls in self._classes.items():
            bases = self._bases(cls)
            unknown = self._unknown_bases(cls)
            methods: dict[str, tuple[MethodInfo, ...]] = {}
            for name, overloads in cls.methods.items():
                live = tuple(
                    method for method in _overloads(
                        (self._fqn(f"{dotted}.{o.local}"), o.counts, o.least) for o in overloads
                    ) if method.fqn in functions
                )
                if live:
                    methods[name] = live
            classes[self._class_fqn(dotted)] = ClassInfo(
                fqn=self._class_fqn(dotted),
                methods=methods,
                superclasses=tuple(self._class_fqn(base) for base, dependent in bases if not dependent),
                has_unknown_base=unknown,
                unknown_superclass=unknown,
                enclosing=self._class_fqn(cls.enclosing) if cls.enclosing in self._classes else None,
            )
        scopes: dict[str, dict[str, list[ScopeEntry]]] = {
            "#no_declaration": {ANY_NAME: [Foreign("no_declaration")]},
            "#ambiguous": {ANY_NAME: [Foreign("ambiguous")]},
            "#macro": {ANY_NAME: [MACRO]},
            "#library": {ANY_NAME: [EXTERNAL]},
            "#unparsed": {ANY_NAME: [Foreign("unparsed")]},
        }
        index = CallIndex(classes=classes, scopes=scopes)
        sites: list[CallSite] = []
        for path, analysis in self._analyses.items():
            for definition in analysis.definitions:
                caller = analysis.function_fqn(definition.dotted)
                if caller in functions:
                    sites.extend(_BodyReader(self, path, definition, caller, index, scopes).sites())
        return resolve_calls(sites, index)

    def entries(self, scope: _Scope, name: str, found: _Found, adl: _Found | None) -> list[ScopeEntry]:
        """The candidates a namespace lookup and argument-dependent lookup leave for a call."""
        unit = self._unit(scope.path)
        entries: list[ScopeEntry] = []
        functions = set(found.functions) | (adl.functions if adl is not None else set())
        for namespace, function in sorted(functions):
            linked = self._linked((namespace, function), unit)
            entries.extend(linked or (EXTERNAL,))
        if found.variables and found.functions:
            entries.append(Foreign("ambiguous"))
        if found.foreign or (adl is not None and adl.foreign):
            entries.append(EXTERNAL)
        return entries

    def _linked(self, key: tuple[str, str], unit: frozenset[str]) -> tuple[MethodInfo, ...]:
        """The functions of a namespace-scope name a call in `unit` reaches: every definition with external
        linkage and the unit's own internal ones, one per node. A declaration adds the argument counts
        its default arguments allow to the definition with its parameter types (to the only one, when
        none matches them)."""
        found: dict[str, tuple[frozenset[int], int | None]] = {}
        by_types: dict[tuple[str, ...], set[str]] = defaultdict(set)
        for definition in self._defined.get(key, ()):
            fqn = self._fqn(definition.dotted)
            if fqn in self._functions and (definition.path in unit or not definition.internal):
                found[fqn] = _joined(found.get(fqn), definition.counts, definition.least)
                by_types[definition.types].add(fqn)
        for prototype in self._prototypes.get(key, ()):
            matches = by_types.get(prototype.types) or (set(found) if len(found) == 1 else set())
            if len(matches) == 1:
                fqn = next(iter(matches))
                found[fqn] = _joined(found[fqn], prototype.counts, prototype.least)
        return tuple(MethodInfo(fqn=fqn, arities=counts, variadic_min=least) for fqn, (counts, least) in found.items())

    def scope_key(
        self, name: str, entries: Sequence[ScopeEntry], scopes: dict[str, dict[str, list[ScopeEntry]]],
    ) -> str:
        frozen = tuple(dict.fromkeys(entries))
        key = self._interned.get((name, frozen))
        if key is None:
            key = f"#{len(self._interned)}"
            self._interned[(name, frozen)] = key
            scopes[key] = {name: list(frozen)}
        return key

    def adl(self, scope: _Scope, name: str, values: list[_Value | None]) -> _Found:
        """What argument-dependent lookup adds for a call with arguments of these types."""
        found = _Found()
        namespaces: set[str] = set()
        classes: set[str] = set()
        for value in values:
            if value is None:
                found.foreign = True
            elif value.kind == "lambda":
                namespaces.add(scope.namespace)
            elif value.kind == "class":
                if value.smart:
                    found.foreign = True
                self._associated(value, namespaces, classes, found, 0)
            elif value.kind == "foreign":
                found.foreign = True
        for namespace in sorted(namespaces):
            if _is_std(namespace):
                found.foreign = True
                continue
            own = _Found()
            self._declared(scope.path, namespace, name, own)
            found.functions |= own.functions
            found.foreign = found.foreign or own.foreign
        if any(name in self._classes[c].friends for c in classes if c in self._classes):
            found.foreign = True
        return found

    def _associated(self, value: _Value, namespaces: set[str], classes: set[str], found: _Found, depth: int) -> None:
        if depth > _MAX_DEPTH:
            found.foreign = True
            return
        chain = [value.cls]
        while chain:
            dotted = chain.pop()
            cls = self._classes.get(dotted)
            if cls is None or dotted in classes:
                continue
            classes.add(dotted)
            namespaces.add(cls.namespace)
            if self._unknown_bases(cls):
                found.foreign = True
            chain.extend(base for base, _ in self._bases(cls))
            if cls.enclosing is not None:
                chain.append(cls.enclosing)
        for arg in value.args:
            if arg is None or arg.kind == "foreign":
                found.foreign = True
            elif arg.kind == "class":
                self._associated(arg, namespaces, classes, found, depth + 1)

    @property
    def macros(self) -> set[str]:
        return self._macros


# ---------------------------------------------------------------------------------------------
# One function body
# ---------------------------------------------------------------------------------------------


class _BodyReader:
    """The call sites of one function definition, with what C++ names at each."""

    def __init__(
        self, names: CppNames, path: str, definition: Definition, caller: str, index: CallIndex,
        scopes: dict[str, dict[str, list[ScopeEntry]]],
    ) -> None:
        self._names = names
        self._path = path
        self._definition = definition
        self._caller = caller
        self._index = index
        self._scopes = scopes
        owner = names._classes.get(definition.owner) if definition.owner is not None else None
        self._owner = owner
        params = _template_params(definition.node) | (names._params(owner) if owner is not None else frozenset())
        self._base = _Scope(
            path, owner.namespace if owner is not None else definition.namespace,
            names._chain_of(owner.dotted) if owner is not None else (), params,
        )
        self._locals: dict[str, list[_Type | Node | None]] = defaultdict(list)
        self._block: list[_Directive] = []
        self._block_usings: dict[str, list[tuple[tuple[str, ...], bool, int]]] = defaultdict(list)
        self._calls: list[Node] = []

    def sites(self) -> list[CallSite]:
        fn = self._definition.node
        if fn.start_byte >= self._names._file(self._path).unsound_from:
            # After a break in the file's braces the caller's own scope may be misread: its calls are
            # counted and none is resolved.
            return [
                self._reason(_segment(call.child_by_field_name("function") or call) or "", 0, call.start_point[0] + 1,
                             "unparsed")
                for call in self._collect(fn)
            ]
        declarator = _declared_function(fn)
        self._parameters(declarator.child_by_field_name("parameters") if declarator is not None else None)
        self._collect(fn)
        return [site for call in self._calls if (site := self._site(call)) is not None]

    def _collect(self, fn: Node) -> list[Node]:
        """Read the body — its locals, block directives and calls — and return the calls."""
        for child in fn.named_children:
            if child.type in ("compound_statement", "field_initializer_list", "try_statement"):
                self._read(child)
        return self._calls

    # -- what the body declares ----------------------------------------------------------------

    def _read(self, root: Node) -> None:
        stack = [root]
        while stack:
            node = stack.pop()
            kind = node.type
            if kind == "call_expression":
                self._calls.append(node)
            elif kind == "declaration":
                self._declaration(node)
            elif kind == "for_range_loop":
                self._local(node.child_by_field_name("declarator"), node.child_by_field_name("type"), None)
            elif kind == "lambda_expression":
                declarator = node.child_by_field_name("declarator")
                self._parameters(declarator.child_by_field_name("parameters") if declarator is not None else None)
            elif kind == "catch_clause":
                self._parameters(node.child_by_field_name("parameters"))
            elif kind == "lambda_capture_initializer":
                name = node.child_by_field_name("left")
                if name is not None:
                    self._locals[node_text(name)].append(node.child_by_field_name("right"))
            elif kind == "structured_binding_declarator":
                for name in node.named_children:
                    if name.type == "identifier":
                        self._locals[node_text(name)].append(None)
            elif kind == "using_declaration":
                directive = read_directive(node, self._path, self._base.namespace)
                if directive is not None:
                    self._block.append(directive)
                else:
                    target = next((c for c in node.named_children if c.type == "qualified_identifier"), None)
                    if target is not None:
                        qualifier, absolute, last = qualified_parts(target)
                        name = _segment(last) if last is not None else None
                        if qualifier is not None and name:
                            self._block_usings[name].append((qualifier, absolute, node.start_byte))
            if kind in _BLOCK_STOPS and node is not root:
                continue
            stack.extend(reversed(_live_children(node)))

    def _parameters(self, parameters: Node | None) -> None:
        for parameter in parameters.named_children if parameters is not None else ():
            if parameter.type in ("parameter_declaration", "optional_parameter_declaration"):
                self._local(parameter.child_by_field_name("declarator"), parameter.child_by_field_name("type"), None)
            elif parameter.type == "variadic_parameter_declaration":
                declarator = parameter.child_by_field_name("declarator")
                name = _declarator_name(declarator) if declarator is not None else None
                if name is not None:
                    self._locals[name].append(None)

    def _declaration(self, node: Node) -> None:
        type_node = node.child_by_field_name("type")
        for declarator in node.children_by_field_name("declarator"):
            function = _function_declarator(declarator)
            if function is not None:
                if function is declarator and _built_from_names(function):
                    self._local(function.child_by_field_name("declarator"), type_node, None)
                continue  # otherwise a block-scope function declaration: it names the namespace's function
            value = node.child_by_field_name("value")
            if value is None and declarator.type == "init_declarator":
                value = declarator.child_by_field_name("value")
            self._local(declarator, type_node, value)

    def _local(self, declarator: Node | None, type_node: Node | None, value: Node | None) -> None:
        if declarator is None:
            return
        if declarator.type == "structured_binding_declarator" or any(
            c.type == "structured_binding_declarator" for c in declarator.named_children
        ):
            return  # read as a node of its own
        name = _declarator_name(declarator)
        if name is None:
            return
        written = _type(type_node, declarator)
        if written.kind == _AUTO:
            self._locals[name].append(value if value is not None and value.type not in (
                "argument_list", "initializer_list",
            ) else None)
        else:
            self._locals[name].append(written)

    # -- sites ---------------------------------------------------------------------------------

    def _scope(self, offset: int) -> _Scope:
        block = tuple(d for d in self._block if d.offset < offset)
        base = self._base
        return _Scope(base.path, base.namespace, base.classes, base.template_params, offset, block)

    def _site(self, call: Node) -> CallSite | None:
        callee = call.child_by_field_name("function")
        arguments = call.child_by_field_name("arguments")
        args = [a for a in arguments.named_children if a.type != "comment"] if arguments is not None else []
        line = call.start_point[0] + 1
        scope = self._scope(call.start_byte)
        if callee is None:
            return self._unknown("", len(args), line)
        kind = callee.type
        if kind in ("identifier", "template_function"):
            name = _segment(callee) or ""
            if name in _CASTS and kind == "template_function" or name in _OPERATOR_CALLS:
                return None
            site = self._simple(scope, name, args, line)
        elif kind == "qualified_identifier":
            qualifier, absolute, last = qualified_parts(callee)
            name = _segment(last) if last is not None else None
            if qualifier is None or not name:
                return self._unknown(name or "", len(args), line)
            if name.startswith("~"):
                return None
            site = self._qualified(scope, qualifier, absolute, name, args, line)
        elif kind == "field_expression":
            site = self._member(scope, callee, args, line)
        else:
            return self._unknown("", len(args), line)
        if site is None:
            return None
        if any(a.type == "parameter_pack_expansion" for a in args):
            return self._reason(site.name, site.arity, line, "ambiguous")
        if site.name in self._names.macros:
            if resolve_targets(site, self._index):
                return self._reason(site.name, site.arity, line, "ambiguous")
            return self._reason(site.name, site.arity, line, "macro")
        return site

    def _simple(self, scope: _Scope, name: str, args: list[Node], line: int) -> CallSite | None:
        arity = len(args)
        if name in self._locals:
            return self._unknown(name, arity, line)
        if self._definition.macro:
            return self._reason(name, arity, line, "macro")  # the macro decides what class the body is in
        owner_fqn = self._names._class_fqn(scope.classes[0]) if scope.classes else None
        for cls in scope.classes:
            kind = self._names._member_kind(cls, name)
            if kind == "method":
                return CallSite(self._caller, name, arity, line, Receiver.IMPLICIT, caller_class=owner_fqn,
                                scope="#no_declaration")
            if kind == "type":
                return None  # a construction: `Inner(1)`, the class's own name
            if kind == "field":
                return self._unknown(name, arity, line)
            if kind is not None:
                return self._reason(name, arity, line, "library" if kind == "nodeless" else "ambiguous")
        found = self._block_found(scope, name)
        if found is None:
            found = self._names._unqualified(scope, name)
        if not found.functions and (found.classes or found.aliases):
            return None  # a construction or a functional cast
        if not found.functions and found.variables:
            return self._unknown(name, arity, line)
        adl = self._names.adl(scope, name, [self._value(scope, a, 0) for a in args]) if args else None
        entries = self._names.entries(scope, name, found, adl)
        if not entries:
            entries = [EXTERNAL]
        key = self._names.scope_key(name, entries, self._scopes)
        return CallSite(self._caller, name, arity, line, Receiver.IMPLICIT, caller_class=owner_fqn, scope=key)

    def _block_found(self, scope: _Scope, name: str) -> _Found | None:
        """A block-scope `using ns::name;` written before the call: it ends the lookup where it stands."""
        usings = [(q, a) for q, a, offset in self._block_usings.get(name, ()) if offset < scope.offset]
        if not usings:
            return None
        found = _Found()
        for qualifier, absolute in usings:
            found.merge(self._names._qualified_member(scope, qualifier, absolute, name))
        return found

    def _qualified(
        self, scope: _Scope, qualifier: tuple[str, ...], absolute: bool, name: str, args: list[Node], line: int,
    ) -> CallSite | None:
        arity = len(args)
        entity = self._names._follow(self._names._qualifier(scope, qualifier, absolute))
        if entity is None:
            return self._unknown(name, arity, line)
        if entity == _FOREIGN_ENTITY:
            return self._library(name, arity, line)
        if entity[0] == "class":
            if entity[1] not in self._names._classes:
                return self._library(name, arity, line)
            return self._on_class(entity[1], name, arity, line, Receiver.TYPE)
        found = self._names._in_namespace(scope.path, entity[1], name)
        if not found.functions and (found.classes or found.aliases):
            return None
        if not found.functions and found.variables:
            return self._unknown(name, arity, line)
        entries = self._names.entries(scope, name, found, None) or [EXTERNAL]
        key = self._names.scope_key(name, entries, self._scopes)
        return CallSite(self._caller, name, arity, line, Receiver.IMPLICIT, scope=key)

    def _member(self, scope: _Scope, callee: Node, args: list[Node], line: int) -> CallSite | None:
        arity = len(args)
        field_node = callee.child_by_field_name("field")
        argument = callee.child_by_field_name("argument")
        if field_node is not None and field_node.type == "dependent_name":
            field_node = next(iter(field_node.named_children), None)
        name = _segment(field_node) if field_node is not None else None
        if field_node is None or argument is None or not name:
            return self._unknown(name or "", arity, line)
        if name.startswith("~"):
            return None
        if field_node.type == "qualified_identifier":
            return self._unknown(name, arity, line)
        arrow = any(child.type == "->" for child in callee.children)
        if self._is_this(argument, arrow):
            if not scope.classes:
                return self._unknown(name, arity, line)
            return self._on_class(scope.classes[0], name, arity, line, Receiver.SELF)
        value = self._value(scope, argument, 0)
        if value is None:
            return self._unknown(name, arity, line)
        if value.smart:
            if arrow and value.pointer == 0:
                return self._on_class(value.cls, name, arity, line, Receiver.TYPED)
            return self._library(name, arity, line) if not arrow and value.pointer == 0 else self._unknown(
                name, arity, line,
            )
        if value.kind == "foreign":
            # `x.f()` and `p->f()` on a library type call the library; `it->f()` calls what the
            # library's `operator->` returns, which may be project code.
            if value.pointer == (1 if arrow else 0):
                return self._library(name, arity, line)
            return self._unknown(name, arity, line)
        if value.kind != "class" or value.pointer != (1 if arrow else 0):
            return self._unknown(name, arity, line)
        return self._on_class(value.cls, name, arity, line, Receiver.TYPED)

    def _is_this(self, node: Node, arrow: bool) -> bool:
        if node.type == "this":
            return arrow
        if node.type == "parenthesized_expression" and node.named_children:
            inner = node.named_children[0]
            return not arrow and inner.type == "pointer_expression" and _operator(inner) == "*" and (
                (inner.child_by_field_name("argument") or inner).type == "this"
            )
        return False

    def _on_class(self, dotted: str, name: str, arity: int, line: int, receiver: Receiver) -> CallSite | None:
        kind = self._names._member_kind(dotted, name)
        if kind == "type":
            return None if receiver is Receiver.TYPE else self._unknown(name, arity, line)
        if kind == "field":
            return self._unknown(name, arity, line)
        if kind == "nodeless":
            return self._library(name, arity, line)
        if kind == "ambiguous":
            return self._reason(name, arity, line, "ambiguous")
        target = self._names._class_fqn(dotted)
        if receiver is Receiver.SELF:
            return CallSite(self._caller, name, arity, line, receiver, caller_class=target)
        return CallSite(self._caller, name, arity, line, receiver, target_class=target)

    # -- expressions ---------------------------------------------------------------------------

    def _value(self, scope: _Scope, node: Node, depth: int) -> _Value | None:
        """The static type of an expression, when the source writes it."""
        if depth > _MAX_DEPTH:
            return None
        names = self._names
        kind = node.type
        if kind in _LITERALS:
            return _FUNDAMENTAL_VALUE
        if kind == "initializer_list":
            return _Value("braced")
        if kind == "parenthesized_expression":
            inner = next((c for c in node.named_children if c.type != "comment"), None)
            return self._value(scope, inner, depth + 1) if inner is not None else None
        if kind == "this":
            return _Value("class", scope.classes[0], 1) if scope.classes else None
        if kind == "identifier":
            return self._named_value(scope, node_text(node), depth)
        if kind == "pointer_expression":
            inner_node = node.child_by_field_name("argument")
            inner = self._value(scope, inner_node, depth + 1) if inner_node is not None else None
            if inner is None:
                return None
            if _operator(node) == "&":
                return _Value(inner.kind, inner.cls, inner.pointer + 1, inner.smart, inner.args)
            if inner.smart and inner.pointer == 0:
                return _Value("class", inner.cls)
            if inner.pointer == 0:
                return None
            return _Value(inner.kind, inner.cls, inner.pointer - 1, inner.smart, inner.args)
        if kind == "field_expression":
            return self._field_value(scope, node, depth)
        if kind in ("cast_expression", "new_expression", "compound_literal_expression"):
            written = _descriptor(node.child_by_field_name("type"))
            value = names._value_of_type(scope, written, depth + 1)
            if value is not None and kind == "new_expression":
                return _Value(value.kind, value.cls, value.pointer + 1, value.smart, value.args)
            return value
        if kind == "call_expression":
            return self._call_value(scope, node, depth)
        if kind in ("binary_expression", "conditional_expression"):
            operands = [c for c in node.named_children if c.type != "comment"]
            values = [self._value(scope, c, depth + 1) for c in operands[-2:]]
            return _FUNDAMENTAL_VALUE if all(v == _FUNDAMENTAL_VALUE for v in values) else None
        if kind == "unary_expression":
            inner_node = node.child_by_field_name("argument")
            inner = self._value(scope, inner_node, depth + 1) if inner_node is not None else None
            return _FUNDAMENTAL_VALUE if inner == _FUNDAMENTAL_VALUE else None
        if kind == "lambda_expression":
            return _Value("lambda")
        if kind == "subscript_expression":
            inner_node = node.child_by_field_name("argument")
            inner = self._value(scope, inner_node, depth + 1) if inner_node is not None else None
            if inner is None or inner.smart or inner.pointer == 0:
                return None  # `v[i]` on a class calls its `operator[]`, whatever that returns
            return _Value(inner.kind, inner.cls, inner.pointer - 1, inner.smart, inner.args)
        if kind == "qualified_identifier":
            return self._qualified_value(scope, node, depth)
        return None

    def _named_value(self, scope: _Scope, name: str, depth: int) -> _Value | None:
        names = self._names
        if name in self._locals:
            values = {self._local_value(scope, declared, depth) for declared in self._locals[name]}
            return values.pop() if len(values) == 1 else None
        for dotted in scope.classes:
            member = names._field(dotted, name)
            if isinstance(member, tuple):
                return names._value_of_type(member[1], member[0], depth + 1)
            if member is True:
                return None
            if names._member_kind(dotted, name) is not None:
                return None
        found = names._unqualified(scope, name)
        if len(found.variables) == 1 and not found.functions and not found.foreign:
            namespace, variable, path = next(iter(found.variables))
            written = names._file(path).variables.get((namespace, variable))
            return names._value_of_type(_Scope(path, namespace), written, depth + 1)
        return None

    def _local_value(self, scope: _Scope, declared: _Type | Node | None, depth: int) -> _Value | None:
        if declared is None:
            return None
        if isinstance(declared, _Type):
            return self._names._value_of_type(scope, declared, depth + 1)
        value = self._value(scope, declared, depth + 1)
        if value is None or value.kind in ("braced", "lambda"):
            return None
        return value

    def _field_value(self, scope: _Scope, node: Node, depth: int) -> _Value | None:
        argument = node.child_by_field_name("argument")
        field_node = node.child_by_field_name("field")
        if argument is None or field_node is None or field_node.type != "field_identifier":
            return None
        arrow = any(child.type == "->" for child in node.children)
        if self._is_this(argument, arrow):
            owner = scope.classes[0] if scope.classes else None
        else:
            value = self._value(scope, argument, depth + 1)
            if value is None or value.kind != "class":
                return None
            if value.smart:
                owner = value.cls if arrow and value.pointer == 0 else None
            else:
                owner = value.cls if value.pointer == (1 if arrow else 0) else None
        if owner is None:
            return None
        member = self._names._field(owner, node_text(field_node))
        if isinstance(member, tuple):
            return self._names._value_of_type(member[1], member[0], depth + 1)
        return None

    def _call_value(self, scope: _Scope, node: Node, depth: int) -> _Value | None:
        """`T(...)` builds a T; a cast and `std::make_unique<T>` / `std::make_shared<T>` say their type."""
        callee = node.child_by_field_name("function")
        if callee is None:
            return None
        names = self._names
        if callee.type == "template_function":
            name = _segment(callee) or ""
            arguments = callee.child_by_field_name("arguments")
            targs = [a for a in arguments.named_children if a.type == "type_descriptor"] if arguments else []
            if name in _CASTS and targs:
                return names._value_of_type(scope, _descriptor(targs[0]), depth + 1)
        written: _Type | None = None
        if callee.type in ("identifier", "type_identifier"):
            written = _Type(_NAME, (node_text(callee),))
        elif callee.type in ("template_function", "template_type"):
            written = _Type(_NAME, (_segment(callee) or "",), args=_type_args(callee))
        elif callee.type == "qualified_identifier":
            parts, absolute, last = qualified_parts(callee)
            if parts is None or last is None:
                return None
            args = _type_args(last) if last.type in ("template_function", "template_type") else ()
            written = _Type(_NAME, (*parts, _segment(last) or ""), absolute, args)
        if written is None:
            return None
        factory = names._is_std_name(scope, written, _SMART_FACTORIES)
        if factory is not None:
            inner = names._value_of_type(scope, written.args[0], depth + 1) if written.args else None
            if inner is not None and inner.kind == "class" and not inner.pointer:
                return _Value("class", inner.cls, smart=True)
            return _FOREIGN_VALUE
        if len(written.parts) == 1 and (written.parts[0] in self._locals or any(
            names._member_kind(cls, written.parts[0]) not in (None, "type") for cls in scope.classes
        )):
            return None
        if len(written.parts) == 1 and not written.absolute and names._unqualified(scope, written.parts[0]).functions:
            return None
        value = names._value_of_type(scope, written, depth + 1)
        return value if value is not None and value.kind == "class" else None

    def _qualified_value(self, scope: _Scope, node: Node, depth: int) -> _Value | None:
        """`Color::Red`, `Options::kDefault`, `ns::g_config`: a static member, an enumerator, a variable."""
        parts, absolute, last = qualified_parts(node)
        name = _segment(last) if last is not None else None
        if parts is None or not name or not parts:
            return None
        names = self._names
        entity = names._follow(names._qualifier(scope, parts, absolute))
        if entity is None or entity == _FOREIGN_ENTITY:
            return None
        if entity[0] == "class":
            member = names._field(entity[1], name)
            return names._value_of_type(member[1], member[0], depth + 1) if isinstance(member, tuple) else None
        found = names._in_namespace(scope.path, entity[1], name)
        if len(found.variables) == 1 and not found.functions and not found.foreign:
            namespace, variable, path = next(iter(found.variables))
            written = names._file(path).variables.get((namespace, variable))
            return names._value_of_type(_Scope(path, namespace), written, depth + 1)
        return None

    # -- sites without an answer ---------------------------------------------------------------

    def _unknown(self, name: str, arity: int, line: int) -> CallSite:
        return CallSite(self._caller, name, arity, line, Receiver.TYPED)

    def _library(self, name: str, arity: int, line: int) -> CallSite:
        return CallSite(self._caller, name, arity, line, Receiver.TYPED, external=True)

    def _reason(self, name: str, arity: int, line: int, reason: str) -> CallSite:
        return CallSite(self._caller, name, arity, line, Receiver.IMPLICIT, scope=f"#{reason}")


def _operator(node: Node) -> str:
    """The operator token of a unary `pointer_expression`: `*` or `&`."""
    operator = node.child_by_field_name("operator")
    if operator is not None:
        return node_text(operator)
    return next((child.type for child in node.children if not child.is_named), "")
