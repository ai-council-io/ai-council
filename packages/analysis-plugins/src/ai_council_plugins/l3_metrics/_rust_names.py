"""Names in a Rust project the way rustc reads them: paths to items, written types, the call index.

## What it does not do

It knows only what it parsed. A module of the project whose file was not read — the edit hook reads
one file — answers nothing, so a call into it has no edge (`unparsed`). It infers no types: a `let`
without a written type takes one only from a constructor, a struct literal or a function whose
return type is written (`_rust_calls`). Visibility is not checked (code that compiles names only what
it may see), so a private `use` is followed like a public one. A blanket `impl<T: …> Tr for T` makes
each of its method names ambiguous for every receiver, whatever the bound admits. A path through a
macro, a `#[path]` module or a qualified path (`<T as Tr>::m`) is not followed.

## What it does

`Declarations.walk_path` follows a path from where it is written — `crate`, `self`, `super`, `::`, a
name the module declares or imports one by one, then through its globs (two globs naming it are
ambiguous, a glob of another crate makes a project match ambiguous), a crate of the project — through
modules and re-exports to a type, a function, a module, or code the project does not contain.
`Types.type_of` reads a written type (`&T`, `Box<T>`, `Self`, a generic bounded by a project trait,
`impl Tr`, `dyn Tr`) into the project class it names. `RustNames.index` is the call index of `_calls`:
each type is a class whose own methods answer first, its trait impls' methods next (a name two impls
give is ambiguous, as rustc's E0034), then its traits' default methods, then — for any other name —
the standard library's blanket impls (`library`); a trait is a class of its declarations with its
supertraits; a module is a class of its free functions. Rust has no overloading, so a call's arity
decides nothing.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from ai_council_plugins.l3_metrics._calls import EXTERNAL, CallIndex, ClassInfo, Foreign, MethodInfo, ScopeEntry
from ai_council_plugins.l3_metrics._treesitter_base import node_text
from ai_council_plugins.rust_paths import path_segments

if TYPE_CHECKING:
    from tree_sitter import Node

    from ai_council_plugins.context import EdgeData
    from ai_council_plugins.l3_metrics._rust_items import RsFile, RsFunction, RsImpl, RsType
    from ai_council_plugins.rust_paths import UsePath

#: How many imports a lookup follows before it gives up and answers `absent`; cycles end earlier, on
#: their own (`Declarations.declaration`), so only a chain of re-exports this long could reach it.
_MAX_DEPTH = 16
_SMART_POINTERS = frozenset({"Box", "Rc", "Arc"})
_WRAPPERS = frozenset({"Option", "Result"})
_TYPE_NODES = frozenset({"type_identifier", "scoped_type_identifier", "generic_type"})
_FOREIGN_TYPE_NODES = frozenset({"primitive_type", "tuple_type", "array_type", "unit_type", "function_type"})
_STOPS = frozenset({"external", "ambiguous", "unparsed"})


def any_arity(fqn: str) -> MethodInfo:
    """A Rust function as the core reads it: there is no overloading, so every arity is its own."""
    return MethodInfo(fqn, variadic_min=0)


@dataclass(frozen=True)
class Decl:
    """What a path names: a `module`, a `type` (with the `member` named after it, if any), an `fn`,
    an enum `variant` — or why it names nothing of the project: `external`, `ambiguous`, `unparsed`,
    `absent`."""

    kind: str
    module: str = ""
    rs_type: RsType | None = None
    function: RsFunction | None = None
    member: str = ""


_EXTERNAL = Decl("external")
_AMBIGUOUS = Decl("ambiguous")
_UNPARSED = Decl("unparsed")
_ABSENT = Decl("absent")


class Declarations:
    """Every module's declarations and imports, and the walk of a path through them."""

    def __init__(
        self, files: list[RsFile], modules: frozenset[str], crate_names: frozenset[str], declared: frozenset[str],
    ) -> None:
        self.modules = modules
        self.crate_names = crate_names
        self.declared = declared
        """Modules some file of the project writes — a file module or an inline one. Any other module
        is an ancestor of those and declares nothing."""
        self.types: dict[str, RsType] = {t.dotted: t for f in files for t in f.types}
        self.functions: dict[str, dict[str, RsFunction]] = {}
        self.uses: dict[str, list[UsePath]] = {}
        self.crate_roots: dict[str, str] = {}
        self.parsed: set[str] = set()
        self._trail: set[tuple[str, str]] = set()
        self._cuts: list[set[tuple[str, str]]] = []
        """Per lookup under way, the lookups above it its walk was cut at (a cycle back to them, or the
        depth running out): an answer that leaned on one of those is not final until that one is."""
        self._answers: dict[tuple[str, str], Decl] = {}
        """Final answers: computed with no cut but to themselves, so they depend on nothing but the code."""
        self._glob_sources: dict[tuple[str, int], Decl] = {}
        """What each glob's path names, read once: it does not depend on the name being looked for."""
        for rs_file in files:
            self._add(rs_file)

    def _add(self, rs_file: RsFile) -> None:
        for function in rs_file.functions:
            self.functions.setdefault(function.module, {}).setdefault(function.name, function)
        for module, uses in rs_file.uses.items():
            self.uses.setdefault(module, []).extend(uses)
        for module in rs_file.modules:
            self.crate_roots[module] = rs_file.crate_root
            self.parsed.add(module)

    def walk_path(self, segments: tuple[str, ...], module: str, depth: int = _MAX_DEPTH) -> Decl:
        """What `segments`, written in `module`, name — following modules, imports and re-exports."""
        if not segments or depth <= 0:
            return _ABSENT
        current, rest = self._start(segments, module, depth)
        return self.walk_from(current, rest, depth)

    def walk_from(self, start: Decl, rest: tuple[str, ...], depth: int = _MAX_DEPTH) -> Decl:
        """Where `rest` leads from what a path's first segment already named — a block's `use`."""
        current = start
        for segment in rest:
            current = self._step(current, segment, depth)
        return current

    def _start(self, segments: tuple[str, ...], module: str, depth: int) -> tuple[Decl, tuple[str, ...]]:
        first, rest = segments[0], segments[1:]
        if first == "":
            return (self._crate(rest[0]), rest[1:]) if rest else (_ABSENT, ())
        if first == "crate":
            return Decl("module", self.crate_roots.get(module, module.split(".", 1)[0])), rest
        if first in ("self", "super"):
            return self._relative(segments, module)
        found = self.declaration(module, first, depth - 1)
        if found.kind == "absent":
            return (Decl("module", first) if first in self.crate_names else _EXTERNAL), rest
        return found, rest

    def _crate(self, name: str) -> Decl:
        return Decl("module", name) if name in self.crate_names else _EXTERNAL

    def _relative(self, segments: tuple[str, ...], module: str) -> tuple[Decl, tuple[str, ...]]:
        base = module.split(".")
        root_length = len(self.crate_roots.get(module, base[0]).split("."))
        index = 1 if segments[0] == "self" else 0
        while index < len(segments) and segments[index] == "super":
            if len(base) <= root_length:
                return _ABSENT, ()
            base = base[:-1]
            index += 1
        return Decl("module", ".".join(base)), segments[index:]

    def _step(self, current: Decl, segment: str, depth: int) -> Decl:
        if current.kind == "module":
            return self.declaration(current.module, segment, depth - 1)
        if current.kind == "type" and not current.member and current.rs_type is not None:
            kind = "variant" if segment in current.rs_type.variants() else "type"
            return Decl(kind, current.module, rs_type=current.rs_type, member=segment)
        return current if current.kind in _STOPS else _ABSENT

    def declaration(self, module: str, name: str, depth: int = _MAX_DEPTH) -> Decl:
        """What `name` is in `module`: a child module, an item it declares, an import, a glob's item.

        A lookup already under way for the same (module, name) — globs that import each other — adds
        nothing and answers `absent`, so the answer does not depend on where the walk ran out: answers
        combine as a union, so the cycle's own contribution is what the rest of it finds. An answer is
        kept once it is final — no cut but to itself — since a crate whose every module imports a
        prelude by glob otherwise asks the same question again for every call.
        """
        if f"{module}.{name}" in self.modules:
            return Decl("module", f"{module}.{name}")
        if module not in self.parsed:
            return _UNPARSED if module in self.declared else _ABSENT
        key = (module, name)
        if key in self._answers:
            return self._answers[key]
        if key in self._trail or depth <= 0:
            self._cut_at(key if key in self._trail else ("", "depth"))
            return _ABSENT
        self._trail.add(key)
        self._cuts.append(set())
        try:
            found = self._lookup(module, name, depth)
        finally:
            self._trail.discard(key)
            cuts = self._cuts.pop()
        self._settle(key, cuts, lambda: self._answers.__setitem__(key, found))
        return found

    def _cut_at(self, key: tuple[str, str]) -> None:
        if self._cuts:
            self._cuts[-1].add(key)

    def _settle(self, key: tuple[str, str] | None, cuts: set[tuple[str, str]], keep: Callable[[], None]) -> None:
        """Keep an answer whose walk was cut nowhere but at itself; pass any other cut up."""
        cuts.discard(key) if key is not None else None
        if not cuts:
            keep()
        elif self._cuts:
            self._cuts[-1].update(cuts)

    def _lookup(self, module: str, name: str, depth: int) -> Decl:
        own = self._own(module, name)
        if own is not None:
            return own
        imported = self._imported(module, name, depth)
        return imported if imported is not None else self._through_globs(module, name, depth)

    def _own(self, module: str, name: str) -> Decl | None:
        rs_type = self.types.get(f"{module}.{name}")
        if rs_type is not None:
            return Decl("type", module, rs_type=rs_type)
        function = self.functions.get(module, {}).get(name)
        return Decl("fn", module, function=function) if function is not None else None

    def _imported(self, module: str, name: str, depth: int) -> Decl | None:
        for use in self.uses.get(module, ()):
            if not use.glob and visible_name(use) == name:
                return self.walk_path(use.segments, module, depth - 1)
        return None

    def _through_globs(self, module: str, name: str, depth: int) -> Decl:
        answers: list[Decl] = []
        foreign = False
        for index, use in enumerate(self.uses.get(module, ())):
            if use.glob:
                found = self.glob_member(self._glob_source(module, index, use, depth), name, depth)
                foreign = foreign or found.kind == "external"
                if found.kind not in ("absent", "external"):
                    answers.append(found)
        if len(answers) == 1 and not foreign:
            return answers[0]
        if answers:
            return _AMBIGUOUS
        return _EXTERNAL if foreign else _ABSENT

    def _glob_source(self, module: str, index: int, use: UsePath, depth: int) -> Decl:
        """What the glob `use` of `module` imports from — kept once its walk was cut nowhere."""
        key = (module, index)
        if key in self._glob_sources:
            return self._glob_sources[key]
        self._cuts.append(set())
        try:
            found = self.walk_path(use.segments, module, depth - 1)
        finally:
            cuts = self._cuts.pop()
        self._settle(None, cuts, lambda: self._glob_sources.__setitem__(key, found))
        return found

    def glob_member(self, source: Decl, name: str, depth: int = _MAX_DEPTH) -> Decl:
        """What a glob of `source` (a module, or an enum's variants) brings in under `name`."""
        if source.kind == "module":
            return self.declaration(source.module, name, depth - 1)
        if source.kind == "type" and source.rs_type is not None and name in source.rs_type.variants():
            return Decl("variant", source.module, rs_type=source.rs_type, member=name)
        return source if source.kind in _STOPS else _ABSENT


