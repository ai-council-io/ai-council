"""Kotlin names resolved the way kotlinc resolves them: the supertypes a class names (INHERITS,
IMPLEMENTS) and the one function a call names (CALLS, through the core in `_calls`) — ADR-158.

## What it does not do

- It infers no types. A receiver has a class only where the source writes one: a parameter, a local
  `val`/`var`, a class property or constructor `val`/`var` annotation, a constructor call `T(...)`,
  `x as T`. `val s = make()` has no type, and neither has a call chain `a.b().c()`.
- A lambda may carry its own receiver (`apply`, `with`, `run`, `buildString`, any DSL), and whether one
  does is decided by the called function's signature, which the analysis does not have. So inside a
  lambda an unqualified call, `this.m()` and a class property as receiver are not read as the enclosing
  class's: they draw no edge (`unknown_receiver`). A local or parameter as receiver still counts —
  Kotlin puts local declarations before any implicit receiver.
- An extension function is found only as a plain name in scope (`fmt()`); a call through a receiver
  (`s.fmt()`) is not matched to an extension.
- A class name as receiver (`A.create()`) reaches only its companion object, which has no Function
  node here; an `object`'s own methods are reached.
- A constructor call (`Svc()`) is instantiation — USES_TYPE in the schema — and not a call site; an
  unresolved callee spelt with a capital letter is read as a library constructor and not counted.
- Kotlin and Java are analysed in separate passes, so a Kotlin call into Java code is `library`.
- tree-sitter-kotlin joins a line starting with `(` to the line above it; such a call is read the way
  the parser reads it.

## What it does

`KtCallFacts` reads one file: its package and imports (single, aliased, star), the types that have a
node (classes, interfaces, objects, enums and the types nested in them), their methods with arities,
their properties with written types, the top-level functions, and each function's call sites with the
receiver as the source wrote it. `KtNames` resolves names the way kotlinc orders them — nested types,
explicit imports, the package, star imports, then the default imports that are library code — and hands
the core its index: members before top-level functions, an `inner` class's outer class after its own
hierarchy, an edge only where exactly one function answers.

An overload is a function of its own: a name declared more than once in a class, or at one file's top
level, is `name@hash` of its receiver and parameter types (`kotlin_member_names`, which the node
builder in `kotlin.py` calls too). A call several overloads of one name could take by argument count
is drawn to each, as a candidate. Overloads of one top-level name split over files of one package keep
one name, as the graph does (`_identity`).
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, NamedTuple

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
    from collections.abc import Iterable, Iterator, Sequence

    from tree_sitter import Node

KOTLIN_ANY_MEMBERS = frozenset({"equals", "hashCode", "toString"})
"""What every Kotlin class inherits from `kotlin.Any`."""

_TYPE_DECLARATIONS = frozenset({"class_declaration", "object_declaration"})
_BODIES = frozenset({"class_body", "enum_class_body"})
_LAMBDAS = frozenset({"lambda_literal", "anonymous_function"})
_SKIPPED = frozenset({"object_literal", "class_declaration", "object_declaration", "companion_object"})
_TYPE_ANNOTATION = re.compile(r"@(?:\w+:)?(?:\[[^\]]*\]|[\w.]+(?:\([^()]*\))?)")

_TypeRef = tuple[str, ...]


class _Arity(NamedTuple):
    arities: frozenset[int]
    variadic_min: int | None

    def merged(self, other: _Arity) -> _Arity:
        least = [v for v in (self.variadic_min, other.variadic_min) if v is not None]
        return _Arity(self.arities | other.arities, min(least) if least else None)


@dataclass
class _KtType:
    dotted: str
    kind: str
    """`class` | `interface` | `object` | `enum`."""
    path: str
    enclosing: str | None
    is_inner: bool
    supers: list[tuple[_TypeRef, bool]]
    """(name as written, written as a constructor call)."""
    methods: dict[str, list[tuple[str, _Arity]]] = field(default_factory=dict)
    """Name -> each overload's name in its class (`name` or `name@hash`) and arity."""
    props: dict[str, _TypeRef | None] = field(default_factory=dict)
    type_params: frozenset[str] = frozenset()
    no_primary_constructor: bool = False
    """Only secondary constructors: a superclass is then written without parentheses and called
    through `super(...)` — so a supertype without them is not known to be an interface."""


