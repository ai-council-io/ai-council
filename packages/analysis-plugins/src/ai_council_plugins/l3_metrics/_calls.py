"""Call edges that name exactly one target, or each overload a call could mean (ADR-158).

## What it does not do

It infers no types, of receivers or of arguments. A receiver whose type is not written in the
source — a `var` without `new`, an untyped lambda parameter, a value a library returned, a method's
generic return type — leaves the call without an edge, and so does every call two CLASSES could
answer. Among the overloads of ONE class it chooses by arity alone: when several overloads take the
call's arity, the call is drawn to each of them, every such edge marked `candidates: k` and
`provenance: INFERRED` — a reader keeps "who calls this" and is told it is one of k (owner's
decision, 2026-10-01: keycloak had up to 18 433 of 224 474 calls in that position). Library code has no
nodes, so a call into it has no edge either. An absent CALLS edge is therefore NOT evidence that no
call exists: each caller's `call_sites` / `calls_resolved` and the layer's `calls` metadata say how
much was left out, and why (`ambiguous`, `no_declaration`, `library`, `unknown_receiver`, for C and C++
`macro`: a name the preprocessor replaces is expanded, not called, and for C++ `unparsed`: the caller
stands where its file's braces could not be read, so its own scope is not known).

It also does not follow dynamic dispatch. `this.post()` in class C is an edge to C's `post` (or the
nearest supertype declaring it) — the target the source names — not to every override a subclass
might run.

## What it does

A language plugin reports its classes (methods by name with their arities, superclasses,
interfaces, the enclosing class), what each file's scope imports, and its call sites (who calls,
which name, how many arguments, what the receiver is — with the receiver's class already resolved by
the language's own import rules, or marked foreign when the type is known and is not project code).
The core applies the lookup order shared by the object languages this repository parses:

- the caller's class, then its superclass chain (most-derived declaration wins), then its interfaces;
- for a call with no receiver, the enclosing classes after that, unless the name belongs to the root
  type every class inherits (`toString`), or a supertype the project does not contain could declare it;
- then what the caller's scope makes visible: free functions, and members imported from a class
  (Java `import static C.m`), looked up in that class's hierarchy. A name imported one by one hides
  the wholesale imports (`import static C.*`); a wholesale import of code the project does not
  contain may declare any name, so a project match found the same way is not the one answer.

Overloads of one name are methods of their own, each a node (`{class}.{name}@{hash of its
parameter types}`, `_common.member_fqns`), so a class reports one `MethodInfo` per overload. The
answer is the class that declares the name nearest in the lookup order; among its overloads the
call's arity picks. One overload left: one edge with `confidence: 1.0`, which the writer's central
rule (`ai_council_shared.edge_provenance`) reads as EXTRACTED. Several left: an edge to each, marked
as said above. Two classes answering at one level is still no edge (`ambiguous`), and so are two
free functions of one name from different places in a scope — only declarations of ONE name in ONE
place (an overload set) become candidates.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum

from ai_council_plugins.context import EdgeData
from ai_council_plugins.l3_metrics._identity import overload_base


class Receiver(StrEnum):
    """What stands before the called name."""

    IMPLICIT = "implicit"
    """`m()` — the caller's class chain, the enclosing classes, then the scope."""

    SELF = "this"
    """`this.m()` / `$this->m()` — the caller's own hierarchy only."""

    SUPER = "super"
    """`super.m()` / `parent::m()` — the caller's superclass hierarchy."""

    TYPE = "static"
    """`Type.m()` / `Type::m()` — the named class's hierarchy."""

    TYPED = "typed"
    """`x.m()` where `x` is declared with a project class."""


@dataclass(frozen=True, slots=True)
class MethodInfo:
    """One method name of one class (all its overloads), or one free function."""

    fqn: str
    arities: frozenset[int] = frozenset()
    variadic_min: int | None = None
    """The smallest argument count a variadic overload accepts; None without one."""

    def accepts(self, arity: int) -> bool:
        return arity in self.arities or (self.variadic_min is not None and arity >= self.variadic_min)


@dataclass(frozen=True, slots=True)
class MemberOf:
    """A class whose members a scope imports (Java `import static C.m` / `C.*`): the called name is
    looked up in that class's hierarchy, with the call's arity."""

    cls: str


@dataclass(frozen=True, slots=True)
class Foreign:
    """Something other than a project function that may answer the name looked up: code the project
    does not contain, imported into a scope by name or wholesale (its members are unknown), or a macro.
    Beside a project match it makes the call ambiguous; alone, `reason` is why the call has no edge."""

    reason: str = "library"


EXTERNAL = Foreign()

