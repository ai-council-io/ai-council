"""Which method a C# call names (ADR-158): the compiler's own name and member lookup, or no edge.

## What it does not do

It infers no types. A receiver is typed only by what the source writes: a parameter, a field, a
property or a primary-constructor parameter of the class (its own or a project base's), a local
declared with a type or as `var x = new T(...)` / `(T)y` / `y as T`, `x as T`, `(T)x`, `new T(...)`,
`x is T y`, `foreach (T y in ...)`, `catch (T e)`. `var x = F()`, an untyped lambda parameter and a
return type (`a.B().C()`) are not read, and neither is `dynamic`. Extension methods are not matched:
`x.Twice()` that only an extension method answers has no edge (`no_declaration`), though
`Ext.Twice(x)` has one. Overloads are told apart by argument count only: a call several overloads
of one name could take is drawn to each, as a candidate. Overloads of one name split over two parts of
a partial class keep one name and one node (`_identity`). A call that dispatches at run time names the
declaration the compiler binds, not the override that runs.

Calls inside property accessors, indexers, operators, field initializers and event accessors have
no caller node and are not counted; calls in lambdas and local functions count for their method. A
partial class whose other part is generated at build time (XAML code-behind) is read from the parts
in the repository. A library type placed in the project's own namespace is not seen. One file
analysed alone (the edit hook) knows only its own types.

## What it does

Type names resolve as the compiler resolves them: type parameters name no class; then nested types
of the class and its enclosing classes; then, for each enclosing namespace from the innermost
outward, a type of that namespace, then that level's using-aliases and using-namespaces (two answers
are ambiguous) — the file's usings and every `global using` of the project at the outermost level.
A qualified name is tried under each enclosing namespace; `global::` is absolute. Never "the only
type with that short name".

An overload is a method of its own: a name declared more than once in one type declaration is
`name@hash` of its parameter types (`csharp_member_names`, which the node builder in `csharp.py` calls
too), as is an explicit interface implementation (`void IFoo.M()`) beside a method `M` — which is
reached through the interface only, never through the class.

A simple call `M()`: a parameter, local or local function named `M` is not a method, nor is a field,
property or event of the class (a delegate); else the class chain's methods by argument count, the
most derived that accepts it, then its interfaces — unless a library base may declare it — then the
enclosing classes, then `using static` classes. `this.M()`, `base.M()`, `T.M()` (static) and `x.M()`
on a typed receiver read the named class. `nameof(...)`, `new T()` and `: base(...)` are not calls.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from ai_council_plugins.context import EdgeData

from ._calls import (
    ANY_NAME,
    EXTERNAL,
    CallIndex,
    CallResolution,
    CallSite,
    ClassInfo,
    MemberOf,
    MethodInfo,
    Receiver,
    ScopeEntry,
    resolve_calls,
)
from ._identity import overload_names
from ._treesitter_base import node_text

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from tree_sitter import Node

TYPE_DECLARATIONS: dict[str, str] = {
    "class_declaration": "class", "interface_declaration": "interface", "record_declaration": "record",
    "enum_declaration": "enum", "struct_declaration": "struct",
}
CSHARP_OBJECT_MEMBERS = frozenset({
    "ToString", "Equals", "GetHashCode", "GetType", "MemberwiseClone", "ReferenceEquals", "Finalize",
})
_NAMESPACES = ("namespace_declaration", "file_scoped_namespace_declaration")
_NAME_NODES = ("identifier", "qualified_name", "generic_name", "alias_qualified_name")
_FOREIGN_TYPES = ("predefined_type", "array_type", "tuple_type", "pointer_type", "function_pointer_type")
_METHODS = ("method_declaration", "constructor_declaration")
_REF_KINDS = frozenset({"ref", "out", "in"})
#: A type written as a keyword or a shape (`int`, `T[]`, `(int, int)`): not project code.
FOREIGN_TYPE = "<foreign>"


@dataclass
class _Level:
    """One enclosing namespace of a declaration, with the usings written at it."""

    namespace: str
    aliases: dict[str, str] = field(default_factory=dict)
    namespaces: list[str] = field(default_factory=list)
    statics: list[str] = field(default_factory=list)


@dataclass
class CsContext:
    """What names a declaration sees: its namespaces, innermost first; the last is the file's level."""

    levels: list[_Level]
    key: str = ""


