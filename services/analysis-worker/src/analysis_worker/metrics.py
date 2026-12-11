"""analysis-worker's own Prometheus series (ADR-094).

Owned HERE, not in ``ai_council_shared.metrics``: a gauge defined in the shared
package is exported — as zero — by every service that imports it, and an alert
reading the fleet then sees nine healthy zeros beside one real value (measured
2026-09-15: ten false ``AnalysisReconciliationNotRunning`` pages). analysis-worker is
the service that reads external-source connections and owns their probe, so the
verdict about them is published by it alone.

The verdict is a label, not a number, and an UNMEASURED source has no series at all:
"could not read the connection" must never be exported as a healthy or broken value
(``A metric that cannot be computed says so, and never reports zero``). Rules that
need "has anyone judged it recently" read the probe timestamp instead.
"""

from __future__ import annotations

from prometheus_client import Counter, Gauge

#: 1 for the CURRENT verdict of each external source's probe; the previous verdict's
#: series is removed when it changes. Labels: ``source`` (e.g. ``sonarqube``) and
#: ``verdict`` — the probe's status word (``UP``, ``UNAUTHORIZED``, ``DB_MIGRATION_NEEDED``,
#: ``UNREACHABLE``…) or ``NOT_CONFIGURED`` / ``MALFORMED`` for a source this stack ships
#: whose stored connection is missing or unusable.
EXTERNAL_SOURCE_VERDICT = Gauge(
    "ai_council_external_source_verdict",
    "Current verdict of the external analysis source health probe (1 = this verdict)",
    ["source", "verdict"],
)

#: Unix time of the last probe that REACHED a verdict. Not advanced when the stored
#: connection could not be read, so staleness is visible to a rule.
EXTERNAL_SOURCE_PROBE_TIMESTAMP = Gauge(
    "ai_council_external_source_probe_timestamp_seconds",
    "Unix time the external analysis source was last judged",
    ["source"],
)

#: 1 when this stack ships the source (the SonarQube overlay is deployed). Lets a rule
#: tell "not configured, and never meant to be" from "the bundled analyzer is broken".
EXTERNAL_SOURCE_BUNDLED = Gauge(
    "ai_council_external_source_bundled",
    "1 when the deployed stack ships this external analysis source",
    ["source"],
)

#: 1 for each queue an external source of this build dispatches to, with the sentence telling an
#: operator what to do when nobody polls it. ``taskqueue`` is spelled as Temporal's reporter writes
#: it (every ``-`` as ``_``), because the reader is the ``JobNotPickedUp`` rule, which looks the
#: series up by the ``taskqueue`` label of ``activity_timeout``. No source naming a queue, no series.
JOB_PICKUP_REMEDY = Gauge(
    "ai_council_job_pickup_remedy",
    "What to do when no worker polls this task queue, as the external source that dispatches to it says",
    ["taskqueue", "remedy"],
)

EXTERNAL_SOURCE_READ_FAILURES = Counter(
    "ai_council_external_source_read_failures_total",
    "Health probes that could not read the stored external-source connection",
    ["source"],
)
