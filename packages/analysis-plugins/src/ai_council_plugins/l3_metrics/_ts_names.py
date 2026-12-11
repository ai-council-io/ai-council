"""TypeScript and JavaScript names resolved the way the language resolves them: the supertypes a class
names (INHERITS, IMPLEMENTS) and the one function or method a call names (CALLS, through the core in
`_calls`) — ADR-158.

## What it does not do

- It infers no types. A receiver has a class only where the source writes one: a parameter or
  variable annotation, `new C()`, `x as C`, a class field's annotation or `new` initialiser, a
  constructor parameter property. `const x = make()` has no type, nor has anything a library
  returns, a generic parameter, an intersection, or a union other than `C | null | undefined`.
- It follows relative module specifiers only (`./a`, `../b`, a directory's `index`, `./a.js` naming
  `a.ts`). A bare specifier — an npm package, a workspace package, a `tsconfig` path alias — is code
  it does not resolve, and a call into it is `library`. So is a module of the other language (a `.ts`
  file importing a `.js` one): TypeScript and JavaScript are analysed in separate passes.
- A name bound inside a function — a parameter, a local `const`, a nested function or class — is a
  value it does not track: calling it draws no edge (`unknown_receiver`), even when it holds a known
  function. Block scopes are read as their function's, which can only lose an edge, never add one.
- It reads calls only inside a function that has a node: a top-level function, a top-level `const`
  arrow, a method of a top-level class. Calls at module level, in parameter defaults, field
  initialisers and static blocks are not read; calls in nested arrows, callbacks and function
  expressions are their enclosing function's. `this` is the class inside a method and its arrows,
  never inside a nested `function`, an object literal's method or a nested class — JavaScript
  rebinds it there. A call chain (`a.b().c()`) has no receiver type.
- JSX (`<Button />`) is rendering, not a call; `new C()` is instantiation (USES_TYPE in the schema).
- An interface's methods have no Function node, so a call through an interface-typed receiver has no
  edge. Arity decides nothing: a JavaScript scope and a class hold one binding per name.

## What it does

`TsCallFacts` reads one file: the module's bindings (functions, classes, values, imports), its
exports (declarations, `export { … }`, `export default`, re-exports, `export *`), each top-level
class (heritage, methods, typed fields) and each function's call sites, with the receiver in the form
the source wrote it. `TsNames` resolves those names across the pass — an import to the exporting
module, a re-export to its declaration, a star re-export only when exactly one module answers — and
hands the core its index: an edge where exactly one function answers, a count by reason otherwise.
"""

from __future__ import annotations

import posixpath
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, NamedTuple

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
from ._treesitter_base import node_text

if TYPE_CHECKING:
    from collections.abc import Iterator, Sequence

    from tree_sitter import Node

TS_OBJECT_MEMBERS = frozenset({
    "constructor", "hasOwnProperty", "isPrototypeOf", "propertyIsEnumerable", "toLocaleString",
    "toString", "valueOf",
})
"""What every JavaScript object inherits from `Object.prototype`."""

_MODULE_SUFFIXES = (".ts", ".tsx", ".d.ts", ".js", ".jsx")
_JS_SUFFIXES = (".js", ".jsx", ".mjs", ".cjs")
_CLASS_DECLARATIONS = frozenset({"class_declaration", "abstract_class_declaration"})
_THIS_REBINDING = frozenset({
    "function_expression", "function_declaration", "generator_function", "generator_function_declaration",
})
_FUNCTIONS = _THIS_REBINDING | {"arrow_function", "method_definition"}
_NESTED_CLASSES = frozenset({"class_declaration", "abstract_class_declaration", "class"})
_NULLISH = frozenset({"null", "undefined", "void"})
_UNTYPED = frozenset({"any", "unknown", "object", "never"})

_TypeRef = tuple[str, ...]
_LIBRARY_TYPE: _TypeRef = ("",)
"""A type the source wrote that no project class can be: `string`, `T[]`, a literal, a function type."""


# -- what one file says --------------------------------------------------------------------------


class _Binding(NamedTuple):
    kind: str
    """`function` | `class` | `value` | `import` | `namespace`."""
    fqn: str | None = None
    source: str | None = None
    imported: str | None = None
    type_ref: _TypeRef | None = None


class _Export(NamedTuple):
    local: str | None = None
    """A binding of this module; None for an anonymous default."""
    source: str | None = None
    imported: str | None = None


