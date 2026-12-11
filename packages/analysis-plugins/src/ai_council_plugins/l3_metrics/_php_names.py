"""Which method or function a PHP call names (ADR-158): PHP's own name rules, or no edge.

## What it does not do

It infers no types. A receiver is typed only by what the source writes: a parameter's declared
class, a property's (a promoted constructor parameter's included), `$x = new T(...)` when every
assignment to `$x` in the function is that, `catch (T $e)` with one class, `(new T(...))->m()`.
A PHPDoc `@var` is a comment, not a type, so it is not read, and neither is a return type — so
`$a->b()->c()` has no edge. A union or intersection type names no single class.

Dynamic calls — `$f()`, `$obj->$m()`, `$x::m()` — have no edge (`unknown_receiver`), and
`call_user_func` is a library function like any other. A name the hierarchy does not declare is
`no_declaration` even when `__call` / `__callStatic` would answer it. Visibility is not checked.

Code inside an anonymous class is not read — its `$this` is not the enclosing class's — and neither
is code outside every function, which has no caller node. A trait's `$this` is whatever class uses
it, so inside a trait only the trait's own members (its traits' included) are named; any other name
is `unknown_receiver`. A class using a trait the project does not contain may get any member from it,
ahead of its parent's, so a name neither the class nor its project traits declare is `library`.

One file analysed alone (the edit hook) knows only its own classes and functions: a call into
another file has no edge until the next full analysis. A class two files of one namespace declare (a
copied template, a guarded fallback) is one class and one node.

## What it does

Names resolve as PHP resolves them. A class name: fully qualified (`\\A\\B`), else its first segment
through the file's `use` imports (aliases and group uses included), else the current namespace —
never by its short name somewhere else. A function name: `use function`, else the current
namespace's function, else the global one (PHP's run-time fallback). Method, function and class
names are case-insensitive, as in PHP; the edge names the declaration as written.

In the global namespace every file may declare its own class or function of a name — a legacy
application declares a `Popup_Picker` in each module, and which one runs depends on what was included.
Such a declaration is an entity of its file, `Name@hash` of the file's path (`php_entity_name`): a name
the caller's own file declares means that one, a name declared once in the project that one, and a name
several other files declare each of them — candidates for a call, a receiver's class and a parent alike.

A class's members are its own, then its traits' (`insteadof` and `as` applied; two traits answering
one name without `insteadof` name neither), then its parent chain's, then its interfaces'.
`$this->m()` and `static::m()` read the caller's class (resolution `this`), `self::m()` too
(`static`), `parent::m()` its parent (`super`), `T::m()` the named class (`static`), a typed receiver
its class (`typed`); a call of a function is `implicit`. `new T()` is not a call site.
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
    MethodInfo,
    Receiver,
    ScopeEntry,
    resolve_calls,
)
from ._identity import file_suffix
from ._treesitter_base import node_text

if TYPE_CHECKING:
    from collections.abc import Sequence

    from tree_sitter import Node

TYPE_DECLARATIONS = frozenset({"class_declaration", "interface_declaration", "trait_declaration", "enum_declaration"})
_KIND = {
    "class_declaration": "class", "interface_declaration": "interface",
    "trait_declaration": "trait", "enum_declaration": "enum",
}
_CALLS = frozenset({
    "function_call_expression", "member_call_expression", "nullsafe_member_call_expression", "scoped_call_expression",
})
_MEMBER_ACCESS = frozenset({"member_access_expression", "nullsafe_member_access_expression"})
#: Type names that are not classes: a receiver declared with one names no project method.
_NOT_A_CLASS = frozenset({
    "array", "bool", "callable", "false", "float", "int", "iterable", "mixed", "never", "null", "object",
    "string", "true", "void",
})


@dataclass
class PhpScope:
    """A namespace block of one file, with the names its `use` declarations import."""

    namespace: str
    """With backslashes, no leading one; empty for the global namespace."""
    classes: dict[str, str] = field(default_factory=dict)
    """Lower-case alias -> the full name it imports (a class or a namespace)."""
    functions: dict[str, str] = field(default_factory=dict)
    key: str = ""
    """Identifies the block in its file, for the call index."""
    path: str = ""
    """The file the block is in."""


def php_declarations(root: Node, path: str) -> list[tuple[Node, PhpScope]]:
    """Every class-like type and function a file declares, with the namespace block it sits in —
    under a braced `namespace X { }`, an `if`, or another function, and not inside an anonymous class."""
    found: list[tuple[Node, PhpScope]] = []
    scope = PhpScope("", key=f"{path}#0", path=path)
    blocks = 0
    for child in root.named_children:
        if child.type != "namespace_definition":
            _read_statement(child, scope, found)
            continue
        name = child.child_by_field_name("name")
        body = child.child_by_field_name("body")
        blocks += 1
        block = PhpScope(node_text(name).strip("\\") if name is not None else "", key=f"{path}#{blocks}", path=path)
        if body is None:
            scope = block
        else:
            for statement in body.named_children:
                _read_statement(statement, block, found)
    return found


def php_entity_name(scope: PhpScope, name: str) -> str:
    """The dotted graph name of a class or function declared in `scope`: `ns.Name`, or — in the global
    namespace, where any file may declare one — `Name@hash` of its file's path (`_identity.file_suffix`).
    The node builder (`php.py`) and the resolver both name with it."""
    dotted = _dotted(scope.namespace, name)
    return dotted if scope.namespace else f"{dotted}{file_suffix(scope.path)}"


def _read_statement(statement: Node, scope: PhpScope, found: list[tuple[Node, PhpScope]]) -> None:
    if statement.type == "namespace_use_declaration":
        _read_use(statement, scope)
        return
    stack = [statement]
    while stack:
        node = stack.pop()
        if node.type in TYPE_DECLARATIONS:
            found.append((node, scope))
            continue
        if node.type == "anonymous_class":
            continue
        if node.type == "function_definition":
            found.append((node, scope))
        stack.extend(reversed(node.named_children))


def _read_use(declaration: Node, scope: PhpScope) -> None:
    group = declaration.child_by_field_name("body")
    prefix = ""
    clauses: list[Node] = []
    if group is not None:
        head = next((c for c in declaration.named_children if c.type == "namespace_name"), None)
        prefix = node_text(head).strip("\\") + "\\" if head is not None else ""
        clauses = [c for c in group.named_children if c.type == "namespace_use_clause"]
    else:
        clauses = [c for c in declaration.named_children if c.type == "namespace_use_clause"]
    for clause in clauses:
        kind = clause.child_by_field_name("type")
        alias = clause.child_by_field_name("alias")
        target = next((c for c in clause.named_children if c.type in ("name", "qualified_name") and c != alias), None)
        if target is None:
            continue
        full = prefix + node_text(target).strip("\\")
        short = node_text(alias) if alias is not None else full.rsplit("\\", 1)[-1]
        words = node_text(kind) if kind is not None else ""
        if words == "function":
            scope.functions[short.lower()] = full
        elif words != "const":
            scope.classes[short.lower()] = full


@dataclass
class _Type:
    path: str
    fqn: str
    dotted: str
    kind: str
    scope: PhpScope
    parents: list[str] = field(default_factory=list)
    """Written names: a class's parent, or the interfaces an interface extends."""
    interfaces: list[str] = field(default_factory=list)
    traits: list[str] = field(default_factory=list)
    instead: list[tuple[str, str, list[str]]] = field(default_factory=list)
    """`T1::m insteadof T2`: (T1, m, [T2]) as written."""
    aliases: list[tuple[str | None, str, str]] = field(default_factory=list)
    """`T::m as n` / `m as n`: (T or None, m, n) as written."""
    methods: dict[str, str] = field(default_factory=dict)
    """Lower-case name -> the method's FQN."""
    properties: dict[str, str | None] = field(default_factory=dict)
    """Property name -> the class written as its type, or None."""