class _Site(NamedTuple):
    caller: str
    owner: str | None
    """Dotted name of the caller's type; None for a top-level function."""
    line: int
    name: str
    arity: int
    form: str
    """`implicit` | `local` | `this` | `this_of` | `super` | `super_of` | `name` | `typed` | `ctor` | `unknown`."""
    detail: str | _TypeRef | None = None
    in_lambda: bool = False
    type_params: frozenset[str] = frozenset()


class _Scope:
    """What a function binds, and its enclosing function's."""

    __slots__ = ("names", "parent")

    def __init__(self, parent: _Scope | None) -> None:
        self.names: dict[str, _TypeRef | None] = {}
        self.parent = parent

    def declare(self, name: str, type_ref: _TypeRef | None) -> None:
        if name in self.names and self.names[name] != type_ref:
            self.names[name] = None
        else:
            self.names[name] = type_ref

    def find(self, name: str) -> tuple[bool, _TypeRef | None]:
        scope: _Scope | None = self
        while scope is not None:
            if name in scope.names:
                return True, scope.names[name]
            scope = scope.parent
        return False, None


class KtCallFacts:
    """What one Kotlin file declares, imports and calls."""

    def __init__(self, path: str, package: str, project_id: str, root: Node) -> None:
        self.path = path
        self.package = package
        self._pid = project_id
        self.explicit: dict[str, str] = {}
        """Visible name -> the dotted name it imports."""
        self.star: list[str] = []
        self.types: dict[str, _KtType] = {}
        self.functions: dict[str, list[tuple[str, _Arity]]] = {}
        """Top-level name -> each overload's name in the package (`name` or `name@hash`) and arity."""
        self.props: dict[str, _TypeRef | None] = {}
        self.sites: list[_Site] = []
        for child in root.named_children:
            if child.type == "import_list":
                for header in child.named_children:
                    self._read_import(header)
            elif child.type == "import_header":
                self._read_import(child)
        top_level = kotlin_member_names(root.named_children)
        for child in root.named_children:
            if child.type in _TYPE_DECLARATIONS:
                self._read_type(child, enclosing=None)
            elif child.id in top_level:
                self._read_top_level_function(child, top_level[child.id])
            elif child.type == "property_declaration":
                for name, ref in _property(child):
                    self.props[name] = ref

    def _read_import(self, header: Node) -> None:
        ident = next((c for c in header.named_children if c.type == "identifier"), None)
        if ident is None:
            return
        dotted = ".".join(node_text(p) for p in ident.named_children)
        if any(c.type == "wildcard_import" for c in header.named_children):
            self.star.append(dotted)
            return
        alias = next((c for c in header.named_children if c.type == "import_alias"), None)
        alias_name = next((node_text(c) for c in alias.named_children), None) if alias is not None else None
        self.explicit[alias_name or dotted.rsplit(".", 1)[-1]] = dotted

    def _dotted(self, name: str, enclosing: str | None) -> str:
        if enclosing is not None:
            return f"{enclosing}.{name}"
        return f"{self.package}.{name}" if self.package else name

    def _read_type(self, decl: Node, enclosing: str | None) -> None:
        name_node = next((c for c in decl.named_children if c.type == "type_identifier"), None)
        name = node_text(name_node) if name_node is not None else "<anonymous>"
        dotted = self._dotted(name, enclosing)
        keywords = {c.type for c in decl.children}
        body = next((c for c in decl.named_children if c.type in _BODIES), None)
        if decl.type == "object_declaration":
            kind = "object"
        elif "interface" in keywords:
            kind = "interface"
        elif "enum" in _modifier_words(decl) or (body is not None and body.type == "enum_class_body"):
            kind = "enum"
        else:
            kind = "class"
        facts = _KtType(
            dotted=dotted, kind=kind, path=self.path, enclosing=enclosing,
            is_inner="inner" in _modifier_words(decl), supers=list(_supertypes(decl)),
            type_params=_type_params(decl),
        )
        self.types.setdefault(dotted, facts)
        constructor = next((c for c in decl.named_children if c.type == "primary_constructor"), None)
        facts.no_primary_constructor = constructor is None and body is not None and any(
            member.type == "secondary_constructor" for member in body.named_children
        )
        for param in constructor.named_children if constructor is not None else ():
            if param.type == "class_parameter" and any(c.type == "binding_pattern_kind" for c in param.named_children):
                name_of = next((c for c in param.named_children if c.type == "simple_identifier"), None)
                if name_of is not None:
                    facts.props[node_text(name_of)] = _unless(_type_of(param), facts.type_params)
        methods = kotlin_member_names(body.named_children) if body is not None else {}
        for member in body.named_children if body is not None else ():
            if member.id in methods:
                self._read_method(member, facts, methods[member.id])
            elif member.type == "property_declaration":
                for prop, ref in _property(member):
                    facts.props[prop] = _unless(ref, facts.type_params)
            elif member.type in _TYPE_DECLARATIONS:
                self._read_type(member, enclosing=dotted)

    def _read_method(self, meth: Node, owner: _KtType, local: str) -> None:
        owner.methods.setdefault(function_name(meth), []).append((local, _arity(meth)))
        caller = f"{self._pid}::kotlin_function/{owner.dotted}.{local}"
        self._read_body(meth, caller, owner.dotted, owner.type_params | _type_params(meth))

    def _read_top_level_function(self, fn: Node, local: str) -> None:
        self.functions.setdefault(function_name(fn), []).append((local, _arity(fn)))
        dotted = f"{self.package}.{local}" if self.package else local
        self._read_body(fn, f"{self._pid}::kotlin_function/{dotted}", None, _type_params(fn))

    # -- call sites ----------------------------------------------------------------------------

    def _read_body(self, fn: Node, caller: str, owner: str | None, type_params: frozenset[str]) -> None:
        scope = _Scope(None)
        _declare_parameters(fn, scope, type_params)
        body = next((c for c in fn.named_children if c.type == "function_body"), None)
        if body is None:
            return
        _declare_locals(body, scope, type_params)
        self._visit(body, caller, owner, scope, type_params, in_lambda=False)

    def _visit(
        self, node: Node, caller: str, owner: str | None, scope: _Scope, type_params: frozenset[str],
        *, in_lambda: bool,
    ) -> None:
        kind = node.type
        if kind in _SKIPPED:
            return
        if kind in _LAMBDAS or kind == "function_declaration":
            inner = _Scope(scope)
            _declare_parameters(node, inner, type_params)
            for child in node.named_children:
                _declare_locals(child, inner, type_params)
            for child in node.named_children:
                self._visit(child, caller, owner, inner, type_params, in_lambda=True)
            return
        if kind == "call_expression":
            site = self._site(node, caller, owner, scope, type_params, in_lambda=in_lambda)
            if site is not None:
                self.sites.append(site)
        for child in node.named_children:
            self._visit(child, caller, owner, scope, type_params, in_lambda=in_lambda)

    def _site(
        self, call: Node, caller: str, owner: str | None, scope: _Scope, type_params: frozenset[str],
        *, in_lambda: bool,
    ) -> _Site | None:
        children = call.named_children
        suffix = next((c for c in children if c.type == "call_suffix"), None)
        if not children or suffix is None:
            return None
        callee = children[0]
        arity = sum(1 for c in suffix.named_children if c.type == "annotated_lambda")
        arguments = next((c for c in suffix.named_children if c.type == "value_arguments"), None)
        arity += sum(1 for c in arguments.named_children if c.type == "value_argument") if arguments else 0
        line = call.start_point[0] + 1
        site = _Site(caller, owner, line, "", arity, "unknown", in_lambda=in_lambda, type_params=type_params)
        if callee.type == "simple_identifier":
            name = node_text(callee)
            bound, _ = scope.find(name)
            return site._replace(name=name, form="local" if bound else "implicit")
        if callee.type != "navigation_expression":
            return site
        parts = callee.named_children
        member = parts[-1] if parts and parts[-1].type == "navigation_suffix" else None
        name_node = next((c for c in member.named_children if c.type == "simple_identifier"), None) if member else None
        if name_node is None or len(parts) < 2:
            return site
        site = site._replace(name=node_text(name_node))
        return _receiver_site(site, _unwrap(parts[0]), scope, type_params)


