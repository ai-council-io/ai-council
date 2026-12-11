"""Which function a C call names (ADR-158): its translation unit's own definition, else the one
external definition the project links — or no edge.

## What it does not do

It runs no preprocessor. A name the project defines as a macro anywhere is replaced before the
compiler sees a call, so a call of it has no edge (`macro`, or `ambiguous` beside a function of the
same name), and a call written inside a macro's body is not seen at all. Conditional compilation is
evaluated only for `#if 0` / `#if 1`: every other branch counts, so a call under `#ifdef _WIN32` is an
edge in every build, and a definition compiled only in some configurations (a compat shim under
`#ifndef HAVE_STRLCPY`) is a definition like any other.

Includes are found the way a build without `-I` flags finds them (`_translation_units`): beside the
including file, from the project root, then by path suffix among this pass's files — an include
several files answer brings in all of them, `<name.h>` without a directory is never project code, and
a computed include (`#include SOME_MACRO`) is not followed.

A call through a pointer — a parameter, a local, a file-scope variable, `s->cb()`, `(*f)()` — has no
edge (`unknown_receiver`): its target is a value. `(f)(x)`, which calls `f` while suppressing a macro
of that name, is counted the same way. Arity decides nothing: a translation unit has one function
per name.

A definition in a file this pass does not analyse — a header the C++ pass owns in a project with C++
sources — has no node here, so a call reaching it has no edge (`library`). One file analysed alone
(the edit hook) reads its translation unit from disk but no other file's definitions: a call into
another file has no edge until the next full analysis.

## What it does

The translation unit of a file is the file and every project file it includes, transitively. A call
`f(...)` names:

1. nothing, if `f` is a parameter or a local of the caller, or a file-scope variable of the unit the
   unit does not also define as a function;
2. the unit's own definition of `f` — `static` or not — when there is exactly one;
3. otherwise, when a file of the unit declares `f`, the one external (non-`static`) definition of `f`
   among the project's other files; several (two programs, a test double) name none;
4. otherwise nothing (`library`): the unit declares `f` through a system header or not at all, and
   the linker binds it outside the project whatever the project defines under that name.

A weak definition (`__attribute__((weak))`, `#pragma weak`) yields to a strong one elsewhere, so it
answers only when nothing else in the project defines the name.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from ._calls import (
    ANY_NAME,
    EXTERNAL,
    MACRO,
    CallIndex,
    CallResolution,
    CallSite,
    MethodInfo,
    Receiver,
    ScopeEntry,
    resolve_calls,
)
from ._cfamily import _RECURSE_TYPES, _find_func_declarator, _function_name, _has_storage, parse_cfamily
from ._translation_units import TranslationUnits
from ._treesitter_base import node_text

if TYPE_CHECKING:
    from collections.abc import Collection, Iterator, Sequence
    from pathlib import Path

    from tree_sitter import Node

_WEAK = frozenset({"weak", "__weak__"})


@dataclass(frozen=True, slots=True)
class _Definition:
    path: str
    name: str
    static: bool
    weak: bool


@dataclass(frozen=True, slots=True)
class _Site:
    caller: str
    """Name of the calling function, defined in this file."""
    name: str | None
    """The called name; None when the callee is not a function's name (a pointer, a member)."""
    arity: int
    line: int


