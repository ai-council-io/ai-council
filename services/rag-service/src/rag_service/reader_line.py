"""Where the reader of a brief or a rule check stands: its branch, the repository when named, and its base.

The three travel together from the request to every graph read the brief and the check make (ADR-061 §13,
ADR-233): ``base`` is ``git merge-base HEAD <default branch>`` measured in the reader's tree beside
``branch``, and graph-service cuts the default line at it. rag-service decides nothing by them.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from ai_council_shared.knowledge_visibility import ReaderLine as AskerLine


class _StatesALine(Protocol):
    branch: str
    repo_id: str
    base: str


@dataclass(frozen=True)
class ReaderLine:
    """The reader's coordinates as one value; empty fields mean nothing was measured."""

    branch: str = ""
    repo_id: str = ""
    base: str = ""

    @classmethod
    def of(cls, request: _StatesALine) -> ReaderLine:
        """The line a request states, as it states it."""
        return cls(branch=request.branch, repo_id=request.repo_id, base=request.base)


#: A reader that says nothing about where it stands: the base layer, as every read without a line has been.
NO_LINE = ReaderLine()


class _StatesAnAskersLine(_StatesALine, Protocol):
    task_id: str


def asker_line(request: _StatesAnAskersLine) -> AskerLine:
    """Where the asker of a vector question stands, as its request states it (BR-4.5b): the vector path's line also
    names the task stand, whose own uncommitted entries are on its line. All empty — no line stated."""
    return AskerLine(branch=request.branch, repo_id=request.repo_id, task_id=request.task_id, base=request.base)
