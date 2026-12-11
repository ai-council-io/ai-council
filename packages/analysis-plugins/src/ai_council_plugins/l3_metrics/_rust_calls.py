"""Call sites in Rust function bodies, each with its receiver read as rustc reads it (ADR-158).

## What it does not do

A macro's tokens are not parsed by tree-sitter, so a call inside `println!(…)`, `vec![…]`,
`assert_eq!(…)` or any other macro is not seen — not counted, not drawn — and the macro itself is
not a call. A body nested in a body (a `fn` or an `impl` inside a function) is not read; a call to
such a nested function is a call to a local name (`unknown_receiver`). A binding a pattern makes
(`if let Some(x)`, a `match` arm, a `for` loop, a tuple) has no type, and nor has a `let` whose type is
not written and whose value is not a constructor, a struct literal, a path to a project item, or a
call whose target declares its return type; a call on such a value has no edge. Closures' calls are
the enclosing function's. A bare `loop`'s bindings, a `while let`'s and an `if let`'s live in one
scope for the whole expression, so a name an `if let` binds also shadows in its `else`. An
associated function called through its trait without a receiver (`Default::default()`, `Tr::make()`)
names whatever `Self` the context infers: no edge.

## What it does

`RustCallReader.read` walks one function body with the scopes rustc has — blocks (with the names
their own `use` brings in, which shadow the module's), `let`, parameters, closures, patterns — and
`_Sites` turns each call into a `CallSite` for `_calls`: `f()` is looked up in the caller's scopes and
then its module (`RustNames.scope_entries`; a local of that name is a value, not the function);
`path::f()` through `Declarations.walk_path` to a module's function or a type's associated function;
`Trait::m(x, …)` to the impl of the trait for `x`'s type; `x.m()` by the type `x` was written with
(`_ExpressionTypes`) — a parameter, a `let`, a field, `self`, a call's declared return type, `?`
through `Option`/`Result`, `.await`. A tuple struct or an enum variant written as a call constructs a
value and is no call site; an unresolved name with a capital first letter is read as a library
constructor (`Some(x)`, `Ok(())`).
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, TypedDict, Unpack

from ai_council_plugins.l3_metrics._calls import ANY_NAME, CallSite, Foreign, Receiver, resolve_target
from ai_council_plugins.l3_metrics._rust_items import RsImpl, RsType
from ai_council_plugins.l3_metrics._rust_names import (
    EXTERNAL_TYPE,
    UNKNOWN_TYPE,
    Decl,
    TypeAnswer,
    TypeContext,
    type_arguments,
    visible_name,
)
from ai_council_plugins.l3_metrics._treesitter_base import node_text
from ai_council_plugins.rust_paths import path_segments, use_paths
from ai_council_plugins.rust_syntax import field_text, item_name

if TYPE_CHECKING:
    from tree_sitter import Node

    from ai_council_plugins.l3_metrics._rust_items import RsFunction
    from ai_council_plugins.l3_metrics._rust_names import RustNames

_NESTED_ITEMS = frozenset({
    "function_item", "impl_item", "trait_item", "mod_item", "struct_item", "enum_item", "union_item",
    "const_item", "static_item", "macro_definition",
})
_PATTERN_SKIP_FIELDS = frozenset({"type", "name"})
_FIRST_SEGMENTS = frozenset({"crate", "self", "super", "Self", ""})
_NOWHERE = Decl("absent")


@dataclass
class _Frame:
    """One scope: the values bound in it, and the items its `use` brings in, one by one or by glob."""

    values: dict[str, TypeAnswer] = field(default_factory=dict)
    items: dict[str, Decl] = field(default_factory=dict)
    globs: list[Decl] = field(default_factory=list)


@dataclass
class _Scopes:
    """The scopes of a body, innermost last; a value bound with no type known maps to UNKNOWN."""

    frames: list[_Frame] = field(default_factory=lambda: [_Frame()])

    def push(self) -> None:
        self.frames.append(_Frame())

    def pop(self) -> None:
        self.frames.pop()

    def bind(self, name: str, answer: TypeAnswer) -> None:
        self.frames[-1].values[name] = answer

    def lookup(self, name: str) -> TypeAnswer | None:
        for frame in reversed(self.frames):
            if name in frame.values:
                return frame.values[name]
        return None


@dataclass
class _Body:
    """One function being read: who calls, where, what `Self` and `self` are, its scopes."""

    caller: str
    types: TypeContext
    self_value: TypeAnswer
    scopes: _Scopes = field(default_factory=_Scopes)

    @property
    def module(self) -> str:
        return self.types.module


class _Where(TypedDict, total=False):
    """Where a call site points, beside its name and receiver: the one field each kind of call names."""

    caller_class: str
    target_class: str
    scope: str
    external: bool


@dataclass(frozen=True)
class _Reading:
    """One call being read: its body, line, argument count and first argument."""

    body: _Body
    line: int
    arity: int
    first_argument: Node | None = None
    trait_arguments: str = ""
    """The type arguments the call writes on its path's next-to-last segment (`Encoder::<&[u8]>::encode`)."""

    def site(self, name: str, receiver: Receiver, **where: Unpack[_Where]) -> CallSite:
        return CallSite(
            caller=self.body.caller, name=name, arity=self.arity, line=self.line, receiver=receiver, **where,
        )