def visible_name(use: UsePath) -> str:
    return use.alias or (use.segments[-1] if use.segments else "")


@dataclass(frozen=True)
class TypeAnswer:
    """A written type, read: `class` (a project type or trait, by fqn), `external`, `unknown`, or
    `wrapped` — an `Option<T>` / `Result<T, E>` whose `?` gives `inner`."""

    kind: str
    fqn: str = ""
    inner: TypeAnswer | None = None


EXTERNAL_TYPE = TypeAnswer("external")
UNKNOWN_TYPE = TypeAnswer("unknown")


@dataclass(frozen=True)
class TypeContext:
    """Where a written type is read: its module, what `Self` is, the generic parameters in scope, and
    the names a block's `use` brings in, which shadow the module's (`locals`, consulted first)."""

    module: str
    self_type: TypeAnswer = UNKNOWN_TYPE
    generics: tuple[tuple[str, TypeAnswer], ...] = ()
    locals: Callable[[str], Decl | None] | None = None


class ClassFqn:
    """The fqn of a type's class node: `{project}::rust_class/{module}.{Name}`."""

    def __init__(self, project_id: str) -> None:
        self._project_id = project_id

    def __call__(self, rs_type: RsType) -> str:
        return f"{self._project_id}::rust_class/{rs_type.dotted}"


