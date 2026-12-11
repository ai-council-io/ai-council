"""A service compose SCALES must be scraped one target per replica.

## What this does not do

It says nothing about whether a service is scraped at all, nor whether its
metrics are correct. It answers one question — does a scaled service get one
Prometheus target per replica — and it derives its population from the compose
file, so a service scaled next month is covered without anyone opening this file.

## Why it exists, measured 2026-09-10

`analysis-worker` declares `replicas: 2` and was scraped as a single static
target `analysis-worker:8007`. Docker's embedded DNS round-robins that name
across both containers, so consecutive scrapes hit different PROCESSES and land
in one series. `process_start_time_seconds` then alternates between two values
that differ only in sub-second start time, and `changes()` counts every
alternation as a restart:

    changes(process_start_time_seconds{job="analysis-worker"}[1h])  =  115
    changes(process_start_time_seconds{job="graph-service"}[1h])    =    0   <- control

    41 samples at 15s resolution -> 2 distinct values, 17 flips
    docker inspect: RestartCount=0, Up 2 days, ExitCode=0, OOMKilled=false

`ServiceRestarted` and `ServiceFlapping` were therefore firing permanently on a
service that had not restarted once in two days. The cost is not the false line
in a list: a channel that is always red for one job teaches its readers to skip
it, and a REAL restart of that service is then indistinguishable from the noise
it is buried in.

`dns_sd_configs` with `type: A` is the fix rather than two hand-written targets,
because the replica count is a compose property and a hand list is a registry
somebody has to remember (the project forbids those). Verified on the live
network: resolving `analysis-worker` returns both container IPs, resolving the
single-replica `graph-service` returns one.
"""
from __future__ import annotations

from pathlib import Path

import pytest
import yaml

_ROOT = Path(__file__).resolve().parents[3]
_COMPOSE = _ROOT / "infrastructure" / "docker-compose.yml"
_PROMETHEUS = _ROOT / "infrastructure" / "configs" / "prometheus.yml"


def _scaled_services() -> dict[str, int]:
    """Services compose runs with more than one container, read off the compose.

    Derived, never listed: the whole point is that a service scaled later is
    caught without this file being edited.
    """
    raw = yaml.safe_load(_COMPOSE.read_text())
    out: dict[str, int] = {}
    for name, body in (raw.get("services") or {}).items():
        replicas = ((body or {}).get("deploy") or {}).get("replicas")
        if isinstance(replicas, int) and replicas > 1:
            out[name] = replicas
    return out


def _scrape_jobs() -> dict[str, dict]:
    raw = yaml.safe_load(_PROMETHEUS.read_text())
    return {j["job_name"]: j for j in (raw.get("scrape_configs") or [])}


def test_the_compose_still_scales_something() -> None:
    """Non-emptiness floor. Without it a broken reader and a compose that scales
    nothing produce the same green, and this gate would measure nothing."""
    assert _scaled_services(), (
        "no service in the compose declares deploy.replicas > 1 — either the "
        "reader is broken or this gate has lost its subject"
    )


@pytest.mark.parametrize("service", sorted(_scaled_services()))
def test_a_scaled_service_is_discovered_not_pinned_to_one_address(
    service: str,
) -> None:
    job = _scrape_jobs().get(service)
    if job is None:
        pytest.skip(f"{service} is not scraped at all — a different question")

    assert "static_configs" not in job, (
        f"{service} runs {_scaled_services()[service]} replicas behind one DNS "
        f"name, so a static target scrapes whichever replica Docker's DNS "
        f"happens to answer with. Consecutive scrapes then land different "
        f"PROCESSES in one series and process_start_time_seconds alternates — "
        f"measured 2026-09-10 as 115 phantom restarts an hour. Use "
        f"dns_sd_configs (type: A) so each replica is its own target."
    )
    dns = job.get("dns_sd_configs")
    assert dns, f"{service} must be discovered per replica via dns_sd_configs"
    assert any(d.get("type") == "A" for d in dns), (
        f"{service}: dns_sd_configs must ask for A records — the default is SRV, "
        f"and Docker's embedded DNS serves no SRV record for a compose service"
    )