class CFileFacts:
    """What one file tells call resolution, read from its syntax tree before any file is resolved."""

    def __init__(self, path: str, root: Node) -> None:
        self.path = path
        self.includes: list[tuple[str, bool]] = []
        """Each `#include` as written, and whether it uses angle brackets."""
        self.definitions: dict[str, list[_Definition]] = {}
        self.declared: set[str] = set()
        """Names a declaration or a definition of this file makes callable."""
        self.variables: set[str] = set()
        """File-scope objects: a call of one goes through a pointer."""
        self.macros: set[str] = set()
        self.sites: list[_Site] = []
        weak = self._read_directives(root)
        for statement in _file_scope(root):
            if statement.type == "function_definition":
                self._read_definition(statement, weak)
            elif statement.type == "declaration":
                for declarator in statement.children_by_field_name("declarator"):
                    named = _declared(declarator)
                    if named is not None and not named[1]:
                        self.variables.add(named[0])

    def _read_directives(self, root: Node) -> set[str]:
        """Includes, macros and prototypes anywhere in the file; returns the names `#pragma weak` marks."""
        weak: set[str] = set()
        for node in _live(root):
            if node.type == "preproc_include":
                self._read_include(node)
            elif node.type in ("preproc_def", "preproc_function_def"):
                name = node.child_by_field_name("name")
                if name is not None:
                    self.macros.add(node_text(name))
            elif node.type == "preproc_call":
                directive = node.child_by_field_name("directive")
                argument = node.child_by_field_name("argument")
                words = node_text(argument).split() if argument is not None else []
                if directive is not None and node_text(directive).strip() == "#pragma" and words[:1] == ["weak"]:
                    weak.update(word.split("=")[0] for word in words[1:2])
            elif node.type == "declaration":
                for declarator in node.children_by_field_name("declarator"):
                    named = _declared(declarator)
                    if named is not None and named[1]:
                        self.declared.add(named[0])
        return weak

    def _read_include(self, node: Node) -> None:
        target = node.child_by_field_name("path")
        if target is None:
            return
        if target.type == "string_literal":
            self.includes.append((node_text(target).strip().strip('"'), False))
        elif target.type == "system_lib_string":
            self.includes.append((node_text(target).strip().strip("<>"), True))

    def _read_definition(self, fn: Node, weak: set[str]) -> None:
        name = _function_name(fn)
        if not name:
            return
        self.declared.add(name)
        self.definitions.setdefault(name, []).append(_Definition(
            path=self.path, name=name, static=_has_storage(fn, "static"), weak=name in weak or _is_weak(fn),
        ))
        body = fn.child_by_field_name("body")
        if body is None:
            return
        local = _parameters(fn)
        calls: list[Node] = []
        for node in _live(body, stop="function_definition"):
            if node.type == "declaration":
                for declarator in node.children_by_field_name("declarator"):
                    named = _declared(declarator)
                    if named is not None and not named[1]:
                        local.add(named[0])
            elif node.type == "call_expression":
                calls.append(node)
        for call in calls:
            callee = call.child_by_field_name("function")
            arguments = call.child_by_field_name("arguments")
            called = node_text(callee) if callee is not None and callee.type == "identifier" else None
            self.sites.append(_Site(
                caller=name,
                name=None if called in local else called,
                arity=sum(1 for a in arguments.named_children if a.type != "comment") if arguments else 0,
                line=call.start_point[0] + 1,
            ))


class CNames:
    """Call resolution across the C files of one pass."""

    def __init__(
        self, project_id: str, project_path: Path, files: Sequence[CFileFacts], functions: set[str],
        project_files: Collection[str] = (),
    ) -> None:
        """`project_files`: every C file of the project (L1 `file_fqns`) — where an include is found."""
        self._pid = project_id
        self._root = project_path
        self._files = {facts.path: facts for facts in files}
        self._functions = functions
        """Function FQNs this pass writes: an edge may point at nothing else."""
        self._others: dict[str, CFileFacts | None] = {}
        """Included files this pass does not analyse, read from disk."""
        self._units = TranslationUnits(
            project_path, self._files, lambda path: facts.includes if (facts := self._facts(path)) else None,
            project_files,
        )

    def resolve_calls(self) -> CallResolution:
        units = {path: self._units.unit(path) for path in self._files}
        readable = [*self._files.values(), *(facts for facts in self._others.values() if facts is not None)]
        external: dict[str, list[_Definition]] = {}
        macros: set[str] = set()
        for facts in readable:
            macros |= facts.macros
            for name, definitions in facts.definitions.items():
                external.setdefault(name, []).extend(d for d in definitions if not d.static)

        sites: list[CallSite] = []
        scopes: dict[str, dict[str, list[ScopeEntry]]] = {}
        for path, facts in self._files.items():
            unit = [unit_facts for p in units[path] if (unit_facts := self._facts(p)) is not None]
            scope: dict[str, list[ScopeEntry]] = {ANY_NAME: [EXTERNAL]}
            scopes[path] = scope
            read: set[str] = set()
            pointers: set[str] = set()
            for site in facts.sites:
                caller = self._fqn(path, site.caller)
                if caller not in self._functions:
                    continue
                name = site.name
                if name is not None and name not in read:
                    read.add(name)
                    entries = self._entries(name, unit, external, macros)
                    if entries is None:
                        pointers.add(name)
                    elif entries:
                        scope[name] = entries
                if name is None or name in pointers:
                    sites.append(CallSite(caller=caller, name=name or "", arity=site.arity, line=site.line,
                                          receiver=Receiver.TYPED))
                else:
                    sites.append(CallSite(caller=caller, name=name, arity=site.arity, line=site.line,
                                          receiver=Receiver.IMPLICIT, scope=path))
        return resolve_calls(sites, CallIndex(classes={}, scopes=scopes))

    def _entries(
        self, name: str, unit: list[CFileFacts], external: dict[str, list[_Definition]], macros: set[str],
    ) -> list[ScopeEntry] | None:
        """What answers `name` in a unit — None when it names a file-scope variable (a pointer)."""
        own = [d for facts in unit for d in facts.definitions.get(name, ())]
        in_unit = {facts.path for facts in unit}
        if not own and any(name in facts.variables for facts in unit):
            return None
        candidates = own
        if any(d.weak for d in own):
            candidates = own + [d for d in external.get(name, ()) if d.path not in in_unit]
        elif not own and any(name in facts.declared for facts in unit):
            candidates = [d for d in external.get(name, ()) if d.path not in in_unit]
        entries: list[ScopeEntry] = []
        for definition in candidates:
            fqn = self._fqn(definition.path, name)
            local = definition.path in self._files and fqn in self._functions
            entries.append(MethodInfo(fqn=fqn, variadic_min=0) if local else EXTERNAL)
        if name in macros:
            entries.append(MACRO)
        return entries

    def _fqn(self, path: str, name: str) -> str:
        return f"{self._pid}::c_function/{path}.{name}"

    def _facts(self, path: str) -> CFileFacts | None:
        if path in self._files:
            return self._files[path]
        if path not in self._others:
            try:
                source = (self._root / path).read_bytes()
            except OSError:
                self._others[path] = None
            else:
                self._others[path] = CFileFacts(path, parse_cfamily(source, "c"))
        return self._others[path]