class Types:
    """Written types read into the project classes they name."""

    def __init__(self, declarations: Declarations, class_fqn: ClassFqn) -> None:
        self._declarations = declarations
        self._class_fqn = class_fqn
        self.bound_sets: dict[str, tuple[str, ...]] = {}
        self.classes: dict[str, ClassInfo] = {}
        """The call index's classes; a set of bounds read later is added here as it is first read."""

    def type_of(self, node: Node | None, ctx: TypeContext) -> TypeAnswer:
        if node is None:
            return UNKNOWN_TYPE
        if node.type in ("reference_type", "pointer_type"):
            return self.type_of(node.child_by_field_name("type"), ctx)
        if node.type in ("abstract_type", "dynamic_type"):
            return self.type_of(node.child_by_field_name("trait"), ctx)
        if node.type == "generic_type":
            return self._generic(node, ctx)
        if node.type in ("type_identifier", "scoped_type_identifier"):
            return self._named(node, ctx)
        return EXTERNAL_TYPE if node.type in _FOREIGN_TYPE_NODES else UNKNOWN_TYPE

    def _named(self, node: Node, ctx: TypeContext) -> TypeAnswer:
        text = node_text(node)
        if text == "Self":
            return ctx.self_type
        segments = path_segments(node)
        local = ctx.locals(segments[0]) if ctx.locals is not None and segments else None
        if local is not None and segments:
            return self.answer(self._declarations.walk_from(local, segments[1:]))
        for name, answer in ctx.generics:
            if name == text:
                return answer
        return self.answer(self._declarations.walk_path(segments, ctx.module) if segments else _ABSENT)

    def answer(self, decl: Decl) -> TypeAnswer:
        if decl.kind == "type" and decl.rs_type is not None and not decl.member:
            return TypeAnswer("class", self._class_fqn(decl.rs_type))
        return EXTERNAL_TYPE if decl.kind == "external" else UNKNOWN_TYPE

    def _generic(self, node: Node, ctx: TypeContext) -> TypeAnswer:
        base_node = node.child_by_field_name("type")
        if base_node is None:
            return UNKNOWN_TYPE
        base = self._named(base_node, ctx)
        name = node_text(base_node).rsplit("::", 1)[-1]
        if base.kind != "external" or name not in _SMART_POINTERS | _WRAPPERS:
            return base
        inner = self.type_of(_first_type_argument(node), ctx)
        return inner if name in _SMART_POINTERS else TypeAnswer("wrapped", inner=inner)

    def generics(self, items: list[Node], ctx: TypeContext) -> TypeContext:
        """`ctx` with the type parameters of `items` (an impl, a function), each read from its bounds."""
        bounds: dict[str, list[TypeAnswer]] = {}
        for item in items:
            for name, bound in bounds_of(item):
                bounds.setdefault(name, []).extend(self.type_of(b, ctx) for b in bound)
        read = tuple((name, self._bounded(answers)) for name, answers in bounds.items())
        return TypeContext(ctx.module, ctx.self_type, (*read, *ctx.generics), ctx.locals)

    def _bounded(self, answers: list[TypeAnswer]) -> TypeAnswer:
        traits = tuple(sorted({a.fqn for a in answers if a.kind == "class"}))
        if not traits:
            return EXTERNAL_TYPE
        if len(traits) == 1:
            return TypeAnswer("class", traits[0])
        key = f"rust_bounds/{'+'.join(traits)}"
        self.bound_sets[key] = traits
        self.classes.setdefault(key, ClassInfo(fqn=key, methods={}, interfaces=traits, has_unknown_base=True))
        return TypeAnswer("class", key)