class RustCallReader:
    """Reads the call sites of a project's functions."""

    def __init__(self, names: RustNames, functions: list[RsFunction]) -> None:
        self._names = names
        self.expressions = _ExpressionTypes(names, {f.fqn: f for f in functions}, self)
        self.calls = _Sites(names, self.expressions)
        self.expressions.sites = self.calls
        self.sites: list[CallSite] = []

    def read(self, function: RsFunction) -> None:
        body_node = function.node.child_by_field_name("body")
        if body_node is None:
            return
        body = _Body(function.fqn, self.context_of(function), self._self_value(function))
        body.types = replace(body.types, locals=lambda name: self.calls.block_item(name, body)[0])
        self._bind_parameters(function.node, body)
        self._walk(body_node, body)

    def context_of(self, function: RsFunction) -> TypeContext:
        """How the function's written types read: its impl's or trait's `Self`, its generics."""
        owner = function.owner
        if isinstance(owner, RsImpl):
            base = self._names.impl_context(owner)
        elif isinstance(owner, RsType):
            base = TypeContext(function.module, TypeAnswer("class", self._names.class_fqn(owner)))
        else:
            base = TypeContext(function.module)
        return self._names.types.generics([function.node], base)

    def _self_value(self, function: RsFunction) -> TypeAnswer:
        return self.context_of(function).self_type if function.has_self else UNKNOWN_TYPE

    def _bind_parameters(self, node: Node, body: _Body) -> None:
        parameters = node.child_by_field_name("parameters")
        for parameter in parameters.named_children if parameters else ():
            if parameter.type == "parameter":
                answer = self._names.types.type_of(parameter.child_by_field_name("type"), body.types)
                _bind_pattern(parameter.child_by_field_name("pattern"), answer, body.scopes)

    def _walk(self, node: Node, body: _Body) -> None:
        handler = _HANDLERS.get(node.type)
        if handler is not None:
            handler(self, node, body)
            return
        if node.type in _NESTED_ITEMS or node.type in ("macro_invocation", "use_declaration"):
            return
        for child in node.children:
            self._walk(child, body)

    def _block(self, node: Node, body: _Body) -> None:
        body.scopes.push()
        frame = body.scopes.frames[-1]
        for child in node.children:
            if child.type == "function_item" and (nested := item_name(child)):
                frame.values[nested] = UNKNOWN_TYPE
            elif child.type == "use_declaration":
                self._import_into(frame, child, body)
        for child in node.children:
            self._walk(child, body)
        body.scopes.pop()

    def _import_into(self, frame: _Frame, declaration: Node, body: _Body) -> None:
        for use in use_paths(declaration):
            found = self._names.declarations.walk_path(use.segments, body.module)
            if use.glob:
                frame.globs.append(found)
            elif visible_name(use) != "_":
                frame.items[visible_name(use)] = found

    def _scoped(self, node: Node, body: _Body) -> None:
        """An expression whose patterns bind names for the rest of it (`if let`, `while let`)."""
        body.scopes.push()
        for child in node.children:
            self._walk(child, body)
        body.scopes.pop()

    def _let(self, node: Node, body: _Body) -> None:
        value = node.child_by_field_name("value")
        if value is not None:
            self._walk(value, body)
        alternative = node.child_by_field_name("alternative")
        if alternative is not None:
            self._walk(alternative, body)
        written = node.child_by_field_name("type")
        answer = (
            self._names.types.type_of(written, body.types) if written is not None
            else self.expressions.type_of(value, body)
        )
        _bind_pattern(node.child_by_field_name("pattern"), answer, body.scopes)

    def _let_condition(self, node: Node, body: _Body) -> None:
        value = node.child_by_field_name("value")
        if value is not None:
            self._walk(value, body)
        _bind_pattern(node.child_by_field_name("pattern"), UNKNOWN_TYPE, body.scopes)

    def _for(self, node: Node, body: _Body) -> None:
        value = node.child_by_field_name("value")
        if value is not None:
            self._walk(value, body)
        body.scopes.push()
        _bind_pattern(node.child_by_field_name("pattern"), UNKNOWN_TYPE, body.scopes)
        loop_body = node.child_by_field_name("body")
        if loop_body is not None:
            self._walk(loop_body, body)
        body.scopes.pop()

    def _arm(self, node: Node, body: _Body) -> None:
        body.scopes.push()
        pattern = node.child_by_field_name("pattern")
        _bind_pattern(pattern, UNKNOWN_TYPE, body.scopes)
        for child in node.children:
            if child is not pattern:
                self._walk(child, body)
        body.scopes.pop()

    def _closure(self, node: Node, body: _Body) -> None:
        body.scopes.push()
        parameters = node.child_by_field_name("parameters")
        for parameter in parameters.named_children if parameters else ():
            written = parameter.child_by_field_name("type") if parameter.type == "parameter" else None
            answer = self._names.types.type_of(written, body.types) if written is not None else UNKNOWN_TYPE
            pattern = parameter.child_by_field_name("pattern") if parameter.type == "parameter" else parameter
            _bind_pattern(pattern, answer, body.scopes)
        closure_body = node.child_by_field_name("body")
        if closure_body is not None:
            self._walk(closure_body, body)
        body.scopes.pop()

    def _call(self, node: Node, body: _Body) -> None:
        site = self.calls.site_of(node, body)
        if site is not None:
            self.sites.append(site)
        for child in node.children:
            self._walk(child, body)


