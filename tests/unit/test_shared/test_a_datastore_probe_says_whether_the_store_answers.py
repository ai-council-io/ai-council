"""ai_council_shared.datastore_probe — "the database is dead, the service is alive" on /metrics.

2026-10-06: Neo4j went into "critical error, needs to be restarted" when the disk filled, and
for four and a half hours every graph read answered 503 while graph-service itself stayed up,
so `ServiceDown` never fired. Nothing in the stack asked the database whether it answered.

The probe asks it every 30 s with the check the owning service's readiness runs, and exports
the verdict and the time of the check. Pinned here against a check the test controls:

* a check that returns is `up 1`; one that raises or does not answer in time is `up 0`;
* nothing is exported before the first check — `up 0` there would be a measurement nobody made;
* the time of the check is exported beside the verdict, so a loop that stopped is visible;
* the cause reaches the log once per change, not on every check;
* a hung check is abandoned at its timeout, and the loop survives every failure.
"""
from __future__ import annotations

import asyncio
import logging

import pytest
from ai_council_shared.datastore_probe import (
    DATASTORE_CHECKED,
    DATASTORE_UP,
    DatastoreProbe,
    DatastoreReadings,
    start_datastore_probe,
)
from prometheus_client import CollectorRegistry


class _Clock:
    def __init__(self) -> None:
        self.now = 1_000.0

    def __call__(self) -> float:
        return self.now


class _Store:
    """A datastore whose answer the test sets."""

    def __init__(self) -> None:
        self.error: Exception | None = None
        self.hang = False
        self.calls = 0
        self.cancelled = 0

    async def ping(self) -> None:
        self.calls += 1
        if self.hang:
            try:
                await asyncio.sleep(3600)
            except asyncio.CancelledError:
                self.cancelled += 1
                raise
        if self.error is not None:
            raise self.error


def _samples(readings: DatastoreReadings) -> dict[tuple[str, str], float]:
    return {
        (sample.name, sample.labels["datastore"]): sample.value
        for family in readings.collect()
        for sample in family.samples
    }


def _probe(store: _Store, readings: DatastoreReadings, clock: _Clock, **kwargs: float) -> DatastoreProbe:
    return DatastoreProbe("neo4j", store.ping, readings=readings, clock=clock, **kwargs)


@pytest.mark.asyncio
async def test_a_store_that_answers_is_up_and_the_check_is_stamped() -> None:
    store, readings, clock = _Store(), DatastoreReadings(), _Clock()

    await _probe(store, readings, clock).check_once()

    assert _samples(readings) == {(DATASTORE_UP, "neo4j"): 1.0, (DATASTORE_CHECKED, "neo4j"): 1_000.0}


@pytest.mark.asyncio
async def test_a_store_that_refuses_is_down() -> None:
    """The 2026-10-06 shape: the driver connects and the database refuses the transaction."""
    store, readings, clock = _Store(), DatastoreReadings(), _Clock()
    store.error = RuntimeError(
        "TransactionStartFailed: The database has encountered a critical error, and needs to be restarted",
    )

    await _probe(store, readings, clock).check_once()

    assert _samples(readings)[(DATASTORE_UP, "neo4j")] == 0.0
    assert _samples(readings)[(DATASTORE_CHECKED, "neo4j")] == 1_000.0


@pytest.mark.asyncio
async def test_a_check_that_answers_false_is_down() -> None:
    """A readiness-style check returns a verdict instead of raising; False must not read as up."""
    readings, clock = DatastoreReadings(), _Clock()

    async def _verdict() -> bool:
        return False

    reading = await DatastoreProbe("neo4j", _verdict, readings=readings, clock=clock).check_once()

    assert reading.up is False
    assert _samples(readings)[(DATASTORE_UP, "neo4j")] == 0.0


@pytest.mark.asyncio
async def test_a_store_that_does_not_answer_is_down_and_the_check_is_abandoned() -> None:
    store, readings, clock = _Store(), DatastoreReadings(), _Clock()
    store.hang = True

    reading = await asyncio.wait_for(_probe(store, readings, clock, timeout_s=0.05).check_once(), 5)

    assert reading.up is False
    assert "0.05" in reading.cause, reading.cause
    assert store.cancelled == 1, "the hung check was left running behind the probe"
    assert _samples(readings)[(DATASTORE_UP, "neo4j")] == 0.0


def test_nothing_is_exported_before_the_first_check() -> None:
    assert _samples(DatastoreReadings()) == {}


@pytest.mark.asyncio
async def test_each_datastore_is_its_own_series() -> None:
    readings, clock = DatastoreReadings(), _Clock()
    up, down = _Store(), _Store()
    down.error = OSError("connection refused")

    await DatastoreProbe("postgres", up.ping, readings=readings, clock=clock).check_once()
    await DatastoreProbe("qdrant", down.ping, readings=readings, clock=clock).check_once()

    samples = _samples(readings)
    assert samples[(DATASTORE_UP, "postgres")] == 1.0
    assert samples[(DATASTORE_UP, "qdrant")] == 0.0


@pytest.mark.asyncio
async def test_the_cause_is_logged_once_per_change(caplog: pytest.LogCaptureFixture) -> None:
    store, readings, clock = _Store(), DatastoreReadings(), _Clock()
    probe = _probe(store, readings, clock)
    caplog.set_level(logging.INFO, logger="ai_council_shared.datastore_probe")

    await probe.check_once()                      # up: the first reading is said once
    store.error = OSError("connection refused")
    await probe.check_once()                      # down: said with the cause
    await probe.check_once()                      # still down, same cause: silent
    store.error = None
    await probe.check_once()                      # back: said

    lines = [r.getMessage() for r in caplog.records]
    assert len(lines) == 3, lines
    assert "connection refused" in lines[1]
    assert caplog.records[1].levelno == logging.WARNING
    assert "neo4j" in lines[2] and "answers" in lines[2]


@pytest.mark.asyncio
async def test_the_loop_survives_failures_and_stops_when_cancelled() -> None:
    store, readings, clock = _Store(), DatastoreReadings(), _Clock()
    store.error = OSError("connection refused")
    task = asyncio.create_task(_probe(store, readings, clock).watch(interval_s=0))

    for _ in range(50):
        await asyncio.sleep(0)
        if store.calls >= 3:
            break
    assert store.calls >= 3, "a failed check stopped the loop"

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


@pytest.mark.asyncio
async def test_start_registers_the_readings_and_runs_the_check() -> None:
    """What a service calls: the readings reach the registry its /metrics renders."""
    store = _Store()
    registry = CollectorRegistry()

    task = start_datastore_probe("neo4j", store.ping, registry=registry, interval_s=3600)
    try:
        for _ in range(50):
            await asyncio.sleep(0)
            if registry.get_sample_value(DATASTORE_UP, {"datastore": "neo4j"}) is not None:
                break
        assert registry.get_sample_value(DATASTORE_UP, {"datastore": "neo4j"}) == 1.0
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    # A second start in the same process (a restarted lifespan) reuses the registered readings
    # instead of registering the names twice.
    again = start_datastore_probe("neo4j", store.ping, registry=registry, interval_s=3600)
    again.cancel()
    await asyncio.gather(again, return_exceptions=True)
