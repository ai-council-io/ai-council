"""The refusal a write by an existing entry earns when its writer's line cannot see that entry (BR-1.2).

Which entries a line sees is `visibility.unseen_by_writer` — the read rule, not a second one.
This module only words the refusal: the servicer raises it as FAILED_PRECONDITION before any
audit row (`rpc_replies._refuse`), and the sentence says where the entry lives and the ways to
reach it, because the writer is the one who fixes it — on either road that writes: an agent's
line is its working tree, a person's is the branch picked on the Knowledge page (BR-1.4).

A write that finds its entry by title is not refused: `create_knowledge(upsert_by_title=SeenFrom(line))`
searches only what the line sees (`visibility.writer_scope`), and a same-titled entry outside it
leaves untouched while a new one is written on the writer's branch (BR-1.3).

What it does not do: decide whether the rule is on (`graph_service.writer_line`).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from graph_service.domain import visibility
from graph_service.domain.branches import BranchReader, BranchStore
from graph_service.domain.fqn import qualify_fqn

#: How many branches the sentence names before it counts the rest.
_NAMED_BRANCHES = 5


@dataclass(frozen=True)
class SeenFrom:
    """An upsert by title that looks only among the entries a reader on ``line`` sees (BR-1.3).

    ``create_knowledge(upsert_by_title=True)`` searches the whole project — the shape every write
    had before the rule, and still the one while the rule is switched off.
    """

    line: visibility.WriterLine


def unseen_report(unseen: tuple[visibility.UnseenEntry, ...]) -> dict[str, Any]:
    """The answer's word on same-titled entries a store by title left alone, because its line does not see them.

    Said for the reason AF-147's `upsert_refused` is: the writer asked for an update, and has to
    learn that a new entry was written on its own branch instead.
    """
    return {
        "reason": "an entry with this title lives on a branch the writer's line does not see",
        "entries": [{"fqn": e.fqn, "branches": list(e.branches)} for e in unseen],
    }


async def refusal_for_unseen(
    store: BranchStore, project_id: str, fqns: list[str], line: visibility.WriterLine,
) -> dict[str, Any] | None:
    """A refusal naming the first addressed entry the writer's line does not see, or None."""
    addressed = [qualify_fqn(project_id, f) for f in fqns if f]
    unseen = await visibility.unseen_by_writer(store, project_id=project_id, line=line, fqns=addressed)
    if not unseen:
        return None
    entry = unseen[0]
    writer = await _writer_named(store, project_id, line)
    return {
        "error": (
            f"Knowledge entry {entry.fqn} lives on {_branches_named(entry.branches)}, which {writer} "
            "does not see: a write by an existing entry is made only from a line that reads it "
            "(ADR-061). Write from one of those branches — an agent from a working tree on it, a "
            "person by picking it in the Knowledge page's branch picker — or move the entry onto "
            "your branch with update_knowledge(move_to_current_branch=True) from your tree."
        ),
        "fqn": entry.fqn,
        "unseen": [e.fqn for e in unseen],
        "precondition": True,
    }


async def _writer_named(store: BranchReader, project_id: str, line: visibility.WriterLine) -> str:
    """The writer as the sentence names it — including that an unknown branch was read as the default."""
    if not line.branch:
        return "a writer with no branch (read as the default branch)"
    if await visibility.visible_branches(store, project_id=project_id, repo_id=line.repo_id, branch=line.branch):
        return f"a writer on branch {line.branch!r}"
    return (
        f"a writer on branch {line.branch!r} — a branch the branch graph does not know, read as the "
        "default branch until it is pushed or written on —"
    )


def _branches_named(branches: tuple[str, ...]) -> str:
    if not branches:
        return "no branch"
    named = ", ".join(repr(b) for b in branches[:_NAMED_BRANCHES])
    rest = len(branches) - _NAMED_BRANCHES
    shown = f"{named} and {rest} more" if rest > 0 else named
    return f"branch {shown}" if len(branches) == 1 else f"branches {shown}"
