"""Batch selection for the ordinary knowledge-review queue (KQ-D1)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence

CHANGE = "code_change"
PAIR = "pair"
FIRST_FULL = "first_full"
CONFLICT = "revision_conflict"
ORDINARY_KINDS = (CHANGE, PAIR, FIRST_FULL)
_OLDEST = "oldest"
CYCLE = (CHANGE, PAIR, CHANGE, FIRST_FULL, CHANGE, _OLDEST, CHANGE, PAIR, CHANGE, CHANGE)
INITIAL_CREDITS = tuple(range(len(CYCLE)))


@dataclass(frozen=True)
class Head:
    fqn: str
    line: str
    raised: str
    kind: str
    shown: bool = False


@dataclass(frozen=True)
class BatchSpace:
    limit: int
    chars: int


@dataclass(frozen=True)
class Seat:
    fqn: str
    credit: int


def _recipient(heads: Sequence[Head], kind: str) -> Head:
    if kind == _OLDEST:
        picked = min(heads, key=lambda head: (not head.raised, head.raised, head.fqn))
    else:
        targeted = next((head for head in heads if head.kind == kind), None)
        picked = targeted or min(heads, key=lambda head: (not head.shown, head.raised, head.fqn))
    if picked.kind == PAIR or kind == PAIR:
        conflict = next((head for head in heads if head.kind == CONFLICT), None)
        return conflict or picked
    return picked


def line_for(heads: Sequence[Head], credits: tuple[int, ...]) -> str:
    """Choose one checkout using the oldest outstanding position in the cycle."""
    if not heads:
        return ""
    return _recipient(heads, CYCLE[credits[0] % len(CYCLE)]).line


def spend(credits: tuple[int, ...], seat: int) -> tuple[int, ...]:
    updated = tuple(credit for credit in credits if credit != seat)
    if updated:
        return updated
    start = (seat // len(CYCLE) + 1) * len(CYCLE)
    return tuple(range(start, start + len(CYCLE)))


def refund(credits: tuple[int, ...], seats: Sequence[int]) -> tuple[int, ...]:
    return tuple(sorted(set(credits).union(seats)))


def _next_seat(
    heads: list[Head], materials: dict[str, int], credits: tuple[int, ...], chars_left: int | None,
) -> tuple[Head, int] | None:
    cycle = credits[0] // len(CYCLE)
    for seat in credits:
        if seat // len(CYCLE) != cycle:
            break
        kind = CYCLE[seat % len(CYCLE)]
        pick = _recipient(heads, kind)
        size = materials.get(pick.fqn)
        if size is None:
            continue
        if chars_left is None or size <= chars_left:
            return pick, seat
        if kind != _OLDEST and (mate := _fitting_mate(pick, heads, materials, chars_left)):
            return mate, seat
    return None


def _fitting_mate(pick: Head, heads: list[Head], materials: dict[str, int], chars_left: int) -> Head | None:
    return next((
        head for head in heads
        if head.kind == pick.kind and head.line == pick.line and materials.get(head.fqn, chars_left + 1) <= chars_left
    ), None)


def choose_fair_batch(
    heads: Sequence[Head], materials: dict[str, int], credits: tuple[int, ...], space: BatchSpace,
) -> list[Seat]:
    """Consume only positions whose recipient fits the selected line and its material allowance."""
    remaining = list(heads)
    picked = []
    chars_left = None
    for _ in range(space.limit):
        if not remaining or (choice := _next_seat(remaining, materials, credits, chars_left)) is None:
            break
        head, index = choice
        remaining.remove(head)
        picked.append(Seat(head.fqn, index))
        credits = spend(credits, index)
        chars_left = (space.chars if chars_left is None else chars_left) - materials[head.fqn]
    return picked


def credits_after(credits: tuple[int, ...], seats: Sequence[Seat], taken: set[str]) -> tuple[int, ...]:
    unissued = []
    for seat in seats:
        credits = spend(credits, seat.credit)
        if seat.fqn not in taken:
            unissued.append(seat.credit)
    return refund(credits, unissued)


@dataclass(frozen=True)
class ProbeQuota:
    day: str
    budget: int
    carry: int

    @property
    def allowance(self) -> int:
        return (self.budget + self.carry) // 5

    @property
    def remainder(self) -> int:
        return (self.budget + self.carry) % 5