def _receiver_site(site: _Site, obj: Node | None, scope: _Scope, type_params: frozenset[str]) -> _Site:
    if obj is None:
        return site
    kind = obj.type
    if kind == "this_expression":
        label = next((c for c in obj.named_children if c.type == "type_identifier"), None)
        if label is not None:
            return site._replace(form="this_of", detail=node_text(label))
        return site._replace(form="unknown" if site.in_lambda else "this")
    if kind == "super_expression":
        written = next((c for c in obj.named_children if c.type == "user_type"), None)
        if written is not None:
            return site._replace(form="super_of", detail=_unless(_type_ref(written), type_params))
        return site._replace(form="super")
    if kind == "simple_identifier":
        bound, ref = scope.find(node_text(obj))
        if bound:
            return site._replace(form="typed" if ref else "unknown", detail=ref)
        if site.in_lambda:
            return site
        return site._replace(form="name", detail=node_text(obj))
    if kind == "as_expression":
        written = next((c for c in reversed(obj.named_children) if c.type in ("user_type", "nullable_type")), None)
        ref = _unless(_type_ref(written), type_params)
        return site._replace(form="typed" if ref else "unknown", detail=ref)
    if kind == "call_expression" and obj.named_children and obj.named_children[0].type == "simple_identifier":
        return site._replace(form="ctor", detail=node_text(obj.named_children[0]))
    if kind == "navigation_expression" and not site.in_lambda:
        parts = obj.named_children
        if len(parts) == 2 and parts[0].type == "this_expression" and not parts[0].named_children:
            prop = next((c for c in parts[1].named_children if c.type == "simple_identifier"), None)
            if prop is not None:
                return site._replace(form="name", detail=node_text(prop))
    return site