class _Sites:
    """Turns one call into the call site the core resolves."""

    def __init__(self, names: RustNames, expressions: _ExpressionTypes) -> None:
        self._names = names
        self._expressions = expressions

    def site_of(self, node: Node, body: _Body) -> CallSite | None:
        """The call site `node` (a `call_expression`) is, or None when it constructs a value."""
        function = node.child_by_field_name("function")
        if function is not None and function.type == "generic_function":
            function = function.child_by_field_name("function")
        arguments = node.child_by_field_name("arguments")
        named = _called_name(function) or node
        given = arguments.named_children if arguments is not None else []
        reading = _Reading(body, named.start_point[0] + 1, len(given), given[0] if given else None)
        if function is None:
            return self._unknown(reading, "")
        if function.type == "field_expression":
            return self._method_call(function, reading)
        if function.type == "identifier":
            return self._plain_call(node_text(function), reading)
        if function.type == "scoped_identifier":
            return self._path_call(function, reading)
        return self._unknown(reading, node_text(function))

    def block_item(self, name: str, body: _Body) -> tuple[Decl | None, bool]:
        """What a block's `use` names `name` — innermost first — and whether a glob of code the
        project does not contain could also name it on the way out."""
        foreign = False
        for frame in reversed(body.scopes.frames):
            if name in frame.items:
                return frame.items[name], foreign
            found = [self._names.declarations.glob_member(g, name) for g in frame.globs]
            project = [d for d in found if d.kind not in ("absent", "external")]
            foreign = foreign or any(d.kind == "external" for d in found)
            if project:
                return (project[0] if len(project) == 1 and not foreign else Decl("ambiguous")), foreign
        return None, foreign

    def _method_call(self, function: Node, reading: _Reading) -> CallSite:
        name = field_text(function, "field")
        receiver = function.child_by_field_name("value")
        if receiver is not None and receiver.type == "self":
            own = reading.body.self_value
            if own.kind == "class":
                return reading.site(name, Receiver.SELF, caller_class=own.fqn)
            return self._typed(own, name, reading)
        return self._typed(self._expressions.type_of(receiver, reading.body), name, reading)

    def _typed(self, answer: TypeAnswer, name: str, reading: _Reading) -> CallSite:
        if answer.kind == "class":
            return reading.site(name, Receiver.TYPED, target_class=answer.fqn)
        if answer.kind in ("external", "wrapped"):
            return reading.site(name, Receiver.TYPED, external=True)
        return self._unknown(reading, name)

    def _plain_call(self, name: str, reading: _Reading) -> CallSite | None:
        if reading.body.scopes.lookup(name) is not None:
            return self._unknown(reading, name)
        local, foreign = self.block_item(name, reading.body)
        if local is not None:
            return self._decl_call(local, name, reading)
        entries = self._names.scope_entries(reading.body.module, name)
        library_only = entries is not None and all(isinstance(e, Foreign) and e.reason == "library" for e in entries)
        if entries is None or (library_only and name[:1].isupper()):
            return None
        if foreign and not library_only:
            return self._reason(reading, name, "ambiguous")
        self._names.scopes.setdefault(reading.body.module, {})[name] = entries
        return reading.site(name, Receiver.IMPLICIT, scope=reading.body.module)

    def _path_call(self, function: Node, reading: _Reading) -> CallSite | None:
        segments = path_segments(function)
        if not segments:
            return self._unknown(reading, node_text(function))
        if segments[:-1] == ("Self",):
            return self._on_type(reading.body.types.self_type, segments[-1], reading)
        local, foreign = (None, False) if segments[0] in _FIRST_SEGMENTS else self.block_item(segments[0], reading.body)
        if local is not None:
            decl = self._names.declarations.walk_from(local, segments[1:])
        else:
            decl = self._names.declarations.walk_path(segments, reading.body.module)
        if foreign and decl.kind not in ("external", "absent"):
            return self._reason(reading, segments[-1], "ambiguous")
        written = replace(reading, trait_arguments=type_arguments(function.child_by_field_name("path")))
        return self._decl_call(decl, segments[-1], written)

    def _decl_call(self, decl: Decl, name: str, reading: _Reading) -> CallSite | None:
        """The site of a call whose name, or path, led to `decl`."""
        if decl.kind == "fn" and decl.function is not None:
            target = self._names.module_class(decl.function.module)
            return reading.site(decl.function.name, Receiver.TYPE, target_class=target)
        if decl.kind == "type" and decl.member and decl.rs_type is not None:
            if decl.rs_type.kind == "trait":
                return self._through_trait(decl.rs_type, decl.member, reading)
            return reading.site(decl.member, Receiver.TYPE, target_class=self._names.class_fqn(decl.rs_type))
        if decl.kind in ("variant", "type") or (decl.kind == "external" and name[:1].isupper()):
            return None
        if decl.kind == "external":
            return reading.site(name, Receiver.TYPE, external=True)
        return self._reason(reading, name, "no_declaration" if decl.kind in ("absent", "module") else decl.kind)

    def _through_trait(self, trait: RsType, member: str, reading: _Reading) -> CallSite:
        """`Trait::m(x, …)`: the impl of the trait for `x`'s type, or the trait's declaration when `x`
        is itself typed by the trait (a bound, `dyn`, `impl`)."""
        declared = next((m for m in trait.methods if m.name == member), None)
        if declared is not None and not declared.has_self:
            return self._unknown(reading, member)
        trait_fqn = self._names.class_fqn(trait)
        receiver = self._expressions.type_of(reading.first_argument, reading.body)
        if receiver.kind != "class":
            return self._typed(receiver, member, reading)
        held = self._names.type_by_class.get(receiver.fqn)
        if receiver.fqn.startswith("rust_bounds/") or (held is not None and held.kind == "trait"):
            return reading.site(member, Receiver.TYPE, target_class=trait_fqn)
        impl_class = self._names.trait_impl_class(receiver.fqn, trait_fqn, reading.trait_arguments)
        if impl_class is not None:
            return reading.site(member, Receiver.TYPE, target_class=impl_class)
        return self._reason(reading, member, "ambiguous" if self._names.is_blanket_name(member) else "library")

    def _on_type(self, answer: TypeAnswer, name: str, reading: _Reading) -> CallSite:
        if answer.kind == "class":
            return reading.site(name, Receiver.TYPE, target_class=answer.fqn)
        if answer.kind == "external":
            return reading.site(name, Receiver.TYPE, external=True)
        return self._unknown(reading, name)

    def _unknown(self, reading: _Reading, name: str) -> CallSite:
        return reading.site(name, Receiver.TYPED)

    def _reason(self, reading: _Reading, name: str, reason: str) -> CallSite:
        key = f"#{reason}"
        self._names.scopes.setdefault(key, {ANY_NAME: [Foreign(reason)]})
        return reading.site(name, Receiver.IMPLICIT, scope=key)


