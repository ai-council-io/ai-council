"""Metrics only the orchestrator produces — declared here, where they are set.

WHAT THIS DOES NOT DO: it does not expose anything. The orchestrator's `/metrics` route
(`ai_council_shared.metrics.metrics_route`) serves the default registry, and these register
into it on import like any other metric.

## Why they are not in `ai_council_shared.metrics`

They were, until 2026-09-15. Every service imports that module for its `/metrics` route, and a
Gauge without labels exports its initial 0 from the moment it is created — so ten services
published a "last successful reconciliation sweep" of 0 beside the orchestrator's real stamp,
and `AnalysisReconciliationNotRunning` read each zero as a dead sweep: ten warnings on the admin
page while the sweep had reported four minutes earlier. A metric declared where it is set can
only be exported by the process that sets it.

Held by `tests/unit/test_shared/test_a_shared_gauge_exports_nothing_nobody_set.py`, which
fails when a gauge in `ai_council_shared` exports a value at import.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from pathlib import Path

from ai_council_shared import disk_space
from prometheus_client import REGISTRY, Counter, Gauge
from prometheus_client.core import GaugeMetricFamily
from prometheus_client.registry import Collector

from orchestrator_service.config import settings

logger = logging.getLogger(__name__)

# An analysis that stopped without saying so. The reconciliation sweep finds
# these every 10 minutes and writes the truth into the job row — but a row is a
# pull surface: somebody has to open the page. On 2026-08-18 seven analyses were
# frozen at 61% for three days and the discovery channel was a human noticing.
# These are that discovery channel expressed as numbers, so an alert can say it
# instead of a person happening to look.
analysis_jobs_reconciled_total = Counter(
    "ai_council_analysis_jobs_reconciled_total",
    "Analysis job rows closed by the reconciliation sweep, by what was wrong",
    ["outcome"],  # reaped = its workflow ended silently; stalled = alive, not progressing
)

# The sweep could not judge a row: Temporal would not answer, or a project queue
# would not. This is the dangerous silence — a blind sweep writes nothing and
# looks exactly like a sweep with nothing to do, which is the failure mode the
# whole mechanism exists to end. Alert on this, not just on findings.
analysis_jobs_reconcile_blind_total = Counter(
    "ai_council_analysis_jobs_reconcile_blind_total",
    "Rows the reconciliation sweep left alone because it had no evidence",
    ["reason"],  # uncertain | queue_unreachable | write_failed
)

# Open rows older than the sweep's age floor, as of the last sweep. Healthy is a
# small number that keeps returning to zero; a slow climb means analyses are
# piling up faster than they finish, which no single row makes visible.
#
# WHAT THIS DOES NOT DO: with more than one orchestrator replica, the replica that
# did not run the latest sweep keeps serving the value of whichever sweep it ran
# last. `AnalysisBacklogGrowing` reads every series, so a stale high reading on an
# idle replica can hold that alert. Not solved; one replica is what ships.
analysis_jobs_open_beyond_floor = Gauge(
    "ai_council_analysis_jobs_open_beyond_floor",
    "Analysis rows still open past the reconciliation age floor at the last sweep",
)

# WHAT THIS DOES NOT DO: it says nothing about whether the sweep FOUND anything,
# and it must not be read as a health score. It answers exactly one question —
# when did a sweep last finish — and it is the only gauge here that can answer it.
#
# Every other metric above is refreshed BY a sweep, so none of them can report
# that sweeps stopped: a live process keeps exporting its last value on every
# scrape, forever. `AnalysisReconciliationNotRunning` was written as
# `absent(ai_council_analysis_jobs_open_beyond_floor)` on exactly that mistake and
# was structurally incapable of firing; measured 2026-09-10, the reconciliation
# schedule had been dead since 2026-08-22 while that series carried thousands of
# samples a day (`count_over_time(...[1d])` = 5 750 / 2 935 / 5 759 on 08-27,
# 09-04, 09-10). Nineteen days, no alert.
#
# It is a UNIX TIMESTAMP rather than an age because an age is computed at scrape
# time and would need the exporter to keep ticking it; a timestamp is written once
# and the staleness is derived by the reader (`time() - <this>`), which is what
# makes a frozen exporter legible instead of invisible.
#
# Zero — the value before any sweep has reported — is deliberately left as a
# "stale by decades" reading rather than initialised to process start: a process
# that has not yet swept has not swept, and the alert's `for:` window is what
# grants a restart its grace period. The alert takes the `max` across series,
# because Temporal hands the sweep to ONE worker and a second replica's gauge
# stays at 0 for its whole life.
analysis_jobs_reconcile_last_success_timestamp_seconds = Gauge(
    "ai_council_analysis_jobs_reconcile_last_success_timestamp_seconds",
    "Unix time at which the analysis reconciliation sweep last completed a pass",
)

# WHAT THIS DOES NOT DO: it does not say WHY a schedule is late, and it cannot restart one.
# It answers "how late is this schedule's next action, in seconds" and nothing else.
#
# It exists because a Temporal schedule can stop firing permanently and silently. Measured
# 2026-09-10: three schedules had not fired since 2026-08-22 — nineteen days — because a lost
# row in Temporal's `timer_tasks` blocks every subsequent timer of that workflow (a timer task
# is created only for the EARLIEST pending timer, so the schedule can never re-arm), and the
# state lives in Postgres, so a container rebuild did not clear it.
#
# A schedule with no next action time is NOT published at all — paused, or a spec that ran
# out, and zero would file both under the healthiest reading this gauge can print.
#
# Fed by `orchestrator_service.schedule_liveness`, which is a plain asyncio task rather than a
# Temporal schedule ON PURPOSE: a watchdog scheduled by the mechanism it watches goes quiet with
# it. It reads `list_schedules` and never `describe` — describing a schedule signals its
# workflow and makes it act, so a watchdog built on it repairs the fault while measuring it.
temporal_schedule_overdue_seconds = Gauge(
    "ai_council_temporal_schedule_overdue_seconds",
    "Seconds by which a Temporal schedule's next action is overdue (0 when it is in the future)",
    ["schedule_id"],
)

# WHAT THIS DOES NOT DO: it does not say what git answered — that is free text, it does not fit a
# label, and it is on the log line `branch mirror of <path>: ...` written by the same pass. Nor
# does it count heads: a pass with one head deferred and a pass with a thousand count the same.
#
# One increment per branch-mirror PASS that left the clone behind its forge, by why:
# `git_failed` (the listing or a fetch failed — a failure that also deferred heads is counted
# here, once, because the failure is the cause) or `out_of_time` (the attempt's allowance ran out
# with heads still to fetch; progress is kept, so a burst clears by itself). Before it existed
# production's mirror failed on 74 passes in 72 hours across two repositories and only the log
# knew; and ADR-115 made a pass that runs out of time RETURN instead of being cancelled, which
# took it out of sight of the activity-timeout alert as well.
#
# `clone` is the clone's path under `clones_dir` (`<project_id>/<repo>`) — the directory an
# admin can find. Both reasons are touched on EVERY pass, so a zero is a measurement ("every
# head arrived") and a clone nobody mirrors has no series at all. A counter rather than a
# "heads behind" gauge: a gauge keeps the last value of a repository removed from its project
# and would hold `BranchMirrorKeepsFallingBehind` until a restart; a counter just stops growing.
branch_mirror_incomplete_passes_total = Counter(
    "ai_council_branch_mirror_incomplete_passes_total",
    "Branch-mirror passes that left the clone behind its forge, by why",
    ["clone", "reason"],  # git_failed | out_of_time
)

CLONES_FILESYSTEM_AVAIL = "ai_council_clones_filesystem_avail_bytes"
CLONES_FILESYSTEM_SIZE = "ai_council_clones_filesystem_size_bytes"


class ClonesFilesystemCollector(Collector):
    """Free space on the filesystem holding the clones, read when Prometheus scrapes.

    WHAT THIS DOES NOT DO. It measures ONE filesystem — the one ``clones_dir`` lives on. On a
    single-host install that is the disk every database lives on too, which is why it is worth
    measuring; where docker's data or a database sits on another filesystem, nothing here sees
    that one. It says nothing about WHAT is using the space. And a path it cannot stat exports
    no sample at all: zero would read as "full" and a remembered value as "fine", and neither is
    known.

    The value is ``f_bavail`` — what a process without root may still write — because the
    databases do not run as root, and the reserve ``f_bfree`` adds is not theirs to use.

    Read at scrape rather than on a timer: a timer's last reading outlives the timer, and a
    stopped loop would keep serving a healthy number. Registered on the default registry, which
    is what the orchestrator's ``/metrics`` serves. 2026-09-20 is why it exists: 36 GB of
    abandoned git packs filled that disk over days, and nothing in the stack measured it.
    """

    def __init__(self, path_of: Callable[[], Path]) -> None:
        self._path_of = path_of
        self._last_error = ""

    def describe(self) -> Iterator[GaugeMetricFamily]:
        # Declared so that registering does not stat the disk at import time.
        yield self._family()
        yield self._size_family()

    def collect(self) -> Iterator[GaugeMetricFamily]:
        path = self._path_of()
        try:
            space = disk_space.measure(path)
        except OSError as exc:
            # Once per distinct error rather than on every scrape (every 15 s): the absent series
            # is the signal, the log line is the cause.
            if str(exc) != self._last_error:
                self._last_error = str(exc)
                logger.warning("cannot measure free space under %s", path, exc_info=True)
            return
        self._last_error = ""
        family = self._family()
        family.add_metric([], space.available)
        yield family
        # The size beside it: the warning reads free space as a fraction too, because
        # SonarQube's bundled Elasticsearch refuses shards at 90 % of the partition whatever
        # the free gigabytes say (knowledge/note/57995185147d438d89833d79e3d36ad7).
        size = self._size_family()
        size.add_metric([], space.total)
        yield size

    @staticmethod
    def _family() -> GaugeMetricFamily:
        return GaugeMetricFamily(
            CLONES_FILESYSTEM_AVAIL,
            "Bytes a non-root process can still write on the filesystem holding the clones",
        )

    @staticmethod
    def _size_family() -> GaugeMetricFamily:
        return GaugeMetricFamily(
            CLONES_FILESYSTEM_SIZE,
            "Total bytes of the filesystem holding the clones",
        )


REGISTRY.register(ClonesFilesystemCollector(lambda: Path(settings.clones_dir)))