def csharp_declarations(root: Node, path: str) -> tuple[list[tuple[Node, str, str | None, CsContext]], _Level]:
    """Every type declaration of a file — (node, dotted name, enclosing type's dotted name, context) —
    and the file's `global using` directives, which count in every file of the project."""
    found: list[tuple[Node, str, str | None, CsContext]] = []
    global_usings = _Level("")
    _walk(root, "", [_Level("")], None, found, global_usings, path)
    return found, global_usings


def _walk(
    node: Node, namespace: str, levels: list[_Level], enclosing: str | None,
    found: list[tuple[Node, str, str | None, CsContext]], global_usings: _Level, path: str,
) -> None:
    for child in node.named_children:
        if child.type == "using_directive":
            _read_using(child, global_usings if _has_token(child, "global") else levels[0])
        elif child.type in _NAMESPACES:
            name = child.child_by_field_name("name")
            inner = _join(namespace, _dotted(name)) if name is not None else namespace
            nested = [_Level(level) for level in reversed(_prefixes(namespace, inner))] + levels
            if child.type == "namespace_declaration":
                body = child.child_by_field_name("body")
                if body is not None:
                    _walk(body, inner, nested, None, found, global_usings, path)
            else:
                # `namespace A.B;` — the rest of the file is in it.
                namespace, levels = inner, nested
        elif child.type in TYPE_DECLARATIONS:
            name = child.child_by_field_name("name")
            if name is None:
                continue
            dotted = _join(enclosing or namespace, node_text(name))
            found.append((child, dotted, enclosing, CsContext(levels, key=f"{path}#{len(found)}")))
            body = child.child_by_field_name("body")
            if body is not None:
                _walk(body, namespace, levels, dotted, found, global_usings, path)


def _read_using(directive: Node, level: _Level) -> None:
    alias = directive.child_by_field_name("name")
    target = next((c for c in directive.named_children if c.type in _NAME_NODES and c != alias), None)
    if target is None:
        return
    written = _dotted(target)
    if alias is not None:
        level.aliases[node_text(alias)] = written.removeprefix("global::")
    elif _has_token(directive, "static"):
        level.statics.append(written)
    else:
        level.namespaces.append(written.removeprefix("global::"))


@dataclass
class _Member:
    written: str | None
    """The type the field, property or event is declared with; None when it names no class."""
    context: CsContext
    type_params: frozenset[str]


@dataclass
class _CsType:
    fqn: str
    dotted: str
    kind: str
    enclosing: str | None
    bases: list[tuple[str, CsContext, frozenset[str]]] = field(default_factory=list)
    methods: dict[str, list[tuple[str, frozenset[int], int | None]]] = field(default_factory=dict)
    """Name -> each overload's name in its type declaration (`name` or `name@hash`), the argument counts
    it accepts, and the fewest it takes when it ends in `params`."""
    members: dict[str, _Member] = field(default_factory=dict)
    """Fields, properties, events and primary-constructor parameters."""
    type_params: frozenset[str] = frozenset()
    partial: bool = False


@dataclass(frozen=True, slots=True)
class _Site:
    caller: str
    owner: str
    """Dotted name of the caller's class."""
    context: CsContext
    type_params: frozenset[str]
    kind: str
    """simple | this | base | name | dotted | member | typed | unknown."""
    name: str
    arity: int
    line: int
    receiver: str = ""
    """The name, dotted name, member or type the receiver writes."""
    locals_typed: tuple[tuple[str, str | None], ...] = ()