def _first_type_argument(node: Node) -> Node | None:
    arguments = node.child_by_field_name("type_arguments")
    if arguments is None:
        return None
    return next((c for c in arguments.named_children if c.type != "lifetime"), None)


def bounds_of(item: Node) -> list[tuple[str, list[Node]]]:
    """The type parameters `item` declares, each with the types its bounds and `where` clause name."""
    found: list[tuple[str, list[Node]]] = []
    parameters = item.child_by_field_name("type_parameters")
    for parameter in parameters.named_children if parameters else ():
        name = parameter.child_by_field_name("name")
        if parameter.type == "type_parameter" and name is not None:
            found.append((node_text(name), _bound_types(parameter.child_by_field_name("bounds"))))
    where = next((c for c in item.children if c.type == "where_clause"), None)
    for predicate in where.named_children if where else ():
        left = predicate.child_by_field_name("left")
        if left is not None and left.type == "type_identifier":
            found.append((node_text(left), _bound_types(predicate.child_by_field_name("bounds"))))
    return found


def _bound_types(bounds: Node | None) -> list[Node]:
    return [c for c in bounds.named_children if c.type in _TYPE_NODES] if bounds else []


@dataclass(frozen=True)
class ProjectModules:
    """What L1 knows of the whole project's modules, whichever files this run reads."""

    modules: frozenset[str]
    crate_names: frozenset[str]
    declared: frozenset[str]

    @classmethod
    def from_l1(cls, metadata: dict) -> ProjectModules:
        return cls(
            modules=frozenset(metadata.get("package_fqns", {})),
            crate_names=frozenset(metadata.get("crate_fqns", {})),
            declared=frozenset(metadata.get("declared_modules", {})),
        )