@dataclass(frozen=True, slots=True)
class _Site:
    caller: str
    owner: _Type | None
    scope: PhpScope
    kind: str
    """function | this | self | parent | class | typed | prop | static_prop | unknown."""
    name: str
    """The called name as written: a function's (qualified or not) or a method's."""
    arity: int
    line: int
    written: str = ""
    """The class a `class` / `typed` / `static_prop` receiver writes; the property of a `prop` one."""
    member: str = ""
    """The static property of a `static_prop` receiver."""


class _Foreign:
    """A class name that is not project code."""


FOREIGN = _Foreign()


class PhpCallFacts:
    """What one PHP file declares and calls, read from its syntax tree before any file is resolved."""

    def __init__(self, path: str, project_id: str, declarations: Sequence[tuple[Node, PhpScope]]) -> None:
        self.path = path
        self.types: list[_Type] = []
        self.functions: dict[str, str] = {}
        """Lower-case dotted name -> the function's FQN."""
        self.sites: list[_Site] = []
        for node, scope in declarations:
            if node.type in TYPE_DECLARATIONS:
                self._read_type(node, scope, project_id)
            else:
                self._read_function(node, scope, project_id)

    def _read_type(self, decl: Node, scope: PhpScope, project_id: str) -> None:
        name = decl.child_by_field_name("name")
        if name is None:
            return
        dotted = _dotted(scope.namespace, node_text(name))
        fqn = f"{project_id}::php_class/{php_entity_name(scope, node_text(name))}"
        owner = _Type(self.path, fqn, dotted, _KIND[decl.type], scope)
        for child in decl.named_children:
            if child.type == "base_clause":
                owner.parents.extend(_names(child))
            elif child.type == "class_interface_clause":
                owner.interfaces.extend(_names(child))
        self.types.append(owner)
        body = decl.child_by_field_name("body")
        for member in body.named_children if body is not None else ():
            if member.type == "use_declaration":
                _read_trait_use(member, owner)
            elif member.type == "property_declaration":
                written = _class_written(member.child_by_field_name("type"))
                for element in member.named_children:
                    if element.type == "property_element":
                        variable = element.child_by_field_name("name")
                        if variable is not None:
                            owner.properties[_variable(variable)] = written
            elif member.type == "method_declaration":
                self._read_method(member, owner, scope)

    def _read_method(self, method: Node, owner: _Type, scope: PhpScope) -> None:
        name = method.child_by_field_name("name")
        if name is None:
            return
        fqn = f"{owner.fqn.replace('::php_class/', '::php_function/', 1)}.{node_text(name)}"
        owner.methods[node_text(name).lower()] = fqn
        parameters = method.child_by_field_name("parameters")
        for parameter in parameters.named_children if parameters is not None else ():
            if parameter.type == "property_promotion_parameter":
                variable = parameter.child_by_field_name("name")
                if variable is not None:
                    owner.properties[_variable(variable)] = _class_written(parameter.child_by_field_name("type"))
        body = method.child_by_field_name("body")
        if body is not None:
            self._read_body(body, parameters, fqn, owner, scope)

    def _read_function(self, fn: Node, scope: PhpScope, project_id: str) -> None:
        name = fn.child_by_field_name("name")
        if name is None:
            return
        dotted = _dotted(scope.namespace, node_text(name))
        fqn = f"{project_id}::php_function/{php_entity_name(scope, node_text(name))}"
        self.functions[dotted.lower()] = fqn
        body = fn.child_by_field_name("body")
        if body is not None:
            self._read_body(body, fn.child_by_field_name("parameters"), fqn, None, scope)

    def _read_body(
        self, body: Node, parameters: Node | None, caller: str, owner: _Type | None, scope: PhpScope,
    ) -> None:
        types: dict[str, set[str | None]] = defaultdict(set)
        _declare_parameters(parameters, types)
        calls: list[Node] = []
        stack = [body]
        while stack:
            node = stack.pop()
            kind = node.type
            if kind in TYPE_DECLARATIONS or kind in ("anonymous_class", "function_definition"):
                continue
            if kind in ("anonymous_function", "arrow_function"):
                _declare_parameters(node.child_by_field_name("parameters"), types)
            elif kind == "assignment_expression":
                _declare_assignment(node, types)
            elif kind in ("augmented_assignment_expression", "reference_assignment_expression"):
                _untype(node.child_by_field_name("left"), types)
            elif kind == "catch_clause":
                variable = node.child_by_field_name("name")
                if variable is not None:
                    types[_variable(variable)].add(_caught(node.child_by_field_name("type")))
            elif kind in ("foreach_statement", "global_declaration", "static_variable_declaration", "list_literal"):
                for variable in _variables_declared_by(node):
                    types[variable].add(None)
            elif kind in _CALLS:
                calls.append(node)
            stack.extend(reversed(node.named_children))
        for call in calls:
            self.sites.append(_site(call, caller, owner, scope, types))