# -- reading the tree ----------------------------------------------------------------------------


def _unwrap(node: Node | None) -> Node | None:
    while node is not None and node.type in ("parenthesized_expression", "postfix_expression"):
        node = node.named_children[0] if node.named_children else None
    return node


def _modifier_words(decl: Node) -> set[str]:
    mods = next((c for c in decl.named_children if c.type == "modifiers"), None)
    if mods is None:
        return set()
    return {node_text(word) for m in mods.named_children for word in (m.children or [m]) if m.type != "annotation"}


def _type_params(decl: Node) -> frozenset[str]:
    params = next((c for c in decl.named_children if c.type == "type_parameters"), None)
    names = (
        next((c for c in p.named_children if c.type == "type_identifier"), None)
        for p in (params.named_children if params is not None else ())
    )
    return frozenset(node_text(n) for n in names if n is not None)


def _type_ref(node: Node | None) -> _TypeRef | None:
    if node is None:
        return None
    if node.type == "nullable_type":
        return _type_ref(node.named_children[0] if node.named_children else None)
    if node.type == "user_type":
        parts = tuple(node_text(c) for c in node.named_children if c.type == "type_identifier")
        return parts or None
    return None


def _unless(ref: _TypeRef | None, type_params: frozenset[str]) -> _TypeRef | None:
    return None if ref is not None and ref[0] in type_params else ref


def _type_of(node: Node) -> _TypeRef | None:
    """The type a parameter or variable declaration writes."""
    written = next((c for c in node.named_children if c.type in ("user_type", "nullable_type")), None)
    return _type_ref(written)


def _initialiser_type(value: Node | None) -> _TypeRef | None:
    """The type an initialiser states: a constructor-shaped call `T(...)`, or `x as T`."""
    value = _unwrap(value)
    if value is None:
        return None
    if value.type == "call_expression" and value.named_children and value.named_children[0].type == "simple_identifier":
        return ("()", node_text(value.named_children[0]))
    if value.type == "as_expression":
        written = next((c for c in reversed(value.named_children) if c.type in ("user_type", "nullable_type")), None)
        return _type_ref(written)
    return None


def _property(decl: Node) -> Iterator[tuple[str, _TypeRef | None]]:
    """The name and written type of a `val`/`var` declaration."""
    variable = next((c for c in decl.named_children if c.type == "variable_declaration"), None)
    if variable is None:
        return
    name = next((c for c in variable.named_children if c.type == "simple_identifier"), None)
    if name is None:
        return
    written = _type_of(variable)
    if written is None:
        declared = ("modifiers", "binding_pattern_kind", "variable_declaration")
        values = [c for c in decl.named_children if c.type not in declared]
        written = _initialiser_type(values[0]) if values else None
    yield node_text(name), written


def _supertypes(decl: Node) -> Iterator[tuple[_TypeRef, bool]]:
    for spec in decl.named_children:
        if spec.type != "delegation_specifier":
            continue
        ctor = next((c for c in spec.named_children if c.type == "constructor_invocation"), None)
        written = ctor if ctor is not None else spec
        user_type = next((c for c in written.named_children if c.type == "user_type"), None)
        if user_type is None:
            delegation = next((c for c in spec.named_children if c.type == "explicit_delegation"), None)
            delegated = delegation.named_children if delegation is not None else []
            user_type = next((c for c in delegated if c.type == "user_type"), None)
        ref = _type_ref(user_type)
        if ref is not None:
            yield ref, ctor is not None