@dataclass
class _ClassFacts:
    name: str
    fqn: str
    extends: _TypeRef | None
    """The class it extends as written (`Base`, `ns.Base`); `()` when it is not a name."""
    implements: list[_TypeRef]
    methods: dict[str, str]
    fields: dict[str, _TypeRef | None]
    is_interface: bool = False


class _Site(NamedTuple):
    caller: str
    caller_class: str | None
    """The name of the caller's class in its module; None for a function."""
    line: int
    name: str
    form: str
    """`implicit` | `local` | `this` | `super` | `module` | `typed` | `field` | `unknown`."""
    detail: str | _TypeRef | None = None
    """For `module`: the object's name. `typed`: its type. `field`: the field's name."""


class _Scope:
    """The names a function binds, and its enclosing function's."""

    __slots__ = ("names", "parent", "type_params")

    def __init__(self, parent: _Scope | None, type_params: frozenset[str] = frozenset()) -> None:
        self.names: dict[str, _TypeRef | None] = {}
        self.parent = parent
        self.type_params = type_params

    def is_type_param(self, name: str) -> bool:
        scope: _Scope | None = self
        while scope is not None:
            if name in scope.type_params:
                return True
            scope = scope.parent
        return False

    def declare(self, name: str, type_ref: _TypeRef | None) -> None:
        if type_ref and self.is_type_param(type_ref[0]):
            type_ref = None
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


