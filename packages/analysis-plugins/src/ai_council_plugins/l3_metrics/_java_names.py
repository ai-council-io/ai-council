"""Java names resolved the way javac resolves them: the supertypes a declaration names (INHERITS,
IMPLEMENTS) and the one method a call names (CALLS, through the core in `_calls`) — ADR-158.

## What it does not do

- It reads no call outside a method or constructor body: field initialisers, initializer blocks,
  anonymous class bodies, local classes and enum-constant bodies have no Function node of their own
  in this plugin. A lambda's calls are its enclosing method's.
- `new T(...)` is not a call edge — instantiation is USES_TYPE's in the graph schema; here it only
  types a receiver (`new T().m()`). Explicit constructor calls (`this(...)`, `super(...)`) are not
  read.
- It keeps one type per variable name per method: a name declared twice with different types (two
  loops, a lambda parameter beside a field of that name) is resolved at neither use. A `var` takes
  its type only from `new T(...)` or a cast, never from what a called method returns.
- A receiver typed by a type parameter, a qualified super (`I.super.m()`), a chain of more than one
  field on `this`, and an array element are not resolved. A chain `a.b().c()` stops where `b`'s
  declared return type is not one project or library type: a type parameter (`<T> T get()`), or
  overloads of that arity declaring different types. What a library method returns is unknown.
- A field inherited from a library superclass is unknown. A simple name that is not a known field
  and names a project type is read as that type, so a library field named like a project class
  would be misread — Java's naming conventions make such a name a type's in practice.
- It finds a type only the way javac does — member types (declared and inherited), a single-type
  import, the package, on-demand imports — and never as "the only project class with that simple
  name". That looser rule drew INHERITS/IMPLEMENTS until 2026-09-23; on Keycloak it made 62 edges
  javac would not (`truststore.SSLSocketFactory` inheriting from itself) and missed 504 it would.
- A supertype nobody can name this way — a library type, a type javac would reject as ambiguous —
  is no edge, and the class is marked as having a base whose members are unknown.

## What it does

`JavaCallFacts` collects, per file, what javac would need: the imports, each type's supertypes,
fields and methods (by name, with arities and declared return types), and each method's call sites
with the receiver in the form the source wrote it (`this`, a variable, a type name, a cast,
`new T()`, another call — whose declared return type is then the receiver's). `JavaNames` resolves
those names against the whole project: `inheritance_edges()` are the supertypes, and
`resolve_calls()` builds the core's index and returns its resolution — an edge where exactly one
method answers, a count by reason where none or several do.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field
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
    resolve_targets,
)
from ._treesitter_base import find_child, find_children, node_text

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence

    from tree_sitter import Node

JAVA_OBJECT_MEMBERS = frozenset({
    "clone", "equals", "finalize", "getClass", "hashCode", "notify", "notifyAll", "toString", "wait",
})
"""What every Java class inherits from `java.lang.Object`."""

_PRIMITIVES = frozenset({"boolean", "byte", "char", "double", "float", "int", "long", "short", "void"})
_ARRAY = "[]"
_TYPE_NODES = frozenset({
    "type_identifier", "scoped_type_identifier", "generic_type", "array_type", "integral_type",
    "floating_point_type", "boolean_type", "void_type", "annotated_type",
})
# Subtrees of a method body whose calls belong to another class's method: an anonymous class body
# and a local type declaration.
_NOT_THIS_METHOD = frozenset({
    "class_body", "class_declaration", "interface_declaration", "enum_declaration",
    "record_declaration", "annotation_type_declaration",
})
# A type whose declaration implicitly extends a library class (`java.lang.Enum`, `java.lang.Record`,
# `java.lang.annotation.Annotation`): members the source does not declare may still exist.
_IMPLICIT_LIBRARY_BASE = frozenset({"enum_declaration", "record_declaration", "annotation_type_declaration"})
_LITERALS = frozenset({"string_literal", "text_block", "class_literal", "character_literal"})
_COMMENTS = frozenset({"line_comment", "block_comment"})
_GENERIC_ARGS = re.compile(r"<[^<>]*>")
_ANNOTATION = re.compile(r"@[\w.]+(?:\([^()]*\))?\s*")


class _Declared(NamedTuple):
    """A declared type as the source wrote it; `absolute` when it is already a project dotted name."""

    text: str | None
    absolute: bool = False


@dataclass
class _FileScope:
    path: str
    package: str
    single: dict[str, str] = field(default_factory=dict)
    """`import a.b.C;` — simple name -> dotted name."""
    on_demand: list[str] = field(default_factory=list)
    """`import a.b.*;` — the package or class whose members are imported."""
    static_single: dict[str, list[str]] = field(default_factory=lambda: defaultdict(list))
    """`import static a.b.C.m;` — member name -> the classes it is imported from."""
    static_on_demand: list[str] = field(default_factory=list)
    """`import static a.b.C.*;` — the classes whose static members are imported."""


@dataclass
class _TypeFacts:
    dotted: str
    file: str
    enclosing: str | None
    is_interface: bool
    library_base: bool
    extends: list[str]
    implements: list[str]
    type_params: frozenset[str]
    fields: dict[str, _Declared]
    overloads: dict[str, list[_Overload]] = field(default_factory=lambda: defaultdict(list))
    """Each method name with one record per declaration — its overloads."""


class _Overload(NamedTuple):
    """One declaration of a method name: the fqn of its node, what it takes and what it returns."""

    fqn: str
    fixed: int
    variadic: bool
    text: str | None
    type_params: frozenset[str]

    def info(self) -> MethodInfo:
        if self.variadic:
            return MethodInfo(fqn=self.fqn, variadic_min=self.fixed)
        return MethodInfo(fqn=self.fqn, arities=frozenset({self.fixed}))


class _Site(NamedTuple):
    caller: str
    owner: str
    file: str
    type_params: frozenset[str]
    name: str
    arity: int
    line: int
    kind: str
    ref: str | None
    inner: int = -1
    """For a chain, the index of the call whose result is the receiver."""


class JavaCallFacts:
    """What one file contributes to call resolution; filled while the plugin walks the file."""

    def __init__(self, path: str, package: str, root: Node) -> None:
        self.scope = _read_scope(path, package, root)
        self.types: list[_TypeFacts] = []
        self.sites: list[_Site] = []
        self._by_dotted: dict[str, _TypeFacts] = {}

    def add_type(self, decl: Node, dotted: str, enclosing: str | None, members: Sequence[Node]) -> None:
        facts = _TypeFacts(
            dotted=dotted, file=self.scope.path, enclosing=enclosing,
            is_interface=decl.type in ("interface_declaration", "annotation_type_declaration"),
            library_base=decl.type in _IMPLICIT_LIBRARY_BASE,
            extends=_extends(decl), implements=_implements(decl),
            type_params=_type_params(decl), fields=_fields(decl, dotted, members),
        )
        self.types.append(facts)
        self._by_dotted[dotted] = facts

    def add_method(self, meth: Node, caller: str, owner: str) -> None:
        """A method or constructor of `owner`: its arity (methods only) and its call sites."""
        facts = self._by_dotted[owner]
        own_params = _type_params(meth)
        if meth.type == "method_declaration":
            name_node = meth.child_by_field_name("name")
            if name_node is not None:
                _record_method(facts, node_text(name_node), meth, own_params, caller)
        type_params = facts.type_params | own_params
        self.sites.extend(_method_sites(meth, caller, owner, self.scope.path, type_params, len(self.sites)))




# ---------------------------------------------------------------------------
# Reading the source
# ---------------------------------------------------------------------------


def _read_scope(path: str, package: str, root: Node) -> _FileScope:
    scope = _FileScope(path=path, package=package)
    for decl in find_children(root, "import_declaration"):
        name_node = find_child(decl, "scoped_identifier") or find_child(decl, "identifier")
        if name_node is None:
            continue
        dotted = node_text(name_node)
        is_static = find_child(decl, "static") is not None
        wholesale = find_child(decl, "asterisk") is not None
        if is_static and wholesale:
            scope.static_on_demand.append(dotted)
        elif is_static:
            owner, _, member = dotted.rpartition(".")
            if owner:
                scope.static_single[member].append(owner)
        elif wholesale:
            scope.on_demand.append(dotted)
        else:
            scope.single[dotted.rsplit(".", 1)[-1]] = dotted
    return scope


def _normalise(text: str) -> str:
    text = _ANNOTATION.sub("", text)
    previous = None
    while previous != text:
        previous, text = text, _GENERIC_ARGS.sub("", text)
    return "".join(text.split())


def _type_text(node: Node | None) -> str | None:
    if node is None:
        return None
    if node.type == "array_type":
        return _ARRAY
    return _normalise(node_text(node)) or None


def _declared(type_node: Node | None, value: Node | None) -> str | None:
    """The type a declaration names; `var` is read from `new T(...)` or a cast, else unknown."""
    text = _type_text(type_node)
    if text != "var":
        return text
    if value is None:
        return None
    if value.type == "object_creation_expression" and find_child(value, "class_body") is None:
        return _type_text(value.child_by_field_name("type"))
    if value.type == "cast_expression":
        return _type_text(value.child_by_field_name("type"))
    return None


def _type_list(clause: Node | None) -> list[str]:
    if clause is None:
        return []
    holder = find_child(clause, "type_list") or clause
    return [text for c in holder.named_children if c.type in _TYPE_NODES and (text := _type_text(c))]


def _extends(decl: Node) -> list[str]:
    return _type_list(find_child(decl, "superclass")) + _type_list(find_child(decl, "extends_interfaces"))


def _implements(decl: Node) -> list[str]:
    return _type_list(find_child(decl, "super_interfaces"))


def _type_params(decl: Node) -> frozenset[str]:
    params = decl.child_by_field_name("type_parameters")
    if params is None:
        return frozenset()
    names: set[str] = set()
    for param in find_children(params, "type_parameter"):
        ident = find_child(param, "type_identifier") or find_child(param, "identifier")
        if ident is not None:
            names.add(node_text(ident))
    return frozenset(names)


def _fields(decl: Node, dotted: str, members: Sequence[Node]) -> dict[str, _Declared]:
    fields: dict[str, _Declared] = {}
    for member in members:
        if member.type in ("field_declaration", "constant_declaration"):
            declared = _type_text(member.child_by_field_name("type"))
            for declarator in find_children(member, "variable_declarator"):
                name = declarator.child_by_field_name("name")
                if name is not None:
                    fields[node_text(name)] = _Declared(declared)
        elif member.type == "enum_constant":
            name = member.child_by_field_name("name")
            if name is not None:
                fields[node_text(name)] = _Declared(dotted, absolute=True)
    components = decl.child_by_field_name("parameters") if decl.type == "record_declaration" else None
    for param in find_children(components, "formal_parameter") if components is not None else []:
        name = param.child_by_field_name("name")
        if name is not None:
            fields[node_text(name)] = _Declared(_type_text(param.child_by_field_name("type")))
    return fields


def _record_method(
    facts: _TypeFacts, name: str, meth: Node, type_params: frozenset[str], fqn: str,
) -> None:
    """One declaration of `name`, under the fqn the plugin gave its node (an overload's carries its
    hash, `_identity.member_fqns`)."""
    params = meth.child_by_field_name("parameters")
    fixed = len(find_children(params, "formal_parameter")) if params is not None else 0
    variadic = params is not None and find_child(params, "spread_parameter") is not None
    facts.overloads[name].append(
        _Overload(fqn, fixed, variadic, _type_text(meth.child_by_field_name("type")), type_params),
    )


def _walk(root: Node) -> Iterator[Node]:
    """Every node of a method body in source order, skipping the bodies of other classes."""
    stack = [root]
    while stack:
        node = stack.pop()
        yield node
        stack.extend(c for c in reversed(node.children) if c.type not in _NOT_THIS_METHOD)


def _method_sites(
    meth: Node, caller: str, owner: str, path: str, type_params: frozenset[str], first: int,
) -> list[_Site]:
    """The method's call sites, numbered from `first` — the position of the first in its file."""
    body = meth.child_by_field_name("body")
    if body is None:
        return []
    declared: dict[str, set[str | None]] = defaultdict(set)
    params = meth.child_by_field_name("parameters")
    if params is not None:
        _declare_parameters(params, declared)
    invocations: list[Node] = []
    for node in _walk(body):
        if node.type == "method_invocation":
            invocations.append(node)
        else:
            _declare(node, declared)
    variables = {name: next(iter(types)) if len(types) == 1 else None for name, types in declared.items()}
    calls = [
        call for call in invocations
        if call.child_by_field_name("name") is not None and call.child_by_field_name("arguments") is not None
    ]
    position = {call.id: first + i for i, call in enumerate(calls)}
    sites: list[_Site] = []
    for call in calls:
        name_node = call.child_by_field_name("name")
        args = call.child_by_field_name("arguments")
        assert name_node is not None and args is not None
        kind, ref = _receiver(call, variables)
        receiver = call.child_by_field_name("object")
        sites.append(_Site(
            caller=caller, owner=owner, file=path, type_params=type_params, name=node_text(name_node),
            arity=sum(1 for c in args.named_children if c.type not in _COMMENTS),
            line=name_node.start_point[0] + 1, kind=kind, ref=ref,
            inner=position.get(receiver.id, -1) if kind == "chain" and receiver is not None else -1,
        ))
    return sites