class CsCallFacts:
    """What one C# file declares and calls, read from its syntax tree before any file is resolved."""

    def __init__(
        self, path: str, project_id: str,
        declarations: Sequence[tuple[Node, str, str | None, CsContext]], global_usings: _Level,
    ) -> None:
        self.path = path
        self.global_usings = global_usings
        self.types: list[_CsType] = []
        self.sites: list[_Site] = []
        for decl, dotted, enclosing, context in declarations:
            self._read_type(decl, dotted, enclosing, context, project_id)

    def _read_type(self, decl: Node, dotted: str, enclosing: str | None, context: CsContext, pid: str) -> None:
        kind = TYPE_DECLARATIONS[decl.type]
        params = _type_params(decl)
        owner = _CsType(f"{pid}::csharp_class/{dotted}", dotted, kind, enclosing, type_params=params)
        owner.partial = any(c.type == "modifier" and node_text(c).strip() == "partial" for c in decl.children)
        self.types.append(owner)
        for base_list in (c for c in decl.named_children if c.type == "base_list"):
            for base in base_list.named_children:
                if base.type in _NAME_NODES:
                    owner.bases.append((_dotted(base), context, params))
                elif base.type == "primary_constructor_base_type":
                    written = next((c for c in base.named_children if c.type in _NAME_NODES), None)
                    if written is not None:
                        owner.bases.append((_dotted(written), context, params))
        primary = next((c for c in decl.named_children if c.type == "parameter_list"), None)
        for parameter in primary.named_children if primary is not None else ():
            name = parameter.child_by_field_name("name")
            if parameter.type == "parameter" and name is not None:
                declared = _written(parameter.child_by_field_name("type"))
                owner.members[node_text(name)] = _Member(declared, context, params)
        body = decl.child_by_field_name("body")
        methods = csharp_member_names(body.named_children) if body is not None else {}
        for member in body.named_children if body is not None else ():
            if member.type in ("field_declaration", "event_field_declaration"):
                declaration = next((c for c in member.named_children if c.type == "variable_declaration"), None)
                if declaration is not None:
                    written = _written(declaration.child_by_field_name("type"))
                    for declarator in declaration.named_children:
                        is_variable = declarator.type == "variable_declarator"
                        name = declarator.child_by_field_name("name") if is_variable else None
                        if name is not None:
                            owner.members[node_text(name)] = _Member(written, context, params)
            elif member.type in ("property_declaration", "event_declaration"):
                name = member.child_by_field_name("name")
                if name is not None:
                    declared = _written(member.child_by_field_name("type"))
                    owner.members[node_text(name)] = _Member(declared, context, params)
            elif member.id in methods:
                self._read_method(member, owner, context, params, methods[member.id])

    def _read_method(
        self, method: Node, owner: _CsType, context: CsContext, class_params: frozenset[str], local: str,
    ) -> None:
        """`local` is the method's name in its type declaration — `name@hash` for an overload."""
        parameters = method.child_by_field_name("parameters")
        name_node = method.child_by_field_name("name")
        if name_node is None:
            return  # `csharp_member_names` names only what has a name
        if method.type == "method_declaration" and _explicit_interface(method) is None:
            counts, variadic = _arity(parameters)
            owner.methods.setdefault(node_text(name_node), []).append((local, frozenset(counts), variadic))
        body = method.child_by_field_name("body")
        if body is None:
            return
        caller = f"{owner.fqn.replace('::csharp_class/', '::csharp_function/', 1)}.{local}"
        params = class_params | _type_params(method)
        self._read_body(body, parameters, caller, owner.dotted, context, params)

    def _read_body(
        self, body: Node, parameters: Node | None, caller: str, owner: str, context: CsContext,
        type_params: frozenset[str],
    ) -> None:
        locals_: dict[str, set[str | None]] = defaultdict(set)
        _declare_parameters(parameters, locals_)
        calls: list[Node] = []
        stack = [body]
        while stack:
            node = stack.pop()
            kind = node.type
            if kind in TYPE_DECLARATIONS:
                continue
            if kind == "local_function_statement":
                name = node.child_by_field_name("name")
                if name is not None:
                    locals_[node_text(name)].add(None)
                _declare_parameters(node.child_by_field_name("parameters"), locals_)
            elif kind in ("lambda_expression", "anonymous_method_expression"):
                _declare_parameters(node.child_by_field_name("parameters"), locals_)
            elif kind == "variable_declaration":
                _declare_variables(node, locals_)
            elif kind in ("declaration_pattern", "declaration_expression"):
                name = node.child_by_field_name("name")
                if name is not None:
                    locals_[node_text(name)].add(_written(node.child_by_field_name("type")))
            elif kind == "foreach_statement":
                left = node.child_by_field_name("left")
                if left is not None:
                    for variable in _identifiers(left):
                        single = left.type == "identifier"  # `foreach (var (a, b) in ...)` declares no class
                        locals_[variable].add(_written(node.child_by_field_name("type")) if single else None)
            elif kind == "catch_declaration":
                name = node.child_by_field_name("name")
                if name is not None:
                    locals_[node_text(name)].add(_written(node.child_by_field_name("type")))
            elif kind == "tuple_pattern":
                for variable in _identifiers(node):
                    locals_[variable].add(None)
            elif kind == "invocation_expression":
                calls.append(node)
            stack.extend(reversed(node.named_children))
        typed = tuple((name, next(iter(kinds)) if len(kinds) == 1 else None) for name, kinds in locals_.items())
        for call in calls:
            site = _site(call, caller, owner, context, type_params, typed)
            if site is not None:
                self.sites.append(site)


