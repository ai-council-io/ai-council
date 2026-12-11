"""What a task owns on this VM's disk — one parser, one place (ADR-084).

Not to be confused with :mod:`council_agent.stand_layout`, which answers the question one level
down: given ONE stand, which git repositories are inside it. This module answers what is in the
agent's WORK DIR — which task ids have directories here at all.

A task owns TWO directories under the work dir, and they are SIBLINGS:

    <work_dir>/task-<id>          the stand: the worktree a person reviews
    <work_dir>/task-<id>.claude   the task's private agent home (plans, projects, todos)

The home sits beside the stand rather than inside it because anything inside the worktree shows up
in the task's own ``git status`` and a reviewer then reads the agent's session files as part of the
diff.

Which is exactly why reading the disk needs this module rather than a prefix test. ``task-<id>``
is a PREFIX of ``task-<id>.claude``, so ``name.startswith("task-")`` accepts the home and
``name[len("task-"):]`` yields ``<id>.claude`` — a string that is not a task id and that nothing in
Council can answer about.

**Measured on production, 2026-09-14.** Three separate listings in ``dispatcher.py`` each cut the
prefix themselves, so the orphan-stand sweep asked Council about
``04163f9c-4e72-4265-8fee-d976f6528001.claude``; state-service refused the malformed UUID, the
agent-gateway handler raised, and the whole answer failed. By the sweep's own design an unanswered
question reclaims nothing — so on that VM **no orphan stand had been reclaimed since 2026-09-11**
and no finished task's container stack had been stopped: 2344 refusals and 586 failed answers in
the logs, eight an hour, indefinitely.

## What this module refuses to do

An entry name it cannot parse is neither a stand nor a home. It is not reported, and therefore
never asked about and never condemned. That direction is deliberate and it is not symmetric:

* asking about an id nobody can answer is how the sweep STOPPED WORKING (above);
* being ANSWERED about a malformed id is how a live task's home gets DELETED — Council answers
  "not found" for an id that names no task, the sweep reads a missing id as a dead task, and
  ``task-<id>.claude`` is a directory the live task is writing into. That is the class of the
  2026-08-10 incident, where the reaper deleted a running task's docker store.

So the parser is strict (``validate_task_id`` — the same whitelist every handler applies), and a
name that does not parse stays on the disk for a human to look at.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from council_agent.task_id_validation import validate_task_id

#: What every task directory starts with. The one place this string is composed.
STAND_PREFIX = "task-"

#: What marks a task's private agent home beside its stand (ADR-084).
HOME_SUFFIX = ".claude"


def stand_path(work_dir: Path, task_id: str) -> Path:
    """The task's stand — the worktree."""
    return work_dir / f"{STAND_PREFIX}{task_id}"


def task_home_path(work_dir: Path, task_id: str) -> Path:
    """The task's private agent home, a SIBLING of the stand (ADR-084)."""
    return work_dir / f"{STAND_PREFIX}{task_id}{HOME_SUFFIX}"


def task_id_of(name: str) -> str | None:
    """The task id a directory name carries, or ``None`` when it carries none.

    Reads both shapes — the stand and its home — because a listing that knows only one of them
    reads the other as a stand with a broken id. The id must pass the same whitelist every
    handler applies, so ``task-<uuid>.claude`` parses as the HOME of ``<uuid>`` and never as a
    stand called ``<uuid>.claude``.
    """
    if not name.startswith(STAND_PREFIX):
        return None
    rest = name[len(STAND_PREFIX):]
    if rest.endswith(HOME_SUFFIX):
        rest = rest[: -len(HOME_SUFFIX)]
    return None if validate_task_id(rest) is not None else rest


def stand_task_id_of(name: str) -> str | None:
    """The id of a STAND — ``None`` for a home, and for anything else.

    For the readers to whom the home is not the task: the file watcher attributes a change to the
    task whose worktree it happened in, and the home is deliberately OUTSIDE that worktree
    (ADR-084) so the agent's own plans and todos never appear in a diff a person reviews. Until
    2026-09-14 the watcher read a write into the home as a change to a task called
    ``<id>.claude`` — a second producer of the id state-service kept refusing, and the one that
    fires most often, because the home is what a turn writes into.
    """
    return None if name.endswith(HOME_SUFFIX) else task_id_of(name)


@dataclass(frozen=True)
class TaskOnDisk:
    """A task id this VM holds directories for, and which of the two it holds."""

    task_id: str
    stand: Path | None
    home: Path | None

    def newest_mtime(self) -> float:
        """The most recent mtime of the directories this task has, or 0.0 when unreadable.

        The NEWEST, so a task whose home was touched a second ago is young even if its stand is
        old: the age test exists to keep a sweep off a task that is still being set up, and the
        sweep must read the conservative half of an ambiguous answer.

        0.0 — the far past — when neither directory can be stat'ed, because a directory that has
        vanished under us is not a reason to skip the id: its sibling may still be there and the
        pass that asks about it is the pass that cleans it up.
        """
        stamps = []
        for path in (self.stand, self.home):
            if path is None:
                continue
            try:
                stamps.append(path.stat().st_mtime)
            except OSError:
                continue
        return max(stamps, default=0.0)


def tasks_on_disk(work_dir: Path) -> list[TaskOnDisk]:
    """Every task id ``work_dir`` holds a stand or a home for, sorted by id.

    Both halves, because a home outlives its stand: ``DeleteTask`` removed only the worktree
    until 2026-09-14, so a deleted task's plans and todos stayed on the disk with nothing left to
    name them. A sweep that lists stands alone can never reclaim those.
    """
    try:
        entries = sorted(work_dir.iterdir())
    except (FileNotFoundError, NotADirectoryError):
        return []

    stands: dict[str, Path] = {}
    homes: dict[str, Path] = {}
    for entry in entries:
        task_id = task_id_of(entry.name)
        if task_id is None:
            continue
        try:
            if not entry.is_dir():
                continue
        except OSError:
            continue
        target = homes if entry.name.endswith(HOME_SUFFIX) else stands
        target[task_id] = entry

    return [
        TaskOnDisk(task_id=task_id, stand=stands.get(task_id), home=homes.get(task_id))
        for task_id in sorted(stands.keys() | homes.keys())
    ]


def stand_task_ids(work_dir: Path) -> list[str]:
    """Task ids this VM holds a STAND for — the ids with a worktree to work in."""
    return [task.task_id for task in tasks_on_disk(work_dir) if task.stand is not None]


__all__ = [
    "HOME_SUFFIX",
    "STAND_PREFIX",
    "TaskOnDisk",
    "stand_path",
    "stand_task_id_of",
    "stand_task_ids",
    "task_home_path",
    "task_id_of",
    "tasks_on_disk",
]