def _declare_parameters(params: Node, declared: dict[str, set[str | None]]) -> None:
    for param in params.named_children:
        if param.type == "formal_parameter":
            name = param.child_by_field_name("name")
            if name is not None:
                declared[node_text(name)].add(_type_text(param.child_by_field_name("type")))
        elif param.type == "spread_parameter":
            declarator = find_child(param, "variable_declarator")
            name = declarator.child_by_field_name("name") if declarator is not None else None
            if name is not None:
                declared[node_text(name)].add(_ARRAY)


def _declare(node: Node, declared: dict[str, set[str | None]]) -> None:
    """Record the variables `node` declares, with the type the source writes for each."""
    kind = node.type
    if kind == "local_variable_declaration":
        type_node = node.child_by_field_name("type")
        for declarator in find_children(node, "variable_declarator"):
            name = declarator.child_by_field_name("name")
            if name is not None:
                declared[node_text(name)].add(_declared(type_node, declarator.child_by_field_name("value")))
    elif kind in ("enhanced_for_statement", "resource"):
        name = node.child_by_field_name("name")
        if name is not None:
            declared[node_text(name)].add(
                _declared(node.child_by_field_name("type"), node.child_by_field_name("value")))
    elif kind == "catch_formal_parameter":
        name = node.child_by_field_name("name")
        catch_type = find_child(node, "catch_type")
        types = [c for c in catch_type.named_children if c.type in _TYPE_NODES] if catch_type else []
        if name is not None:
            declared[node_text(name)].add(_type_text(types[0]) if len(types) == 1 else None)
    elif kind == "lambda_expression":
        _declare_lambda(node.child_by_field_name("parameters"), declared)
    elif kind == "instanceof_expression":
        name = node.child_by_field_name("name")
        if name is not None:
            declared[node_text(name)].add(_declared(node.child_by_field_name("right"), None))
    elif kind in ("type_pattern", "record_pattern_component"):
        ident = find_child(node, "identifier")
        type_node = next((c for c in node.named_children if c.type in _TYPE_NODES), None)
        if ident is not None:
            declared[node_text(ident)].add(_declared(type_node, None))


