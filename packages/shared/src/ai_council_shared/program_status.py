"""A program's entry and its status, read off its tags — and what that status tells the knowledge reviewer
(ADR-236, decisions 1 and 13).

A program's entry carries `<code>-program`, its kind `<code>-<kind>` with the same code, and exactly one
`status-*` tag; its status is never read from its title. An entry whose status says the work it names is
not done is a plan: what a plan names is not a claim that the code does it now, so the knowledge reviewer
is told so and its answer "no longer holds" is refused (`knowledge_review.read_answer`).

What it does not do: it reads no title and judges no entry's tags — a program's entry with no status tag or
with two is read as having none, and the rule that every program entry carries exactly one is graph-service's
(ADR-236, decision 9). A defect's own `defect-status-*` is another vocabulary (ADR-234) and is not read here.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Final

#: The kinds of a program's entry. A tag that only ends the same way (`design-decision`) names no program's
#: entry without its program's own tag beside it.
PROGRAM_KINDS: Final = ("index", "stage", "item", "decision", "plan")
_PROGRAM_TAG_SUFFIX: Final = "-program"
_STATUS_PREFIX: Final = "status-"
#: The words a program's item, stage, plan or index may carry as its status (ADR-236, decision 1).
ITEM_STATUSES: Final = frozenset({"open", "in-progress", "deferred", "done", "withdrawn"})
#: The words a program's decision may carry: a question waits for its answer, or is answered.
DECISION_STATUSES: Final = frozenset({"open", "decided"})
#: The programs' whole status vocabulary — what every reader of a program's status reads off, so a word added
#: here reaches each of them or turns its gate red.
STATUSES: Final = ITEM_STATUSES | DECISION_STATUSES
STATUS_TAGS: Final = frozenset(f"{_STATUS_PREFIX}{word}" for word in STATUSES)
#: The statuses that say the work an entry names is not done. `done` is not among them: a done entry is
#: judged like any other — whether what its closing note names holds.
PLAN_STATUSES: Final = frozenset({"open", "in-progress", "deferred", "withdrawn"})


def program_status(tags: Iterable[str]) -> str:
    """The status of a program's entry, from its one `status-*` tag — "" for an entry of no program, and for a
    program's entry whose status tags are not exactly one: two would contradict each other."""
    held = set(tags)
    codes = {tag.removesuffix(_PROGRAM_TAG_SUFFIX) for tag in held if tag.endswith(_PROGRAM_TAG_SUFFIX)}
    if not any(f"{code}-{kind}" in held for code in codes if code for kind in PROGRAM_KINDS):
        return ""
    statuses = [tag.removeprefix(_STATUS_PREFIX) for tag in held if tag.startswith(_STATUS_PREFIX)]
    return statuses[0] if len(statuses) == 1 else ""


def program_words(status: str) -> str:
    """What an entry's program status tells the knowledge reviewer, as a clause of the line naming the entry —
    "" for an entry of no program, whose line then reads as it always did."""
    if not status:
        return ""
    if status in PLAN_STATUSES:
        return f", program status {status} — a plan: what it names is not a claim that the code does it now"
    if status == "done":
        return ", program status done — the work it names is claimed done, as its closing note says"
    return f", program status {status}"


def plan_refusal(status: str, *, outdated: bool) -> str:
    """Why an answer that the entry no longer holds cannot be accepted about an entry of this program status,
    or "" — a plan is not checked against code, so only its "no" is refused."""
    if not outdated or status not in PLAN_STATUSES:
        return ""
    return (
        f"an entry whose program status is {status} is a plan, not checked against code: answer `still_holds` "
        '"not_checkable", or "yes" for what it says the code does now'
    )