class TsCallFacts:
    """What one TypeScript/JavaScript file declares, exports and calls."""

    def __init__(self, path: str, module: str, project_id: str, root: Node) -> None:
        self.path = path
        self.module = module
        self._pid = project_id
        self.bindings: dict[str, _Binding] = {}
        self.exports: dict[str, _Export] = {}
        self.star_exports: list[str] = []
        self.classes: dict[str, _ClassFacts] = {}
        self.sites: list[_Site] = []
        for statement in root.named_children:
            self._read_statement(statement)

    def _function(self, name: str) -> str:
        return f"{self._pid}::ts_function/{self.module}.{name}"

    def _class(self, name: str) -> str:
        return f"{self._pid}::ts_class/{self.module}.{name}"

    def _read_statement(self, statement: Node) -> None:
        if statement.type == "import_statement":
            self._read_import(statement)
        elif statement.type == "export_statement":
            self._read_export(statement)
        else:
            self._read_declaration(statement, exported=False)

    def _read_import(self, statement: Node) -> None:
        source = _string(statement.child_by_field_name("source"))
        clause = next((c for c in statement.named_children if c.type == "import_clause"), None)
        if source is None or clause is None:
            return
        for part in clause.named_children:
            if part.type == "identifier":
                self.bindings[node_text(part)] = _Binding("import", source=source, imported="default")
            elif part.type == "namespace_import":
                for ident in part.named_children:
                    self.bindings[node_text(ident)] = _Binding("namespace", source=source)
            elif part.type == "named_imports":
                for spec in part.named_children:
                    name = spec.child_by_field_name("name")
                    alias = spec.child_by_field_name("alias") or name
                    if name is not None and alias is not None:
                        self.bindings[node_text(alias)] = _Binding(
                            "import", source=source, imported=node_text(name),
                        )

    def _read_export(self, statement: Node) -> None:
        source = _string(statement.child_by_field_name("source"))
        is_default = any(child.type == "default" for child in statement.children)
        declaration = statement.child_by_field_name("declaration")
        if declaration is not None:
            names = self._read_declaration(declaration, exported=True)
            if is_default:
                self.exports["default"] = _Export(local=names[0] if names else None)
            else:
                for name in names:
                    self.exports[name] = _Export(local=name)
            return
        value = statement.child_by_field_name("value")
        if value is not None:
            self.exports["default"] = _Export(local=node_text(value) if value.type == "identifier" else None)
            return
        clause = next((c for c in statement.named_children if c.type == "export_clause"), None)
        if clause is not None:
            for spec in clause.named_children:
                name = spec.child_by_field_name("name")
                alias = spec.child_by_field_name("alias") or name
                if name is None or alias is None:
                    continue
                exported = node_text(alias)
                if source is None:
                    self.exports[exported] = _Export(local=node_text(name))
                else:
                    self.exports[exported] = _Export(source=source, imported=node_text(name))
            return
        namespace = next((c for c in statement.named_children if c.type == "namespace_export"), None)
        if namespace is not None and source is not None:
            for ident in namespace.named_children:
                self.exports[node_text(ident)] = _Export(source=source, imported="*")
            return
        if source is not None:
            self.star_exports.append(source)

    def _read_declaration(self, decl: Node, *, exported: bool) -> list[str]:
        """Bind what a top-level statement declares; return the names it binds."""
        kind = decl.type
        if kind == "function_declaration":
            name = _name(decl)
            if name is None:
                return []
            self.bindings[name] = _Binding("function", fqn=self._function(name))
            self._read_body(decl, self._function(name), None)
            return [name]
        if kind in _CLASS_DECLARATIONS:
            return self._read_class(decl)
        if kind == "interface_declaration":
            name = _name(decl)
            if name is None:
                return []
            extends = next((c for c in decl.named_children if c.type == "extends_type_clause"), None)
            self.classes.setdefault(name, _ClassFacts(
                name=name, fqn=self._class(name), extends=None,
                implements=[ref for ref in (_type_ref(t) for t in (extends.named_children if extends else ())) if ref],
                methods={}, fields={}, is_interface=True,
            ))
            self.bindings.setdefault(name, _Binding("class", fqn=self._class(name)))
            return [name]
        if kind == "enum_declaration":
            name = _name(decl)
            if name is not None:
                self.bindings[name] = _Binding("class", fqn=self._class(name))
            return [name] if name else []
        if kind in ("lexical_declaration", "variable_declaration"):
            return self._read_variables(decl, arrows_have_nodes=kind == "lexical_declaration")
        if kind == "ambient_declaration":
            names: list[str] = []
            for inner in decl.named_children:
                for name in _declared_names(inner):
                    self.bindings.setdefault(name, _Binding("value"))
                    names.append(name)
            return names
        return []

    def _read_variables(self, decl: Node, *, arrows_have_nodes: bool) -> list[str]:
        names: list[str] = []
        for declarator in decl.named_children:
            if declarator.type != "variable_declarator":
                continue
            target = declarator.child_by_field_name("name")
            value = declarator.child_by_field_name("value")
            if target is None:
                continue
            is_arrow = value is not None and value.type == "arrow_function"
            if target.type == "identifier" and is_arrow and arrows_have_nodes and value is not None:
                name = node_text(target)
                self.bindings[name] = _Binding("function", fqn=self._function(name))
                self._read_body(value, self._function(name), None)
                names.append(name)
                continue
            written = _variable_type(declarator)
            for name in _pattern_names(target):
                self.bindings[name] = _Binding("value", type_ref=written if target.type == "identifier" else None)
                names.append(name)
        return names

    def _read_class(self, decl: Node) -> list[str]:
        name = _name(decl)
        if name is None:
            return []
        fqn = self._class(name)
        extends: _TypeRef | None = None
        implements: list[_TypeRef] = []
        heritage = next((c for c in decl.named_children if c.type == "class_heritage"), None)
        for clause in heritage.named_children if heritage else ():
            if clause.type == "extends_clause":
                value = clause.child_by_field_name("value")
                extends = _expression_name(value) or ()
            elif clause.type == "implements_clause":
                implements.extend(ref for ref in (_type_ref(t) for t in clause.named_children) if ref)
            elif heritage is not None and clause.type not in ("extends_clause", "implements_clause"):
                # JavaScript's grammar puts the extended expression straight in `class_heritage`.
                extends = _expression_name(clause) or ()
        facts = _ClassFacts(name=name, fqn=fqn, extends=extends, implements=implements, methods={}, fields={})
        self.classes[name] = facts
        self.bindings[name] = _Binding("class", fqn=fqn)
        type_params = _type_params(decl)
        body = decl.child_by_field_name("body")
        for member in body.named_children if body else ():
            if member.type == "method_definition":
                self._read_method(member, facts, type_params)
            elif member.type in ("public_field_definition", "field_definition"):
                field_name = member.child_by_field_name("name") or member.child_by_field_name("property")
                if field_name is not None and field_name.type == "property_identifier":
                    facts.fields[node_text(field_name)] = _unless_type_param(_variable_type(member), type_params)
        return [name]

    def _read_method(self, meth: Node, facts: _ClassFacts, type_params: frozenset[str]) -> None:
        name_node = meth.child_by_field_name("name")
        if name_node is None or name_node.type != "property_identifier":
            return
        name = node_text(name_node)
        fqn = f"{self._pid}::ts_function/{self.module}.{facts.name}.{name}"
        facts.methods[name] = fqn
        if name == "constructor":
            params = meth.child_by_field_name("parameters")
            for param in params.named_children if params else ():
                if any(c.type == "accessibility_modifier" for c in param.children) or any(
                    c.type == "readonly" for c in param.children
                ):
                    pattern = param.child_by_field_name("pattern")
                    if pattern is not None and pattern.type == "identifier":
                        facts.fields[node_text(pattern)] = _unless_type_param(_annotation(param), type_params)
        self._read_body(meth, fqn, facts.name, type_params)

    # -- call sites --------------------------------------------------------------------------

    def _read_body(
        self, function: Node, caller: str, cls: str | None, class_type_params: frozenset[str] = frozenset(),
    ) -> None:
        scope = _Scope(_Scope(None, class_type_params), _type_params(function))
        _declare_parameters(function, scope)
        body = function.child_by_field_name("body")
        if body is None:
            return
        _declare_locals(body, scope)
        self._visit(body, caller, cls, scope, this_is_class=cls is not None)

    def _visit(self, node: Node, caller: str, cls: str | None, scope: _Scope, *, this_is_class: bool) -> None:
        """Record the calls in `node` and below; a nested function opens its own scope."""
        kind = node.type
        if kind in _NESTED_CLASSES:
            return
        if kind in _FUNCTIONS:
            inner = _Scope(scope, _type_params(node))
            _declare_parameters(node, inner)
            body = node.child_by_field_name("body")
            if body is not None:
                _declare_locals(body, inner)
                self._visit(body, caller, cls, inner, this_is_class=this_is_class and kind == "arrow_function")
            return
        if kind == "call_expression":
            site = self._site(node, caller, cls, scope, this_is_class=this_is_class)
            if site is not None:
                self.sites.append(site)
        for child in node.named_children:
            self._visit(child, caller, cls, scope, this_is_class=this_is_class)

    def _site(self, call: Node, caller: str, cls: str | None, scope: _Scope, *, this_is_class: bool) -> _Site | None:
        callee = call.child_by_field_name("function")
        if callee is None or callee.type in ("super", "import"):
            return None
        line = call.start_point[0] + 1
        if callee.type == "identifier":
            name = node_text(callee)
            bound, _ = scope.find(name)
            return _Site(caller, cls, line, name, "local" if bound else "implicit")
        if callee.type != "member_expression":
            return _Site(caller, cls, line, "", "unknown")
        prop = callee.child_by_field_name("property")
        obj = _unwrap(callee.child_by_field_name("object"))
        name = node_text(prop) if prop is not None else ""
        if prop is None or prop.type != "property_identifier" or obj is None:
            return _Site(caller, cls, line, name, "unknown")
        return self._member_site(obj, name, caller, cls, line, scope, this_is_class=this_is_class)

    def _member_site(
        self, obj: Node, name: str, caller: str, cls: str | None, line: int, scope: _Scope, *, this_is_class: bool,
    ) -> _Site:
        kind = obj.type
        if kind == "this":
            return _Site(caller, cls, line, name, "this" if this_is_class else "unknown")
        if kind == "super":
            return _Site(caller, cls, line, name, "super" if this_is_class else "unknown")
        if kind == "identifier":
            bound, type_ref = scope.find(node_text(obj))
            if bound:
                return _Site(caller, cls, line, name, "typed" if type_ref else "unknown", type_ref)
            return _Site(caller, cls, line, name, "module", node_text(obj))
        if kind in ("as_expression", "satisfies_expression", "type_assertion"):
            ref = _type_ref(_last_type(obj))
            return _Site(caller, cls, line, name, "typed" if ref else "unknown", ref)
        if kind == "new_expression":
            ref = _expression_name(obj.child_by_field_name("constructor"))
            return _Site(caller, cls, line, name, "typed" if ref else "unknown", ref)
        if kind == "member_expression" and this_is_class:
            inner = _unwrap(obj.child_by_field_name("object"))
            prop = obj.child_by_field_name("property")
            if inner is not None and inner.type == "this" and prop is not None and prop.type == "property_identifier":
                return _Site(caller, cls, line, name, "field", node_text(prop))
        return _Site(caller, cls, line, name, "unknown")