def _site(
    call: Node, caller: str, owner: str, context: CsContext, type_params: frozenset[str],
    typed: tuple[tuple[str, str | None], ...],
) -> _Site | None:
    fn = call.child_by_field_name("function")
    arguments = call.child_by_field_name("arguments")
    arity = sum(1 for a in arguments.named_children if a.type == "argument") if arguments is not None else 0
    line = call.start_point[0] + 1

    def made(kind: str, name: str = "", receiver: str = "") -> _Site:
        return _Site(caller, owner, context, type_params, kind, name, arity, line, receiver, typed)

    if fn is None:
        return made("unknown")
    if fn.type in ("identifier", "generic_name"):
        name = _simple(fn)
        return None if name == "nameof" else made("simple", name)
    if fn.type == "member_access_expression":
        expression, name = fn.child_by_field_name("expression"), fn.child_by_field_name("name")
    elif fn.type == "conditional_access_expression":
        expression = fn.child_by_field_name("condition")
        binding = next((c for c in fn.named_children if c.type == "member_binding_expression"), None)
        name = binding.child_by_field_name("name") if binding is not None else None
    else:
        return made("unknown")
    if name is None or expression is None:
        return made("unknown")
    method = _simple(name)
    kind, receiver = _receiver(expression)
    return made(kind, method, receiver)


def _receiver(node: Node) -> tuple[str, str]:
    """What stands before `.M()`: (kind, what it writes)."""
    if node.type in ("this", "this_expression"):
        return "this", ""
    if node.type in ("base", "base_expression"):
        return "base", ""
    if node.type == "identifier":
        return "name", node_text(node)
    if node.type in ("qualified_name", "alias_qualified_name", "generic_name"):
        return "dotted", _dotted(node)
    if node.type == "member_access_expression":
        inner, name = node.child_by_field_name("expression"), node.child_by_field_name("name")
        if inner is not None and inner.type in ("this", "this_expression") and name is not None:
            return "member", _simple(name)
        chain = _name_chain(node)
        return ("dotted", chain) if chain is not None else ("unknown", "")
    if node.type == "parenthesized_expression" and node.named_children:
        inner = node.named_children[0]
        if inner.type == "as_expression":
            return _typed(inner.child_by_field_name("right"))
        if inner.type == "cast_expression":
            return _typed(inner.child_by_field_name("type"))
        return _receiver(inner) if inner.type == "object_creation_expression" else ("unknown", "")
    if node.type == "object_creation_expression":
        return _typed(node.child_by_field_name("type"))
    return "unknown", ""


def _typed(node: Node | None) -> tuple[str, str]:
    written = _written(node)
    return ("typed", written) if written is not None else ("unknown", "")


def _name_chain(node: Node) -> str | None:
    """`A.B.C` written as member accesses of names — a namespace-qualified type — or None."""
    if node.type == "identifier":
        return node_text(node)
    if node.type == "alias_qualified_name":
        return _dotted(node)
    if node.type == "member_access_expression":
        inner, name = node.child_by_field_name("expression"), node.child_by_field_name("name")
        head = _name_chain(inner) if inner is not None else None
        if head is None or name is None or name.type != "identifier":
            return None
        return f"{head}.{node_text(name)}"
    return None


def _declare_parameters(parameters: Node | None, locals_: dict[str, set[str | None]]) -> None:
    for parameter in parameters.named_children if parameters is not None else ():
        if parameter.type != "parameter":
            continue
        name = parameter.child_by_field_name("name")
        if name is not None:
            locals_[node_text(name)].add(_written(parameter.child_by_field_name("type")))


def _declare_variables(declaration: Node, locals_: dict[str, set[str | None]]) -> None:
    type_node = declaration.child_by_field_name("type")
    implicit = type_node is None or type_node.type == "implicit_type"
    for declarator in declaration.named_children:
        if declarator.type != "variable_declarator":
            continue
        name = declarator.child_by_field_name("name")
        if name is None:
            for variable in _identifiers(declarator):
                locals_[variable].add(None)
            continue
        if not implicit:
            locals_[node_text(name)].add(_written(type_node))
            continue
        value = next((c for c in declarator.named_children if c != name), None)
        written: str | None = None
        if value is not None and value.type in ("object_creation_expression", "cast_expression"):
            written = _written(value.child_by_field_name("type"))
        elif value is not None and value.type == "as_expression":
            written = _written(value.child_by_field_name("right"))
        locals_[node_text(name)].add(written)