def _arity(fn: Node) -> _Arity:
    params = next((c for c in fn.named_children if c.type == "function_value_parameters"), None)
    total = required = 0
    variadic = False
    vararg_next = False
    previous_was_parameter = False
    for child in params.named_children if params is not None else ():
        if child.type == "parameter_modifiers":
            vararg_next = _is_vararg(child)
            previous_was_parameter = False
        elif child.type == "parameter":
            if vararg_next:
                variadic = True
            else:
                total += 1
                required += 1
            vararg_next = False
            previous_was_parameter = True
        elif previous_was_parameter:
            required -= 1
            previous_was_parameter = False
    if variadic:
        return _Arity(frozenset(range(required, total + 1)), required)
    return _Arity(frozenset(range(required, total + 1)), None)


def _is_vararg(modifiers: Node) -> bool:
    """A `parameter_modifiers` node that makes the parameter after it a `vararg`."""
    return any(c.type == "parameter_modifier" and node_text(c) == "vararg" for c in modifiers.named_children)


def function_name(fn: Node) -> str:
    """The name a `function_declaration` declares ("" for none)."""
    name_node = next((c for c in fn.named_children if c.type == "simple_identifier"), None)
    return node_text(name_node) if name_node is not None else ""


def _written_type(node: Node) -> str:
    return "".join(_TYPE_ANNOTATION.sub("", node_text(node)).split())


def kotlin_parameter_types(fn: Node) -> tuple[str, ...]:
    """A function's receiver and parameter types as written, without what does not tell overloads apart:
    names, default values, annotations, whitespace. An extension's receiver comes first and ends in `.`
    (`String.`), a `vararg` ends in `...`. Generic arguments stay: Kotlin tells `f(List<String>)` from
    `f(List<Int>)` apart once `@JvmName` lets the JVM do so."""
    types: list[str] = []
    receiver = next((c for c in fn.named_children if c.type == "receiver_type"), None)
    if receiver is not None:
        types.append(_written_type(receiver) + ".")
    params = next((c for c in fn.named_children if c.type == "function_value_parameters"), None)
    vararg = False
    for child in params.named_children if params is not None else ():
        if child.type == "parameter_modifiers":
            vararg = _is_vararg(child)
        elif child.type == "parameter":
            written = next((c for c in child.named_children if c.type != "simple_identifier"), None)
            types.append((_written_type(written) if written is not None else "?") + ("..." if vararg else ""))
            vararg = False
    return tuple(types)


def kotlin_member_names(nodes: Iterable[Node]) -> dict[int, str]:
    """For each named function among the children of one scope — a class body, or a file's top level —
    the name it is known by in that scope, keyed by its node's id: `name`, or `name@hash` when the scope
    declares the name more than once (`_identity.overload_names`). The node builder (`kotlin.py`) and
    the resolver both name functions with it, so an edge always reaches a node that was written."""
    functions = [n for n in nodes if n.type == "function_declaration" and function_name(n)]
    names = overload_names([(function_name(fn), kotlin_parameter_types(fn)) for fn in functions])
    return {fn.id: name for fn, name in zip(functions, names, strict=True)}


def _overloads(entries: Iterable[tuple[str, _Arity]]) -> tuple[MethodInfo, ...]:
    """One `MethodInfo` per fqn. Two files of one package that each declare a top-level `f` once both
    name it `pkg.f` (`_identity`), and the graph holds one node for them: so does the resolver, with the
    arities of both."""
    merged: dict[str, _Arity] = {}
    for fqn, arity in entries:
        merged[fqn] = merged[fqn].merged(arity) if fqn in merged else arity
    return tuple(MethodInfo(fqn, arity.arities, arity.variadic_min) for fqn, arity in merged.items())


def _declare_parameters(fn: Node, scope: _Scope, type_params: frozenset[str]) -> None:
    for container in fn.named_children:
        if container.type in ("function_value_parameters", "lambda_parameters"):
            for param in container.named_children:
                if param.type in ("parameter", "variable_declaration"):
                    name = next((c for c in param.named_children if c.type == "simple_identifier"), None)
                    if name is not None:
                        scope.declare(node_text(name), _unless(_type_of(param), type_params))
                elif param.type == "multi_variable_declaration":
                    for var in param.named_children:
                        name = next((c for c in var.named_children if c.type == "simple_identifier"), None)
                        if name is not None:
                            scope.declare(node_text(name), None)
    if fn.type == "lambda_literal" and not any(c.type == "lambda_parameters" for c in fn.named_children):
        scope.declare("it", None)