# -- reading the tree ----------------------------------------------------------------------------


def _type_params(decl: Node) -> frozenset[str]:
    params = decl.child_by_field_name("type_parameters")
    names = (p.child_by_field_name("name") for p in (params.named_children if params else ()))
    return frozenset(node_text(n) for n in names if n is not None)


def _unless_type_param(ref: _TypeRef | None, type_params: frozenset[str]) -> _TypeRef | None:
    return None if ref and ref[0] in type_params else ref


def _string(node: Node | None) -> str | None:
    if node is None:
        return None
    fragment = next((c for c in node.named_children if c.type == "string_fragment"), None)
    return node_text(fragment) if fragment is not None else ""


def _name(decl: Node) -> str | None:
    name = decl.child_by_field_name("name")
    return node_text(name) if name is not None else None


def _unwrap(node: Node | None) -> Node | None:
    while node is not None and node.type in ("parenthesized_expression", "non_null_expression"):
        node = node.named_children[0] if node.named_children else None
    return node


def _last_type(node: Node) -> Node | None:
    """The type of `x as T`, `x satisfies T`, `<T>x`."""
    types = [
        c for c in node.named_children if c.type not in ("identifier", "this") and not c.type.endswith("expression")
    ]
    return types[-1] if types else None


def _expression_name(node: Node | None) -> _TypeRef | None:
    """`Base` or `ns.Base` written as an expression (`extends`, `new`)."""
    node = _unwrap(node)
    if node is None:
        return None
    if node.type == "identifier":
        return (node_text(node),)
    if node.type == "member_expression":
        obj = _unwrap(node.child_by_field_name("object"))
        prop = node.child_by_field_name("property")
        if obj is not None and obj.type == "identifier" and prop is not None:
            return (node_text(obj), node_text(prop))
    return None