def _site(call: Node, caller: str, owner: _Type | None, scope: PhpScope, types: dict[str, set[str | None]]) -> _Site:
    arguments = call.child_by_field_name("arguments")
    arity = sum(1 for a in arguments.named_children if a.type == "argument") if arguments is not None else 0
    line = call.start_point[0] + 1
    unknown = _Site(caller, owner, scope, "unknown", "", arity, line)
    if call.type == "function_call_expression":
        fn = call.child_by_field_name("function")
        if fn is not None and fn.type in ("name", "qualified_name"):
            return _Site(caller, owner, scope, "function", node_text(fn), arity, line)
        return unknown
    name = call.child_by_field_name("name")
    if name is None or name.type != "name":
        return unknown
    method = node_text(name)
    if call.type == "scoped_call_expression":
        receiver = call.child_by_field_name("scope")
        if receiver is None:
            return unknown
        if receiver.type == "relative_scope":
            word = node_text(receiver).strip().lower()
            kind = {"static": "this", "self": "self", "parent": "parent"}.get(word, "unknown")
            return _Site(caller, owner, scope, kind, method, arity, line)
        if receiver.type in ("name", "qualified_name"):
            return _Site(caller, owner, scope, "class", method, arity, line, written=node_text(receiver))
        return unknown
    receiver = call.child_by_field_name("object")
    kind, written, member = _receiver(receiver, types)
    return _Site(caller, owner, scope, kind, method, arity, line, written=written, member=member)