def _identifiers(node: Node) -> list[str]:
    found: list[str] = []
    stack = [node]
    while stack:
        current = stack.pop()
        if current.type == "identifier":
            found.append(node_text(current))
        else:
            stack.extend(current.named_children)
    return found


def _arity(parameters: Node | None) -> tuple[set[int], int | None]:
    """The argument counts a method accepts, and the fewest when it ends in `params`."""
    total = required = 0
    variadic = False
    for child in parameters.children if parameters is not None else ():
        if child.type == "params" or (child.type == "modifier" and node_text(child).strip() == "params"):
            variadic = True
        elif child.type == "parameter":
            if any(c.type == "modifier" and node_text(c).strip() == "params" for c in child.children):
                variadic = True
                continue
            total += 1
            if not _has_default(child):
                required += 1
    if variadic:
        return set(range(required, total + 1)), total
    return set(range(required, total + 1)), None


def _explicit_interface(method: Node) -> Node | None:
    """`IFoo.` of an explicit interface implementation (`void IFoo.M()`), else None."""
    return next((c for c in method.children if c.type == "explicit_interface_specifier"), None)


def _squeezed(node: Node | None) -> str:
    return "".join(node_text(node).split()) if node is not None else "?"


def csharp_parameter_types(method: Node) -> tuple[str, ...]:
    """What tells a method or constructor from another of its name: the parameter types as written
    (no names, attributes, default values, `this` or `params`, no whitespace; `ref`/`out`/`in` kept, as C#
    overloads by them), led by what C# also tells declarations apart by — an explicit interface (`IFoo.`),
    the number of type parameters (`<1>`), `static` on a static constructor."""
    types: list[str] = []
    explicit = _explicit_interface(method)
    if explicit is not None:
        types.append(_squeezed(explicit))
    generic = method.child_by_field_name("type_parameters")
    if generic is not None:
        types.append(f"<{sum(1 for c in generic.named_children if c.type == 'type_parameter')}>")
    if method.type == "constructor_declaration" and any(
        c.type == "modifier" and node_text(c).strip() == "static" for c in method.children
    ):
        types.append("static")
    parameters = method.child_by_field_name("parameters")
    for index, child in enumerate(parameters.children if parameters is not None else ()):
        if child.type == "parameter":
            kind = next(
                (node_text(c).strip() for c in child.children
                 if c.type == "modifier" and node_text(c).strip() in _REF_KINDS),
                "",
            )
            written = _squeezed(child.child_by_field_name("type"))
            types.append(f"{kind} {written}" if kind else written)
        elif parameters is not None and parameters.field_name_for_child(index) == "type":
            types.append(_squeezed(child))  # the type of a `params` parameter, written in the list itself
    return tuple(types)


def csharp_member_names(nodes: Iterable[Node]) -> dict[int, str]:
    """For each named method and constructor among the members of one type declaration, the name it
    is known by there, keyed by its node's id: `name`, or `name@hash` when the declaration has the name
    more than once (`_identity.overload_names`). The node builder (`csharp.py`) and the resolver both
    name methods with it, so an edge always reaches a node that was written."""
    members = [(n, name) for n in nodes if n.type in _METHODS and (name := n.child_by_field_name("name")) is not None]
    names = overload_names([(node_text(name), csharp_parameter_types(member)) for member, name in members])
    return {member.id: local for (member, _), local in zip(members, names, strict=True)}


def _overloads(entries: Iterable[tuple[str, frozenset[int], int | None]]) -> tuple[MethodInfo, ...]:
    """One `MethodInfo` per fqn: overloads of one name in two parts of a partial class share their fqn
    (`_identity`) and the graph's one node, so the resolver merges their argument counts as well."""
    merged: dict[str, tuple[frozenset[int], int | None]] = {}
    for fqn, counts, least in entries:
        if fqn in merged:
            known, known_least = merged[fqn]
            least = known_least if least is None else (least if known_least is None else min(least, known_least))
            counts = known | counts
        merged[fqn] = (counts, least)
    return tuple(MethodInfo(fqn, counts, least) for fqn, (counts, least) in merged.items())