class _ExpressionTypes:
    """The type of an expression, as far as what is written says it."""

    def __init__(self, names: RustNames, functions: dict[str, RsFunction], reader: RustCallReader) -> None:
        self._names = names
        self._functions = functions
        self._reader = reader
        self.sites: _Sites | None = None

    def type_of(self, node: Node | None, body: _Body) -> TypeAnswer:
        if node is None:
            return UNKNOWN_TYPE
        if node.type == "self":
            return body.self_value
        read = _EXPRESSION_TYPES.get(node.type)
        return read(self, node, body) if read is not None else UNKNOWN_TYPE

    def _identifier(self, node: Node, body: _Body) -> TypeAnswer:
        return body.scopes.lookup(node_text(node)) or UNKNOWN_TYPE

    def _inner(self, node: Node, body: _Body) -> TypeAnswer:
        inner = node.child_by_field_name("value") or (node.named_children[0] if node.named_children else None)
        return self.type_of(inner, body)

    def _try(self, node: Node, body: _Body) -> TypeAnswer:
        wrapped = self._inner(node, body)
        if wrapped.kind == "wrapped" and wrapped.inner is not None:
            return wrapped.inner
        return UNKNOWN_TYPE

    def _field(self, node: Node, body: _Body) -> TypeAnswer:
        owner = self.type_of(node.child_by_field_name("value"), body)
        rs_type = self._names.type_by_class.get(owner.fqn) if owner.kind == "class" else None
        if rs_type is None:
            return EXTERNAL_TYPE if owner.kind == "external" else UNKNOWN_TYPE
        written = rs_type.fields().get(field_text(node, "field"))
        return self._names.types.type_of(written, TypeContext(rs_type.module, owner))

    def _struct(self, node: Node, body: _Body) -> TypeAnswer:
        name = node.child_by_field_name("name")
        return self._names.types.type_of(name, body.types) if name is not None else UNKNOWN_TYPE

    def _call(self, node: Node, body: _Body) -> TypeAnswer:
        site = self.sites.site_of(node, body) if self.sites is not None else None
        target = resolve_target(site, self._names.index) if site is not None else None
        function = self._functions.get(target or "")
        if function is None:
            return EXTERNAL_TYPE if site is not None and site.external else UNKNOWN_TYPE
        returns = function.node.child_by_field_name("return_type")
        if returns is None:
            return EXTERNAL_TYPE
        # The callee's generic parameters are whatever this call instantiates them with: unknown here.
        ctx = self._reader.context_of(function)
        unknown_generics = tuple((name, UNKNOWN_TYPE) for name, _ in ctx.generics)
        return self._names.types.type_of(returns, TypeContext(ctx.module, ctx.self_type, unknown_generics))