def _receiver(node: Node | None, types: dict[str, set[str | None]]) -> tuple[str, str, str]:
    """What stands before `->`: (kind, the class or property it writes, a static property)."""
    if node is None:
        return "unknown", "", ""
    if node.type == "variable_name":
        variable = _variable(node)
        if variable == "this":
            return "this", "", ""
        declared = types.get(variable, set())
        if len(declared) == 1 and None not in declared:
            return "typed", next(iter(declared)) or "", ""
        return "unknown", "", ""
    if node.type in _MEMBER_ACCESS:
        target = node.child_by_field_name("object")
        prop = node.child_by_field_name("name")
        if target is not None and target.type == "variable_name" and _variable(target) == "this" \
                and prop is not None and prop.type == "name":
            return "prop", node_text(prop), ""
        return "unknown", "", ""
    if node.type == "scoped_property_access_expression":
        scope = node.child_by_field_name("scope")
        prop = node.child_by_field_name("name")
        if scope is not None and prop is not None and prop.type == "variable_name" \
                and scope.type in ("relative_scope", "name", "qualified_name"):
            return "static_prop", node_text(scope).strip(), _variable(prop)
        return "unknown", "", ""
    if node.type == "parenthesized_expression" and node.named_children:
        inner = node.named_children[0]
        if inner.type == "object_creation_expression":
            created = next((c for c in inner.named_children if c.type in ("name", "qualified_name")), None)
            if created is not None:
                return "typed", node_text(created), ""
    return "unknown", "", ""