def _has_default(parameter: Node) -> bool:
    named = [c for c in parameter.named_children if c.type not in ("modifier", "attribute_list")]
    type_node, name = parameter.child_by_field_name("type"), parameter.child_by_field_name("name")
    return any(c != type_node and c != name for c in named)


def _type_params(decl: Node) -> frozenset[str]:
    params = next((c for c in decl.named_children if c.type == "type_parameter_list"), None)
    names: set[str] = set()
    for param in params.named_children if params is not None else ():
        name = param.child_by_field_name("name") or next(
            (c for c in param.named_children if c.type == "identifier"), None,
        )
        if name is not None:
            names.add(node_text(name))
    return frozenset(names)


def _written(node: Node | None) -> str | None:
    """The class a type expression names, dotted and without type arguments; FOREIGN_TYPE for a
    keyword or a shape; None when it names no class (`var`, nothing)."""
    if node is None or node.type == "implicit_type":
        return None
    if node.type == "nullable_type":
        inner = node.named_children[0] if node.named_children else None
        return _written(inner)
    if node.type in _FOREIGN_TYPES:
        return FOREIGN_TYPE
    if node.type in _NAME_NODES:
        return _dotted(node)
    return None


def _dotted(node: Node) -> str:
    """A name as written, dotted, without type arguments (`A.B<int>.C` -> `A.B.C`)."""
    if node.type == "generic_name":
        return _simple(node)
    if node.type == "qualified_name":
        qualifier, name = node.child_by_field_name("qualifier"), node.child_by_field_name("name")
        head = _dotted(qualifier) if qualifier is not None else ""
        tail = _dotted(name) if name is not None else ""
        return f"{head}.{tail}" if head and tail else head or tail
    if node.type == "alias_qualified_name":
        alias, name = node.child_by_field_name("alias"), node.child_by_field_name("name")
        prefix = node_text(alias) if alias is not None else "global"
        return f"{prefix}::{_dotted(name)}" if name is not None else f"{prefix}::"
    return node_text(node)


def _simple(node: Node) -> str:
    if node.type == "generic_name":
        identifier = next((c for c in node.named_children if c.type == "identifier"), None)
        return node_text(identifier) if identifier is not None else node_text(node)
    return node_text(node)


def _has_token(node: Node, token: str) -> bool:
    return any(child.type == token for child in node.children)


def _join(namespace: str, name: str) -> str:
    return f"{namespace}.{name}" if namespace else name


def _prefixes(outer: str, inner: str) -> list[str]:
    """The namespaces `namespace X` opens inside `outer`, outermost first: `A.B` in `N` -> N.A, N.A.B."""
    extra = inner[len(outer):].lstrip(".") if outer and inner.startswith(outer) else inner
    found: list[str] = []
    current = outer
    for segment in extra.split(".") if extra else ():
        current = _join(current, segment)
        found.append(current)
    return found


class _Foreign:
    """A type that is not project code."""


FOREIGN = _Foreign()