def _called_name(function: Node | None) -> Node | None:
    """The token that names what is called — its line is the call's line, also in a chain split over lines."""
    if function is None:
        return None
    if function.type == "field_expression":
        return function.child_by_field_name("field")
    if function.type == "scoped_identifier":
        return function.child_by_field_name("name")
    return function


def _bind_pattern(pattern: Node | None, answer: TypeAnswer, scopes: _Scopes) -> None:
    """Bind the names a pattern introduces: a plain name takes `answer`, any other binding none."""
    if pattern is None:
        return
    if pattern.type == "identifier":
        scopes.bind(node_text(pattern), answer)
        return
    if pattern.type == "mut_pattern":
        named = pattern.named_children
        _bind_pattern(named[-1] if named else None, answer, scopes)
        return
    for name in _pattern_names(pattern):
        scopes.bind(name, UNKNOWN_TYPE)


def _pattern_names(pattern: Node) -> list[str]:
    """The names a pattern binds. A capitalised identifier names a constant or a unit variant, as
    Rust's naming conventions write them, not a binding."""
    names: list[str] = []
    for index, child in enumerate(pattern.children):
        if pattern.field_name_for_child(index) in _PATTERN_SKIP_FIELDS or child.type == "scoped_identifier":
            if pattern.type == "field_pattern" and pattern.child_by_field_name("pattern") is None:
                names.append(node_text(child))
            continue
        if child.type == "identifier":
            if not node_text(child)[:1].isupper():
                names.append(node_text(child))
        else:
            names.extend(_pattern_names(child))
    return names


_HANDLERS = {
    "block": RustCallReader._block,
    "let_declaration": RustCallReader._let,
    "let_condition": RustCallReader._let_condition,
    "if_expression": RustCallReader._scoped,
    "while_expression": RustCallReader._scoped,
    "for_expression": RustCallReader._for,
    "match_arm": RustCallReader._arm,
    "closure_expression": RustCallReader._closure,
    "call_expression": RustCallReader._call,
}

_EXPRESSION_TYPES = {
    "identifier": _ExpressionTypes._identifier,
    "parenthesized_expression": _ExpressionTypes._inner,
    "reference_expression": _ExpressionTypes._inner,
    "unary_expression": _ExpressionTypes._inner,
    "await_expression": _ExpressionTypes._inner,
    "try_expression": _ExpressionTypes._try,
    "field_expression": _ExpressionTypes._field,
    "struct_expression": _ExpressionTypes._struct,
    "call_expression": _ExpressionTypes._call,
}