def _declare_lambda(params: Node | None, declared: dict[str, set[str | None]]) -> None:
    if params is None:
        return
    if params.type == "identifier":
        declared[node_text(params)].add(None)
    elif params.type == "formal_parameters":
        _declare_parameters(params, declared)
    else:  # inferred_parameters: `(a, b) -> …`
        for ident in find_children(params, "identifier"):
            declared[node_text(ident)].add(None)


def _receiver(call: Node, variables: dict[str, str | None]) -> tuple[str, str | None]:
    """What stands before the called name, in the form the source wrote it."""
    obj = call.child_by_field_name("object")
    if obj is None:
        return "implicit", None
    if obj.type == "super":
        return "super", None
    if find_child(call, "super") is not None:  # `I.super.m()`
        return "unknown", None
    if obj.type == "this":
        return "this", None
    if obj.type == "identifier":
        name = node_text(obj)
        if name in variables:
            declared = variables[name]
            return ("typed", declared) if declared else ("unknown", None)
        return "name", name
    if obj.type == "field_access":
        return _field_access_receiver(obj, variables)
    if obj.type == "object_creation_expression":
        if find_child(obj, "class_body") is not None:
            return "unknown", None
        created = _type_text(obj.child_by_field_name("type"))
        return ("typed", created) if created else ("unknown", None)
    if obj.type == "parenthesized_expression":
        inner = obj.named_children[0] if obj.named_children else None
        if inner is not None and inner.type == "cast_expression":
            cast = _type_text(inner.child_by_field_name("type"))
            return ("typed", cast) if cast else ("unknown", None)
        return "unknown", None
    if obj.type == "method_invocation":
        return "chain", None
    if obj.type in _LITERALS:
        return "foreign", None
    return "unknown", None


