"""Which knowledge entries a reader may see — asked of graph-service, which alone decides it.

What this does NOT do: decide anything. The rule — not deleted, not archived, not provisional, a
draft only to its owner — is graph-service's `delivery_visibility_filter`; this module only asks it,
through `GetKnowledgeBatch(fqns_only=True)`. The reader's LINE (:class:`ReaderLine`) travels with the question and
graph-service answers on it (BR-4.5b), by the listing's rule: a reader that sends no line gets the default branch's
view, as the Knowledge page with no branch picked does (BR-4.5b-3).

Which TEXT. An entry has its own text (the head) and may have revisions written on other lines
(ADR-233), each with a point of its own that carries the revision's address in `REVISION_FIELD`
(BR-D7). The answer names, per entry, the text this reader gets — `""` for the head — and `admitted`
passes a point only when it is that text: a point built from another line's revision never reaches
a reader who does not get that revision, by its body, its title or its rank.

Why it exists (ADR-126). Qdrant holds a point for every knowledge entry — another user's draft, a
deleted entry, an unreviewed machine draft — and filters by nothing but `project_id`. Every reader
that searched it handed the hits straight on. Measured 2026-09-22: `ask_question` returned another
user's private draft with its body, and `find_similar_implementations` printed a draft's title and
first 200 characters. A reader of that index asks this module before it hands anything on;
`tests/unit/test_contracts/test_every_knowledge_vector_read_asks_who_may_see.py` finds the readers
from the code and fails on one that does not.

It fails by RAISING. A reader that could not ask must drop its knowledge rows and say so — never
pass them on unchecked, which would reopen the leak exactly when graph-service is down.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Protocol

from ai_council_proto.ai_council.graph.v1 import GetKnowledgeBatchRequest

#: The layer every knowledge entry's FQN carries: `<project>::knowledge/<type>/<id>`.
KNOWLEDGE_FQN_LAYER = "knowledge/"

#: The payload key of a knowledge point built from a revision: the revision's address, `<fqn>@<n>`. A point
#: without it was built from the entry's own text. The point's `fqn` is the entry's in both cases.
REVISION_FIELD = "revision"


@dataclass(frozen=True)
class ReaderLine:
    """Where the reader of a search stands (ADR-061 §13, ADR-233): its branch, the repository when named, the task
    stand, and ``base`` — ``git merge-base HEAD <default branch>`` measured in its tree. Empty fields: nothing was
    measured. Sent as it is; graph-service decides by it."""

    branch: str = ""
    repo_id: str = ""
    task_id: str = ""
    base: str = ""


#: A reader that states nothing about where it stands.
NO_LINE = ReaderLine()


class _JsonPayload(Protocol):
    json_payload: str


class KnowledgeBatchReader(Protocol):
    """The one graph-service call this module makes — a graph stub satisfies it."""

    async def get_knowledge_batch(self, request: GetKnowledgeBatchRequest, /) -> _JsonPayload: ...


def is_knowledge_fqn(fqn: str) -> bool:
    """True for a knowledge entry's FQN, in its canonical or its short form."""
    tail = fqn.split("::", 1)[1] if "::" in fqn else fqn
    return tail.startswith(KNOWLEDGE_FQN_LAYER)


def canonical_knowledge_fqn(project_id: str, fqn: str) -> str:
    """`<project>::knowledge/…` — the form graph-service stores and answers with."""
    return fqn if "::" in fqn else f"{project_id}::{fqn}"


async def visible_knowledge_fqns(
    graph: KnowledgeBatchReader,
    project_id: str,
    fqns: Iterable[str],
    *,
    caller_user_id: str = "",
    line: ReaderLine,
) -> Mapping[str, str]:
    """The CANONICAL fqns, among ``fqns``, that this reader may see, each with the address of the text it gets —
    ``""`` for the entry's own text, a revision's address otherwise. Raises when it cannot ask.

    ``line`` is where the reader stands; :data:`NO_LINE` is answered on the default branch, and ``BRANCH_ALL`` as
    ``branch`` asks for every branch. Required, so a reader of the index cannot forget it.

    ``caller_user_id`` empty means "nobody's drafts": the delivery rule then admits published
    entries only. A reader that does not know who is asking passes it empty, and a draft never
    surfaces through it — not even to its owner, who reads drafts through `list_knowledge`.

    An answer that names no text — graph-service from before revisions — reads as the head's: a revision's point
    is then admitted to nobody, which errs toward hiding.
    """
    # Only knowledge FQNs are asked about: a code row passes `admitted` untouched, and asking
    # about it would make graph-service's availability a condition of showing code.
    wanted = sorted({
        canonical_knowledge_fqn(project_id, f) for f in fqns if f and is_knowledge_fqn(f)
    })
    if not wanted:
        return MappingProxyType({})
    resp = await graph.get_knowledge_batch(GetKnowledgeBatchRequest(
        project_id=project_id, fqns=wanted, caller_user_id=caller_user_id, fqns_only=True,
        branch=line.branch, repo_id=line.repo_id, task_id=line.task_id, base=line.base,
    ))
    payload = json.loads(resp.json_payload or "{}")
    entries = payload.get("entries", []) if isinstance(payload, dict) else payload
    return MappingProxyType({
        canonical_knowledge_fqn(project_id, str(entry["fqn"])): str(entry.get("revision") or "")
        for entry in entries or []
        if isinstance(entry, dict) and entry.get("fqn")
    })


def point_revision(metadata: Mapping[str, str]) -> str:
    """The revision a knowledge point was built from, by its payload — ``""`` for the entry's own text."""
    return str(metadata.get(REVISION_FIELD) or "")


def admitted(project_id: str, fqn: str, visible: Mapping[str, str], *, revision: str) -> bool:
    """Whether a search row may be handed on: not knowledge at all, or the text of a knowledge entry this reader
    gets — the entry visible to it, and ``revision`` (the row's point, :func:`point_revision`) the text it gets."""
    if not is_knowledge_fqn(fqn):
        return True
    chosen = visible.get(canonical_knowledge_fqn(project_id, fqn))
    return chosen is not None and chosen == revision
