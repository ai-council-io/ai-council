"""The line a knowledge read or write is made FROM — where the caller's tree stands, as the gateway carries it.

A write by an existing entry (update, store by title, delete, restore, merge, supersede) sends it, so
graph-service can judge the write by the rule a read is judged by (ADR-061 §13, BR-1.1). The gateway
client takes it as a required argument there: a road that forgot it would write from "nowhere", which
reads exactly like a writer on the default branch. A read sends the same value (`ReaderLine`).

What it is not: where the entry lives. That is the entry's anchors (`AnchorResolution.anchors`,
`move_to_current_branch`). And it is never a name a caller typed — `branch_anchors` measures it
from the working tree, as every read does (AF-345).
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ReaderLine:
    """The branch the caller's working tree is on, the repository when named, the task stand, and the base.

    ``branch`` is empty when nothing was measured — no tree reported, two trees disagree, or the
    caller has no tree at all (an in-stack job). That is sent as it is, never filled in with a
    default branch: graph-service then reads the caller as a reader without a line.
    ``task_id`` is the stand this server serves (`client.current_task_id`): a stand's own
    uncommitted entries are on its line and nobody else's (ADR-061 §4).
    ``base`` is ``git merge-base HEAD <default branch>`` the hook measured in the same reading as
    ``branch`` (ADR-233); graph-service cuts the default line at it. Empty with no branch.
    """

    branch: str = ""
    repo_id: str = ""
    task_id: str = ""
    base: str = ""

    def params(self) -> dict[str, str]:
        """The query parameters a read of this line takes; empty when there is nothing to say."""
        pairs = (("branch", self.branch), ("repo_id", self.repo_id), ("task_id", self.task_id), ("base", self.base))
        return {k: v for k, v in pairs if v}


@dataclass(frozen=True)
class WriterLine(ReaderLine):
    """The line a write by an existing entry is made from — the same coordinates a reader states."""


#: A reader that says nothing about where it stands: the base layer, as every read without a line has been.
NO_LINE = ReaderLine()