def _type_ref(node: Node | None) -> _TypeRef | None:
    """The class a written type names, `_LIBRARY_TYPE` for one no project class can be, None if unread."""
    if node is None:
        return None
    kind = node.type
    if kind == "type_annotation":
        return _type_ref(node.named_children[0]) if node.named_children else None
    if kind == "type_identifier":
        return (node_text(node),)
    if kind == "nested_type_identifier":
        module = node.child_by_field_name("module")
        name = node.child_by_field_name("name")
        if module is not None and module.type == "identifier" and name is not None:
            return (node_text(module), node_text(name))
        return None
    if kind == "generic_type":
        return _type_ref(node.child_by_field_name("name"))
    if kind == "parenthesized_type":
        return _type_ref(node.named_children[0]) if node.named_children else None
    if kind == "union_type":
        alternatives = [t for t in _union_members(node) if not _is_nullish(t)]
        return _type_ref(alternatives[0]) if len(alternatives) == 1 else None
    if kind == "predefined_type":
        return None if node_text(node) in _UNTYPED else _LIBRARY_TYPE
    if kind in ("array_type", "literal_type", "function_type", "tuple_type", "template_literal_type"):
        return _LIBRARY_TYPE
    return None


def _union_members(node: Node) -> Iterator[Node]:
    for child in node.named_children:
        if child.type == "union_type":
            yield from _union_members(child)
        else:
            yield child


def _is_nullish(node: Node) -> bool:
    if node.type == "literal_type":
        return any(c.type in _NULLISH for c in node.named_children)
    return node.type == "predefined_type" and node_text(node) in _NULLISH


def _annotation(node: Node) -> _TypeRef | None:
    return _type_ref(node.child_by_field_name("type"))


def _variable_type(declarator: Node) -> _TypeRef | None:
    """What a declaration says its value is: the annotation, else `new C()` or `x as C`."""
    written = _annotation(declarator)
    if written is not None:
        return written
    value = _unwrap(declarator.child_by_field_name("value"))
    if value is None:
        return None
    if value.type == "new_expression":
        return _expression_name(value.child_by_field_name("constructor"))
    if value.type in ("as_expression", "satisfies_expression", "type_assertion"):
        return _type_ref(_last_type(value))
    return None