def _declare_parameters(parameters: Node | None, types: dict[str, set[str | None]]) -> None:
    for parameter in parameters.named_children if parameters is not None else ():
        variable = parameter.child_by_field_name("name")
        if variable is None or variable.type != "variable_name":
            continue
        variadic = parameter.type == "variadic_parameter"
        written = None if variadic else _class_written(parameter.child_by_field_name("type"))
        types[_variable(variable)].add(written)


def _declare_assignment(node: Node, types: dict[str, set[str | None]]) -> None:
    left = node.child_by_field_name("left")
    right = node.child_by_field_name("right")
    if left is None:
        return
    if left.type != "variable_name":
        _untype(left, types)
        return
    created = None
    if right is not None and right.type == "object_creation_expression":
        named = next((c for c in right.named_children if c.type in ("name", "qualified_name")), None)
        created = node_text(named) if named is not None else None
    types[_variable(left)].add(created)


def _untype(node: Node | None, types: dict[str, set[str | None]]) -> None:
    for variable in _variables_declared_by(node) if node is not None else ():
        types[variable].add(None)


def _variables_declared_by(node: Node) -> list[str]:
    if node.type == "variable_name":
        return [_variable(node)]
    names: list[str] = []
    stack = list(node.named_children)
    if node.type == "foreach_statement":
        stack = stack[1:]  # the iterated expression declares nothing
    while stack:
        child = stack.pop()
        if child.type == "variable_name":
            names.append(_variable(child))
        elif child.type not in ("compound_statement", "colon_block"):
            stack.extend(child.named_children)
    return names


def _variable(node: Node) -> str:
    name = next((c for c in node.named_children if c.type == "name"), None)
    return node_text(name) if name is not None else node_text(node).lstrip("$")


def _caught(types: Node | None) -> str | None:
    if types is None:
        return None
    classes = [c for c in types.named_children if c.type == "named_type"]
    return _class_written(classes[0]) if len(classes) == 1 else None


def _class_written(node: Node | None) -> str | None:
    """The one class a type declaration writes: `T` or `?T`; None for a union, a scalar or nothing."""
    if node is None:
        return None
    if node.type == "optional_type":
        inner = node.named_children[0] if node.named_children else None
        return _class_written(inner)
    if node.type == "named_type":
        named = next((c for c in node.named_children if c.type in ("name", "qualified_name")), None)
        text = node_text(named) if named is not None else node_text(node)
        return None if text.lower() in _NOT_A_CLASS else text
    return None


def _names(clause: Node) -> list[str]:
    return [node_text(c) for c in clause.named_children if c.type in ("name", "qualified_name")]


def _read_trait_use(use: Node, owner: _Type) -> None:
    owner.traits.extend(_names(use))
    rules = next((c for c in use.named_children if c.type == "use_list"), None)
    for rule in rules.named_children if rules is not None else ():
        named = [c for c in rule.named_children if c.type in ("name", "qualified_name")]
        access = next((c for c in rule.named_children if c.type == "class_constant_access_expression"), None)
        trait, method = None, None
        if access is not None:
            parts = [c for c in access.named_children if c.type in ("name", "qualified_name")]
            if len(parts) == 2:
                trait, method = node_text(parts[0]), node_text(parts[1])
        if rule.type == "use_instead_of_clause" and trait is not None and method is not None:
            owner.instead.append((trait, method, [node_text(n) for n in named]))
        elif rule.type == "use_as_clause":
            if access is None and named:
                method, named = node_text(named[0]), named[1:]
            if method is not None and named:
                owner.aliases.append((trait, method, node_text(named[-1])))


def _dotted(namespace: str, name: str) -> str:
    return f"{namespace}\\{name}".replace("\\", ".") if namespace else name