def _field_access_receiver(obj: Node, variables: dict[str, str | None]) -> tuple[str, str | None]:
    target = obj.child_by_field_name("object")
    member = obj.child_by_field_name("field")
    if target is not None and member is not None:
        if target.type == "this" and member.type == "identifier":
            return "this_field", node_text(member)
        if member.type == "this":
            return "outer_this", _normalise(node_text(target))
    dotted = _identifier_chain(obj)
    if dotted is None or dotted.split(".", 1)[0] in variables:
        return "unknown", None
    return "qualified", dotted


def _identifier_chain(node: Node) -> str | None:
    """`a.b.C` when the expression is nothing but names joined by dots."""
    if node.type == "identifier":
        return node_text(node)
    if node.type != "field_access":
        return None
    target = node.child_by_field_name("object")
    member = node.child_by_field_name("field")
    if target is None or member is None or member.type != "identifier":
        return None
    head = _identifier_chain(target)
    return f"{head}.{node_text(member)}" if head is not None else None


# ---------------------------------------------------------------------------
# Resolving names against the whole project
# ---------------------------------------------------------------------------

_T = tuple[str | None, bool]
"""A resolved type: (project dotted name, is foreign). (None, False) is unknown."""
_UNKNOWN: _T = (None, False)
_FOREIGN: _T = (None, True)