def _live_children(node: Node) -> list[Node]:
    """A node's children the compiler reads: `#if 0` drops its branch, `#if 1` its `#else`."""
    if node.type in ("preproc_if", "preproc_elif"):
        condition = node.child_by_field_name("condition")
        alternative = node.child_by_field_name("alternative")
        value = node_text(condition).strip() if condition is not None else ""
        if value == "0":
            return [alternative] if alternative is not None else []
        if value == "1":
            return [child for child in node.children if child != alternative]
    return node.children


def _live(node: Node, *, stop: str | None = None) -> Iterator[Node]:
    """Every node below `node` the compiler reads, not descending into a `stop` node."""
    stack = list(reversed(_live_children(node)))
    while stack:
        current = stack.pop()
        yield current
        if current.type != stop:
            stack.extend(reversed(_live_children(current)))


def _file_scope(node: Node) -> Iterator[Node]:
    """The file-scope statements, through the containers L3 reads definitions from."""
    for child in _live_children(node):
        if child.type in _RECURSE_TYPES:
            yield from _file_scope(child)
        else:
            yield child


def _declared(declarator: Node) -> tuple[str, bool] | None:
    """The name one declarator declares, and whether it declares a function: `f(int)` and `*f(int)`
    do; `(*f)(int)`, `*p` and `a[3]` declare objects."""
    node: Node | None = declarator
    innermost = ""
    while node is not None:
        if node.type == "identifier":
            return node_text(node), innermost == "function_declarator"
        if node.type in ("function_declarator", "pointer_declarator", "array_declarator"):
            innermost = node.type
            node = node.child_by_field_name("declarator")
        elif node.type in ("init_declarator", "attributed_declarator", "parenthesized_declarator"):
            node = node.child_by_field_name("declarator") or next(
                (child for child in node.named_children if child.type != "comment"), None,
            )
        else:
            return None
    return None


def _parameters(fn: Node) -> set[str]:
    declarator = _find_func_declarator(fn)
    parameters = declarator.child_by_field_name("parameters") if declarator is not None else None
    names: set[str] = set()
    for parameter in parameters.named_children if parameters is not None else ():
        inner = parameter.child_by_field_name("declarator") if parameter.type == "parameter_declaration" else None
        named = _declared(inner) if inner is not None else None
        if named is not None:
            names.add(named[0])
    return names


def _is_weak(fn: Node) -> bool:
    """`__attribute__((weak))` on the definition."""
    return any(
        child.type == "attribute_specifier"
        and any(node.type == "identifier" and node_text(node) in _WEAK for node in _live(child))
        for child in fn.children
    )
