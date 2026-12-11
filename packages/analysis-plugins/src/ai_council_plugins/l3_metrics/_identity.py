"""One node per source entity: how a plugin names members that share a name (node identity, 2026-10-01).

## What it does not do

It does not decide what a parameter type IS: each language reads its own parameter types and hands
them over as the text it normalised (no names, annotations, generic arguments or whitespace). Two
overloads whose types read the same after that are one entity here — which is right for a C++
declaration and its definition outside the class, and a collision the identity gate reports for any
language where the compiler would have refused the pair. It reads one scope at a time — a class body,
or one file's top level (Kotlin) — because that is all a file analysed alone by the edit hook can see,
and an identity the hook computed differently from the full analysis would replace the node on every
edit. So overloads of one name split over several files (Kotlin top-level functions of one package)
are not told apart: they keep one fqn, as before, and the graph write reports the repeat. A name
shared across files that names DIFFERENT entities (PHP global declarations) gets a file-scoped
identity of its own; one that names ONE entity to the language (a class two modules ship) is one row,
the first by path (`one_row_per_entity`).

## What it does

A name declared once in its class keeps the fqn it always had, `{class}.{name}`. A name declared with
several different parameter lists — overloads — gives each declaration `{class}.{name}@{hash}`, the hash
of its normalised parameter types. Declarations with the same parameter types are one entity and keep
the plain name: a C++ declaration and its definition, or two `#if` branches defining one function. The
hash is text-free on purpose: knowledge binds to entities by fqn SUBSTRING, and parameter type names in
the fqn would bind a note about class `GroupModel` to every method taking one (the lesson of ADR-163).
Measured 2026-10-01 before this existed: keycloak 3 006 overload sets, 7 125 methods, every set one node
with the last overload's lines, signature and metrics.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence

from ai_council_shared.fqn import without_entity_suffix

from ai_council_plugins.context import NodeData
from ai_council_plugins.node_identity import distinct_names, entity_suffix


def _signature(parameter_types: Sequence[str]) -> str:
    return "\x1f".join(parameter_types)


def overload_suffix(parameter_types: Sequence[str]) -> str:
    """`@` and the first hex digits of the hash of an overload's normalised parameter types."""
    return entity_suffix(_signature(parameter_types))


def file_suffix(path: str) -> str:
    """`@` and the first hex digits of the hash of a file's path: the name of a declaration that shares
    its name with ones a file analysed alone cannot see — PHP's global namespace, where every module of
    a legacy application declares its own `Popup_Picker` — is that of the file it is in."""
    return entity_suffix(path)


def overload_names(members: Sequence[tuple[str, Sequence[str]]]) -> list[str]:
    """The name each member of one scope is known by, in order: `name`, or `name@hash` for a name the
    scope declares with more than one parameter list. `members` are (name, normalised parameter types)."""
    return distinct_names([(name, _signature(types)) for name, types in members])


def member_fqns(prefix: str, members: Sequence[tuple[str, Sequence[str]]]) -> list[str]:
    """The fqn of each member of one class, in order: `prefix.name`, or `prefix.name@hash` for a name
    the class declares more than once (`overload_names`)."""
    return [f"{prefix}.{name}" for name in overload_names(members)]


def one_row_per_entity(nodes: Iterable[NodeData]) -> list[NodeData]:
    """The first row of each (label, fqn), in the order given: the order of files by path.

    Two files the language names alike declare ONE entity to its name rules — two Maven modules
    shipping one `org.keycloak.utils.ServicesUtils`, two programs of one C++ tree each defining
    `leveldb::RandomGenerator`, a PHP template copied into one namespace — and the graph keeps one node
    per fqn, the last row it was sent winning. Measured 2026-10-06: keycloak wrote 49 functions and 6
    classes twice a run, leveldb 10 classes. Each declaring file still DEFINES the node: its edges are
    kept, so where the entity is declared is answered with every file.

    What it does not do: merge the declarations. Lines, metrics and members are the first file's, and a
    member only the second file declares is a node of its own. The edit hook, which analyses one file,
    writes that file's row, so between full analyses the node carries the copy the hook last read.
    """
    rows: dict[tuple[str, str], NodeData] = {}
    for node in nodes:
        rows.setdefault((node.label, node.fqn), node)
    return list(rows.values())


def overload_base(fqn: str) -> str:
    """The fqn without its overload suffix: what all overloads of one name in one place share. The
    suffix's form is the shared one readers in other services strip too (`ai_council_shared.fqn`)."""
    return without_entity_suffix(fqn)