class CsNames:
    """Call resolution across the C# files of one pass."""

    def __init__(self, project_id: str, files: Sequence[CsCallFacts]) -> None:
        self._pid = project_id
        self._files = files
        self._types: dict[str, _CsType] = {}
        self._global = _Level("")
        for facts in files:
            self._global.aliases.update(facts.global_usings.aliases)
            self._global.namespaces.extend(facts.global_usings.namespaces)
            self._global.statics.extend(facts.global_usings.statics)
            for declared in facts.types:
                known = self._types.setdefault(declared.dotted, declared)
                if known is not declared:  # a partial class: one class, every part's members
                    known.bases.extend(declared.bases)
                    known.members.update({k: v for k, v in declared.members.items() if k not in known.members})
                    for name, overloads in declared.methods.items():
                        known.methods.setdefault(name, []).extend(overloads)
                    known.type_params |= declared.type_params
                    known.partial = known.partial or declared.partial
        self._supers: dict[str, tuple[str | None, tuple[str, ...], bool, bool]] = {}

    # -- names ---------------------------------------------------------------------------------

    def named(
        self, written: str, context: CsContext, owner: str | None, type_params: frozenset[str],
    ) -> _CsType | _Foreign | None:
        """The type a name written in `context` means: a project type, FOREIGN, or None (no class)."""
        if written == FOREIGN_TYPE:
            return FOREIGN
        if written.startswith("global::"):
            return self._types.get(written.removeprefix("global::"), FOREIGN)
        if "::" in written:
            alias, _, rest = written.partition("::")
            target = self._alias(alias, context)
            return self._types.get(_join(target, rest), FOREIGN) if target is not None else FOREIGN
        first, _, rest = written.partition(".")
        if first in type_params:
            return None
        current = owner
        while current is not None:
            found = self._types.get(_join(current, written))
            if found is not None:
                return found
            current = self._types[current].enclosing if current in self._types else None
        for level in [*context.levels, self._global]:
            found = self._types.get(_join(level.namespace, written))
            if found is not None:
                return found
            if first in level.aliases:
                return self._types.get(_join(level.aliases[first], rest) if rest else level.aliases[first], FOREIGN)
            if not rest:
                imported = {f"{ns}.{written}" for ns in level.namespaces if f"{ns}.{written}" in self._types}
                if len(imported) == 1:
                    return self._types[next(iter(imported))]
                if len(imported) > 1:
                    return None
        return FOREIGN

    def _alias(self, alias: str, context: CsContext) -> str | None:
        for level in [*context.levels, self._global]:
            if alias in level.aliases:
                return level.aliases[alias]
        return None

    def _member(self, owner: str, name: str) -> _Member | _Foreign | None:
        """A field, property or event `name` of `owner` or its project bases; FOREIGN when a library
        base may declare it."""
        seen: set[str] = set()
        current: str | None = owner
        while current is not None and current in self._types and current not in seen:
            seen.add(current)
            declared = self._types[current].members.get(name)
            if declared is not None:
                return declared
            superclass, _, unknown, _ = self._supertypes(current)
            if superclass is None:
                return FOREIGN if unknown else None
            current = superclass
        return None

    def _member_type(self, member: _Member, owner: str) -> _CsType | _Foreign | None:
        if member.written is None:
            return None
        return self.named(member.written, member.context, owner, member.type_params)

    # -- supertypes ----------------------------------------------------------------------------

    def _supertypes(self, dotted: str) -> tuple[str | None, tuple[str, ...], bool, bool]:
        """(project superclass, project interfaces, a base is unknown, the superclass may be a library
        class)."""
        cached = self._supers.get(dotted)
        if cached is not None:
            return cached
        self._supers[dotted] = (None, (), True, False)  # a cycle ends here
        t = self._types[dotted]
        superclass: str | None = None
        interfaces: list[str] = []
        # A partial class no part in the repository gives a base may get one from a part generated at
        # build time — XAML code-behind: `Window`, `UserControl` — so its inherited members are unknown.
        generated_base = t.partial and not t.bases and t.kind == "class"
        unknown = t.kind in ("enum", "record", "struct") or generated_base
        library_superclass = t.kind == "enum" or generated_base
        seen: set[str] = set()
        for index, (written, context, params) in enumerate(t.bases):
            if written in seen:  # a base every part of a partial class repeats
                continue
            seen.add(written)
            base = self.named(written, context, t.enclosing, params)
            if not isinstance(base, _CsType):
                unknown = True
                library_superclass = library_superclass or (index == 0 and t.kind in ("class", "record"))
            elif base.kind == "interface":
                interfaces.append(base.dotted)
            elif t.kind in ("class", "record") and superclass is None and base.dotted != dotted:
                superclass = base.dotted
        result = (superclass, tuple(dict.fromkeys(interfaces)), unknown, library_superclass)
        self._supers[dotted] = result
        return result

    def inheritance_edges(self) -> list[EdgeData]:
        edges: list[EdgeData] = []
        for dotted, t in self._types.items():
            superclass, interfaces, _, _ = self._supertypes(dotted)
            if superclass is not None:
                edges.append(EdgeData(t.fqn, self._types[superclass].fqn, "INHERITS"))
            edges.extend(EdgeData(t.fqn, self._types[i].fqn, "IMPLEMENTS") for i in interfaces)
        return edges

    # -- calls ---------------------------------------------------------------------------------

    def index(self) -> CallIndex:
        classes: dict[str, ClassInfo] = {}
        for dotted, t in self._types.items():
            superclass, interfaces, unknown, library_superclass = self._supertypes(dotted)
            prefix = t.fqn.replace("::csharp_class/", "::csharp_function/", 1)
            classes[t.fqn] = ClassInfo(
                fqn=t.fqn,
                methods={
                    name: _overloads((f"{prefix}.{local}", counts, least) for local, counts, least in overloads)
                    for name, overloads in t.methods.items()
                },
                superclasses=(self._types[superclass].fqn,) if superclass is not None else (),
                interfaces=tuple(self._types[i].fqn for i in interfaces),
                has_unknown_base=unknown,
                unknown_superclass=library_superclass,
                enclosing=self._types[t.enclosing].fqn if t.enclosing in self._types else None,
            )
        return CallIndex(classes=classes, scopes={}, root_members=CSHARP_OBJECT_MEMBERS)

    def resolve_calls(self) -> CallResolution:
        index = self.index()
        scopes: dict[str, dict[str, list[ScopeEntry]]] = {}
        sites = [self._call_site(site, scopes) for facts in self._files for site in facts.sites]
        return resolve_calls(sites, CallIndex(classes=index.classes, scopes=scopes, root_members=index.root_members))

    def _call_site(self, site: _Site, scopes: dict[str, dict[str, list[ScopeEntry]]]) -> CallSite:
        owner = self._types.get(site.owner)
        base = CallSite(caller=site.caller, name=site.name, arity=site.arity, line=site.line, receiver=Receiver.TYPED)
        if owner is None:
            return base
        locals_ = dict(site.locals_typed)
        if site.kind == "simple":
            if site.name in locals_ or isinstance(self._member(owner.dotted, site.name), _Member):
                return base  # a local function, a delegate-typed local, field, property or event
            if site.context.key not in scopes:
                scopes[site.context.key] = self._statics(site.context)
            return CallSite(caller=site.caller, name=site.name, arity=site.arity, line=site.line,
                            receiver=Receiver.IMPLICIT, caller_class=owner.fqn, scope=site.context.key)
        if site.kind == "this":
            return CallSite(caller=site.caller, name=site.name, arity=site.arity, line=site.line,
                            receiver=Receiver.SELF, caller_class=owner.fqn)
        if site.kind == "base":
            return CallSite(caller=site.caller, name=site.name, arity=site.arity, line=site.line,
                            receiver=Receiver.SUPER, caller_class=owner.fqn)
        target: _CsType | _Foreign | None = None
        receiver = Receiver.TYPED
        if site.kind == "name":
            if site.receiver in locals_:
                written = locals_[site.receiver]
                target = self.named(written, site.context, owner.dotted, site.type_params) if written else None
            else:
                member = self._member(owner.dotted, site.receiver)
                if isinstance(member, _Member):
                    target = self._member_type(member, owner.dotted)
                else:
                    # No project member by that name: the project type it names, as the Java resolver
                    # reads `X.m()`. A library base could still declare a member `X`; only when `X`
                    # is not a project type does that possibility leave the receiver unknown.
                    target = self.named(site.receiver, site.context, owner.dotted, site.type_params)
                    receiver = Receiver.TYPE
                    if target is FOREIGN and member is FOREIGN:
                        return base
        elif site.kind == "dotted":
            first = site.receiver.split(".", 1)[0]
            member = self._member(owner.dotted, first)
            if first in locals_ or isinstance(member, _Member):
                return base  # a member of a value: `local.Prop.M()`
            target = self.named(site.receiver, site.context, owner.dotted, site.type_params)
            receiver = Receiver.TYPE
            if target is FOREIGN and member is FOREIGN:
                return base
        elif site.kind == "member":
            member = self._member(owner.dotted, site.receiver)
            target = self._member_type(member, owner.dotted) if isinstance(member, _Member) else None
        elif site.kind == "typed":
            target = self.named(site.receiver, site.context, owner.dotted, site.type_params)
        if target is FOREIGN:
            return CallSite(caller=site.caller, name=site.name, arity=site.arity, line=site.line,
                            receiver=receiver, external=True)
        if isinstance(target, _CsType):
            return CallSite(caller=site.caller, name=site.name, arity=site.arity, line=site.line,
                            receiver=receiver, target_class=target.fqn)
        return base

    def _statics(self, context: CsContext) -> dict[str, list[ScopeEntry]]:
        """What `using static` brings into a declaration's scope, wholesale."""
        entries: list[ScopeEntry] = []
        for level in [*context.levels, self._global]:
            for written in level.statics:
                target = self.named(written.removeprefix("global::"), CsContext([_Level("")]), None, frozenset())
                entries.append(MemberOf(target.fqn) if isinstance(target, _CsType) else EXTERNAL)
        return {ANY_NAME: entries} if entries else {}