def _pattern_names(pattern: Node) -> Iterator[str]:
    kind = pattern.type
    if kind in ("identifier", "shorthand_property_identifier_pattern"):
        yield node_text(pattern)
    elif kind in ("object_pattern", "array_pattern"):
        for child in pattern.named_children:
            yield from _pattern_names(child)
    elif kind == "pair_pattern":
        value = pattern.child_by_field_name("value")
        if value is not None:
            yield from _pattern_names(value)
    elif kind in ("assignment_pattern", "object_assignment_pattern"):
        left = pattern.child_by_field_name("left") or (pattern.named_children[0] if pattern.named_children else None)
        if left is not None:
            yield from _pattern_names(left)
    elif kind == "rest_pattern":
        for child in pattern.named_children:
            yield from _pattern_names(child)


def _declared_names(decl: Node) -> Iterator[str]:
    """The names a declaration binds in its scope."""
    if decl.type in ("function_declaration", "generator_function_declaration", "function_signature",
                     "class_declaration", "abstract_class_declaration", "enum_declaration"):
        name = decl.child_by_field_name("name")
        if name is not None:
            yield node_text(name)
    elif decl.type in ("lexical_declaration", "variable_declaration"):
        for declarator in decl.named_children:
            target = declarator.child_by_field_name("name") if declarator.type == "variable_declarator" else None
            if target is not None:
                yield from _pattern_names(target)


def _declare_parameters(function: Node, scope: _Scope) -> None:
    single = function.child_by_field_name("parameter")
    if single is not None:
        for name in _pattern_names(single):
            scope.declare(name, None)
    params = function.child_by_field_name("parameters")
    for param in params.named_children if params else ():
        if param.type in ("required_parameter", "optional_parameter"):
            pattern = param.child_by_field_name("pattern")
            if pattern is None or pattern.type == "this":
                continue
            written = _annotation(param) if pattern.type == "identifier" else None
            for name in _pattern_names(pattern):
                scope.declare(name, written)
        else:
            for name in _pattern_names(param):
                scope.declare(name, None)


def _declare_locals(body: Node, scope: _Scope) -> None:
    """Every name the function's own body binds, in any block — not its nested functions'."""
    for child in body.named_children:
        kind = child.type
        if kind in ("lexical_declaration", "variable_declaration"):
            for declarator in child.named_children:
                if declarator.type != "variable_declarator":
                    continue
                target = declarator.child_by_field_name("name")
                if target is None:
                    continue
                written = _variable_type(declarator) if target.type == "identifier" else None
                for name in _pattern_names(target):
                    scope.declare(name, written)
        elif kind in ("function_declaration", "generator_function_declaration", "class_declaration",
                      "abstract_class_declaration"):
            for name in _declared_names(child):
                scope.declare(name, None)
            continue
        elif kind == "catch_clause":
            param = child.child_by_field_name("parameter")
            if param is not None:
                for name in _pattern_names(param):
                    scope.declare(name, None)
        elif kind == "for_in_statement":
            left = child.child_by_field_name("left")
            if left is not None:
                for name in _pattern_names(left):
                    scope.declare(name, None)
        if kind in _FUNCTIONS or kind in _NESTED_CLASSES:
            continue
        _declare_locals(child, scope)


# -- the project ---------------------------------------------------------------------------------


class _Target(NamedTuple):
    kind: str
    """`function` | `class` | `value` | `namespace` | `foreign` | `missing` | `ambiguous`."""
    fqn: str | None = None
    module: str | None = None
    typed: str | None = None
    """A module value's class, when the source wrote it."""
    candidates: tuple[str, ...] = ()


_FOREIGN = _Target("foreign")
_MISSING = _Target("missing")
_VALUE = _Target("value")


