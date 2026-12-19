"""The settings line counts what waits and what went today by the rule panel 07 counts them by (KR-27).

Two screens describe one queue, so one rule answers both: a pair is a request whose task says so, any
other request is a code task — one raised before tasks were named included — and a review a person
asked for is outside the day's counts. The store is a double here, so these tests hold the reading:
that the reader splits by the health's helpers, and that every key it reads is one the statement asks
for. What the statements count on a real store is `test_a_review_run_takes_its_requests_once_neo4j.py`,
where the settings line and the health read one queue.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from graph_service.claim_review_storage import PAIRS_COUNTED
from graph_service.domain import claim_review_queue as queue

NOW = datetime(2026, 11, 5, 12, 0, tzinfo=UTC)
PID = "p"


class _Row(dict[str, Any]):
    """A row of a statement that remembers which of its keys the reader asked for."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:  # noqa: ANN401
        super().__init__(*args, **kwargs)
        self.read: set[str] = set()

    def __getitem__(self, key: str) -> Any:  # noqa: ANN401
        self.read.add(key)
        return super().__getitem__(key)

    def get(self, key: str, default: Any = None) -> Any:  # noqa: ANN401
        self.read.add(key)
        return super().get(key, default)


class _Store:
    """Answers the two statements the settings line reads, and refuses to guess at any other."""

    def __init__(self, waits: _Row, spent: _Row) -> None:
        self._answers = {queue.QUEUE_CYPHER: waits, queue.SPENT_CYPHER: spent}

    async def query(self, statement: str, **_params: Any) -> list[_Row]:  # noqa: ANN401
        return [self._answers[statement]]


def _waits(**over: Any) -> _Row:  # noqa: ANN401
    return _Row({
        "waiting": 5, "waiting_pairs": 3, "requested": 1, "read_waiting": 2, "probes": 4,
        "paused_at": "", "read_window_days": 14, **over,
    })


def _spent(**over: Any) -> _Row:  # noqa: ANN401
    return _Row({
        "project_id": PID, "spent": 10, "probes_today": 2, "code_today": 3, "pairs_today": 5, **over,
    })


async def _read(waits: _Row, spent: _Row) -> queue.ReviewQueue:
    return await queue.knowledge_review_queue(_Store(waits, spent), project_id=PID, now=NOW)  # type: ignore[arg-type]


class TestTheLineCountsByKind:
    async def test_what_waits_is_split_into_code_tasks_and_pairs(self) -> None:
        read = await _read(_waits(), _spent())

        assert (read.waiting, read.waiting_code, read.waiting_pairs) == (5, 2, 3)

    async def test_what_went_today_is_split_inside_the_one_budget(self) -> None:
        read = await _read(_waits(), _spent())

        assert (read.taken_today, read.taken_today_code, read.taken_today_pairs, read.probes_today) == (
            10, 3, 5, 2,
        )

    async def test_a_queue_of_pairs_alone_has_no_code_task(self) -> None:
        """Control: the split follows the count, so neither kind is a constant."""
        read = await _read(_waits(waiting=4, waiting_pairs=4), _spent())

        assert (read.waiting_code, read.waiting_pairs) == (0, 4)

    async def test_nothing_spent_reads_as_zeros(self) -> None:
        """An answer with no row for the project is the health's `None` case, not a failure."""

        class _NothingSpent(_Store):
            async def query(self, statement: str, **_params: Any) -> list[_Row]:  # noqa: ANN401
                return [] if statement == queue.SPENT_CYPHER else [_waits()]

        read = await queue.knowledge_review_queue(
            _NothingSpent(_waits(), _spent()), project_id=PID, now=NOW,  # type: ignore[arg-type]
        )

        assert (read.taken_today, read.taken_today_code, read.taken_today_pairs, read.probes_today) == (0, 0, 0, 0)


class TestOneRuleForBothScreens:
    async def test_the_line_and_the_health_split_one_queue_alike(self) -> None:
        """The same queue, read each screen's way: as the health's rows and as the line's counts."""
        rows = [
            {"project_id": PID, "status": queue.REQUEST_PENDING, "task": "code"},
            {"project_id": PID, "status": queue.REQUEST_LEASED, "task": None},
            {"project_id": PID, "status": queue.REQUEST_PENDING, "task": queue.KNOWLEDGE_REVIEW_TASK_PAIR},
            {
                "project_id": PID, "status": queue.REQUEST_ANSWERED, "task": queue.KNOWLEDGE_REVIEW_TASK_PAIR,
                "ended_at": (NOW - timedelta(minutes=5)).isoformat(),
            },
        ]
        [health] = queue.review_health(rows, NOW)

        read = await _read(_waits(waiting=health.waiting, waiting_pairs=1), _spent())

        assert (read.waiting_code, read.waiting_pairs) == (health.waiting_code, health.waiting_pairs) == (2, 1)

    async def test_what_went_today_reads_as_the_health_reads_it(self) -> None:
        spent = _spent()
        read = await _read(_waits(), spent)
        by_kind = queue._spent_by_kind(spent)

        assert {name: getattr(read, name) for name in by_kind} == by_kind

    def test_a_pair_is_counted_by_one_expression_in_both_statements(self) -> None:
        """A second spelling of "what is a pair" is how two screens come to disagree."""
        assert PAIRS_COUNTED in queue.QUEUE_CYPHER
        assert PAIRS_COUNTED in queue.SPENT_CYPHER


class TestEveryKeyTheReaderReadsIsAskedFor:
    """A double hands back whatever its author believed, so the check lands on what a double cannot
    produce: the projection. A key the reader reads and the statement does not name is a None, then a
    0, on every real answer — with every test built on rows like these still green."""

    async def test_the_counts_of_the_queue_are_projected(self) -> None:
        waits = _waits()
        await _read(waits, _spent())

        assert "waiting_pairs" in waits.read, "the reader no longer reads the count this gate is about"
        for key in waits.read:
            assert f" AS {key}" in queue.QUEUE_CYPHER, key

    async def test_the_counts_of_the_day_are_projected(self) -> None:
        spent = _spent()
        await _read(_waits(), spent)

        assert {"spent", "probes_today", "code_today", "pairs_today"} <= spent.read
        for key in spent.read:
            assert f" AS {key}" in queue.SPENT_CYPHER, key