MACRO = Foreign("macro")
"""A C / C++ macro of the called name: the preprocessor replaces the name before the compiler sees a
call, so whatever the expansion calls is not this call's target."""

ANY_NAME = "*"
"""The key of a scope's wholesale imports: consulted for a name no entry imports one by one."""

ScopeEntry = MethodInfo | MemberOf | Foreign


@dataclass(frozen=True, slots=True)
class ClassInfo:
    fqn: str
    methods: Mapping[str, tuple[MethodInfo, ...]]
    """Each method name the class declares, with one `MethodInfo` per declaration: its overloads."""
    superclasses: tuple[str, ...] = ()
    """Project classes this class extends — one in Java, several in C++."""
    interfaces: tuple[str, ...] = ()
    has_unknown_base: bool = False
    """A declared base is not project code: its members are unknown, so it may declare any name."""
    enclosing: str | None = None
    conflicts: frozenset[str] = frozenset()
    """Names two members of the class's own level answer — PHP: two traits declare one and no
    `insteadof` picks either. The lookup of such a name is ambiguous at the class itself."""
    open_members: bool = False
    """Code the project does not contain adds members at the class's own level — PHP: a trait from a
    library. A name the class does not declare may be one of them, and would win over every
    superclass, so the lookup stops at the class (`library`) instead of reaching them."""
    unknown_superclass: bool = False
    """The class chain continues into code the project does not contain — a library superclass. A
    method it declares comes ahead of every interface, so a name the project's classes do not declare
    is not answered by a project interface either (`library`). A library INTERFACE does not do this:
    its members stand beside the project's interfaces, not ahead of them."""
    alternative_superclasses: bool = False
    """`superclasses` are alternatives, one of which is the parent — PHP's global namespace, where the
    name a class extends may be declared by several files. An inherited name is looked up in each
    parent's chain, and every answer is a candidate."""


@dataclass(frozen=True, slots=True)
class CallSite:
    caller: str
    """FQN of the calling Function node."""
    name: str
    arity: int
    line: int
    receiver: Receiver
    caller_class: str | None = None
    target_class: str | None = None
    """The class a TYPE or TYPED receiver names, already resolved by the plugin; None if it is not
    a project class or could not be resolved."""
    scope: str | None = None
    """Key of what is visible from the caller without a receiver (a file, a module, a namespace)."""
    target_classes: tuple[str, ...] = ()
    """A TYPE or TYPED receiver that is one of several classes of one name — PHP's global namespace,
    where each file may declare its own `Popup_Picker` and which one runs is decided by what was
    included. Each answers, and every edge is a candidate."""
    external: bool = False
    """The receiver's type is known and is not project code (`String s; s.trim()`)."""


@dataclass
class CallIndex:
    classes: Mapping[str, ClassInfo]
    scopes: Mapping[str, Mapping[str, Sequence[ScopeEntry]]] = field(default_factory=dict)
    root_members: frozenset[str] = frozenset()
    """Members of the root type every class inherits (`java.lang.Object`, `kotlin.Any`)."""
    case_insensitive: bool = False
    """Names match regardless of case (PHP): `Translate` and `translate` in two files are one name."""


@dataclass
class CallResolution:
    edges: list[EdgeData]
    unresolved: Counter[str]
    per_caller: dict[str, tuple[int, int]]
    """Caller FQN -> (its call sites, how many of them have an edge)."""
    candidate_sites: int = 0
    """Call sites drawn to several overloads of one name rather than one method."""

    @property
    def sites(self) -> int:
        return sum(total for total, _ in self.per_caller.values())

    @property
    def resolved(self) -> int:
        return sum(done for _, done in self.per_caller.values())

    def metadata(self) -> dict[str, object]:
        """What the layer reports about itself: how many call sites, how many became edges, how many
        of those are drawn to overload candidates rather than to one method."""
        return {
            "sites": self.sites, "resolved": self.resolved, "candidates": self.candidate_sites,
            "unresolved": dict(self.unresolved),
        }


Targets = tuple[str, ...]

_FOUND = "found"
_CANDIDATES = "candidates"
_AMBIGUOUS = "ambiguous"
_ABSENT = "no_declaration"
_UNKNOWN_BASE = "library"
_UNKNOWN_RECEIVER = "unknown_receiver"

EXACT_CONFIDENCE = 1.0
"""Exactly one target by the language's own lookup: the central provenance rule reads EXTRACTED."""


_CANDIDATE_PROVENANCE = "INFERRED"
"""An edge to one of several overloads a call may mean: read from the call's arity, not proven by it."""


