"""What to do about a queue nobody polls is published by the build that dispatches to it.

``JobNotPickedUp`` (infrastructure/configs/prometheus-rules/workflows.yml) knows by name only the
open host worker's queue. For every other queue it reads ``ai_council_job_pickup_remedy`` by the
queue's label, and that series is published here, from the build's external source table — the
alert's own promtool cases (case 2 and 2b in prometheus-rules-tests/workflows_test.yml) hold how
the text is read; these tests hold what is published.

What they do not check: that Prometheus scrapes analysis-worker (the stack's scrape config does,
with ``dns_sd_configs``) and that a real source names its real queues — the paid build's are judged
with the paid build.
"""

from __future__ import annotations

import dataclasses
import itertools

import pytest
from ai_council_shared.extensions import ExtensionContractError
from analysis_worker.external_source_table import OPEN_SOURCES, table_with
from analysis_worker.source_health import publish_unpolled_queue_remedies
from prometheus_client import REGISTRY

from tests.unit.test_analysis_worker.external_source_stand_in import StandInSource

_counter = itertools.count()


def _remedies(reporter_queue: str) -> dict[str, float]:
    """remedy -> value of every published series for one queue, as Temporal's reporter names it."""
    found: dict[str, float] = {}
    for metric in REGISTRY.collect():
        for sample in metric.samples:
            if sample.name == "ai_council_job_pickup_remedy" and sample.labels.get("taskqueue") == reporter_queue:
                found[sample.labels["remedy"]] = sample.value
    return found


def test_a_source_s_queue_is_published_under_the_name_the_alert_matches() -> None:
    queue = f"ai-council-example-jobs-{next(_counter)}"
    source = dataclasses.replace(
        StandInSource().source(),
        unpolled_queues={queue: "The example worker is not running. Start it."})

    publish_unpolled_queue_remedies(table_with(OPEN_SOURCES, [source]))

    # Temporal's reporter writes every `-` of a queue as `_`; the rule compares against that label.
    assert _remedies(queue.replace("-", "_")) == {"The example worker is not running. Start it.": 1.0}
    assert _remedies(queue) == {}, "the dashed name is not what Temporal reports — nothing would match it"


def test_a_table_with_no_queue_publishes_nothing() -> None:
    before = {
        sample.labels["taskqueue"]
        for metric in REGISTRY.collect() for sample in metric.samples
        if sample.name == "ai_council_job_pickup_remedy"
    }

    publish_unpolled_queue_remedies(table_with(OPEN_SOURCES, [StandInSource().source()]))

    after = {
        sample.labels["taskqueue"]
        for metric in REGISTRY.collect() for sample in metric.samples
        if sample.name == "ai_council_job_pickup_remedy"
    }
    assert after == before


def test_two_sources_naming_one_queue_are_refused() -> None:
    """Two sentences for one queue would leave the alert to print whichever came first."""
    queue = f"ai-council-shared-jobs-{next(_counter)}"
    row = StandInSource().source()
    first = dataclasses.replace(row, unpolled_queues={queue: "One."})
    second = dataclasses.replace(row, source_id="otherscan", unpolled_queues={queue: "Two."})

    with pytest.raises(ExtensionContractError, match=queue):
        table_with(OPEN_SOURCES, [first, second])