class TsNames:
    """Every module of one TypeScript or JavaScript pass, and the names each one uses."""

    def __init__(self, project_id: str, files: Sequence[TsCallFacts]) -> None:
        self._pid = project_id
        self._files = files
        self._modules = {f.path: f for f in files}
        self._classes = {facts.fqn: (f.path, facts) for f in files for facts in f.classes.values()}
        self._export_memo: dict[tuple[str, str], _Target] = {}

    # -- modules and exports -------------------------------------------------------------------

    def _module_for(self, from_path: str, specifier: str) -> str | None:
        """The module a relative specifier names in this pass; None for code outside it."""
        if not specifier.startswith("."):
            return None
        base = posixpath.normpath(posixpath.join(posixpath.dirname(from_path), specifier))
        if base.startswith(".."):
            return None
        stems = [base]
        for suffix in _JS_SUFFIXES:
            if base.endswith(suffix):
                stems.append(base[: -len(suffix)])
        if base in self._modules:
            return base
        for stem in stems:
            for suffix in _MODULE_SUFFIXES:
                if stem + suffix in self._modules:
                    return stem + suffix
        for suffix in _MODULE_SUFFIXES:
            index = posixpath.join(base, "index") + suffix
            if index in self._modules:
                return index
        return None

    def _export(self, path: str, name: str, open_: frozenset[tuple[str, str]] = frozenset()) -> _Target:
        key = (path, name)
        if key in self._export_memo:
            return self._export_memo[key]
        if key in open_:
            return _MISSING
        target = self._find_export(path, name, open_ | {key})
        self._export_memo[key] = target
        return target

    def _find_export(self, path: str, name: str, open_: frozenset[tuple[str, str]]) -> _Target:
        facts = self._modules[path]
        exported = facts.exports.get(name)
        if exported is not None:
            if exported.source is None:
                return self._binding(path, exported.local) if exported.local else _VALUE
            module = self._module_for(path, exported.source)
            if module is None:
                return _FOREIGN
            if exported.imported == "*":
                return _Target("namespace", module=module)
            return self._export(module, exported.imported or name, open_)
        if name == "default":
            return _MISSING
        found: list[_Target] = []
        for specifier in facts.star_exports:
            module = self._module_for(path, specifier)
            if module is None:
                found.append(_FOREIGN)
                continue
            target = self._export(module, name, open_)
            if target.kind != "missing":
                found.append(target)
        distinct = list(dict.fromkeys(found))
        if not distinct:
            return _MISSING
        if len(distinct) == 1:
            return distinct[0]
        if _FOREIGN in distinct:
            return _FOREIGN
        return _Target("ambiguous", candidates=tuple(t.fqn or "" for t in distinct))

    def _binding(self, path: str, name: str) -> _Target:
        facts = self._modules[path]
        binding = facts.bindings.get(name)
        if binding is None:
            return _FOREIGN
        if binding.kind == "function":
            return _Target("function", fqn=binding.fqn)
        if binding.kind == "class":
            return _Target("class", fqn=binding.fqn)
        if binding.kind == "value":
            typed = self._class_named(path, binding.type_ref) if binding.type_ref else None
            return _Target("value", typed=typed.fqn if typed is not None and typed.kind == "class" else None)
        module = self._module_for(path, binding.source or "")
        if module is None:
            return _FOREIGN
        if binding.kind == "namespace":
            return _Target("namespace", module=module)
        return self._export(module, binding.imported or "default")

    def _class_named(self, path: str, ref: _TypeRef) -> _Target:
        """What a written type names from a module: a project class, foreign code, or nothing known."""
        if ref == _LIBRARY_TYPE:
            return _FOREIGN
        target = self._binding(path, ref[0])
        if len(ref) == 1:
            return target
        if len(ref) == 2 and target.kind == "namespace" and target.module is not None:
            return self._export(target.module, ref[1])
        return target if target.kind == "foreign" else _MISSING

    # -- the index -----------------------------------------------------------------------------

    def _superclass(self, path: str, facts: _ClassFacts) -> tuple[str | None, bool]:
        """The project class this class extends, and whether a declared base is unknown code."""
        if facts.extends is None or facts.is_interface:
            return None, False
        if not facts.extends:
            return None, True
        target = self._class_named(path, facts.extends)
        if target.kind == "class" and target.fqn is not None and target.fqn in self._classes:
            return target.fqn, False
        return None, True

    def _interfaces(self, path: str, facts: _ClassFacts) -> list[str]:
        found: list[str] = []
        for ref in facts.implements:
            target = self._class_named(path, ref)
            if target.kind == "class" and target.fqn is not None and target.fqn in self._classes:
                found.append(target.fqn)
        return found

    def inheritance_edges(self) -> list[EdgeData]:
        """INHERITS to the project class a class extends or an interface extends, IMPLEMENTS to what a
        class implements — the classes the module's own names reach, never "the only one so named"."""
        edges: list[EdgeData] = []
        for fqn, (path, facts) in self._classes.items():
            superclass, _ = self._superclass(path, facts)
            if superclass is not None:
                edges.append(EdgeData(fqn, superclass, "INHERITS"))
            relation = "INHERITS" if facts.is_interface else "IMPLEMENTS"
            edges.extend(EdgeData(fqn, target, relation) for target in self._interfaces(path, facts))
        return edges

    def index(self) -> CallIndex:
        classes: dict[str, ClassInfo] = {}
        for fqn, (path, facts) in self._classes.items():
            superclass, unknown_base = self._superclass(path, facts)
            classes[fqn] = ClassInfo(
                fqn=fqn,
                methods={name: (MethodInfo(fqn=method, variadic_min=0),) for name, method in facts.methods.items()},
                superclasses=(superclass,) if superclass is not None else (),
                interfaces=tuple(self._interfaces(path, facts)),
                has_unknown_base=unknown_base,
                unknown_superclass=unknown_base,  # only a class's `extends` makes it unknown here
            )
        return CallIndex(classes=classes, scopes={}, root_members=TS_OBJECT_MEMBERS)

    def resolve_calls(self) -> CallResolution:
        index = self.index()
        scopes: dict[str, dict[str, list[ScopeEntry]]] = {}
        sites = [self._call_site(facts, site, scopes) for facts in self._files for site in facts.sites]
        index.scopes = scopes
        return resolve_calls(sites, index)

    # -- one call site -------------------------------------------------------------------------

    def _call_site(self, facts: TsCallFacts, site: _Site, scopes: dict[str, dict[str, list[ScopeEntry]]]) -> CallSite:
        path = facts.path
        cls = facts.classes[site.caller_class].fqn if site.caller_class in facts.classes else None
        base = CallSite(caller=site.caller, name=site.name, arity=0, line=site.line, receiver=Receiver.TYPED)
        form = site.form
        if form == "implicit":
            return self._scoped(base, f"{path}#", site.name, self._binding(path, site.name), scopes)
        if form == "this":
            return replace(base, receiver=Receiver.SELF, caller_class=cls) if cls else base
        if form == "super":
            return replace(base, receiver=Receiver.SUPER, caller_class=cls) if cls else base
        if form == "typed" and isinstance(site.detail, tuple):
            return self._typed(base, self._class_named(path, site.detail))
        if form == "field" and isinstance(site.detail, str) and cls is not None:
            return self._typed(base, self._field_type(cls, site.detail))
        if form == "module" and isinstance(site.detail, str):
            target = self._binding(path, site.detail)
            if target.kind == "class":
                return replace(base, receiver=Receiver.TYPE, target_class=target.fqn)
            if target.kind == "namespace" and target.module is not None:
                return self._scoped(
                    base, f"{target.module}#exports", site.name, self._export(target.module, site.name), scopes,
                )
            if target.kind == "value" and target.typed is not None:
                return replace(base, target_class=target.typed)
            if target.kind == "foreign":
                return replace(base, external=True)
        return base

    @staticmethod
    def _scoped(
        base: CallSite, key: str, name: str, target: _Target, scopes: dict[str, dict[str, list[ScopeEntry]]],
    ) -> CallSite:
        """A name the site's scope makes visible, entered in that scope as what it resolves to."""
        if target.kind == "value":
            return base
        entries: list[ScopeEntry]
        if target.kind == "function" and target.fqn is not None:
            entries = [MethodInfo(fqn=target.fqn, variadic_min=0)]
        elif target.kind == "foreign":
            entries = [EXTERNAL]
        elif target.kind == "ambiguous":
            entries = [MethodInfo(fqn=fqn or f"{key}.{i}", variadic_min=0) for i, fqn in enumerate(target.candidates)]
        else:
            entries = []
        scopes.setdefault(key, {ANY_NAME: [EXTERNAL]})[name] = entries
        return replace(base, receiver=Receiver.IMPLICIT, scope=key)

    def _typed(self, base: CallSite, target: _Target) -> CallSite:
        if target.kind == "class" and target.fqn is not None:
            return replace(base, target_class=target.fqn)
        if target.kind == "foreign":
            return replace(base, external=True)
        return base

    def _field_type(self, cls: str, name: str) -> _Target:
        """The written type of a field of `cls` or of a project class it extends."""
        seen: set[str] = set()
        current: str | None = cls
        while current is not None and current not in seen and current in self._classes:
            seen.add(current)
            path, facts = self._classes[current]
            if name in facts.fields:
                ref = facts.fields[name]
                return self._class_named(path, ref) if ref else _VALUE
            current, unknown_base = self._superclass(path, facts)
            if current is None and unknown_base:
                return _FOREIGN
        return _MISSING