def _declare_locals(node: Node, scope: _Scope, type_params: frozenset[str]) -> None:
    """Every name a function's own body binds, in any block — not its nested functions' or lambdas'."""
    for child in node.named_children:
        kind = child.type
        if kind == "property_declaration":
            for name, ref in _property(child):
                scope.declare(name, _unless(ref, type_params))
            multi = next((c for c in child.named_children if c.type == "multi_variable_declaration"), None)
            for var in multi.named_children if multi is not None else ():
                name = next((c for c in var.named_children if c.type == "simple_identifier"), None)
                if name is not None:
                    scope.declare(node_text(name), None)
        elif kind == "function_declaration":
            name = next((c for c in child.named_children if c.type == "simple_identifier"), None)
            if name is not None:
                scope.declare(node_text(name), None)
            continue
        elif kind in ("for_statement", "catch_block"):
            for var in child.named_children:
                if var.type == "variable_declaration":
                    name = next((c for c in var.named_children if c.type == "simple_identifier"), None)
                    if name is not None:
                        scope.declare(node_text(name), _unless(_type_of(var), type_params))
                elif var.type == "simple_identifier" and kind == "catch_block":
                    scope.declare(node_text(var), None)
        if kind in _LAMBDAS or kind in _SKIPPED:
            continue
        _declare_locals(child, scope, type_params)


# -- the project ---------------------------------------------------------------------------------

_T = tuple[str | None, bool]
"""(project type's dotted name or None, whether the name is known to be code outside the project)."""
_UNKNOWN: _T = (None, False)
_FOREIGN: _T = (None, True)