class RustNames:
    """The call index of a Rust project, and what its impls attach to."""

    def __init__(self, project_id: str, files: list[RsFile], scope: ProjectModules) -> None:
        self.project_id = project_id
        self.declarations = Declarations(files, scope.modules, scope.crate_names, scope.declared)
        self.class_fqn = ClassFqn(project_id)
        self.types = Types(self.declarations, self.class_fqn)
        self.impls = [impl for f in files for impl in f.impls]
        self.traits = [t for f in files for t in f.types if t.kind == "trait"]
        self.type_by_class: dict[str, RsType] = {
            self.class_fqn(t): t for t in self.declarations.types.values()
        }
        self.scopes: dict[str, dict[str, list[ScopeEntry]]] = {}
        """What a call with no receiver may mean, by its scope key and name — filled as calls are read."""
        self._contexts: dict[int, TypeContext] = {}
        self._index: CallIndex | None = None
        self._blanket_names: frozenset[str] | None = None

    def impl_context(self, impl: RsImpl) -> TypeContext:
        """How an impl's written types read: `Self` is its type, its generic parameters are in scope."""
        key = id(impl)
        if key not in self._contexts:
            with_generics = self.types.generics([impl.node], TypeContext(impl.module))
            self_type = self.types.type_of(impl.self_type, with_generics)
            self._contexts[key] = TypeContext(impl.module, self_type, with_generics.generics)
        return self._contexts[key]

    def owner_of(self, impl: RsImpl) -> TypeAnswer:
        return self.impl_context(impl).self_type

    def trait_of(self, impl: RsImpl) -> TypeAnswer:
        return self.types.type_of(impl.trait, self.impl_context(impl)) if impl.trait is not None else UNKNOWN_TYPE

    def is_blanket(self, impl: RsImpl) -> bool:
        """`impl<T: …> Tr for T` (or `for &T`): an impl for every type its bound admits."""
        written = impl.self_type
        while written is not None and written.type in ("reference_type", "pointer_type"):
            written = written.child_by_field_name("type")
        return written is not None and node_text(written) in {name for name, _ in bounds_of(impl.node)}

    def supertraits(self, trait: RsType) -> list[str]:
        ctx = TypeContext(trait.module)
        bounds = _bound_types(trait.node.child_by_field_name("bounds"))
        return [a.fqn for a in (self.types.type_of(b, ctx) for b in bounds) if a.kind == "class"]

    def inheritance_edges(self) -> list[EdgeData]:
        """IMPLEMENTS from a type to each project trait an impl gives it; INHERITS between traits."""
        from ai_council_plugins.context import EdgeData

        pairs: dict[tuple[str, str, str], None] = {}
        for impl in self.impls:
            owner, trait = self.owner_of(impl), self.trait_of(impl)
            if owner.kind == "class" and trait.kind == "class":
                pairs[(owner.fqn, trait.fqn, "IMPLEMENTS")] = None
        for trait in self.traits:
            for supertrait in self.supertraits(trait):
                pairs[(self.class_fqn(trait), supertrait, "INHERITS")] = None
        return [EdgeData(source, target, kind) for source, target, kind in pairs]

    @property
    def index(self) -> CallIndex:
        if self._index is None:
            self._index = _IndexBuilder(self).build()
        return self._index

    def module_class(self, module: str) -> str:
        return f"{self.project_id}::rust_module/{module}"

    def trait_impl_class(self, owner: str, trait: str, arguments: str = "") -> str | None:
        """The class of `impl trait for owner` — its methods, then the trait's defaults — or None when
        the project holds no such impl. `arguments` are the trait's type arguments as a call writes
        them (`Encoder::<&[u8]>`): they pick one of several impls of a generic trait; without them,
        or when no impl is written with them, the class holds every impl of the trait for `owner`."""
        written = trait_impl_key(owner, trait, arguments)
        if arguments and written in self.index.classes:
            return written
        key = trait_impl_key(owner, trait)
        return key if key in self.index.classes else None

    def is_blanket_name(self, name: str) -> bool:
        """Whether a project blanket impl gives every type a method of this name."""
        if self._blanket_names is None:
            self._blanket_names = frozenset(m.name for i in self.impls if self.is_blanket(i) for m in i.methods)
        return name in self._blanket_names

    def scope_entries(self, module: str, name: str) -> list[ScopeEntry] | None:
        """What `name()` called in `module` may mean, in rustc's order; None when it builds a value."""
        found = self.declarations.declaration(module, name)
        if found.kind == "fn" and found.function is not None:
            return [any_arity(found.function.fqn)]
        if found.kind in ("type", "variant"):
            return None
        if found.kind in ("ambiguous", "unparsed"):
            return [Foreign(found.kind)]
        return [EXTERNAL] if found.kind in ("external", "absent") else [Foreign("no_declaration")]


