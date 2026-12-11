"""Whether a session's rework rate can be computed at all, decided in ONE place.

`rework_rate` answers "of the files this session edited, how many did somebody else touch
again within 24 hours?". It has a denominator — the edited files — and that denominator is
routinely EMPTY, for a reason that has nothing to do with the session's quality:
`edited_files` is derived from `file_edit` hook events, and those are not emitted when a
bash command's redirect target is a variable (`> "$OUT"`), a blind spot declared since
AF-331.

## The defect this module exists to remove (AF-374, measured 2026-08-26)

Two call sites computed the rate, and both ended `... if total else 0.0`:

    orchestrator/workflows/check_rework.py:88     for its own return value
    orchestrator/activities/outcomes.py:314       the one that actually writes

An empty denominator therefore produced **the healthiest value the metric can take**: a
session nothing is known about was recorded as having no rework at all. Live at the time:
174 of 238 outcome rows sat at exactly 0.0, and the denominator was not stored, so nothing
downstream could separate "edited 20 files, none came back" from "no files were seen".

That is the project's own MUST — a metric that cannot be computed says so, and never
reports zero — violated in one expression, in two copies.

## The rule

`rework_rate` returns `None` when the denominator is 0. `None` is not a small number; it is
the third state, and every hop must carry it: the proto sends the DENOMINATOR beside the
rate so a reader can re-derive the verdict, the column stays nullable, and a surface prints
an em dash rather than `0%`.

Two functions rather than one so that a caller holding only the stored row — which has the
denominator but not the inputs — can ask the same question and get the same answer.
"""
from __future__ import annotations

__all__ = ["is_measurable", "rework_rate"]


def is_measurable(denominator: int | None) -> bool:
    """Whether a rate over this denominator means anything.

    Separate from `rework_rate` because the two callers stand in different places: the
    producer holds both numbers, while a reader of a stored row holds only the denominator.
    One predicate, so the two can never disagree about what an empty denominator means.

    `None` is admitted and answers False, because a stored row can be missing the
    denominator entirely: every `session_outcome` row written before this field existed has
    one, and their rates were stamped 0.0 by a converter that had no measurement to carry.
    Those rows are not backfilled — a backfilled denominator would assert a count nobody
    took — so "the denominator was never recorded" has to be a state this predicate answers
    rather than a case its callers each re-invent.
    """
    return denominator is not None and denominator > 0


def rework_rate(touched_again: int, edited_files: int) -> float | None:
    """The share of edited files somebody touched again, or None if nothing was measured.

    `None` — never 0.0. A caller that wants a number for arithmetic must decide what an
    unmeasurable session contributes to its aggregate, and that decision belongs to the
    caller rather than being made silently here.
    """
    if not is_measurable(edited_files):
        return None
    return touched_again / edited_files