class PhpNames:
    """Call resolution across the PHP files of one pass."""

    def __init__(self, project_id: str, files: Sequence[PhpCallFacts]) -> None:
        self._pid = project_id
        self._files = files
        self._types: dict[str, list[_Type]] = defaultdict(list)
        """Lower-case dotted name -> its declarations: one in a namespace, one per file in the global one."""
        self._functions: dict[str, dict[str, str]] = defaultdict(dict)
        """Lower-case dotted name -> each declaration's FQN -> the file it is in."""
        for facts in files:
            for dotted, fqn in facts.functions.items():
                self._functions[dotted][fqn] = facts.path
            for declared in facts.types:
                known = self._types[declared.dotted.lower()]
                same = next((t for t in known if t.fqn == declared.fqn), None)
                if same is None:
                    known.append(declared)
                else:
                    _merge(same, declared)
        self._members: dict[str, tuple[dict[str, str], frozenset[str], bool]] = {}

    def _every_type(self) -> list[_Type]:
        return [declared for declarations in self._types.values() for declared in declarations]

    def inheritance_edges(self) -> list[EdgeData]:
        """A base several files of the global namespace declare is each of them: an edge to each, marked
        a candidate and INFERRED."""
        edges: dict[tuple[str, str, str], EdgeData] = {}
        for owner in self._every_type():
            relations = [("IMPLEMENTS" if owner.kind == "interface" else "INHERITS", w) for w in owner.parents]
            relations += [("IMPLEMENTS", w) for w in owner.interfaces]
            relations += [("USES_TRAIT", w) for w in owner.traits]
            for kind, written in relations:
                targets = self._named_all(written, owner.scope, owner, excluding=owner)
                if not isinstance(targets, tuple):
                    continue
                marks = {"candidates": len(targets), "provenance": "INFERRED"} if len(targets) > 1 else {}
                for target in targets:
                    if target is not owner:
                        edges.setdefault(
                            (owner.fqn, target.fqn, kind), EdgeData(owner.fqn, target.fqn, kind, dict(marks)),
                        )
        return list(edges.values())

    def resolve_calls(self) -> CallResolution:
        classes = {owner.fqn: self._class_info(owner) for owner in self._every_type()}
        scopes: dict[str, dict[str, list[ScopeEntry]]] = {}
        sites = [self._call_site(site, scopes) for facts in self._files for site in facts.sites]
        return resolve_calls(sites, CallIndex(classes=classes, scopes=scopes, case_insensitive=True))

    def _call_site(self, site: _Site, scopes: dict[str, dict[str, list[ScopeEntry]]]) -> CallSite:
        name = site.name.lower()
        base = CallSite(caller=site.caller, name=name, arity=site.arity, line=site.line, receiver=Receiver.TYPED)
        owner = site.owner
        if site.kind == "function":
            scope = scopes.setdefault(site.scope.key, {ANY_NAME: [EXTERNAL]})
            if name not in scope:
                targets = self._function(site.name, site.scope)
                if targets:
                    scope[name] = [MethodInfo(fqn=target, variadic_min=0) for target in targets]
            return CallSite(caller=site.caller, name=name, arity=site.arity, line=site.line,
                            receiver=Receiver.IMPLICIT, scope=site.scope.key)
        if site.kind in ("this", "self", "parent"):
            if owner is None:
                return base
            if owner.kind == "trait":
                if site.kind == "parent" or name not in self._flat(owner)[0]:
                    return base
                return CallSite(caller=site.caller, name=name, arity=site.arity, line=site.line,
                                receiver=Receiver.SELF, caller_class=owner.fqn)
            receiver = {"this": Receiver.SELF, "self": Receiver.TYPE, "parent": Receiver.SUPER}[site.kind]
            return CallSite(caller=site.caller, name=name, arity=site.arity, line=site.line, receiver=receiver,
                            caller_class=owner.fqn, target_class=owner.fqn if receiver is Receiver.TYPE else None)
        if site.kind in ("class", "typed"):
            receiver = Receiver.TYPE if site.kind == "class" else Receiver.TYPED
            every = self._named_all(site.written, site.scope, owner)
            if not isinstance(every, tuple):
                target = every
            elif len(every) == 1:
                target = every[0]
            else:
                return CallSite(caller=site.caller, name=name, arity=site.arity, line=site.line, receiver=receiver,
                                target_classes=tuple(t.fqn for t in every))
        elif site.kind == "prop" and owner is not None:
            target = self._property(owner, site.written)
            receiver = Receiver.TYPED
        elif site.kind == "static_prop":
            holder = self._named(site.written, site.scope, owner)
            target = self._property(holder, site.member) if isinstance(holder, _Type) else holder
            receiver = Receiver.TYPED
        else:
            return base
        if target is FOREIGN:
            return CallSite(caller=site.caller, name=name, arity=site.arity, line=site.line, receiver=receiver,
                            external=True)
        if isinstance(target, _Type):
            return CallSite(caller=site.caller, name=name, arity=site.arity, line=site.line, receiver=receiver,
                            target_class=target.fqn)
        return base

    def _function(self, written: str, scope: PhpScope) -> list[str]:
        """PHP's order: `use function`, the current namespace's, the global one — the one the caller's own
        file declares, else each declaration of the name."""
        text = written.strip()
        if text.startswith("\\"):
            candidates = [text[1:]]
        elif "\\" in text:
            head, _, rest = text.partition("\\")
            imported = scope.classes.get(head.lower())
            candidates = [f"{imported}\\{rest}" if imported else _join(scope.namespace, text)]
        else:
            imported = scope.functions.get(text.lower())
            candidates = [imported] if imported else [_join(scope.namespace, text), text]
        for candidate in candidates:
            declared = self._functions.get(candidate.replace("\\", ".").lower())
            if declared:
                own = [fqn for fqn, path in declared.items() if path == scope.path]
                return own or list(declared)
        return []

    def _named(self, written: str, scope: PhpScope, owner: _Type | None) -> _Type | _Foreign | None:
        """The class a name written in `scope` means: a project type, FOREIGN, or None (none, or one of
        several the name could mean)."""
        every = self._named_all(written, scope, owner)
        if isinstance(every, tuple):
            return every[0] if len(every) == 1 else None
        return every

    def _named_all(
        self, written: str, scope: PhpScope, owner: _Type | None, *, excluding: _Type | None = None,
    ) -> tuple[_Type, ...] | _Foreign | None:
        """Every class a name written in `scope` may mean: the one the caller's own file declares, else
        each declaration (several only in the global namespace); FOREIGN; or None (none). A class is
        never its own base (`excluding`): `class Foo extends Foo` in a file names another file's `Foo`."""
        text = written.strip()
        word = text.lower()
        if word in ("self", "static"):
            return (owner,) if owner is not None else None
        if word == "parent":
            if owner is None or not owner.parents or owner.kind == "interface":
                return None
            return self._named_all(owner.parents[0], owner.scope, owner, excluding=owner)
        if not text or word in _NOT_A_CLASS:
            return None
        if text.startswith("\\"):
            full = text[1:]
        else:
            head, separator, rest = text.partition("\\")
            imported = scope.classes.get(head.lower())
            full = (imported + ("\\" + rest if separator else "")) if imported else _join(scope.namespace, text)
        declared = [t for t in self._types.get(full.replace("\\", ".").lower(), ()) if t is not excluding]
        if not declared:
            return FOREIGN if excluding is None or full.replace("\\", ".").lower() != excluding.dotted.lower() else None
        own = tuple(t for t in declared if t.path == scope.path)
        return own or tuple(declared)

    def _property(self, owner: _Type, prop: str) -> _Type | _Foreign | None:
        """The class a property of `owner`'s hierarchy is declared with."""
        seen: set[str] = set()
        current: _Type | None = owner
        while current is not None and current.fqn not in seen:
            seen.add(current.fqn)
            holders = [current, *self._traits_of(current)]
            for holder in holders:
                if prop in holder.properties:
                    written = holder.properties[prop]
                    return self._named(written, holder.scope, holder) if written is not None else None
            if not current.parents or current.kind == "interface":
                return None
            parent = self._named(current.parents[0], current.scope, current)
            if not isinstance(parent, _Type):
                return None  # a library parent may declare it
            current = parent
        return None

    def _traits_of(self, owner: _Type) -> list[_Type]:
        found: list[_Type] = []
        for written in owner.traits:
            trait = self._named(written, owner.scope, owner)
            if isinstance(trait, _Type) and trait.kind == "trait":
                found.append(trait)
        return found

    def _class_info(self, owner: _Type) -> ClassInfo:
        methods, conflicts, open_members = self._flat(owner)
        superclasses: tuple[str, ...] = ()
        interfaces: list[str] = []
        unknown_base = owner.kind == "enum"  # UnitEnum / BackedEnum give it cases(), from(), tryFrom()
        library_parent = False
        related = list(owner.interfaces)
        if owner.kind == "interface":
            related += owner.parents
        elif owner.parents:
            parents = self._named_all(owner.parents[0], owner.scope, owner, excluding=owner)
            if isinstance(parents, tuple):
                superclasses = tuple(parent.fqn for parent in parents)
            else:
                unknown_base = library_parent = True
        for written in related:
            interface = self._named(written, owner.scope, owner)
            if isinstance(interface, _Type):
                interfaces.append(interface.fqn)
            else:
                unknown_base = True
        return ClassInfo(
            fqn=owner.fqn,
            methods={name: (MethodInfo(fqn=fqn, variadic_min=0),) for name, fqn in methods.items()},
            superclasses=superclasses, interfaces=tuple(interfaces), has_unknown_base=unknown_base,
            conflicts=conflicts, open_members=open_members, unknown_superclass=library_parent,
            alternative_superclasses=len(superclasses) > 1,
        )

    def _flat(self, owner: _Type) -> tuple[dict[str, str], frozenset[str], bool]:
        """The members of `owner`'s own level: its methods, then its traits' (`insteadof` and `as`
        applied); the names two traits answer; whether a trait the project lacks adds unknown ones."""
        cached = self._members.get(owner.fqn)
        if cached is not None:
            return cached
        self._members[owner.fqn] = (dict(owner.methods), frozenset(), False)  # a trait cycle ends here
        excluded: set[tuple[str, str]] = set()
        for _winner, method, losers in owner.instead:
            for loser in losers:
                named = self._named(loser, owner.scope, owner)
                if isinstance(named, _Type):
                    excluded.add((named.fqn, method.lower()))
        offered: dict[str, set[str]] = defaultdict(set)
        conflicts: set[str] = set()
        open_members = False
        by_trait: dict[str, dict[str, str]] = {}
        for written in owner.traits:
            trait = self._named(written, owner.scope, owner)
            if not isinstance(trait, _Type) or trait.kind != "trait":
                open_members = True
                continue
            members, inner_conflicts, inner_open = self._flat(trait)
            by_trait[trait.fqn] = members
            open_members = open_members or inner_open
            conflicts |= inner_conflicts
            for name, fqn in members.items():
                if (trait.fqn, name) not in excluded:
                    offered[name].add(fqn)
        for trait_written, method, alias in owner.aliases:
            chosen: str | None = None
            if trait_written is not None:
                trait = self._named(trait_written, owner.scope, owner)
                chosen = by_trait.get(trait.fqn, {}).get(method.lower()) if isinstance(trait, _Type) else None
            else:
                answers = offered.get(method.lower(), set())
                chosen = next(iter(answers)) if len(answers) == 1 else None
            if chosen is not None:
                offered[alias.lower()].add(chosen)
        methods = dict(owner.methods)
        for name, fqns in offered.items():
            if name in methods:
                continue
            if len(fqns) == 1:
                methods[name] = next(iter(fqns))
            else:
                conflicts.add(name)
        result = (methods, frozenset(conflicts - set(owner.methods)), open_members)
        self._members[owner.fqn] = result
        return result


def _join(namespace: str, name: str) -> str:
    return f"{namespace}\\{name}" if namespace else name


def _merge(known: _Type, again: _Type) -> None:
    """The same class declared twice (a guarded fallback, a copy) is one node: the second adds its
    methods, whose FQNs do not depend on where they were written. Its parents, traits and property
    types were written under its own `use` imports, so the first declaration's stand."""
    known.methods.update({k: v for k, v in again.methods.items() if k not in known.methods})