class KtNames:
    """Every Kotlin type, top-level function and property of the project, and the names each file uses."""

    def __init__(self, project_id: str, files: Sequence[KtCallFacts]) -> None:
        self._pid = project_id
        self._files = files
        self._types: dict[str, _KtType] = {}
        self._packages: set[str] = set()
        top_level: dict[str, list[tuple[str, _Arity]]] = defaultdict(list)
        self._props: dict[str, _TypeRef | None] = {}
        self._prop_file: dict[str, str] = {}
        by_path: dict[str, KtCallFacts] = {}
        for facts in files:
            by_path[facts.path] = facts
            self._packages.add(facts.package)
            for dotted, t in facts.types.items():
                self._types.setdefault(dotted, t)
            prefix = f"{facts.package}." if facts.package else ""
            for name, overloads in facts.functions.items():
                top_level[prefix + name].extend((self._function(prefix + local), arity) for local, arity in overloads)
            for name, ref in facts.props.items():
                dotted = f"{facts.package}.{name}" if facts.package else name
                self._props.setdefault(dotted, ref)
                self._prop_file.setdefault(dotted, facts.path)
        self._by_path = by_path
        self._functions: dict[str, tuple[MethodInfo, ...]] = {
            dotted: _overloads(entries) for dotted, entries in top_level.items()
        }
        """A top-level function's dotted name -> its overloads."""
        self._supers_memo: dict[str, tuple[str | None, tuple[str, ...], bool]] = {}
        self._library_superclass: dict[str, bool] = {}
        """Whose class chain continues into a library class (an enum's does too)."""

    def _class(self, dotted: str) -> str:
        return f"{self._pid}::kotlin_class/{dotted}"

    def _function(self, dotted: str) -> str:
        return f"{self._pid}::kotlin_function/{dotted}"

    # -- types ---------------------------------------------------------------------------------

    def resolve_type(self, ref: _TypeRef, facts: KtCallFacts, owner: str | None) -> _T:
        first, rest = ref[0], ref[1:]
        suffix = "".join(f".{r}" for r in rest)
        scope: str | None = owner
        while scope is not None:
            nested = f"{scope}.{first}"
            if nested in self._types:
                return self._exists(nested + suffix)
            scope = self._types[scope].enclosing if scope in self._types else None
        if first in facts.explicit:
            target = facts.explicit[first] + suffix
            return (target, False) if target in self._types else _FOREIGN
        same = f"{facts.package}.{first}" if facts.package else first
        if same in self._types:
            return self._exists(same + suffix)
        found = {f"{star}.{first}" for star in facts.star if f"{star}.{first}" in self._types}
        foreign_star = any(star not in self._packages and star not in self._types for star in facts.star)
        if len(found) == 1 and not foreign_star:
            return self._exists(next(iter(found)) + suffix)
        if found:
            return _UNKNOWN
        qualified = ".".join(ref)
        if qualified in self._types:
            return (qualified, False)
        return _FOREIGN

    def _exists(self, dotted: str) -> _T:
        return (dotted, False) if dotted in self._types else _UNKNOWN

    def _supertypes(self, dotted: str) -> tuple[str | None, tuple[str, ...], bool]:
        """The project superclass, the project interfaces, and whether a declared base is unknown."""
        if dotted in self._supers_memo:
            return self._supers_memo[dotted]
        t = self._types[dotted]
        facts = self._by_path[t.path]
        superclass: str | None = None
        interfaces: list[str] = []
        unknown = t.kind == "enum"
        library_superclass = t.kind == "enum"  # kotlin.Enum
        for ref, called in t.supers:
            resolved, _ = self.resolve_type(ref, facts, t.enclosing)
            if resolved is None:
                unknown = unknown or called or t.kind != "interface"
                library_superclass = library_superclass or called or (t.kind == "class" and t.no_primary_constructor)
                continue
            if called or self._types[resolved].kind in ("class", "enum"):
                superclass = resolved
            else:
                interfaces.append(resolved)
        result = (superclass, tuple(interfaces), unknown)
        self._supers_memo[dotted] = result
        self._library_superclass[dotted] = library_superclass
        return result

    def inheritance_edges(self) -> list[EdgeData]:
        edges: list[EdgeData] = []
        for dotted in self._types:
            superclass, interfaces, _ = self._supertypes(dotted)
            if superclass is not None:
                edges.append(EdgeData(self._class(dotted), self._class(superclass), "INHERITS"))
            edges.extend(EdgeData(self._class(dotted), self._class(i), "IMPLEMENTS") for i in interfaces)
        return edges

    # -- the index -----------------------------------------------------------------------------

    def index(self) -> CallIndex:
        classes: dict[str, ClassInfo] = {}
        for dotted, t in self._types.items():
            superclass, interfaces, unknown = self._supertypes(dotted)
            classes[self._class(dotted)] = ClassInfo(
                fqn=self._class(dotted),
                methods={
                    name: _overloads((self._function(f"{dotted}.{local}"), arity) for local, arity in overloads)
                    for name, overloads in t.methods.items()
                },
                superclasses=(self._class(superclass),) if superclass is not None else (),
                interfaces=tuple(self._class(i) for i in interfaces),
                has_unknown_base=unknown,
                unknown_superclass=self._library_superclass.get(dotted, False),
                enclosing=self._class(t.enclosing) if t.is_inner and t.enclosing is not None else None,
            )
        return CallIndex(classes=classes, scopes={}, root_members=KOTLIN_ANY_MEMBERS)

    def resolve_calls(self) -> CallResolution:
        index = self.index()
        scopes: dict[str, dict[str, list[ScopeEntry]]] = defaultdict(lambda: {ANY_NAME: [EXTERNAL]})
        sites: list[CallSite] = []
        for facts in self._files:
            for site in facts.sites:
                built = self._call_site(facts, site, scopes, index)
                if built is not None:
                    sites.append(built)
        index.scopes = dict(scopes)
        return resolve_calls(sites, index)

    def _scope_entries(self, facts: KtCallFacts, name: str) -> list[ScopeEntry] | None:
        """What an unqualified `name(...)` can mean at file level, in kotlinc's order; None for nothing."""
        if name in facts.explicit:
            target = facts.explicit[name]
            if target in self._functions:
                return list(self._functions[target])
            owner, _, member = target.rpartition(".")
            if owner in self._types and self._types[owner].kind == "object" and member in self._types[owner].methods:
                return [MemberOf(self._class(owner))]
            return [] if target in self._types else [EXTERNAL]
        same = f"{facts.package}.{name}" if facts.package else name
        if same in self._functions:
            return list(self._functions[same])
        entries: list[ScopeEntry] = []
        for star in facts.star:
            target = f"{star}.{name}"
            if target in self._functions:
                entries.extend(self._functions[target])
            elif star not in self._packages and star not in self._types:
                entries.append(EXTERNAL)
        return entries or None

    def _call_site(
        self, facts: KtCallFacts, site: _Site, scopes: dict[str, dict[str, list[ScopeEntry]]], index: CallIndex,
    ) -> CallSite | None:
        owner = self._class(site.owner) if site.owner is not None else None
        base = CallSite(
            caller=site.caller, name=site.name, arity=site.arity, line=site.line, receiver=Receiver.TYPED,
        )
        form = site.form
        if form == "implicit":
            return self._implicit(facts, site, base, owner, scopes, index)
        if form == "this" and owner is not None:
            return replace(base, receiver=Receiver.SELF, caller_class=owner)
        if form == "this_of" and isinstance(site.detail, str):
            target = self._enclosing_named(site.owner, site.detail)
            return replace(base, receiver=Receiver.SELF, caller_class=self._class(target)) if target else base
        if form == "super" and owner is not None:
            return replace(base, receiver=Receiver.SUPER, caller_class=owner)
        if form in ("super_of", "typed") and isinstance(site.detail, tuple):
            return self._typed(base, self._written(site.detail, facts, site.owner))
        if form == "ctor" and isinstance(site.detail, str):
            resolved, _ = self.resolve_type((site.detail,), facts, site.owner)
            return self._typed(base, (resolved, False)) if resolved else base
        if form == "name" and isinstance(site.detail, str):
            return self._named_receiver(facts, site, base)
        return base

    def _implicit(
        self, facts: KtCallFacts, site: _Site, base: CallSite, owner: str | None,
        scopes: dict[str, dict[str, list[ScopeEntry]]], index: CallIndex,
    ) -> CallSite | None:
        entries = self._scope_entries(facts, site.name)
        if entries is None or entries == []:
            resolved, _ = self.resolve_type((site.name,), facts, site.owner)
            if resolved is not None and not self._declares(owner, site.name, index):
                return None
            if entries is None and site.name[:1].isupper() and not self._declares(owner, site.name, index):
                return None
        if site.in_lambda:
            return base
        file_scope = scopes[facts.path]
        if entries is not None:
            file_scope[site.name] = entries
        return replace(base, receiver=Receiver.IMPLICIT, caller_class=owner, scope=facts.path)

    @staticmethod
    def _declares(owner: str | None, name: str, index: CallIndex) -> bool:
        seen: set[str] = set()
        current = owner
        while current is not None and current not in seen and current in index.classes:
            seen.add(current)
            info = index.classes[current]
            if name in info.methods:
                return True
            current = info.superclasses[0] if info.superclasses else info.enclosing
        return False

    def _enclosing_named(self, owner: str | None, name: str) -> str | None:
        current = owner
        while current is not None and current in self._types:
            if current.rsplit(".", 1)[-1] == name:
                return current
            current = self._types[current].enclosing
        return None

    def _typed(self, base: CallSite, target: _T) -> CallSite:
        resolved, foreign = target
        if resolved is not None:
            return replace(base, target_class=self._class(resolved))
        if foreign:
            return replace(base, external=True)
        return base

    def _named_receiver(self, facts: KtCallFacts, site: _Site, base: CallSite) -> CallSite:
        name = site.detail if isinstance(site.detail, str) else ""
        prop = self._property(site.owner, name)
        if prop is not None:
            ref, where = prop
            if ref is None:
                return base
            return self._typed(base, self._written(ref, self._by_path.get(where, facts), site.owner))
        resolved, foreign = self.resolve_type((name,), facts, site.owner)
        if resolved is not None:
            if self._types[resolved].kind == "object":
                return replace(base, receiver=Receiver.TYPE, target_class=self._class(resolved))
            return base
        top = f"{facts.package}.{name}" if facts.package else name
        if top in self._props:
            ref = self._props[top]
            if ref is None:
                return base
            return self._typed(base, self._written(ref, self._by_path[self._prop_file[top]], None))
        if name in facts.explicit and facts.explicit[name] in self._props:
            return base
        return replace(base, external=True) if foreign and name[:1].isupper() else base

    def _written(self, ref: _TypeRef, facts: KtCallFacts, owner: str | None) -> _T:
        """A written type, or the class a constructor-shaped initialiser names (`("()", "T")`)."""
        if ref[0] == "()":
            resolved, _ = self.resolve_type(ref[1:], facts, owner)
            return (resolved, False) if resolved is not None else _UNKNOWN
        return self.resolve_type(ref, facts, owner)

    def _property(self, owner: str | None, name: str) -> tuple[_TypeRef | None, str] | None:
        """A property of `owner`, its project superclasses or (for an `inner` class) its outer class."""
        seen: set[str] = set()
        current = owner
        while current is not None and current not in seen and current in self._types:
            seen.add(current)
            t = self._types[current]
            if name in t.props:
                return t.props[name], t.path
            superclass, _, _ = self._supertypes(current)
            current = superclass if superclass is not None else (t.enclosing if t.is_inner else None)
        return None
