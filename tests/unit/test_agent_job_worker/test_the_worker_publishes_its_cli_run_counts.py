"""The worker publishes its CLI-run counts where the stack's Prometheus reaches it (RN-1.0).

The counting itself is pinned by `test_every_cli_run_of_a_host_job_is_counted.py`. This file pins
the half that makes it observable: a started worker counts, and answers `GET /metrics` on the
port the shipped settings name — a default that switched the listener off would leave System
health saying "not measured" on every installation (convention "A capability must be reachable
on the configuration the product ships").
"""

from __future__ import annotations

import urllib.request

import pytest
from agent_job_worker import agent_runner
from agent_job_worker.config import Settings
from agent_job_worker.main import start_call_metrics

from tests.free_port import free_port


def test_the_shipped_settings_publish_the_counts_on_every_address() -> None:
    """`host.docker.internal` reaches the host from a container; a loopback listener it cannot."""
    assert Settings.model_fields["metrics_port"].default == 9102
    assert Settings.model_fields["metrics_host"].default == "0.0.0.0"  # noqa: S104 — see docstring


def test_a_started_worker_counts_and_answers_the_scrape(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(agent_runner, "_call_meter", None)
    port = free_port()

    start_call_metrics("127.0.0.1", port)

    assert agent_runner._call_meter is not None  # noqa: SLF001 — the installed meter is the point
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/metrics", timeout=10) as response:  # noqa: S310 — local
        body = response.read().decode()
    assert 'claude_cli_calls_total{outcome="answered",process="agent-job-worker"} 0.0' in body


def test_port_zero_counts_without_a_listener(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(agent_runner, "_call_meter", None)

    start_call_metrics("127.0.0.1", 0)

    assert agent_runner._call_meter is not None  # noqa: SLF001