def resolve_calls(sites: Sequence[CallSite], index: CallIndex) -> CallResolution:
    """Edges for the call sites the lookup answers — one method, or each overload of one class that
    takes the call's arity — and the rest counted by reason.

    A (caller, target) pair gets one edge. When a caller reaches an overload both as the only answer
    of one call and as a candidate of another, the exact edge stands: whether an edge is exact must
    not depend on the order of the calls in the method.
    """
    edges: list[EdgeData] = []
    at: dict[tuple[str, str], int] = {}
    unresolved: Counter[str] = Counter()
    per_caller: dict[str, list[int]] = {}
    candidate_sites = 0
    for site in sites:
        counts = per_caller.setdefault(site.caller, [0, 0])
        counts[0] += 1
        targets, reason = _resolve(site, index)
        if not targets:
            unresolved[reason] += 1
            continue
        counts[1] += 1
        exact = reason == _FOUND
        candidate_sites += not exact
        for target in targets:
            edge = EdgeData(
                source_fqn=site.caller, target_fqn=target, edge_type="CALLS",
                properties=_edge_properties(site, len(targets), exact=exact),
            )
            held = at.get((site.caller, target))
            if held is None:
                at[(site.caller, target)] = len(edges)
                edges.append(edge)
            elif exact and "candidates" in edges[held].properties:
                edges[held] = edge
    return CallResolution(
        edges=edges, unresolved=unresolved,
        per_caller={caller: (total, done) for caller, (total, done) in per_caller.items()},
        candidate_sites=candidate_sites,
    )


def _edge_properties(site: CallSite, answers: int, *, exact: bool) -> dict[str, object]:
    if exact:
        return {"line": site.line, "resolution": site.receiver.value, "confidence": EXACT_CONFIDENCE}
    return {
        "line": site.line, "resolution": site.receiver.value,
        "candidates": answers, "provenance": _CANDIDATE_PROVENANCE,
    }


def resolve_target(site: CallSite, index: CallIndex) -> str | None:
    """The one method a call names, or None — for a plugin reading what a call returns (`a.b().c()`).
    A call several overloads may mean names none of them; `resolve_targets` lists them."""
    targets, _ = _resolve(site, index)
    return targets[0] if len(targets) == 1 else None


def resolve_targets(site: CallSite, index: CallIndex) -> Targets:
    """Every method a call may mean: the one it names, or the overloads of one class taking its arity."""
    return _resolve(site, index)[0]


def _answer(targets: Sequence[str]) -> tuple[Targets, str]:
    unique = tuple(dict.fromkeys(targets))
    return unique, (_FOUND if len(unique) == 1 else _CANDIDATES)


def _resolve(site: CallSite, index: CallIndex) -> tuple[Targets, str]:
    if site.external:
        return (), _UNKNOWN_BASE
    if site.target_classes:
        return _member_of_any(index, site.target_classes, site.name, site.arity)
    if site.receiver is Receiver.IMPLICIT:
        return _resolve_implicit(site, index)
    if site.receiver is Receiver.SELF:
        return _member(index, site.caller_class, site.name, site.arity)
    if site.receiver is Receiver.SUPER:
        owner = index.classes.get(site.caller_class or "")
        if owner is not None and owner.alternative_superclasses:
            return _member_of_any(index, owner.superclasses, site.name, site.arity, {owner.fqn})
        if owner is None or len(owner.superclasses) != 1:
            return (), _UNKNOWN_BASE if owner is not None and owner.has_unknown_base else _UNKNOWN_RECEIVER
        return _member(index, owner.superclasses[0], site.name, site.arity)
    return _member(index, site.target_class, site.name, site.arity)


def _resolve_implicit(site: CallSite, index: CallIndex) -> tuple[Targets, str]:
    cls = site.caller_class
    while cls is not None:
        targets, status = _member(index, cls, site.name, site.arity)
        if status != _ABSENT:
            return targets, status
        cls = index.classes[cls].enclosing
    return _resolve_in_scope(site, index)


def _resolve_in_scope(site: CallSite, index: CallIndex) -> tuple[Targets, str]:
    """What the caller's scope makes visible: the entries importing the name one by one, else the
    wholesale ones.

    Declarations of the name in ONE place — one fqn before its overload suffix — are one overload set
    and answer together; the name from two places (two classes' static imports, two namespaces'
    functions) is two answers and no edge, and so is a project answer beside code the project does
    not contain."""
    scope = index.scopes.get(site.scope or "", {})
    entries = scope.get(site.name)
    if entries is None:
        entries = scope.get(ANY_NAME, ())
    answers: dict[str, list[str]] = {}
    foreign: str | None = None
    for entry in entries:
        if isinstance(entry, Foreign):
            foreign = foreign or entry.reason
        elif isinstance(entry, MemberOf):
            targets, status = _member(index, entry.cls, site.name, site.arity)
            if status == _AMBIGUOUS:
                return (), _AMBIGUOUS
            if targets:
                answers.setdefault(_place(targets[0], index), []).extend(targets)
            elif status != _ABSENT:
                foreign = foreign or _UNKNOWN_BASE
        elif entry.accepts(site.arity):
            answers.setdefault(_place(entry.fqn, index), []).append(entry.fqn)
    if len(answers) == 1 and foreign is None:
        return _answer(next(iter(answers.values())))
    if answers:
        return (), _AMBIGUOUS
    return (), foreign or _ABSENT


