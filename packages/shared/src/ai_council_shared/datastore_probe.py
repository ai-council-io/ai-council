"""Whether the datastore a service owns answers it — on /metrics, for `DatastoreUnreachable`.

WHAT THIS DOES NOT DO
* It sees only the datastores somebody probes: graph-service probes Neo4j, state-service its
  PostgreSQL database, vector-service Qdrant. Temporal's database, SonarQube's, Redis and NATS
  are not probed here, and a database another service reaches without owning it is that
  owner's to report.
* It does not say WHY. The cause goes to the owning service's log, once per change of answer
  (`datastore probe: <datastore> does not answer: <cause>`); a label cannot carry it.
* It is not read at scrape. The check is an asynchronous call into the datastore and a
  collector runs synchronously inside the event loop that serves /metrics, so the check runs on
  a timer. A timer's last reading outlives the timer: the time of each check is exported beside
  its verdict, and `DatastoreNotWatched` (prometheus-rules/services.yml) judges its age. A probe
  that was never started exports nothing at all, which no rule can tell from a service that owns
  no datastore — each owner's start is pinned by its own test instead.
* Nothing is exported before the first check. `up 0` there would be a measurement nobody made
  (knowledge/decision/49cc77f054834cd0a58da294dffedcc5: a gauge declared in this package was
  exported as zero by every service that imported it). Nothing is registered at import either.

The check passed in is the one the service's own `/health/ready` runs — the same query, the same
client — so the probe and readiness cannot disagree about the same datastore. A check answers by
returning; raising, returning `False` or not answering within `CHECK_TIMEOUT_S` is "down".

2026-10-06 is why it exists: Neo4j stopped with "critical error, needs to be restarted" when the
disk filled, graph-service stayed up and answered 503 for four and a half hours, and `ServiceDown`
— which asks only whether the process answers a scrape — had nothing to say.
"""
from __future__ import annotations

import asyncio
import logging
import time
import weakref
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass

from prometheus_client import REGISTRY, CollectorRegistry
from prometheus_client.core import GaugeMetricFamily
from prometheus_client.registry import Collector

logger = logging.getLogger(__name__)

DATASTORE_UP = "ai_council_datastore_up"
DATASTORE_CHECKED = "ai_council_datastore_checked_timestamp_seconds"

#: Seconds between two checks. `DatastoreUnreachable` waits three minutes: six failed checks.
CHECK_INTERVAL_S = 30.0
#: Seconds a check may take before it counts as no answer. Below the interval, so a datastore that
#: hangs costs one abandoned check at a time, never a pile of them.
CHECK_TIMEOUT_S = 10.0

#: A call into the datastore: returns when it answered, raises when it did not.
Check = Callable[[], Awaitable[object]]


@dataclass(frozen=True)
class Reading:
    """One check, as it ended."""

    up: bool
    checked_at: float
    cause: str = ""


class DatastoreReadings(Collector):
    """The last reading of every datastore probed in this process; nothing before the first."""

    def __init__(self) -> None:
        self._readings: dict[str, Reading] = {}

    def observe(self, datastore: str, reading: Reading) -> None:
        # One reference swap: a scrape sees the previous readings or these, never a mix.
        self._readings = {**self._readings, datastore: reading}

    def describe(self) -> Iterator[GaugeMetricFamily]:
        # Declared so the registry reserves the names without a reading to collect.
        yield from self._families()

    def collect(self) -> Iterator[GaugeMetricFamily]:
        readings = self._readings
        if not readings:
            return
        up, checked = self._families()
        for datastore, reading in sorted(readings.items()):
            up.add_metric([datastore], 1.0 if reading.up else 0.0)
            checked.add_metric([datastore], reading.checked_at)
        yield up
        yield checked

    @staticmethod
    def _families() -> tuple[GaugeMetricFamily, GaugeMetricFamily]:
        return (
            GaugeMetricFamily(
                DATASTORE_UP,
                "1 when the last check of a datastore this service owns got an answer, "
                "0 when it failed or was not answered in time",
                labels=["datastore"],
            ),
            GaugeMetricFamily(
                DATASTORE_CHECKED,
                "Unix time the last check of the datastore ended, answered or not",
                labels=["datastore"],
            ),
        )


class DatastoreProbe:
    """Checks one datastore and records each answer in `readings`."""

    def __init__(
        self,
        datastore: str,
        check: Check,
        *,
        readings: DatastoreReadings,
        timeout_s: float = CHECK_TIMEOUT_S,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._datastore = datastore
        self._check = check
        self._readings = readings
        self._timeout_s = timeout_s
        self._clock = clock
        self._last: Reading | None = None

    async def check_once(self) -> Reading:
        """Run the check once; every way it can fail is the answer "down", never an exception."""
        try:
            answer = await asyncio.wait_for(self._check(), timeout=self._timeout_s)
        except TimeoutError:
            reading = Reading(False, self._clock(), f"no answer within {self._timeout_s:g} s")
        except Exception as exc:  # noqa: BLE001 — whatever the check raised IS the answer
            reading = Reading(False, self._clock(), f"{type(exc).__name__}: {exc}")
        else:
            # A check written to return a verdict rather than raise must not read as "up".
            reading = (
                Reading(False, self._clock(), "the check answered False")
                if answer is False
                else Reading(True, self._clock())
            )
        self._readings.observe(self._datastore, reading)
        self._say(reading)
        self._last = reading
        return reading

    async def watch(self, *, interval_s: float = CHECK_INTERVAL_S) -> None:
        """Check every `interval_s` until cancelled."""
        while True:
            await self.check_once()
            await asyncio.sleep(interval_s)

    def _say(self, reading: Reading) -> None:
        # Once per change of answer, not every 30 s: the series is the signal, the line the cause.
        last = self._last
        if reading.up:
            if last is None:
                logger.info("datastore probe: %s answers", self._datastore)
            elif not last.up:
                logger.info("datastore probe: %s answers again", self._datastore)
        elif last is None or last.up or last.cause != reading.cause:
            logger.warning("datastore probe: %s does not answer: %s", self._datastore, reading.cause)


#: The readings registered on each registry, so a second start in one process (a restarted
#: lifespan, a second datastore) adds to them instead of registering the names twice.
_REGISTERED: weakref.WeakKeyDictionary[CollectorRegistry, DatastoreReadings] = weakref.WeakKeyDictionary()


def start_datastore_probe(
    datastore: str,
    check: Check,
    *,
    registry: CollectorRegistry = REGISTRY,
    interval_s: float = CHECK_INTERVAL_S,
    timeout_s: float = CHECK_TIMEOUT_S,
) -> asyncio.Task[None]:
    """Start checking `datastore` with `check` and export the answers on `registry`.

    The caller keeps the returned task (asyncio holds only a weak reference) and cancels it when
    the datastore's client is closed.
    """
    readings = _REGISTERED.get(registry)
    if readings is None:
        readings = DatastoreReadings()
        registry.register(readings)
        _REGISTERED[registry] = readings
    probe = DatastoreProbe(datastore, check, readings=readings, timeout_s=timeout_s)
    return asyncio.create_task(probe.watch(interval_s=interval_s), name=f"datastore-probe:{datastore}")
