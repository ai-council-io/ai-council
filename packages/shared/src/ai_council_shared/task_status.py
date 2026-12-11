"""Which statuses mean a workspace task is over — one answer for every reader.

``state.Task.status`` is one of ``created``, ``analyzing``, ``active``, ``submitted``,
``completed``, ``abandoned``, ``archived``, ``deleted``. A task in any of the last four is done:
its stand's stack has no purpose (agent-gateway's orphan sweep) and nothing may act for it any
more (a task token, RN-3.1).

What it does not do: decide anything about a status it does not know. A reader that must stay
safe against a new status treats it as still open — the conservative side for both readers
above, since stopping a stack or a token on a status nobody named would cut off live work.
"""

from __future__ import annotations

FINISHED_TASK_STATUSES: frozenset[str] = frozenset({"completed", "abandoned", "archived", "deleted"})


def task_is_finished(status: str) -> bool:
    """Whether a task in ``status`` is over."""
    return status in FINISHED_TASK_STATUSES