def _place(fqn: str, index: CallIndex) -> str:
    """Where a declaration is: its fqn without the overload suffix, case-folded where names are."""
    place = overload_base(fqn)
    return place.lower() if index.case_insensitive else place


def _member(
    index: CallIndex, cls: str | None, name: str, arity: int, visited: set[str] | None = None,
) -> tuple[Targets, str]:
    """The declarations of `name` accepting `arity` in the class nearest `cls` in the lookup order
    that declares one — one method, or the overloads of that one class. `visited` is shared by every
    chain one lookup walks, so alternative parents that lead back into each other end."""
    if cls is None or cls not in index.classes:
        return (), _UNKNOWN_RECEIVER
    unknown_base = False
    unknown_superclass = False
    visited = set() if visited is None else visited
    level = [cls]
    interfaces: list[str] = []
    while level:
        answering: dict[str, Targets] = {}
        blocked = False
        next_level: list[str] = []
        alternatives: tuple[str, ...] = ()
        for fqn in level:
            if fqn in visited or fqn not in index.classes:
                continue
            visited.add(fqn)
            info = index.classes[fqn]
            unknown_base = unknown_base or info.has_unknown_base
            unknown_superclass = unknown_superclass or info.unknown_superclass
            if name in info.conflicts:
                return (), _AMBIGUOUS
            taking = _taking(info, name, arity)
            if taking:
                answering[fqn] = taking
            elif info.open_members:
                blocked = True
            next_level.extend(info.superclasses)
            interfaces.extend(info.interfaces)
            if info.alternative_superclasses:
                alternatives += info.superclasses
        if answering:
            if len(answering) == 1 and not blocked:
                return _answer(next(iter(answering.values())))
            return (), _AMBIGUOUS
        if blocked:
            return (), _UNKNOWN_BASE
        if alternatives:
            targets, status = _member_of_any(index, alternatives, name, arity, visited)
            if targets:
                return targets, status
        level = next_level
    if unknown_superclass:
        return (), _UNKNOWN_BASE
    targets, status = _interface_member(index, interfaces, name, arity, visited)
    if status != _ABSENT:
        return targets, status
    if unknown_base or name in index.root_members:
        return (), _UNKNOWN_BASE
    return (), _ABSENT


def _member_of_any(
    index: CallIndex, classes: Sequence[str], name: str, arity: int, visited: set[str] | None = None,
) -> tuple[Targets, str]:
    """What a receiver that is one of several classes of one name can mean: every class's answer,
    each a candidate — even one answer, since the receiver may be a class that has none."""
    found: list[str] = []
    reason = _ABSENT
    visited = set() if visited is None else visited
    for cls in classes:
        if cls in visited:
            continue
        targets, status = _member(index, cls, name, arity, visited)
        if status == _AMBIGUOUS:
            return (), _AMBIGUOUS
        found.extend(targets)
        if not targets and reason == _ABSENT:
            reason = status
    return (tuple(dict.fromkeys(found)), _CANDIDATES) if found else ((), reason)


def _taking(info: ClassInfo, name: str, arity: int) -> Targets:
    """The class's own declarations of `name` — its overloads — that accept `arity`."""
    return tuple(method.fqn for method in info.methods.get(name, ()) if method.accepts(arity))


def _interface_member(
    index: CallIndex, level: list[str], name: str, arity: int, visited: set[str],
) -> tuple[Targets, str]:
    while level:
        answering: dict[str, Targets] = {}
        next_level: list[str] = []
        for fqn in level:
            if fqn in visited or fqn not in index.classes:
                continue
            visited.add(fqn)
            info = index.classes[fqn]
            taking = _taking(info, name, arity)
            if taking:
                answering[fqn] = taking
            next_level.extend(info.superclasses)
            next_level.extend(info.interfaces)
        if answering:
            if len(answering) == 1:
                return _answer(next(iter(answering.values())))
            return (), _AMBIGUOUS
        level = next_level
    return (), _ABSENT
