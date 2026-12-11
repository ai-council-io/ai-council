"""How a node is told from others of its name: the hash suffix every layer writes (node identity, 2026-10-01).

## What it does not do

It does not decide what a node's subject IS — the layer does: an overload's normalised parameter types,
a PHP global declaration's file path, a pattern's participants, an aggregate's root class. Nor does it
decide whether the suffix is always there. That depends on what the writer sees, and only the writer
knows: a name may carry the suffix only when shared (`distinct_names`) where the writer reads every
holder of the name on every run — a class body, every domain class of the project. Where a run may
read only part of them (a file analysed alone by the edit hook, L5 on an incremental scope), a "shared"
decided there differs from the full run's, and the node would be replaced on every edit: such a name
always carries `entity_suffix`.

## What it does

`entity_suffix(subject)` is `@` and the first `ENTITY_SUFFIX_LENGTH` hex digits of sha256(subject): the
one form readers in every service strip to show a name (`ai_council_shared.fqn.without_entity_suffix`).
The hash is text-free on purpose: knowledge binds to entities by fqn SUBSTRING, and a path or a type
name in the fqn would bind a note about one module to everything that mentions it (ADR-163).
"""

from __future__ import annotations

import hashlib
from collections import defaultdict
from collections.abc import Sequence

from ai_council_shared.fqn import ENTITY_SUFFIX_LENGTH


def entity_suffix(subject: str) -> str:
    """`@` and the first hex digits of the hash of what a node is about."""
    return f"@{hashlib.sha256(subject.encode()).hexdigest()[:ENTITY_SUFFIX_LENGTH]}"


def distinct_names(named: Sequence[tuple[str, str]]) -> list[str]:
    """The name each (name, subject) is known by, in order: `name` while every row of that name has one
    subject, `name@hash(subject)` for each row of a name that more than one subject shares."""
    subjects: dict[str, set[str]] = defaultdict(set)
    for name, subject in named:
        subjects[name].add(subject)
    return [f"{name}{entity_suffix(subject) if len(subjects[name]) > 1 else ''}" for name, subject in named]


#: Characters of participants' names a derived node's fqn may spell out. The names are for a person;
#: the identity is the suffix over the FULL subject. Neo4j refuses an fqn index key of a few kilobytes
#: (`Property value is too large to index`), and a pattern of hundreds of participants reached it on
#: 2026-11-27 — L5 of that project was not written at all.
NAMES_BUDGET = 240


def readable_names(names: Sequence[str], budget: int = NAMES_BUDGET) -> str:
    """The sorted names dash-joined while they fit in `budget` characters, then `+N` for the N left out.

    A list that fits is returned as it always was, so the fqn of every node that never reached the budget
    stays the same. The first name is kept even when it alone is longer than the budget.
    """
    ordered = sorted(names)
    shown: list[str] = []
    used = 0
    for name in ordered:
        cost = len(name) + (1 if shown else 0)
        if shown and used + cost > budget:
            break
        shown.append(name)
        used += cost
    left_out = len(ordered) - len(shown)
    return "-".join(shown) + (f"+{left_out}" if left_out else "")


def without_project(fqn: str) -> str:
    """An fqn without its `{project_id}::` prefix: the node's own fqn carries the project already, and a
    subject hashed with it would give one entity a different suffix in every project."""
    return fqn.split("::", 1)[-1]
