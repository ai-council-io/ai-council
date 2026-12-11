"""Free space on the filesystem holding /clones is measured when Prometheus asks — or not at all.

``ClonesFilesystemFillingUp`` (prometheus-rules/clones.yml) reads
``ai_council_clones_filesystem_avail_bytes``. On a single-host install that filesystem is the disk
every database lives on; on 2026-09-20 it filled with half-received git packs and stopped all of
them, and nothing in the stack measured it (no node-exporter, no cAdvisor).

Two properties matter and both are pinned here against the real ``os.statvfs``:

* the value is the SPACE AN UNPRIVILEGED PROCESS CAN STILL USE (``f_bavail``), because the
  databases do not run as root and the root reserve is not theirs;
* a path that cannot be measured exports NO sample. A zero would read as "the disk is full" and
  a stale value as "the disk is fine"; absence is the only true answer, and the alert is written
  on a trend, so absence cannot fire it.
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest
from orchestrator_service import metrics
from prometheus_client import REGISTRY

_NAME = "ai_council_clones_filesystem_avail_bytes"
_SIZE = "ai_council_clones_filesystem_size_bytes"


def _samples(collector: metrics.ClonesFilesystemCollector, name: str = _NAME) -> list[float]:
    return [s.value for family in collector.collect() for s in family.samples if s.name == name]


def test_the_value_is_what_an_unprivileged_writer_can_still_use(tmp_path: Path) -> None:
    st = os.statvfs(tmp_path)

    (value,) = _samples(metrics.ClonesFilesystemCollector(lambda: tmp_path))

    # statvfs twice around the read: another process may write between them, so the band is
    # the honest assertion. It is tight enough to tell f_bavail from f_bfree on any disk
    # with a root reserve, and it cannot tell them apart on one without — said here.
    after = os.statvfs(tmp_path)
    low, high = sorted((st.f_bavail * st.f_frsize, after.f_bavail * after.f_frsize))
    assert low - 64 * 1024 * 1024 <= value <= high + 64 * 1024 * 1024


def test_the_size_is_exported_beside_it(tmp_path: Path) -> None:
    """The warning reads free space as a FRACTION too: SonarQube's bundled Elasticsearch stops
    allocating shards at 90 % of the partition, whatever the free gigabytes say
    (knowledge/note/57995185147d438d89833d79e3d36ad7)."""
    st = os.statvfs(tmp_path)
    (size,) = _samples(metrics.ClonesFilesystemCollector(lambda: tmp_path), _SIZE)
    assert size == st.f_blocks * st.f_frsize


def test_a_path_that_cannot_be_measured_exports_nothing(tmp_path: Path) -> None:
    collector = metrics.ClonesFilesystemCollector(lambda: tmp_path / "missing")
    assert _samples(collector) == []
    assert _samples(collector, _SIZE) == []


def test_the_orchestrator_registry_serves_it_for_the_configured_clones_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """What `/metrics` serves is the default registry; the path is read at scrape, so a
    change of `clones_dir` is followed without re-registering anything."""
    monkeypatch.setattr(metrics.settings, "clones_dir", tmp_path)
    assert REGISTRY.get_sample_value(_NAME) is not None

    monkeypatch.setattr(metrics.settings, "clones_dir", tmp_path / "missing")
    assert REGISTRY.get_sample_value(_NAME) is None