@dataclass(frozen=True)
class _Missing:
    """A field lookup that found nothing; `maybe_foreign` when a library supertype may declare it."""

    maybe_foreign: bool


_ABSENT = _Missing(maybe_foreign=False)
_MAYBE_FOREIGN = _Missing(maybe_foreign=True)


class JavaNames:
    """Every Java type, field and method of the project, and the names the source uses for them."""

    def __init__(self, project_id: str, files: Sequence[JavaCallFacts]) -> None:
        self._pid = project_id
        self._scopes = {f.scope.path: f.scope for f in files}
        self._types: dict[str, list[_TypeFacts]] = defaultdict(list)
        self._declarations: dict[str, tuple[_TypeFacts, _Overload]] = {}
        """Each method's fqn -> the facts of its class and its declaration: what a chain reads."""
        for f in files:
            for facts in f.types:
                self._types[facts.dotted].append(facts)
                for declared in facts.overloads.values():
                    self._declarations.update((o.fqn, (facts, o)) for o in declared)
        # One numbering for the whole project: a chain's `inner` is shifted by its file's offset.
        self._sites: list[_Site] = []
        for f in files:
            offset = len(self._sites)
            self._sites.extend(s._replace(inner=s.inner + offset) if s.inner >= 0 else s for s in f.sites)
        self._built: dict[int, CallSite] = {}
        self._type_memo: dict[tuple[str, str, str | None, frozenset[str]], _T] = {}
        self._supers_memo: dict[str, tuple[tuple[str, ...], tuple[str, ...], bool]] = {}
        self._library_superclass: dict[str, bool] = {}
        """Whose class chain continues into a library class (an enum's and a record's does too)."""
        self._supers_open: set[str] = set()
        self._field_memo: dict[tuple[str, str], _T | _Missing] = {}

    def _class(self, dotted: str) -> str:
        return f"{self._pid}::java_class/{dotted}"

    def inheritance_edges(self) -> list[EdgeData]:
        """INHERITS to a project superclass, IMPLEMENTS to a project interface (an interface
        `extends` interfaces, and those are IMPLEMENTS too)."""
        edges: list[EdgeData] = []
        for dotted in self._types:
            superclasses, interfaces, _ = self._supertypes(dotted)
            source = self._class(dotted)
            edges.extend(EdgeData(source, self._class(s), "INHERITS") for s in superclasses)
            edges.extend(EdgeData(source, self._class(i), "IMPLEMENTS") for i in interfaces)
        return edges

    def resolve_calls(self) -> CallResolution:
        index = self.index()
        return resolve_calls(self.call_sites(index), index)

    # -- the index -----------------------------------------------------------------------------

    def index(self) -> CallIndex:
        classes: dict[str, ClassInfo] = {}
        for dotted, all_facts in self._types.items():
            overloads: dict[str, list[MethodInfo]] = defaultdict(list)
            for facts in all_facts:
                for name, declared in facts.overloads.items():
                    overloads[name].extend(o.info() for o in declared)
            methods = {name: tuple(infos) for name, infos in overloads.items()}
            superclasses, interfaces, foreign_base = self._supertypes(dotted)
            enclosing = self._enclosing(dotted)
            classes[self._class(dotted)] = ClassInfo(
                fqn=self._class(dotted), methods=methods,
                superclasses=tuple(self._class(s) for s in superclasses),
                interfaces=tuple(self._class(i) for i in interfaces),
                has_unknown_base=foreign_base,
                unknown_superclass=self._library_superclass.get(dotted, False),
                enclosing=self._class(enclosing) if enclosing is not None else None,
            )
        scopes = {path: self._scope_entries(scope) for path, scope in self._scopes.items()}
        return CallIndex(classes=classes, scopes=scopes, root_members=JAVA_OBJECT_MEMBERS)

    def _scope_entries(self, scope: _FileScope) -> dict[str, list[ScopeEntry]]:
        entries: dict[str, list[ScopeEntry]] = {
            member: [self._imported(owner) for owner in owners]
            for member, owners in scope.static_single.items()
        }
        wholesale = [self._imported(owner) for owner in scope.static_on_demand]
        if wholesale:
            entries[ANY_NAME] = wholesale
        return entries

    def _imported(self, dotted: str) -> ScopeEntry:
        return MemberOf(self._class(dotted)) if dotted in self._types else EXTERNAL

    def _enclosing(self, dotted: str) -> str | None:
        return self._types[dotted][0].enclosing if dotted in self._types else None

    def _supertypes(self, dotted: str) -> tuple[tuple[str, ...], tuple[str, ...], bool]:
        """Project superclasses and interfaces of a type, and whether a declared one is foreign."""
        cached = self._supers_memo.get(dotted)
        if cached is not None:
            return cached
        if dotted in self._supers_open:
            # Only a declaration javac rejects as cyclic brings the lookup back here.
            return (), (), True
        self._supers_open.add(dotted)
        superclasses: list[str] = []
        interfaces: list[str] = []
        foreign = False
        library_superclass = False
        for facts in self._types.get(dotted, ()):
            foreign = foreign or facts.library_base
            library_superclass = library_superclass or (facts.library_base and not facts.is_interface)
            # An interface `extends` interfaces; only a class has a superclass.
            named = [(text, not facts.is_interface) for text in facts.extends]
            named += [(text, False) for text in facts.implements]
            for text, is_superclass in named:
                found = self._supertype(text, facts)
                if found is None or found == dotted:
                    foreign = True
                    library_superclass = library_superclass or is_superclass
                elif is_superclass:
                    superclasses.append(found)
                else:
                    interfaces.append(found)
        result = (tuple(dict.fromkeys(superclasses)), tuple(dict.fromkeys(interfaces)), foreign)
        self._supers_open.discard(dotted)
        self._supers_memo[dotted] = result
        self._library_superclass[dotted] = library_superclass
        return result

    def _supertype(self, text: str, facts: _TypeFacts) -> str | None:
        """A supertype named in a declaration, read in the scope around it: the enclosing classes'
        member types, inherited ones included (`class Elytron extends Provider { class X extends
        Extractor {} }` names `Provider.Extractor`)."""
        dotted, _ = self._resolve(text, facts.file, facts.enclosing, facts.type_params, inherited=True)
        return dotted

    # -- types ---------------------------------------------------------------------------------

    def resolve_type(self, text: str, path: str, owner: str | None, type_params: frozenset[str]) -> _T:
        key = (text, path, owner, type_params)
        cached = self._type_memo.get(key)
        if cached is None:
            cached = self._resolve(text, path, owner, type_params, inherited=True)
            self._type_memo[key] = cached
        return cached

    def _resolve(
        self, text: str, path: str, owner: str | None, type_params: frozenset[str], *, inherited: bool,
    ) -> _T:
        if text == _ARRAY or text.endswith("[]") or text in _PRIMITIVES:
            return _FOREIGN
        segments = text.split(".")
        if segments[0] in type_params or self._is_type_parameter(segments[0], owner):
            return _UNKNOWN
        verdict, head = self._simple(segments[0], path, owner, inherited=inherited)
        if verdict == "project" and head is not None:
            for segment in segments[1:]:
                head = self._member_type(head, segment, inherited=inherited)
                if head is None:
                    return _UNKNOWN
            return head, False
        if verdict == "ambiguous":
            return _UNKNOWN
        if verdict == "none" and len(segments) > 1 and text in self._types:
            return text, False
        return _FOREIGN

    def _is_type_parameter(self, name: str, owner: str | None) -> bool:
        while owner is not None:
            if any(name in facts.type_params for facts in self._types.get(owner, ())):
                return True
            owner = self._enclosing(owner)
        return False

    def _simple(self, name: str, path: str, owner: str | None, *, inherited: bool) -> tuple[str, str | None]:
        """A simple type name, the way javac looks it up: member types of the enclosing classes, a
        single-type import, the package, the on-demand imports."""
        cls = owner
        while cls is not None:
            member = self._member_type(cls, name, inherited=inherited)
            if member is not None:
                return "project", member
            cls = self._enclosing(cls)
        scope = self._scopes.get(path)
        if scope is None:
            return "none", None
        imported = scope.single.get(name)
        if imported is not None:
            return ("project", imported) if imported in self._types else ("foreign", None)
        same_package = f"{scope.package}.{name}" if scope.package else name
        if same_package in self._types:
            return "project", same_package
        hits = {f"{prefix}.{name}" for prefix in scope.on_demand} & self._types.keys()
        if len(hits) == 1:
            return "project", hits.pop()
        return ("ambiguous", None) if hits else ("none", None)

    def _member_type(self, cls: str, name: str, *, inherited: bool) -> str | None:
        direct = f"{cls}.{name}"
        if direct in self._types:
            return direct
        if not inherited:
            return None
        seen = {cls}
        superclasses, interfaces, _ = self._supertypes(cls)
        level = [*superclasses, *interfaces]
        while level:
            next_level: list[str] = []
            for sup in level:
                if sup in seen:
                    continue
                seen.add(sup)
                if f"{sup}.{name}" in self._types:
                    return f"{sup}.{name}"
                more_classes, more_interfaces, _ = self._supertypes(sup)
                next_level.extend([*more_classes, *more_interfaces])
            level = next_level
        return None

    # -- fields --------------------------------------------------------------------------------

    def field_type(self, cls: str, name: str) -> _T | _Missing:
        """The type of field `name` as `cls` sees it: declared there or inherited."""
        key = (cls, name)
        if key not in self._field_memo:
            self._field_memo[key] = self._find_field(cls, name)
        return self._field_memo[key]

    def _find_field(self, cls: str, name: str) -> _T | _Missing:
        seen: set[str] = set()
        level = [cls]
        maybe_foreign = False
        while level:
            next_level: list[str] = []
            for current in level:
                if current in seen or current not in self._types:
                    continue
                seen.add(current)
                for facts in self._types[current]:
                    declared = facts.fields.get(name)
                    if declared is not None:
                        return self._declared_type(declared, facts)
                superclasses, interfaces, foreign = self._supertypes(current)
                maybe_foreign = maybe_foreign or foreign
                next_level.extend([*superclasses, *interfaces])
            level = next_level
        return _MAYBE_FOREIGN if maybe_foreign else _ABSENT

    def _declared_type(self, declared: _Declared, facts: _TypeFacts) -> _T:
        if declared.absolute:
            return declared.text, False
        if declared.text is None:
            return _UNKNOWN
        return self.resolve_type(declared.text, facts.file, facts.dotted, frozenset())

    def _visible_field(self, owner: str, name: str) -> _T | _Missing:
        """A field by its simple name: the innermost enclosing class that has it."""
        cls: str | None = owner
        while cls is not None:
            found = self.field_type(cls, name)
            if found is not _ABSENT:
                return found
            cls = self._enclosing(cls)
        return _ABSENT

    def _then_fields(self, start: _T, names: Sequence[str]) -> _T:
        current = start
        for name in names:
            if current[0] is None:
                return current
            found = self.field_type(current[0], name)
            if isinstance(found, _Missing):
                return _UNKNOWN
            current = found
        return current

    # -- call sites ----------------------------------------------------------------------------

    def call_sites(self, index: CallIndex) -> list[CallSite]:
        return [self._site_at(i, index) for i in range(len(self._sites))]

    def _site_at(self, i: int, index: CallIndex) -> CallSite:
        built = self._built.get(i)
        if built is None:
            site = self._sites[i]
            built = self._chained(site, index) if site.kind == "chain" else self._call_site(site)
            self._built[i] = built
        return built

    def _chained(self, site: _Site, index: CallIndex) -> CallSite:
        """`a.b().c()`: the receiver of `c` is what the one method `b` names is declared to return."""
        if site.inner < 0:
            return self._made(site, Receiver.TYPED)
        inner = self._site_at(site.inner, index)
        targets = resolve_targets(inner, index)
        if not targets:
            return self._made(site, Receiver.TYPED)
        return self._made(site, Receiver.TYPED, self._returned(targets))

    def _returned(self, methods: Sequence[str]) -> _T:
        """The type the methods a call reached are declared to return: the one overload's, or the
        type all its candidate overloads agree on; unknown when they declare different types."""
        found: set[_T] = set()
        for fqn in methods:
            reached = self._declarations.get(fqn)
            if reached is None:
                return _UNKNOWN
            facts, declared = reached
            if declared.text is None:
                return _UNKNOWN
            found.add(self.resolve_type(declared.text, facts.file, facts.dotted, declared.type_params))
        return found.pop() if len(found) == 1 else _UNKNOWN

    def _made(self, site: _Site, receiver: Receiver, target: _T = _UNKNOWN) -> CallSite:
        dotted, foreign = target
        return CallSite(
            caller=site.caller, name=site.name, arity=site.arity, line=site.line, receiver=receiver,
            caller_class=self._class(site.owner),
            target_class=self._class(dotted) if dotted is not None else None,
            scope=site.file, external=foreign and dotted is None,
        )

    def _call_site(self, site: _Site) -> CallSite:
        kind, ref = site.kind, site.ref
        if kind == "implicit":
            return self._made(site, Receiver.IMPLICIT)
        if kind == "this":
            return self._made(site, Receiver.SELF)
        if kind == "super":
            return self._made(site, Receiver.SUPER)
        if kind == "foreign":
            return self._made(site, Receiver.TYPED, _FOREIGN)
        if ref is None:
            return self._made(site, Receiver.TYPED)
        if kind in ("typed", "outer_this"):
            return self._made(site, Receiver.TYPED, self.resolve_type(ref, site.file, site.owner, site.type_params))
        if kind == "this_field":
            found = self.field_type(site.owner, ref)
            return self._made(site, Receiver.TYPED, _UNKNOWN if isinstance(found, _Missing) else found)
        if kind == "name":
            return self._named(site, ref)
        if kind == "qualified":
            return self._qualified(site, ref)
        return self._made(site, Receiver.TYPED)

    def _named(self, site: _Site, name: str) -> CallSite:
        """`X.m()`: a field named X if one is visible, else the type named X."""
        found = self._visible_field(site.owner, name)
        if not isinstance(found, _Missing):
            return self._made(site, Receiver.TYPED, found)
        as_type = self.resolve_type(name, site.file, site.owner, site.type_params)
        if as_type[0] is not None:
            return self._made(site, Receiver.TYPE, as_type)
        return self._made(site, Receiver.TYPED, _UNKNOWN if found.maybe_foreign else as_type)

    def _qualified(self, site: _Site, dotted: str) -> CallSite:
        """`a.b.C.m()`: a field chain from a visible field, or a type followed by static fields."""
        segments = dotted.split(".")
        head = self._visible_field(site.owner, segments[0])
        if not isinstance(head, _Missing):
            return self._made(site, Receiver.TYPED, self._then_fields(head, segments[1:]))
        for cut in range(len(segments), 0, -1):
            as_type = self.resolve_type(".".join(segments[:cut]), site.file, site.owner, site.type_params)
            if as_type[0] is None:
                continue
            if cut == len(segments):
                return self._made(site, Receiver.TYPE, as_type)
            return self._made(site, Receiver.TYPED, self._then_fields(as_type, segments[cut:]))
        if head.maybe_foreign:
            return self._made(site, Receiver.TYPED)
        return self._made(site, Receiver.TYPED, self.resolve_type(segments[0], site.file, site.owner, site.type_params))