def trait_impl_key(owner: str, trait: str, arguments: str = "") -> str:
    return f"{owner}#impl:{trait}{arguments}"


def type_arguments(node: Node | None) -> str:
    """A written path's own type arguments, without whitespace — `<&[u8]>` of `Encoder<&[u8]>` or of
    `Encoder::<&[u8]>`; "" for a path that writes none."""
    if node is None or node.type != "generic_type":
        return ""
    arguments = node.child_by_field_name("type_arguments")
    return "".join(node_text(arguments).split()) if arguments is not None else ""


class _IndexBuilder:
    """Turns a project's types, traits, impls and modules into the core's classes."""

    def __init__(self, names: RustNames) -> None:
        self._names = names
        self._inherent: dict[str, dict[str, list[MethodInfo]]] = {}
        self._from_impls: dict[str, dict[str, list[MethodInfo]]] = {}
        self._by_trait: dict[tuple[str, str, str], dict[str, list[MethodInfo]]] = {}
        """(type, trait, written trait arguments or "" for every impl of the trait) -> its methods."""
        self._implemented: dict[str, set[str]] = {}
        self._blanket: set[str] = set()

    def build(self) -> CallIndex:
        for impl in self._names.impls:
            self._attach(impl)
        classes = self._names.types.classes
        for rs_type in self._names.declarations.types.values():
            classes.update(self._type_classes(rs_type))
        classes.update(self._module_classes())
        for (owner, trait, arguments), methods in self._by_trait.items():
            key = trait_impl_key(owner, trait, arguments)
            classes[key] = ClassInfo(fqn=key, methods=_tuples(methods), interfaces=(trait,), has_unknown_base=True)
        return CallIndex(classes=classes, scopes=self._names.scopes)

    def _attach(self, impl: RsImpl) -> None:
        if self._names.is_blanket(impl):
            self._blanket.update(m.name for m in impl.methods)
            return
        owner = self._names.owner_of(impl)
        if owner.kind != "class":
            return
        trait = self._names.trait_of(impl) if impl.trait is not None else None
        table = self._inherent if trait is None else self._from_impls
        for method in impl.methods:
            table.setdefault(owner.fqn, {}).setdefault(method.name, []).append(any_arity(method.fqn))
        if trait is not None and trait.kind == "class":
            self._implemented.setdefault(owner.fqn, set()).add(trait.fqn)
            for arguments in {"", type_arguments(impl.trait)}:
                by_trait = self._by_trait.setdefault((owner.fqn, trait.fqn, arguments), {})
                for method in impl.methods:
                    by_trait.setdefault(method.name, []).append(any_arity(method.fqn))

    def _type_classes(self, rs_type: RsType) -> dict[str, ClassInfo]:
        fqn = self._names.class_fqn(rs_type)
        if rs_type.kind == "trait":
            declared = {m.name: (any_arity(m.fqn),) for m in rs_type.methods}
            supertraits = tuple(self._names.supertraits(rs_type))
            return {fqn: ClassInfo(fqn=fqn, methods=declared, interfaces=supertraits, has_unknown_base=True)}
        from_impls = self._from_impls.get(fqn, {})
        conflicts = frozenset(n for n, found in from_impls.items() if len(found) > 1) | frozenset(self._blanket)
        impls_fqn = f"{fqn}#impls"
        # The standard library's blanket impls (`clone`, `to_string`, `into`) may give any type any
        # other name: the impls level says so, and every lookup of the type passes through it.
        return {
            fqn: ClassInfo(fqn=fqn, methods=_tuples(self._inherent.get(fqn, {})), superclasses=(impls_fqn,)),
            impls_fqn: ClassInfo(fqn=impls_fqn, methods=_tuples(from_impls), conflicts=conflicts,
                                 interfaces=tuple(sorted(self._implemented.get(fqn, ()))), has_unknown_base=True),
        }

    def _module_classes(self) -> dict[str, ClassInfo]:
        classes: dict[str, ClassInfo] = {}
        for module, functions in self._names.declarations.functions.items():
            fqn = self._names.module_class(module)
            classes[fqn] = ClassInfo(fqn=fqn, methods={n: (any_arity(f.fqn),) for n, f in functions.items()})
        return classes


def _tuples(table: dict[str, list[MethodInfo]]) -> dict[str, tuple[MethodInfo, ...]]:
    return {name: tuple(found) for name, found in table.items()}
